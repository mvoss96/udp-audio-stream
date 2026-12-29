"""A sender: plays one sound on any number of receivers at the same time.

Like the receiver, the classes know neither sockets nor clocks.
"""

import secrets
from collections import deque
from collections.abc import Callable
from enum import Enum

import numpy as np
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .microphone import Microphone
from .packets import (
    NO_CLOCK,
    NO_ECHO,
    NO_MARGIN,
    NONCE_SIZE,
    PACKET_FRAMES,
    Accept,
    Audio,
    Close,
    CloseReason,
    Mic,
    Open,
    Reject,
    Status,
    frame_time,
    parse,
    parse_foreign,
)
from .schedule import LONGEST_DELAY_US, AdaptiveDelay, follow
from .security import derive_keys, read_code, seal, unseal

OPEN_PAUSE_US = 100_000
OPEN_TIMEOUT_US = 3_000_000
STATUS_TIMEOUT_US = 5_000_000
CLOSE_REPEATS = 3
CLOSE_PAUSE_US = 20_000

MIN_ARRIVALS = 3
ARRIVAL_WINDOW = 50  # STATUS messages, 5 seconds


class ConnectionState(Enum):
    OPENING = "opening"
    STREAMING = "streaming"
    CLOSED = "closed"


def mix_matrix(part: str, inputs: int) -> np.ndarray:
    """Return the factors that make a receiver's channels from the source's channels.

    part is "stereo", "mono", "left", "right" or the number of a source channel, starting at 1.
    """
    sources = np.eye(inputs, dtype=np.float32)
    left, right = sources[0], sources[min(1, inputs - 1)]
    match part:
        case "stereo":
            columns = [left, right]
        case "mono":
            columns = [(left + right) / 2]
        case "left":
            columns = [left]
        case "right":
            columns = [right]
        case _ if part.isdecimal() and 1 <= int(part) <= inputs:
            columns = [sources[int(part) - 1]]
        case _:
            raise ValueError(f"the source has no channel {part!r}")
    return np.stack(columns, axis=1)


