import pytest

from app.common.config import AppEnv, Settings
from app.db.engine import (
    ASYNC_DRIVER,
    SYNC_DRIVER,
    async_connect_args,
    create_async_db_engine,
    create_migration_engine,
    create_sync_db_engine,
    sync_connect_args,
    to_driver_url,
)

DB_URL = "postgresql://wg:s3cr3t-pw@db:5432/webhookguard"


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {"app_env": AppEnv.TEST, "database_url": DB_URL, **overrides}
    return Settings(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "raw",
    [
        "postgres://u:p@h/d",
        "postgresql://u:p@h/d",
        "postgresql+psycopg://u:p@h/d",
        "postgresql+asyncpg://u:p@h/d",
    ],
)
@pytest.mark.parametrize("driver", [ASYNC_DRIVER, SYNC_DRIVER])
def test_to_driver_url_normalizes_postgres_schemes(raw: str, driver: str) -> None:
    url = to_driver_url(raw, driver)

    assert url.drivername == driver
    assert (url.username, url.password, url.host, url.database) == ("u", "p", "h", "d")


@pytest.mark.parametrize("raw", ["mysql://u:p@h/d", "sqlite:///x.db", "not a url ::: s3cr3t-pw"])
def test_to_driver_url_rejects_non_postgres_without_echoing_value(raw: str) -> None:
    with pytest.raises(ValueError, match="DATABASE_URL") as exc_info:
        to_driver_url(raw, ASYNC_DRIVER)

    assert "s3cr3t-pw" not in str(exc_info.value)
    assert exc_info.value.__cause__ is None


def test_async_engine_hides_parameters_and_password() -> None:
    engine = create_async_db_engine(_settings())

    assert engine.url.drivername == ASYNC_DRIVER
    assert engine.sync_engine.hide_parameters is True
    assert "s3cr3t-pw" not in repr(engine)


def test_sync_engine_hides_parameters_and_uses_psycopg() -> None:
    engine = create_sync_db_engine(_settings())

    assert engine.url.drivername == SYNC_DRIVER
    assert engine.hide_parameters is True
    assert "s3cr3t-pw" not in repr(engine)


def test_engine_pool_is_bounded_by_settings() -> None:
    engine = create_sync_db_engine(_settings(db_pool_size=3, db_max_overflow=2))

    assert engine.pool.size() == 3  # type: ignore[attr-defined]
    assert engine.pool._max_overflow == 2  # type: ignore[attr-defined]


@pytest.mark.parametrize("factory", [create_async_db_engine, create_sync_db_engine])
def test_engine_requires_database_url(factory: object) -> None:
    with pytest.raises(ValueError, match="DATABASE_URL is not configured"):
        factory(Settings(app_env=AppEnv.TEST))  # type: ignore[operator]


def test_async_connect_args_set_timeouts() -> None:
    settings = _settings(
        db_connect_timeout=3, db_statement_timeout_ms=1500, db_idle_in_transaction_timeout_ms=9000
    )

    args = async_connect_args(settings, ssl_mode=None)

    assert args == {
        "timeout": 3.0,
        "server_settings": {
            "statement_timeout": "1500",
            "idle_in_transaction_session_timeout": "9000",
        },
    }


def test_sync_connect_args_set_timeouts() -> None:
    settings = _settings(
        db_connect_timeout=3, db_statement_timeout_ms=1500, db_idle_in_transaction_timeout_ms=9000
    )

    assert sync_connect_args(settings) == {
        "connect_timeout": 3,
        "options": "-c statement_timeout=1500 -c idle_in_transaction_session_timeout=9000",
    }


@pytest.mark.parametrize("mode", ["disable", "prefer", "require", "verify-ca", "verify-full"])
def test_async_engine_moves_sslmode_into_ssl_connect_arg(mode: str) -> None:
    engine = create_async_db_engine(_settings(database_url=f"{DB_URL}?sslmode={mode}"))

    assert "sslmode" not in engine.url.query


def test_async_connect_args_carry_ssl_mode() -> None:
    assert async_connect_args(_settings(), ssl_mode="require")["ssl"] == "require"


def test_sync_engine_keeps_sslmode_for_libpq() -> None:
    engine = create_sync_db_engine(_settings(database_url=f"{DB_URL}?sslmode=require"))

    assert engine.url.query["sslmode"] == "require"


def test_async_engine_rejects_unknown_sslmode() -> None:
    with pytest.raises(ValueError, match="sslmode"):
        create_async_db_engine(_settings(database_url=f"{DB_URL}?sslmode=bogus"))


def test_migration_engine_uses_null_pool_and_hides_parameters() -> None:
    engine = create_migration_engine(DB_URL)

    assert type(engine.pool).__name__ == "NullPool"
    assert engine.hide_parameters is True
    assert engine.url.drivername == SYNC_DRIVER


def test_unit_tests_do_not_see_ambient_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    # The autouse fixture clears the environment before each test; anything set here is
    # test-local. Without it, an exported DATABASE_URL would leak into Settings().
    assert Settings(app_env=AppEnv.TEST).database_url is None
