"""Endpoint API contracts. The capture token appears only in creation/rotation responses."""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StrictBool,
    computed_field,
    model_validator,
)

from app.common.text import DisplayName
from app.modules.endpoints.dedupe import DedupeSettings, validate_dedupe
from app.modules.endpoints.destinations import validate_destination_url
from app.modules.endpoints.hidden_fields import validate_hidden_fields
from app.modules.endpoints.models import (
    MAX_ATTEMPTS,
    MAX_HIDDEN_FIELDS,
    MAX_TIMEOUT_SECONDS,
    MIN_ATTEMPTS,
    MIN_TIMEOUT_SECONDS,
    DedupeStrategy,
)
from app.modules.security.signatures import SignatureOutcome, SignatureProvider
from app.modules.verification.secrets import validate_secret

DestinationUrl = Annotated[str, AfterValidator(validate_destination_url)]
Attempts = Annotated[int, Field(ge=MIN_ATTEMPTS, le=MAX_ATTEMPTS)]
HiddenFields = Annotated[
    list[str], Field(max_length=MAX_HIDDEN_FIELDS), AfterValidator(validate_hidden_fields)
]
TimeoutSeconds = Annotated[int, Field(ge=MIN_TIMEOUT_SECONDS, le=MAX_TIMEOUT_SECONDS)]


class CreateEndpointRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: DisplayName
    destination_url: DestinationUrl
    # None: use the deployment defaults (DEFAULT_RETRY_LIMIT / DEFAULT_DELIVERY_TIMEOUT).
    max_attempts: Attempts | None = None
    timeout_seconds: TimeoutSeconds | None = None
    dedupe_strategy: DedupeStrategy = DedupeStrategy.NONE
    dedupe_header: str | None = None
    hidden_fields: HiddenFields = []

    @model_validator(mode="after")
    def _valid_dedupe(self) -> "CreateEndpointRequest":
        self.dedupe_header = validate_dedupe(self.dedupe_strategy, self.dedupe_header).header
        return self

    @property
    def dedupe(self) -> DedupeSettings:
        return DedupeSettings(self.dedupe_strategy, self.dedupe_header)


class UpdateEndpointRequest(BaseModel):
    """Any non-empty subset of the settings. ``null`` is rejected: there is no reset."""

    model_config = ConfigDict(extra="forbid")

    name: DisplayName | None = None
    destination_url: DestinationUrl | None = None
    max_attempts: Attempts | None = None
    timeout_seconds: TimeoutSeconds | None = None
    # Dedupe settings change together: dedupe_header only alongside dedupe_strategy.
    dedupe_strategy: DedupeStrategy | None = None
    dedupe_header: str | None = None
    hidden_fields: HiddenFields | None = None  # replaces the whole list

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
        if self.dedupe_header is not None and self.dedupe_strategy is None:
            raise ValueError("set dedupe_strategy together with dedupe_header")
        if self.dedupe_strategy is not None:
            self.dedupe_header = validate_dedupe(self.dedupe_strategy, self.dedupe_header).header
        return self

    @property
    def dedupe(self) -> DedupeSettings | None:
        if self.dedupe_strategy is None:
            return None
        return DedupeSettings(self.dedupe_strategy, self.dedupe_header)


class CreateSigningSecretRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # False: a replaced secret keeps signing for a while. True: for a leaked one.
    expire_old_now: StrictBool = False


class SigningOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    enabled: bool
    secret_created_at: datetime | None
    old_secret_expires_at: datetime | None


class ConfigureVerificationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: SignatureProvider
    secret: SecretStr
    # False: a replaced secret is accepted for a while. True: for a leaked one.
    expire_old_now: StrictBool = False

    @model_validator(mode="after")
    def _valid_secret(self) -> "ConfigureVerificationRequest":
        validate_secret(self.provider, self.secret.get_secret_value())
        return self


class VerificationOut(BaseModel):
    """Never the secret, not even once: the owner has it from the provider."""

    model_config = ConfigDict(from_attributes=True)

    enabled: bool
    provider: SignatureProvider | None
    secret_created_at: datetime | None
    old_secret_expires_at: datetime | None
    last_rejected_at: datetime | None
    last_rejection_reason: SignatureOutcome | None


class IssuedSigningSecretOut(BaseModel):
    """The only response with the signing secret."""

    signing_secret: str
    signing: SigningOut


class EndpointOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    # Shown to the owner, who set it; never logged or audited (ADR-018, ADR-019).
    destination_url: str
    capture_token_prefix: str
    max_attempts: int
    timeout_seconds: int
    dedupe_strategy: DedupeStrategy
    dedupe_header: str | None
    hidden_fields: list[str]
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