class Connection:
    """The session with one receiver. Times are in the sender's clock, except where noted, in microseconds."""

    def __init__(
        self,
        send: Callable[[bytes], None],
        part: str,
        volume: float,
        inputs: int,
        code: str | None,
        microphone: Microphone | None,
        now: int,
    ):
        if microphone and code is None:
            raise ValueError("a microphone needs a code")
        self._send = send
        self._inputs = inputs
        self._mix = self._next_mix = mix_matrix(part, inputs) * volume
        self._code = read_code(code) if code is not None else None
        self._sender_key: AESGCM | None = None
        self._receiver_key: AESGCM | None = None
        self._nonce = secrets.token_bytes(NONCE_SIZE)
        self._open = Open(self._nonce, channels=self._mix.shape[1], wants_mic=int(microphone is not None)).pack()
        self.microphone = microphone
        self._opened = now
        self._next_open = now
        self._closes: list[int] = []
        self._session = 0
        self._clock_epoch = 0
        self._clock_id = NO_CLOCK
        self._last_status: int | None = None
        self._arrivals: deque[int] = deque(maxlen=ARRIVAL_WINDOW)
        self._is_clock_new = False
        self._start: int | None = None
        self._latest_arrival: int | None = None
        self.output_lead_us = 0
        self.state = ConnectionState.OPENING
        self.reason = ""
        self.status: Status | None = None

    @property
    def clock_group(self) -> object:
        """Receivers with the same group read the same clock. A receiver's own clock is a group of its own."""
        return self if self._clock_id == NO_CLOCK else self._clock_id

    @property
    def fastest_arrival(self) -> int | None:
        """Shortest time between the start of the stream and a packet's arrival, in the receiver's clock."""
        return min(self._arrivals) if len(self._arrivals) >= MIN_ARRIVALS else None

    @property
    def is_measuring(self) -> bool:
        """Whether the receiver changed its clock and has not reported enough arrivals since."""
        return self._is_clock_new and self.fastest_arrival is None

    def take_latest_arrival(self) -> int | None:
        """Return what `fastest_arrival` tells for the slowest packet of the newest STATUS, once for every STATUS.

        The time that the receiver needs before its output is included.
        """
        arrival, self._latest_arrival = self._latest_arrival, None
        return arrival

    def set_output(self, part: str, volume: float) -> None:
        """Change what the receiver plays, with a ramp over the next packet."""
        mix = mix_matrix(part, self._inputs) * volume
        if mix.shape != self._mix.shape:
            raise ValueError("changing between one and two channels needs a new connection")
        self._next_mix = mix

    def receive(self, data: bytes, now: int) -> None:
        """Handle a packet from the receiver."""
        if self.state is ConnectionState.OPENING:
            if (foreign := parse_foreign(data, Reject.TYPE)) and foreign[1] == self._nonce:
                self._end(f"the receiver speaks protocol version {foreign[0]}")

        match parse(data):
            case Accept() as message if self.state is ConnectionState.OPENING and message.nonce == self._nonce:
                self._on_accept(message)
            case Reject() as message if self.state is ConnectionState.OPENING and message.nonce == self._nonce:
                self._end("the receiver does not support the format")
            case Close() as message if self.state is ConnectionState.STREAMING and message.session == self._session:
                if message.reason == CloseReason.TAKEN_OVER and unseal(self._receiver_key, message):
                    self._end("the receiver was stopped or taken over")
            case Status() as message if self.state is ConnectionState.STREAMING and message.session == self._session:
                self._on_status(message, now)
            case Mic() as message if self.state is ConnectionState.STREAMING and message.session == self._session:
                self._on_mic(message, now)

    def tick(self, now: int) -> None:
        """Send what is due and notice a receiver that is gone. Call it every few milliseconds."""
        while self._closes and self._closes[0] <= now:
            self._closes.pop(0)
            self._send(seal(self._sender_key, Close(self._session, CloseReason.STOPPED)).pack())

        if self.state is ConnectionState.OPENING:
            if now - self._opened > OPEN_TIMEOUT_US:
                self._end("no answer")
            elif self._next_open <= now:
                self._next_open = now + OPEN_PAUSE_US
                self._send(self._open)
        elif self.state is ConnectionState.STREAMING:
            if self._last_status is not None and now - self._last_status > STATUS_TIMEOUT_US:
                self._end("connection lost")

    def close(self, now: int) -> None:
        """Stop the receiver. Keep calling `tick` until `is_done`."""
        if self.state is ConnectionState.STREAMING:
            self._closes = [now + i * CLOSE_PAUSE_US for i in range(CLOSE_REPEATS)]
        self._end("stopped")

    @property
    def is_done(self) -> bool:
        return self.state is ConnectionState.CLOSED and not self._closes

    def send_audio(self, frame: int, play_time: int, samples: np.ndarray, now: int) -> None:
        """Send one packet. `samples` holds 240 frames with all channels of the source."""
        if self._last_status is None:
            self._last_status = now
        self._start = play_time - frame_time(frame) if play_time else None

        mixed = samples @ self._next_mix
        if self._mix is not self._next_mix:
            ramp = np.linspace(0, 1, PACKET_FRAMES, dtype=np.float32)[:, None]
            mixed = samples @ self._mix * (1 - ramp) + mixed * ramp
            self._mix = self._next_mix

        data = np.clip(np.rint(mixed), -32768, 32767).astype("<i2").tobytes()
        audio = Audio(self._session, frame, play_time, self._clock_epoch, mixed.shape[1], data)
        self._send(seal(self._sender_key, audio).pack())

    def _on_accept(self, message: Accept) -> None:
        if self._code is None and message.needs_code:
            self._end("the receiver needs a code")
            return
        if self._code is not None:
            if not message.needs_code:
                self._end("the receiver has no code")
                return
            self._sender_key, self._receiver_key = derive_keys(self._code, message.nonce, message.receiver_nonce)
            if unseal(self._receiver_key, message, context=self._open) is None:
                self._end("wrong code")
                return
        self._session = message.session
        self._clock_epoch = message.clock_epoch
        self._clock_id = message.clock_id
        self.output_lead_us = message.output_lead_ms * 1000
        self.state = ConnectionState.STREAMING

    def _on_status(self, message: Status, now: int) -> None:
        if unseal(self._receiver_key, message) is None:
            return
        if self.status and message.number <= self.status.number:
            return  # repeated or overtaken by a newer one

        self.status = message
        self._last_status = now
        if (message.clock_epoch, message.clock_id) != (self._clock_epoch, self._clock_id):
            self._clock_epoch = message.clock_epoch
            self._clock_id = message.clock_id
            self._is_clock_new = True
            self._arrivals.clear()
        if message.echo_frame != NO_ECHO:
            self._arrivals.append(message.echo_rx_time - frame_time(message.echo_frame))
        if message.min_margin_us != NO_MARGIN and self._start is not None:
            self._latest_arrival = self._start - message.min_margin_us

    def _on_mic(self, message: Mic, now: int) -> None:
        if self.microphone and message.frame % PACKET_FRAMES == 0 and (clear := unseal(self._receiver_key, message)):
            self.microphone.receive(clear, now)

    def _end(self, reason: str) -> None:
        if self.state is not ConnectionState.CLOSED:
            self.state = ConnectionState.CLOSED
            self.reason = reason


