"""API key request/response contracts. Plaintext appears only in CreatedApiKeyOut."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.common.text import DisplayName

MAX_EXPIRY_DAYS = 365


class CreateApiKeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: DisplayName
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
