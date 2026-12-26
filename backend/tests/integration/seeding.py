"""Seed captured webhooks through the real ingestion path (integration tests)."""

import asyncio
import uuid
from datetime import UTC, datetime

from app.common.config import AppEnv, Settings
from app.db.engine import create_async_db_engine, create_async_session_factory
from app.db.tenancy import TenantContext
from app.modules.audit.trail import Actor
from app.modules.auth.models import User
from app.modules.endpoints.service import EndpointDefaults, EndpointService
from app.modules.ingestion.request_capture import CapturedRequest
from app.modules.ingestion.service import IngestionService


async def _capture(database_url: str, n: int) -> list[uuid.UUID]:
    engine = create_async_db_engine(Settings(app_env=AppEnv.TEST, database_url=database_url))
    factory = create_async_session_factory(engine)
    try:
        async with factory() as session:
            user = User(email=f"{uuid.uuid4().hex}@example.com", password_hash="unused")
            session.add(user)
            await session.commit()
            tenant = TenantContext(user.id)
        async with factory() as session:
            defaults = EndpointDefaults(
                public_origin="https://wg.example.com", max_attempts=8, timeout_seconds=10
            )
            issued = await EndpointService(session, defaults).create(
                tenant, Actor.session(), "E", "https://r.example.com/h", None, None
            )
        event_ids = []
        for _ in range(n):
            request = CapturedRequest(
                method="POST",
                query_string="",
                headers=(("content-type", "application/json"),),
                content_type="application/json",
                body=b"{}",
                received_at=datetime.now(UTC),
            )
            async with factory() as session:
                result = await IngestionService(session).ingest(issued.capture_token, request)
            event_ids.append(result.event_id)
        return event_ids
    finally:
        await engine.dispose()


def seed_captures(database_url: str, n: int) -> list[uuid.UUID]:
    """Capture ``n`` webhooks for a new user's endpoint; return the event IDs in order."""
    return asyncio.run(_capture(database_url, n))
