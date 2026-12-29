import random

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
    Open,
    Reject,
    RejectReason,
    State,
    Status,
    parse,
)
from uas.receiver import Receiver

A = ("192.0.2.1", 1000)
B = ("192.0.2.2", 2000)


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

    def open(self, address=A, nonce=1, now=0, channels=1) -> int:
        answers = self.give(Open(nonce, channels=channels), address, now)
        return next(m.session for m, to in answers if isinstance(m, Accept) and to == address)


def audio(session, number=0, play_time=0, epoch=1, channels=1):
    return Audio(session, number * PACKET_FRAMES, play_time, epoch, channels, bytes(480 * channels))


def test_accepts_and_confirms_a_repeated_open():
    bench = Bench(clock_id=b"abcdef")
    [(first, _)] = bench.give(Open(7), A, 0)
    [(second, _)] = bench.give(Open(7), A, 100_000)
    assert first == second
    assert (first.nonce, first.clock_id, first.outputs) == (7, b"abcdef", 2)
    assert first.session != 0


def test_rejects_other_versions_and_formats():
    bench = Bench(outputs=1)
    foreign = b"UA\x02\x01" + Open(7).pack()[4:]
    assert bench.give(foreign, A, 0) == [(Reject(7, RejectReason.VERSION), A)]
    assert bench.give(foreign[:12], A, 0) == [(Reject(7, RejectReason.VERSION), A)]
    for bad in (Open(7, channels=2), Open(7, channels=0), Open(7, 44100), Open(7, 48000, 480), Open(7, bits=24)):
        assert bench.give(bad, A, 0) == [(Reject(7, RejectReason.FORMAT), A)]
    assert not bench.receiver.is_open


def test_no_answer_until_there_is_a_clock():
    bench = Bench(clock_id=None)
    assert bench.give(Open(7), A, 0) == []
    bench.receiver.break_clock(b"abcdef")
    [(accept, _)] = bench.give(Open(7), A, 0)
    assert accept.clock_id == b"abcdef"


def test_newest_sender_wins_and_the_loser_cannot_return_by_repetition():
    bench = Bench()
    first = bench.open(A, 1)
    second = bench.open(B, 2, now=10_000)
    closes = [answer for now in range(10_000, 100_000, 5000) for answer in bench.tick(now)]
    assert closes == [(Close(first, CloseReason.TAKEN_OVER), A)] * 3
    assert bench.give(Open(1), A, 200_000) == []
    assert bench.give(Open(3), A, 300_000)[0][0].session not in (first, second)


def test_forged_open_triggers_a_single_packet():
    bench = Bench()
    assert len(bench.give(Open(1), A, 0)) == 1
    assert all(bench.tick(now) == [] for now in range(0, 7_000_000, 5000))
    assert not bench.receiver.is_open


def test_unknown_session_is_reported_once_per_second():
    bench = Bench()
    answers = [a for now in range(0, 2_500_000, 5000) for a in bench.give(audio(99), A, now)]
    assert answers == [(Close(99, CloseReason.NO_SESSION), A)] * 3


def test_only_the_sender_of_the_session_counts():
    bench = Bench()
    session = bench.open(A)
    assert bench.give(audio(session), B, 0) == []
    assert bench.give(Close(session, 1), B, 0) == []
    assert bench.give(Close(session + 1, 1), A, 0) == []
    assert bench.receiver.is_open
    assert bench.tick(200_000) == []
    bench.give(Close(session, 1), A, 0)
    assert not bench.receiver.is_open


def test_session_ends_after_five_silent_seconds():
    bench = Bench()
    session = bench.open()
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
    session = bench.open()
    generator = random.Random(1)
    for length in range(1501):
        body = generator.randbytes(length)
        for data in (body, b"UA\x01" + body, b"UA\x01\x05" + session.to_bytes(4, "little") + body):
            bench.give(data, A, length * 10)
    assert bench.receiver.is_open
