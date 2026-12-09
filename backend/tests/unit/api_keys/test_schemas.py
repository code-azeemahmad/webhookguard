import pytest
from pydantic import ValidationError

from app.modules.api_keys.schemas import CreateApiKeyRequest


def test_name_is_trimmed_and_expiry_defaults_to_never() -> None:
    request = CreateApiKeyRequest(name="  CI deploy  ")

    assert request.name == "CI deploy"
    assert request.expires_in_days is None


@pytest.mark.parametrize(
    "name", ["", "   ", "x" * 101, "line\nbreak", "tab\there", "bidi\u202eevil", "nul\x00"]
)
def test_name_must_be_1_to_100_printable_characters(name: str) -> None:
    with pytest.raises(ValidationError):
        CreateApiKeyRequest(name=name)


@pytest.mark.parametrize("days", [0, -1, 366])
def test_expiry_must_be_between_1_and_365_days(days: int) -> None:
    with pytest.raises(ValidationError):
        CreateApiKeyRequest(name="k", expires_in_days=days)


def test_unknown_fields_are_rejected() -> None:
    with pytest.raises(ValidationError):
        CreateApiKeyRequest.model_validate({"name": "k", "scopes": ["admin"]})
