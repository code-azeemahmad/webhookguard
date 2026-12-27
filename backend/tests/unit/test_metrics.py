"""Metrics of the processes and their own port (T060, ADR-042)."""

import re
import socket
import urllib.request
from pathlib import Path

import httpx
import pytest
import yaml  # type: ignore[import-untyped]
from fastapi import FastAPI
from prometheus_client import CollectorRegistry, generate_latest

from app.api.metrics import ApiMetrics
from app.common.config import AppEnv, Settings
from app.common.metrics import add_heartbeat_age, new_registry, serve_metrics
from app.main import create_app

REPO = Path(__file__).parents[3]
TOKEN = "wgc_" + "s3cret" * 7


def _text(registry: CollectorRegistry) -> str:
    return generate_latest(registry).decode()


@pytest.fixture
def app() -> FastAPI:
    app = create_app(
        Settings(app_env=AppEnv.TEST, database_url="postgresql://u:p@127.0.0.1:1/x_test")
    )

    @app.get("/broken")
    async def broken() -> None:
        raise RuntimeError("boom")

    return app


def _metrics(app: FastAPI) -> ApiMetrics:
    metrics = app.state.metrics
    assert isinstance(metrics, ApiMetrics)
    return metrics


def _requests(app: FastAPI, **labels: str) -> float | None:
    return _metrics(app).registry.get_sample_value("wg_http_requests_total", labels)


async def _call(app: FastAPI, method: str, path: str) -> httpx.Response:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            return await client.request(method, path)


async def test_requests_are_counted_by_route_never_by_path(app: FastAPI) -> None:
    await _call(app, "GET", f"/webhooks/in/{TOKEN}?sig=hidden")
    await _call(app, "GET", f"/nowhere/{TOKEN}")

    text = _text(_metrics(app).registry)
    assert "wg_http_requests_total{" in text
    assert "wg_http_request_duration_seconds_bucket{" not in text  # refused: 404
    assert TOKEN not in text and "hidden" not in text


async def test_errors_count_and_healthy_checks_do_not(app: FastAPI) -> None:
    await _call(app, "GET", "/broken")
    await _call(app, "GET", "/health")

    assert "wg_http_request_duration_seconds_bucket{" in _text(_metrics(app).registry)
    assert _requests(app, method="GET", route="/broken", status="500") == 1
    assert _requests(app, method="GET", route="/health", status="200") is None


async def test_invented_methods_share_one_label(app: FastAPI) -> None:
    await _call(app, "BREW", "/health")
    await _call(app, "MADEUP", "/health")

    text = _text(_metrics(app).registry)
    assert "BREW" not in text and "MADEUP" not in text
    assert 'method="OTHER"' in text


async def test_pool_use_is_reported(app: FastAPI) -> None:
    async with app.router.lifespan_context(app):
        registry = _metrics(app).registry
        assert registry.get_sample_value("wg_db_pool_connections_in_use") == 0
        assert registry.get_sample_value("wg_db_pool_connections_max") == 10


async def test_the_public_port_has_no_metrics(app: FastAPI) -> None:
    assert (await _call(app, "GET", "/metrics")).status_code == 404


def test_heartbeat_age(tmp_path: Path) -> None:
    registry = new_registry()
    add_heartbeat_age(registry, tmp_path / "beat")
    assert registry.get_sample_value("wg_heartbeat_age_seconds") == float("inf")

    (tmp_path / "beat").touch()
    age = registry.get_sample_value("wg_heartbeat_age_seconds")
    assert age is not None and 0 <= age < 5


def test_metrics_have_a_port_of_their_own() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = serve_metrics(Settings(app_env=AppEnv.TEST, metrics_port=port), new_registry())
    assert server is not None
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=5) as answer:
            assert b"process_" in answer.read()
    finally:
        server.shutdown()
        server.server_close()


def test_without_a_port_nothing_listens() -> None:
    assert serve_metrics(Settings(app_env=AppEnv.TEST), new_registry()) is None


def test_every_process_is_scraped_on_the_port_it_serves() -> None:
    compose = yaml.safe_load((REPO / "docker-compose.yml").read_text())
    scrape = yaml.safe_load((REPO / "infrastructure/prometheus/prometheus.yml").read_text())
    jobs = {job["job_name"]: job["dns_sd_configs"][0] for job in scrape["scrape_configs"]}

    assert set(jobs) == {"api", "worker", "dispatcher", "sweeper", "monitor"}
    for name, target in jobs.items():
        service = compose["services"][name]
        assert target["names"] == [name]
        assert str(target["port"]) == str(service["environment"]["METRICS_PORT"])
        assert "monitoring" in service["networks"]


def test_alerts_use_metrics_that_exist() -> None:
    """A renamed metric would silence its alert."""
    from app.workers.dispatcher import DispatcherMetrics
    from app.workers.monitor import SnapshotCollector
    from app.workers.sweeper import SweeperMetrics
    from tests.unit.workers.test_monitor import SNAPSHOT

    registry = new_registry()
    add_heartbeat_age(registry, Path("/nonexistent"))
    DispatcherMetrics(registry)
    SweeperMetrics(registry)
    collector = SnapshotCollector()
    collector.update(SNAPSHOT)
    registry.register(collector)
    api = ApiMetrics()
    api.observe("GET", "/x", 200, 0.1)
    exposed = _text(registry) + _text(api.registry)
    known = set(re.findall(r"^(wg_\w+)", exposed, re.MULTILINE))

    monitoring = [
        *(REPO / "infrastructure/prometheus").glob("*.yml"),
        *(REPO / "infrastructure/grafana").rglob("*.json"),
    ]
    used = {name for f in monitoring for name in re.findall(r"\bwg_[a-z_]+\b", f.read_text())}
    assert used and used <= known
