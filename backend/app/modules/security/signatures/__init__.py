"""Inbound webhook signature verification adapters (FR-19, ADR-021).

Used by ``app/modules/verification`` with each endpoint's provider and secrets (ADR-036).
Callers accept a request only if ``outcome.accepted``; an unknown provider must reject the
capture, never skip verification.
"""

from collections.abc import Mapping
from types import MappingProxyType

from app.modules.security.signatures.base import (
    SignatureOutcome,
    SignatureProvider,
    SignatureVerifier,
    SignedRequest,
    SigningSecret,
)
from app.modules.security.signatures.github import github_verifier
from app.modules.security.signatures.shopify import shopify_verifier
from app.modules.security.signatures.stripe import StripeVerifier

_VERIFIERS: Mapping[SignatureProvider, SignatureVerifier] = MappingProxyType(
    {
        SignatureProvider.STRIPE: StripeVerifier(),
        SignatureProvider.GITHUB: github_verifier(),
        SignatureProvider.SHOPIFY: shopify_verifier(),
    }
)


def get_verifier(provider: SignatureProvider) -> SignatureVerifier:
    return _VERIFIERS[provider]


__all__ = [
    "SignatureOutcome",
    "SignatureProvider",
    "SignatureVerifier",
    "SignedRequest",
    "SigningSecret",
    "get_verifier",
]
