from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Body, File, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from app.api import (
    build_content_disposition,
    format_error_detail,
    get_config,
    get_db,
    get_libreoffice_converter,
    get_review_orchestrator,
    get_session_service,
    read_upload_limited,
)
from app.models.schemas import ReviewStartResponse, ReviewStatusResponse
from app.services.session_service import (
    DOCX_MEDIA_TYPE,
    PDF_MEDIA_TYPE,
    _load_session_row,
)

router = APIRouter(prefix="/sessions", tags=["sessions"])


class ReviewStreamRequest(BaseModel):
    profile_id: str = "default"
    mode: str = "offline"
    endpoint_id: str | None = None
    use_desensitize: bool = True
    summary_check: bool = False
    retry_chunk_indices: list[int] | None = None


class AcceptIssueRequest(BaseModel):
    remember_rule: bool = False
    target_tag_id: str | None = None


class IgnoreIssueRequest(BaseModel):
    pass


class WhitelistIssueRequest(BaseModel):
    target_tag_id: str | None = None


class BatchAcceptRequest(BaseModel):
    min_confidence: float = Field(default=0.85, ge=0.0, le=1.0)


class EditBlockRequest(BaseModel):
    text: str


def _format_sse_frame(event: dict[str, Any]) -> str:
    event_type = str(event.get("type") or "message")
    payload = json.dumps(event, ensure_ascii=False)
    return f"event: {event_type}\ndata: {payload}\n\n"


@router.post("/upload")
async def upload_session(
    request: Request,
    file: Annotated[UploadFile, File()],
    profile_id: Annotated[str, Form()] = "default",
) -> dict[str, Any]:
    config = get_config(request)
    svc = get_session_service(request)
    try:
        raw_bytes = await read_upload_limited(file, config.max_upload_bytes)
        filename = file.filename or ""
        return await asyncio.to_thread(
            svc.create_session_from_upload,
            raw_bytes,
            filename,
            profile_id=profile_id,
        )
    finally:
        await file.close()


@router.get("")
async def list_sessions(request: Request) -> list[dict[str, Any]]:
    svc = get_session_service(request)
    return await asyncio.to_thread(svc.list_sessions)


@router.get("/{session_id}")
async def get_session(session_id: str, request: Request) -> dict[str, Any]:
    svc = get_session_service(request)
    return await asyncio.to_thread(svc.get_session_detail, session_id)


