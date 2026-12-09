"""Model registry: import every ORM model module here so Alembic autogenerate sees it."""

from app.db.base import Base
from app.modules.auth.models import User, UserSession

__all__ = ["Base", "User", "UserSession"]
