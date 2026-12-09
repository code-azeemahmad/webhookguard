"""Embedded Celery worker and task-run recorder shared by integration tests (ADR-023)."""

import contextlib
import logging
import queue
import threading
from collections.abc import Iterator
from typing import Any

import celery
import pytest
from celery import Celery
from celery.contrib.testing.worker import TestWorkController, setup_app_for_worker
from celery.signals import task_postrun

TaskRuns = queue.Queue[tuple[str, tuple[Any, ...]]]
WORKER_START_TIMEOUT_SECONDS = 15


@pytest.fixture
def ran() -> Iterator[TaskRuns]:
    """Every finished task, as ``(task name, args)``, in completion order."""
    results: TaskRuns = queue.Queue()

    def on_postrun(sender: Any = None, args: Any = None, **_: Any) -> None:
        results.put((sender.name, tuple(args or ())))

    task_postrun.connect(on_postrun, weak=False)
    yield results
    task_postrun.disconnect(on_postrun)


@contextlib.contextmanager
def embedded_worker(app: Celery) -> Iterator[Any]:
    """Embedded solo worker. Unlike celery's start_worker, a failed start fails the test
    (with the worker's exception) instead of waiting forever. Restores the global logging
    level and current app that ``setup_app_for_worker`` changes."""
    root = logging.getLogger()
    saved_level = root.level
    previous_app = celery.current_app
    setup_app_for_worker(app, "INFO", None)
    worker = TestWorkController(
        app=app,
        concurrency=1,
        pool="solo",
        loglevel="INFO",
        logfile=None,
        ready_callback=None,
        without_heartbeat=True,
        without_mingle=True,
        without_gossip=True,
    )
    errors: list[BaseException] = []

    def run() -> None:
        try:
            worker.start()
        except BaseException as exc:  # surfaced to the test thread below
            errors.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        # TestWorkController sets _on_started from on_consumer_ready.
        if not worker._on_started.wait(WORKER_START_TIMEOUT_SECONDS):
            raise AssertionError(f"worker did not start: {errors or 'timeout'}")
        yield worker
    finally:
        worker.stop()
        thread.join(10)
        root.setLevel(saved_level)
        previous_app.set_current()
        previous_app.set_default()
    assert not thread.is_alive(), "worker thread did not stop"
    assert not errors, errors
