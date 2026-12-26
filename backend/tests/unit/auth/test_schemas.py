import pytest
from pydantic import ValidationError

from app.modules.auth.schemas import LoginRequest, RegisterRequest


def test_register_normalizes_email_to_lowercase() -> None:
    request = RegisterRequest(email="  Alice@Example.COM ", password="x" * 12)

    assert request.email == "alice@example.com"


@pytest.mark.parametrize("password", ["x" * 11, "x" * 129])
def test_register_enforces_password_length(password: str) -> None:
    with pytest.raises(ValidationError):
        RegisterRequest(email="a@example.com", password=password)


@pytest.mark.parametrize("email", ["not-an-email", "a@", "@example.com", ""])
def test_register_rejects_invalid_email(email: str) -> None:
    with pytest.raises(ValidationError):
        RegisterRequest(email=email, password="x" * 12)


def test_register_rejects_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        RegisterRequest.model_validate(
            {"email": "a@example.com", "password": "x" * 12, "is_active": False}
        )


def test_login_accepts_any_nonempty_password_up_to_max() -> None:
    assert LoginRequest(email="a@example.com", password="short").password == "short"

    with pytest.raises(ValidationError):
        LoginRequest(email="a@example.com", password="")
    with pytest.raises(ValidationError):
        LoginRequest(email="a@example.com", password="x" * 129)


def test_passwords_are_nfkc_normalized_on_register_and_login() -> None:
    fullwidth = "\uff21" * 12  # FULLWIDTH LATIN CAPITAL LETTER A
    assert RegisterRequest(email="a@example.com", password=fullwidth).password == "A" * 12
    assert LoginRequest(email="a@example.com", password=fullwidth).password == "A" * 12


def test_email_is_lowercase_after_validation_normalization() -> None:
    request = RegisterRequest(email="Bob@EXAMPLE.org", password="x" * 12)

    assert request.email == request.email.lower()
