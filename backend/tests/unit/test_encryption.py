"""Authenticated encryption of stored secrets (T042, ADR-034)."""

import base64
from typing import Any

import pytest
from pydantic import SecretStr

from app.common.encryption import (
    EncryptedValue,
    InvalidKeysError,
    SecretCipher,
    UndecryptableError,
)

KEY_A = base64.b64encode(b"a" * 32).decode()
KEY_B = base64.b64encode(b"b" * 32).decode()
CONTEXT = b"purpose|row-1"
PLAINTEXT = b"top-secret-zz9"


def _cipher(keys: str) -> SecretCipher:
    return SecretCipher.from_keys(SecretStr(keys))


def test_round_trip_hides_the_plaintext_and_never_repeats_itself() -> None:
    cipher = _cipher(f"a:{KEY_A}")

    first, second = (cipher.encrypt(PLAINTEXT, CONTEXT) for _ in range(2))

    assert first.key_id == "a"
    assert PLAINTEXT not in first.ciphertext
    assert first.ciphertext != second.ciphertext  # a repeated nonce would break AES-GCM
    assert cipher.decrypt(first, CONTEXT) == cipher.decrypt(second, CONTEXT) == PLAINTEXT


def test_first_key_encrypts_and_every_key_decrypts() -> None:
    old = _cipher(f"a:{KEY_A}").encrypt(PLAINTEXT, CONTEXT)
    both = _cipher(f"b:{KEY_B}, a:{KEY_A}")

    assert both.primary_key_id == both.encrypt(PLAINTEXT, CONTEXT).key_id == "b"
    assert both.decrypt(old, CONTEXT) == PLAINTEXT


@pytest.mark.parametrize("position", [0, 12, -1])  # nonce, ciphertext, tag
def test_changed_value_is_refused(position: int) -> None:
    cipher = _cipher(f"a:{KEY_A}")
    value = cipher.encrypt(PLAINTEXT, CONTEXT)
    changed = bytearray(value.ciphertext)
    changed[position] ^= 1

    with pytest.raises(UndecryptableError):
        cipher.decrypt(EncryptedValue("a", bytes(changed)), CONTEXT)


def test_value_is_refused_elsewhere_with_another_key_or_when_cut_short() -> None:
    cipher = _cipher(f"a:{KEY_A}")
    value = cipher.encrypt(PLAINTEXT, CONTEXT)

    with pytest.raises(UndecryptableError):
        cipher.decrypt(value, b"purpose|row-2")
    with pytest.raises(UndecryptableError):  # same ID, other key
        _cipher(f"a:{KEY_B}").decrypt(value, CONTEXT)
    with pytest.raises(UndecryptableError):  # unknown ID
        _cipher(f"b:{KEY_A}").decrypt(value, CONTEXT)
    with pytest.raises(UndecryptableError):
        cipher.decrypt(EncryptedValue("a", b"short"), CONTEXT)


@pytest.mark.parametrize(
    "keys",
    [
        "",
        "no-separator",
        f":{KEY_A}",
        f"UPPER:{KEY_A}",
        f"{'x' * 33}:{KEY_A}",
        "a:not base64!",
        f"a:{base64.b64encode(b'short').decode()}",
        f"a:{KEY_A},a:{KEY_B}",
        f"a:{KEY_A},",
    ],
)
def test_invalid_keys_are_refused_without_showing_them(keys: str) -> None:
    with pytest.raises(InvalidKeysError) as exc:
        _cipher(keys)

    assert KEY_A not in str(exc.value) and "base64!" not in str(exc.value)
    assert exc.value.__cause__ is None


def test_keys_are_never_shown() -> None:
    cipher: Any = _cipher(f"a:{KEY_A}")

    assert KEY_A not in repr(cipher) and "aaaa" not in repr(cipher)
    assert not hasattr(cipher, "__dict__")
