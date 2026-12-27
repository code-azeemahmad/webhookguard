"""Versioned API router. Feature routers (auth, endpoints, events, ...) are included here."""

from fastapi import APIRouter

from app.modules.analytics.router import router as analytics_router
from app.modules.api_keys.router import router as api_keys_router
from app.modules.auth.router import router as auth_router
from app.modules.auth.router import signed_in_router
from app.modules.endpoints.router import router as endpoints_router
from app.modules.events.router import router as events_router
from app.modules.usage.router import router as usage_router

API_V1_PREFIX = "/api/v1"

router = APIRouter(prefix=API_V1_PREFIX)
router.include_router(auth_router)
router.include_router(signed_in_router)
router.include_router(api_keys_router)
router.include_router(endpoints_router)
router.include_router(events_router)
router.include_router(analytics_router)
router.include_router(usage_router)
