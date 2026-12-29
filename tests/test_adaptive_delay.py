"""The delay that the sender finds by itself."""

import random

import numpy as np
import pytest
from simulation import OUTPUT_LEAD_US, Network
from uas.schedule import AdaptiveDelay
from uas.sender import Sender

ROUTER = b"router"
WINDOW_US = 10_000_000


@pytest.fixture
def short_window(monkeypatch):
    """Shorten the wait, because the simulation of several minutes takes long."""
    monkeypatch.setattr(AdaptiveDelay, "WINDOW_US", WINDOW_US)


def held_up(longest: int, start: int = 0):
    """Fast packets, and from `start` on some that take up to `longest` more."""
    generator = random.Random(1)
    return lambda time, box: 1000 + (
        generator.randrange(longest) if time >= start and generator.random() < 0.1 else 0
    )


def is_undisturbed(block: np.ndarray) -> bool:
    """Whether a block rises by about one per frame, like the test sound. Fades do not, except with small samples."""
    steps = np.diff(block[:, 0].astype(int))
    return block[0, 0] > 1000 and set(steps) <= {0, 1, 2} and steps.sum() >= 118


def test_delay_falls_in_a_fast_network_without_a_gap(short_window):
    network = Network(Sender(1, delay_us=None), held_up(8_000))
    box = network.add()
    network.run(WINDOW_US)
    assert network.sender.delay_us == AdaptiveDelay.FIRST_US
    network.run(WINDOW_US + 50_000_000)
    longest = 8_000 + OUTPUT_LEAD_US + AdaptiveDelay.RESERVE_US + AdaptiveDelay.HOLD_US
    assert 15_000 <= network.sender.delay_us <= longest
    assert box.connection.status.gaps == 0


def test_delay_rises_until_a_slow_network_has_no_gaps_and_falls_afterwards(short_window):
    slow = held_up(60_000, start=5_000_000)
    network = Network(Sender(1, delay_us=None), lambda time, box: slow(time, box) if time < 45_000_000 else 1000)
    box = network.add()
    network.run(30_000_000)
    gaps = box.connection.status.gaps
    assert gaps > 0
    network.run(45_000_000)
    assert 60_000 < network.sender.delay_us < 75_000
    assert box.connection.status.gaps == gaps
    network.run(45_000_000 + WINDOW_US - 1_000_000)
    assert network.sender.delay_us > 60_000
    network.run(45_000_000 + WINDOW_US + 25_000_000)
    assert network.sender.delay_us < 60_000


def test_single_stall_makes_the_delay_only_a_little_longer(short_window):
    stall = 8_000_000
    network = Network(
        Sender(1, delay_us=None), lambda time, box: max(1000, stall + 80_000 - time) if time >= stall else 1000
    )
    box = network.add()
    network.run(stall)
    before = network.sender.delay_us
    network.run(stall + WINDOW_US - 1_000_000)
    assert box.connection.status.gaps == 1
    after = network.sender.delay_us
    assert before + 5_000 < after < before + 11_000
    network.run(stall + WINDOW_US + 5_000_000)
    assert network.sender.delay_us < after


def test_pair_stays_in_step_while_the_delay_changes():
    # Only the second speaker is slow, and only from 5 s on
    slow = held_up(50_000, start=5_000_000)
    network = Network(Sender(1, delay_us=None), lambda time, box: slow(time, box) if box else 1000)
    for _ in range(2):
        network.add(ROUTER, clock_offset=123_456_789)
    network.run(5_000_000)
    before = network.sender.delay_us
    network.run(30_000_000)
    assert network.sender.delay_us > before + 10_000

    left, right = (
        {time: block[0, 0] for time, block in box.blocks if time > 1_000_000 and is_undisturbed(block)}
        for box in network.boxes
    )
    both = left.keys() & right.keys()
    assert len(both) > 0.9 * 29_000_000 / 2500
    assert max(abs(int(left[time]) - int(right[time])) for time in both) <= 2


def test_late_packets_of_a_speaker_with_a_short_way_do_not_count(short_window):
    # The slowest packets of the first speaker arrive like all packets of the second one, which sets the schedule
    quick = held_up(20_000)
    network = Network(Sender(1, delay_us=None), lambda time, box: 21_000 if box else quick(time, box))
    for _ in range(2):
        network.add(ROUTER)
    network.run(70_000_000)
    assert network.sender.delay_us == AdaptiveDelay.SHORTEST_US


def test_new_receiver_does_not_change_the_delay_at_once(short_window):
    network = Network(Sender(1, delay_us=None), lambda time, box: 1000)
    network.add()
    network.run(65_000_000)
    assert network.sender.delay_us == AdaptiveDelay.SHORTEST_US
    network.add()
    network.run(67_000_000)
    assert network.sender.delay_us == AdaptiveDelay.SHORTEST_US
    assert [box.connection.status.gaps for box in network.boxes] == [0, 0]


def test_long_output_is_known_from_the_start():
    network = Network(Sender(1, delay_us=None), held_up(20_000))
    long, short = network.add(output_lead_ms=70), network.add()
    network.run(10_000_000)
    assert 70_000 + AdaptiveDelay.FIRST_US <= network.sender.delay_us < 70_000 + AdaptiveDelay.FIRST_US + 1000
    assert [box.connection.status.gaps for box in (long, short)] == [0, 0]
    assert long.connection.status.packets_late == 0


def test_late_packets_make_a_delay_with_a_long_output_only_a_little_longer(short_window):
    network = Network(Sender(1, delay_us=None), held_up(60_000, start=5_000_000))
    network.add(output_lead_ms=70)
    network.run(60_000_000)
    assert 130_000 < network.sender.delay_us < 145_000


def test_chosen_delay_leaves_time_for_the_output():
    network = Network(Sender(1, delay_us=30_000))
    box = network.add(output_lead_ms=70)
    network.run(3_000_000)
    assert network.sender.delay_us == 70_000 + AdaptiveDelay.SHORTEST_US
    assert box.connection.status.gaps == 0


def test_chosen_delay_stays():
    network = Network(Sender(1, delay_us=30_000), held_up(60_000))
    network.add()
    network.run(10_000_000)
    assert network.sender.delay_us == 30_000


def report(delay: AdaptiveDelay, needed: int, start: int, end: int) -> None:
    """Give the rule ten reports per second, all with the same needed delay."""
    for now in range(start, end, 100_000):
        delay.add(needed, now)
        for _ in range(20):
            delay.move()


def test_delay_falls_only_after_three_minutes_without_a_problem():
    delay = AdaptiveDelay()
    report(delay, 0, 0, 100_000_000)
    assert delay.value == AdaptiveDelay.FIRST_US
    delay.add(60_000, 100_000_000)
    report(delay, 0, 100_100_000, 280_000_000)
    assert delay.value == 50_000
    report(delay, 0, 280_000_000, 290_000_000)
    assert 44_000 < delay.value < 46_000


def test_delay_keeps_its_limits():
    for needed, limit in ((0, AdaptiveDelay.SHORTEST_US), (900_000, AdaptiveDelay.LONGEST_US)):
        delay = AdaptiveDelay()
        report(delay, needed, 0, 300_000_000)
        assert delay.value == limit


def test_small_savings_do_not_move_the_delay():
    delay = AdaptiveDelay()
    report(delay, AdaptiveDelay.FIRST_US - AdaptiveDelay.RESERVE_US - AdaptiveDelay.HOLD_US, 0, 300_000_000)
    assert delay.value == AdaptiveDelay.FIRST_US
