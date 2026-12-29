import random
from dataclasses import replace

import numpy as np
import pytest

from uas.packets import (
    NO_ECHO,
    PACKET_FRAMES,
    PACKET_US,
    Accept,
    Audio,
    Close,
    CloseReason,
    Mic,
    Open,
    Reject,
    RejectReason,
    State,
    Status,
    parse,
)
from uas.receiver import Receiver
from uas.security import derive_keys, new_code, read_code, seal, unseal

A = ("192.0.2.1", 1000)
B = ("192.0.2.2", 2000)


def nonce(number: int) -> bytes:
    return number.to_bytes(16, "little")


class Bench:
    """A receiver whose answers are collected."""

    def __init__(self, **options):
        self.sent = []
        self.receiver = Receiver(lambda data, to: self.sent.append((parse(data), to)), **options)

    def give(self, message, address, now):
        self.receiver.receive(message if isinstance(message, bytes) else message.pack(), address, now)
        return self.take()

    def tick(self, now):
        self.receiver.tick(now)
        return self.take()

    def take(self):
        sent, self.sent = self.sent, []
        return sent

    def open(self, address=A, number=1, now=0, channels=1) -> int:
        answers = self.give(Open(nonce(number), channels=channels), address, now)
        return next(m.session for m, to in answers if isinstance(m, Accept) and to == address)

    def start(self, address=A, number=1, now=0) -> int:
        session = self.open(address, number, now)
        self.give(audio(session), address, now)
        return session


def audio(session, number=0, play_time=0, epoch=1, channels=1):
    return Audio(session, number * PACKET_FRAMES, play_time, epoch, channels, bytes(480 * channels))


def test_accepts_and_confirms_a_repeated_open():
    bench = Bench(clock_id=b"abcdef")
    [(first, _)] = bench.give(Open(nonce(7)), A, 0)
    [(second, _)] = bench.give(Open(nonce(7)), A, 100_000)
    assert first == second
    assert (first.nonce, first.clock_id, first.outputs, first.needs_code) == (nonce(7), b"abcdef", 2, 0)
    assert first.session != 0


def test_rejects_other_versions_and_formats():
    bench = Bench(outputs=1)
    foreign = b"UA\x02\x01" + Open(nonce(7)).pack()[4:]
    assert bench.give(foreign, A, 0) == [(Reject(nonce(7), RejectReason.VERSION), A)]
    assert bench.give(foreign[:20], A, 0) == [(Reject(nonce(7), RejectReason.VERSION), A)]
    n = nonce(7)
    for bad in (Open(n, channels=2), Open(n, channels=0), Open(n, 44100), Open(n, 48000, 480), Open(n, bits=24)):
        assert bench.give(bad, A, 0) == [(Reject(n, RejectReason.FORMAT), A)]


def test_no_answer_until_there_is_a_clock():
    bench = Bench(clock_id=None)
    assert bench.give(Open(nonce(7)), A, 0) == []
    bench.receiver.break_clock(b"abcdef")
    [(accept, _)] = bench.give(Open(nonce(7)), A, 0)
    assert accept.clock_id == b"abcdef"


def test_new_sender_takes_over_with_its_first_audio():
    bench = Bench()
    first = bench.start(A, 1)
    second = bench.open(B, 2, now=10_000)
    assert bench.tick(20_000) == []
    bench.give(audio(first, 1), A, 20_000)
    bench.give(audio(second), B, 30_000)
    answers = [answer for now in range(30_000, 100_000, 5000) for answer in bench.tick(now)]
    assert answers == [(Close(first, CloseReason.TAKEN_OVER), A)] * 3
    bench.give(audio(first, 2), A, 110_000)
    [(status, to)] = bench.tick(130_000)
    assert (status.session, status.packets_received, to) == (second, 1, B)


def test_stop_at_the_receiver_tells_the_sender():
    bench = Bench()
    bench.receiver.stop(0)
    session = bench.start()
    bench.receiver.stop(10_000)
    assert not bench.receiver.is_open
    bench.give(audio(session, 1), A, 15_000)
    assert not bench.receiver.is_open
    answers = [answer for now in range(10_000, 200_000, 5000) for answer in bench.tick(now)]
    assert answers == [(Close(session, CloseReason.TAKEN_OVER), A)] * 3


