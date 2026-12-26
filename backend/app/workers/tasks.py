"""Worker tasks. Messages carry identifiers only (FR-10); PostgreSQL holds the data.

Task bodies stay thin (coding-standards): the claim lives in delivery.py (ADR-025).
"""

import logging
import uuid
from collections.abc import Callable

logger = logging.getLogger(__name__)

CANONICAL_UUID_LENGTH = 36


def parse_event_id(value: object) -> uuid.UUID | None:
    """Accept only the canonical lowercase hyphenated form the publisher sends."""
    if not isinstance(value, str) or len(value) != CANONICAL_UUID_LENGTH:
        return None
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        return None
    return parsed if str(parsed) == value else None


def deliver_event(process: Callable[[uuid.UUID], None], *args: object, **kwargs: object) -> None:
    """Validate one message and hand its event ID to ``process``.

    Malformed messages are dropped (acked) rather than raised: retrying cannot fix them.
    Their contents are never logged.
    """
    event_id = parse_event_id(args[0]) if len(args) == 1 and not kwargs else None
    if event_id is None:
        logger.warning(
            "invalid_task_payload",
            extra={"task": "deliver_event", "arg_count": len(args), "kwarg_count": len(kwargs)},
        )
        return
    logger.info("delivery_task_received", extra={"event_id": str(event_id)})
    process(event_id)
