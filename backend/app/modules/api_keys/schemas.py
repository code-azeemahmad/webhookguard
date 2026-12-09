"""API key request/response contracts. Plaintext appears only in CreatedApiKeyOut."""

import unicodedata
import uuid
from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from app.modules.api_keys.models import API_KEY_NAME_MAX_LENGTH

MAX_EXPIRY_DAYS = 365

# Control (Cc) and format (Cf, e.g. bidi overrides) characters could spoof the dashboard
# or audit views where names are displayed.
_DISALLOWED_CATEGORIES = frozenset({"Cc", "Cf"})


def _printable(value: str) -> str:
    if any(unicodedata.category(c) in _DISALLOWED_CATEGORIES for c in value):
        raise ValueError("name must not contain control or formatting characters")
    return value


ApiKeyName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=API_KEY_NAME_MAX_LENGTH),
    AfterValidator(_printable),
]


class CreateApiKeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: ApiKeyName
    # None = never expires (ADR-016). Rotation is manual: create a new key, revoke the old.
    expires_in_days: int | None = Field(default=None, ge=1, le=MAX_EXPIRY_DAYS)


class ApiKeyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    key_prefix: str
    created_at: datetime
    expires_at: datetime | None
    last_used_at: datetime | None


class CreatedApiKeyOut(ApiKeyOut):
    key: str  # shown once; never retrievable again
