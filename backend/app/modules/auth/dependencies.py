"""FastAPI dependencies: auth service wiring and current-user resolution."""

from http import HTTPStatus
from typing import Annotated

from fastapi import Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import AppSettings
from app.common.errors import AppError
from app.db.session import get_db_session
from app.modules.auth.csrf import verify_same_origin
from app.modules.auth.models import User
from app.modules.auth.service import AuthService, SessionPolicy


def get_auth_service(
    session: Annotated[AsyncSession, Depends(get_db_session)], settings: AppSettings
) -> AuthService:
    return AuthService(session, SessionPolicy.from_settings(settings))


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


def get_session_token(request: Request, settings: AppSettings) -> str | None:
    return request.cookies.get(settings.session_cookie_name) or None


SessionToken = Annotated[str | None, Depends(get_session_token)]


def not_authenticated() -> AppError:
    return AppError("NOT_AUTHENTICATED", "Authentication required.", HTTPStatus.UNAUTHORIZED)


async def get_current_user(
    _same_origin: Annotated[None, Depends(verify_same_origin)],
    token: SessionToken,
    service: AuthServiceDep,
) -> User:
    """Resolve the session user.

    Cookie credentials are ambient, so unsafe methods must also pass the same-origin check;
    it is declared as a dependency so tests can verify every unsafe route carries it.
    """
    if token is None:
        raise not_authenticated()
    user = await service.authenticate(token)
    if user is None:
        raise not_authenticated()
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def no_store(response: Response) -> None:
    """Auth responses carry credentials or identity: never cache them."""
    response.headers["Cache-Control"] = "no-store"
