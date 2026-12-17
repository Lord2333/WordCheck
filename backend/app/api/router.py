from __future__ import annotations

from fastapi import APIRouter, Request

from app import __version__
from app.api import get_config
from app.api.corpus import router as corpus_router
from app.api.profiles import router as profiles_router
from app.api.sessions import router as sessions_router
from app.api.settings import router as settings_router
from app.models.schemas import RuntimeStatus

api_router = APIRouter()


@api_router.get("/health", response_model=RuntimeStatus, tags=["system"])
async def health_check(request: Request) -> RuntimeStatus:
    config = get_config(request)
    return RuntimeStatus(
        status="ok",
        version=__version__,
        offline_only=config.offline_only,
        lan_llm_only=config.lan_llm_only,
        max_upload_bytes=config.max_upload_bytes,
    )


api_router.include_router(sessions_router)
api_router.include_router(corpus_router)
api_router.include_router(profiles_router)
api_router.include_router(settings_router)
