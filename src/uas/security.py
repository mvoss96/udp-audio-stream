"""Codes, keys and the protection of single messages, see docs/protocol.md."""

import secrets
import struct
from dataclasses import replace
from typing import TypeVar

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .packets import TAG_SIZE, Accept, Audio, Close, Mic, SoundMessage, Status

CODE_LETTERS = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_LENGTH = 16
KEY_SIZE = 16

Protected = TypeVar("Protected", Accept, Close, Audio, Status, Mic)


def new_code() -> str:
    """Return a random code in groups of four."""
    code = "".join(secrets.choice(CODE_LETTERS) for _ in range(CODE_LENGTH))
    return "-".join(code[i : i + 4] for i in range(0, CODE_LENGTH, 4))


def read_code(text: str) -> str:
    """Return the 16 characters of a code as typed by a person. Raise ValueError if it is not a code."""
    code = text.upper().replace("-", "").replace(" ", "").replace("O", "0").replace("I", "1").replace("L", "1")
    if len(code) != CODE_LENGTH or not set(code) <= set(CODE_LETTERS):
        raise ValueError("a code has 16 letters and digits")
    return code


def derive_keys(code: str, sender_nonce: bytes, receiver_nonce: bytes) -> tuple[AESGCM, AESGCM]:
    """Return the keys of one session: for messages from the sender and for messages from the receiver."""
    hkdf = HKDF(SHA256(), 2 * KEY_SIZE, salt=sender_nonce + receiver_nonce, info=b"UDP Audio Stream 1")
    keys = hkdf.derive(code.encode())
    return AESGCM(keys[:KEY_SIZE]), AESGCM(keys[KEY_SIZE:])


def seal(key: AESGCM | None, message: Protected, context: bytes = b"") -> Protected:
    """Add the tag and encrypt the samples. Without a key the message stays as it is."""
    if key is None:
        return message
    samples = message.samples if isinstance(message, SoundMessage) else b""
    sealed = key.encrypt(_aead_nonce(message), samples, context + _clear_part(message))
    message = replace(message, tag=sealed[-TAG_SIZE:])
    return replace(message, samples=sealed[:-TAG_SIZE]) if isinstance(message, SoundMessage) else message


def unseal(key: AESGCM | None, message: Protected, context: bytes = b"") -> Protected | None:
    """Check the tag and decrypt the samples. Return None for a forged message."""
    if key is None:
        return message
    samples = message.samples if isinstance(message, SoundMessage) else b""
    try:
        clear = key.decrypt(_aead_nonce(message), samples + message.tag, context + _clear_part(message))
    except InvalidTag:
        return None
    return replace(message, samples=clear) if isinstance(message, SoundMessage) else message


def _aead_nonce(message: Protected) -> bytes:
    return struct.pack("<IQ", message.TYPE, message.counter)


def _clear_part(message: Protected) -> bytes:
    """Everything before the tag."""
    return message.pack()[: message.LAYOUT.size - TAG_SIZE]
