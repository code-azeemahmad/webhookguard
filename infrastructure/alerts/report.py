"""Tells a service outside this server once a minute how things are (ADR-060).

The service sends the emails: when a problem is reported, and when no report comes any more.
Only names of problems leave the server. What to do about each: docs/deployment.md, "Alerts".

run: report every minute.  problems: show them, report nothing.  test: report a test problem.
greet: write a line into the service's log, which changes nothing: does the address work?
"""

import http.client
import json
import os
import shutil
import ssl
import sys
import time
import urllib.request
from pathlib import Path
from typing import NamedTuple

INTERVAL_SECONDS = 60
TIMEOUT_SECONDS = 10
# Our own checks must fail this often in a row. Prometheus waits by itself before an alert fires.
CHECKS_IN_A_ROW = 3
# certbot renews 30 days before the end.
CERTIFICATE_DAYS = 14
MIN_FREE_DISK = 0.10
DAY = 86400
BACKUP_MARKER = Path("/backup-cache/last-success")
PROMETHEUS = "http://prometheus:9090"


def say(message: str) -> None:
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    print(f"{now} {message}", file=sys.stderr, flush=True)


class State(NamedTuple):
    counts: dict[str, int]  # how often in a row each of our own checks failed
    alerts: list[str]  # of Prometheus


START = State({}, [])


def firing_alerts(prometheus: str, before: list[str]) -> list[str] | None:
    """None if Prometheus does not answer. After a restart it calls an alert "pending" again."""
    try:
        address = f"{prometheus}/api/v1/alerts"
        with urllib.request.urlopen(address, timeout=TIMEOUT_SECONDS) as answer:  # noqa: S310
            alerts = [
                (a["labels"]["alertname"], a["state"]) for a in json.load(answer)["data"]["alerts"]
            ]
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as error:
        say(f"alerts_unavailable {type(error).__name__}")
        return None
    return sorted({name for name, state in alerts if state == "firing" or name in before})


def certificate_problems(ends: float, now: float) -> list[str]:
    return ["CertificateExpiring"] if ends - now < CERTIFICATE_DAYS * DAY else []


def public_address(domain: str, now: float) -> list[str]:
    """As a visitor: through DNS, the provider's firewall, Nginx and the certificate."""
    connection = http.client.HTTPSConnection(
        domain, timeout=TIMEOUT_SECONDS, context=ssl.create_default_context()
    )
    try:
        connection.connect()
        certificate = connection.sock.getpeercert() or {}
        ends = ssl.cert_time_to_seconds(str(certificate["notAfter"]))
        connection.request("GET", "/health")
        status = connection.getresponse().status
    except (OSError, http.client.HTTPException) as error:
        say(f"address_unreachable {type(error).__name__}")
        return ["AddressUnreachable"]
    finally:
        connection.close()
    unreachable = [] if status == http.client.OK else ["AddressUnreachable"]
    return unreachable + certificate_problems(ends, now)


def backup_problems(marker: Path, interval: int, started: float, now: float) -> list[str]:
    """The limit of "healthy" in infrastructure/backup/backup.sh: two missed backups."""
    try:
        last = float(marker.read_text())
    except FileNotFoundError:
        last = started  # a new server
    except (OSError, ValueError) as error:
        say(f"backup_marker_unreadable {type(error).__name__}")
        return ["BackupTooOld"]
    return ["BackupTooOld"] if now - last > interval * 2 + 1800 else []


def disk_problems(total: int, free: int) -> list[str]:
    return ["DiskAlmostFull"] if free < total * MIN_FREE_DISK else []


def own_problems(started: float) -> list[str]:
    now = time.time()
    disk = shutil.disk_usage(BACKUP_MARKER.parent)  # a volume: the server's disk
    return [
        *public_address(os.environ["WG_DOMAIN"], now),
        *backup_problems(
            BACKUP_MARKER, int(os.environ["WG_BACKUP_INTERVAL_SECONDS"]), started, now
        ),
        *disk_problems(disk.total, disk.free),
    ]


def count(counts: dict[str, int], found: list[str]) -> dict[str, int]:
    return {name: counts.get(name, 0) + 1 for name in found}


def lasting(counts: dict[str, int]) -> list[str]:
    return [name for name, times in counts.items() if times >= CHECKS_IN_A_ROW]


def post(url: str, body: str) -> bool:
    """The address is a secret: whoever has it can report that all is well."""
    try:
        request = urllib.request.Request(  # noqa: S310
            url,
            data=body.encode(),
            headers={"User-Agent": "alert-report", "Content-Type": "text/plain"},
        )
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as answer:  # noqa: S310
            accepted: bool = answer.read(100).strip() == b"OK"
    except (OSError, http.client.HTTPException, ValueError) as error:
        say(f"report_failed {type(error).__name__}")
        return False
    if not accepted:  # an unknown address gets "OK (not found)", also with status 200
        say("report_failed NotAccepted")
    return accepted


def greet(url: str) -> bool:
    return post(f"{url}/log", "Deployed")


def cycle(url: str, before: State, alerts: list[str] | None, own: list[str]) -> State:
    counts = count(before.counts, own if alerts is not None else ["AlertsUnavailable", *own])
    # Without an answer from Prometheus, what was wrong is taken to be wrong still.
    state = State(counts, before.alerts if alerts is None else alerts)
    problems = state.alerts + lasting(counts)
    if problems:
        post(f"{url}/fail", "\n".join(problems))
    elif counts:
        # Not yet a problem, but not "all is well" either: that would end an alert too early.
        post(f"{url}/log", f"Waiting: {' '.join(counts)}")
    else:
        post(url, "OK")
    if problems != before.alerts + lasting(before.counts):
        say(f"problems {' '.join(problems) or 'none'}")
    return state


def run(url: str) -> None:
    started = time.time()
    state = START
    while True:
        begun = time.monotonic()
        alerts = firing_alerts(PROMETHEUS, state.alerts)
        state = cycle(url, state, alerts, own_problems(started))
        time.sleep(max(1.0, INTERVAL_SECONDS - (time.monotonic() - begun)))


def main(command: str) -> int:
    if command == "problems":
        alerts = firing_alerts(PROMETHEUS, [])
        found = ["AlertsUnavailable"] if alerts is None else alerts
        print("\n".join(found + own_problems(time.time())) or "none")
        return 0
    url = os.environ.get("WG_ALERT_PING_URL", "")
    if not url:
        say("WG_ALERT_PING_URL is not set: alerts reach nobody")
        if command != "run":
            return 1
        while True:  # ending would only make Docker start it again and again
            time.sleep(DAY)
    if not url.startswith("https://"):
        say("WG_ALERT_PING_URL must start with https://")
        return 1
    if command == "test":
        return 0 if post(f"{url}/fail", "TestAlert") else 1
    if command == "greet":
        return 0 if greet(url) else 1
    run(url)
    return 0


if __name__ == "__main__":
    if sys.argv[1:] not in (["run"], ["problems"], ["test"], ["greet"]):
        sys.exit("Usage: report.py run | problems | test | greet")
    sys.exit(main(sys.argv[1]))
