"""Endpoint API contracts. The capture token appears only in creation/rotation responses."""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    model_validator,
)

from app.common.text import DisplayName
from app.modules.endpoints.destinations import validate_destination_url
from app.modules.endpoints.models import (
    MAX_ATTEMPTS,
    MAX_TIMEOUT_SECONDS,
    MIN_ATTEMPTS,
    MIN_TIMEOUT_SECONDS,
)

DestinationUrl = Annotated[str, AfterValidator(validate_destination_url)]
Attempts = Annotated[int, Field(ge=MIN_ATTEMPTS, le=MAX_ATTEMPTS)]
TimeoutSeconds = Annotated[int, Field(ge=MIN_TIMEOUT_SECONDS, le=MAX_TIMEOUT_SECONDS)]


class CreateEndpointRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: DisplayName
    destination_url: DestinationUrl
    # None: use the deployment defaults (DEFAULT_RETRY_LIMIT / DEFAULT_DELIVERY_TIMEOUT).
    max_attempts: Attempts | None = None
    timeout_seconds: TimeoutSeconds | None = None


class UpdateEndpointRequest(BaseModel):
    """Any non-empty subset of the settings. ``null`` is rejected: there is no reset."""

    model_config = ConfigDict(extra="forbid")

    name: DisplayName | None = None
    destination_url: DestinationUrl | None = None
    max_attempts: Attempts | None = None
    timeout_seconds: TimeoutSeconds | None = None

    @model_validator(mode="before")
    @classmethod
    def _reject_nulls(cls, data: Any) -> Any:
        if isinstance(data, dict):
            nulls = sorted(key for key, value in data.items() if value is None)
            if nulls:
                raise ValueError(f"fields cannot be null: {', '.join(nulls)}")
        return data

    @model_validator(mode="after")
    def _require_a_change(self) -> "UpdateEndpointRequest":
        if not self.model_fields_set:
            raise ValueError("provide at least one field to change")
        return self


class EndpointOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    # Shown to the owner, who set it; never logged or audited (ADR-018, ADR-019).
    destination_url: str
    capture_token_prefix: str
    max_attempts: int
    timeout_seconds: int
    paused_at: datetime | None
    created_at: datetime
    updated_at: datetime

    @computed_field  # type: ignore[prop-decorator]
    @property
    def status(self) -> Literal["active", "paused"]:
        return "paused" if self.paused_at is not None else "active"


class IssuedEndpointOut(EndpointOut):
    """Creation and rotation responses: the only place the capture token appears."""

    capture_token: str
    capture_url: str