def test_tells_the_lead_of_its_output():
    [(accept, _)] = Bench(output_lead_ms=70).give(Open(nonce(1)), A, 0)
    assert accept.output_lead_ms == 70


def test_late_repetition_of_an_open_does_not_win_the_receiver_back():
    bench = Bench()
    bench.start(A, 1)
    second = bench.start(B, 2)
    bench.tick(50_000)
    bench.open(A, 1, now=60_000)
    assert bench.tick(100_000)[0][0].session == second


def test_forged_open_triggers_a_single_packet():
    bench = Bench()
    session = bench.open()
    assert all(bench.tick(now) == [] for now in range(0, 7_000_000, 5000))
    bench.give(audio(session), A, 7_000_000)
    assert not bench.receiver.is_open


def test_only_the_sender_of_the_session_counts():
    bench = Bench()
    session = bench.start(A)
    assert bench.give(audio(session, 1), B, 0) == []
    assert bench.give(audio(session + 1, 1), A, 0) == []
    assert bench.give(Close(session, 1), B, 0) == []
    assert bench.give(Close(session + 1, 1), A, 0) == []
    assert bench.receiver.is_open
    assert bench.tick(100_000)[0][0].packets_received == 1
    bench.give(Close(session, 1), A, 0)
    assert not bench.receiver.is_open


def test_session_ends_after_five_silent_seconds():
    bench = Bench()
    session = bench.start()
    bench.give(audio(session), A, 1_000_000)
    bench.tick(6_000_000)
    assert bench.receiver.is_open
    bench.tick(6_000_001)
    assert not bench.receiver.is_open


def test_status_reports_the_fastest_packet():
    bench = Bench()
    session = bench.open()
    for number, late in enumerate((900, 300, 700)):
        bench.give(audio(session, number), A, 50_000 + number * PACKET_US + late)
    [(status, _)] = bench.tick(151_000)
    assert (status.echo_frame, status.echo_rx_time) == (PACKET_FRAMES, 55_300)
    assert (status.packets_received, status.state) == (3, State.OPEN)
    [(empty, _)] = bench.tick(251_000)
    assert empty.echo_frame == NO_ECHO


@pytest.mark.parametrize(
    "message, is_counted",
    [
        (lambda s: audio(s, play_time=0), True),
        (lambda s: audio(s, play_time=1_030_000, epoch=2), True),
        (lambda s: audio(s, play_time=9_000_000), True),
        (lambda s: audio(s, play_time=-5_000_000), True),
        (lambda s: audio(s, play_time=1_030_000, channels=2), False),
        (lambda s: Audio(s, 7, 1_030_000, 1, 1, bytes(480)), False),
    ],
)
def test_unplayable_audio(message, is_counted):
    bench = Bench()
    session = bench.open()
    bench.give(audio(session, 1), A, 1_000_000)
    bench.give(message(session), A, 1_000_000)
    [(status, _)] = bench.tick(1_100_000)
    assert status.packets_received == 1 + is_counted
    assert status.state == State.OPEN


def test_counts_late_packets_and_reports_the_margin():
    bench = Bench()
    session = bench.open()
    bench.receiver.render(1_005_000, 1_000_000)
    bench.give(audio(session, 1, play_time=1_004_000), A, 1_000_000)
    bench.give(audio(session, 2, play_time=1_030_000), A, 1_000_000)
    [(status, _)] = bench.tick(1_100_000)
    assert (status.packets_late, status.min_margin_us, status.state) == (1, -1000, State.PLAYING)


def test_clock_break_makes_old_play_times_unplayable():
    bench = Bench(clock_id=b"abcdef")
    session = bench.open()
    bench.receiver.break_clock(b"ghijkl")
    bench.give(audio(session, 0, 1_030_000, epoch=1), A, 1_000_000)
    [(status, _)] = bench.tick(1_100_000)
    assert (status.clock_epoch, status.clock_id, status.state) == (2, b"ghijkl", State.OPEN)
    bench.give(audio(session, 1, 1_130_000, epoch=2), A, 1_100_000)
    assert bench.tick(1_200_000)[0][0].state == State.PLAYING


