"""infrastructure/alerts/report.py: runs on the server, outside the application (ADR-060)."""

import importlib.util
import json
import sys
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
def report(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    # scripts/deploy.sh refuses extra files in infrastructure/.
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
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
    reply = "OK"

    def do_GET(self) -> None:
        self._answer(json.dumps({"status": "success", "data": {"alerts": self.alerts}}))

    def do_POST(self) -> None:
        length = int(self.headers["Content-Length"])
        self.received.append((self.path, self.rfile.read(length).decode()))
        self._answer(self.reply)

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
    assert report.firing_alerts(url, []) == ["Backlog"]


def test_prometheus_that_does_not_answer_is_a_problem(report: ModuleType) -> None:
    assert report.firing_alerts("http://127.0.0.1:1", []) is None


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


def cycle(
    report: ModuleType, url: str, state: Any, own: list[str], prometheus: str | None = None
) -> Any:
    return report.cycle(
        f"{url}/id", state, report.firing_alerts(prometheus or url, state.alerts), own
    )


def test_problems_are_reported_until_they_are_gone(
    report: ModuleType, stub: tuple[str, type[Stub]]
) -> None:
    url, handler = stub
    state = cycle(report, url, report.START, [])
    handler.alerts = [{"state": "firing", "labels": {"alertname": "Backlog"}}]
    state = cycle(report, url, state, [])
    handler.alerts = []
    cycle(report, url, state, [])
    assert handler.received == [("/id", "OK"), ("/id/fail", "Backlog"), ("/id", "OK")]


def test_a_first_failure_is_neither_good_nor_bad_news(
    report: ModuleType, stub: tuple[str, type[Stub]]
) -> None:
    # Otherwise a restart of this service would report that all is well while a problem lasts.
    url, handler = stub
    state = report.START
    for _ in range(3):
        state = cycle(report, url, state, ["BackupTooOld"])
    assert [path for path, _ in handler.received] == ["/id/log", "/id/log", "/id/fail"]
    assert handler.received[0][1] == "Waiting: BackupTooOld"


def test_an_alert_lasts_while_prometheus_restarts(
    report: ModuleType, stub: tuple[str, type[Stub]]
) -> None:
    url, handler = stub
    handler.alerts = [{"state": "firing", "labels": {"alertname": "Backlog"}}]
    state = cycle(report, url, report.START, [])
    state = cycle(report, url, state, [], prometheus="http://127.0.0.1:1")
    # Prometheus waits again before it calls the alert firing.
    handler.alerts = [{"state": "pending", "labels": {"alertname": "Backlog"}}]
    cycle(report, url, state, [])
    assert handler.received == [("/id/fail", "Backlog")] * 3


def test_prometheus_that_stays_away_is_a_problem(
    report: ModuleType, stub: tuple[str, type[Stub]]
) -> None:
    url, handler = stub
    state = report.START
    for _ in range(3):
        state = cycle(report, url, state, [], prometheus="http://127.0.0.1:1")
    assert handler.received[-1] == ("/id/fail", "AlertsUnavailable")


@pytest.mark.parametrize("reply", ["OK (not found)", "OK (rate limited)", ""])
def test_an_address_the_service_does_not_know_is_a_failure(
    report: ModuleType, stub: tuple[str, type[Stub]], reply: str
) -> None:
    # It answers 200 all the same.
    url, handler = stub
    handler.reply = reply
    assert not report.post(f"{url}/id", "OK")


@pytest.mark.parametrize("address", ["hc-ping.com/private-id", "http://hc-ping.com/private-id"])
@pytest.mark.parametrize("command", ["run", "greet"])
def test_a_wrong_address_is_refused_and_not_shown(
    report: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: str,
    address: str,
) -> None:
    monkeypatch.setenv("WG_ALERT_PING_URL", address)
    assert report.main(command) == 1
    output = capsys.readouterr()
    assert "private-id" not in output.out + output.err


def test_a_greeting_does_not_change_the_state(
    report: ModuleType, stub: tuple[str, type[Stub]]
) -> None:
    url, handler = stub
    assert report.greet(f"{url}/id")
    assert handler.received == [("/id/log", "Deployed")]


def test_without_an_address_a_greeting_fails(
    report: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("WG_ALERT_PING_URL", raising=False)
    assert report.main("greet") == 1


def test_a_failed_report_does_not_show_the_address(
    report: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    assert not report.post("http://127.0.0.1:1/private-id", "OK")
    assert not report.post("127.0.0.1/private-id", "OK")
    output = capsys.readouterr()
    assert "report_failed" in output.err
    assert "private-id" not in output.out + output.err
