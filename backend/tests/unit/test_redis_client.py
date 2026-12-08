import pytest

from app.common.checks import CheckStatus
from app.common.config import AppEnv, Settings
from app.common.redis_client import check_redis, create_redis_client, validate_redis_url


@pytest.mark.parametrize("url", ["redis://r:6379/0", "rediss://:pw@r:6380/1"])
def test_validate_redis_url_accepts_redis_schemes(url: str) -> None:
    assert validate_redis_url(url) == url


@pytest.mark.parametrize("url", ["http://r", "unix:///tmp/r.sock", "redis-pw-zz9"])
def test_validate_redis_url_rejects_other_schemes_without_echo(url: str) -> None:
    with pytest.raises(ValueError, match="REDIS_URL") as exc_info:
        validate_redis_url(url)

    assert "pw-zz9" not in str(exc_info.value)


def test_create_redis_client_requires_url() -> None:
    with pytest.raises(ValueError, match="REDIS_URL is not configured"):
        create_redis_client(Settings(app_env=AppEnv.TEST))


def test_create_redis_client_sets_timeouts_and_hides_password() -> None:
    client = create_redis_client(
        Settings(app_env=AppEnv.TEST, redis_url="redis://:redis-pw-zz9@r:6379/0")
    )

    kwargs = client.connection_pool.connection_kwargs
    assert kwargs["socket_connect_timeout"] > 0
    assert kwargs["socket_timeout"] > 0
    assert "redis-pw-zz9" not in repr(client)


async def test_check_redis_not_configured() -> None:
    assert await check_redis(None) is CheckStatus.NOT_CONFIGURED


async def test_check_redis_unavailable(caplog: pytest.LogCaptureFixture) -> None:
    client = create_redis_client(
        Settings(app_env=AppEnv.TEST, redis_url="redis://:redis-pw-zz9@127.0.0.1:1/0")
    )
    try:
        status = await check_redis(client)
    finally:
        await client.aclose()

    assert status is CheckStatus.UNAVAILABLE
    assert "redis-pw-zz9" not in caplog.text
    assert any(getattr(r, "check", None) == "redis" for r in caplog.records)
