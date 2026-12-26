"""How captured requests and destination answers are shown to their owner (ADR-032).

Everything here is untrusted text from providers and destinations: escape it when rendering.
"""

import base64
import codecs
from collections.abc import Iterable
from typing import Literal

from pydantic import BaseModel

from app.common.logging import is_sensitive_key
from app.modules.ingestion.request_capture import header_key

BODY_PREVIEW_BYTES = 64 * 1024
HIDDEN_VALUE = "[redacted]"
# Beyond is_sensitive_key(): whole parts of a header name, since "x-design" is no signature.
_SECRET_PARTS = frozenset({"key", "mac", "passcode", "sig"})
# Signatures whose names do not say so.
_SECRET_NAMES = frozenset({"plaid-verification", "x-trello-webhook"})
_IDEMPOTENCY_KEY = "idempotency-key"  # identifies a request; not a secret


class BodyOut(BaseModel):
    encoding: Literal["utf-8", "base64"]
    content: str
    size: int  # of the whole body, in bytes
    truncated: bool


def body_out(preview: bytes, size: int) -> BodyOut:
    """``preview`` is the start of a body of ``size`` bytes, or all of it."""
    truncated = size > len(preview)
    try:
        # A cut can fall inside a character: leave that one out instead of calling it binary.
        content = codecs.getincrementaldecoder("utf-8")().decode(preview, final=not truncated)
    except UnicodeDecodeError:
        encoded = base64.b64encode(preview).decode()
        return BodyOut(encoding="base64", content=encoded, size=size, truncated=truncated)
    return BodyOut(encoding="utf-8", content=content, size=size, truncated=truncated)


def _is_secret(name: str) -> bool:
    key = header_key(name)
    if is_sensitive_key(key) or key in _SECRET_NAMES:
        return True
    return not key.endswith(_IDEMPOTENCY_KEY) and not _SECRET_PARTS.isdisjoint(key.split("-"))


def visible_headers(stored: Iterable[Iterable[str]]) -> list[tuple[str, str]]:
    """Every header in order, without the values of signatures, tokens and keys."""
    pairs = ((name, value) for name, value in stored)
    return [(name, HIDDEN_VALUE if _is_secret(name) else value) for name, value in pairs]
