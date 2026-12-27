"""Metrics of the API (T060, ADR-042)."""

from prometheus_client import Counter, Gauge, Histogram
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.pool import QueuePool

from app.common.config import Settings
from app.common.metrics import new_registry

_REFUSED = range(400, 500)
# Most captures should take well under a second.
_DURATION_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0)


class ApiMetrics:
    def __init__(self) -> None:
        self.registry = new_registry()
        self._requests = Counter(
            "wg_http_requests",
            "Requests by route template; successful health checks are left out",
            ("method", "route", "status"),
            registry=self.registry,
        )
        self._durations = Histogram(
            "wg_http_request_duration_seconds",
            "Time to answer a request, without refused ones (4xx)",
            ("method", "route"),
            buckets=_DURATION_BUCKETS,
            registry=self.registry,
        )
        self._pool_in_use = Gauge(
            "wg_db_pool_connections_in_use", "Database connections in use", registry=self.registry
        )
        self._pool_max = Gauge(
            "wg_db_pool_connections_max",
            "Database connections this process may open",
            registry=self.registry,
        )

    def observe(self, method: str, route: str, status: int | None, seconds: float) -> None:
        """``method`` and ``route`` must come from a fixed set, never from the client."""
        self._requests.labels(method, route, "none" if status is None else str(status)).inc()
        # Anyone can send requests that are refused quickly, which would hide slow ones.
        if status is None or status not in _REFUSED:
            self._durations.labels(method, route).observe(seconds)

    def watch_pool(self, engine: AsyncEngine, settings: Settings) -> None:
        pool = engine.pool
        assert isinstance(pool, QueuePool)  # noqa: S101  # what create_async_engine uses
        self._pool_in_use.set_function(pool.checkedout)
        self._pool_max.set(settings.db_pool_size + settings.db_max_overflow)
