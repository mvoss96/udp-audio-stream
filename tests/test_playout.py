import numpy as np

from simulation import ramp
from uas.packets import PACKET_FRAMES, PACKET_US
from uas.playout import BLOCK_FRAMES, BLOCK_US, FADE_FRAMES, Playout


def packet(number: int) -> np.ndarray:
    return ramp(number * PACKET_FRAMES).astype(np.float32)


def filled(numbers, start: int = 0) -> Playout:
    playout = Playout(1)
    for number in numbers:
        playout.add(number * PACKET_FRAMES, start + number * PACKET_US, packet(number))
    return playout


def render(playout: Playout, blocks: int, first: int = 0) -> np.ndarray:
    return np.concatenate([playout.render((first + i) * BLOCK_US) for i in range(blocks)])[:, 0]


def test_plays_every_frame_at_its_time_after_the_fade_in():
    sound = render(filled(range(10)), 20)
    assert sound[0] == 0
    assert np.array_equal(sound[FADE_FRAMES:], np.arange(FADE_FRAMES, 2400))


def test_stays_silent_until_the_play_time():
    playout = filled(range(4), start=10 * BLOCK_US)
    assert not render(playout, 10).any()
    assert render(playout, 4, first=10).any()
    assert playout.gaps == 0


def test_order_and_repetition_do_not_matter():
    assert np.array_equal(render(filled([3, 1, 1, 0, 2, 3]), 8), render(filled(range(4)), 8))


def test_missing_packet_fades_out_and_in_again():
    playout = filled([0, 1, 2, 3, 5, 6, 7, 8, 9])
    for number in (0, 1, 2, 3, 5, 6, 7, 8, 9):
        playout.add(number * PACKET_FRAMES, number * PACKET_US, np.full((PACKET_FRAMES, 1), 1000, np.float32))
    sound = render(playout, 20)
    assert playout.gaps == 1
    assert playout.concealed_frames == FADE_FRAMES
    assert np.abs(np.diff(sound)).max() < 10
    assert sound[-1] == 1000


def test_end_of_the_sound_fades_out_and_stays_silent():
    playout = filled(range(4))
    sound = render(playout, 20)
    assert abs(sound[4 * PACKET_FRAMES] - sound[4 * PACKET_FRAMES - 1]) < 10
    assert not sound[4 * PACKET_FRAMES + FADE_FRAMES :].any()
    assert playout.gaps == 1


def test_small_drift_is_followed_without_a_gap():
    for direction in (1, -1):
        playout = filled(range(20))
        render(playout, 10)
        # The schedule moves by 1 ms: 48 frames, one per block
        for number in range(20, 31):
            playout.add(number * PACKET_FRAMES, number * PACKET_US - direction * 1000, packet(number))
        sound = render(playout, 50, first=10)
        assert playout.gaps == 0
        assert np.abs(np.diff(sound) - 1).max() < 0.02
        moved = sound[-1] - (60 * BLOCK_FRAMES - 1)
        assert abs(moved - direction * 48) <= 2
        assert np.sign(playout.take_rate_ppm()) == -direction


def test_later_schedule_repeats_no_frame():
    playout = filled(range(10))
    before = render(playout, 10)
    for number in range(10, 30):
        playout.add(number * PACKET_FRAMES, number * PACKET_US + 20_000, packet(number))
    after = render(playout, 40, first=10)
    assert playout.gaps == 1
    resumed = after[FADE_FRAMES:]
    first_sound = np.flatnonzero(resumed)[0]
    assert resumed[-1] > before[-1]
    full = resumed[first_sound + FADE_FRAMES :]
    assert full.min() >= before[-1]
    assert np.all(np.diff(full) == 1)


def test_earlier_schedule_skips_without_catching_up():
    playout = filled(range(10))
    render(playout, 10)
    for number in range(10, 30):
        playout.add(number * PACKET_FRAMES, number * PACKET_US - 10_000, packet(number))
    after = render(playout, 30, first=10)
    assert playout.gaps == 1
    assert after[-1] == 40 * BLOCK_FRAMES - 1 + 480
