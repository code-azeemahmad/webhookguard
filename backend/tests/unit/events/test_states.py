"""Event state machine (T030, ADR-025)."""

import itertools

import pytest

from app.modules.events.models import EventStatus
from app.modules.events.states import (
    REPLAYABLE_STATUSES,
    TERMINAL_STATUSES,
    InvalidTransitionError,
    ensure_transition,
)

S = EventStatus
ALLOWED = {
    (S.PENDING, S.PROCESSING),
    (S.PENDING, S.RETRY_SCHEDULED),  # its destination host is busy
    (S.PENDING, S.DEAD),
    (S.PENDING, S.CANCELLED),
    (S.PROCESSING, S.PROCESSING),  # an expired lease is re-claimed
    (S.PROCESSING, S.PENDING),  # released before any work started
    (S.PROCESSING, S.DELIVERED),
    (S.PROCESSING, S.RETRY_SCHEDULED),
    (S.PROCESSING, S.DEAD),
    (S.PROCESSING, S.CANCELLED),
    (S.RETRY_SCHEDULED, S.PROCESSING),
    (S.RETRY_SCHEDULED, S.RETRY_SCHEDULED),  # its destination host is busy
    (S.RETRY_SCHEDULED, S.DEAD),
    (S.RETRY_SCHEDULED, S.CANCELLED),
}


@pytest.mark.parametrize(("current", "new"), list(itertools.product(S, S)))
def test_every_transition_is_allowed_or_rejected(current: S, new: S) -> None:
    if (current, new) in ALLOWED:
        ensure_transition(current, new)
    else:
        with pytest.raises(InvalidTransitionError, match=f"{current.value} -> {new.value}"):
            ensure_transition(current, new)


def test_terminal_statuses_have_no_way_out() -> None:
    assert TERMINAL_STATUSES == {S.DELIVERED, S.DEAD, S.CANCELLED}


def test_only_delivered_and_dead_events_can_be_replayed() -> None:
    assert REPLAYABLE_STATUSES == {S.DELIVERED, S.DEAD}
