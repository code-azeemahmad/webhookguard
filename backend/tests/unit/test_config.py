from typing import Any

import pytest
from pydantic import ValidationError

from app.common.config import AppEnv, Settings

STRONG_SECRET = "x" * 48
PRODUCTION_REQUIRED: dict[str, Any] = {
    "database_url": "postgresql://u:p@db/wg",
    "redis_url": "redis://redis:6379/0",
    "secret_key": STRONG_SECRET,
}


def test_defaults_are_safe_for_local_development() -> None:
    settings = Settings(app_env=AppEnv.DEV)

    assert settings.max_request_size == 1_048_576
    assert settings.default_retry_limit > 0
    assert settings.default_delivery_timeout > 0
    assert settings.is_production is False


def test_settings_read_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("MAX_REQUEST_SIZE", "2048")

    settings = Settings()

    assert settings.app_env is AppEnv.TEST
    assert settings.max_request_size == 2048


@pytest.mark.parametrize("env", [AppEnv.STAGING, AppEnv.PRODUCTION])
@pytest.mark.parametrize("missing", sorted(PRODUCTION_REQUIRED))
def test_deployed_environments_fail_fast_when_required_setting_missing(
    env: AppEnv, missing: str
) -> None:
    values: dict[str, Any] = {k: v for k, v in PRODUCTION_REQUIRED.items() if k != missing}

    with pytest.raises(ValidationError, match=missing.upper()):
        Settings(app_env=env, **values)


def test_production_rejects_short_secret_key() -> None:
    values: dict[str, Any] = {**PRODUCTION_REQUIRED, "secret_key": "short"}

    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(app_env=AppEnv.PRODUCTION, **values)


def test_production_accepts_complete_configuration() -> None:
    settings = Settings(app_env=AppEnv.PRODUCTION, **PRODUCTION_REQUIRED)

    assert settings.is_production is True


def test_secrets_are_not_exposed_in_repr() -> None:
    settings = Settings(app_env=AppEnv.PRODUCTION, **PRODUCTION_REQUIRED)

    rendered = repr(settings) + str(settings)

    assert STRONG_SECRET not in rendered
    assert "u:p@" not in rendered


def test_settings_are_immutable() -> None:
    settings = Settings(app_env=AppEnv.DEV)

    with pytest.raises(ValidationError):
        settings.max_request_size = 1  # type: ignore[misc]


@pytest.mark.parametrize(
    ("field", "value"),
    [("max_request_size", 0), ("default_retry_limit", 0), ("default_delivery_timeout", 0)],
)
def test_limits_must_be_positive(field: str, value: int) -> None:
    overrides: dict[str, Any] = {field: value}

    with pytest.raises(ValidationError):
        Settings(app_env=AppEnv.DEV, **overrides)


@pytest.mark.parametrize(
    "overrides",
    [
        {"secret_key": "short"},
        {"redis_url": None},
        {"max_request_size": "not-a-number"},
    ],
)
def test_validation_errors_never_contain_secret_values(overrides: dict[str, Any]) -> None:
    values: dict[str, Any] = {**PRODUCTION_REQUIRED, **overrides}

    with pytest.raises(ValidationError) as exc_info:
        Settings(app_env=AppEnv.PRODUCTION, **values)

    rendered = str(exc_info.value)
    assert STRONG_SECRET not in rendered
    assert "u:p@" not in rendered
    assert "not-a-number" not in rendered


def test_app_env_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APP_ENV", raising=False)

    with pytest.raises(ValidationError, match="app_env"):
        Settings()


@pytest.mark.parametrize("blank", ["", "   "])
def test_deployed_environments_reject_blank_secrets(blank: str) -> None:
    values: dict[str, Any] = {**PRODUCTION_REQUIRED, "database_url": blank}

    with pytest.raises(ValidationError, match="DATABASE_URL"):
        Settings(app_env=AppEnv.PRODUCTION, **values)


def test_log_level_is_normalized_and_validated() -> None:
    assert Settings(app_env=AppEnv.DEV, log_level="debug").log_level == "DEBUG"

    with pytest.raises(ValidationError):
        Settings(app_env=AppEnv.DEV, log_level="verbose")


@pytest.mark.parametrize("field", ["secret_key", "database_url", "redis_url"])
def test_deployed_environments_reject_placeholder_secrets(field: str) -> None:
    placeholder = {
        "secret_key": "change-me-to-a-long-random-value-at-least-32-chars",
        "database_url": "postgresql://u:change-me-app@db/wg",
        "redis_url": "redis://:change-me-redis@redis:6379/0",
    }[field]
    values: dict[str, Any] = {**PRODUCTION_REQUIRED, field: placeholder}

    with pytest.raises(ValidationError, match=field.upper()) as exc_info:
        Settings(app_env=AppEnv.PRODUCTION, **values)

    assert "change-me-app" not in str(exc_info.value)


def test_dev_allows_placeholder_secrets() -> None:
    settings = Settings(app_env=AppEnv.DEV, secret_key="change-me-anything")  # noqa: S106

    assert settings.secret_key is not None