class Sender:
    """Numbers the frames of one sound and decides when each of them is played.

    delay_us is the time between the arrival of the fastest packets and their playback. None adapts it to the network.
    It is never shorter than the outputs of the receivers allow.
    """

    def __init__(self, inputs: int = 2, delay_us: int | None = 40_000):
        self._inputs = inputs
        self._adaptive_delay = AdaptiveDelay() if delay_us is None else None
        self._delay_us = delay_us
        self._output_lead_us = 0
        self.connections: list[Connection] = []
        self._frame = 0
        self._bases: dict[object, float] = {}

    @property
    def delay_us(self) -> int:
        """The delay in use, the same for all receivers."""
        if self._adaptive_delay is None:
            delay = max(self._delay_us, self._output_lead_us + AdaptiveDelay.SHORTEST_US)
        else:
            delay = self._output_lead_us + round(self._adaptive_delay.value)
        return min(delay, LONGEST_DELAY_US)

    def connect(
        self,
        send: Callable[[bytes], None],
        now: int,
        part: str = "mono",
        volume: float = 1.0,
        code: str | None = None,
        with_microphone: bool = False,
    ) -> Connection:
        """Open a session. `send` delivers a packet to the receiver.

        With a code, only a receiver that has it is used. The microphone needs a code.
        """
        microphone = Microphone(self.delay_us) if with_microphone else None
        connection = Connection(send, part, volume, self._inputs, code, microphone, now)
        self.connections.append(connection)
        return connection

    def tick(self, now: int) -> None:
        for connection in self.connections:
            connection.tick(now)
        self.connections = [connection for connection in self.connections if not connection.is_done]

    def write(self, samples: np.ndarray, now: int) -> None:
        """Send the next 240 frames, one column per source channel. Call it as soon as the frames exist."""
        streaming = [c for c in self.connections if c.state is ConnectionState.STREAMING]
        # Kept when that receiver leaves, because a change makes the others jump
        self._output_lead_us = max([self._output_lead_us, *(c.output_lead_us for c in streaming)])
        self._update_schedule(streaming)
        self._update_delay(streaming, now)
        samples = samples.astype(np.float32)
        for connection in streaming:
            base = self._bases.get(connection.clock_group)
            play_time = 0
            if base is not None and not connection.is_measuring:
                play_time = round(base) + self.delay_us + frame_time(self._frame)
            connection.send_audio(self._frame, play_time, samples, now)
        self._frame += PACKET_FRAMES

    def skip(self, packets: int) -> None:
        """Leave out packets that are too old to be sent. The receivers treat them as lost."""
        self._frame += packets * PACKET_FRAMES

    def _update_schedule(self, streaming: list[Connection]) -> None:
        """Set the arrival of frame 0 for every clock group, from its receiver with the slowest path."""
        slowest: dict[object, int] = {}
        for connection in streaming:
            if (arrival := connection.fastest_arrival) is not None:
                group = connection.clock_group
                slowest[group] = max(arrival, slowest.get(group, arrival))

        self._bases = {group: follow(self._bases.get(group), arrival) for group, arrival in slowest.items()}

    def _update_delay(self, streaming: list[Connection], now: int) -> None:
        if self._adaptive_delay is None:
            return
        for connection in streaming:
            arrival = connection.take_latest_arrival()
            base = self._bases.get(connection.clock_group)
            if arrival is not None and base is not None:
                self._adaptive_delay.add(arrival - base - self._output_lead_us, now)
        self._adaptive_delay.move()
