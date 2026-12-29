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
    blocks: list[tuple[int, np.ndarray]] = field(default_factory=list)  # network time, samples

    def clock(self, time: int) -> int:
        return self.clock_offset + time + round(time * self.clock_ppm / 1_000_000)

    def frames_at(self, start: int, end: int) -> dict[int, int]:
        """Network time at which each frame was played, for blocks that contain the undisturbed test sound."""
        played = {}
        for time, block in self.blocks:
            samples = block[:, 0].astype(int)
            if start <= time < end and np.all(np.diff(samples) == 1):
                played[int(samples[0])] = time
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
        self, clock_id: bytes = bytes(6), clock_offset: int = 0, clock_ppm: float = 0, code: str | None = None, **options
    ) -> Box:
        number = len(self.boxes)

        def to_box(data: bytes) -> None:
            transit = self.delay(self.time, number)
            if transit is not None:
                self._at(self.time + transit, lambda: box.receiver.receive(data, SENDER, box.clock(self.time)))

        def to_sender(data: bytes, address) -> None:
            self._at(self.time + 1000, lambda: box.connection.receive(data, self.time))

        connection = self.sender.connect(to_box, self.time, code=code, **options)
        box = Box(Receiver(to_sender, 1, clock_id, code=code), connection, clock_offset, clock_ppm)
        self.boxes.append(box)
        self._at(self.time, lambda: self._render(box))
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
        leaves = self.time + OUTPUT_LEAD_US
        box.blocks.append((leaves, box.receiver.render(box.clock(leaves), now)))
        self._at(self.time + BLOCK_US, lambda: self._render(box))
