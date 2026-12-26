import json
import logging

import pytest
from pydantic import BaseModel
from starlette.datastructures import Headers

from app.common.logging import (
    REDACTED,
    JsonFormatter,
    configure_logging,
    correlation_id_var,
    redact,
)


def _record(msg: str = "hello", **extra: object) -> logging.LogRecord:
    record = logging.LogRecord("wg.test", logging.INFO, __file__, 1, msg, None, None)
    for key, value in extra.items():
        setattr(record, key, value)
    return record


@pytest.mark.parametrize(
    "key", ["Authorization", "authorization", "Cookie", "Set-Cookie", "X-API-Key", "x-api-key"]
)
def test_redact_masks_sensitive_keys_case_insensitively(key: str) -> None:
    assert redact({key: "secret-value"}) == {key: REDACTED}


def test_redact_is_recursive_and_does_not_mutate_input() -> None:
    original = {
        "headers": {"Authorization": "Bearer t", "Accept": "json"},
        "items": [{"cookie": "c"}],
    }

    result = redact(original)

    assert result == {
        "headers": {"Authorization": REDACTED, "Accept": "json"},
        "items": [{"cookie": REDACTED}],
    }
    assert original["headers"] == {"Authorization": "Bearer t", "Accept": "json"}


def test_redact_passes_through_scalars() -> None:
    assert redact("plain") == "plain"
    assert redact(3) == 3


def test_formatter_emits_valid_json_with_core_fields() -> None:
    line = JsonFormatter().format(_record("delivered"))

    payload = json.loads(line)

    assert payload["message"] == "delivered"
    assert payload["level"] == "INFO"
    assert payload["logger"] == "wg.test"
    assert payload["timestamp"].endswith("+00:00")


def test_formatter_redacts_structured_extras() -> None:
    line = JsonFormatter().format(_record(headers={"Authorization": "Bearer abc"}, endpoint="e1"))

    payload = json.loads(line)

    assert "Bearer abc" not in line
    assert payload["headers"] == {"Authorization": REDACTED}
    assert payload["endpoint"] == "e1"


def test_formatter_includes_correlation_id_when_set() -> None:
    token = correlation_id_var.set("req-123")
    try:
        payload = json.loads(JsonFormatter().format(_record()))
    finally:
        correlation_id_var.reset(token)

    assert payload["correlation_id"] == "req-123"


def test_formatter_includes_exception_info() -> None:
    try:
        raise ValueError("boom")
    except ValueError:
        import sys

        record = logging.LogRecord("wg", logging.ERROR, __file__, 1, "failed", None, sys.exc_info())

    payload = json.loads(JsonFormatter(include_exception_messages=True).format(record))

    assert payload["exc_type"] == "ValueError"
    assert "boom" in payload["exc_info"]


def test_formatter_serializes_non_json_values() -> None:
    payload = json.loads(JsonFormatter().format(_record(obj=object())))

    assert payload["obj"].startswith("<object object")


@pytest.mark.parametrize(
    "key",
    [
        "password",
        "signing_secret",
        "secret_key",
        "api_key",
        "access_token",
        "refresh_token",
        "refreshToken",
        "passWord",
        "APIkey",
        "X-HMac-SHA256",
        "TOKENs",
        "DataBaseUrl",
        "APIKey",
        "accessKey",
        "private key",
        "database_url",
        "redis_url",
        "Stripe-Signature",
        "X-Hub-Signature-256",
    ],
)
def test_redact_covers_secret_like_field_names(key: str) -> None:
    assert redact({key: "v"}) == {key: REDACTED}


def test_redact_handles_starlette_headers_mapping() -> None:
    headers = Headers({"authorization": "Bearer abc", "accept": "json"})

    assert redact(headers) == {"authorization": REDACTED, "accept": "json"}


def test_redact_handles_raw_asgi_header_pairs() -> None:
    raw = [(b"authorization", b"Bearer abc"), (b"content-type", b"application/json")]

    assert redact(raw) == [["authorization", REDACTED], ["content-type", "application/json"]]


def test_redact_handles_pydantic_models_and_sets() -> None:
    class Creds(BaseModel):
        user: str
        password: str

    creds = Creds(user="u", password="p")  # noqa: S106 - test fixture, not a real credential

    assert redact(creds) == {"user": "u", "password": REDACTED}
    assert redact({"a"}) == ["a"]


def test_extras_cannot_override_core_fields() -> None:
    payload = json.loads(JsonFormatter().format(_record("real", level="FAKE", logger="spoof")))

    assert payload["level"] == "INFO"
    assert payload["logger"] == "wg.test"


def test_configure_logging_is_idempotent_and_preserves_foreign_handlers() -> None:
    root = logging.getLogger()
    foreign = logging.NullHandler()
    root.addHandler(foreign)
    try:
        configure_logging("INFO")
        configure_logging("INFO")

        ours = [h for h in root.handlers if isinstance(h.formatter, JsonFormatter)]
        assert len(ours) == 1
        assert foreign in root.handlers
        assert logging.getLogger("uvicorn.error").propagate is True
        assert logging.getLogger("uvicorn.error").handlers == []
        assert logging.getLogger("uvicorn.access").disabled is True
    finally:
        root.removeHandler(foreign)
        for handler in [h for h in root.handlers if isinstance(h.formatter, JsonFormatter)]:
            root.removeHandler(handler)


def _record_for(exc: BaseException) -> logging.LogRecord:
    return logging.LogRecord(
        "wg", logging.ERROR, __file__, 1, "failed", None, (type(exc), exc, exc.__traceback__)
    )


# Built at runtime so traceback source lines (which are code, not data) don't contain them.
INNER_SECRET = "-".join(["inner", "secret"])
OUTER_SECRET = "-".join(["outer", "secret"])


def _raise_chained() -> None:
    try:
        raise KeyError(INNER_SECRET)
    except KeyError as inner:
        raise RuntimeError(OUTER_SECRET) from inner


def test_exception_messages_withheld_by_default_but_frames_and_types_kept() -> None:
    try:
        _raise_chained()
    except RuntimeError as exc:
        record = _record_for(exc)

    line = JsonFormatter().format(record)
    payload = json.loads(line)

    assert INNER_SECRET not in line
    assert OUTER_SECRET not in line
    assert payload["exc_type"] == "RuntimeError"
    assert "KeyError" in payload["exc_info"]
    assert "_raise_chained" in payload["exc_info"]


def test_configure_logging_can_include_exception_messages() -> None:
    root = logging.getLogger()
    try:
        configure_logging("INFO", include_exception_messages=True)
        ours = [h for h in root.handlers if isinstance(h.formatter, JsonFormatter)]
        assert ours[0].formatter.include_exception_messages is True  # type: ignore[union-attr]
    finally:
        for handler in [h for h in root.handlers if isinstance(h.formatter, JsonFormatter)]:
            root.removeHandler(handler)
