"""GitHub: ``X-Hub-Signature-256: sha256=<hex HMAC-SHA256(body)>``.

docs.github.com, "Validating webhook deliveries". The legacy SHA-1 ``X-Hub-Signature`` is
never accepted. GitHub signs no timestamp: see ``BodyHmacVerifier`` on replays.
"""

import re

from app.modules.security.signatures.base import BodyHmacVerifier, SignatureProvider

SIGNATURE_HEADER = "x-hub-signature-256"
_SIGNATURE_FORMAT = re.compile(r"sha256=([0-9a-fA-F]{64})")


def _decode(value: str) -> bytes | None:
    match = _SIGNATURE_FORMAT.fullmatch(value)
    return bytes.fromhex(match.group(1)) if match else None


def github_verifier() -> BodyHmacVerifier:
    return BodyHmacVerifier(SignatureProvider.GITHUB, SIGNATURE_HEADER, _decode)
