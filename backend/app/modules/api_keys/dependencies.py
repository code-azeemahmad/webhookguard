"""FastAPI wiring for the API key service."""

from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db_session
from app.modules.api_keys.service import ApiKeyService


def get_api_key_service(session: Annotated[AsyncSession, Depends(get_db_session)]) -> ApiKeyService:
    return ApiKeyService(session)


ApiKeyServiceDep = Annotated[ApiKeyService, Depends(get_api_key_service)]
