"""API request/response contracts for auth. ORM objects are never returned directly."""

import unicodedata
import uuid
from datetime import datetime

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    ValidationInfo,
    field_validator,
)

from app.modules.auth.passwords import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH


class _EmailRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr

    @field_validator("email", mode="before")
    @classmethod
    def _normalize_email(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("email", mode="after")
    @classmethod
    def _lowercase_normalized_email(cls, value: str) -> str:
        # email-validator may re-normalize (NFC/IDNA); keep the stored form lowercase.
        return value.lower()


def _normalize_password(value: object) -> object:
    # NFKC (NIST SP 800-63B): equivalent input methods yield the same password bytes.
    return unicodedata.normalize("NFKC", value) if isinstance(value, str) else value


class RegisterRequest(_EmailRequest):
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)

    _normalize = field_validator("password", mode="before")(_normalize_password)


class LoginRequest(_EmailRequest):
    # No strength policy at login: it would leak policy details and lock out legacy users.
    password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)
    end_other_sessions: bool = False

    _normalize = field_validator("password", mode="before")(_normalize_password)


class ChangePasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)
    new_password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)

    _normalize = field_validator("current_password", "new_password", mode="before")(
        _normalize_password
    )

    @field_validator("new_password", mode="after")
    @classmethod
    def _differs(cls, value: str, info: ValidationInfo) -> str:
        # Otherwise somebody whose password has leaked could be told that it was changed.
        if value == info.data.get("current_password"):
            raise ValueError("use a password that differs from the current one.")
        return value


class SessionOut(BaseModel):
    created_at: datetime
    last_seen_at: datetime  # up to a minute old
    current: bool


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    created_at: datetime
