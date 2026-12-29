import numpy as np
import pytest

from uas.packets import PACKET_FRAMES, Accept, Close, CloseReason, Reject, RejectReason, Status, parse
from uas.sender import ConnectionState, Sender, mix_matrix


class Peer:
    """The receiving end of a connection, played by the test."""

    def __init__(self, sender: Sender, **options):
        self.sent = []
        self.connection = sender.connect(lambda data: self.sent.append(parse(data)), 0, **options)

    def take(self):
        sent, self.sent = self.sent, []
        return sent

    def accept(self, sender: Sender, session: int, clock_id: bytes = bytes(6)) -> None:
        sender.tick(0)
        [message] = self.take()
        self.connection.receive(Accept(message.nonce, session, 1, clock_id, 2).pack(), 0)

    def report(self, session, received, frame, arrival, epoch=1, clock_id=bytes(6), now=0) -> None:
        status = Status(session, epoch, clock_id, frame, arrival, received, 0, 0, 0, 0, 0, 0, 2)
        self.connection.receive(status.pack(), now)


def silence(channels: int = 2) -> np.ndarray:
    return np.zeros((PACKET_FRAMES, channels), np.int16)


def test_repeats_open_and_gives_up_after_three_seconds():
    sender = Sender()
    peer = Peer(sender, part="stereo")
    for now in range(0, 3_200_000, 5000):
        sender.tick(now)
    opens = peer.take()
    assert len(opens) == 31 and len(set(opens)) == 1
    assert opens[0].channels == 2
    assert peer.connection.reason == "no answer"
    assert sender.connections == []


@pytest.mark.parametrize(
    "answer, reason",
    [
        (lambda nonce: Reject(nonce, RejectReason.FORMAT).pack(), "format"),
        (lambda nonce: b"UA\x03\x03" + Reject(nonce, RejectReason.VERSION).pack()[4:], "version 3"),
    ],
)
def test_reject_ends_the_connection(answer, reason):
    sender = Sender()
    peer = Peer(sender)
    sender.tick(0)
    [message] = peer.take()
    peer.connection.receive(answer(message.nonce ^ 1), 0)
    assert peer.connection.state is ConnectionState.OPENING
    peer.connection.receive(answer(message.nonce), 0)
    assert reason in peer.connection.reason


@pytest.mark.parametrize(
    "code, reason", [(CloseReason.TAKEN_OVER, "another sender took over"), (CloseReason.NO_SESSION, "connection lost")]
)
def test_close_from_the_receiver(code, reason):
    sender = Sender()
    peer = Peer(sender)
    peer.accept(sender, 5)
    peer.connection.receive(Close(6, code).pack(), 0)
    assert peer.connection.state is ConnectionState.STREAMING
    peer.connection.receive(Close(5, code).pack(), 0)
    assert peer.connection.reason == reason


def test_missing_status_ends_the_connection():
    sender = Sender()
    peer = Peer(sender)
    peer.accept(sender, 5)
    sender.tick(10_000_000)
    assert peer.connection.state is ConnectionState.STREAMING
    sender.write(silence(), 10_000_000)
    sender.tick(15_000_000)
    assert peer.connection.state is ConnectionState.STREAMING
    sender.tick(15_000_001)
    assert peer.connection.reason == "connection lost"


def test_close_is_sent_three_times():
    sender = Sender()
    peer = Peer(sender)
    peer.accept(sender, 5)
    peer.connection.close(0)
    for now in range(0, 100_000, 5000):
        sender.tick(now)
    assert peer.take() == [Close(5, CloseReason.STOPPED)] * 3
    assert sender.connections == []


def test_schedule_follows_the_slowest_receiver_of_a_clock_group():
    sender = Sender(delay_us=40_000)
    fast, slow, other = (Peer(sender) for _ in range(3))
    for session, (peer, clock_id) in enumerate(((fast, b"router"), (slow, b"router"), (other, bytes(6))), 1):
        peer.accept(sender, session, clock_id)
    sender.write(silence(), 0)
    assert [peer.take()[0].play_time for peer in (fast, slow, other)] == [0, 0, 0]
    for count in range(1, 4):
        fast.report(1, count, 0, 1000, clock_id=b"router")
        slow.report(2, count, 0, 3000, clock_id=b"router")
        other.report(3, count, 0, 900_000)
    sender.write(silence(), 0)
    assert [peer.take()[0].play_time for peer in (fast, slow, other)] == [48_000, 48_000, 945_000]


