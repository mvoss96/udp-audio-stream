"""The ESPHome receiver, compiled for this computer, with the interface of uas.receiver.Receiver."""

import ctypes
import ipaddress
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from uas.packets import NO_CLOCK
from uas.playout import BLOCK_FRAMES
from uas.security import read_code

ROOT = Path(__file__).parents[1]
SEND = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint16)


def build(folder: Path) -> ctypes.CDLL:
    """Compile the receiver to a library. Needs g++ and Mbed TLS."""
    component = ROOT / "esphome" / "components" / "udp_audio_stream"
    sources = [component / name for name in ("playout.cpp", "receiver.cpp", "security.cpp")]
    library = folder / "receiver.dll"
    options = ["-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror", "-shared", "-static", "-fPIC"]
    command = [shutil.which("g++"), *options, "-I", component, "-o", library, ROOT / "tests" / "cpp_receiver.cpp"]
    subprocess.run([*command, *sources, "-lmbedcrypto"], check=True)

    dll = ctypes.CDLL(str(library))
    pointer, time = ctypes.c_void_p, ctypes.c_int64
    dll.receiver_new.argtypes = [SEND, ctypes.c_int, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_uint16]
    dll.receiver_new.restype = pointer
    dll.receiver_delete.argtypes = [pointer]
    dll.receiver_receive.argtypes = [
        pointer, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint16, time
    ]  # fmt: skip
    dll.receiver_stop.argtypes = [pointer, time]
    dll.receiver_tick.argtypes = [pointer, time]
    dll.receiver_render.argtypes = [pointer, time, time, pointer]
    dll.receiver_break_clock.argtypes = [pointer, ctypes.c_char_p]
    dll.receiver_is_open.argtypes = [pointer]
    dll.receiver_is_open.restype = ctypes.c_bool
    return dll


class CppReceiver:
    dll: ctypes.CDLL

    def __init__(
        self, send, outputs=2, clock_id=NO_CLOCK, max_gain=1.0, code=None, has_mic=False, output_lead_ms=0
    ):
        if has_mic:
            pytest.skip("the ESPHome receiver has no microphone")
        self._outputs = outputs

        def forward(data, size, ip, port):
            send(ctypes.string_at(data, size), (str(ipaddress.ip_address(ip)), port))

        self._send = SEND(forward)  # must live as long as the receiver
        code = read_code(code) if code is not None else ""
        self._receiver = self.dll.receiver_new(
            self._send, outputs, round(max_gain * 65536), code.encode(), output_lead_ms
        )
        if clock_id is not None:
            self.break_clock(clock_id)

    def __del__(self):
        if receiver := getattr(self, "_receiver", None):
            self.dll.receiver_delete(receiver)

    @property
    def is_open(self) -> bool:
        return self.dll.receiver_is_open(self._receiver)

    is_recording = False

    def receive(self, data, address, now):
        ip = int(ipaddress.ip_address(address[0]))
        self.dll.receiver_receive(self._receiver, data, len(data), ip, address[1], now)

    def stop(self, now):
        self.dll.receiver_stop(self._receiver, now)

    def tick(self, now):
        self.dll.receiver_tick(self._receiver, now)

    def render(self, play_time, now):
        block = np.zeros((BLOCK_FRAMES, self._outputs), np.int16)
        self.dll.receiver_render(self._receiver, play_time, now, block.ctypes.data)
        return block

    def break_clock(self, clock_id=NO_CLOCK):
        self.dll.receiver_break_clock(self._receiver, clock_id)
