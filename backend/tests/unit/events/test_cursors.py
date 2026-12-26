"""Page cursors are untrusted input: only what we could have issued is accepted (ADR-032)."""

import base64
import uuid
from datetime import UTC, datetime

import pytest

from app.modules.events.cursors import AttemptCursor, EventCursor, InvalidCursorError

EVENT = EventCursor(datetime(2026, 12, 26, 9, 30, 0, 123456, tzinfo=UTC), uuid.uuid4())


def _token(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def test_cursors_survive_the_round_trip() -> None:
    assert EventCursor.decode(EVENT.encode()) == EVENT
    assert AttemptCursor.decode(AttemptCursor(2, 13).encode()) == AttemptCursor(2, 13)


def test_cursor_is_safe_in_a_url() -> None:
    padded = AttemptCursor(2, 13)  # four bytes: plain base64 would end in "=="
    assert padded.encode().isalnum() and EVENT.encode().isalnum()


@pytest.mark.parametrize(
    "token",
    [
        "",
        "!!!",
        "é",
        "a",
        _token("no separator"),
        _token(f"2026-12-26T09:30:00|{uuid.uuid4()}"),  # no time zone
        _token(f"0001-01-01T00:00:00+14:00|{uuid.uuid4()}"),  # before the first UTC date
        _token("2026-12-26T09:30:00+00:00|not-a-uuid"),
        _token("a|b|c"),
        base64.urlsafe_b64encode(b"\xff\xfe|\xff").decode(),
    ],
)
def test_malformed_event_cursor_is_rejected(token: str) -> None:
    with pytest.raises(InvalidCursorError):
        EventCursor.decode(token)


@pytest.mark.parametrize("text", ["1", "a|1", "0|1", "1|0", "-1|1", f"{2**31}|1", f"1|{2**31}"])
def test_malformed_attempt_cursor_is_rejected(text: str) -> None:
    with pytest.raises(InvalidCursorError):
        AttemptCursor.decode(_token(text))
