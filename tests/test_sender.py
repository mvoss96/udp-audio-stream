from dataclasses import replace

import numpy as np
import pytest

from uas.packets import PACKET_FRAMES, Accept, Close, CloseReason, Mic, Reject, RejectReason, Status, parse
from uas.security import derive_keys, new_code, read_code, seal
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
        self.connection.receive(Accept(message.nonce, bytes(16), session, 1, clock_id, 2, 0).pack(), 0)

    def report(self, session, received, frame, arrival, epoch=1, clock_id=bytes(6), now=0) -> None:
        status = Status(session, epoch, clock_id, frame, arrival, received, 0, 0, 0, 0, 0, 0, 2, received)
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
    peer.connection.receive(answer(bytes(16)), 0)
    assert peer.connection.state is ConnectionState.OPENING
    peer.connection.receive(answer(message.nonce), 0)
    assert reason in peer.connection.reason


def test_close_from_the_receiver():
    sender = Sender()
    peer = Peer(sender)
    peer.accept(sender, 5)
    peer.connection.receive(Close(6, CloseReason.TAKEN_OVER).pack(), 0)
    assert peer.connection.state is ConnectionState.STREAMING
    peer.connection.receive(Close(5, CloseReason.TAKEN_OVER).pack(), 0)
    assert peer.connection.reason == "the receiver was stopped or taken over"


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
    peer.report(1, 4, 0, 9_000)
    assert [start() for _ in range(4)] == [49_998, 49_995, 49_992, 49_990]
    peer.report(1, 5, 0, 5_000)
    assert start() == 45_000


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


def answer_with_code(code: str, message, needs_code: int = 1) -> tuple[Accept, object]:
    """Return the ACCEPT of a receiver with this code and its key."""
    _, from_receiver = derive_keys(read_code(code), message.nonce, bytes(16))
    accept = Accept(message.nonce, bytes(16), 5, 1, bytes(6), 2, needs_code)
    return seal(from_receiver, accept, context=message.pack()), from_receiver


@pytest.mark.parametrize(
    "own, needs_code, reason",
    [(None, 1, "the receiver needs a code"), ("same", 0, "the receiver has no code"), ("other", 1, "wrong code")],
)
def test_codes_that_do_not_fit(own, needs_code, reason):
    code = new_code()
    sender = Sender()
    peer = Peer(sender, code={"same": code, "other": new_code()}.get(own))
    sender.tick(0)
    [message] = peer.take()
    peer.connection.receive(answer_with_code(code, message, needs_code)[0].pack(), 0)
    assert peer.connection.reason == reason
    sender.write(silence(), 0)
    assert peer.take() == []


def test_changed_accept_is_not_trusted():
    code = new_code()
    sender = Sender()
    peer = Peer(sender, code=code)
    sender.tick(0)
    [message] = peer.take()
    accept, _ = answer_with_code(code, message)
    peer.connection.receive(replace(accept, clock_epoch=2).pack(), 0)
    assert peer.connection.state is ConnectionState.CLOSED


def test_forged_messages_from_the_receiver_are_ignored():
    code = new_code()
    sender = Sender()
    peer = Peer(sender, code=code)
    sender.tick(0)
    [message] = peer.take()
    accept, key = answer_with_code(code, message)
    peer.connection.receive(accept.pack(), 0)
    status = Status(5, 1, bytes(6), 0, 1000, 1, 0, 0, 0, 0, 0, 0, 2, 0)
    peer.connection.receive(Close(5, CloseReason.TAKEN_OVER).pack(), 0)
    peer.connection.receive(status.pack(), 0)
    assert peer.connection.state is ConnectionState.STREAMING
    assert peer.connection.status is None
    peer.connection.receive(seal(key, status).pack(), 0)
    assert peer.connection.status.packets_received == 1
    peer.connection.receive(seal(key, Close(5, CloseReason.TAKEN_OVER)).pack(), 0)
    assert peer.connection.reason == "the receiver was stopped or taken over"


def test_microphone_needs_a_code():
    with pytest.raises(ValueError):
        Peer(Sender(), with_microphone=True)


def test_only_genuine_microphone_sound_is_used():
    code = new_code()
    sender = Sender()
    peer = Peer(sender, code=code, with_microphone=True)
    sender.tick(0)
    [message] = peer.take()
    assert message.wants_mic == 1
    accept, key = answer_with_code(code, message)
    peer.connection.receive(accept.pack(), 0)
    heard = []
    peer.connection.microphone.receive = lambda message, now: heard.append(message)
    genuine = Mic(5, 0, 0, 1, 1, b"\x05\x00" * 240)
    peer.connection.receive(genuine.pack(), 0)
    peer.connection.receive(seal(key, replace(genuine, session=6)).pack(), 0)
    peer.connection.receive(seal(key, replace(genuine, frame=7)).pack(), 0)
    assert heard == []
    peer.connection.receive(seal(key, genuine).pack(), 0)
    assert [message.samples for message in heard] == [genuine.samples]


def test_microphone_sound_that_was_not_requested_is_ignored():
    code = new_code()
    sender = Sender()
    peer = Peer(sender, code=code)
    sender.tick(0)
    accept, key = answer_with_code(code, peer.take()[0])
    peer.connection.receive(accept.pack(), 0)
    peer.connection.receive(seal(key, Mic(5, 0, 0, 1, 1, bytes(480))).pack(), 0)
    assert peer.connection.microphone is None
