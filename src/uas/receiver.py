"""A receiver: accepts one sender at a time and plays its sound.

The class knows neither sockets nor clocks. The caller hands in every packet together with the time, so the same code
runs over a real network and in tests.
"""

import secrets
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .packets import (
    NO_CLOCK,
    NO_ECHO,
    NO_MARGIN,
    NONCE_SIZE,
    PACKET_FRAMES,
    PACKET_US,
    SAMPLE_RATE,
    Accept,
    Audio,
    Close,
    CloseReason,
    Mic,
    Open,
    Reject,
    RejectReason,
    State,
    Status,
    frame_time,
    parse,
    parse_foreign,
)
from .playout import RING_PACKETS, Playout
from .security import derive_keys, read_code, seal, unseal

STATUS_US = 100_000
SESSION_TIMEOUT_US = 5_000_000
SOUND_TIMEOUT_US = 500_000
MAX_LATE_US = 1_000_000
MAX_AHEAD_US = RING_PACKETS * PACKET_US
CLOSE_REPEATS = 3
CLOSE_PAUSE_US = 20_000

Address = tuple[str, int]


@dataclass
class Session:
    """What the receiver knows about one sender. The keys are None when the receiver has no code."""

    address: Address
    nonce: bytes
    session: int
    channels: int
    wants_mic: bool
    last_valid: int
    sender_key: AESGCM | None = None
    receiver_key: AESGCM | None = None
    accept: bytes = b""
    status_number: int = 0
    mic_frame: int = 0
    next_status: int | None = None
    last_playable: int | None = None
    packets_received: int = 0
    packets_late: int = 0
    echo: tuple[int, int, int] | None = None  # transit time, frame, arrival
    min_margin: int = NO_MARGIN


