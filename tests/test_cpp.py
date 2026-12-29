"""Both receivers get the same packets and must behave alike. Runs with --cpp only."""

import random
from dataclasses import replace

import numpy as np
import pytest

from uas.packets import PACKET_FRAMES, PACKET_US, Audio, Open, Status, frame_time, parse
from uas.playout import BLOCK_US

SENDER = ("192.0.2.1", 1000)


@pytest.mark.parametrize("seed", range(30))
@pytest.mark.parametrize("channels, outputs", [(1, 1), (1, 2), (2, 2)])
def test_same_sound_and_same_reports(request, seed, channels, outputs):
    if not request.config.getoption("--cpp"):
        pytest.skip("needs --cpp")
    from cpp_receiver import CppReceiver, PythonReceiver

    chance = random.Random(seed)
    noise = np.random.default_rng(seed)
    sent = [[], []]
    receivers = [
        kind(lambda data, to, sent=sent[i]: sent.append(parse(data)), outputs=outputs, max_gain=0.7)
        for i, kind in enumerate((PythonReceiver, CppReceiver))
    ]
    for receiver in receivers:
        receiver.receive(Open(bytes(16), channels=channels).pack(), SENDER, 0)
    sessions = [answers.pop().session for answers in sent]

    # Loss, jitter, overtaking, drift and jumps of the schedule
    arrivals = []
    start = 60_000.0
    for number in range(600):
        start += chance.choice([0, 0, 0.3, 2.5, -2.5])
        if chance.random() < 0.01:
            start += chance.choice([-15_000, 15_000, 1500])
        if chance.random() < 0.03:
            continue
        frame = number * PACKET_FRAMES
        samples = noise.integers(-32768, 32768, PACKET_FRAMES * channels).astype("<i2").tobytes()
        arrival = frame_time(frame) + chance.choice([1000, 2000, 6000, 12_000, 70_000 if chance.random() < 0.1 else 0])
        arrivals.append((arrival, Audio(0, frame, round(start) + frame_time(frame), 1, channels, samples)))
    arrivals.sort(key=lambda entry: entry[0])

    for now in range(0, 600 * PACKET_US, BLOCK_US):
        while arrivals and arrivals[0][0] <= now:
            arrival, message = arrivals.pop(0)
            for receiver, session in zip(receivers, sessions):
                receiver.receive(replace(message, session=session).pack(), SENDER, arrival)
        blocks = [receiver.render(now + 5000, now).astype(int) for receiver in receivers]
        assert np.abs(blocks[0] - blocks[1]).max() <= 2
        for receiver in receivers:
            receiver.tick(now)

    reports = [[replace(message, session=0) for message in answers if isinstance(message, Status)] for answers in sent]
    assert len(reports[0]) > 25
    assert reports[0][-1].gaps > 3
    assert reports[0] == reports[1]
