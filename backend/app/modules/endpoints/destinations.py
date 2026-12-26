"""Destination URL validation (ADR-018), on save and again before each request.

Syntactic checks only. DNS answers can change after this check (rebinding), so hostnames are
not resolved here: the egress proxy checks the *resolved* address when it connects (ADR-008,
ADR-026). Error messages never include the URL, which may carry secrets.

The returned URL is re-serialised from the parsed parts, so the stored string is exactly what
was validated: no characters that one parser drops and another keeps (tab, CR, LF), no
case variants of the scheme, and no host spelling other than the checked one.
"""

import ipaddress
import re
from urllib.parse import SplitResult, urlsplit, urlunsplit

MAX_DESTINATION_URL_LENGTH = 2048
ALLOWED_SCHEME = "https"
ALLOWED_PORTS = frozenset({443, 8443})  # ADR-026
# Printable ASCII without space. Non-ASCII must be percent-encoded / punycode (RFC 3986/3492).
_ALLOWED_CHARACTERS = re.compile(r"[\x21-\x7e]+")
_LABEL = re.compile(r"(?!-)[a-z0-9-]{1,63}(?<!-)")
# WHATWG URL "ends in a number": such hosts are parsed as IPv4 (127.1, 0x7f.1, 0177.0.0.1).
_NUMERIC_LABEL = re.compile(r"(0x[0-9a-f]*|[0-9]+)")
_LOCAL_SUFFIX = ".localhost"
_NAT64_NETWORKS = (
    ipaddress.IPv6Network("64:ff9b::/96"),  # RFC 6052 well-known prefix
    ipaddress.IPv6Network("64:ff9b:1::/48"),  # RFC 8215 local-use prefix
)

Address = ipaddress.IPv4Address | ipaddress.IPv6Address


class InvalidDestinationError(ValueError):
    """The destination URL is not acceptable. The message is safe to return to clients."""


_IPV4_SPACE = 1 << 32


def _embedded_ipv4(address: ipaddress.IPv6Address) -> list[ipaddress.IPv4Address]:
    embedded = [address.ipv4_mapped, address.sixtofour]
    if int(address) < _IPV4_SPACE:  # deprecated IPv4-compatible ::a.b.c.d
        embedded.append(ipaddress.IPv4Address(int(address)))
    if address.teredo is not None:
        embedded.extend(address.teredo)
    if any(address in network for network in _NAT64_NETWORKS):
        embedded.append(ipaddress.IPv4Address(int(address) & 0xFFFFFFFF))
    return [ip for ip in embedded if ip is not None]


def is_public_address(address: Address) -> bool:
    """Globally routable unicast, including any IPv4 address embedded in an IPv6 one.

    The egress proxy's policy (infrastructure/egress/smokescreen.yaml) must refuse at least
    these for resolved addresses.
    """
    candidates: list[Address] = [address]
    if isinstance(address, ipaddress.IPv6Address):
        if address.scope_id is not None:
            return False
        candidates.extend(_embedded_ipv4(address))
    return all(c.is_global and not c.is_multicast for c in candidates)


def _require_global(address: Address) -> None:
    if not is_public_address(address):
        raise InvalidDestinationError("destination must be a public address")


def _check_host(host: str) -> None:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        _require_global(address)
        return
    if host == "localhost" or host.endswith(_LOCAL_SUFFIX):
        raise InvalidDestinationError("destination must not be a local host")
    labels = host.split(".")
    if len(labels) < 2:
        raise InvalidDestinationError("destination must not be a local (single-label) host")
    if _NUMERIC_LABEL.fullmatch(labels[-1]):
        raise InvalidDestinationError("destination must be a public address in standard form")
    if not all(_LABEL.fullmatch(label) for label in labels):
        raise InvalidDestinationError("destination has an invalid host")


def _parse(url: str) -> SplitResult:
    if len(url) > MAX_DESTINATION_URL_LENGTH:
        raise InvalidDestinationError("destination URL is too long")
    if not _ALLOWED_CHARACTERS.fullmatch(url):
        raise InvalidDestinationError(
            "destination URL must not contain spaces, control or non-ASCII characters"
        )
    try:
        return urlsplit(url)
    except ValueError:  # e.g. an unbalanced IPv6 bracket
        raise InvalidDestinationError("destination has an invalid host") from None


def validate_destination_url(raw: str) -> str:
    """Return the normalised URL if acceptable; raise InvalidDestinationError otherwise."""
    parts = _parse(raw.strip())
    if parts.scheme.lower() != ALLOWED_SCHEME:
        raise InvalidDestinationError("destination URL must use https")
    if "@" in parts.netloc:
        raise InvalidDestinationError("destination URL must not contain credentials")
    if parts.fragment or "#" in raw:
        raise InvalidDestinationError("destination URL must not contain a fragment")
    # Lowercased by urllib. Certificates and Host headers never carry a final dot.
    host = (parts.hostname or "").removesuffix(".")
    if not host:
        raise InvalidDestinationError("destination URL must include a host")
    try:
        port = parts.port
    except ValueError:
        raise InvalidDestinationError("destination URL has an invalid port") from None
    if port is not None and port not in ALLOWED_PORTS:
        raise InvalidDestinationError("destination port must be 443 or 8443")
    _check_host(host)
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc = f"{netloc}:{port}"
    return urlunsplit((ALLOWED_SCHEME, netloc, parts.path, parts.query, ""))