def test_one_channel_plays_on_both_outputs_within_the_gain_limit():
    bench = Bench(outputs=2, max_gain=0.5)
    session = bench.open()
    for number in range(4):
        sound = np.full(PACKET_FRAMES, 30000, "<i2").tobytes()
        packet = Audio(session, number * PACKET_FRAMES, 1_020_000 + number * PACKET_US, 1, 1, sound)
        bench.give(packet, A, 1_000_000)
    blocks = [bench.receiver.render(1_020_000 + i * 2500, 1_015_000) for i in range(8)]
    assert np.all(blocks[-1] == 15000)
    assert blocks[-1].shape == (120, 2)


def test_random_packets_do_no_harm():
    bench = Bench()
    session = bench.start()
    generator = random.Random(1)
    for length in range(1501):
        body = generator.randbytes(length)
        for data in (body, b"UA\x01" + body, b"UA\x01\x05" + session.to_bytes(4, "little") + body):
            bench.give(data, A, length * 10)
    assert bench.receiver.is_open


class CodeBench(Bench):
    """A receiver with a code and a sender that knows it."""

    def __init__(self, **options):
        self.code = new_code()
        super().__init__(outputs=1, code=self.code, **options)

    def handshake(self, address=A, number=1, now=0, wants_mic=0):
        message = Open(nonce(number), wants_mic=wants_mic)
        [(accept, _)] = self.give(message, address, now)
        keys = derive_keys(read_code(self.code), message.nonce, accept.receiver_nonce)
        assert accept.needs_code and unseal(keys[1], accept, context=message.pack())
        return accept.session, *keys


def test_protected_sound_is_played():
    bench = CodeBench()
    session, from_sender, from_receiver = bench.handshake()
    sound = np.full(PACKET_FRAMES, 1000, "<i2").tobytes()
    for number in range(4):
        packet = Audio(session, number * PACKET_FRAMES, 20_000 + number * PACKET_US, 1, 1, sound)
        sealed = seal(from_sender, packet)
        assert sealed.samples != sound
        bench.give(sealed, A, 0)
    blocks = [bench.receiver.render(20_000 + i * 2500, 15_000) for i in range(8)]
    assert np.all(blocks[-1] == 1000)
    statuses = [bench.tick(now)[0][0] for now in (100_000, 200_000)]
    assert [status.number for status in statuses] == [0, 1]
    assert all(unseal(from_receiver, status) for status in statuses)


@pytest.mark.parametrize("attack", ["no code", "wrong code", "changed samples", "changed play time", "other direction"])
def test_forged_audio_neither_plays_nor_takes_over(attack):
    bench = CodeBench()
    running, running_key, _ = bench.handshake(A, 1)
    bench.give(seal(running_key, audio(running)), A, 0)
    session, from_sender, from_receiver = bench.handshake(B, 2)
    good = seal(from_sender, audio(session))
    forged = {
        "no code": audio(session),
        "wrong code": seal(derive_keys(read_code(new_code()), nonce(2), nonce(3))[0], audio(session)),
        "changed samples": replace(good, samples=b"\x01" + good.samples[1:]),
        "changed play time": replace(good, play_time=1),
        "other direction": seal(from_receiver, audio(session)),
    }[attack]
    bench.give(forged, B, 50_000)
    assert bench.tick(100_000)[0][0].session == running
    bench.give(good, B, 150_000)
    assert Close.TYPE in [message.TYPE for message, _ in bench.tick(150_000)]


def test_recorded_session_cannot_be_replayed():
    bench = CodeBench()
    session, from_sender, _ = bench.handshake()
    recorded = seal(from_sender, audio(session))
    bench.give(recorded, A, 0)
    bench.give(seal(from_sender, Close(session, CloseReason.STOPPED)), A, 0)
    assert not bench.receiver.is_open
    again, *_ = bench.handshake(now=10_000)
    bench.give(recorded, A, 20_000)
    bench.give(replace(recorded, session=again), A, 20_000)
    assert not bench.receiver.is_open


