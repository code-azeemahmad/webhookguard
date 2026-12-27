"""Creates customers with one endpoint each, and prints the capture tokens as JSON.

Their daily limits are out of reach: the limits are not what is measured.

Runs inside the API container: ``python - <customers> < seed.py``.
"""

import asyncio
import json
import sys
import uuid

from app.common.config import Settings
from app.db.engine import create_async_db_engine, create_async_session_factory
from app.db.tenancy import TenantContext
from app.modules.audit.trail import Actor
from app.modules.auth.models import User
from app.modules.endpoints.service import EndpointDefaults, EndpointService


async def main(customers: int) -> None:
    settings = Settings()
    engine = create_async_db_engine(settings)
    sessions = create_async_session_factory(engine)
    defaults = EndpointDefaults(
        public_origin=settings.public_origin, max_attempts=12, timeout_seconds=10
    )
    tokens = []
    for n in range(customers):
        async with sessions() as session:
            user = User(
                email=f"{uuid.uuid4().hex}@load.example.com",
                password_hash="unused",  # noqa: S106 - no hash, nobody can sign in
                daily_event_limit=10**9,
                daily_byte_limit=10**12,
            )
            session.add(user)
            await session.commit()
            tenant = TenantContext(user.id)
        async with sessions() as session:
            url = f"https://r{n}.example.com/hook"
            issued = await EndpointService(session, defaults).create(
                tenant, Actor.session(), "load", url, None, None
            )
            tokens.append(issued.capture_token)
    await engine.dispose()
    print(json.dumps(tokens))


asyncio.run(main(int(sys.argv[1])))
