"""Worker entry point: ``celery --app=app.workers.main:celery_app worker ...`` (ADR-023)."""

from typing import Any

from celery.signals import setup_logging

from app.common.config import get_settings
from app.workers.celery_app import create_celery_app, install_worker_logging

settings = get_settings()
celery_app = create_celery_app(settings)


def _configure_logging(**_: Any) -> None:
    install_worker_logging(settings)


# A receiver on setup_logging stops Celery from installing its own (non-JSON) handlers.
setup_logging.connect(_configure_logging, weak=False)
