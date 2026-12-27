"""Fields a customer wants hidden when requests are shown: validation (T049, ADR-057)."""

from collections.abc import Iterable

from app.modules.endpoints.models import HIDDEN_FIELD_MAX_LENGTH, MAX_HIDDEN_FIELDS
from app.modules.security.redaction import plain_name


class InvalidHiddenFieldsError(ValueError):
    pass


def validate_hidden_fields(names: Iterable[str]) -> list[str]:
    """As written, without names that mean the same: ``taxId`` and ``tax_id`` match the same."""
    kept: dict[str, str] = {}
    for name in (raw.strip() for raw in names):
        if len(name) > HIDDEN_FIELD_MAX_LENGTH or not name.isprintable():
            raise InvalidHiddenFieldsError(
                f"A hidden field must have at most {HIDDEN_FIELD_MAX_LENGTH} printable characters."
            )
        # Otherwise "tax_id, phone" would be one name, and hide neither.
        if "," in name or ";" in name:
            raise InvalidHiddenFieldsError("Enter each hidden field on its own, without commas.")
        plain = plain_name(name)
        if not plain:
            raise InvalidHiddenFieldsError("A hidden field must contain a letter or a digit.")
        kept.setdefault(plain, name)
    if len(kept) > MAX_HIDDEN_FIELDS:
        raise InvalidHiddenFieldsError(f"At most {MAX_HIDDEN_FIELDS} hidden fields.")
    return list(kept.values())
