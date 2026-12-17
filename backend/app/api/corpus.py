from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.api import (
    build_content_disposition,
    get_config,
    get_corpus_repo,
    read_upload_limited,
)
from app.config import _validate_path_segment
from app.services.session_service import UploadTooLargeError

router = APIRouter(prefix="/corpus", tags=["corpus"])


class CreateTagRequest(BaseModel):
    name: str
    description: str = ""


class UpsertTermRequest(BaseModel):
    term: str
    term_type: str = "manual_standard"
    frequency: int = 1
    doc_frequency: int = 1
    tag_id: str = "global"
    note: str = ""
    is_active: bool = True
    pinyin_full: str | None = None
    pinyin_initials: str | None = None


class UpsertConfusionRequest(BaseModel):
    wrong_text: str
    canonical_text: str = ""
    rule_kind: str = "typo"
    context_keywords: list[str] = Field(default_factory=list)
    explanation: str = ""
    severity: str = "warning"
    tag_id: str = "global"
    source: str = "manual"
    is_active: bool = True
    rule_id: str | None = None


class CorpusImportRequest(BaseModel):
    kind: str = "terms"
    format: str = "csv"
    tag_id: str = "global"
    content: str


@router.get("/tags")
async def list_tags(request: Request) -> list[dict[str, Any]]:
    repo = get_corpus_repo(request)
    return await asyncio.to_thread(repo.list_tags)


@router.post("/tags")
async def create_tag(body: CreateTagRequest, request: Request) -> dict[str, Any]:
    repo = get_corpus_repo(request)
    return await asyncio.to_thread(repo.create_tag, body.name, body.description)


@router.delete("/tags/{tag_id}")
async def delete_tag(tag_id: str, request: Request) -> dict[str, Any]:
    repo = get_corpus_repo(request)
    await asyncio.to_thread(repo.delete_tag, tag_id)
    return {"deleted": True, "tag_id": tag_id}


@router.post("/ingest")
async def ingest_corpus(
    request: Request,
    tag_id: Annotated[str, Form()] = "global",
    min_freq: Annotated[int, Form()] = 2,
    file: Annotated[list[UploadFile] | None, File()] = None,
    files: Annotated[list[UploadFile] | None, File()] = None,
) -> dict[str, Any]:
    if min_freq < 1:
        raise ValueError("min_freq must be >= 1")

    uploads: list[UploadFile] = []
    if file:
        uploads.extend(file)
    if files:
        uploads.extend(files)
    if not uploads:
        raise ValueError("At least one file must be uploaded")

    config = get_config(request)
    repo = get_corpus_repo(request)

    results: list[dict[str, Any]] = []
    ingested_count = 0
    duplicate_count = 0
    aggregated_terms: dict[str, dict[str, Any]] = {}

    try:
        for upload in uploads:
            filename = upload.filename or ""
            _validate_path_segment(filename, "filename", allow_edge_spaces=True)
            raw_bytes = await read_upload_limited(upload, config.max_upload_bytes)

            with tempfile.TemporaryDirectory(prefix="corpus_ingest_") as tmp_dir:
                tmp_path = Path(tmp_dir) / filename
                tmp_path.write_bytes(raw_bytes)
                res = await asyncio.to_thread(
                    repo.ingest_historical_report,
                    tmp_path,
                    filename,
                    tag_id=tag_id,
                    min_freq=min_freq,
                )

            results.append(res)
            if res.get("duplicate"):
                duplicate_count += 1
            else:
                ingested_count += 1
                for mt in res.get("mined_terms") or []:
                    term_str = str(mt["term"])
                    if term_str in aggregated_terms:
                        aggregated_terms[term_str]["frequency"] += int(mt["frequency"])
                    else:
                        aggregated_terms[term_str] = {
                            "term": term_str,
                            "pinyin_full": str(mt.get("pinyin_full") or ""),
                            "pinyin_initials": str(mt.get("pinyin_initials") or ""),
                            "frequency": int(mt["frequency"]),
                        }
    finally:
        for upload in uploads:
            await upload.close()

    mined_terms = sorted(
        aggregated_terms.values(),
        key=lambda item: (-int(item["frequency"]), str(item["term"])),
    )
    return {
        "tag_id": tag_id,
        "ingested_count": ingested_count,
        "duplicate_count": duplicate_count,
        "results": results,
        "mined_terms": mined_terms,
    }


@router.get("/documents")
async def list_documents(
    request: Request,
    tag_id: str | None = Query(default=None),
) -> list[dict[str, Any]]:
    repo = get_corpus_repo(request)
    return await asyncio.to_thread(repo.list_documents, tag_id=tag_id)


@router.get("/terms")
async def list_terms(
    request: Request,
    tag_id: str | None = Query(default=None),
    term_type: str | None = Query(default=None),
    q: str | None = Query(default=None),
    active_only: bool = Query(default=False),
) -> list[dict[str, Any]]:
    repo = get_corpus_repo(request)
    return await asyncio.to_thread(
        repo.list_terms,
        tag_id=tag_id,
        term_type=term_type,
        q=q,
        active_only=active_only,
    )


@router.post("/terms")
async def upsert_term(body: UpsertTermRequest, request: Request) -> dict[str, Any]:
    repo = get_corpus_repo(request)
    return await asyncio.to_thread(
        repo.upsert_term,
        term=body.term,
        term_type=body.term_type,
        frequency=body.frequency,
        doc_frequency=body.doc_frequency,
        tag_id=body.tag_id,
        note=body.note,
        is_active=body.is_active,
        pinyin_full=body.pinyin_full,
        pinyin_initials=body.pinyin_initials,
    )


