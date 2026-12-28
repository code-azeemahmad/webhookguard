"""infrastructure/alerts/report.py: runs on the server, outside the application (ADR-060)."""

import importlib.util
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPT = Path(__file__).parents[3] / "infrastructure" / "alerts" / "report.py"
DAY = 86400
NOW = 1_800_000_000.0


@pytest.fixture
def report() -> ModuleType:
    spec = importlib.util.spec_from_file_location("alert_report", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # Some computers do not refuse connections, but let them wait.
    vars(module)["TIMEOUT_SECONDS"] = 1
    return module


class Stub(BaseHTTPRequestHandler):
    alerts: list[dict[str, Any]]
    received: list[tuple[str, str]]

    def do_GET(self) -> None:
        self._answer(json.dumps({"status": "success", "data": {"alerts": self.alerts}}))

    def do_POST(self) -> None:
        length = int(self.headers["Content-Length"])
        self.received.append((self.path, self.rfile.read(length).decode()))
        self._answer("OK")

    def _answer(self, body: str) -> None:
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture
def stub() -> Iterator[tuple[str, type[Stub]]]:
    handler = type("Handler", (Stub,), {"alerts": [], "received": []})
    server = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", handler
    server.shutdown()
    server.server_close()


def test_only_the_names_of_firing_alerts_are_reported(
    report: ModuleType, stub: tuple[str, type[Stub]]
) -> None:
    url, handler = stub
    handler.alerts = [
        {
            "state": "firing",
            "labels": {"alertname": "Backlog"},
            "annotations": {"summary": "secret"},
        },
        {"state": "firing", "labels": {"alertname": "Backlog", "job": "api"}},
        {"state": "pending", "labels": {"alertname": "DeadEvents"}},
    ]
    assert report.firing_alerts(url) == ["Backlog"]


def test_prometheus_that_does_not_answer_is_a_problem(report: ModuleType) -> None:
    assert report.firing_alerts("http://127.0.0.1:1") == ["AlertsUnavailable"]


def test_an_address_that_does_not_answer_is_a_problem(report: ModuleType) -> None:
    assert report.public_address("127.0.0.1:1", NOW) == ["AddressUnreachable"]


@pytest.mark.parametrize(("days", "expected"), [(13, ["CertificateExpiring"]), (15, [])])
def test_a_certificate_close_to_its_end_is_a_problem(
    report: ModuleType, days: int, expected: list[str]
) -> None:
    assert report.certificate_problems(NOW + days * DAY, NOW) == expected


def test_an_old_backup_is_a_problem(report: ModuleType, tmp_path: Path) -> None:
    marker = tmp_path / "last-success"
    marker.write_text(f"{int(NOW) - 8000}\n")
    assert report.backup_problems(marker, 3600, NOW - 10 * DAY, NOW) == []
    marker.write_text(f"{int(NOW) - 10000}\n")
    assert report.backup_problems(marker, 3600, NOW, NOW) == ["BackupTooOld"]


def test_a_new_server_has_time_for_its_first_backup(report: ModuleType, tmp_path: Path) -> None:
    missing = tmp_path / "last-success"
    assert report.backup_problems(missing, 3600, NOW - 60, NOW) == []
    assert report.backup_problems(missing, 3600, NOW - 10000, NOW) == ["BackupTooOld"]


def test_an_unreadable_marker_is_a_problem(report: ModuleType, tmp_path: Path) -> None:
    marker = tmp_path / "last-success"
    marker.write_text("nonsense")
    assert report.backup_problems(marker, 3600, NOW, NOW) == ["BackupTooOld"]


@pytest.mark.parametrize(("free", "expected"), [(9, ["DiskAlmostFull"]), (11, [])])
def test_little_free_disk_space_is_a_problem(
    report: ModuleType, free: int, expected: list[str]
) -> None:
    assert report.disk_problems(100, free) == expected


def test_a_problem_counts_only_when_it_lasts(report: ModuleType) -> None:
    counts: dict[str, int] = {}
    for expected in ([], [], ["AddressUnreachable"]):
        counts = report.count(counts, ["AddressUnreachable"])
        assert report.lasting(counts) == expected
    counts = report.count(counts, [])
    assert report.lasting(counts) == []


def test_success_and_failure_go_to_different_addresses(
    report: ModuleType, stub: tuple[str, type[Stub]]
) -> None:
    url, handler = stub
    assert report.send(f"{url}/id", [])
    assert report.send(f"{url}/id", ["Backlog", "DiskAlmostFull"])
    assert handler.received == [("/id", "OK"), ("/id/fail", "Backlog\nDiskAlmostFull")]


def test_a_greeting_does_not_change_the_state(
    report: ModuleType, stub: tuple[str, type[Stub]], monkeypatch: pytest.MonkeyPatch
) -> None:
    url, handler = stub
    monkeypatch.setenv("WG_ALERT_PING_URL", f"{url}/id")
    assert report.main("greet") == 0
    assert handler.received == [("/id/log", "Deployed")]


def test_without_an_address_a_greeting_fails(
    report: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("WG_ALERT_PING_URL", raising=False)
    assert report.main("greet") == 1


def test_a_failed_report_does_not_show_the_address(
    report: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    assert not report.send("http://127.0.0.1:1/private-id", ["Backlog"])
    output = capsys.readouterr()
    assert "report_failed" in output.err
    assert "private-id" not in output.out + output.err
