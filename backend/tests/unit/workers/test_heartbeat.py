"""Worker heartbeat file and its health-check CLI (ADR-023)."""

import os
from pathlib import Path

from app.workers.heartbeat import is_fresh, main, touch


def test_touch_creates_and_refreshes_file(tmp_path: Path) -> None:
    path = tmp_path / "hb"
    touch(path)
    os.utime(path, (0, 0))

    touch(path)

    assert path.stat().st_mtime > 0


def test_is_fresh(tmp_path: Path) -> None:
    path = tmp_path / "hb"
    touch(path)
    mtime = path.stat().st_mtime

    assert is_fresh(path, max_age=30, now=mtime + 29) is True
    assert is_fresh(path, max_age=30, now=mtime + 31) is False


def test_missing_file_is_not_fresh(tmp_path: Path) -> None:
    assert is_fresh(tmp_path / "missing", max_age=30) is False


def test_cli_exit_codes(tmp_path: Path) -> None:
    path = tmp_path / "hb"
    assert main(["--path", str(path), "--max-age", "30"]) == 1
    touch(path)
    assert main(["--path", str(path), "--max-age", "30"]) == 0
    os.utime(path, (1, 1))
    assert main(["--path", str(path), "--max-age", "30"]) == 1
