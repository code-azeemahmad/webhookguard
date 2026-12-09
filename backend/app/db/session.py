"""FastAPI dependency providing a request-scoped AsyncSession.

Transaction convention (docs/database.md):
- The session autobegins; dependencies (e.g. current user) may query it first.
- Services call ``await session.commit()`` explicitly before returning. Use
  ``session.begin_nested()`` for sub-units; never ``session.begin()`` on this session.
- Never commit in dependency teardown: it can run after the response is sent, which would
  acknowledge before commit. Teardown only closes the session (rolling back leftovers).
"""

from collections.abc import AsyncIterator
from http import HTTPStatus

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.common.errors import AppError


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    factory: async_sessionmaker[AsyncSession] | None = request.app.state.db_session_factory
    if factory is None:
        raise AppError(
            "SERVICE_UNAVAILABLE", "Database is not configured.", HTTPStatus.SERVICE_UNAVAILABLE
        )
    async with factory() as session:
        yield session