@router.delete("/terms/{term_id}")
async def delete_term(term_id: str, request: Request) -> dict[str, Any]:
    repo = get_corpus_repo(request)
    await asyncio.to_thread(repo.delete_term, term_id)
    return {"deleted": True, "term_id": term_id}


@router.get("/confusions")
async def list_confusions(
    request: Request,
    tag_id: str | None = Query(default=None),
    rule_kind: str | None = Query(default=None),
    q: str | None = Query(default=None),
    active_only: bool = Query(default=False),
) -> list[dict[str, Any]]:
    repo = get_corpus_repo(request)
    return await asyncio.to_thread(
        repo.list_confusion_rules,
        tag_id=tag_id,
        rule_kind=rule_kind,
        q=q,
        active_only=active_only,
    )


@router.post("/confusions")
async def upsert_confusion(body: UpsertConfusionRequest, request: Request) -> dict[str, Any]:
    repo = get_corpus_repo(request)
    return await asyncio.to_thread(
        repo.upsert_confusion_rule,
        wrong_text=body.wrong_text,
        canonical_text=body.canonical_text,
        rule_kind=body.rule_kind,
        context_keywords=body.context_keywords,
        explanation=body.explanation,
        severity=body.severity,
        tag_id=body.tag_id,
        source=body.source,
        is_active=body.is_active,
        rule_id=body.rule_id,
    )


@router.delete("/confusions/{rule_id}")
async def delete_confusion(rule_id: str, request: Request) -> dict[str, Any]:
    repo = get_corpus_repo(request)
    await asyncio.to_thread(repo.delete_confusion_rule, rule_id)
    return {"deleted": True, "rule_id": rule_id}


@router.get("/collocations")
async def list_collocations(
    request: Request,
    tag_id: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=2000),
) -> list[dict[str, Any]]:
    repo = get_corpus_repo(request)
    return await asyncio.to_thread(repo.list_collocations, tag_id=tag_id, limit=limit)


@router.post("/import")
async def import_corpus(request: Request) -> dict[str, Any]:
    config = get_config(request)
    repo = get_corpus_repo(request)
    content_type = (request.headers.get("content-type") or "").lower()

    if "multipart/form-data" in content_type:
        form = await request.form()
        kind = str(form.get("kind") or "terms").strip().lower()
        tag_id = str(form.get("tag_id") or "global").strip() or "global"
        raw_fmt = str(form.get("format") or "").strip().lower()
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            raise ValueError("Multipart import requires a 'file' field")
        try:
            raw_bytes = await read_upload_limited(upload, config.max_upload_bytes)  # type: ignore[arg-type]
        finally:
            close_fn = getattr(upload, "close", None)
            if callable(close_fn):
                await close_fn()
        try:
            content = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError("Import file must be valid UTF-8 text") from exc
        if not raw_fmt:
            fname = str(getattr(upload, "filename", "") or "").lower()
            raw_fmt = "json" if fname.endswith(".json") else "csv"
        fmt = raw_fmt
    else:
        raw_body = await request.body()
        if len(raw_body) > config.max_upload_bytes:
            raise UploadTooLargeError(
                f"Import payload size exceeds limit ({config.max_upload_bytes} bytes)."
            )
        payload = json.loads(raw_body.decode("utf-8"))
        req = CorpusImportRequest.model_validate(payload)
        kind = req.kind.strip().lower()
        fmt = req.format.strip().lower()
        tag_id = req.tag_id.strip() or "global"
        content = req.content

    if fmt not in ("csv", "json"):
        raise ValueError(f"Unsupported import format: {fmt}")

    if kind == "terms":
        imported_count = await asyncio.to_thread(
            repo.import_terms, content, fmt, tag_id=tag_id  # type: ignore[arg-type]
        )
    elif kind == "confusions":
        imported_count = await asyncio.to_thread(
            repo.import_confusions, content, fmt, tag_id=tag_id  # type: ignore[arg-type]
        )
    else:
        raise ValueError(f"Unsupported corpus import kind: {kind}")

    return {
        "kind": kind,
        "format": fmt,
        "tag_id": tag_id,
        "imported_count": imported_count,
    }


@router.get("/export")
async def export_corpus(
    request: Request,
    kind: str = Query(default="terms"),
    format: str = Query(default="csv"),
    tag_id: str | None = Query(default=None),
) -> Response:
    repo = get_corpus_repo(request)
    kind_clean = kind.strip().lower()
    fmt_clean = format.strip().lower()

    if fmt_clean not in ("csv", "json"):
        raise ValueError(f"Unsupported export format: {fmt_clean}")

    if kind_clean == "terms":
        exported = await asyncio.to_thread(
            repo.export_terms, fmt_clean, tag_id=tag_id  # type: ignore[arg-type]
        )
    elif kind_clean == "confusions":
        exported = await asyncio.to_thread(
            repo.export_confusions, fmt_clean, tag_id=tag_id  # type: ignore[arg-type]
        )
    else:
        raise ValueError(f"Unsupported corpus export kind: {kind_clean}")

    media_type = (
        "text/csv; charset=utf-8" if fmt_clean == "csv" else "application/json; charset=utf-8"
    )
    tag_label = tag_id or "all"
    filename = f"corpus_{kind_clean}_{tag_label}.{fmt_clean}"
    return Response(
        content=exported.encode("utf-8"),
        media_type=media_type,
        headers={"Content-Disposition": build_content_disposition(filename)},
    )
