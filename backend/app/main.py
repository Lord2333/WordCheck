from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.routing import APIRoute
from starlette.routing import Match
from starlette.types import Scope

from app import __version__
from app.api import format_error_detail
from app.api.router import api_router
from app.config import RuntimeConfig
from app.corpus.repository import CorpusRepository, ProfileRepository
from app.db.database import Database
from app.documents.docx_writer import ProtectedSpanEditError
from app.documents.text_pdf_parser import UnsupportedFormatError
from app.engine.llm_reviewer import LanPolicyViolationError, OfflineModeViolationError
from app.services.offsets import BlockReadOnlyError
from app.services.review_orchestrator import EndpointNotFoundError, ReviewOrchestrator
from app.services.session_service import (
    BlockNotFoundError,
    IssueNotFoundError,
    SessionNotFoundError,
    SessionService,
    UploadTooLargeError,
)


class _NonApiSpaRoute(APIRoute):
    """SPA catch-all route that refuses all /api and /api/* paths (even as partial matches)."""

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        if scope.get("type") == "http":
            rel = str(scope.get("path", "")).lstrip("/")
            if rel == "api" or rel.startswith("api/"):
                return Match.NONE, {}
        return super().matches(scope)


def _register_exception_handlers(app: FastAPI) -> None:
    mappings: tuple[tuple[type[Exception], int], ...] = (
        (UploadTooLargeError, 413),
        (UnsupportedFormatError, 400),
        (BlockReadOnlyError, 409),
        (ProtectedSpanEditError, 409),
        (OfflineModeViolationError, 403),
        (LanPolicyViolationError, 403),
        (SessionNotFoundError, 404),
        (IssueNotFoundError, 404),
        (BlockNotFoundError, 404),
        (EndpointNotFoundError, 404),
        (KeyError, 404),
        (FileNotFoundError, 404),
        (ValueError, 400),
    )

    for exc_type, status_code in mappings:
        def _make_handler(code: int):
            async def _handler(_request: Request, exc: Exception) -> JSONResponse:
                return JSONResponse(
                    status_code=code,
                    content={"detail": format_error_detail(exc)},
                )

            return _handler

        app.add_exception_handler(exc_type, _make_handler(status_code))


def create_app(config: RuntimeConfig) -> FastAPI:
    """Create and configure the Tech Report Workbench FastAPI application."""
    config.ensure_dirs()
    db = Database(config.db_path)
    db.init_schema()

    app = FastAPI(
        title="Tech Report Workbench API",
        version=__version__,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://127.0.0.1:3000",
            "http://localhost:3000",
        ],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Content-Disposition"],
    )

    app.state.config = config
    app.state.db = db
    app.state.session_service = SessionService(db, config)
    app.state.review_orchestrator = ReviewOrchestrator(db, config)
    app.state.corpus_repo = CorpusRepository(db)
    app.state.profile_repo = ProfileRepository(db)
    app.state.llm_client_factory = None

    _register_exception_handlers(app)
    app.include_router(api_router, prefix="/api/v1")

    static_dir = (
        config.static_dir
        if config.static_dir is not None
        else Path(__file__).resolve().parents[2] / "frontend" / "dist"
    )
    static_root = static_dir.resolve()
    index_file = static_root / "index.html"

    if index_file.is_file() and index_file.resolve().is_relative_to(static_root):
        async def serve_spa(full_path: str) -> FileResponse:
            if "\x00" in full_path or "\\" in full_path:
                raise HTTPException(status_code=404, detail="Not Found")

            rel = full_path.lstrip("/")
            # Defense-in-depth: never swallow /api or /api/... routes.
            if rel == "api" or rel.startswith("api/"):
                raise HTTPException(status_code=404, detail="Not Found")

            if rel:
                if any(part == ".." for part in Path(rel).parts):
                    raise HTTPException(status_code=404, detail="Not Found")
                candidate = (static_root / rel).resolve()
                if not candidate.is_relative_to(static_root):
                    raise HTTPException(status_code=404, detail="Not Found")
                if candidate.is_file():
                    return FileResponse(candidate)

            return FileResponse(index_file)

        app.router.add_api_route(
            "/{full_path:path}",
            serve_spa,
            methods=["GET", "HEAD"],
            include_in_schema=False,
            route_class_override=_NonApiSpaRoute,
        )

    return app
