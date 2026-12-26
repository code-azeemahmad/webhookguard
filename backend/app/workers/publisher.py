"""The only producer API for worker tasks: event identifiers, never payloads (FR-10)."""

import uuid

from celery import Celery

from app.workers.celery_app import DELIVER_EVENT_TASK, DELIVERY_QUEUE


def enqueue_delivery(app: Celery, event_id: uuid.UUID) -> None:
    """Publish one delivery task. Raises on broker failure; never retries by itself.

    The dispatcher (T025) marks the outbox record published only after this returns.
    """
    if not isinstance(event_id, uuid.UUID):
        raise TypeError("event_id must be a uuid.UUID")
    app.send_task(
        DELIVER_EVENT_TASK,
        args=[str(event_id)],
        queue=DELIVERY_QUEUE,
        routing_key=DELIVERY_QUEUE,
        retry=False,
        ignore_result=True,
        # No declaration: Celery routes a direct queue through the anonymous exchange (an
        # LPUSH to the queue key), so publishing needs no binding. The worker declares the
        # queue when it consumes. This keeps the dispatcher's Redis user to PING + LPUSH.
        declare=[],
    )
