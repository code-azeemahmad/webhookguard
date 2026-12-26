"""The deployed egress proxy image with the deployed policy file (T031, ADR-026)."""

import socket
from collections.abc import Iterator

import pytest

from tests.egress_proxy import connect, proxy_container, wait_until_ready

pytestmark = pytest.mark.integration

# Names resolve through the container's hosts file: what a hostile DNS answer would return.
HOSTILE_NAMES = {
    "loopback.example.com": "127.0.0.1",
    "metadata.example.com": "169.254.169.254",
    "private.example.com": "10.0.0.5",
    "mapped.example.com": "::ffff:10.0.0.5",
}


@pytest.fixture(scope="module")
def proxy() -> Iterator[tuple[str, int]]:
    with proxy_container(extra_hosts=HOSTILE_NAMES) as container:
        yield wait_until_ready(container)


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
        "168.63.129.16",  # Azure's platform services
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
    assert connect(proxy, f"{host}:443") == 407


@pytest.mark.parametrize("host", ["1.1.1.1", "[2606:4700:4700::1111]"])
def test_public_destinations_pass_the_policy(proxy: tuple[str, int], host: str) -> None:
    # Whether the connection then succeeds depends on this machine's network, so only a
    # policy refusal fails the test.
    assert connect(proxy, f"{host}:443") in {200, 502, 504}


def test_plain_http_requests_are_checked_too(proxy: tuple[str, int]) -> None:
    with socket.create_connection(proxy, timeout=10) as conn:
        conn.sendall(b"GET http://169.254.169.254/ HTTP/1.1\r\nHost: 169.254.169.254\r\n\r\n")
        assert conn.recv(4096).split(b" ", 2)[1] == b"407"
