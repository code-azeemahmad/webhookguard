"""How many overviews may be counted at once (ADR-052)."""

import uuid

import pytest

from app.common.errors import AppError
from app.modules.analytics.service import MAX_AT_ONCE, OverviewSlots


def test_one_per_customer_and_a_few_in_all() -> None:
    slots = OverviewSlots()
    first = uuid.uuid4()

    with slots.take(first):
        with pytest.raises(AppError, match="being counted"), slots.take(first):
            pass
        others = [slots.take(uuid.uuid4()) for _ in range(MAX_AT_ONCE - 1)]
        for other in others:
            other.__enter__()
        with pytest.raises(AppError, match="being counted"), slots.take(uuid.uuid4()):
            pass
        for other in others:
            other.__exit__(None, None, None)
        with slots.take(uuid.uuid4()):
            pass


def test_a_failure_frees_the_place() -> None:
    slots = OverviewSlots()
    tenant = uuid.uuid4()
    with pytest.raises(RuntimeError), slots.take(tenant):
        raise RuntimeError("bug")
    with slots.take(tenant):
        pass


def test_most_connections_stay_free_for_captures() -> None:
    from app.common.config import Settings

    fields = Settings.model_fields
    connections = fields["db_pool_size"].default + fields["db_max_overflow"].default
    assert MAX_AT_ONCE <= connections / 3
