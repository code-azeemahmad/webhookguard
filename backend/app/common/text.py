"""Shared text constraints for user-supplied display strings."""

import unicodedata
from typing import Annotated

from pydantic import AfterValidator, StringConstraints

DISPLAY_NAME_MAX_LENGTH = 100
# Control (Cc), format (Cf, e.g. bidi overrides), line/paragraph separators (Zl, Zp),
# private-use (Co), surrogate (Cs) and unassigned (Cn) characters could spoof or break the
# single-line dashboard, log and audit views where names are displayed.
_DISALLOWED_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp", "Co", "Cs", "Cn"})


def _printable(value: str) -> str:
    if any(unicodedata.category(c) in _DISALLOWED_CATEGORIES for c in value):
        raise ValueError("must not contain control, formatting or invisible characters")
    return value


DisplayName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=DISPLAY_NAME_MAX_LENGTH),
    AfterValidator(_printable),
]
