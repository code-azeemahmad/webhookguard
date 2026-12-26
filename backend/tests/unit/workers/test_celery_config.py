"""Celery configuration invariants (ADR-023)."""

import logging
import uuid
from typing import Any

import pytest

from app.common.config import AppEnv, Settings
from app.common.logging import JsonFormatter
from app.workers.celery_app import (
    DELIVER_EVENT_TASK,
    DELIVERY_QUEUE,
    KEY_PREFIX,
    TASK_TIME_LIMIT_SECONDS,
    VISIBILITY_TIMEOUT_SECONDS,
    create_celery_app,
    install_worker_logging,
)
from app.workers.logs import CeleryLogSanitizer

BROKER_URL = "redis://wg_worker:worker-pw-zz9@redis:6379/0"


@pytest.fixture
def conf() -> Any:
    return create_celery_app(Settings(app_env=AppEnv.TEST, redis_url=BROKER_URL)).conf


def test_only_json_is_serialized_or_accepted(conf: Any) -> None:
    assert conf.task_serializer == "json"
    assert list(conf.accept_content) == ["json"]
    assert list(conf.result_accept_content) == ["json"]


def test_no_result_backend(conf: Any) -> None:
    assert conf.result_backend is None
    assert conf.task_ignore_result is True


def test_late_ack_and_single_prefetch(conf: Any) -> None:
    assert conf.task_acks_late is True
    assert conf.task_reject_on_worker_lost is True
    assert conf.worker_prefetch_multiplier == 1


def test_remote_control_and_events_disabled(conf: Any) -> None:
    assert conf.worker_enable_remote_control is False
    assert conf.worker_send_task_events is False
    assert conf.task_send_sent_event is False


def test_logging_is_not_hijacked(conf: Any) -> None:
    assert conf.worker_hijack_root_logger is False
    assert conf.worker_redirect_stdouts is False


def test_broker_keys_are_prefixed_for_the_acl(conf: Any) -> None:
    options = conf.broker_transport_options
    assert options["global_keyprefix"] == KEY_PREFIX == "wg:celery:"
    assert options["visibility_timeout"] == VISIBILITY_TIMEOUT_SECONDS
    assert options["socket_timeout"] > 0
    assert options["socket_connect_timeout"] > 0


def test_task_time_limit_is_below_visibility_timeout(conf: Any) -> None:
    # A task outliving the visibility timeout would be redelivered while still running.
    assert conf.task_time_limit == TASK_TIME_LIMIT_SECONDS
    assert conf.task_soft_time_limit < conf.task_time_limit < VISIBILITY_TIMEOUT_SECONDS


def test_single_declared_queue(conf: Any) -> None:
    assert [q.name for q in conf.task_queues] == [DELIVERY_QUEUE]
    assert conf.task_default_queue == DELIVERY_QUEUE
    assert conf.task_create_missing_queues is False


def test_eager_mode_is_off(conf: Any) -> None:
    assert conf.task_always_eager is False


def test_broker_url_comes_from_redis_url(conf: Any) -> None:
    assert conf.broker_url == BROKER_URL


def test_deliver_event_task_is_registered() -> None:
    app = create_celery_app(Settings(app_env=AppEnv.TEST, redis_url=BROKER_URL))
    assert DELIVER_EVENT_TASK in app.tasks
    assert app.tasks[DELIVER_EVENT_TASK].ignore_result is True


def test_requires_redis_url() -> None:
    with pytest.raises(ValueError, match="REDIS_URL is not configured"):
        create_celery_app(Settings(app_env=AppEnv.TEST))


def test_rejects_non_redis_url_without_echo() -> None:
    with pytest.raises(ValueError, match="REDIS_URL") as exc_info:
        create_celery_app(Settings(app_env=AppEnv.TEST, redis_url="amqp://u:pw-zz9@mq//"))
    assert "pw-zz9" not in str(exc_info.value)


@pytest.mark.usefixtures("restore_logging")
def test_install_worker_logging_uses_json_formatter_and_sanitizer() -> None:
    install_worker_logging(Settings(app_env=AppEnv.TEST, log_level="WARNING"))

    root = logging.getLogger()
    json_handlers = [h for h in root.handlers if isinstance(h.formatter, JsonFormatter)]
    assert json_handlers
    assert all(any(isinstance(f, CeleryLogSanitizer) for f in h.filters) for h in json_handlers)
    assert root.level == logging.WARNING


def test_each_app_runs_its_own_processor() -> None:
    # Celery shares tasks between apps by default: the second app would run the first's.
    settings = Settings(app_env=AppEnv.TEST, redis_url=BROKER_URL)
    first: list[uuid.UUID] = []
    second: list[uuid.UUID] = []
    apps = [create_celery_app(settings, first.append), create_celery_app(settings, second.append)]
    event_id = uuid.uuid4()

    for app in apps:
        app.finalize()
    apps[1].tasks[DELIVER_EVENT_TASK](str(event_id))

    assert (first, second) == ([], [event_id])
