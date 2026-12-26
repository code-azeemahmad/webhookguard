"""Which outcome counts when an endpoint has several secrets (ADR-021, ADR-036)."""

import base64
import hashlib
import hmac
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr

from app.common.encryption import SecretCipher
from app.modules.security.signatures import SignatureOutcome, SignedRequest
from app.modules.verification.check import CannotVerifyError, best_outcome
from app.modules.verification.models import EndpointVerificationSecret
from app.modules.verification.secrets import encryption_context

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
BODY = b"{}"


def _cipher(key_id: str) -> SecretCipher:
    key = base64.b64encode(key_id.encode() * 16).decode()
    return SecretCipher.from_keys(SecretStr(f"{key_id}:{key}"))


CIPHER, LOST = _cipher("k1"), _cipher("k2")


def _secret(
    value: str,
    provider: str = "stripe",
    cipher: SecretCipher = CIPHER,
    expires_at: datetime | None = None,
) -> EndpointVerificationSecret:
    ids = (uuid.uuid4(), uuid.uuid4(), uuid.uuid4())
    encrypted = cipher.encrypt(value.encode(), encryption_context(*ids))
    return EndpointVerificationSecret(
        user_id=ids[0],
        endpoint_id=ids[1],
        id=ids[2],
        provider=provider,
        key_id=encrypted.key_id,
        ciphertext=encrypted.ciphertext,
        created_at=NOW - timedelta(days=1),
        expires_at=expires_at,
    )


def _signed(secret: str, at: datetime = NOW) -> SignedRequest:
    timestamp = int(at.timestamp())
    digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + BODY, hashlib.sha256).hexdigest()
    return SignedRequest(BODY, (("stripe-signature", f"t={timestamp},v1={digest}"),))


@pytest.mark.parametrize("order", [1, -1])
def test_any_secret_is_enough_and_otherwise_the_nearest_miss_counts(order: int) -> None:
    secrets = [_secret("new"), _secret("old", expires_at=NOW + timedelta(hours=1))][::order]
    stale = NOW - timedelta(hours=1)

    assert best_outcome(secrets, CIPHER, _signed("old"), NOW) is SignatureOutcome.VERIFIED
    assert best_outcome(secrets, CIPHER, _signed("old", stale), NOW) is SignatureOutcome.EXPIRED
    assert best_outcome(secrets, CIPHER, _signed("other"), NOW) is SignatureOutcome.INVALID
    unsigned = SignedRequest(BODY, ())
    assert best_outcome(secrets, CIPHER, unsigned, NOW) is SignatureOutcome.MISSING


def test_replaced_secret_ends_on_time() -> None:
    secrets = [_secret("new"), _secret("old", expires_at=NOW)]
    assert best_outcome(secrets, CIPHER, _signed("old"), NOW) is SignatureOutcome.INVALID


def test_unreadable_secret_blocks_only_what_no_other_secret_verifies() -> None:
    secrets = [_secret("new"), _secret("old", cipher=LOST, expires_at=NOW + timedelta(hours=1))]

    assert best_outcome(secrets, CIPHER, _signed("new"), NOW) is SignatureOutcome.VERIFIED
    with pytest.raises(CannotVerifyError):
        best_outcome(secrets, CIPHER, _signed("old"), NOW)


@pytest.mark.parametrize(
    ("secrets", "cipher"),
    [
        ([_secret("new", provider="paypal")], CIPHER),
        ([_secret("new")], None),
        ([_secret("new", expires_at=NOW)], CIPHER),  # only ended ones: must not mean "off"
    ],
)
def test_what_cannot_be_checked_is_never_accepted(
    secrets: list[EndpointVerificationSecret], cipher: SecretCipher | None
) -> None:
    with pytest.raises(CannotVerifyError):
        best_outcome(secrets, cipher, _signed("new"), NOW)
