"""FastAPI wiring for ingestion."""

from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import AppSettings
from app.db.session import get_db_session
from app.modules.ingestion.request_capture import CaptureLimits
from app.modules.ingestion.service import IngestionService


def get_ingestion_service(
    session: Annotated[AsyncSession, Depends(get_db_session)], settings: AppSettings
) -> IngestionService:
    return IngestionService(session, settings.secret_cipher)


def get_capture_limits(settings: AppSettings) -> CaptureLimits:
    return CaptureLimits(
        max_body_bytes=settings.max_request_size,
        max_header_count=settings.max_request_header_count,
        max_header_bytes=settings.max_request_header_bytes,
    )


IngestionServiceDep = Annotated[IngestionService, Depends(get_ingestion_service)]
CaptureLimitsDep = Annotated[CaptureLimits, Depends(get_capture_limits)]
