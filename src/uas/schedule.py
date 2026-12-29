"""How a schedule follows the measured arrivals, and which delay it uses."""

from collections import deque

MAX_SLEW_US = 2.5  # per packet, 500 us per second
MAX_ERROR_US = 2000
LONGEST_DELAY_US = 150_000  # the buffer of a receiver holds 160 ms


def follow(start: float | None, wanted: int) -> float:
    """Return the next start of a schedule: close to `wanted` it moves slowly, otherwise it jumps."""
    if start is None or abs(wanted - start) > MAX_ERROR_US:
        return wanted
    return start + max(-MAX_SLEW_US, min(MAX_SLEW_US, wanted - start))


class AdaptiveDelay:
    """The common delay of all receivers: a little longer after every problem, shorter after minutes without one.

    The time that the outputs of the receivers need comes on top.
    """

    FIRST_US = 40_000
    SHORTEST_US = 15_000
    LONGEST_US = 100_000
    WINDOW_US = 180_000_000
    RESERVE_US = 5000
    STEP_US = 5000
    HOLD_US = 3000
    RISE_US = 10  # per packet, 2 ms per second
    FALL_US = 2.5  # per packet, 0.5 ms per second

    def __init__(self):
        self.value: float = self.FIRST_US
        self._target = self.FIRST_US
        self._needed: deque[tuple[int, float]] = deque()

    def add(self, needed: float, now: int) -> None:
        """Take the delay with which the slowest packet of a STATUS would just have been in time."""
        while self._needed and self._needed[0][0] < now - self.WINDOW_US:
            self._needed.popleft()
        if not self._needed:
            # Nothing is known about the network, so the delay in use has to prove itself for a whole window
            self._needed.append((now, self.value - self.RESERVE_US))
        # A single long stall must not make the delay much longer, but repeated ones add up
        self._needed.append((now, min(needed, self.value + self.STEP_US)))

        wanted = max(value for _, value in self._needed) + self.RESERVE_US
        wanted = min(max(wanted, self.SHORTEST_US), self.LONGEST_US)
        # Every change bends the sound a little, so small savings are not worth one
        if wanted > self._target or wanted < self._target - self.HOLD_US:
            self._target = wanted

    def move(self) -> None:
        """Go on towards the wanted delay. Call it once per packet."""
        self.value += max(-self.FALL_US, min(self.RISE_US, self._target - self.value))
