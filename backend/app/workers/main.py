"""Worker entry point: ``celery --app=app.workers.main:celery_app worker ...`` (ADR-023)."""

from typing import Any

from celery.signals import setup_logging, worker_init

from app.common.config import WorkerSettings
from app.modules.delivery.transport import create_outbound_transport
from app.workers.celery_app import create_celery_app, install_worker_logging
from app.workers.delivery import DeliveryProcessor, check_database, lazy_sessions

settings = WorkerSettings()
celery_app = create_celery_app(
    settings,
    DeliveryProcessor(
        lazy_sessions(settings),
        create_outbound_transport(settings),
        settings.tenant_delivery_limit,
        settings.destination_host_limit,
        settings.secret_cipher,
    ),
)


def _configure_logging(**_: Any) -> None:
    install_worker_logging(settings)


# A receiver on setup_logging stops Celery from installing its own (non-JSON) handlers.
setup_logging.connect(_configure_logging, weak=False)


def _check_database(**_: Any) -> None:
    # worker_init fires before setup_logging: without this the failure is logged as plain text.
    install_worker_logging(settings)
    check_database(settings)


worker_init.connect(_check_database, weak=False)
