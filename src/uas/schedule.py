"""How a schedule follows the measured arrivals. Used once per packet, for both directions of the sound."""

MAX_SLEW_US = 2.5  # per packet, 500 us per second
MAX_ERROR_US = 2000


def follow(start: float | None, wanted: int) -> float:
    """Return the next start of a schedule: close to `wanted` it moves slowly, otherwise it jumps."""
    if start is None or abs(wanted - start) > MAX_ERROR_US:
        return wanted
    return start + max(-MAX_SLEW_US, min(MAX_SLEW_US, wanted - start))
