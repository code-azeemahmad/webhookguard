"""Checks, from a container's place in the network, that the server's firewall is on (ADR-047).

egress: as the egress proxy. Only HTTPS ports and DNS may work.
closed: as Grafana. Nothing may work.
"""

import ipaddress
import socket
import sys
from pathlib import Path

PUBLIC_SERVER = "1.1.1.1"  # answers on both ports
PUBLIC_NAME = "example.com"
HTTPS_PORT = 443
FORBIDDEN_PORT = 80
SSH_PORT = 22
TIMEOUT_SECONDS = 3
REPAIR = "sudo scripts/firewall.sh install"


def answers(address: str, port: int) -> bool:
    """A refused connection is an answer too: the firewall drops without one."""
    try:
        with socket.create_connection((address, port), timeout=TIMEOUT_SECONDS):
            return True
    except ConnectionRefusedError:
        return True
    except OSError:
        return False


def resolves(name: str) -> bool:
    try:
        return bool(socket.getaddrinfo(name, HTTPS_PORT, socket.AF_INET))
    except OSError:
        return False


def server_addresses() -> list[str]:
    """The server's address in each network of this container: Docker takes the first one."""
    addresses = []
    for line in Path("/proc/net/route").read_text().splitlines()[1:]:
        fields = line.split()
        destination, mask = (int.from_bytes(bytes.fromhex(fields[i]), "little") for i in (1, 7))
        if mask:
            addresses.append(str(ipaddress.ip_address(destination + 1)))
    return addresses


def problems(place: str) -> list[str]:
    found = [
        f"the server itself can be reached at {address}: {REPAIR}"
        for address in server_addresses()
        if answers(address, SSH_PORT)
    ]
    if answers(PUBLIC_SERVER, FORBIDDEN_PORT):
        found.append(f"outgoing connections are not limited: {REPAIR}")
    if place == "egress":
        if not answers(PUBLIC_SERVER, HTTPS_PORT):
            found.append("HTTPS does not get out: deliveries would fail")
        if not resolves(PUBLIC_NAME):
            found.append("DNS does not work: deliveries would fail")
    else:
        if answers(PUBLIC_SERVER, HTTPS_PORT):
            found.append(f"HTTPS gets out: {REPAIR}")
        if resolves(PUBLIC_NAME):
            found.append("public names can be looked up, which can carry data out")
    return found


if __name__ == "__main__":
    if sys.argv[1:] not in (["egress"], ["closed"]):
        sys.exit("Usage: check.py egress | closed")
    result = problems(sys.argv[1])
    for problem in result:
        print(f"{sys.argv[1]}: {problem}", file=sys.stderr)
    sys.exit(1 if result else 0)
