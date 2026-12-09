from datetime import timedelta

import pytest

from app.common.config import AppEnv, Settings
from app.modules.auth.service import LAST_SEEN_WRITE_INTERVAL, SessionPolicy


def test_write_interval_defaults_to_one_minute() -> None:
    policy = SessionPolicy.from_settings(Settings(app_env=AppEnv.TEST))

    assert policy.last_seen_write_interval == LAST_SEEN_WRITE_INTERVAL == timedelta(seconds=60)


@pytest.mark.parametrize("idle_seconds", [1, 30, 100])
def test_write_interval_is_well_inside_short_idle_timeouts(idle_seconds: int) -> None:
    policy = SessionPolicy.from_settings(
        Settings(app_env=AppEnv.TEST, session_idle_timeout_seconds=idle_seconds)
    )

    # Activity must refresh last_seen_at before the idle window closes.
    assert policy.last_seen_write_interval < policy.idle_timeout
    assert policy.last_seen_write_interval <= policy.idle_timeout / 4
