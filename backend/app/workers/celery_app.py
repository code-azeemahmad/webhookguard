"""Celery application factory (ADR-010 sync worker, ADR-023).

Redis is transport only (ADR-002): no result backend, and messages carry identifiers only
(FR-10). Delivery is at-least-once: late acks plus idempotent tasks, with PostgreSQL claims
(T030) and the sweeper (T035) as the authoritative recovery path.
"""

import uuid
from collections.abc import Callable
from typing import Any

from celery import Celery
from kombu import Exchange, Queue

from app.common.config import DEPLOYED_ENVS, Settings
from app.common.logging import configure_logging
from app.common.redis_client import validate_redis_url
from app.workers.heartbeat import HeartbeatStep
from app.workers.logs import install_celery_log_sanitizer
from app.workers.tasks import deliver_event

DELIVERY_QUEUE = "deliveries"
DELIVER_EVENT_TASK = "webhookguard.deliver_event"
# Every broker key starts with this, so the worker's Redis ACL can be ~wg:celery:*.
KEY_PREFIX = "wg:celery:"
# An unacked message is redelivered after this long. It must exceed the task hard time limit,
# or a running task would be handed to a second worker.
VISIBILITY_TIMEOUT_SECONDS = 600
TASK_TIME_LIMIT_SECONDS = 120
TASK_SOFT_TIME_LIMIT_SECONDS = 100
BROKER_SOCKET_TIMEOUT_SECONDS = 5.0


def celery_config(broker_url: str) -> dict[str, Any]:
    exchange = Exchange(DELIVERY_QUEUE, type="direct")
    return {
        "broker_url": broker_url,
        "broker_connection_retry_on_startup": True,
        "broker_transport_options": {
            "global_keyprefix": KEY_PREFIX,
            "visibility_timeout": VISIBILITY_TIMEOUT_SECONDS,
            "socket_timeout": BROKER_SOCKET_TIMEOUT_SECONDS,
            "socket_connect_timeout": BROKER_SOCKET_TIMEOUT_SECONDS,
        },
        # JSON only: a pickle message would execute code on deserialization.
        "task_serializer": "json",
        "accept_content": ["json"],
        "result_accept_content": ["json"],
        "result_backend": None,
        "task_ignore_result": True,
        "task_acks_late": True,
        "task_reject_on_worker_lost": True,
        "worker_prefetch_multiplier": 1,
        # True would kill requests in progress whenever Redis drops the connection. The
        # redelivered message is harmless: the claim refuses it (ADR-028).
        "worker_cancel_long_running_tasks_on_connection_loss": False,
        "task_time_limit": TASK_TIME_LIMIT_SECONDS,
        "task_soft_time_limit": TASK_SOFT_TIME_LIMIT_SECONDS,
        "task_queues": (Queue(DELIVERY_QUEUE, exchange, routing_key=DELIVERY_QUEUE),),
        "task_default_queue": DELIVERY_QUEUE,
        "task_default_exchange": DELIVERY_QUEUE,
        "task_default_routing_key": DELIVERY_QUEUE,
        "task_create_missing_queues": False,
        "task_always_eager": False,
        # No pub/sub: remote control and events would need channel permissions (ADR-023).
        "worker_enable_remote_control": False,
        "worker_send_task_events": False,
        "task_send_sent_event": False,
        "worker_hijack_root_logger": False,
        "worker_redirect_stdouts": False,
        "enable_utc": True,
        "timezone": "UTC",
    }


def _ignore(_: uuid.UUID) -> None:
    """For apps that only publish: they register the task but never run it."""


def create_celery_app(
    settings: Settings, process_event: Callable[[uuid.UUID], None] = _ignore
) -> Celery:
    """``process_event`` handles each valid event ID; the worker passes its processor."""
    if settings.redis_url is None:
        raise ValueError("REDIS_URL is not configured")
    broker_url = validate_redis_url(settings.redis_url.get_secret_value())
    app = Celery("webhookguard", set_as_current=False)
    app.conf.update(celery_config(broker_url))

    def deliver(*args: object, **kwargs: object) -> None:
        deliver_event(process_event, *args, **kwargs)

    # shared=False: Celery otherwise copies the first app's task into every later app in the
    # process, which would run the wrong ``process_event``.
    app.task(name=DELIVER_EVENT_TASK, ignore_result=True, typing=False, shared=False)(deliver)
    app.steps["consumer"].add(HeartbeatStep)
    return app


def install_worker_logging(settings: Settings) -> None:
    """JSON, redacted logging for the worker (connected to Celery's ``setup_logging``)."""
    configure_logging(
        settings.log_level,
        include_exception_messages=settings.app_env not in DEPLOYED_ENVS,
    )
    install_celery_log_sanitizer()
