from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from fastapi import Request, UploadFile

from app.config import RuntimeConfig
from app.corpus.repository import CorpusRepository, ProfileRepository
from app.db.database import Database
from app.documents.libreoffice_converter import LibreOfficeConverter
from app.engine.csc_checker import CscChecker
from app.services.review_orchestrator import ReviewOrchestrator
from app.services.session_service import SessionService, UploadTooLargeError

_UPLOAD_CHUNK_SIZE = 1024 * 1024  # 1 MiB


def format_error_detail(exc: Exception) -> str:
    """Produce a clean human-readable detail string without KeyError's extra quotes."""
    if isinstance(exc, KeyError) and exc.args:
        return str(exc.args[0])
    return str(exc) or exc.__class__.__name__


async def read_upload_limited(upload: UploadFile, max_bytes: int) -> bytes:
    """Read an uploaded file in bounded chunks, raising UploadTooLargeError if > max_bytes."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(_UPLOAD_CHUNK_SIZE)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise UploadTooLargeError(
                f"Uploaded file size exceeds limit ({max_bytes} bytes)."
            )
        chunks.append(chunk)
    return b"".join(chunks)


def build_content_disposition(filename: str) -> str:
    """Build an RFC 5987 Content-Disposition header safe for Chinese/Unicode filenames."""
    safe_name = (
        (filename or "export")
        .replace("\r", "")
        .replace("\n", "")
        .replace('"', "")
        .replace("\\", "")
        .strip()
    ) or "export"
    path = Path(safe_name)
    ext = "".join(ch for ch in path.suffix if ch.isascii() and (ch.isalnum() or ch == "."))
    ascii_stem = "".join(
        ch if (ch.isascii() and (ch.isalnum() or ch in "._-")) else "_"
        for ch in path.stem
    ).strip("_")
    ascii_fallback = f"{ascii_stem or 'export'}{ext}"
    encoded_utf8 = quote(safe_name, safe="")
    return f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded_utf8}'


def get_config(request: Request) -> RuntimeConfig:
    cfg: RuntimeConfig = request.app.state.config
    return cfg


def get_db(request: Request) -> Database:
    db: Database = request.app.state.db
    return db


def get_session_service(request: Request) -> SessionService:
    svc: SessionService = request.app.state.session_service
    return svc


def get_review_orchestrator(request: Request) -> ReviewOrchestrator:
    orch: ReviewOrchestrator = request.app.state.review_orchestrator
    return orch


def get_corpus_repo(request: Request) -> CorpusRepository:
    repo: CorpusRepository = request.app.state.corpus_repo
    return repo


def get_profile_repo(request: Request) -> ProfileRepository:
    repo: ProfileRepository = request.app.state.profile_repo
    return repo


def get_libreoffice_converter(request: Request) -> LibreOfficeConverter:
    converter: LibreOfficeConverter = request.app.state.libreoffice_converter
    return converter


def get_csc_checker(request: Request) -> CscChecker:
    checker: CscChecker = request.app.state.csc_checker
    return checker


__all__ = [
    "build_content_disposition",
    "format_error_detail",
    "get_config",
    "get_corpus_repo",
    "get_csc_checker",
    "get_db",
    "get_libreoffice_converter",
    "get_profile_repo",
    "get_review_orchestrator",
    "get_session_service",
    "read_upload_limited",
]