def test_schedule_moves_slowly_or_jumps():
    sender = Sender(delay_us=40_000)
    peer = Peer(sender)
    peer.accept(sender, 1)
    for count in range(1, 4):
        peer.report(1, count, 0, 10_000)

    def start() -> int:
        sender.write(silence(), 0)
        [message] = peer.take()
        return message.play_time - message.frame * 125 // 6

    assert start() == 50_000
    sender.delay_us = 41_000
    assert [start() for _ in range(4)] == [50_002, 50_005, 50_008, 50_010]
    sender.delay_us = 80_000
    assert start() == 90_000


def test_new_clock_epoch_is_measured_before_it_is_used():
    sender = Sender(delay_us=40_000)
    peer = Peer(sender)
    peer.accept(sender, 1)
    for count in range(1, 4):
        peer.report(1, count, 0, 10_000)
    sender.write(silence(), 0)
    assert peer.take()[0].play_time == 50_000
    for count in range(4, 7):
        sender.write(silence(), 0)
        peer.report(1, count, 0, 700_000, epoch=2)
    assert [m.play_time for m in peer.take()[1:]] == [0, 0]
    sender.write(silence(), 0)
    [message] = peer.take()
    assert (message.play_time - message.frame * 125 // 6, message.clock_epoch) == (740_000, 2)


def test_receivers_with_their_own_clocks_are_not_grouped():
    sender = Sender(delay_us=40_000)
    peers = [Peer(sender), Peer(sender)]
    for session, peer in enumerate(peers, 1):
        peer.accept(sender, session)
        for count in range(1, 4):
            peer.report(session, count, 0, session * 500_000)
    sender.write(silence(), 0)
    assert [peer.take()[0].play_time for peer in peers] == [540_000, 1_040_000]


def test_new_epoch_does_not_get_the_old_schedule_of_its_group():
    sender = Sender(delay_us=40_000)
    peers = [Peer(sender), Peer(sender)]
    for session, peer in enumerate(peers, 1):
        peer.accept(sender, session, b"router")
        for count in range(1, 4):
            peer.report(session, count, 0, 1000, clock_id=b"router")
    peers[0].report(1, 4, 0, 700_000, epoch=2, clock_id=b"router")
    sender.write(silence(), 0)
    assert [peer.take()[0].play_time for peer in peers] == [0, 41_000]


def test_overtaken_status_is_ignored():
    sender = Sender()
    peer = Peer(sender)
    peer.accept(sender, 1)
    peer.report(1, 10, 0, 1000)
    peer.report(1, 9, 0, 1, epoch=9)
    assert peer.connection.status.packets_received == 10


def test_parts_of_a_source():
    source = np.array([[100, 200, 300]], np.float32)
    assert (source @ mix_matrix("stereo", 3)).tolist() == [[100, 200]]
    assert (source @ mix_matrix("mono", 3)).tolist() == [[150]]
    assert (source @ mix_matrix("left", 3)).tolist() == [[100]]
    assert (source @ mix_matrix("right", 3)).tolist() == [[200]]
    assert (source @ mix_matrix("3", 3)).tolist() == [[300]]
    assert mix_matrix("right", 1).tolist() == [[1]]
    for bad in ("4", "0", "center"):
        with pytest.raises(ValueError):
            mix_matrix(bad, 3)


def test_volume_changes_with_a_ramp():
    sender = Sender()
    peer = Peer(sender, part="left")
    peer.accept(sender, 1)
    loud = np.full((PACKET_FRAMES, 2), 20000, np.int16)
    peer.connection.set_output("left", 0.5)
    for _ in range(2):
        sender.write(loud, 0)
    first, second = (np.frombuffer(m.samples, "<i2").astype(int) for m in peer.take())
    assert first[0] == 20000 and first[-1] == 10000 and np.abs(np.diff(first)).max() < 50
    assert np.all(second == 10000)
    with pytest.raises(ValueError):
        peer.connection.set_output("stereo", 1)
