import pytest
from pydantic import ValidationError

from app.modules.endpoints.schemas import CreateEndpointRequest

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
