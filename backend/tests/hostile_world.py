"""What an attacker controls, for test_hostile_dns.py: a DNS server and a TLS web server.

Runs inside a container with nothing but the standard library: ``world <internal address>`` or,
for the internal server that must never be contacted, ``trap``.
"""

import re
import socket
import ssl
import struct
import sys
import threading
from collections import Counter

DOMAIN = "hostile.test"
CERTIFICATE_DIRECTORY = "/tls"
PORT = 443
A, CNAME, AAAA = 1, 5, 28

Record = tuple[str, int, bytes]  # (owner, type, data)


def _encoded(name: str) -> bytes:
    return b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0"


def _a(owner: str, address: str) -> Record:
    return owner, A, socket.inet_aton(address)


def _aaaa(owner: str, address: str) -> Record:
    return owner, AAAA, socket.inet_pton(socket.AF_INET6, address)


class Answers:
    """The first word of a name says how it behaves; the rest keeps tests apart."""

    def __init__(self, public: str, internal: str) -> None:
        self._public = public
        self._dead = public.rsplit(".", 1)[0] + ".250"  # public, but nobody is there
        self._internal = internal
        self._asked: Counter[str] = Counter()

    def __call__(self, name: str, record_type: int) -> list[Record]:
        behaviour = name.split(".", 1)[0].split("-", 1)[0]
        if record_type == AAAA:
            address = {
                "sixloopback": "::1",
                "sixmapped": f"::ffff:{self._internal}",
                "mixedsix": f"::ffff:{self._internal}",
            }.get(behaviour)
            return [_aaaa(name, address)] if address else []
        if record_type != A:
            return []
        asked = self._asked[name]
        self._asked[name] += 1
        public, internal = _a(name, self._public), _a(name, self._internal)
        target = f"internal.{DOMAIN}"
        return {
            "public": [public],
            "internal": [internal],
            "changing": [internal if asked % 2 else public],
            "rebinding": [internal if asked else public],
            "publicfirst": [public, internal],
            "internalfirst": [internal, public],
            "deadfirst": [_a(name, self._dead), internal],
            "mixedsix": [public],
            "sixloopback": [],
            "sixmapped": [],
            "alias": [(name, CNAME, _encoded(target)), _a(target, self._internal)],
            # The name that Docker itself knows the internal server by.
            "dockeralias": [(name, CNAME, _encoded("trap"))],
        }[behaviour]


def _question(query: bytes) -> tuple[str, int, int]:
    """(name, type, offset of the end)"""
    offset, labels = 12, []
    while query[offset]:
        end = offset + 1 + query[offset]
        labels.append(query[offset + 1 : end].decode())
        offset = end
    [record_type] = struct.unpack(">H", query[offset + 1 : offset + 3])
    return ".".join(labels).lower(), record_type, offset + 5


def serve_dns(answers: Answers) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server:
        server.bind(("0.0.0.0", 53))  # noqa: S104 - inside its container
        while True:
            query, client = server.recvfrom(4096)
            name, record_type, end = _question(query)
            records = answers(name, record_type) if name.endswith(DOMAIN) else []
            print("ASKED", name, record_type, flush=True)
            reply = query[:2] + b"\x81\x80" + struct.pack(">HHHH", 1, len(records), 0, 0)
            reply += query[12:end]
            for owner, kind, data in records:
                reply += _encoded(owner) + struct.pack(">HHIH", kind, 1, 0, len(data)) + data
            server.sendto(reply, client)


def _read_request(tls: ssl.SSLSocket) -> bytes:
    """All of it: closing a connection with unread data would reset it."""
    data = b""
    while True:
        head, end, body = data.partition(b"\r\n\r\n")
        length = re.search(rb"(?i)\r\ncontent-length: (\d+)", head)
        if end and len(body) >= (int(length[1]) if length else 0):
            return data
        chunk = tls.recv(65536)
        if not chunk:
            return data
        data += chunk


def _answer(conn: socket.socket, context: ssl.SSLContext) -> None:
    try:
        conn.settimeout(10)
        with context.wrap_socket(conn, server_side=True) as tls:
            path = _read_request(tls).split(b" ", 2)[1]
            if path == b"/redirect":
                location = f"Location: https://internal.{DOMAIN}/\r\n"
                head = f"HTTP/1.1 302 Found\r\n{location}Content-Length: 0\r\n\r\n"
            else:
                head = "HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n"
            tls.sendall(head.encode())
    except (OSError, IndexError):
        pass  # most tests only open a tunnel


def serve_https() -> None:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(f"{CERTIFICATE_DIRECTORY}/cert.pem", f"{CERTIFICATE_DIRECTORY}/key.pem")
    with socket.create_server(("0.0.0.0", PORT), backlog=128) as server:  # noqa: S104
        while True:
            conn, _ = server.accept()
            threading.Thread(target=_answer, args=(conn, context), daemon=True).start()


def serve_trap() -> None:
    """Prints the port of every visitor."""
    with socket.create_server(("0.0.0.0", PORT), backlog=128) as server:  # noqa: S104
        while True:
            conn, visitor = server.accept()
            print("VISITED", visitor[1], flush=True)
            conn.close()


def visits(log: str) -> list[int]:
    return [int(port) for port in re.findall(r"^VISITED (\d+)$", log, re.MULTILINE)]


if __name__ == "__main__":
    if sys.argv[1] == "trap":
        serve_trap()
    else:
        own_address = socket.gethostbyname(socket.gethostname())
        answers = Answers(own_address, sys.argv[2])
        threading.Thread(target=serve_https, daemon=True).start()
        serve_dns(answers)  # an unknown name ends the container, and with it the tests
