"""Audit details for endpoint changes (ADR-019).

Destination URLs can carry credentials in the path or query, so audit records hold only
the destination host and whether it changed, never the URL.
"""

from dataclasses import dataclass, fields
from typing import Any
from urllib.parse import urlsplit

from app.modules.endpoints.models import WebhookEndpoint

SECRET_BEARING_FIELDS = frozenset({"destination_url"})


@dataclass(frozen=True)
class EndpointSettings:
    name: str
    destination_url: str
    max_attempts: int
    timeout_seconds: int
    dedupe_strategy: str
    dedupe_header: str | None
    hidden_fields: list[str]

    @classmethod
    def of(cls, endpoint: WebhookEndpoint) -> "EndpointSettings":
        return cls(
            name=endpoint.name,
            destination_url=endpoint.destination_url,
            max_attempts=endpoint.max_attempts,
            timeout_seconds=endpoint.timeout_seconds,
            dedupe_strategy=endpoint.dedupe_strategy,
            dedupe_header=endpoint.dedupe_header,
            hidden_fields=endpoint.hidden_fields,
        )


def destination_host(url: str) -> str | None:
    return urlsplit(url).hostname


def created_details(settings: EndpointSettings) -> dict[str, Any]:
    return {
        "name": settings.name,
        "destination_host": destination_host(settings.destination_url),
        "max_attempts": settings.max_attempts,
        "timeout_seconds": settings.timeout_seconds,
        "dedupe_strategy": settings.dedupe_strategy,
        "dedupe_header": settings.dedupe_header,
        "hidden_fields": settings.hidden_fields,
    }


def changed_details(before: EndpointSettings, after: EndpointSettings) -> dict[str, Any]:
    """``{"changes": {...}}`` for fields that differ; ``{}`` when nothing changed."""
    changes: dict[str, Any] = {}
    for field in fields(EndpointSettings):
        old, new = getattr(before, field.name), getattr(after, field.name)
        if old == new:
            continue
        if field.name in SECRET_BEARING_FIELDS:
            changes[field.name] = {"changed": True, "new_host": destination_host(new)}
        else:
            changes[field.name] = {"old": old, "new": new}
    return {"changes": changes} if changes else {}
