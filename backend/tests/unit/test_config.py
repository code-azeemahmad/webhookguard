import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.common.config import (
    AppEnv,
    DispatcherSettings,
    Settings,
    SweeperSettings,
    WorkerSettings,
)

STRONG_SECRET = "x" * 48
ENCRYPTION_KEYS = "k1:" + "eHh4" * 10 + "eHg="  # 32 bytes in base64
PRODUCTION_REQUIRED: dict[str, Any] = {
    "database_url": "postgresql://u:p@db/wg",
    "redis_url": "redis://wg_api:redis-pw@redis:6379/0",
    "secret_key": STRONG_SECRET,
    "encryption_keys": ENCRYPTION_KEYS,
    "public_base_url": "https://wg.example.com",
}


def test_defaults_are_safe_for_local_development() -> None:
    settings = Settings(app_env=AppEnv.DEV)

    assert settings.max_request_size == 1_048_576
    assert settings.default_retry_limit > 0
    assert settings.default_delivery_timeout > 0
    assert settings.is_deployed is False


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

    assert settings.is_deployed is True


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


def test_session_defaults_are_provisional_values_from_adr_015() -> None:
    settings = Settings(app_env=AppEnv.DEV)

    assert settings.session_idle_timeout_seconds == 30 * 60
    assert settings.session_absolute_timeout_seconds == 7 * 24 * 60 * 60


def test_idle_timeout_cannot_exceed_absolute_lifetime() -> None:
    with pytest.raises(ValidationError, match="SESSION_IDLE_TIMEOUT"):
        Settings(
            app_env=AppEnv.DEV,
            session_idle_timeout_seconds=7200,
            session_absolute_timeout_seconds=3600,
        )


@pytest.mark.parametrize(
    ("env", "name", "secure"),
    [
        (AppEnv.DEV, "wg_session", False),
        (AppEnv.TEST, "wg_session", False),
        (AppEnv.PRODUCTION, "__Host-wg_session", True),
    ],
)
def test_session_cookie_name_and_secure_flag_follow_environment(
    env: AppEnv, name: str, secure: bool
) -> None:
    values: dict[str, Any] = PRODUCTION_REQUIRED if env is AppEnv.PRODUCTION else {}
    settings = Settings(app_env=env, **values)

    assert settings.session_cookie_name == name
    assert settings.session_cookie_secure is secure


def test_public_base_url_is_normalized_to_origin() -> None:
    settings = Settings(app_env=AppEnv.DEV, public_base_url="HTTP://LocalHost:8080/")

    assert settings.public_origin == "http://localhost:8080"


@pytest.mark.parametrize(
    "url",
    [
        "localhost:8080",
        "ftp://x",
        "http://x/path",
        "https://x?q=1",
        "https://user:pass@x",
        "https://user@x",
    ],
)
def test_public_base_url_must_be_a_bare_http_origin(url: str) -> None:
    with pytest.raises(ValidationError, match="PUBLIC_BASE_URL"):
        Settings(app_env=AppEnv.DEV, public_base_url=url)


def test_deployed_environments_require_https_public_base_url() -> None:
    values: dict[str, Any] = {**PRODUCTION_REQUIRED, "public_base_url": "http://wg.example.com"}

    with pytest.raises(ValidationError, match="PUBLIC_BASE_URL"):
        Settings(app_env=AppEnv.PRODUCTION, **values)


@pytest.mark.parametrize(
    "overrides",
    [
        {"default_retry_limit": 21},
        {"default_retry_limit": 0},
        {"default_delivery_timeout": 31},
        {"default_delivery_timeout": 0},
    ],
)
def test_delivery_defaults_are_bounded_like_endpoint_settings(
    overrides: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        Settings(app_env=AppEnv.DEV, **overrides)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "redis_url",
    [
        "redis://redis:6379/0",
        "redis://:pw@redis:6379/0",
        "redis://default:pw@r/0",
        "redis://wg_api@redis:6379/0",
        "redis://wg_api:@redis:6379/0",
    ],
)
def test_deployed_environments_require_a_named_redis_acl_user(redis_url: str) -> None:
    values: dict[str, Any] = {**PRODUCTION_REQUIRED, "redis_url": redis_url}

    with pytest.raises(
        ValidationError, match="REDIS_URL must name a Redis ACL user and password"
    ) as exc:
        Settings(app_env=AppEnv.PRODUCTION, **values)

    assert "pw@" not in str(exc.value)


WORKER_REQUIRED: dict[str, Any] = {
    **{k: v for k, v in PRODUCTION_REQUIRED.items() if k != "secret_key"},
    "egress_proxy_url": "http://egress-proxy:4750",
}


def test_worker_and_dispatcher_run_deployed_without_the_secret_key() -> None:
    worker = WorkerSettings(app_env=AppEnv.PRODUCTION, **WORKER_REQUIRED)
    dispatcher = DispatcherSettings(
        app_env=AppEnv.PRODUCTION,
        **{
            k: v
            for k, v in WORKER_REQUIRED.items()
            if k not in ("egress_proxy_url", "encryption_keys")
        },
    )

    assert worker.secret_key is None and dispatcher.secret_key is None
    assert dispatcher.encryption_keys is None