def test_every_session_has_new_random_bytes():
    bench = CodeBench()
    accepts = [bench.give(Open(nonce(1)), address, 0)[0][0] for address in (A, B, A)]
    assert len({accept.receiver_nonce for accept in accepts}) == 3


def test_displaced_sender_gets_a_close_it_can_check():
    bench = CodeBench()
    first, first_key, first_receiver_key = bench.handshake(A, 1)
    bench.give(seal(first_key, audio(first)), A, 0)
    second, second_key, _ = bench.handshake(B, 2)
    bench.give(seal(second_key, audio(second)), B, 0)
    [(close, to)] = bench.tick(0)
    assert (close.session, close.reason, to) == (first, CloseReason.TAKEN_OVER, A)
    assert unseal(first_receiver_key, close)


def test_forged_close_is_ignored():
    bench = CodeBench()
    session, from_sender, _ = bench.handshake()
    bench.give(seal(from_sender, audio(session)), A, 0)
    bench.give(Close(session, CloseReason.STOPPED), A, 0)
    assert bench.receiver.is_open


def test_empty_code_is_an_error():
    with pytest.raises(ValueError):
        Bench(code="")


def record(bench, capture_time=0):
    bench.receiver.record(np.full(PACKET_FRAMES, 1000, np.int16), capture_time)
    return bench.take()


def test_microphone_is_sent_encrypted_to_the_running_sender():
    bench = CodeBench(has_mic=True)
    session, from_sender, from_receiver = bench.handshake(wants_mic=1)
    assert record(bench) == []
    bench.give(seal(from_sender, audio(session)), A, 0)
    sent = [answer for number in range(2) for answer in record(bench, 7000 + number * PACKET_US)]
    assert [(type(message), to) for message, to in sent] == [(Mic, A)] * 2
    assert [(message.frame, message.capture_time) for message, _ in sent] == [(0, 7000), (240, 12000)]
    clear = np.full(PACKET_FRAMES, 1000, "<i2").tobytes()
    assert all(message.samples != clear for message, _ in sent)
    assert all(unseal(from_receiver, message).samples == clear for message, _ in sent)


def test_microphone_is_silent_when_nobody_asked():
    bench = CodeBench(has_mic=True)
    session, from_sender, _ = bench.handshake(wants_mic=0)
    bench.give(seal(from_sender, audio(session)), A, 0)
    assert not bench.receiver.is_recording
    assert record(bench) == []


def test_nobody_listens_without_the_code():
    bench = CodeBench(has_mic=True)
    session, *_ = bench.handshake(wants_mic=1)
    bench.give(audio(session), A, 0)
    assert record(bench) == []


def test_microphone_stops_with_the_session_and_when_another_sender_takes_over():
    bench = CodeBench(has_mic=True)
    first, first_key, _ = bench.handshake(A, 1, wants_mic=1)
    bench.give(seal(first_key, audio(first)), A, 0)
    second, second_key, _ = bench.handshake(B, 2, wants_mic=0)
    assert [to for _, to in record(bench)] == [A]
    bench.give(seal(second_key, audio(second)), B, 0)
    assert record(bench) == []
    third, third_key, _ = bench.handshake(A, 3, wants_mic=1)
    bench.give(seal(third_key, audio(third)), A, 0)
    assert len(record(bench)) == 1
    bench.give(seal(third_key, Close(third, CloseReason.STOPPED)), A, 0)
    assert record(bench) == []


def test_microphone_that_does_not_exist_is_refused():
    for bench, wanted in ((CodeBench(), 1), (Bench(outputs=1), 1), (CodeBench(has_mic=True), 2)):
        message = Open(nonce(1), wants_mic=wanted)
        assert bench.give(message, A, 0) == [(Reject(nonce(1), RejectReason.FORMAT), A)]


def test_open_receiver_cannot_have_a_microphone():
    with pytest.raises(ValueError):
        Bench(has_mic=True)
