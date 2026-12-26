"""FastAPI wiring for the endpoint service."""

from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import AppSettings
from app.db.session import get_db_session
from app.modules.endpoints.service import EndpointDefaults, EndpointService


def get_endpoint_service(
    session: Annotated[AsyncSession, Depends(get_db_session)], settings: AppSettings
) -> EndpointService:
    return EndpointService(session, EndpointDefaults.from_settings(settings))


EndpointServiceDep = Annotated[EndpointService, Depends(get_endpoint_service)]
