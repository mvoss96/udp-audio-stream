"""Both programs' loops over real UDP sockets on this computer."""

import socket
import threading

import numpy as np
import pytest

from uas.receive import run
from uas.receiver import Receiver
from uas.security import new_code
from uas.send import Link, play
from uas.sender import Sender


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
    received = np.concatenate(blocks).tobytes()
    assert noise[48000:52800].tobytes() in received


def test_nobody_listens():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        address = sock.getsockname()
    sender = Sender()
    link = Link(sender, "test", address, "mono", 1.0)
    play(sender, [link], np.zeros((4800, 2), np.int16))
    assert link.connection.reason == "no answer"
