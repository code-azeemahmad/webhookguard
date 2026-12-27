"""Hides secrets in captured requests and stored answers when they are shown (ADR-038).

Pure functions. Customers can add names of their own (``chosen``, ADR-057), as plain_name()
gives them. Fields are recognised by name, never by what a value looks like. The text is
scanned and not parsed: a preview may be cut anywhere, and what is not hidden must look exactly
as it was received. What is stored and delivered never changes.
"""

import json
import re
import unicodedata
from collections.abc import Set as AbstractSet
from urllib.parse import quote_plus, unquote_plus

from app.common.logging import is_sensitive_key, words_of
from app.modules.ingestion.request_capture import header_key

HIDDEN_VALUE = "[redacted]"
_HIDDEN_JSON = f'"{HIDDEN_VALUE}"'

# Beyond is_sensitive_key(). In a header or a URL, "key" is a credential; in a body it is
# usually an identifier (Jira issues, S3 objects), so bodies use a shorter list.
_SECRET_PARTS = frozenset({"key", "mac", "passcode", "sig"})
_SECRET_FIELDS = frozenset({"auth", "cvc", "cvv", "otp", "pin", "pwd", "sig"})
_SECRET_PARAMETERS = _SECRET_FIELDS | {"code"}  # OAuth, Azure Functions
# Signatures whose names do not say so.
_SECRET_HEADERS = frozenset({"plaid-verification", "x-trello-webhook"})
_IDEMPOTENCY_KEY = "idempotency-key"  # identifies a request; not a secret
_ADDRESS_HEADERS = frozenset({"content-location", "location", "referer"})

_FORM_TYPE = "application/x-www-form-urlencoded"
# Each pattern matches wherever it starts and never backtracks, so the work stays linear.
# A string or a value may be cut off by the end of the text.
_STRING = re.compile(r'"[^"\\]*+(?:\\.[^"\\]*+)*+(?:"|\\?\Z)', re.DOTALL)
_STRING_OR_NAME = re.compile(rf"({_STRING.pattern})(\s*+:\s*+)?", re.DOTALL)
_SCALAR = re.compile(r"[^\s,}\]]*+")
_STRUCTURE = re.compile(rf"{_STRING.pattern}|[{{}}\[\]]", re.DOTALL)
_USER_INFO = re.compile(r"^([^/?#]*//)[^/?#]*@")
_NOT_SECRET = frozenset({"true", "false", "null"})
# Every secret field name matches this. A body can hold thousands of names, and this is much
# cheaper than the full check. A backslash may hide any letter.
_MAYBE_SECRET = re.compile(
    r"auth|cookie|credential|cv[cv]|hmac|jwt|key|otp|pass|pin|pwd|secret|sig|token|url|\\",
    re.IGNORECASE,
)


_NOT_LETTERS = re.compile(r"[\W_]+")
NONE_CHOSEN: frozenset[str] = frozenset()


def plain_name(name: str) -> str:
    """Only the letters and digits: ``taxId``, ``tax_id`` and ``Tax-ID`` are the same field."""
    return _NOT_LETTERS.sub("", unicodedata.normalize("NFC", name)).casefold()


def _is_chosen(name: str, chosen: AbstractSet[str]) -> bool:
    if not chosen:
        return False
    if plain_name(name) in chosen:
        return True
    if name.isascii():
        return False
    # Headers, and bodies with an invalid byte, are read as Latin-1, whatever they are.
    try:
        return plain_name(name.encode("latin-1").decode("utf-8")) in chosen
    except UnicodeError:
        return False


def _has_secret_part(key: str) -> bool:
    return not key.endswith(_IDEMPOTENCY_KEY) and not _SECRET_PARTS.isdisjoint(key.split("-"))


def _is_secret_header(name: str) -> bool:
    key = header_key(name)
    return is_sensitive_key(key) or key in _SECRET_HEADERS or _has_secret_part(key)


