"""FastAPI application factory."""

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from fastapi import FastAPI

from app.api import health
from app.api.metrics import ApiMetrics
from app.api.request_log import RequestLogMiddleware
from app.api.v1.router import router as api_v1_router
from app.common.config import Settings, get_settings
from app.common.errors import register_exception_handlers
from app.common.rate_limits import RateLimiter
from app.common.redis_client import create_redis_client
from app.db.engine import create_async_db_engine, create_async_session_factory
from app.modules.analytics.service import OverviewSlots
from app.modules.ingestion.router import router as ingestion_router

Lifespan = Callable[[FastAPI], AbstractAsyncContextManager[None]]


def _build_lifespan(settings: Settings) -> Lifespan:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Engine creation parses DATABASE_URL (malformed URLs fail at startup); connectivity is
        # only exercised on first use and by /health/ready.
        engine = create_async_db_engine(settings) if settings.database_url else None
        app.state.db_engine = engine
        if engine is not None:
            app.state.metrics.watch_pool(engine, settings)
        app.state.db_session_factory = create_async_session_factory(engine) if engine else None
        redis = create_redis_client(settings) if settings.redis_url else None
        app.state.redis = redis
        app.state.rate_limiter = RateLimiter(redis)
        try:
            yield
        finally:
            if redis is not None:
                await redis.aclose()
            if engine is not None:
                await engine.dispose()

    return lifespan


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    # Logging is configured by the process entry point (app/asgi.py), not here, so the
    # factory has no process-wide side effects. No docs in staging: the page loads
    # its scripts from elsewhere, on the origin of the dashboard (ADR-045).
    docs_enabled = not settings.is_deployed
    app = FastAPI(
        title="WebhookGuard",
        version="0.1.0",
        openapi_url="/openapi.json" if docs_enabled else None,
        docs_url="/docs" if docs_enabled else None,
        redoc_url=None,
        lifespan=_build_lifespan(settings),
    )
    app.state.settings = settings
    app.state.metrics = metrics = ApiMetrics()  # served by the entry point, on its own port
    # Populated by lifespan; None until then so readiness/session deps fail cleanly (503).
    app.state.db_engine = None
    app.state.db_session_factory = None
    app.state.redis = None
    app.state.rate_limiter = RateLimiter(None)
    app.state.overview_slots = OverviewSlots()

    register_exception_handlers(app)
    app.add_middleware(RequestLogMiddleware, metrics=metrics)  # last added: outermost (ADR-011)
    app.include_router(health.router)
    app.include_router(api_v1_router)
    # Public ingestion, outside /api/v1 (docs/api.md).
    app.include_router(ingestion_router)
    return app