@router.post("/{session_id}/review/stream")
async def stream_review(
    session_id: str,
    request: Request,
    body: Annotated[ReviewStreamRequest | None, Body()] = None,
) -> StreamingResponse:
    req = body or ReviewStreamRequest()
    orchestrator = get_review_orchestrator(request)
    cancel_event = asyncio.Event()

    gen = orchestrator.run_review_stream(
        session_id=session_id,
        profile_id=req.profile_id,
        mode=req.mode,  # type: ignore[arg-type]
        endpoint_id=req.endpoint_id,
        use_desensitize=req.use_desensitize,
        summary_check=req.summary_check,
        retry_chunk_indices=req.retry_chunk_indices,
        cancel_event=cancel_event,
    )

    # Prime the generator before building StreamingResponse so pre-flight errors
    # (403 offline/LAN policy, 404 missing session/profile/endpoint, 400 invalid args)
    # propagate to FastAPI's unified exception handlers with proper HTTP status codes.
    try:
        first_event: dict[str, Any] | None = await anext(gen)
    except StopAsyncIteration:
        first_event = None
    except BaseException:
        await gen.aclose()
        raise

    async def event_stream() -> AsyncIterator[str]:
        completed = first_event is None
        try:
            if first_event is not None:
                if first_event.get("type") == "done":
                    completed = True
                yield _format_sse_frame(first_event)
            async for event in gen:
                if event.get("type") == "done":
                    completed = True
                yield _format_sse_frame(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            yield _format_sse_frame({"type": "error", "detail": format_error_detail(exc)})
        finally:
            if not completed:
                cancel_event.set()
                if not orchestrator.is_superseded(session_id, cancel_event):
                    orchestrator.cancel_review(session_id)
            await gen.aclose()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/{session_id}/review/start", response_model=ReviewStartResponse)
async def start_review(
    session_id: str,
    request: Request,
    body: Annotated[ReviewStreamRequest | None, Body()] = None,
) -> ReviewStartResponse:
    req = body or ReviewStreamRequest()
    orchestrator = get_review_orchestrator(request)
    return await orchestrator.start_review_job(
        session_id=session_id,
        profile_id=req.profile_id,
        mode=req.mode,  # type: ignore[arg-type]
        endpoint_id=req.endpoint_id,
        use_desensitize=req.use_desensitize,
        summary_check=req.summary_check,
        retry_chunk_indices=req.retry_chunk_indices,
    )


@router.get("/{session_id}/review/status", response_model=ReviewStatusResponse)
async def get_review_status(
    session_id: str,
    request: Request,
    job_id: str | None = Query(default=None),
    after: int = Query(default=0),
) -> ReviewStatusResponse:
    orchestrator = get_review_orchestrator(request)
    return orchestrator.get_review_job_status(
        session_id=session_id,
        job_id=job_id,
        after=after,
    )


@router.post("/{session_id}/review/cancel")
async def cancel_review(session_id: str, request: Request) -> dict[str, Any]:
    db = get_db(request)
    orchestrator = get_review_orchestrator(request)

    def _ensure_exists() -> None:
        with db.connect() as conn:
            _load_session_row(conn, session_id)

    await asyncio.to_thread(_ensure_exists)
    cancelled = orchestrator.cancel_review(session_id)
    return {"session_id": session_id, "cancelled": cancelled}


@router.post("/{session_id}/desensitize-preview")
async def desensitize_preview(session_id: str, request: Request) -> dict[str, Any]:
    orchestrator = get_review_orchestrator(request)
    return await asyncio.to_thread(orchestrator.preview_desensitization, session_id)


@router.post("/{session_id}/issues/batch-accept")
async def batch_accept_issues(
    session_id: str,
    request: Request,
    body: Annotated[BatchAcceptRequest | None, Body()] = None,
) -> dict[str, Any]:
    req = body or BatchAcceptRequest()
    svc = get_session_service(request)
    return await asyncio.to_thread(
        svc.batch_accept_high_confidence,
        session_id,
        min_confidence=req.min_confidence,
    )


@router.post("/{session_id}/issues/{issue_id}/accept")
async def accept_issue(
    session_id: str,
    issue_id: str,
    request: Request,
    body: Annotated[AcceptIssueRequest | None, Body()] = None,
) -> dict[str, Any]:
    req = body or AcceptIssueRequest()
    svc = get_session_service(request)
    return await asyncio.to_thread(
        svc.accept_issue,
        session_id,
        issue_id,
        remember_rule=req.remember_rule,
        target_tag_id=req.target_tag_id,
    )


@router.post("/{session_id}/issues/{issue_id}/ignore")
async def ignore_issue(
    session_id: str,
    issue_id: str,
    request: Request,
    body: Annotated[IgnoreIssueRequest | None, Body()] = None,
) -> dict[str, Any]:
    _ = body
    svc = get_session_service(request)
    return await asyncio.to_thread(svc.ignore_issue, session_id, issue_id)


@router.post("/{session_id}/issues/{issue_id}/whitelist")
async def whitelist_issue(
    session_id: str,
    issue_id: str,
    request: Request,
    body: Annotated[WhitelistIssueRequest | None, Body()] = None,
) -> dict[str, Any]:
    req = body or WhitelistIssueRequest()
    svc = get_session_service(request)
    return await asyncio.to_thread(
        svc.whitelist_issue,
        session_id,
        issue_id,
        target_tag_id=req.target_tag_id,
    )


@router.patch("/{session_id}/blocks/{block_id}")
async def patch_block(
    session_id: str,
    block_id: str,
    body: EditBlockRequest,
    request: Request,
) -> dict[str, Any]:
    svc = get_session_service(request)
    return await asyncio.to_thread(svc.manual_edit_block, session_id, block_id, body.text)


@router.post("/{session_id}/blocks/{block_id}/recheck")
async def recheck_block(
    session_id: str,
    block_id: str,
    request: Request,
) -> dict[str, Any]:
    svc = get_session_service(request)
    issues = await asyncio.to_thread(svc.recheck_block, session_id, block_id)
    return {
        "session_id": session_id,
        "block_id": block_id,
        "block_issues": [item.model_dump() for item in issues],
    }


@router.post("/{session_id}/undo")
async def undo_session(session_id: str, request: Request) -> dict[str, Any]:
    svc = get_session_service(request)
    return await asyncio.to_thread(svc.undo, session_id)


@router.post("/{session_id}/redo")
async def redo_session(session_id: str, request: Request) -> dict[str, Any]:
    svc = get_session_service(request)
    return await asyncio.to_thread(svc.redo, session_id)


@router.get("/{session_id}/export")
async def export_session(
    session_id: str,
    request: Request,
    mode: str = Query(...),
) -> Response:
    svc = get_session_service(request)
    payload, download_filename, media_type = await asyncio.to_thread(
        svc.export_session,
        session_id,
        mode,  # type: ignore[arg-type]
    )
    headers = {"Content-Disposition": build_content_disposition(download_filename)}
    if isinstance(payload, Path):
        return FileResponse(path=payload, media_type=media_type, headers=headers)
    return Response(content=payload, media_type=media_type, headers=headers)


@router.get("/{session_id}/media/{media_name:path}")
async def get_session_media(
    session_id: str,
    media_name: str,
    request: Request,
) -> Response:
    svc = get_session_service(request)
    data, content_type = await asyncio.to_thread(
        svc.read_session_media,
        session_id,
        media_name,
    )
    headers = {
        "Cache-Control": "private, max-age=3600",
        "X-Content-Type-Options": "nosniff",
    }
    if content_type == "image/svg+xml" or not content_type.startswith("image/"):
        headers["Content-Security-Policy"] = "sandbox"
    return Response(content=data, media_type=content_type, headers=headers)


@router.get("/{session_id}/preview.docx")
async def get_session_preview_docx(
    session_id: str,
    request: Request,
) -> FileResponse:
    svc = get_session_service(request)
    converter = get_libreoffice_converter(request)
    preview_path = await asyncio.to_thread(
        svc.get_preview_docx,
        session_id,
        converter,
    )
    return FileResponse(
        path=preview_path,
        media_type=DOCX_MEDIA_TYPE,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{session_id}/preview.pdf")
async def get_session_preview_pdf(
    session_id: str,
    request: Request,
) -> FileResponse:
    svc = get_session_service(request)
    converter = get_libreoffice_converter(request)
    preview_path = await svc.get_preview_pdf(session_id, converter=converter)
    return FileResponse(
        path=preview_path,
        media_type=PDF_MEDIA_TYPE,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
