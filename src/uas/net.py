"""What both programs share."""

import socket
import time
import wave

import numpy as np

from .packets import SAMPLE_RATE


def clock() -> int:
    """Steady clock in microseconds."""
    return time.perf_counter_ns() // 1000


def local_address() -> str:
    """IPv4 address of the adapter that multicast uses. No packet is sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(("224.0.0.251", 5353))
        return probe.getsockname()[0]


def read_wav(path: str) -> np.ndarray:
    """Return the samples with one column per channel."""
    with wave.open(path, "rb") as file:
        if (file.getframerate(), file.getsampwidth()) != (SAMPLE_RATE, 2):
            raise SystemExit(f"{path} is not a WAV file with 48 kHz and 16 bit")
        data = np.frombuffer(file.readframes(file.getnframes()), "<i2")
        return data.reshape(-1, file.getnchannels())


def create_wav(path: str, channels: int) -> wave.Wave_write:
    file = wave.open(path, "wb")
    file.setnchannels(channels)
    file.setsampwidth(2)
    file.setframerate(SAMPLE_RATE)
    return file
