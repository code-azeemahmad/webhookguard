import uuid
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.modules.endpoints.models import WebhookEndpoint
from app.modules.endpoints.schemas import (
    CreateEndpointRequest,
    EndpointOut,
    UpdateEndpointRequest,
)

SECRET_URL = "http://internal.example/hook?token=s3cr3t"


def test_valid_request_with_defaults() -> None:
    request = CreateEndpointRequest(name="  Stripe  ", destination_url="https://example.com/h")

    assert request.name == "Stripe"
    assert request.max_attempts is None
    assert request.timeout_seconds is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"name": ""},
        {"name": "x" * 101},
        {"name": "bad\nname"},
        {"name": "bidi\u202eflip"},
        {"name": "line\u2028break"},
        {"name": "private\ue000use"},
        {"max_attempts": 0},
        {"max_attempts": 21},
        {"timeout_seconds": 0},
        {"timeout_seconds": 31},
        {"destination_url": "http://example.com/h"},
        {"user_id": "00000000-0000-0000-0000-000000000000"},
    ],
)
def test_invalid_requests_are_rejected(overrides: dict[str, object]) -> None:
    body = {"name": "n", "destination_url": "https://example.com/h", **overrides}

    with pytest.raises(ValidationError):
        CreateEndpointRequest.model_validate(body)


def test_destination_error_messages_do_not_echo_the_url() -> None:
    with pytest.raises(ValidationError) as excinfo:
        CreateEndpointRequest(name="n", destination_url=SECRET_URL)

    # The API error handler returns only loc/msg/type (app/common/errors.py); check those.
    returned = [(e["loc"], e["msg"], e["type"]) for e in excinfo.value.errors()]
    assert returned and "s3cr3t" not in str(returned) and "internal" not in str(returned)


@pytest.mark.parametrize(
    "body",
    [
        {"name": "New"},
        {"destination_url": "https://example.com/new"},
        {"max_attempts": 3, "timeout_seconds": 5},
    ],
)
def test_update_accepts_any_non_empty_subset(body: dict[str, object]) -> None:
    request = UpdateEndpointRequest.model_validate(body)

    assert request.model_dump(exclude_unset=True).keys() == body.keys()


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"name": None},
        {"max_attempts": None},
        {"destination_url": None},
        {"max_attempts": 0},
        {"timeout_seconds": 31},
        {"name": " "},
        {"destination_url": "http://example.com/h"},
        {"paused": True},
        {"capture_token_hash": "x"},
    ],
)
def test_update_rejects_empty_null_invalid_or_unknown_fields(body: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        UpdateEndpointRequest.model_validate(body)


def _endpoint(**overrides: object) -> WebhookEndpoint:
    now = datetime(2026, 12, 9, tzinfo=UTC)
    fields: dict[str, object] = {
        "id": uuid.uuid4(),
        "user_id": uuid.uuid4(),
        "name": "Stripe",
        "capture_token_hash": b"\x00" * 32,
        "capture_token_prefix": "wgc_abcdefgh",
        "destination_url": "https://example.com/h?token=s3cr3t",
        "max_attempts": 8,
        "timeout_seconds": 10,
        "paused_at": None,
        "deleted_at": None,
        "created_at": now,
        "updated_at": now,
    }
    return WebhookEndpoint(**{**fields, **overrides})


def test_endpoint_out_exposes_status_and_never_the_token_hash() -> None:
    active = EndpointOut.model_validate(_endpoint()).model_dump(mode="json")
    paused = EndpointOut.model_validate(_endpoint(paused_at=datetime.now(UTC)))

    assert active["status"] == "active" and paused.status == "paused"
    assert "capture_token_hash" not in active and "user_id" not in active
    assert active["capture_token_prefix"] == "wgc_abcdefgh"
