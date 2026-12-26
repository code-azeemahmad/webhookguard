"""A real TLS webhook receiver behind a minimal CONNECT proxy, for transport tests.

The proxy sends every tunnel to the local receiver whatever name was asked for, so tests can
use ordinary public URLs on allowed ports without DNS or internet access.
"""

import socket
import ssl
import struct
import subprocess
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

RECEIVER_HOST = "receiver.example.com"
OK_RESPONSE = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"

Respond = Callable[[ssl.SSLSocket], None]


def make_certificate(directory: Path, host: str = RECEIVER_HOST) -> tuple[Path, Path]:
    """Self-signed certificate for ``host``: (certificate, key)."""
    cert, key = directory / "cert.pem", directory / "key.pem"
    subprocess.run(  # noqa: S603  # fixed arguments
        [  # noqa: S607
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
            "-subj", f"/CN={host}", "-addext", f"subjectAltName=DNS:{host}",
            "-keyout", str(key), "-out", str(cert),
        ],
        check=True,
        capture_output=True,
    )  # fmt: skip
    return cert, key


def _read_head(conn: socket.socket) -> bytes:
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = conn.recv(65536)
        if not chunk:
            break
        data += chunk
    return data


class TlsReceiver:
    """Proxy and receiver on one port: answers CONNECT, then speaks TLS on the same socket."""

    def __init__(self, cert: Path, key: Path) -> None:
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(cert, key)
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.proxy_url = f"http://127.0.0.1:{self._listener.getsockname()[1]}"
        self.connect_reply = b"HTTP/1.1 200 OK\r\n\r\n"
        self.reset_after_connect = False
        self.respond: Respond = lambda conn: conn.sendall(OK_RESPONSE)
        self.connects: list[str] = []
        self.requests: list[tuple[bytes, bytes]] = []  # (head, body)
        self.stopped = threading.Event()

    def serve(self) -> None:
        while not self.stopped.is_set():
            try:
                conn, _ = self._listener.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def close(self) -> None:
        self.stopped.set()
        self._listener.close()

    def _handle(self, conn: socket.socket) -> None:
        try:
            with conn:
                self.connects.append(_read_head(conn).split(b"\r\n", 1)[0].decode())
                conn.sendall(self.connect_reply)
                if b" 200 " not in self.connect_reply:
                    return
                if self.reset_after_connect:
                    # Close with RST instead of FIN.
                    conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                    return
                with self.context.wrap_socket(conn, server_side=True) as tls:
                    self._serve_request(tls)
        except OSError:
            pass  # the client hung up, which several tests provoke

    def _serve_request(self, tls: ssl.SSLSocket) -> None:
        head, _, body = _read_head(tls).partition(b"\r\n\r\n")
        if not head:
            return  # the client hung up without sending anything
        length = 0
        for line in head.split(b"\r\n")[1:]:
            name, _, value = line.partition(b":")
            if name.lower() == b"content-length":
                length = int(value)
        while len(body) < length:
            chunk = tls.recv(65536)
            if not chunk:
                return
            body += chunk
        self.requests.append((head, body))
        self.respond(tls)


@contextmanager
def running_receiver(cert: Path, key: Path) -> Iterator[TlsReceiver]:
    receiver = TlsReceiver(cert, key)
    threading.Thread(target=receiver.serve, daemon=True).start()
    try:
        yield receiver
    finally:
        receiver.close()
