"""deliver_event accepts exactly one canonical event ID (FR-10, ADR-023)."""

import logging
import uuid

import pytest

from app.workers.tasks import deliver_event, parse_event_id

EVENT_ID = uuid.UUID("0b5f4a5e-8f43-4c1b-9f0e-2d7a1c3b4e5f")


def test_parse_event_id_accepts_canonical_form() -> None:
    assert parse_event_id(str(EVENT_ID)) == EVENT_ID


@pytest.mark.parametrize(
    "value",
    [
        str(EVENT_ID).upper(),
        "{" + str(EVENT_ID) + "}",
        EVENT_ID.hex,
        "urn:uuid:" + str(EVENT_ID),
        " " + str(EVENT_ID),
        "not-a-uuid",
        "zzzzzzzz-zzzz-zzzz-zzzz-zzzzzzzzzzzz",  # right length, not hex
        "",
        12345,
        None,
        [str(EVENT_ID)],
        {"id": str(EVENT_ID)},
    ],
)
def test_parse_event_id_rejects_anything_else(value: object) -> None:
    assert parse_event_id(value) is None


def test_deliver_event_logs_receipt(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="app.workers.tasks"):
        deliver_event(str(EVENT_ID))

    [record] = [r for r in caplog.records if r.msg == "delivery_task_received"]
    assert getattr(record, "event_id") == str(EVENT_ID)  # noqa: B009


@pytest.mark.parametrize(
    ("args", "kwargs"),
    [
        ((), {}),
        (("payload-secret-zz9",), {}),
        ((str(EVENT_ID), "payload-secret-zz9"), {}),
        ((str(EVENT_ID),), {"body": "payload-secret-zz9"}),
        ((), {"event_id": str(EVENT_ID)}),
    ],
)
def test_deliver_event_drops_malformed_payload_without_logging_it(
    args: tuple[object, ...], kwargs: dict[str, object], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="app.workers.tasks"):
        deliver_event(*args, **kwargs)  # never raises: retrying cannot fix the payload

    assert [r.msg for r in caplog.records] == ["invalid_task_payload"]
    assert "payload-secret-zz9" not in caplog.text
    assert "payload-secret-zz9" not in repr(caplog.records[0].__dict__)
