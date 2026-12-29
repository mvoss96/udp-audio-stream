"""Turns received packets into a continuous sound: every frame at its play time, soft edges around gaps."""

import numpy as np

from .packets import PACKET_FRAMES, SAMPLE_RATE

BLOCK_FRAMES = 120
BLOCK_US = 2500

RING_PACKETS = 32
FADE_FRAMES = 240
MAX_DRIFT_FRAMES = 96


class Playout:
    """Buffer and playback position of a receiver. All times are in the receiver's clock, in microseconds."""

    def __init__(self, outputs: int):
        self._outputs = outputs
        self._history = np.zeros((FADE_FRAMES, outputs), np.float32)
        self._tail = np.zeros((0, outputs), np.float32)
        self._position: int | None = None
        self.start()

    def start(self) -> None:
        """Forget the previous stream and reset the counters. A running fade-out still ends."""
        self.clear()
        self._leave_sound()
        self._played_until = 0
        self._interrupted = False
        self.gaps = 0
        self.concealed_frames = 0
        self._stretched_frames = 0
        self._rendered_frames = 0

    def clear(self) -> None:
        """Drop all buffered sound, for example because its play times are no longer valid."""
        self._ring: list[tuple[int, np.ndarray] | None] = [None] * RING_PACKETS
        self._anchor: tuple[int, int] | None = None

    def add(self, frame: int, play_time: int, samples: np.ndarray) -> None:
        """Store a packet. `samples` has one column per output."""
        if self._anchor is None or frame > self._anchor[0]:
            self._anchor = (frame, play_time)

        number = frame // PACKET_FRAMES
        stored = self._ring[number % RING_PACKETS]
        if stored is None or stored[0] <= number:
            self._ring[number % RING_PACKETS] = (number, samples)

    def render(self, play_time: int) -> np.ndarray:
        """Return the next block. `play_time` is when its first frame leaves the output."""
        block = None
        if self._position is not None:
            block = self._continue(play_time)
            if block is None:
                self._leave_sound()
                self._interrupted = True
                self.gaps += 1

        if block is None and len(self._tail) == 0:
            block = self._resume(play_time)

        if block is None:
            block = np.zeros((BLOCK_FRAMES, self._outputs), np.float32)
            block[: len(self._tail)] = self._tail[:BLOCK_FRAMES]
            self._tail = self._tail[BLOCK_FRAMES:]
            if self._interrupted:
                self.concealed_frames += BLOCK_FRAMES

        self._rendered_frames += BLOCK_FRAMES
        self._history = np.concatenate((self._history[BLOCK_FRAMES:], block))
        return block

    def take_rate_ppm(self) -> int:
        """Return how much the sound was stretched (+) or compressed (-) since the last call."""
        rate = int(1_000_000 * self._stretched_frames / max(self._rendered_frames, 1))
        self._stretched_frames = 0
        self._rendered_frames = 0
        return rate

    def _leave_sound(self) -> None:
        """Begin the fade-out: the last frames backwards, so that the signal continues without a step."""
        if self._position is not None:
            ramp = np.linspace(1, 0, FADE_FRAMES, dtype=np.float32)
            self._tail = self._history[::-1] * ramp[:, None]
        self._position = None

    def _frame_at(self, play_time: int) -> float | None:
        if self._anchor is None:
            return None
        frame, anchor_time = self._anchor
        return frame + (play_time - anchor_time) * SAMPLE_RATE / 1_000_000

    def _continue(self, play_time: int) -> np.ndarray | None:
        """Return the block at the current position, or None when sound is missing or the schedule jumped."""
        target = self._frame_at(play_time)
        if target is None or abs(target - self._position) > MAX_DRIFT_FRAMES:
            return None

        # Follow the schedule by squeezing one frame more or less into the block
        drift = target - self._position
        used = BLOCK_FRAMES + (1 if drift > 1 else -1 if drift < -1 else 0)
        source = self._read(self._position, max(used, BLOCK_FRAMES))
        if source is None:
            return None

        if used != BLOCK_FRAMES:
            at = np.arange(BLOCK_FRAMES) * used / BLOCK_FRAMES
            source = np.stack([np.interp(at, np.arange(len(source)), column) for column in source.T], axis=1)
            self._stretched_frames += BLOCK_FRAMES - used

        return self._play(source.astype(np.float32), used)

    def _resume(self, play_time: int) -> np.ndarray | None:
        """Return the first block after silence, or None when there is nothing to play yet."""
        target = self._frame_at(play_time)
        if target is None or round(target) < self._played_until:
            return None

        source = self._read(round(target), BLOCK_FRAMES)
        if source is None:
            return None

        self._position = round(target)
        self._faded_in = 0
        self._interrupted = False
        return self._play(source, BLOCK_FRAMES)

    def _play(self, block: np.ndarray, used: int) -> np.ndarray:
        self._position += used
        self._played_until = self._position
        if self._faded_in < FADE_FRAMES:
            ramp = (self._faded_in + np.arange(BLOCK_FRAMES, dtype=np.float32)) / FADE_FRAMES
            block = block * ramp[:, None]
            self._faded_in += BLOCK_FRAMES
        return block

    def _read(self, first: int, count: int) -> np.ndarray | None:
        """Return `count` frames from the buffer, or None unless all of them are there."""
        numbers = range(first // PACKET_FRAMES, (first + count - 1) // PACKET_FRAMES + 1)
        packets = [self._ring[number % RING_PACKETS] for number in numbers]
        if any(packet is None or packet[0] != number for packet, number in zip(packets, numbers)):
            return None

        offset = first - numbers[0] * PACKET_FRAMES
        return np.concatenate([samples for _, samples in packets])[offset : offset + count]