class Receiver:
    """Session rules and playback. All times are in the receiver's own clock, in microseconds.

    clock_id names the clock when other receivers read the same one; None means the clock is not ready yet. With a code,
    only senders that know it can play. A microphone needs a code, so that no stranger can listen. output_lead_ms is the
    longest time between `render` and playback.
    """

    def __init__(
        self,
        send: Callable[[bytes, Address], None],
        outputs: int = 2,
        clock_id: bytes | None = NO_CLOCK,
        max_gain: float = 1.0,
        code: str | None = None,
        has_mic: bool = False,
        output_lead_ms: int = 0,
    ):
        if has_mic and code is None:
            raise ValueError("a microphone needs a code")
        self._send = send
        self._outputs = outputs
        self._clock_id = clock_id
        self._clock_epoch = 1
        self._max_gain = max_gain
        self._has_mic = has_mic
        self._output_lead_ms = output_lead_ms
        self._playout = Playout(outputs)
        self._code = read_code(code) if code is not None else None
        self._session: Session | None = None
        self._pending: Session | None = None
        self._closes: list[tuple[int, bytes, Address]] = []
        self._output_lead = output_lead_ms * 1000

    @property
    def is_open(self) -> bool:
        return self._session is not None

    @property
    def is_recording(self) -> bool:
        """Whether the running session gets the sound of the microphone."""
        return self._session is not None and self._session.wants_mic

    def receive(self, data: bytes, address: Address, now: int) -> None:
        """Handle a packet that arrived at `now`."""
        if foreign := parse_foreign(data, Open.TYPE):
            self._send(Reject(foreign[1], RejectReason.VERSION).pack(), address)
            return

        match parse(data):
            case Open() as message:
                self._on_open(message, data, address, now)
            case Audio() as message:
                self._on_audio(message, address, now)
            case Close() as message:
                self._on_close(message, address)

    def tick(self, now: int) -> None:
        """Send what is due and end a session whose sender is gone. Call it every few milliseconds."""
        due = [close for close in self._closes if close[0] <= now]
        self._closes = [close for close in self._closes if close[0] > now]
        for _, data, address in due:
            self._send(data, address)

        if self._pending and now - self._pending.last_valid > SESSION_TIMEOUT_US:
            self._pending = None

        session = self._session
        if session is None:
            return
        if now - session.last_valid > SESSION_TIMEOUT_US:
            self._end_session()
        elif session.next_status is not None and session.next_status <= now:
            self._send_status(session, now)

    def render(self, play_time: int, now: int) -> np.ndarray:
        """Return the next 120 frames as int16, one column per output.

        play_time is when the first of them leaves the output, including the delay of the output itself.
        """
        self._output_lead = play_time - now
        block = self._playout.render(play_time) * self._max_gain
        return np.clip(np.rint(block), -32768, 32767).astype(np.int16)

    def record(self, samples: np.ndarray, capture_time: int) -> None:
        """Send 240 frames from the microphone, as soon as they exist. capture_time belongs to the first of them."""
        if not self.is_recording:
            return
        session = self._session
        data = samples.astype("<i2").tobytes()
        message = Mic(session.session, session.mic_frame, capture_time, self._clock_epoch, 1, data)
        self._send(seal(session.receiver_key, message).pack(), session.address)
        session.mic_frame += PACKET_FRAMES

    def break_clock(self, clock_id: bytes = NO_CLOCK) -> None:
        """Report that the clock jumped or was replaced by another one. All known play times become invalid."""
        self._clock_id = clock_id
        self._clock_epoch = (self._clock_epoch + 1) % 65536
        self._playout.clear()
        if self._session:
            self._session.echo = None

    def stop(self, now: int) -> None:
        """End the running session, for example because the user stopped the sound at the receiver."""
        if self._session:
            self._send_away(self._session, now)
            self._end_session()

    def _find(self, number: int, address: Address) -> Session | None:
        """Return the running or the pending session with this number and sender."""
        for session in (self._session, self._pending):
            if session and (session.session, session.address) == (number, address):
                return session
        return None

    def _on_open(self, message: Open, data: bytes, address: Address, now: int) -> None:
        if self._clock_id is None:
            return

        format_is_right = (message.sample_rate, message.packet_frames, message.bits) == (SAMPLE_RATE, PACKET_FRAMES, 16)
        mic_is_right = message.wants_mic in (0, int(self._has_mic))
        if not format_is_right or not mic_is_right or not 1 <= message.channels <= self._outputs:
            self._send(Reject(message.nonce, RejectReason.FORMAT).pack(), address)
            return

        for session in (self._session, self._pending):
            if session and (session.address, session.nonce) == (address, message.nonce):
                self._send(session.accept, address)
                return

        number = 1 + secrets.randbelow(2**32 - 1)
        session = Session(address, message.nonce, number, message.channels, message.wants_mic == 1, now)
        receiver_nonce = secrets.token_bytes(NONCE_SIZE)
        if self._code is not None:
            session.sender_key, session.receiver_key = derive_keys(self._code, message.nonce, receiver_nonce)
        accept = Accept(
            nonce=message.nonce,
            receiver_nonce=receiver_nonce,
            session=session.session,
            clock_epoch=self._clock_epoch,
            clock_id=self._clock_id,
            outputs=self._outputs,
            needs_code=int(self._code is not None),
            output_lead_ms=self._output_lead_ms,
        )
        session.accept = seal(session.receiver_key, accept, context=data).pack()
        self._pending = session
        self._send(session.accept, address)

    def _on_close(self, message: Close, address: Address) -> None:
        session = self._find(message.session, address)
        if session is None or unseal(session.sender_key, message) is None:
            return
        if session is self._pending:
            self._pending = None
        else:
            self._end_session()

    def _start(self, session: Session, now: int) -> None:
        """Make the pending session the running one. Its first audio proved that the sender got the ACCEPT."""
        if self._session:
            self._send_away(self._session, now)
        self._session = session
        self._pending = None
        self._playout.start()

    def _send_away(self, session: Session, now: int) -> None:
        """Tell the sender of a session that it has lost the receiver."""
        close = seal(session.receiver_key, Close(session.session, CloseReason.TAKEN_OVER)).pack()
        self._closes += [(now + i * CLOSE_PAUSE_US, close, session.address) for i in range(CLOSE_REPEATS)]

    def _on_audio(self, message: Audio, address: Address, now: int) -> None:
        session = self._find(message.session, address)
        if session is None or message.channels != session.channels or message.frame % PACKET_FRAMES != 0:
            return
        message = unseal(session.sender_key, message)
        if message is None:
            return
        if session is self._pending:
            self._start(session, now)

        session.last_valid = now
        session.packets_received += 1
        if session.next_status is None:
            session.next_status = now + STATUS_US

        transit = now - frame_time(message.frame)
        if session.echo is None or transit < session.echo[0]:
            session.echo = (transit, message.frame, now)

        ahead = message.play_time - now
        is_scheduled = message.play_time != 0 and message.clock_epoch == self._clock_epoch
        if not is_scheduled or not -MAX_LATE_US < ahead <= MAX_AHEAD_US:
            return

        session.last_playable = now
        margin = ahead - self._output_lead
        session.min_margin = min(session.min_margin, margin)
        if margin < 0:
            session.packets_late += 1

        samples = np.frombuffer(message.samples, "<i2").reshape(PACKET_FRAMES, message.channels).astype(np.float32)
        if message.channels < self._outputs:
            samples = np.repeat(samples, self._outputs, axis=1)
        self._playout.add(message.frame, message.play_time, samples)

    def _send_status(self, session: Session, now: int) -> None:
        _, echo_frame, echo_rx_time = session.echo or (0, NO_ECHO, 0)
        has_sound = session.last_playable is not None and now - session.last_playable <= SOUND_TIMEOUT_US
        status = Status(
            session=session.session,
            clock_epoch=self._clock_epoch,
            clock_id=self._clock_id,
            echo_frame=echo_frame,
            echo_rx_time=echo_rx_time,
            packets_received=session.packets_received,
            packets_late=session.packets_late,
            gaps=self._playout.gaps,
            concealed_frames=self._playout.concealed_frames,
            min_margin_us=session.min_margin,
            rate_ppm=self._playout.take_rate_ppm(),
            rssi_dbm=0,
            state=State.PLAYING if has_sound else State.OPEN,
            number=session.status_number,
        )
        self._send(seal(session.receiver_key, status).pack(), session.address)
        session.status_number += 1
        session.echo = None
        session.min_margin = NO_MARGIN
        session.next_status = max(session.next_status + STATUS_US, now)

    def _end_session(self) -> None:
        self._session = None
        self._playout.start()