@pytest.mark.parametrize("model", [Settings, WorkerSettings])
def test_invalid_encryption_keys_stop_every_environment(model: type[Settings]) -> None:
    with pytest.raises(ValidationError, match="ENCRYPTION_KEYS") as exc:
        model(app_env=AppEnv.DEV, encryption_keys="k1:not-a-key-zz9")

    assert "zz9" not in str(exc.value)


def test_example_encryption_key_works_locally_and_is_refused_when_deployed() -> None:
    example = (Path(__file__).parents[3] / ".env.example").read_text()
    [keys] = re.findall(r"^ENCRYPTION_KEYS=(.+)$", example, re.MULTILINE)
    Settings(app_env=AppEnv.DEV, encryption_keys=keys)

    renamed = f"{ENCRYPTION_KEYS},prod:{keys.partition(':')[2]}"
    for refused in (keys, renamed):  # the key itself is public, whatever its ID
        with pytest.raises(ValidationError, match="Placeholder values.*ENCRYPTION_KEYS"):
            Settings(
                app_env=AppEnv.PRODUCTION, **{**PRODUCTION_REQUIRED, "encryption_keys": refused}
            )


def test_deployed_sweeper_needs_only_the_database() -> None:
    url: dict[str, Any] = {"public_base_url": "https://wg.example.com"}
    SweeperSettings(app_env=AppEnv.PRODUCTION, database_url="postgresql://u:p@db/wg", **url)

    with pytest.raises(ValidationError, match="DATABASE_URL"):
        SweeperSettings(app_env=AppEnv.PRODUCTION, **url)


@pytest.mark.parametrize(
    "missing", ["database_url", "redis_url", "egress_proxy_url", "encryption_keys"]
)
def test_deployed_worker_fails_fast_when_required_setting_missing(missing: str) -> None:
    values = {k: v for k, v in WORKER_REQUIRED.items() if k != missing}

    with pytest.raises(ValidationError, match=missing.upper()):
        WorkerSettings(app_env=AppEnv.PRODUCTION, **values)


@pytest.mark.parametrize("missing", ["database_url", "redis_url"])
def test_deployed_dispatcher_fails_fast_when_required_setting_missing(missing: str) -> None:
    values = {k: v for k, v in WORKER_REQUIRED.items() if k != missing}

    with pytest.raises(ValidationError, match=missing.upper()):
        DispatcherSettings(app_env=AppEnv.PRODUCTION, **values)


@pytest.mark.parametrize("model", [WorkerSettings, DispatcherSettings])
def test_other_deployed_checks_still_apply_to_background_processes(model: type[Settings]) -> None:
    values = {**WORKER_REQUIRED, "redis_url": "redis://:change-me@redis:6379/0"}

    with pytest.raises(ValidationError, match="REDIS_URL"):
        model(app_env=AppEnv.PRODUCTION, **values)


@pytest.mark.parametrize(
    "url",
    [
        "egress-proxy:4750",
        "https://egress-proxy:4750",
        "socks5://egress-proxy:4750",
        "http://egress-proxy",
        "http://egress-proxy:x",
        "http://egress-proxy:0",
        "http://egress-proxy:65536",
        "http://:4750",
        "http://user:pw-zz9@egress-proxy:4750",
        "http://egress-proxy:4750/path",
        "http://egress-proxy:4750?q=1",
    ],
)
def test_egress_proxy_url_must_be_a_bare_http_origin(url: str) -> None:
    with pytest.raises(ValidationError, match="EGRESS_PROXY_URL") as exc_info:
        WorkerSettings(app_env=AppEnv.TEST, egress_proxy_url=url)

    assert "pw-zz9" not in str(exc_info.value)


def test_only_the_worker_reads_the_egress_proxy_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("EGRESS_PROXY_URL", "")

    Settings()
    DispatcherSettings()
    with pytest.raises(ValidationError, match="EGRESS_PROXY_URL"):
        WorkerSettings()


@pytest.mark.parametrize("unset", [None, ""])
def test_the_dashboard_is_on_the_public_origin_by_default(unset: str | None) -> None:
    settings = Settings(
        app_env=AppEnv.DEV, public_base_url="https://api.example.com", dashboard_origin=unset
    )

    assert settings.browser_origin == "https://api.example.com"


def test_the_dashboard_can_have_an_origin_of_its_own() -> None:
    settings = Settings(
        app_env=AppEnv.DEV,
        public_base_url="https://api.example.com",
        dashboard_origin="HTTPS://App.example.com/",
    )

    assert settings.browser_origin == "https://app.example.com"
    assert settings.public_origin == "https://api.example.com"


@pytest.mark.parametrize("url", ["app.example.com", "https://x/path", "https://user@x", "*"])
def test_the_dashboard_origin_must_be_a_bare_http_origin(url: str) -> None:
    with pytest.raises(ValidationError, match="DASHBOARD_ORIGIN"):
        Settings(app_env=AppEnv.DEV, dashboard_origin=url)


def test_deployed_environments_require_https_for_the_dashboard() -> None:
    values: dict[str, Any] = {**PRODUCTION_REQUIRED, "dashboard_origin": "http://app.example.com"}

    with pytest.raises(ValidationError, match="DASHBOARD_ORIGIN must use https"):
        Settings(app_env=AppEnv.PRODUCTION, **values)
