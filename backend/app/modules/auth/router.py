"""Auth HTTP endpoints (docs/api.md). Thin: validation via schemas, behaviour in AuthService."""

from http import HTTPStatus
from typing import Any

from fastapi import APIRouter, Depends, Response

from app.api.dependencies import AppSettings
from app.api.principal import CurrentUser, SessionUser, not_authenticated, require_session_user
from app.api.rate_limits import limited
from app.common.config import Settings
from app.common.envelope import success
from app.common.rate_limits import PASSWORD_CHANGES
from app.modules.auth.csrf import verify_same_origin
from app.modules.auth.dependencies import AuthServiceDep, SessionToken, no_store
from app.modules.auth.models import User
from app.modules.auth.schemas import (
    ChangePasswordRequest,
    LoginRequest,
    RegisterRequest,
    SessionOut,
    UserOut,
)
from app.modules.auth.tokens import hash_token

# verify_same_origin runs before the handler and before body *validation*, so a cross-site
# request with a well-formed body gets 403 and nothing is processed. FastAPI still reads and
# JSON-parses the body first, so malformed JSON yields 422 regardless of origin.
router = APIRouter(
    prefix="/auth",
    tags=["auth"],
    dependencies=[Depends(verify_same_origin), Depends(no_store)],
)


# For signed-in users only: SessionUser makes the same check, but only of requests with a cookie, so
# that an API key is told what is wrong.
signed_in_router = APIRouter(prefix="/auth", tags=["auth"], dependencies=[Depends(no_store)])


def _user_body(user: User) -> dict[str, Any]:
    return success(UserOut.model_validate(user).model_dump(mode="json"))


def _cookie_options(settings: Settings) -> dict[str, Any]:
    return {
        "key": settings.session_cookie_name,
        "path": "/",
        "secure": settings.session_cookie_secure,
        "httponly": True,
        "samesite": "lax",
    }


def _set_cookie(response: Response, settings: Settings, token: str) -> None:
    response.set_cookie(
        value=token, max_age=settings.session_absolute_timeout_seconds, **_cookie_options(settings)
    )


@router.post("/register", status_code=HTTPStatus.CREATED)
async def register(body: RegisterRequest, service: AuthServiceDep) -> dict[str, Any]:
    return _user_body(await service.register(body.email, body.password))


@router.post("/login")
async def login(
    body: LoginRequest,
    response: Response,
    service: AuthServiceDep,
    settings: AppSettings,
    presented: SessionToken,
) -> dict[str, Any]:
    issued = await service.login(
        body.email, body.password, presented, end_others=body.end_other_sessions
    )
    _set_cookie(response, settings, issued.token)
    return _user_body(issued.user)


@router.post("/logout")
async def logout(
    response: Response, service: AuthServiceDep, settings: AppSettings, token: SessionToken
) -> dict[str, Any]:
    await service.logout(token)
    response.delete_cookie(**_cookie_options(settings))
    return success(None)


@router.get("/me")
async def me(user: CurrentUser) -> dict[str, Any]:
    return _user_body(user)


@signed_in_router.get("/sessions")
async def sessions(
    user: SessionUser, service: AuthServiceDep, token: SessionToken
) -> dict[str, Any]:
    if token is None:  # SessionUser has seen to this
        raise not_authenticated()
    current = hash_token(token)
    return success(
        [
            SessionOut(
                created_at=found.created_at,
                last_seen_at=found.last_seen_at,
                current=found.token_hash == current,
            ).model_dump(mode="json")
            for found in await service.open_sessions(user.id)
        ]
    )


@signed_in_router.post("/sessions/end-others")
async def end_other_sessions(
    user: SessionUser, service: AuthServiceDep, token: SessionToken
) -> dict[str, Any]:
    """Not rate limited: whoever stole a session could use the limit up to protect it."""
    ended = None if token is None else await service.end_other_sessions(user.id, token)
    if ended is None:
        raise not_authenticated()
    return success({"ended": ended})


# The session is checked first: an API key must not use the attempts up.
@signed_in_router.post(
    "/password", dependencies=[Depends(require_session_user), Depends(limited(PASSWORD_CHANGES))]
)
async def change_password(
    body: ChangePasswordRequest,
    response: Response,
    user: SessionUser,
    service: AuthServiceDep,
    settings: AppSettings,
    token: SessionToken,
) -> dict[str, Any]:
    issued = (
        None
        if token is None
        else await service.change_password(user, token, body.current_password, body.new_password)
    )
    if issued is None:
        raise not_authenticated()
    _set_cookie(response, settings, issued.token)
    return success(None)
