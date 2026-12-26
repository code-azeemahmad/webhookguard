"""The deployed egress proxy image with the deployed policy file (T031, ADR-026)."""

import socket
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[3]
POLICY = REPO_ROOT / "infrastructure" / "egress" / "smokescreen.yaml"
PROXY_PORT = 4750
CONTAINER_POLICY = "/etc/smokescreen.yaml"
# Names resolve through the container's hosts file: what a hostile DNS answer would return.
HOSTILE_NAMES = {
    "loopback.example.com": "127.0.0.1",
    "metadata.example.com": "169.254.169.254",
    "private.example.com": "10.0.0.5",
    "mapped.example.com": "::ffff:10.0.0.5",
}


def _image() -> str:
    compose = (REPO_ROOT / "docker-compose.yml").read_text().splitlines()
    [line] = [line for line in compose if "image: ghcr.io/stripe/smokescreen" in line]
    return line.split("image:", 1)[1].strip()


def _connect(address: tuple[str, int], target: str) -> int:
    """Status the proxy gives a CONNECT for ``target``."""
    # Longer than the proxy's own connect timeout (10 s), so its 504 arrives first.
    with socket.create_connection(address, timeout=20) as conn:
        conn.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
        return int(conn.recv(4096).split(b" ", 2)[1])


@pytest.fixture(scope="module")
def proxy() -> Iterator[tuple[str, int]]:
    from testcontainers.core.container import DockerContainer

    container = (
        DockerContainer(_image())
        .with_command(f"--config-file {CONTAINER_POLICY}")
        .with_volume_mapping(str(POLICY), CONTAINER_POLICY, "ro")
        .with_exposed_ports(PROXY_PORT)
        .with_kwargs(extra_hosts=HOSTILE_NAMES, read_only=True, cap_drop=["ALL"])
    )
    with container:
        address = (container.get_container_host_ip(), int(container.get_exposed_port(PROXY_PORT)))
        deadline = time.monotonic() + 15
        while True:
            try:
                assert _connect(address, "127.0.0.1:443") == 407
                break
            except (OSError, IndexError):
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.2)
        yield address


@pytest.mark.parametrize(
    "host",
    [
        *HOSTILE_NAMES,
        "0.0.0.0",  # noqa: S104  # a target, not a bind address
        "0.1.2.3",
        "10.243.0.10",
        "100.64.0.1",
        "127.0.0.1",
        "127.0.0.11",  # Docker's DNS resolver
        "169.254.169.254",
        "172.17.0.1",
        "192.0.0.1",
        "192.0.2.1",
        "192.88.99.1",
        "192.168.1.1",
        "198.18.0.1",
        "198.51.100.1",
        "203.0.113.1",
        "224.0.0.1",
        "240.0.0.1",
        "255.255.255.255",
        "[::]",
        "[::1]",
        "[::127.0.0.1]",
        "[::ffff:127.0.0.1]",
        "[::ffff:169.254.169.254]",
        "[64:ff9b::7f00:1]",
        "[64:ff9b:1::7f00:1]",
        "[100::1]",
        "[2001:0:7f00:1::1]",
        "[2001:db8::1]",
        "[2002:7f00:1::]",
        "[3fff::1]",
        "[5f00::1]",
        "[fc00::1]",
        "[fd00::1]",
        "[fe80::1]",
        "[fec0::1]",
        "[ff02::1]",
    ],
)
def test_non_public_destinations_are_refused(proxy: tuple[str, int], host: str) -> None:
    assert _connect(proxy, f"{host}:443") == 407


@pytest.mark.parametrize("host", ["1.1.1.1", "[2606:4700:4700::1111]"])
def test_public_destinations_pass_the_policy(proxy: tuple[str, int], host: str) -> None:
    # Whether the connection then succeeds depends on this machine's network, so only a
    # policy refusal fails the test.
    assert _connect(proxy, f"{host}:443") in {200, 502, 504}


def test_plain_http_requests_are_checked_too(proxy: tuple[str, int]) -> None:
    with socket.create_connection(proxy, timeout=10) as conn:
        conn.sendall(b"GET http://169.254.169.254/ HTTP/1.1\r\nHost: 169.254.169.254\r\n\r\n")
        assert conn.recv(4096).split(b" ", 2)[1] == b"407"
