"""Worker liveness heartbeat (ADR-023).

Remote control is disabled, so ``celery inspect ping`` is unavailable. A consumer bootstep
touches a file while the consumer is connected; the container health check requires it fresh.
The step stops (and the file goes stale) when the broker connection is lost.

Assumptions (ADR-023): the timer runs on the consumer's event loop, so this shows the
consumer is connected and its loop is turning; with the prefork pool it does not show that
child processes make progress (T031/T040 may need a separate signal). Compose's
``restart: unless-stopped`` does not restart unhealthy containers; the check gates
``up --wait``, smoke runs and orchestrators that act on health.
"""

import argparse
import os
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from celery import bootsteps

HEARTBEAT_PATH = Path("/tmp/worker-heartbeat")  # noqa: S108  # private tmpfs in the container
HEARTBEAT_INTERVAL_SECONDS = 10.0
DEFAULT_MAX_AGE_SECONDS = 30.0
HEARTBEAT_PATH_SETTING = "wg_heartbeat_path"
HEARTBEAT_INTERVAL_SETTING = "wg_heartbeat_interval"


def touch(path: Path) -> None:
    path.touch(mode=0o600, exist_ok=True)
    os.utime(path)


def is_fresh(path: Path, max_age: float, now: float | None = None) -> bool:
    try:
        mtime = path.stat().st_mtime
    except FileNotFoundError:
        return False
    return (time.time() if now is None else now) - mtime <= max_age


class HeartbeatStep(bootsteps.StartStopStep):  # type: ignore[misc]
    """Consumer bootstep: runs only while the consumer is connected and consuming."""

    requires = ("celery.worker.consumer.tasks:Tasks",)

    def __init__(self, parent: Any, **kwargs: Any) -> None:
        super().__init__(parent, **kwargs)
        self._timer_entry: Any = None

    def start(self, parent: Any) -> None:
        conf = parent.app.conf
        path = Path(conf.get(HEARTBEAT_PATH_SETTING) or HEARTBEAT_PATH)
        interval = float(conf.get(HEARTBEAT_INTERVAL_SETTING) or HEARTBEAT_INTERVAL_SECONDS)
        touch(path)
        self._timer_entry = parent.timer.call_repeatedly(interval, touch, (path,), priority=10)

    def stop(self, parent: Any) -> None:
        if self._timer_entry is not None:
            self._timer_entry.cancel()
            self._timer_entry = None

    shutdown = stop


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Exit 0 if the worker heartbeat is fresh.")
    parser.add_argument("--path", type=Path, default=HEARTBEAT_PATH)
    parser.add_argument("--max-age", type=float, default=DEFAULT_MAX_AGE_SECONDS)
    options = parser.parse_args(argv)
    return 0 if is_fresh(options.path, options.max_age) else 1


if __name__ == "__main__":
    raise SystemExit(main())
