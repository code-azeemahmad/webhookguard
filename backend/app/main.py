"""FastAPI application factory."""

from fastapi import FastAPI

from app.api import health
from app.api.v1.router import router as api_v1_router
from app.common.config import Settings, get_settings
from app.common.errors import register_exception_handlers


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    # Logging is configured by the process entry point (app/asgi.py), not here, so the
    # factory has no process-wide side effects. Docs stay available in staging (ADR-011).
    docs_enabled = not settings.is_production
    app = FastAPI(
        title="WebhookGuard",
        version="0.1.0",
        openapi_url="/openapi.json" if docs_enabled else None,
        docs_url="/docs" if docs_enabled else None,
        redoc_url=None,
    )
    app.state.settings = settings

    register_exception_handlers(app)
    app.include_router(health.router)
    app.include_router(api_v1_router)
    return app
