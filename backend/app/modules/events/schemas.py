"""Event API contracts."""

import uuid

from pydantic import BaseModel, ConfigDict

from app.modules.events.models import EventStatus


class ReplayOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: EventStatus
    generation: int
