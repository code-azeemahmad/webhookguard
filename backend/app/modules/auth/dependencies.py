"""FastAPI wiring for the session auth service. Credential resolution: app/api/principal.py."""

from typing import Annotated

from fastapi import Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import AppSettings
from app.db.session import get_db_session
from app.modules.auth.service import AuthService, SessionPolicy


def get_auth_service(
    session: Annotated[AsyncSession, Depends(get_db_session)], settings: AppSettings
) -> AuthService:
    return AuthService(session, SessionPolicy.from_settings(settings))


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


def get_session_token(request: Request, settings: AppSettings) -> str | None:
    return request.cookies.get(settings.session_cookie_name) or None


SessionToken = Annotated[str | None, Depends(get_session_token)]


def no_store(response: Response) -> None:
    """Responses carrying credentials or identity must never be cached."""
    response.headers["Cache-Control"] = "no-store"
