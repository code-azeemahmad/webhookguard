"""Worker entry module wires settings, the app, and JSON logging (ADR-023)."""

import importlib
import logging
import sys
from pathlib import Path

import pytest
from celery.signals import setup_logging, worker_init, worker_ready

from app.common.config import AppEnv, WorkerSettings
from app.common.logging import JsonFormatter
from app.workers.celery_app import DELIVER_EVENT_TASK

MODULE = "app.workers.main"


@pytest.mark.usefixtures("restore_logging")
def test_entry_module_builds_app_and_owns_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("REDIS_URL", "redis://wg_worker:pw@redis:6379/0")
    monkeypatch.setenv("DATABASE_URL", "postgresql://wg_worker:pw@postgres:5432/wg")
    monkeypatch.setenv("EGRESS_PROXY_URL", "http://egress-proxy:4750")
    monkeypatch.delitem(sys.modules, MODULE, raising=False)
    try:
        main = importlib.import_module(MODULE)

        assert DELIVER_EVENT_TASK in main.celery_app.tasks
        # Connected with weak=False, so the receiver list holds the function itself.
        assert any(r is main._configure_logging for _, r in setup_logging.receivers)
        assert any(r is main._check_database for _, r in worker_init.receivers)
        assert any(r is main._serve_metrics for _, r in worker_ready.receivers)
        setup_logging.send(sender=None, loglevel="INFO", logfile=None, format="", colorize=False)
        root = logging.getLogger()
        assert any(isinstance(h.formatter, JsonFormatter) for h in root.handlers)
    finally:
        loaded = sys.modules.get(MODULE)
        if loaded is not None:
            setup_logging.disconnect(loaded._configure_logging)
            worker_init.disconnect(loaded._check_database)
            worker_ready.disconnect(loaded._serve_metrics)


def test_deployed_worker_starts_without_the_secret_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("REDIS_URL", "redis://wg_worker:pw@redis:6379/0")
    monkeypatch.setenv("DATABASE_URL", "postgresql://wg_worker:pw@postgres:5432/wg")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://wg.example.com")
    monkeypatch.setenv("ENCRYPTION_KEYS", "k1:" + "eHh4" * 10 + "eHg=")
    monkeypatch.setenv("EGRESS_PROXY_URL", "http://egress-proxy:4750")
    monkeypatch.delitem(sys.modules, MODULE, raising=False)
    try:
        main = importlib.import_module(MODULE)
        assert main.settings.secret_key is None
    finally:
        loaded = sys.modules.pop(MODULE, None)
        if loaded is not None:
            setup_logging.disconnect(loaded._configure_logging)
            worker_init.disconnect(loaded._check_database)


def test_entry_module_refuses_to_start_without_a_database(monkeypatch: pytest.MonkeyPatch) -> None:
    # Otherwise the worker would consume and drop messages without touching their events.
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("REDIS_URL", "redis://wg_worker:pw@redis:6379/0")
    monkeypatch.delitem(sys.modules, MODULE, raising=False)

    with pytest.raises(ValueError, match="DATABASE_URL"):
        importlib.import_module(MODULE)


def test_default_host_limit_does_not_let_one_tenant_fill_a_host() -> None:
    root = Path(__file__).parents[4]
    settings = WorkerSettings(app_env=AppEnv.TEST)
    limit = settings.destination_host_limit

    assert limit > settings.tenant_delivery_limit
    compose = (root / "docker-compose.yml").read_text()
    assert compose.count(f"DESTINATION_HOST_LIMIT: ${{DESTINATION_HOST_LIMIT:-{limit}}}") == 1
    assert f"\nDESTINATION_HOST_LIMIT={limit}\n" in (root / ".env.example").read_text()
