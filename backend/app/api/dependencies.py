"""Cross-cutting FastAPI dependencies shared by feature routers."""

from typing import Annotated

from fastapi import Depends, Request

from app.common.config import Settings


def get_app_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


AppSettings = Annotated[Settings, Depends(get_app_settings)]
