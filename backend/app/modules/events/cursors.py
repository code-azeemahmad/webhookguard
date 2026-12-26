"""Opaque page cursors: the position of the last row of a page (ADR-032).

Not signed: a cursor only picks a starting point inside the caller's own rows. It is still
untrusted input, so decoding accepts only values the database can hold.
"""

import base64
import binascii
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Self

_SEPARATOR = "|"
_MAX_INTEGER = 2**31 - 1  # PostgreSQL integer


class InvalidCursorError(ValueError):
    pass


def _encode(first: object, second: object) -> str:
    raw = f"{first}{_SEPARATOR}{second}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode(token: str) -> tuple[str, str]:
    try:
        padded = token + "=" * (-len(token) % 4)
        first, second = base64.urlsafe_b64decode(padded).decode().split(_SEPARATOR)
    except (binascii.Error, ValueError):  # includes UnicodeError
        raise InvalidCursorError from None
    return first, second


@dataclass(frozen=True)
class EventCursor:
    received_at: datetime
    id: uuid.UUID

    def encode(self) -> str:
        return _encode(self.received_at.isoformat(), self.id)

    @classmethod
    def decode(cls, token: str) -> Self:
        received_at, event_id = _decode(token)
        try:
            at = datetime.fromisoformat(received_at)
            if at.tzinfo is None:
                raise InvalidCursorError
            return cls(at.astimezone(UTC), uuid.UUID(event_id))
        except (ValueError, OverflowError):
            raise InvalidCursorError from None


@dataclass(frozen=True)
class AttemptCursor:
    generation: int
    attempt_number: int

    def encode(self) -> str:
        return _encode(self.generation, self.attempt_number)

    @classmethod
    def decode(cls, token: str) -> Self:
        try:
            generation, number = (int(part) for part in _decode(token))
        except ValueError:
            raise InvalidCursorError from None
        if not (1 <= generation <= _MAX_INTEGER and 1 <= number <= _MAX_INTEGER):
            raise InvalidCursorError
        return cls(generation, number)
