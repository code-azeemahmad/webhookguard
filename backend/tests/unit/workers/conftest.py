"""Worker unit-test fixtures."""

import logging
from collections.abc import Iterator

import pytest

from app.common.logging import UVICORN_LOGGERS


@pytest.fixture
def restore_logging() -> Iterator[None]:
    """Undo configure_logging(): root handlers/level and the uvicorn loggers it rewires."""
    root = logging.getLogger()
    saved_root = (list(root.handlers), root.level)
    saved = {
        name: (list(lg.handlers), lg.propagate, lg.disabled)
        for name in UVICORN_LOGGERS
        for lg in [logging.getLogger(name)]
    }
    yield
    root.handlers[:] = saved_root[0]
    root.setLevel(saved_root[1])
    for name, (handlers, propagate, disabled) in saved.items():
        lg = logging.getLogger(name)
        lg.handlers[:] = handlers
        lg.propagate = propagate
        lg.disabled = disabled
