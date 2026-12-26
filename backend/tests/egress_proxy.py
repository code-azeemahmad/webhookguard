"""The deployed egress proxy (ADR-026) as a test container, and how to talk to it."""

import socket
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
POLICY = REPO_ROOT / "infrastructure" / "egress" / "smokescreen.yaml"
PROXY_PORT = 4750
CONTAINER_POLICY = "/etc/smokescreen.yaml"


def deployed_image() -> str:
    compose = (REPO_ROOT / "docker-compose.yml").read_text().splitlines()
    [line] = [line for line in compose if "image: ghcr.io/stripe/smokescreen" in line]
    return line.split("image:", 1)[1].strip()


def proxy_container(**kwargs: Any) -> Any:
    from testcontainers.core.container import DockerContainer

    return (
        DockerContainer(deployed_image())
        .with_command(f"--config-file {CONTAINER_POLICY}")
        .with_volume_mapping(str(POLICY), CONTAINER_POLICY, "ro")
        .with_exposed_ports(PROXY_PORT)
        .with_kwargs(read_only=True, cap_drop=["ALL"], **kwargs)
    )


def connect_reply(address: tuple[str, int], target: str) -> tuple[int, bytes]:
    """Status and head of the answer the proxy gives a CONNECT for ``target``."""
    # Longer than the proxy's own connect timeout (10 s), so its 504 arrives first.
    with socket.create_connection(address, timeout=20) as conn:
        conn.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
        reply = b""
        while b"\r\n\r\n" not in reply:
            chunk = conn.recv(4096)
            if not chunk:
                break
            reply += chunk
        return int(reply.split(b" ", 2)[1]), reply


def connect(address: tuple[str, int], target: str) -> int:
    return connect_reply(address, target)[0]


def wait_until_ready(container: Any) -> tuple[str, int]:
    """The proxy's address, once it refuses what it must."""
    address = (container.get_container_host_ip(), int(container.get_exposed_port(PROXY_PORT)))
    deadline = time.monotonic() + 15
    while True:
        try:
            assert connect(address, "127.0.0.1:443") == 407
            return address
        except (OSError, IndexError):
            if time.monotonic() > deadline:
                raise
            time.sleep(0.2)
