"""Authenticated encryption for secrets that must be stored readable (ADR-034).

AES-256-GCM with a random nonce per value. ``ENCRYPTION_KEYS`` lists ``id:base64-key`` pairs:
the first encrypts, all of them decrypt, so a key can be replaced without downtime. The
context (what the value is, and which row it belongs to) is authenticated, not stored: a value
copied to another row does not decrypt.
"""

import base64
import binascii
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import SecretStr

KEY_BYTES = 32
NONCE_BYTES = 12
TAG_BYTES = 16
KEY_ID_MAX_LENGTH = 32
_KEY_ID_PATTERN = re.compile(rf"[a-z0-9_-]{{1,{KEY_ID_MAX_LENGTH}}}")


class InvalidKeysError(ValueError):
    """``ENCRYPTION_KEYS`` is malformed. The message never contains any of it."""


class UndecryptableError(Exception):
    """The key is missing, or the value or its context is not what was encrypted."""


@dataclass(frozen=True)
class EncryptedValue:
    key_id: str
    ciphertext: bytes  # nonce, ciphertext and tag


class SecretCipher:
    """Slotted and without the keys in ``repr``, so that they do not reach logs."""

    __slots__ = ("_keys", "primary_key_id")

    def __init__(self, primary_key_id: str, keys: Mapping[str, AESGCM]) -> None:
        self.primary_key_id = primary_key_id
        self._keys = dict(keys)

    @classmethod
    def from_keys(cls, configured: SecretStr) -> "SecretCipher":
        keys: dict[str, AESGCM] = {}
        for entry in configured.get_secret_value().split(","):
            key_id, _, encoded = entry.strip().partition(":")
            if not _KEY_ID_PATTERN.fullmatch(key_id):
                raise InvalidKeysError(
                    "ENCRYPTION_KEYS must be id:key pairs separated by commas; an id is"
                    f" 1-{KEY_ID_MAX_LENGTH} of a-z, 0-9, _ and -"
                )
            if key_id in keys:
                raise InvalidKeysError("ENCRYPTION_KEYS must not repeat an id")
            keys[key_id] = AESGCM(_decoded_key(encoded))
        return cls(next(iter(keys)), keys)

    def encrypt(self, plaintext: bytes, context: bytes) -> EncryptedValue:
        nonce = os.urandom(NONCE_BYTES)
        sealed = self._keys[self.primary_key_id].encrypt(nonce, plaintext, context)
        return EncryptedValue(self.primary_key_id, nonce + sealed)

    def decrypt(self, value: EncryptedValue, context: bytes) -> bytes:
        key = self._keys.get(value.key_id)
        if key is None or len(value.ciphertext) < NONCE_BYTES + TAG_BYTES:
            raise UndecryptableError
        nonce, sealed = value.ciphertext[:NONCE_BYTES], value.ciphertext[NONCE_BYTES:]
        try:
            return key.decrypt(nonce, sealed, context)
        except InvalidTag:
            raise UndecryptableError from None


def _decoded_key(encoded: str) -> bytes:
    try:
        key = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        key = b""
    if len(key) != KEY_BYTES:
        raise InvalidKeysError(f"ENCRYPTION_KEYS: every key must be {KEY_BYTES} bytes in base64")
    return key
