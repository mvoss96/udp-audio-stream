"""What both programs share."""

import socket
import time


def clock() -> int:
    """Steady clock in microseconds."""
    return time.perf_counter_ns() // 1000


def local_address() -> str:
    """IPv4 address of the adapter that multicast uses. No packet is sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(("224.0.0.251", 5353))
        return probe.getsockname()[0]
