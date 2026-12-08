"""ASGI entry point: ``uvicorn app.asgi:app --no-access-log``."""

from app.common.config import get_settings
from app.common.logging import configure_logging
from app.main import create_app

settings = get_settings()
configure_logging(settings.log_level)
app = create_app(settings)
