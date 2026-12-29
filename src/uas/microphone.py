"""The sender's side of a receiver's microphone."""

from collections import deque

import numpy as np

from .packets import PACKET_FRAMES, Mic, frame_time
from .playout import Playout
from .schedule import follow

MIN_ARRIVALS = 60  # packets, 300 ms
ARRIVAL_WINDOW = 1000  # packets, 5 seconds


class Microphone:
    """Buffers the sound of one microphone. All times are in the sender's clock, in microseconds.

    delay_us is the time between the arrival of the fastest packets and their playback.
    """

    def __init__(self, delay_us: int):
        self.delay_us = delay_us
        self._playout = Playout(1)
        self._arrivals: deque[int] = deque(maxlen=ARRIVAL_WINDOW)
        self._start: float | None = None
        self._first_frame = 0

    @property
    def gaps(self) -> int:
        return self._playout.gaps

    def receive(self, message: Mic, now: int) -> None:
        """Store a packet that arrived at `now`."""
        self._arrivals.append(now - frame_time(message.frame))
        if len(self._arrivals) < MIN_ARRIVALS:
            self._first_frame = max(self._first_frame, message.frame + PACKET_FRAMES)
            return
        if message.frame < self._first_frame:
            return  # late packet from the time of measuring, the ones after it were not kept
        self._start = follow(self._start, min(self._arrivals) + self.delay_us)
        samples = np.frombuffer(message.samples, "<i2").reshape(PACKET_FRAMES, 1).astype(np.float32)
        self._playout.add(message.frame, round(self._start) + frame_time(message.frame), samples)

    def render(self, play_time: int) -> np.ndarray:
        """Return the next 120 frames as int16 in one column. `play_time` is when the first of them is needed."""
        return np.rint(self._playout.render(play_time)).astype(np.int16)
