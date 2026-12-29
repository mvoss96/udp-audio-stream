import re
from pathlib import Path

import pytest

from uas.packets import Accept, Audio, Close, Open, Reject, Status, frame_time, parse, parse_foreign

EXAMPLES = {
    "OPEN": Open(nonce=0x11223344, channels=1),
    "ACCEPT": Accept(0x11223344, 0xA1B2C3D4, 7, bytes.fromhex("0123456789ab"), 2),
    "REJECT": Reject(0x11223344, 2),
    "CLOSE": Close(0xA1B2C3D4, 1),
    "AUDIO": Audio(0xA1B2C3D4, 480, 1_000_000, 7, 1, b"\x01\x00" * 240),
    "STATUS": Status(0xA1B2C3D4, 7, bytes.fromhex("0123456789ab"), 480, 960_000, 20, 1, 2, 480, -1500, -20, -55, 2),
}
SIZES = {"OPEN": 24, "ACCEPT": 24, "REJECT": 12, "CLOSE": 12, "AUDIO": 32 + 480, "STATUS": 56}


@pytest.mark.parametrize("name", EXAMPLES)
def test_message_survives_the_wire(name):
    data = EXAMPLES[name].pack()
    assert len(data) == SIZES[name]
    assert parse(data) == EXAMPLES[name]


@pytest.mark.parametrize("name", EXAMPLES)
def test_example_in_the_specification_is_right(name):
    text = (Path(__file__).parents[1] / "docs" / "protocol.md").read_text(encoding="utf-8")
    examples = dict(re.findall(r"^(\w+) +((?:[0-9a-f]{2} ?)+)$", text, re.MULTILINE))
    data = EXAMPLES[name].pack()
    assert bytes.fromhex(examples[name]) == (data[:32] if name == "AUDIO" else data)


@pytest.mark.parametrize("name", EXAMPLES)
def test_wrong_length_magic_version_or_type_is_refused(name):
    data = EXAMPLES[name].pack()
    assert all(parse(data[:length]) is None for length in range(len(data)))
    assert parse(data + b"\0") is None
    assert parse(b"XX" + data[2:]) is None
    assert parse(data[:2] + b"\x02" + data[3:]) is None
    assert parse(data[:3] + b"\x09" + data[4:]) is None


def test_foreign_version_is_readable_without_its_layout():
    data = b"UA\x05\x01" + (1234).to_bytes(4, "little") + b"anything"
    assert parse_foreign(data, Open.TYPE) == (5, 1234)
    assert parse_foreign(data, Reject.TYPE) is None
    assert parse_foreign(Open(1).pack(), Open.TYPE) is None


def test_frame_time():
    assert frame_time(0) == 0
    assert frame_time(240) == 5000
    assert frame_time(48000 * 3600) == 3_600_000_000
