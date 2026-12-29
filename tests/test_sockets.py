"""Both programs' loops over real UDP sockets on this computer."""

import socket
import threading

import numpy as np
import pytest

from uas.net import create_wav, read_wav
from uas.receive import packets_of, run
from uas.receiver import Receiver
from uas.security import new_code
from uas.send import Link, play
from uas.sender import Sender


def assert_unchanged(sent: np.ndarray, received: np.ndarray) -> None:
    """Compare pieces of 5 ms, without the start and the end.

    Following the clock changes one block in 42 ms at most, so at least three quarters of the pieces stay exact.
    """
    found = received.tobytes()
    pieces = [sent[start : start + 240].tobytes() in found for start in range(24000, 84000, 240)]
    assert sum(pieces) >= 0.7 * len(pieces)


@pytest.mark.parametrize("code", [None, new_code()], ids=["open", "with code"])
def test_sound_arrives_unchanged_over_loopback(code):
    noise = np.random.default_rng(1).integers(-9000, 9000, (48000 * 2, 2)).astype(np.int16)
    blocks = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        receiver = Receiver(lambda data, to: sock.sendto(data, to), outputs=2, code=code)
        thread = threading.Thread(target=run, args=(sock, receiver, blocks.append, True), daemon=True)
        thread.start()
        sender = Sender(2, delay_us=100_000)
        link = Link(sender, "test", sock.getsockname(), "stereo", 1.0, code)
        play(sender, [link], noise)
        thread.join(2)

    assert not thread.is_alive()
    assert link.connection.reason == "stopped"
    assert_unchanged(noise, np.concatenate(blocks))


def test_nobody_listens():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        address = sock.getsockname()
    sender = Sender()
    link = Link(sender, "test", address, "mono", 1.0)
    play(sender, [link], np.zeros((4800, 2), np.int16))
    assert link.connection.reason == "no answer"


def test_microphone_arrives_unchanged_over_loopback(tmp_path):
    voice = np.random.default_rng(2).integers(-9000, 9000, (48000 * 2, 1)).astype(np.int16)
    code = new_code()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        receiver = Receiver(lambda data, to: sock.sendto(data, to), outputs=1, code=code, has_mic=True)
        arguments = (sock, receiver, lambda block: None, True, packets_of(voice))
        thread = threading.Thread(target=run, args=arguments, daemon=True)
        thread.start()
        sender = Sender(1, delay_us=100_000)
        with create_wav(str(tmp_path / "mic.wav"), 1) as recording:
            link = Link(sender, "test", sock.getsockname(), "mono", 1.0, code, recording)
            play(sender, [link], np.zeros((48000 * 2, 1), np.int16))
        thread.join(2)

    assert_unchanged(voice, read_wav(str(tmp_path / "mic.wav")))
