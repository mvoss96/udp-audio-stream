"""A receiver: accepts one sender at a time and plays its sound.

The class knows neither sockets nor clocks. The caller hands in every packet together with the time, so the same code
runs over a real network and in tests.
"""

import random
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from .packets import (
    NO_CLOCK,
    NO_ECHO,
    NO_MARGIN,
    PACKET_FRAMES,
    PACKET_US,
    SAMPLE_RATE,
    Accept,
    Audio,
    Close,
    CloseReason,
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

STATUS_US = 100_000
SESSION_TIMEOUT_US = 5_000_000
DISPLACED_US = 5_000_000
SOUND_TIMEOUT_US = 500_000
NO_SESSION_PAUSE_US = 1_000_000
MAX_LATE_US = 1_000_000
MAX_AHEAD_US = RING_PACKETS * PACKET_US
CLOSE_REPEATS = 3
CLOSE_PAUSE_US = 20_000

Address = tuple[str, int]


@dataclass
class Session:
    """What the receiver knows about its current sender."""

    address: Address
    nonce: int
    session: int
    channels: int
    last_valid: int
    next_status: int | None = None
    last_playable: int | None = None
    packets_received: int = 0
    packets_late: int = 0
    echo: tuple[int, int, int] | None = None  # transit time, frame, arrival
    min_margin: int = NO_MARGIN


class Receiver:
    """Session rules and playback. All times are in the receiver's own clock, in microseconds.

    clock_id names the clock when other receivers read the same one; None means the clock is not ready yet.
    """

    def __init__(
        self,
        send: Callable[[bytes, Address], None],
        outputs: int = 2,
        clock_id: bytes | None = NO_CLOCK,
        max_gain: float = 1.0,
    ):
        self._send = send
        self._outputs = outputs
        self._clock_id = clock_id
        self._clock_epoch = 1
        self._max_gain = max_gain
        self._playout = Playout(outputs)
        self._session: Session | None = None
        self._displaced: tuple[Address, int, int] | None = None
        self._closes: list[tuple[int, bytes, Address]] = []
        self._next_no_session = 0
        self._output_lead = 0

    @property
    def is_open(self) -> bool:
        return self._session is not None

    def receive(self, data: bytes, address: Address, now: int) -> None:
        """Handle a packet that arrived at `now`."""
        if foreign := parse_foreign(data, Open.TYPE):
            self._send(Reject(foreign[1], RejectReason.VERSION).pack(), address)
            return

        match parse(data):
            case Open() as message:
                self._on_open(message, address, now)
            case Audio() as message:
                self._on_audio(message, address, now)
            case Close() as message:
                if self._belongs_to_session(message.session, address):
                    self._end_session()

    def tick(self, now: int) -> None:
        """Send what is due and end a session whose sender is gone. Call it every few milliseconds."""
        due = [close for close in self._closes if close[0] <= now]
        self._closes = [close for close in self._closes if close[0] > now]
        for _, data, address in due:
            self._send(data, address)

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

    def break_clock(self, clock_id: bytes = NO_CLOCK) -> None:
        """Report that the clock jumped or was replaced by another one. All known play times become invalid."""
        self._clock_id = clock_id
        self._clock_epoch = (self._clock_epoch + 1) % 65536
        self._playout.clear()
        if self._session:
            self._session.echo = None

    def _belongs_to_session(self, number: int, address: Address) -> bool:
        return self._session is not None and self._session.session == number and self._session.address == address

    def _on_open(self, message: Open, address: Address, now: int) -> None:
        if self._clock_id is None:
            return

        format_is_right = (message.sample_rate, message.packet_frames, message.bits) == (SAMPLE_RATE, PACKET_FRAMES, 16)
        if not format_is_right or not 1 <= message.channels <= self._outputs:
            self._send(Reject(message.nonce, RejectReason.FORMAT).pack(), address)
            return

        # A late repetition by the sender that was just replaced must not win the receiver back
        if self._displaced and self._displaced[:2] == (address, message.nonce) and now < self._displaced[2]:
            return

        old = self._session
        if old is None or (old.address, old.nonce) != (address, message.nonce):
            if old is not None:
                self._displaced = (old.address, old.nonce, now + DISPLACED_US)
                close = Close(old.session, CloseReason.TAKEN_OVER).pack()
                self._closes += [(now + i * CLOSE_PAUSE_US, close, old.address) for i in range(CLOSE_REPEATS)]
            self._session = Session(address, message.nonce, random.randrange(1, 2**32), message.channels, now)
            self._playout.start()

        accept = Accept(message.nonce, self._session.session, self._clock_epoch, self._clock_id, self._outputs)
        self._send(accept.pack(), address)

    def _on_audio(self, message: Audio, address: Address, now: int) -> None:
        if not self._belongs_to_session(message.session, address):
            if (self._session is None or self._session.session != message.session) and now >= self._next_no_session:
                self._next_no_session = now + NO_SESSION_PAUSE_US
                self._send(Close(message.session, CloseReason.NO_SESSION).pack(), address)
            return

        session = self._session
        if message.channels != session.channels or message.frame % PACKET_FRAMES != 0:
            return

        session.last_valid = now
        session.packets_received += 1
        if session.next_status is None:
            session.next_status = now + STATUS_US

        transit = now - frame_time(message.frame)
        if session.echo is None or transit < session.echo[0]:
            session.echo = (transit, message.frame, now)

        ahead = message.play_time - now
        if message.play_time == 0 or message.clock_epoch != self._clock_epoch or not -MAX_LATE_US < ahead <= MAX_AHEAD_US:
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
        )
        self._send(status.pack(), session.address)
        session.echo = None
        session.min_margin = NO_MARGIN
        session.next_status = max(session.next_status + STATUS_US, now)

    def _end_session(self) -> None:
        self._session = None
        self._playout.start()
