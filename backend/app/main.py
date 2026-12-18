from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import mimetypes
from pathlib import Path
import sys

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.routing import APIRoute
from starlette.datastructures import MutableHeaders
from starlette.routing import Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import __version__
from app.api import format_error_detail
from app.api.router import api_router
from app.config import RuntimeConfig
from app.corpus.repository import CorpusRepository, ProfileRepository
from app.db.database import Database
from app.documents.docx_writer import ProtectedSpanEditError
from app.documents.libreoffice_converter import (
    LibreOfficeConversionError,
    LibreOfficeConverter,
    LibreOfficeUnavailableError,
)
from app.documents.text_pdf_parser import UnsupportedFormatError
from app.engine.csc_checker import CscChecker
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


mimetypes.add_type("text/javascript", ".mjs")


def _is_api_path(path: str) -> bool:
    rel = path.lstrip("/")
    return rel == "api" or rel.startswith("api/")


class _ApiIdentityHeaderMiddleware:
    """Inject X-WordCheck-API: 1 on all /api and /api/* HTTP responses."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http" or not _is_api_path(str(scope.get("path", ""))):
            await self.app(scope, receive, send)
            return

        async def send_with_identity_header(message: Message) -> None:
            if message.get("type") == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-WordCheck-API"] = "1"
            await send(message)

        await self.app(scope, receive, send_with_identity_header)


class _NonApiSpaRoute(APIRoute):
    """SPA catch-all route that refuses all /api and /api/* paths (even as partial matches)."""

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        if scope.get("type") == "http" and _is_api_path(str(scope.get("path", ""))):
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
        (LibreOfficeUnavailableError, 503),
        (LibreOfficeConversionError, 502),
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

    async def _internal_error_handler(request: Request, _exc: Exception) -> JSONResponse:
        headers = {"X-WordCheck-API": "1"} if _is_api_path(request.url.path) else None
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal Server Error"},
            headers=headers,
        )

    app.add_exception_handler(500, _internal_error_handler)


def _default_static_dir() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bundled = Path(meipass) / "frontend_dist"
        if bundled.is_dir():
            return bundled
    if getattr(sys, "frozen", False):
        exe_sibling = Path(sys.executable).resolve().parent / "frontend_dist"
        if exe_sibling.is_dir():
            return exe_sibling
    resolved = Path(__file__).resolve()
    if len(resolved.parents) > 2:
        return resolved.parents[2] / "frontend" / "dist"
    return resolved.parent / "frontend" / "dist"


def create_app(config: RuntimeConfig) -> FastAPI:
    """Create and configure the Tech Report Workbench FastAPI application."""
    config.ensure_dirs()
    db = Database(config.db_path)
    db.init_schema()

    @asynccontextmanager
    async def _lifespan(application: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            orchestrator = getattr(application.state, "review_orchestrator", None)
            if orchestrator is not None:
                await orchestrator.shutdown()

    app = FastAPI(
        title="Tech Report Workbench API",
        version=__version__,
        lifespan=_lifespan,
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
        expose_headers=["Content-Disposition", "X-WordCheck-API"],
    )
    app.add_middleware(_ApiIdentityHeaderMiddleware)

    libreoffice_converter = LibreOfficeConverter(
        enabled=config.enable_libreoffice_preview,
        binary_path=config.libreoffice_bin,
        timeout_sec=config.libreoffice_timeout_sec,
    )
    csc_checker = CscChecker(config)

    app.state.config = config
    app.state.db = db
    app.state.libreoffice_converter = libreoffice_converter
    app.state.csc_checker = csc_checker
    app.state.session_service = SessionService(
        db,
        config,
        libreoffice_converter=libreoffice_converter,
        csc_checker=csc_checker,
    )
    app.state.review_orchestrator = ReviewOrchestrator(
        db,
        config,
        csc_checker=csc_checker,
    )
    app.state.corpus_repo = CorpusRepository(db)
    app.state.profile_repo = ProfileRepository(db)
    app.state.llm_client_factory = None

    _register_exception_handlers(app)
    app.include_router(api_router, prefix="/api/v1")

    static_dir = (
        config.static_dir
        if config.static_dir is not None
        else _default_static_dir()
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
