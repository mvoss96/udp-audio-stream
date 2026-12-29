"""Sender and receivers together over a simulated network."""

import random

from simulation import OUTPUT_LEAD_US, RAMP_US, Box, Network
from uas.playout import BLOCK_US
from uas.security import new_code
from uas.sender import ConnectionState, Sender

ROUTER = b"router"


def jitter(seed: int, longest: int = 15_000):
    """Mostly fast packets, some of them held up."""
    generator = random.Random(seed)
    return lambda time, box: 1000 + (generator.randrange(longest) if generator.random() < 0.3 else 0)


def delays_of(box: Box, start: int, end: int, of_microphone: bool = False) -> list[float]:
    """Time from writing to playing, for every undisturbed block of the test sound."""
    frames = box.frames_at(start, end, of_microphone)
    # The block in which the test sound starts again is not counted as undisturbed
    assert len(frames) >= 0.98 * (end - start) / BLOCK_US, "sound is missing"
    return [(time - frame * 125 / 6) % RAMP_US for frame, time in frames]


def spread(network: Network, start: int, end: int) -> int:
    """Largest difference between the moments at which two receivers play the same frame, in microseconds."""
    delays = [delay for box in network.boxes for delay in delays_of(box, start, end)]
    return round(max(delays) - min(delays))


def test_two_receivers_with_a_shared_clock_play_together():
    network = Network(Sender(1), jitter(1))
    for code in (None, new_code()):
        network.add(ROUTER, clock_offset=123_456_789, code=code)
    network.run(10_000_000)
    assert [box.connection.status.gaps for box in network.boxes] == [0, 0]
    assert spread(network, 1_000_000, 10_000_000) <= 42


def test_sound_starts_within_half_a_second_and_after_the_delay():
    network = Network(Sender(1, delay_us=40_000))
    box = network.add()
    network.run(3_000_000)
    assert next(time for time, block in box.blocks if block.any()) < 500_000
    assert all(abs(delay - 41_000) < 50 for delay in delays_of(box, 1_000_000, 3_000_000))


def test_receiver_clock_that_runs_wrong_is_followed():
    for ppm in (100, -100):
        network = Network(Sender(1), jitter(2))
        box = network.add(clock_offset=5_000_000, clock_ppm=ppm)
        network.run(30_000_000)
        assert box.connection.status.gaps == 0
        assert box.connection.status.packets_late == 0


def test_stopping_ends_a_protected_session_at_once():
    network = Network(Sender(1))
    box = network.add(code=new_code())
    network.run(1_000_000)
    assert box.receiver.is_open
    box.connection.close(network.time)
    network.run(1_020_000)
    assert not box.receiver.is_open


def test_receiver_joins_a_running_group_at_once():
    network = Network(Sender(1), jitter(3))
    network.add(ROUTER)
    network.run(3_000_000)
    second = network.add(ROUTER)
    network.run(6_000_000)
    assert next(time for time, block in second.blocks if block.any()) < 3_100_000
    assert network.boxes[0].connection.status.gaps == 0
    assert spread(network, 4_000_000, 6_000_000) <= 42


def test_lost_packets_make_short_gaps():
    network = Network(Sender(1), lambda time, box: None if time > 1_000_000 and time % 1_000_000 == 0 else 1000)
    box = network.add()
    network.run(6_500_000)
    assert box.connection.status.gaps == 5
    # A lost packet covers two blocks, or three when it does not start with a block
    assert 5 * 240 <= box.connection.status.concealed_frames <= 5 * 360


def test_stall_longer_than_the_delay_is_not_caught_up():
    network = Network(Sender(1), lambda time, box: max(1000, 2_100_000 - time) if time >= 2_000_000 else 1000)
    box = network.add()
    network.run(5_000_000)
    assert box.connection.status.gaps == 1
    assert box.connection.status.packets_late > 0
    delays = delays_of(box, 1_500_000, 2_000_000) + delays_of(box, 3_000_000, 4_000_000)
    assert max(delays) - min(delays) <= 42


def test_source_that_hangs_keeps_the_timeline():
    network = Network(Sender(1))
    box = network.add()
    network.run(2_000_000)
    network.is_sending = False
    network.run(2_500_000)
    network.is_sending = True
    network.skip(100)
    network.run(4_000_000)
    assert box.connection.status.gaps == 1
    delays = delays_of(box, 1_500_000, 2_000_000) + delays_of(box, 3_000_000, 4_000_000)
    assert max(delays) - min(delays) <= 42


def test_clock_break_recovers():
    network = Network(Sender(1))
    box = network.add(ROUTER)
    network.run(2_000_000)
    box.clock_offset += 50_000_000
    box.receiver.break_clock(ROUTER)
    network.run(4_000_000)
    assert box.connection.status.gaps == 1
    silent = [time for time, block in box.blocks if 2_100_000 < time and not block.any()]
    assert silent[-1] < 2_700_000


def test_long_break_ends_the_session_on_both_sides():
    network = Network(Sender(1), lambda time, box: None if time > 1_000_000 else 1000)
    box = network.add()
    network.run(6_500_000)
    assert not box.receiver.is_open
    # The last STATUS left just before the receiver gave up
    network.run(11_500_000)
    assert box.connection.state is ConnectionState.CLOSED


def test_output_lead_reduces_the_margin():
    network = Network(Sender(1, delay_us=40_000))
    box = network.add()
    network.run(3_000_000)
    assert abs(box.connection.status.min_margin_us - (40_000 - OUTPUT_LEAD_US)) <= 1


def test_microphone_arrives_without_gaps_and_with_the_chosen_delay():
    network = Network(Sender(1, delay_us=40_000), jitter(4))
    box = network.add(code=new_code(), with_microphone=True)
    network.run(5_000_000)
    assert box.connection.microphone.gaps == 0
    delays = delays_of(box, 1_000_000, 5_000_000, of_microphone=True)
    assert max(delays) - min(delays) <= 42


def test_microphone_with_a_wrong_clock_is_followed():
    # After 8 seconds the clocks are 2.4 ms apart
    for ppm in (300, -300):
        network = Network(Sender(1), jitter(5))
        box = network.add(clock_ppm=ppm, code=new_code(), with_microphone=True)
        network.run(8_000_000)
        assert box.connection.microphone.gaps == 0
        assert box.heard[-1][1].any()


def test_microphone_starts_without_a_gap_when_packets_overtake_each_other():
    for seed in range(20):
        network = Network(Sender(1), jitter(seed))
        box = network.add(code=new_code(), with_microphone=True)
        network.run(600_000)
        assert box.connection.microphone.gaps == 0
        assert box.heard[-1][1].any()


def test_lost_microphone_packets_make_short_gaps():
    network = Network(Sender(1), lambda time, box: None if 2_000_000 <= time < 2_005_000 else 1000)
    box = network.add(code=new_code(), with_microphone=True)
    network.run(3_000_000)
    assert box.connection.microphone.gaps == 1
    assert box.heard[-1][1].any()
