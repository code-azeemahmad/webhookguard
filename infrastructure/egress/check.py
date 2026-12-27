"""Checks that the server's firewall limits the egress network (ADR-047)."""

import socket
import sys

PUBLIC_SERVER = "1.1.1.1"  # answers on both ports
ALLOWED_PORT = 443
FORBIDDEN_PORT = 80


def reachable(port: int) -> bool:
    try:
        with socket.create_connection((PUBLIC_SERVER, port), timeout=5):
            return True
    except OSError:
        return False


if not reachable(ALLOWED_PORT):
    sys.exit("no way out at all: deliveries would fail")
if reachable(FORBIDDEN_PORT):
    sys.exit("outgoing connections are not limited: sudo scripts/firewall.sh install")
