import re
from pathlib import Path

import pytest

from uas.packets import Accept, Audio, Close, Mic, Open, Reject, Status, frame_time, parse, parse_foreign
from uas.security import derive_keys, read_code, seal

CODE = "0123-4567-89AB-CDEF"
SENDER_NONCE = bytes(range(0x10, 0x20))
RECEIVER_NONCE = bytes(range(0x20, 0x30))
EXAMPLES = {
    "OPEN": Open(nonce=SENDER_NONCE, channels=1, wants_mic=1),
    "ACCEPT": Accept(SENDER_NONCE, RECEIVER_NONCE, 0xA1B2C3D4, 7, bytes.fromhex("0123456789ab"), 2, 1, 8),
    "REJECT": Reject(SENDER_NONCE, 2),
    "CLOSE": Close(0xA1B2C3D4, 1),
    "AUDIO": Audio(0xA1B2C3D4, 480, 1_000_000, 7, 1, b"\x01\x00" * 240),
    "STATUS": Status(0xA1B2C3D4, 7, bytes.fromhex("0123456789ab"), 480, 960_000, 20, 1, 2, 480, -1500, -20, -55, 2, 9),
    "MIC": Mic(0xA1B2C3D4, 240, 970_000, 7, 1, b"\x02\x00" * 240),
}
SIZES = {"OPEN": 68, "ACCEPT": 68, "REJECT": 24, "CLOSE": 28, "AUDIO": 48 + 480, "STATUS": 80, "MIC": 48 + 480}


@pytest.mark.parametrize("name", EXAMPLES)
def test_message_survives_the_wire(name):
    data = EXAMPLES[name].pack()
    assert len(data) == SIZES[name]
    assert parse(data) == EXAMPLES[name]


def protected_examples() -> dict[str, bytes]:
    """The examples as they are sent in a session with a code."""
    from_sender, from_receiver = derive_keys(read_code(CODE), SENDER_NONCE, RECEIVER_NONCE)
    opening = EXAMPLES["OPEN"].pack()
    return {
        "OPEN": opening,
        "ACCEPT": seal(from_receiver, EXAMPLES["ACCEPT"], context=opening).pack(),
        "REJECT": EXAMPLES["REJECT"].pack(),
        "CLOSE": seal(from_sender, EXAMPLES["CLOSE"]).pack(),
        "AUDIO": seal(from_sender, EXAMPLES["AUDIO"]).pack(),
        "STATUS": seal(from_receiver, EXAMPLES["STATUS"]).pack(),
        "MIC": seal(from_receiver, EXAMPLES["MIC"]).pack(),
    }


@pytest.mark.parametrize("name", EXAMPLES)
def test_example_in_the_specification_is_right(name):
    text = (Path(__file__).parents[1] / "docs" / "protocol.md").read_text(encoding="utf-8")
    examples = re.findall(r"^(\w+) +((?:[0-9a-f]{2} ?)+)$", text, re.MULTILINE)
    shown = b"".join(bytes.fromhex(part) for key, part in examples if key == name)
    data = protected_examples()[name]
    assert shown == (data[:64] if name in ("AUDIO", "MIC") else data)


@pytest.mark.parametrize("name", EXAMPLES)
def test_wrong_length_magic_version_or_type_is_refused(name):
    data = EXAMPLES[name].pack()
    assert all(parse(data[:length]) is None for length in range(len(data)))
    assert parse(data + b"\0") is None
    assert parse(b"XX" + data[2:]) is None
    assert parse(data[:2] + b"\x02" + data[3:]) is None
    assert parse(data[:3] + b"\x09" + data[4:]) is None


def test_number_of_channels():
    sound = bytes(960)
    assert parse(Audio(1, 0, 0, 1, 2, sound).pack()) is not None
    assert parse(Mic(1, 0, 0, 1, 2, sound).pack()) is None
    assert parse(Audio(1, 0, 0, 1, 0, b"").pack()) is None


def test_foreign_version_is_readable_without_its_layout():
    data = b"UA\x05\x01" + SENDER_NONCE + b"anything"
    assert parse_foreign(data, Open.TYPE) == (5, SENDER_NONCE)
    assert parse_foreign(data[:19], Open.TYPE) is None
    assert parse_foreign(data, Reject.TYPE) is None
    assert parse_foreign(Open(SENDER_NONCE).pack(), Open.TYPE) is None


def test_frame_time():
    assert frame_time(0) == 0
    assert frame_time(240) == 5000
    assert frame_time(48000 * 3600) == 3_600_000_000
