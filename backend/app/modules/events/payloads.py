"""How captured requests and destination answers are shown to their owner (ADR-032, ADR-038).

Everything here is untrusted text from providers and destinations: escape it when rendering.
"""

import base64
import codecs
from collections.abc import Iterable
from typing import Literal

from pydantic import BaseModel

from app.modules.security.redaction import redact_body, redact_header

BODY_PREVIEW_BYTES = 64 * 1024


class BodyOut(BaseModel):
    encoding: Literal["utf-8", "base64"]
    content: str
    size: int  # of the whole body, in bytes
    truncated: bool


def body_out(preview: bytes, size: int, content_type: str | None = None) -> BodyOut:
    """``preview`` is the start of a body of ``size`` bytes, or all of it."""
    truncated = size > len(preview)
    encoding: Literal["utf-8", "base64"] = "utf-8"
    try:
        # A cut can fall inside a character: leave that one out instead of calling it binary.
        text = codecs.getincrementaldecoder("utf-8")().decode(preview, final=not truncated)
        content = redact_body(text, content_type)
    except UnicodeDecodeError:
        encoding = "base64"
        # One invalid byte must not reveal the secrets around it. Latin-1 keeps every byte.
        visible = redact_body(preview.decode("latin-1"), content_type).encode("latin-1")
        content = base64.b64encode(visible).decode()
    return BodyOut(encoding=encoding, content=content, size=size, truncated=truncated)


def visible_headers(stored: Iterable[Iterable[str]]) -> list[tuple[str, str]]:
    """Every header in order, without the values of signatures, tokens and keys."""
    pairs = ((name, value) for name, value in stored)
    return [(name, redact_header(name, value)) for name, value in pairs]
