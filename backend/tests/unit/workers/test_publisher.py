"""enqueue_delivery publishes the event ID and nothing else (FR-10)."""

import json
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from celery import Celery

from app.common.config import AppEnv, Settings
from app.workers.celery_app import DELIVER_EVENT_TASK, DELIVERY_QUEUE, create_celery_app
from app.workers.publisher import enqueue_delivery


@pytest.fixture
def memory_app() -> Iterator[Celery]:
    app = create_celery_app(Settings(app_env=AppEnv.TEST, redis_url="redis://u:p@redis:6379/0"))
    app.conf.broker_url = "memory://"
    yield app
    with app.connection_for_write() as conn:
        conn.default_channel.queue_purge(DELIVERY_QUEUE)


def _take_one(app: Celery) -> Any:
    with app.connection_for_read() as conn:
        message = conn.default_channel.basic_get(DELIVERY_QUEUE, no_ack=True)
        assert message is not None
        assert conn.default_channel.basic_get(DELIVERY_QUEUE, no_ack=True) is None
        return message


def test_message_body_contains_only_the_event_id(memory_app: Celery) -> None:
    event_id = uuid.uuid4()

    enqueue_delivery(memory_app, event_id)

    message = _take_one(memory_app)
    assert message.content_type == "application/json"
    args, kwargs, _embed = json.loads(message.body)
    assert args == [str(event_id)]
    assert kwargs == {}
    assert message.headers["task"] == DELIVER_EVENT_TASK
    assert message.headers["argsrepr"] == repr([str(event_id)])
    assert message.headers["kwargsrepr"] == "{}"


@pytest.mark.parametrize("value", [str(uuid.uuid4()), uuid.uuid4().hex, 1, None])
def test_rejects_anything_but_uuid(memory_app: Celery, value: Any) -> None:
    with pytest.raises(TypeError):
        enqueue_delivery(memory_app, value)

    with memory_app.connection_for_read() as conn:
        assert conn.default_channel.basic_get(DELIVERY_QUEUE, no_ack=True) is None