def _is_secret_field(name: str) -> bool:
    return name.lower() in _SECRET_FIELDS or is_sensitive_key(name)


def _is_secret_parameter(name: str) -> bool:
    return (
        name.lower() in _SECRET_PARAMETERS
        or is_sensitive_key(name)
        or _has_secret_part(words_of(name))
    )


def redact_header(name: str, value: str, chosen: AbstractSet[str] = NONE_CHOSEN) -> str:
    if _is_secret_header(name) or _is_chosen(name, chosen):
        return HIDDEN_VALUE
    if header_key(name) in _ADDRESS_HEADERS:
        value = _USER_INFO.sub(rf"\1{HIDDEN_VALUE}@", value)
        return "".join(
            part if part in "?#&" else _redact_pair(part, chosen, in_body=False)
            for part in re.split(r"([?#&])", value)
        )
    return value


def redact_query(query: str, chosen: AbstractSet[str] = NONE_CHOSEN) -> str:
    return "&".join(_redact_pair(pair, chosen, in_body=False) for pair in query.split("&"))


def redact_body(text: str, content_type: str | None, chosen: AbstractSet[str] = NONE_CHOSEN) -> str:
    """``text`` is a body or the start of one. JSON is recognised whatever type is declared."""
    is_form = (content_type or "").partition(";")[0].strip().lower() == _FORM_TYPE
    if is_form and not text.lstrip("\ufeff \t\r\n").startswith(("{", "[")):
        return "&".join(_redact_pair(pair, chosen, in_body=True) for pair in text.split("&"))
    return _redact_json(text, chosen)


def _redact_pair(pair: str, chosen: AbstractSet[str], *, in_body: bool) -> str:
    name, _, value = pair.partition("=")
    if not value:
        return pair
    full_name = unquote_plus(name)
    own_name = full_name.rstrip("[]").rpartition("[")[2]  # "cvc" in "card[cvc]"
    is_secret = _is_secret_field if in_body else _is_secret_parameter
    if (
        is_secret(own_name)
        or is_sensitive_key(full_name)
        or _is_chosen(full_name, chosen)
        # All of customer[name] and phone[0] belongs to the field, as in JSON.
        or (chosen and any(_is_chosen(part.rstrip("]"), chosen) for part in full_name.split("[")))
    ):
        return f"{name}={HIDDEN_VALUE}"
    if in_body and value.startswith(("{", "[", "%7B", "%7b", "%5B", "%5b")):
        nested = unquote_plus(value)
        shown = _redact_json(nested, chosen)
        return pair if shown == nested else f"{name}={quote_plus(shown)}"
    return pair


def _redact_json(text: str, chosen: AbstractSet[str]) -> str:
    shown: list[str] = []
    copied = 0
    for match in _STRING_OR_NAME.finditer(text):
        name, colon = match.groups()
        if colon is None or match.start() < copied:
            continue
        is_chosen = _is_chosen(_unquoted(name), chosen)
        if not is_chosen and not (_MAYBE_SECRET.search(name) and _is_secret_field(_unquoted(name))):
            continue
        start = match.end()
        end = _value_end(text, start)
        if end == start or (not is_chosen and text[start:end] in _NOT_SECRET):
            continue
        shown += (text[copied:start], _HIDDEN_JSON)
        copied = end
    return "".join((*shown, text[copied:]))


def _unquoted(string: str) -> str:
    if "\\" not in string:
        return string.strip('"')
    try:
        return str(json.loads(string, strict=False))
    except ValueError:
        return string.strip('"')


def _value_end(text: str, start: int) -> int:
    if string := _STRING.match(text, start):
        return string.end()
    if not text.startswith(("{", "["), start):
        scalar = _SCALAR.match(text, start)
        return scalar.end() if scalar else start
    depth = 0
    for token in _STRUCTURE.finditer(text, start):
        if token.group() in ("{", "["):
            depth += 1
        elif token.group() in ("}", "]"):
            depth -= 1
            if depth == 0:
                return token.end()
    return len(text)
