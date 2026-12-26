"""Event state machine (T030, ADR-025).

Transitions within one delivery generation. Terminal states have no way out: a replay
starts a new generation instead of reviving the old one (ADR-031).
"""

from collections.abc import Mapping

from app.modules.events.models import EventStatus

_S = EventStatus

ALLOWED_TRANSITIONS: Mapping[EventStatus, frozenset[EventStatus]] = {
    # To retry_scheduled without an attempt: the destination host is busy (ADR-033).
    _S.PENDING: frozenset({_S.PROCESSING, _S.RETRY_SCHEDULED, _S.DEAD, _S.CANCELLED}),
    # To itself: an expired lease is re-claimed. To pending: released before work started.
    _S.PROCESSING: frozenset(
        {_S.PROCESSING, _S.PENDING, _S.DELIVERED, _S.RETRY_SCHEDULED, _S.DEAD, _S.CANCELLED}
    ),
    _S.RETRY_SCHEDULED: frozenset({_S.PROCESSING, _S.RETRY_SCHEDULED, _S.DEAD, _S.CANCELLED}),
    _S.DELIVERED: frozenset(),
    _S.DEAD: frozenset(),
    _S.CANCELLED: frozenset(),
}
TERMINAL_STATUSES = frozenset(s for s, targets in ALLOWED_TRANSITIONS.items() if not targets)
# Not cancelled: that happens only when the endpoint is deleted, which cannot be undone.
REPLAYABLE_STATUSES = frozenset({_S.DELIVERED, _S.DEAD})


class InvalidTransitionError(RuntimeError):
    """Programming error: a state change the state machine does not allow."""


def ensure_transition(current: EventStatus, new: EventStatus) -> None:
    if new not in ALLOWED_TRANSITIONS[current]:
        raise InvalidTransitionError(f"{current.value} -> {new.value}")
