"""Endpoint API contracts. The capture token appears only in creation/rotation responses."""

from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.common.text import DisplayName
from app.modules.endpoints.destinations import validate_destination_url
from app.modules.endpoints.models import (
    MAX_ATTEMPTS,
    MAX_TIMEOUT_SECONDS,
    MIN_ATTEMPTS,
    MIN_TIMEOUT_SECONDS,
)

DestinationUrl = Annotated[str, AfterValidator(validate_destination_url)]


class CreateEndpointRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: DisplayName
    destination_url: DestinationUrl
    # None: use the deployment defaults (DEFAULT_RETRY_LIMIT / DEFAULT_DELIVERY_TIMEOUT).
    max_attempts: int | None = Field(default=None, ge=MIN_ATTEMPTS, le=MAX_ATTEMPTS)
    timeout_seconds: int | None = Field(
        default=None, ge=MIN_TIMEOUT_SECONDS, le=MAX_TIMEOUT_SECONDS
    )
