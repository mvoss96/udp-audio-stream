"""A network with virtual time: one sender, any number of receivers, every packet with a chosen delay."""

import heapq
import itertools
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

from uas.packets import PACKET_FRAMES, PACKET_US
from uas.playout import BLOCK_US
from uas.receiver import Receiver
from uas.sender import Connection, Sender

SENDER = ("192.0.2.1", 5000)
OUTPUT_LEAD_US = 5000
RAMP = 30000
RAMP_US = RAMP * 125 / 6


def ramp(frame: int, count: int = PACKET_FRAMES) -> np.ndarray:
    """Mono test sound whose sample value tells the frame number."""
    return (np.arange(frame, frame + count) % RAMP).astype(np.int16)[:, None]


@dataclass
class Box:
    """A receiver with its own clock and the record of what it played."""

    receiver: Receiver
    connection: Connection
    clock_offset: int
    clock_ppm: float
    output_lead: int
    blocks: list[tuple[int, np.ndarray]] = field(default_factory=list)  # network time, samples
    heard: list[tuple[int, np.ndarray]] = field(default_factory=list)  # the same for its microphone
    recorded_packets: int = 0

    def clock(self, time: int) -> int:
        return self.clock_offset + time + round(time * self.clock_ppm / 1_000_000)

    def frames_at(self, start: int, end: int, of_microphone: bool = False) -> list[tuple[int, int]]:
        """First frame and network time of every block that contains the undisturbed test sound."""
        played = []
        for time, block in self.heard if of_microphone else self.blocks:
            samples = block[:, 0].astype(int)
            if start <= time < end and np.all(np.diff(samples) == 1):
                played.append((int(samples[0]), time))
        return played


class Network:
    """Runs a sender and its receivers. `delay` returns the transit time of a packet, or None to lose it."""

    def __init__(self, sender: Sender, delay: Callable[[int, int], int | None] = lambda time, box: 1000):
        self.sender = sender
        self.delay = delay
        self.time = 0
        self.boxes: list[Box] = []
        self.is_sending = True
        self._events: list = []
        self._order = itertools.count()
        self._frame = 0
        self._at(0, self._write)

    def add(
        self,
        clock_id: bytes = bytes(6),
        clock_offset: int = 0,
        clock_ppm: float = 0,
        code: str | None = None,
        output_lead_ms: int = 0,
        **options,
    ) -> Box:
        number = len(self.boxes)

        def to_box(data: bytes) -> None:
            transit = self.delay(self.time, number)
            if transit is not None:
                self._at(self.time + transit, lambda: box.receiver.receive(data, SENDER, box.clock(self.time)))

        def to_sender(data: bytes, address) -> None:
            transit = self.delay(self.time, number)
            if transit is not None:
                self._at(self.time + transit, lambda: box.connection.receive(data, self.time))

        has_mic = options.get("with_microphone", False)
        connection = self.sender.connect(to_box, self.time, code=code, **options)
        receiver = Receiver(to_sender, 1, clock_id, code=code, has_mic=has_mic, output_lead_ms=output_lead_ms)
        box = Box(receiver, connection, clock_offset, clock_ppm, output_lead_ms * 1000 or OUTPUT_LEAD_US)
        self.boxes.append(box)
        self._at(self.time, lambda: self._render(box))
        if has_mic:
            self._record(box, self.time, 1)
            self._listen(box)
        return box

    def run(self, until: int) -> None:
        while self._events[0][0] <= until:
            self.time, _, action = heapq.heappop(self._events)
            action()
        self.time = until

    def skip(self, packets: int) -> None:
        """Leave out packets of the source."""
        self.sender.skip(packets)
        self._frame += packets * PACKET_FRAMES

    def _at(self, time: int, action: Callable[[], None]) -> None:
        heapq.heappush(self._events, (time, next(self._order), action))

    def _write(self) -> None:
        self.sender.tick(self.time)
        if self.is_sending:
            self.sender.write(ramp(self._frame), self.time)
            self._frame += PACKET_FRAMES
        self._at(self.time + PACKET_US, self._write)

    def _render(self, box: Box) -> None:
        now = box.clock(self.time)
        box.receiver.tick(now)
        leaves = self.time + box.output_lead
        box.blocks.append((leaves, box.receiver.render(box.clock(leaves), now)))
        self._at(self.time + BLOCK_US, lambda: self._render(box))

    def _record(self, box: Box, start: int, count: int) -> None:
        """Record the next packet of the test sound. A microphone runs with the receiver's clock."""
        if box.receiver.is_recording:
            samples = ramp(box.recorded_packets * PACKET_FRAMES)[:, 0]
            box.receiver.record(samples, box.clock(self.time) - PACKET_US)
            box.recorded_packets += 1
        next_time = start + round(count * PACKET_US * (1 - box.clock_ppm / 1_000_000))
        self._at(next_time, lambda: self._record(box, start, count + 1))

    def _listen(self, box: Box) -> None:
        box.heard.append((self.time, box.connection.microphone.render(self.time)))
        self._at(self.time + BLOCK_US, lambda: self._listen(box))
