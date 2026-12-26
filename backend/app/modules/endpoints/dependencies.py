"""FastAPI wiring for the endpoint service."""

from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import AppSettings
from app.db.session import get_db_session
from app.modules.endpoints.secrets_info import SecretsInfoReader
from app.modules.endpoints.service import EndpointDefaults, EndpointService
from app.modules.signing.service import SigningService
from app.modules.verification.service import VerificationService


def get_endpoint_service(
    session: Annotated[AsyncSession, Depends(get_db_session)], settings: AppSettings
) -> EndpointService:
    return EndpointService(session, EndpointDefaults.from_settings(settings))


EndpointServiceDep = Annotated[EndpointService, Depends(get_endpoint_service)]


def get_signing_service(
    session: Annotated[AsyncSession, Depends(get_db_session)], settings: AppSettings
) -> SigningService:
    return SigningService(session, settings.secret_cipher)


SigningServiceDep = Annotated[SigningService, Depends(get_signing_service)]


def get_verification_service(
    session: Annotated[AsyncSession, Depends(get_db_session)], settings: AppSettings
) -> VerificationService:
    return VerificationService(session, settings.secret_cipher)


VerificationServiceDep = Annotated[VerificationService, Depends(get_verification_service)]


def get_secrets_info(
    signing: SigningServiceDep, verification: VerificationServiceDep
) -> SecretsInfoReader:
    return SecretsInfoReader(signing, verification)


SecretsInfoDep = Annotated[SecretsInfoReader, Depends(get_secrets_info)]
