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
        "dedupe_strategy": "none",
        "dedupe_header": None,
        "hidden_fields": [],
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


# --- dedupe settings (ADR-022) ---------------------------------------------------------

CREATE = {"name": "Stripe", "destination_url": "https://example.com/h"}


def test_create_defaults_to_no_dedupe() -> None:
    body = CreateEndpointRequest.model_validate(CREATE)
    assert (body.dedupe_strategy, body.dedupe_header) == ("none", None)


@pytest.mark.parametrize("strategy", ["stripe", "github", "shopify"])
def test_create_accepts_presets_without_a_header(strategy: str) -> None:
    body = CreateEndpointRequest.model_validate({**CREATE, "dedupe_strategy": strategy})
    assert body.dedupe.strategy == strategy and body.dedupe.header is None


def test_create_header_strategy_lowercases_the_name() -> None:
    body = CreateEndpointRequest.model_validate(
        {**CREATE, "dedupe_strategy": "header", "dedupe_header": "Idempotency-Key"}
    )
    assert body.dedupe_header == "idempotency-key"


@pytest.mark.parametrize(
    "fields",
    [
        {"dedupe_strategy": "header"},  # header required
        {"dedupe_strategy": "github", "dedupe_header": "x-id"},  # header not allowed
        {"dedupe_header": "x-id"},  # strategy "none" by default
        {"dedupe_strategy": "header", "dedupe_header": "bad name"},
        {"dedupe_strategy": "header", "dedupe_header": "x:id"},
        {"dedupe_strategy": "header", "dedupe_header": ""},
        {"dedupe_strategy": "header", "dedupe_header": "x" * 65},
        {"dedupe_strategy": "header", "dedupe_header": "Authorization"},  # never captured
        {"dedupe_strategy": "header", "dedupe_header": "cookie"},
        {"dedupe_strategy": "header", "dedupe_header": "x-forwarded-for"},
        {"dedupe_strategy": "header", "dedupe_header": "x-wg-request-id"},
        {"dedupe_strategy": "header", "dedupe_header": "content-length"},
        {"dedupe_strategy": "body-hash"},
    ],
)
def test_create_rejects_invalid_dedupe_settings(fields: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        CreateEndpointRequest.model_validate({**CREATE, **fields})


def test_update_sets_dedupe_settings_together() -> None:
    body = UpdateEndpointRequest.model_validate(
        {"dedupe_strategy": "header", "dedupe_header": "X-Request-Id"}
    )
    assert body.dedupe is not None
    assert (body.dedupe.strategy, body.dedupe.header) == ("header", "x-request-id")
    assert UpdateEndpointRequest.model_validate({"name": "x"}).dedupe is None


def test_update_switching_strategy_clears_the_header() -> None:
    body = UpdateEndpointRequest.model_validate({"dedupe_strategy": "none"})
    assert body.dedupe is not None and body.dedupe.header is None


@pytest.mark.parametrize(
    "fields",
    [
        {"dedupe_header": "x-id"},  # header alone: send the strategy too
        {"dedupe_strategy": "header"},
        {"dedupe_strategy": None},
    ],
)
def test_update_rejects_partial_or_null_dedupe_settings(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        UpdateEndpointRequest.model_validate(fields)


def test_hidden_fields_are_kept_as_written_once() -> None:
    request = CreateEndpointRequest.model_validate(
        {**CREATE, "hidden_fields": [" taxId ", "tax_id", "Größe", "x-customer"]}
    )
    assert request.hidden_fields == ["taxId", "Größe", "x-customer"]


@pytest.mark.parametrize(
    "names",
    [
        [""],
        ["--"],
        ["x" * 101],
        ["a\nb"],
        ["a, b"],
        ["a;b"],
        [1],
        "taxId",
        [f"f{n}" for n in range(51)],
    ],
)
def test_unusable_hidden_fields_are_rejected(names: object) -> None:
    for schema, body in ((CreateEndpointRequest, CREATE), (UpdateEndpointRequest, {})):
        with pytest.raises(ValidationError):
            schema.model_validate({**body, "hidden_fields": names})
