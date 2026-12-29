"""The seven messages of UDP Audio Stream, see docs/protocol.md."""

import struct
from dataclasses import astuple, dataclass
from enum import IntEnum
from typing import ClassVar

MAGIC = b"UA"
VERSION = 1

SAMPLE_RATE = 48000
PACKET_FRAMES = 240
PACKET_US = 5000

NONCE_SIZE = 16
TAG_SIZE = 16
NO_TAG = bytes(TAG_SIZE)

NO_CLOCK = bytes(6)
NO_ECHO = 2**64 - 1
NO_MARGIN = 2**31 - 1


class RejectReason(IntEnum):
    VERSION = 1
    FORMAT = 2


class CloseReason(IntEnum):
    STOPPED = 1
    TAKEN_OVER = 2


class State(IntEnum):
    OPEN = 1
    PLAYING = 2


def frame_time(frame: int) -> int:
    """Time of a frame since the start of the stream in microseconds."""
    return frame * 125 // 6


class Message:
    """Base of all messages: a fixed layout that starts with magic, version and type."""

    TYPE: ClassVar[int]
    LAYOUT: ClassVar[struct.Struct]

    def pack(self) -> bytes:
        return self.LAYOUT.pack(MAGIC, VERSION, self.TYPE, *astuple(self))


@dataclass(frozen=True)
class Open(Message):
    TYPE = 1
    LAYOUT = struct.Struct("<2sBB 16sIHBBB 39x")

    nonce: bytes
    sample_rate: int = SAMPLE_RATE
    packet_frames: int = PACKET_FRAMES
    channels: int = 1
    bits: int = 16
    wants_mic: int = 0


@dataclass(frozen=True)
class Accept(Message):
    TYPE = 2
    LAYOUT = struct.Struct("<2sBB 16s16sIH6sBBH 16s")

    nonce: bytes
    receiver_nonce: bytes
    session: int
    clock_epoch: int
    clock_id: bytes
    outputs: int
    needs_code: int
    output_lead_ms: int = 0
    tag: bytes = NO_TAG

    @property
    def counter(self) -> int:
        return 0


@dataclass(frozen=True)
class Reject(Message):
    TYPE = 3
    LAYOUT = struct.Struct("<2sBB 16sB 3x")

    nonce: bytes
    reason: int


@dataclass(frozen=True)
class Close(Message):
    TYPE = 4
    LAYOUT = struct.Struct("<2sBB IB 3x 16s")

    session: int
    reason: int
    tag: bytes = NO_TAG

    @property
    def counter(self) -> int:
        return self.reason


class SoundMessage(Message):
    """Base of the messages with sound: the samples follow the fixed layout."""

    LAYOUT = struct.Struct("<2sBB IQqHB 5x 16s")
    MAX_CHANNELS: ClassVar[int]

    @property
    def counter(self) -> int:
        return self.frame

    def pack(self) -> bytes:
        *fields, samples, tag = astuple(self)
        return self.LAYOUT.pack(MAGIC, VERSION, self.TYPE, *fields, tag) + samples


@dataclass(frozen=True)
class Audio(SoundMessage):
    TYPE = 5
    MAX_CHANNELS = 2

    session: int
    frame: int
    play_time: int
    clock_epoch: int
    channels: int
    samples: bytes
    tag: bytes = NO_TAG


@dataclass(frozen=True)
class Mic(SoundMessage):
    TYPE = 7
    MAX_CHANNELS = 1

    session: int
    frame: int
    capture_time: int
    clock_epoch: int
    channels: int
    samples: bytes
    tag: bytes = NO_TAG


@dataclass(frozen=True)
class Status(Message):
    TYPE = 6
    LAYOUT = struct.Struct("<2sBB IH6sQqIIIIihbBI 4x 16s")

    session: int
    clock_epoch: int
    clock_id: bytes
    echo_frame: int
    echo_rx_time: int
    packets_received: int
    packets_late: int
    gaps: int
    concealed_frames: int
    min_margin_us: int
    rate_ppm: int
    rssi_dbm: int
    state: int
    number: int
    tag: bytes = NO_TAG

    @property
    def counter(self) -> int:
        return self.number


_WITH_SOUND = {message.TYPE: message for message in (Audio, Mic)}
_FIXED_SIZE = {message.TYPE: message for message in (Open, Accept, Reject, Close, Status)}


def parse(data: bytes) -> Message | None:
    """Read a message of this protocol version. Return None for anything else."""
    if len(data) < 4 or data[:2] != MAGIC or data[2] != VERSION:
        return None

    if with_sound := _WITH_SOUND.get(data[3]):
        if len(data) < with_sound.LAYOUT.size:
            return None
        *fields, tag = with_sound.LAYOUT.unpack_from(data)[3:]
        sound = with_sound(*fields, samples=data[with_sound.LAYOUT.size :], tag=tag)
        size_is_right = len(sound.samples) == PACKET_FRAMES * 2 * sound.channels
        return sound if size_is_right and 1 <= sound.channels <= with_sound.MAX_CHANNELS else None

    message = _FIXED_SIZE.get(data[3])
    if message is None or len(data) != message.LAYOUT.size:
        return None
    return message(*message.LAYOUT.unpack(data)[3:])


def parse_foreign(data: bytes, message_type: int) -> tuple[int, bytes] | None:
    """Return version and nonce of an OPEN or REJECT of another protocol version, else None."""
    if len(data) < 4 + NONCE_SIZE or data[:2] != MAGIC or data[2] == VERSION or data[3] != message_type:
        return None
    return data[2], data[4 : 4 + NONCE_SIZE]
