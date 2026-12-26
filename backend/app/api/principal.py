"""Who is calling: resolves a session cookie or API key to the current user.

Lives in the API layer so the ``auth`` and ``api_keys`` modules never import each other.

Credential rules (ADR-015, ADR-016):
- ``Authorization`` present: it is the credential. A session cookie on the same request, or
  a repeated ``Authorization`` header, is ambiguous (400). An unusable or invalid key is 401
  with ``WWW-Authenticate: Bearer``, never a fallback to the cookie. No CSRF check: browsers
  cannot attach the header cross-site without a CORS preflight, which is never approved.
- Otherwise the session cookie is the credential, and unsafe methods must pass the
  same-origin check first (so anonymous cross-site writes get 403).
"""

from dataclasses import dataclass
from enum import StrEnum
from http import HTTPStatus
from typing import Annotated

from fastapi import Depends, Request

from app.api.dependencies import AppSettings
from app.common.errors import AppError
from app.db.tenancy import TenantContext
from app.modules.api_keys.dependencies import ApiKeyServiceDep
from app.modules.api_keys.keys import parse_bearer
from app.modules.api_keys.service import AuthenticatedKey
from app.modules.audit.trail import Actor
from app.modules.auth.csrf import verify_same_origin
from app.modules.auth.dependencies import AuthServiceDep, SessionToken
from app.modules.auth.models import User

BEARER_CHALLENGE = {"WWW-Authenticate": "Bearer"}


class Credential(StrEnum):
    SESSION = "session"
    API_KEY = "api_key"


@dataclass(frozen=True)
class Principal:
    user: User
    credential: Credential
    api_key: AuthenticatedKey | None = None  # set when credential is API_KEY


@dataclass(frozen=True)
class PresentedCredential:
    kind: Credential
    token: str | None  # None: unusable Authorization header, or no session cookie


def not_authenticated(kind: Credential = Credential.SESSION) -> AppError:
    headers = BEARER_CHALLENGE if kind is Credential.API_KEY else None
    return AppError(
        "NOT_AUTHENTICATED", "Authentication required.", HTTPStatus.UNAUTHORIZED, headers
    )


def ambiguous_credentials() -> AppError:
    return AppError(
        "AMBIGUOUS_CREDENTIALS",
        "Send exactly one credential: a session cookie or one Authorization header.",
        HTTPStatus.BAD_REQUEST,
    )


def session_required() -> AppError:
    return AppError(
        "SESSION_REQUIRED", "This operation requires a dashboard session.", HTTPStatus.FORBIDDEN
    )


def resolve_credential(
    request: Request, settings: AppSettings, session_token: SessionToken
) -> PresentedCredential:
    """Pick the credential and apply request-level checks; performs no database queries."""
    authorizations = request.headers.getlist("authorization")
    if authorizations:
        if session_token is not None or len(authorizations) > 1:
            raise ambiguous_credentials()
        return PresentedCredential(Credential.API_KEY, parse_bearer(authorizations[0]))
    verify_same_origin(request, settings)
    return PresentedCredential(Credential.SESSION, session_token)


async def get_principal(
    # Declared first: FastAPI resolves parameters in order, so cross-site and ambiguous
    # requests are rejected before any database query.
    presented: Annotated[PresentedCredential, Depends(resolve_credential)],
    auth_service: AuthServiceDep,
    key_service: ApiKeyServiceDep,
) -> Principal:
    if presented.token is None:
        raise not_authenticated(presented.kind)
    if presented.kind is Credential.API_KEY:
        key = await key_service.authenticate(presented.token)
        if key is None:
            raise not_authenticated(presented.kind)
        return Principal(user=key.user, credential=presented.kind, api_key=key)
    user = await auth_service.authenticate(presented.token)
    if user is None:
        raise not_authenticated(presented.kind)
    return Principal(user=user, credential=presented.kind)


CurrentPrincipal = Annotated[Principal, Depends(get_principal)]


async def get_current_user(principal: CurrentPrincipal) -> User:
    return principal.user


CurrentUser = Annotated[User, Depends(get_current_user)]


async def require_session_user(principal: CurrentPrincipal) -> User:
    """For operations a leaked API key must not perform (key management, ADR-016).

    Future account-level actions (password change, account deletion, session listing)
    belong here too.
    """
    if principal.credential is not Credential.SESSION:
        raise session_required()
    return principal.user


SessionUser = Annotated[User, Depends(require_session_user)]


async def get_current_tenant(principal: CurrentPrincipal) -> TenantContext:
    return TenantContext(principal.user.id)


# Use for tenant-owned resources: the only way request code obtains a TenantContext.
CurrentTenant = Annotated[TenantContext, Depends(get_current_tenant)]


async def require_session_tenant(user: SessionUser) -> TenantContext:
    return TenantContext(user.id)


SessionTenant = Annotated[TenantContext, Depends(require_session_tenant)]


async def may_view_payloads(principal: CurrentPrincipal) -> bool:
    """Captured requests and destination answers are shown to a session only, not to an API key,
    which leaks more easily. This covers reading them here; ADR-032 names a way round it."""
    return principal.credential is Credential.SESSION


MayViewPayloads = Annotated[bool, Depends(may_view_payloads)]


async def get_actor(principal: CurrentPrincipal) -> Actor:
    """Who to name in audit records (ADR-019)."""
    if principal.api_key is not None:
        return Actor.api_key(principal.api_key.key_id, principal.api_key.key_prefix)
    return Actor.session()


CurrentActor = Annotated[Actor, Depends(get_actor)]
