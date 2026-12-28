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


def firing_alerts(prometheus: str) -> list[str]:
    try:
        address = f"{prometheus}/api/v1/alerts"
        with urllib.request.urlopen(address, timeout=TIMEOUT_SECONDS) as answer:  # noqa: S310
            alerts = json.load(answer)["data"]["alerts"]
        return sorted({a["labels"]["alertname"] for a in alerts if a["state"] == "firing"})
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as error:
        say(f"alerts_unavailable {type(error).__name__}")
        return ["AlertsUnavailable"]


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
    request = urllib.request.Request(  # noqa: S310
        url,
        data=body.encode(),
        headers={"User-Agent": "alert-report", "Content-Type": "text/plain"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS):  # noqa: S310
            return True
    except (OSError, http.client.HTTPException, ValueError) as error:
        say(f"report_failed {type(error).__name__}")
        return False


def send(url: str, problems: list[str]) -> bool:
    return post(f"{url}/fail", "\n".join(problems)) if problems else post(url, "OK")


def run(url: str) -> None:
    started = time.time()
    counts: dict[str, int] = {}
    before: list[str] = []
    while True:
        begun = time.monotonic()
        alerts = firing_alerts(PROMETHEUS)
        waiting = [name for name in alerts if name == "AlertsUnavailable"]
        counts = count(counts, waiting + own_problems(started))
        problems = [name for name in alerts if name not in waiting] + lasting(counts)
        if problems != before:
            say(f"problems {' '.join(problems) or 'none'}")
            before = problems
        send(url, problems)
        time.sleep(max(1.0, INTERVAL_SECONDS - (time.monotonic() - begun)))


def main(command: str) -> int:
    if command == "problems":
        print("\n".join(firing_alerts(PROMETHEUS) + own_problems(time.time())) or "none")
        return 0
    url = os.environ.get("WG_ALERT_PING_URL", "")
    if not url:
        say("WG_ALERT_PING_URL is not set: alerts reach nobody")
        if command != "run":
            return 1
        while True:  # ending would only make Docker start it again and again
            time.sleep(DAY)
    if command == "test":
        return 0 if send(url, ["TestAlert"]) else 1
    if command == "greet":
        return 0 if post(f"{url}/log", "Deployed") else 1
    run(url)
    return 0


if __name__ == "__main__":
    if sys.argv[1:] not in (["run"], ["problems"], ["test"], ["greet"]):
        sys.exit("Usage: report.py run | problems | test | greet")
    sys.exit(main(sys.argv[1]))
