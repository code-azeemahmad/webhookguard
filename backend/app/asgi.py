"""ASGI entry point: ``uvicorn app.asgi:app --no-access-log``."""

from app.common.config import DEPLOYED_ENVS, get_settings
from app.common.logging import configure_logging
from app.common.metrics import serve_metrics
from app.main import create_app

settings = get_settings()
configure_logging(
    settings.log_level,
    include_exception_messages=settings.app_env not in DEPLOYED_ENVS,
)
app = create_app(settings)
serve_metrics(settings, app.state.metrics.registry)
