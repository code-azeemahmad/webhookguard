"""Metrics shared by all processes (T060, ADR-042).

Every process serves its metrics on a port of its own (``METRICS_PORT``), which Nginx never
forwards to. Labels must have few possible values: never an event, customer, endpoint or address
(NFR-08).
"""

import math
import time
from pathlib import Path
from wsgiref.simple_server import WSGIServer

from prometheus_client import CollectorRegistry, Gauge, ProcessCollector, start_http_server

from app.common.config import Settings


def new_registry() -> CollectorRegistry:
    """Not the library's global one: tests build many applications in one process."""
    registry = CollectorRegistry()
    ProcessCollector(registry=registry)
    return registry


def add_heartbeat_age(registry: CollectorRegistry, path: Path) -> None:
    """The age of the file that the health check reads. Unlike Prometheus's ``up``, it shows that
    the process does its work, not only that it runs."""

    def age() -> float:
        try:
            return max(0.0, time.time() - path.stat().st_mtime)
        except FileNotFoundError:
            return math.inf

    gauge = Gauge("wg_heartbeat_age_seconds", "Time since the last sign of work", registry=registry)
    gauge.set_function(age)


def serve_metrics(settings: Settings, registry: CollectorRegistry) -> WSGIServer | None:
    """Serve ``registry`` from a background thread; None if no port is configured."""
    if settings.metrics_port is None:
        return None
    server, _thread = start_http_server(settings.metrics_port, registry=registry)
    return server
