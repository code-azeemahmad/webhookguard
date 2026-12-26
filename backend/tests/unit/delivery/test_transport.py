"""Outbound transport over real sockets and TLS (T031, ADR-026)."""

import logging
import signal
import socket
import ssl
import struct
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from celery.exceptions import SoftTimeLimitExceeded

from app.common.config import AppEnv, WorkerSettings
from app.modules.delivery.transport import (
    FailureKind,
    OutboundError,
    OutboundResponse,
    OutboundTransport,
    create_outbound_transport,
)
from tests.tls_receiver import RECEIVER_HOST, TlsReceiver, make_certificate, running_receiver

SECRET = "url-secret-zz9"
URL = f"https://{RECEIVER_HOST}/hook?key={SECRET}"
RESPONSE_LIMIT = 1000


@pytest.fixture(scope="module")
def certificate(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    return make_certificate(tmp_path_factory.mktemp("tls"))


@pytest.fixture
def receiver(certificate: tuple[Path, Path]) -> Iterator[TlsReceiver]:
    with running_receiver(*certificate) as running:
        yield running


@pytest.fixture
def transport(receiver: TlsReceiver, certificate: tuple[Path, Path]) -> OutboundTransport:
    return OutboundTransport(
        receiver.proxy_url,
        max_response_bytes=RESPONSE_LIMIT,
        ssl_context=ssl.create_default_context(cafile=str(certificate[0])),
    )


def _send(
    transport: OutboundTransport,
    url: str = URL,
    headers: tuple[tuple[str, str], ...] = (),
    body: bytes = b"{}",
    timeout: float = 5,
) -> OutboundResponse:
    return transport.send(url, headers, body, timeout)


def _failure(transport: OutboundTransport, url: str = URL, timeout: float = 5) -> FailureKind:
    with pytest.raises(OutboundError) as caught:
        _send(transport, url, timeout=timeout)
    assert SECRET not in str(caught.value) and SECRET not in repr(caught.value)
    return caught.value.kind


# --- the request ----------------------------------------------------------------------------


def test_posts_exact_bytes_through_the_proxy(
    receiver: TlsReceiver, transport: OutboundTransport
) -> None:
    body = b'{ "a":1,\r\n\x00\xff }'

    response = _send(transport, headers=(("content-type", "application/json"),), body=body)

    assert response == OutboundResponse(
        status_code=200, body=b"ok", truncated=False, headers=(("Content-Length", "2"),)
    )
    # The proxy gets the name, not an address: it resolves, checks and connects in one step.
    assert receiver.connects == [f"CONNECT {RECEIVER_HOST}:443 HTTP/1.1"]
    [(head, received)] = receiver.requests
    assert received == body
    assert head.startswith(f"POST /hook?key={SECRET} HTTP/1.1\r\n".encode())
    assert b"content-type: application/json" in head.lower()


@pytest.mark.parametrize(
    ("url", "query", "target"),
    [
        (f"https://{RECEIVER_HOST}/h", "a=1&a=%20", "/h?a=1&a=%20"),
        (f"https://{RECEIVER_HOST}/h?key=k", "a=1", "/h?key=k&a=1"),
        (f"https://{RECEIVER_HOST}", "a=1", "/?a=1"),
        # Longer than a destination URL may be: that limit is not for captured queries.
        (f"https://{RECEIVER_HOST}/h", "q=" + "x" * 8000, "/h?q=" + "x" * 8000),
    ],
)
def test_captured_query_follows_the_urls_own(
    receiver: TlsReceiver, transport: OutboundTransport, url: str, query: str, target: str
) -> None:
    transport.send(url, (), b"", 5, query)

    assert receiver.requests[0][0].split(b" ")[1] == target.encode()


def test_headers_describing_the_connection_cannot_be_injected(
    receiver: TlsReceiver, transport: OutboundTransport
) -> None:
    _send(
        transport,
        headers=(
            ("Host", "internal.example"),
            ("Content-Length", "999"),
            ("Transfer-Encoding", "chunked"),
            ("Connection", "upgrade"),
            ("Proxy-Authorization", "Basic eDp5"),
            ("Accept-Encoding", "gzip"),
            ("Transfer_Encoding", "chunked"),
            ("proxy_authorization", "Basic eDp5"),
            ("X-Event", "first"),
            ("X-Event", "caf\xe9"),
        ),
    )

    lines = [line.lower() for line in receiver.requests[0][0].split(b"\r\n")[1:]]
    names = [line.split(b":")[0] for line in lines]
    assert sorted(names) == sorted(
        [b"host", b"content-length", b"accept-encoding", b"x-event", b"x-event"]
    )
    assert f"host: {RECEIVER_HOST}".encode() in lines
    assert b"content-length: 2" in lines
    assert b"accept-encoding: identity" in lines
    assert b"x-event: caf\xe9" in lines


def test_header_that_could_split_the_request_is_refused(
    receiver: TlsReceiver, transport: OutboundTransport
) -> None:
    with pytest.raises(OutboundError) as caught:
        _send(transport, headers=(("X-Event", "a\r\nX-Injected: 1"),))

    assert caught.value.kind is FailureKind.PROTOCOL
    assert receiver.requests == []


@pytest.mark.parametrize(
    ("url", "host", "target"),
    [
        (f"https://{RECEIVER_HOST}:8443/", f"{RECEIVER_HOST}:8443", f"{RECEIVER_HOST}:8443"),
        (f"https://{RECEIVER_HOST}:443/", RECEIVER_HOST, f"{RECEIVER_HOST}:443"),
        # A fully qualified name is the same host; certificates never carry the final dot.
        (f"https://{RECEIVER_HOST}./", RECEIVER_HOST, f"{RECEIVER_HOST}:443"),
    ],
)
def test_host_header_and_tunnel_target(
    receiver: TlsReceiver, transport: OutboundTransport, url: str, host: str, target: str
) -> None:
    _send(transport, url)

    assert f"host: {host}".encode() in receiver.requests[0][0].lower().split(b"\r\n")
    assert receiver.connects == [f"CONNECT {target} HTTP/1.1"]


@pytest.mark.parametrize("host", ["xn--a.example.com", "xn--ls8h.example.com"])
def test_names_the_client_cannot_decode_are_still_sent(
    receiver: TlsReceiver, transport: OutboundTransport, host: str
) -> None:
    # Reaching the certificate check shows that the tunnel was requested.
    assert _failure(transport, f"https://{host}/") is FailureKind.TLS
    assert receiver.connects == [f"CONNECT {host}:443 HTTP/1.1"]


@pytest.mark.parametrize(
    "url",
    [
        f"http://{RECEIVER_HOST}/",
        f"https://{RECEIVER_HOST}:9443/",  # saved before the port policy
        "https://127.0.0.1/",
        "https://169.254.169.254/latest/meta-data",
        "https://localhost/",
        "https://postgres:8443/",
    ],
)
def test_stored_url_is_checked_again_before_connecting(
    receiver: TlsReceiver, transport: OutboundTransport, url: str
) -> None:
    assert _failure(transport, url) is FailureKind.BLOCKED
    assert receiver.connects == []


def test_proxy_environment_variables_are_ignored(
    receiver: TlsReceiver, transport: OutboundTransport, monkeypatch: pytest.MonkeyPatch
) -> None:
    # NO_PROXY would otherwise send the request around the egress proxy.
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")

    assert _send(transport).status_code == 200
    assert len(receiver.connects) == 1


# --- the response ---------------------------------------------------------------------------


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_redirects_are_returned_not_followed(
    receiver: TlsReceiver, transport: OutboundTransport, status: int
) -> None:
    receiver.respond = lambda conn: conn.sendall(
        b"HTTP/1.1 %d Moved\r\nLocation: https://%s/other\r\nContent-Length: 0\r\n\r\n"
        % (status, RECEIVER_HOST.encode())
    )

    assert _send(transport).status_code == status
    assert len(receiver.connects) == 1


@pytest.mark.parametrize(
    "location",
    [
        b"https://xn--a/",  # not decodable as an international name
        b"https://[bad]/",
        b"https://host:port/",
        b"\xff\xfe",
    ],
)
def test_malformed_redirect_target_does_not_lose_the_response(
    receiver: TlsReceiver, transport: OutboundTransport, location: bytes
) -> None:
    receiver.respond = lambda conn: conn.sendall(
        b"HTTP/1.1 302 Found\r\nLocation: " + location + b"\r\nContent-Length: 0\r\n\r\n"
    )

    assert _send(transport).status_code == 302


def test_407_from_the_destination_is_not_mistaken_for_the_proxy(
    receiver: TlsReceiver, transport: OutboundTransport
) -> None:
    receiver.respond = lambda conn: conn.sendall(b"HTTP/1.1 407 X\r\nContent-Length: 0\r\n\r\n")

    assert _send(transport).status_code == 407


@pytest.mark.parametrize(("size", "truncated"), [(RESPONSE_LIMIT, False), (5_000_000, True)])
def test_response_body_is_bounded(
    receiver: TlsReceiver, transport: OutboundTransport, size: int, truncated: bool
) -> None:
    receiver.respond = lambda conn: conn.sendall(
        b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % size + b"x" * size
    )

    response = _send(transport)

    assert response.body == b"x" * RESPONSE_LIMIT
    assert response.truncated is truncated


def test_compressed_response_is_not_expanded(
    receiver: TlsReceiver, transport: OutboundTransport
) -> None:
    import gzip

    bomb = gzip.compress(b"0" * 500_000)
    assert len(bomb) < RESPONSE_LIMIT
    receiver.respond = lambda conn: conn.sendall(
        b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: %d\r\n\r\n" % len(bomb)
        + bomb
    )

    assert _send(transport).body == bomb


# --- failures -------------------------------------------------------------------------------


def _drip(conn: ssl.SSLSocket, head: bytes) -> None:
    conn.sendall(head)
    for _ in range(100):
        time.sleep(0.1)
        conn.sendall(b"x")


def test_timeout_covers_the_whole_exchange(
    receiver: TlsReceiver, transport: OutboundTransport
) -> None:
    # Each byte arrives quickly, so a per-read timeout alone would never fire.
    receiver.respond = lambda conn: _drip(conn, b"HTTP/1.1 200 OK\r\nX-Slow: ")
    started = time.monotonic()

    assert _failure(transport, timeout=1) is FailureKind.TIMEOUT
    assert time.monotonic() - started < 3


@pytest.mark.parametrize("stalls", [True, False])
@pytest.mark.parametrize("status", [200, 503])
def test_status_counts_even_if_the_body_never_finishes(
    receiver: TlsReceiver, transport: OutboundTransport, status: int, stalls: bool
) -> None:
    # The destination has processed the event: sending it again would be a duplicate.
    head = f"HTTP/1.1 {status} X\r\nContent-Length: 500\r\n\r\n".encode()
    receiver.respond = lambda conn: _drip(conn, head) if stalls else conn.sendall(head + b"x")
    started = time.monotonic()

    response = _send(transport, timeout=1)

    assert (response.status_code, response.truncated) == (status, True)
    assert set(response.body) == {ord("x")}
    assert time.monotonic() - started < 3


def test_task_time_limit_interrupts_a_request(
    receiver: TlsReceiver, transport: OutboundTransport
) -> None:
    # As Celery does it: a signal handler that raises, while asyncio runs.
    def on_alarm(*_: object) -> None:
        raise SoftTimeLimitExceeded

    receiver.respond = lambda conn: _drip(conn, b"HTTP/1.1 200 OK\r\nX-Slow: ")
    previous = signal.signal(signal.SIGALRM, on_alarm)
    signal.setitimer(signal.ITIMER_REAL, 0.5)
    try:
        with pytest.raises(SoftTimeLimitExceeded):
            _send(transport, timeout=5)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def test_ipv6_literal_is_blocked_before_connecting(
    receiver: TlsReceiver, transport: OutboundTransport
) -> None:
    assert _failure(transport, "https://[2606:4700:4700::1111]/h") is FailureKind.BLOCKED
    assert receiver.connects == []


@pytest.mark.parametrize(
    ("reply", "kind"),
    [
        (b"407 Request rejected by proxy", FailureKind.BLOCKED),
        (b"400 Bad Request", FailureKind.CONNECTION),
        (b"404 Not Found", FailureKind.CONNECTION),  # perhaps not our proxy at all
        (b"504 Gateway timeout", FailureKind.TIMEOUT),
        (b"502 Bad gateway", FailureKind.CONNECTION),
        (b"429 Too Many Requests", FailureKind.PROXY_UNAVAILABLE),
        (b"500 Internal server error", FailureKind.PROXY_UNAVAILABLE),
    ],
)
def test_proxy_refusals_are_classified(
    receiver: TlsReceiver, transport: OutboundTransport, reply: bytes, kind: FailureKind
) -> None:
    receiver.connect_reply = b"HTTP/1.1 " + reply + b"\r\nContent-Length: 0\r\n\r\n"

    assert _failure(transport) is kind


def test_unreachable_proxy_never_falls_back_to_a_direct_connection() -> None:
    with socket.create_server(("127.0.0.1", 0)) as unused:
        port = unused.getsockname()[1]

    assert _failure(OutboundTransport(f"http://127.0.0.1:{port}")) is FailureKind.PROXY_UNAVAILABLE


def test_untrusted_certificate_is_refused(receiver: TlsReceiver) -> None:
    assert _failure(OutboundTransport(receiver.proxy_url)) is FailureKind.TLS
    assert receiver.requests == []


def test_certificate_for_another_name_is_refused(
    receiver: TlsReceiver, transport: OutboundTransport
) -> None:
    assert _failure(transport, "https://other.example.com/") is FailureKind.TLS
    assert receiver.requests == []


@pytest.mark.parametrize(
    ("reply", "kind"),
    [
        (b"", FailureKind.PROTOCOL),  # closed without answering
        (b"not http\r\n\r\n", FailureKind.PROTOCOL),
        (b"HTTP/1.1 200 OK\r\nX-Big: " + b"a" * 500_000 + b"\r\n\r\n", FailureKind.PROTOCOL),
    ],
)
def test_broken_responses_are_protocol_failures(
    receiver: TlsReceiver, transport: OutboundTransport, reply: bytes, kind: FailureKind
) -> None:
    receiver.respond = lambda conn: conn.sendall(reply)

    assert _failure(transport) is kind


def _reset(conn: ssl.SSLSocket) -> None:
    conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    conn.close()


def _send_unencrypted(conn: ssl.SSLSocket, data: bytes) -> None:
    socket.socket.send(conn, data)  # the plain socket's method, under the TLS layer


def test_connection_reset_instead_of_a_response(
    receiver: TlsReceiver, transport: OutboundTransport
) -> None:
    receiver.respond = _reset

    assert _failure(transport) is FailureKind.CONNECTION


def test_connection_reset_during_the_tls_handshake_is_not_blamed_on_the_proxy(
    receiver: TlsReceiver, transport: OutboundTransport
) -> None:
    receiver.reset_after_connect = True

    assert _failure(transport) in {FailureKind.CONNECTION, FailureKind.TLS}


def test_tls_error_after_the_handshake_is_a_tls_failure(
    receiver: TlsReceiver, transport: OutboundTransport
) -> None:
    # Also how a TLS 1.3 server refuses a client without a certificate.
    corrupt_record = b"\x17\x03\x03\x00\x20" + b"x" * 32
    receiver.respond = lambda conn: _send_unencrypted(conn, corrupt_record)

    assert _failure(transport) is FailureKind.TLS


def test_proxy_that_hangs_up_without_answering_is_our_fault(
    receiver: TlsReceiver, transport: OutboundTransport
) -> None:
    receiver.connect_reply = b""

    assert _failure(transport) is FailureKind.PROXY_UNAVAILABLE


# --- wiring ---------------------------------------------------------------------------------


def test_nothing_from_the_request_is_logged(
    transport: OutboundTransport, caplog: pytest.LogCaptureFixture
) -> None:
    from app.common.logging import configure_logging

    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    try:
        configure_logging("DEBUG")
        with caplog.at_level(logging.DEBUG):
            _send(transport, headers=(("x-signature", "header-secret-zz9"),))
        assert SECRET not in caplog.text and "header-secret-zz9" not in caplog.text
    finally:
        root.handlers[:] = handlers
        root.setLevel(level)


def test_factory_requires_a_proxy() -> None:
    with pytest.raises(ValueError, match="EGRESS_PROXY_URL"):
        create_outbound_transport(WorkerSettings(app_env=AppEnv.TEST))


def test_factory_uses_the_configured_proxy(receiver: TlsReceiver) -> None:
    settings = WorkerSettings(app_env=AppEnv.TEST, egress_proxy_url=receiver.proxy_url)

    # The test certificate is not publicly trusted, so reaching TLS proves the proxy was used.
    assert _failure(create_outbound_transport(settings)) is FailureKind.TLS
    assert len(receiver.connects) == 1
