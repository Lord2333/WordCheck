from __future__ import annotations

import asyncio
import contextlib
import json
import sqlite3
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import uuid4

from app.config import RuntimeConfig
from app.corpus.repository import CorpusRepository, ProfileRepository
from app.db.crypto import SecretBox
from app.db.database import Database
from app.engine.csc_checker import CscChecker
from app.engine.desensitizer import Desensitizer, DesensitizeSession
from app.engine.hard_rules import HardRulesChecker
from app.engine.lexicon_checker import LexiconChecker
from app.engine.llm_reviewer import (
    LlmEndpointConfig,
    LlmReviewer,
    OfflineModeViolationError,
    extract_top_doc_terms,
    validate_llm_egress,
)
from app.engine.merger import merge_issues
from app.models.schemas import (
    DocumentBlock,
    DraftIssue,
    ReviewIssue,
    ReviewStartResponse,
    ReviewStatusResponse,
)
from app.services.session_service import (
    _draft_to_review_issue,
    _load_block_issues,
    _load_session_blocks,
    _load_session_row,
)

ReviewMode = Literal["offline", "hybrid"]
_SUMMARY_CHUNK_INDEX = -1
_JOB_TTL_SECONDS = 30 * 60
_MAX_FINISHED_JOBS = 200


class EndpointNotFoundError(LookupError):
    """Raised when a requested or default LLM endpoint cannot be found."""


@dataclass
class ReviewJobState:
    """In-memory state buffer for a background JSON-polled review job."""

    job_id: str
    session_id: str
    status: str = "reviewing"
    stage: str = "init"
    percent: int = 0
    completed: int = 0
    total: int = 0
    message: str = ""
    streamed_issue_count: int = 0
    total_issues: int = 0
    failed_chunks: list[dict[str, Any]] = field(default_factory=list)
    cancelled: bool = False
    error_detail: str | None = None
    done: bool = False
    events: list[dict[str, Any]] = field(default_factory=list)
    created_at: float = field(default_factory=time.monotonic)
    finished_at: float | None = None
    cancel_event: asyncio.Event | None = None
    task: asyncio.Task[None] | None = None


def _format_exception_detail(exc: Exception) -> str:
    if isinstance(exc, KeyError) and exc.args:
        return str(exc.args[0])
    return str(exc) or exc.__class__.__name__


def _compact_event_for_polling(event: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Strip heavy raw issue lists from buffered polling events, keeping issue_count."""
    if event.get("type") == "issues":
        raw_issues = event.get("issues")
        issue_count = (
            len(raw_issues)
            if isinstance(raw_issues, list)
            else int(event.get("issue_count", 0))
        )
        compact = {k: v for k, v in event.items() if k != "issues"}
        compact["issue_count"] = issue_count
        return compact, issue_count
    return dict(event), 0


def _apply_event_to_job(job: ReviewJobState, event: dict[str, Any]) -> None:
    """Apply a single stream event to ReviewJobState and append compact event."""
    compact, issue_count = _compact_event_for_polling(event)
    ev_type = str(compact.get("type") or "")

    if ev_type == "progress":
        if compact.get("stage") is not None:
            job.stage = str(compact["stage"])
        if compact.get("percent") is not None:
            job.percent = int(compact["percent"])
        if compact.get("completed") is not None:
            job.completed = int(compact["completed"])
        if compact.get("total") is not None:
            job.total = int(compact["total"])
        if compact.get("message") is not None:
            job.message = str(compact["message"])
    elif ev_type == "issues":
        if compact.get("stage") is not None:
            job.stage = str(compact["stage"])
        job.streamed_issue_count += issue_count
    elif ev_type == "chunk_error":
        if compact.get("stage") is not None:
            job.stage = str(compact["stage"])
        entry = {
            "chunk_index": int(compact.get("chunk_index", 0)),
            "block_ids": list(compact.get("block_ids") or []),
            "error": str(compact.get("error") or ""),
        }
        job.failed_chunks = _sort_failed_chunks(
            [e for e in job.failed_chunks if int(e.get("chunk_index", 0)) != entry["chunk_index"]]
            + [entry]
        )
    elif ev_type == "cancelled":
        if compact.get("stage") is not None:
            job.stage = str(compact["stage"])
        if compact.get("percent") is not None:
            job.percent = int(compact["percent"])
        if compact.get("completed") is not None:
            job.completed = int(compact["completed"])
        if compact.get("total") is not None:
            job.total = int(compact["total"])
        job.cancelled = True
        job.status = "cancelled"
        job.message = str(compact.get("message") or "审校已取消")
    elif ev_type == "done":
        prev_stage = job.stage
        job.status = str(
            compact.get("status")
            or ("cancelled" if compact.get("cancelled") else "reviewed")
        )
        job.cancelled = bool(compact.get("cancelled", job.cancelled))
        job.total_issues = int(compact.get("total_issues", job.total_issues))
        if isinstance(compact.get("failed_chunks"), list):
            job.failed_chunks = list(compact["failed_chunks"])
        if job.cancelled:
            job.message = str(compact.get("message") or "审校已取消")
        else:
            job.stage = "complete"
            job.percent = 100
            if compact.get("message"):
                job.message = str(compact["message"])
            elif prev_stage != "complete" or not job.message:
                if job.failed_chunks:
                    job.message = (
                        f"审校完成（{len(job.failed_chunks)} 个分块失败），"
                        f"共 {job.total_issues} 条问题"
                    )
                else:
                    job.message = f"审校完成，共 {job.total_issues} 条问题"
        job.done = True
        job.finished_at = time.monotonic()
    elif ev_type == "error":
        detail = str(compact.get("detail") or "审校任务异常中断")
        job.status = "failed"
        job.error_detail = detail
        job.message = detail
        job.done = True
        job.finished_at = time.monotonic()

    job.events.append(compact)


def _sort_failed_chunks(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        entries,
        key=lambda item: (
            1 if int(item.get("chunk_index", 0)) < 0 else 0,
            int(item.get("chunk_index", 0)),
        ),
    )


def _review_issue_to_draft(issue: ReviewIssue) -> DraftIssue:
    return DraftIssue(
        block_id=issue.block_id,
        start_offset=issue.start_offset,
        end_offset=issue.end_offset,
        original_text=issue.original_text,
        suggested_text=issue.suggested_text,
        category=issue.category,
        severity=issue.severity,
        source=issue.source,
        reason=issue.reason,
        is_paragraph_level=issue.is_paragraph_level,
        confidence=issue.confidence,
        rule_code=issue.rule_code,
    )


def _can_pair_existing_pending(existing: ReviewIssue, merged: DraftIssue) -> bool:
    if existing.block_id != merged.block_id:
        return False
    if existing.is_paragraph_level != merged.is_paragraph_level:
        return False
    if existing.is_paragraph_level:
        if existing.suggested_text or merged.suggested_text:
            return existing.suggested_text == merged.suggested_text
        return existing.category == merged.category

    if existing.start_offset < existing.end_offset and merged.start_offset < merged.end_offset:
        overlaps = (
            existing.start_offset < merged.end_offset
            and merged.start_offset < existing.end_offset
        )
    else:
        overlaps = (
            existing.start_offset == merged.start_offset
            and existing.end_offset == merged.end_offset
        )
    if not overlaps:
        return False

    if existing.suggested_text or merged.suggested_text:
        return existing.suggested_text == merged.suggested_text

    return (
        existing.start_offset == merged.start_offset
        and existing.end_offset == merged.end_offset
        and existing.category == merged.category
    )


def _insert_review_issues(conn: sqlite3.Connection, issues: list[ReviewIssue]) -> None:
    if not issues:
        return
    conn.executemany(
        """
        INSERT INTO review_issues (
            issue_id, session_id, block_id, start_offset, end_offset,
            orig_start_offset, orig_end_offset, original_text, suggested_text,
            category, severity, source, reason, status, is_paragraph_level,
            confidence, rule_code
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                iss.issue_id,
                iss.session_id,
                iss.block_id,
                iss.start_offset,
                iss.end_offset,
                iss.orig_start_offset,
                iss.orig_end_offset,
                iss.original_text,
                iss.suggested_text,
                iss.category,
                iss.severity,
                iss.source,
                iss.reason,
                iss.status,
                1 if iss.is_paragraph_level else 0,
                iss.confidence,
                iss.rule_code,
            )
            for iss in issues
        ],
    )


class ReviewOrchestrator:
    """Streaming Layer 1 + optional Layer 1.5 CSC + Layer 2 + optional Layer 3 review orchestrator."""

    def __init__(
        self,
        db: Database,
        config: RuntimeConfig,
        llm_reviewer_factory: Callable[[RuntimeConfig], LlmReviewer] | None = None,
        csc_checker: CscChecker | None = None,
    ) -> None:
        self.db = db
        self.config = config
        self._llm_reviewer_factory = llm_reviewer_factory
        self._csc_checker = csc_checker if csc_checker is not None else CscChecker(config)
        self._corpus_repo = CorpusRepository(db)
        self._profile_repo = ProfileRepository(db)
        self._cancel_events: dict[str, asyncio.Event] = {}
        self._jobs: dict[str, ReviewJobState] = {}
        self._latest_job_by_session: dict[str, str] = {}

    def is_superseded(self, session_id: str, cancel_event: asyncio.Event) -> bool:
        """Return True iff another active review has replaced cancel_event for session_id."""
        current = self._cancel_events.get(session_id)
        if current is not None and current is not cancel_event:
            return True
        return any(
            job.session_id == session_id
            and not job.done
            and job.cancel_event is not None
            and job.cancel_event is not cancel_event
            for job in self._jobs.values()
        )

    def cancel_review(self, session_id: str) -> bool:
        """Signal cooperative cancellation for an active review stream or polling job."""
        cancelled = False
        event = self._cancel_events.get(session_id)
        if event is not None:
            event.set()
            cancelled = True
        for job in self._jobs.values():
            if job.session_id == session_id and not job.done and job.cancel_event is not None:
                job.cancel_event.set()
                cancelled = True
        return cancelled

    def _remove_job(self, job_id: str) -> None:
        job = self._jobs.pop(job_id, None)
        if job is not None and self._latest_job_by_session.get(job.session_id) == job_id:
            self._latest_job_by_session.pop(job.session_id, None)

    def _evict_finished_jobs(self, now: float | None = None) -> None:
        """Evict finished jobs past 30-min TTL or exceeding the 200-job retention cap."""
        current = time.monotonic() if now is None else now
        expired_ids = [
            job.job_id
            for job in self._jobs.values()
            if job.done
            and job.finished_at is not None
            and (current - job.finished_at) > _JOB_TTL_SECONDS
        ]
        for job_id in expired_ids:
            self._remove_job(job_id)

        remaining_finished = [
            job
            for job in self._jobs.values()
            if job.done and job.finished_at is not None
        ]
        if len(remaining_finished) > _MAX_FINISHED_JOBS:
            remaining_finished.sort(key=lambda j: (j.finished_at or 0.0, j.created_at))
            overflow = len(remaining_finished) - _MAX_FINISHED_JOBS
            for job in remaining_finished[:overflow]:
                self._remove_job(job.job_id)

    async def start_review_job(
        self,
        session_id: str,
        profile_id: str = "default",
        mode: ReviewMode = "offline",
        endpoint_id: str | None = None,
        use_desensitize: bool = True,
        summary_check: bool = False,
        retry_chunk_indices: list[int] | None = None,
    ) -> ReviewStartResponse:
        """Start a background review job with synchronous pre-flight validation."""
        self._evict_finished_jobs()
        cancel_event = asyncio.Event()
        gen = self.run_review_stream(
            session_id=session_id,
            profile_id=profile_id,
            mode=mode,
            endpoint_id=endpoint_id,
            use_desensitize=use_desensitize,
            summary_check=summary_check,
            retry_chunk_indices=retry_chunk_indices,
            cancel_event=cancel_event,
        )

        # Prime the generator synchronously so pre-flight errors (403 offline/LAN,
        # 404 missing session/profile/endpoint, 400 invalid args) raise immediately.
        try:
            first_event: dict[str, Any] | None = await anext(gen)
        except StopAsyncIteration:
            first_event = None
        except BaseException:
            aclose = getattr(gen, "aclose", None)
            if aclose is not None:
                await aclose()
            raise

        job = ReviewJobState(
            job_id=f"job_{uuid4().hex[:12]}",
            session_id=session_id,
            cancel_event=cancel_event,
        )

        if first_event is not None:
            _apply_event_to_job(job, first_event)
        else:
            job.done = True
            job.finished_at = time.monotonic()

        self._jobs[job.job_id] = job
        self._latest_job_by_session[session_id] = job.job_id

        if job.done:
            aclose = getattr(gen, "aclose", None)
            if aclose is not None:
                await aclose()
            self._evict_finished_jobs()
        else:
            job.task = asyncio.create_task(
                self._drain_review_job(job, gen),
                name=f"wordcheck-review-{job.job_id}",
            )

        return ReviewStartResponse(
            job_id=job.job_id,
            session_id=job.session_id,
            status=job.status,
            stage=job.stage,
            percent=job.percent,
            message=job.message,
            next_cursor=len(job.events),
            done=job.done,
            events=[dict(ev) for ev in job.events],
        )

    async def _drain_review_job(
        self,
        job: ReviewJobState,
        gen: AsyncIterator[dict[str, Any]],
    ) -> None:
        try:
            async for event in gen:
                _apply_event_to_job(job, event)
            if not job.done:
                job.done = True
                job.finished_at = time.monotonic()
        except asyncio.CancelledError:
            if job.cancel_event is not None:
                job.cancel_event.set()
            if not job.done:
                _apply_event_to_job(
                    job,
                    {
                        "type": "done",
                        "session_id": job.session_id,
                        "status": "cancelled",
                        "cancelled": True,
                        "total_issues": job.total_issues,
                        "failed_chunks": [dict(e) for e in job.failed_chunks],
                    },
                )
            raise
        except Exception as exc:  # noqa: BLE001
            detail = _format_exception_detail(exc)
            if not job.done:
                _apply_event_to_job(
                    job,
                    {
                        "type": "error",
                        "detail": detail,
                    },
                )
        finally:
            try:
                aclose = getattr(gen, "aclose", None)
                if aclose is not None:
                    await aclose()
            finally:
                if not job.done:
                    job.done = True
                    job.finished_at = time.monotonic()
                self._evict_finished_jobs()

    def get_review_job_status(
        self,
        session_id: str,
        job_id: str | None = None,
        after: int = 0,
    ) -> ReviewStatusResponse:
        """Return incremental polling snapshot for a live job or SQLite terminal fallback."""
        self._evict_finished_jobs()
        cursor = max(0, int(after))

        job: ReviewJobState | None = None
        if job_id is not None and job_id.strip():
            candidate = self._jobs.get(job_id.strip())
            if candidate is not None and candidate.session_id == session_id:
                job = candidate
        else:
            latest_id = self._latest_job_by_session.get(session_id)
            if latest_id is not None:
                candidate = self._jobs.get(latest_id)
                if candidate is not None and candidate.session_id == session_id:
                    job = candidate
                else:
                    self._latest_job_by_session.pop(session_id, None)

        if job is not None:
            return ReviewStatusResponse(
                job_id=job.job_id,
                session_id=job.session_id,
                status=job.status,
                stage=job.stage,
                percent=job.percent,
                completed=job.completed,
                total=job.total,
                message=job.message,
                streamed_issue_count=job.streamed_issue_count,
                total_issues=job.total_issues,
                failed_chunks=[dict(entry) for entry in job.failed_chunks],
                cancelled=job.cancelled,
                error_detail=job.error_detail,
                done=job.done,
                next_cursor=len(job.events),
                events=[dict(ev) for ev in job.events[cursor:]],
            )

        # Fallback to SQLite snapshot when job was evicted or backend restarted.
        with self.db.connect() as conn:
            session_row = _load_session_row(conn, session_id)
            total_issues = int(
                conn.execute(
                    "SELECT COUNT(*) FROM review_issues WHERE session_id = ?",
                    (session_id,),
                ).fetchone()[0]
            )

        raw_failed = json.loads(session_row["failed_chunks_json"] or "[]")
        failed_chunks = _sort_failed_chunks(
            [item for item in raw_failed if isinstance(item, dict)]
            if isinstance(raw_failed, list)
            else []
        )
        db_status = str(session_row["status"] or "uploaded")
        has_live_stream = session_id in self._cancel_events

        error_detail: str | None = None
        if db_status == "reviewing":
            if has_live_stream:
                resolved_status = "reviewing"
                stage = "reviewing"
                percent = 0
                message = "审校进行中..."
                cancelled = False
                done = False
            else:
                resolved_status = "failed"
                stage = "error"
                percent = 0
                error_detail = "后台审校任务已中断（服务可能已重启），请重新发起审校。"
                message = error_detail
                cancelled = False
                done = True
        elif db_status == "reviewed":
            resolved_status = "reviewed"
            stage = "complete"
            percent = 100
            message = f"审校完成，共 {total_issues} 条问题"
            cancelled = False
            done = True
        elif db_status == "partial_failed":
            resolved_status = "partial_failed"
            stage = "complete"
            percent = 100
            message = (
                f"审校完成（{len(failed_chunks)} 个分块失败），共 {total_issues} 条问题"
            )
            cancelled = False
            done = True
        elif db_status == "cancelled":
            resolved_status = "cancelled"
            stage = "cancelled"
            percent = 0
            message = "审校已取消"
            cancelled = True
            done = True
        elif db_status == "failed":
            resolved_status = "failed"
            stage = "error"
            percent = 0
            error_detail = "审校任务失败"
            message = error_detail
            cancelled = False
            done = True
        else:
            resolved_status = db_status
            stage = "idle"
            percent = 0
            message = ""
            cancelled = False
            done = True

        return ReviewStatusResponse(
            job_id=(job_id or "").strip(),
            session_id=session_id,
            status=resolved_status,
            stage=stage,
            percent=percent,
            completed=0,
            total=0,
            message=message,
            streamed_issue_count=total_issues,
            total_issues=total_issues,
            failed_chunks=failed_chunks,
            cancelled=cancelled,
            error_detail=error_detail,
            done=done,
            next_cursor=cursor,
            events=[],
        )

    async def shutdown(self) -> None:
        """Cooperatively cancel and await all running background review jobs."""
        for event in list(self._cancel_events.values()):
            event.set()

        active_tasks: list[asyncio.Task[None]] = []
        for job in list(self._jobs.values()):
            if job.cancel_event is not None:
                job.cancel_event.set()
            if job.task is not None and not job.task.done():
                job.task.cancel()
                active_tasks.append(job.task)

        if active_tasks:
            await asyncio.gather(*active_tasks, return_exceptions=True)

    def preview_desensitization(self, session_id: str) -> dict[str, Any]:
        """Preview active desensitization rules across all blocks of a session."""
        with self.db.connect() as conn:
            _load_session_row(conn, session_id)
            blocks = _load_session_blocks(conn, session_id)

        rules = self._profile_repo.list_desensitize_rules(active_only=True)
        desensitizer = Desensitizer.from_dicts(rules)
        preview = desensitizer.create_session().preview(blocks)
        return {
            "session_id": session_id,
            **preview,
        }

    def _load_endpoint_config(self, endpoint_id: str | None) -> LlmEndpointConfig:
        with self.db.connect() as conn:
            if endpoint_id is not None and endpoint_id.strip():
                row = conn.execute(
                    """
                    SELECT id, name, base_url, api_key_encrypted, model,
                           temperature, max_chunk_chars, concurrency, timeout_sec
                    FROM llm_endpoints
                    WHERE id = ?
                    """,
                    (endpoint_id.strip(),),
                ).fetchone()
                if row is None:
                    raise EndpointNotFoundError(
                        f"LLM endpoint not found: {endpoint_id}"
                    )
            else:
                row = conn.execute(
                    """
                    SELECT id, name, base_url, api_key_encrypted, model,
                           temperature, max_chunk_chars, concurrency, timeout_sec
                    FROM llm_endpoints
                    ORDER BY is_default DESC, updated_at DESC, created_at DESC, id ASC
                    LIMIT 1
                    """
                ).fetchone()
                if row is None:
                    raise EndpointNotFoundError(
                        "未配置可用的大模型端点，请先在设置页添加 OpenAI v1 端点。"
                    )

        encrypted = str(row["api_key_encrypted"] or "")
        api_key = (
            SecretBox(self.config.secret_key_path).decrypt(encrypted)
            if encrypted
            else ""
        )
        return LlmEndpointConfig(
            base_url=str(row["base_url"]),
            api_key=api_key,
            model=str(row["model"]),
            temperature=float(row["temperature"]),
            max_chunk_chars=int(row["max_chunk_chars"]),
            concurrency=int(row["concurrency"]),
            timeout_sec=int(row["timeout_sec"]),
        )

    def _create_llm_reviewer(self) -> LlmReviewer:
        if self._llm_reviewer_factory is not None:
            return self._llm_reviewer_factory(self.config)
        return LlmReviewer(self.config)

    def _persist_full_review_results(
        self,
        *,
        session_id: str,
        blocks: list[DocumentBlock],
        merged_drafts: list[DraftIssue],
        failed_chunks: list[dict[str, Any]],
        final_status: str,
    ) -> list[ReviewIssue]:
        block_map = {b.block_id: b for b in blocks}
        sorted_failed = _sort_failed_chunks(failed_chunks)

        with self.db.connect() as conn:
            ignored_rows = conn.execute(
                """
                SELECT block_id, start_offset, end_offset, original_text,
                       suggested_text, is_paragraph_level
                FROM review_issues
                WHERE session_id = ? AND status = 'ignored'
                """,
                (session_id,),
            ).fetchall()
            ignored_keys = {
                (
                    str(r["block_id"]),
                    int(r["start_offset"]),
                    int(r["end_offset"]),
                    str(r["original_text"]),
                    str(r["suggested_text"]),
                    bool(r["is_paragraph_level"]),
                )
                for r in ignored_rows
            }

            conn.execute(
                """
                DELETE FROM review_issues
                WHERE session_id = ? AND status IN ('pending', 'superseded')
                """,
                (session_id,),
            )

            to_insert: list[ReviewIssue] = []
            for draft in merged_drafts:
                blk = block_map.get(draft.block_id)
                if blk is None:
                    continue
                key = (
                    draft.block_id,
                    draft.start_offset,
                    draft.end_offset,
                    draft.original_text,
                    draft.suggested_text,
                    draft.is_paragraph_level,
                )
                if key in ignored_keys:
                    continue
                to_insert.append(_draft_to_review_issue(session_id, draft, blk))

            _insert_review_issues(conn, to_insert)

            conn.execute(
                """
                UPDATE review_sessions
                SET status = ?,
                    failed_chunks_json = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (
                    final_status,
                    json.dumps(sorted_failed, ensure_ascii=False),
                    session_id,
                ),
            )
            return to_insert

    def _persist_retry_results(
        self,
        *,
        session_id: str,
        blocks: list[DocumentBlock],
        retry_drafts: list[DraftIssue],
        updated_failed_chunks: list[dict[str, Any]],
        final_status: str,
    ) -> int:
        block_map = {b.block_id: b for b in blocks}
        drafts_by_block: dict[str, list[DraftIssue]] = {}
        for draft in retry_drafts:
            if draft.block_id in block_map:
                drafts_by_block.setdefault(draft.block_id, []).append(draft)

        sorted_failed = _sort_failed_chunks(updated_failed_chunks)

        with self.db.connect() as conn:
            for block_id, incoming_drafts in drafts_by_block.items():
                blk = block_map[block_id]
                existing_issues = _load_block_issues(conn, session_id, block_id)
                existing_pending = [i for i in existing_issues if i.status == "pending"]
                ignored_keys = {
                    (
                        i.start_offset,
                        i.end_offset,
                        i.original_text,
                        i.suggested_text,
                        i.is_paragraph_level,
                    )
                    for i in existing_issues
                    if i.status == "ignored"
                }

                filtered_incoming = [
                    d
                    for d in incoming_drafts
                    if (
                        d.start_offset,
                        d.end_offset,
                        d.original_text,
                        d.suggested_text,
                        d.is_paragraph_level,
                    )
                    not in ignored_keys
                ]
                if not filtered_incoming:
                    continue

                combined = [
                    _review_issue_to_draft(i) for i in existing_pending
                ] + filtered_incoming
                merged = merge_issues(combined)

                claimed_existing_ids: set[str] = set()
                updates: list[tuple[Any, ...]] = []
                inserts: list[ReviewIssue] = []

                for m in merged:
                    matched_existing: ReviewIssue | None = None
                    for candidate in existing_pending:
                        if candidate.issue_id in claimed_existing_ids:
                            continue
                        if _can_pair_existing_pending(candidate, m):
                            matched_existing = candidate
                            break

                    if matched_existing is not None:
                        claimed_existing_ids.add(matched_existing.issue_id)
                        unmodified = blk.text == blk.original_text
                        orig_start = (
                            m.start_offset if unmodified else matched_existing.orig_start_offset
                        )
                        orig_end = (
                            m.end_offset if unmodified else matched_existing.orig_end_offset
                        )
                        updates.append(
                            (
                                m.start_offset,
                                m.end_offset,
                                orig_start,
                                orig_end,
                                m.original_text,
                                m.suggested_text,
                                m.category,
                                m.severity,
                                m.source,
                                m.reason,
                                m.confidence,
                                m.rule_code,
                                session_id,
                                matched_existing.issue_id,
                            )
                        )
                    else:
                        inserts.append(_draft_to_review_issue(session_id, m, blk))

                if updates:
                    conn.executemany(
                        """
                        UPDATE review_issues
                        SET start_offset = ?,
                            end_offset = ?,
                            orig_start_offset = ?,
                            orig_end_offset = ?,
                            original_text = ?,
                            suggested_text = ?,
                            category = ?,
                            severity = ?,
                            source = ?,
                            reason = ?,
                            confidence = ?,
                            rule_code = ?,
                            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                        WHERE session_id = ? AND issue_id = ?
                        """,
                        updates,
                    )

                redundant_ids = [
                    p.issue_id
                    for p in existing_pending
                    if p.issue_id not in claimed_existing_ids
                ]
                if redundant_ids:
                    placeholders = ",".join("?" for _ in redundant_ids)
                    conn.execute(
                        f"""
                        DELETE FROM review_issues
                        WHERE session_id = ? AND issue_id IN ({placeholders})
                        """,
                        [session_id, *redundant_ids],
                    )

                _insert_review_issues(conn, inserts)

            conn.execute(
                """
                UPDATE review_sessions
                SET status = ?,
                    failed_chunks_json = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (
                    final_status,
                    json.dumps(sorted_failed, ensure_ascii=False),
                    session_id,
                ),
            )
            total_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM review_issues WHERE session_id = ?",
                    (session_id,),
                ).fetchone()[0]
            )
            return total_count

    async def run_review_stream(
        self,
        session_id: str,
        profile_id: str = "default",
        mode: ReviewMode = "offline",
        endpoint_id: str | None = None,
        use_desensitize: bool = True,
        summary_check: bool = False,
        retry_chunk_indices: list[int] | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Run streaming L1+L2(+optional L3) review or targeted failed-chunk retry."""
        if mode not in ("offline", "hybrid"):
            raise ValueError(f"Unsupported review mode: {mode!r}")

        # Tier 1 service-level hard lock: reject hybrid immediately before touching anything.
        if self.config.offline_only and mode == "hybrid":
            raise OfflineModeViolationError(
                "Offline-only mode (--offline-only) forbids hybrid/LLM review."
            )

        if retry_chunk_indices is not None and len(retry_chunk_indices) > 0 and mode == "offline":
            raise ValueError("离线模式下不支持重试大模型失败分块。")

        # Validate session, blocks, and profile upfront.
        with self.db.connect() as conn:
            session_row = _load_session_row(conn, session_id)
            blocks = _load_session_blocks(conn, session_id)
        existing_failed_raw = json.loads(session_row["failed_chunks_json"] or "[]")
        existing_failed: list[dict[str, Any]] = (
            [item for item in existing_failed_raw if isinstance(item, dict)]
            if isinstance(existing_failed_raw, list)
            else []
        )

        profile = self._profile_repo.get_profile(profile_id)
        tag_ids: list[str] = list(profile.get("tag_ids") or [])

        # In offline mode, NEVER load endpoints, SecretBox, or LlmReviewer!
        endpoint_cfg: LlmEndpointConfig | None = None
        if mode == "hybrid":
            endpoint_cfg = self._load_endpoint_config(endpoint_id)
            validate_llm_egress(endpoint_cfg.base_url, self.config)

        # Handle explicit empty retry list cleanly as a no-op.
        if retry_chunk_indices is not None and len(retry_chunk_indices) == 0:
            with self.db.connect() as conn:
                total_issues = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM review_issues WHERE session_id = ?",
                        (session_id,),
                    ).fetchone()[0]
                )
            yield {
                "type": "done",
                "session_id": session_id,
                "status": str(session_row["status"]),
                "cancelled": False,
                "total_issues": total_issues,
                "failed_chunks": _sort_failed_chunks(existing_failed),
            }
            return

        cancel_event = cancel_event or asyncio.Event()
        previous_event = self._cancel_events.get(session_id)
        if previous_event is not None and previous_event is not cancel_event:
            previous_event.set()

        status_set_reviewing = False
        try:
            self._cancel_events[session_id] = cancel_event

            with self.db.connect() as conn:
                conn.execute(
                    """
                    UPDATE review_sessions
                    SET profile_id = ?,
                        mode = ?,
                        status = 'reviewing',
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE id = ?
                    """,
                    (profile["id"], mode, session_id),
                )
            status_set_reviewing = True

            # ------------------------------------------------------------------
            # Path A: Targeted partial retry of failed LLM chunks
            # ------------------------------------------------------------------
            if retry_chunk_indices is not None:
                assert endpoint_cfg is not None
                retry_list = list(dict.fromkeys(int(idx) for idx in retry_chunk_indices))
                retry_set = set(retry_list)
                effective_summary = summary_check or (_SUMMARY_CHUNK_INDEX in retry_set)

                des_session: DesensitizeSession | None = None
                if use_desensitize:
                    des_rules = self._profile_repo.list_desensitize_rules(active_only=True)
                    des_session = Desensitizer.from_dicts(des_rules).create_session()

                confusion_hints = (
                    self._corpus_repo.list_confusion_rules(tag_ids=tag_ids, active_only=True)
                    if tag_ids
                    else []
                )
                doc_terms = await asyncio.to_thread(
                    extract_top_doc_terms, blocks, 30, 2, des_session
                )
                reviewer = self._create_llm_reviewer()

                yield {
                    "type": "progress",
                    "stage": "llm_retry",
                    "completed": 0,
                    "total": len(retry_list),
                    "percent": 0,
                    "message": f"开始重试 {len(retry_list)} 个失败分块...",
                }

                retry_l3_drafts: list[DraftIssue] = []
                succeeded_indices: set[int] = set()
                new_failed_by_idx: dict[int, dict[str, Any]] = {}
                cancelled = False

                async with contextlib.aclosing(
                    reviewer.review_chunks(
                        blocks=blocks,
                        endpoint=endpoint_cfg,
                        system_prompt=str(profile.get("llm_system_prompt") or ""),
                        checklist=list(profile.get("llm_checklist") or []),
                        confusion_hints=confusion_hints,
                        desensitize_session=des_session,
                        summary_check=effective_summary,
                        target_chunk_indices=retry_list,
                        cancel_event=cancel_event,
                        doc_terms=doc_terms,
                    )
                ) as llm_stream:
                    try:
                        async for ev in llm_stream:
                            ev_type = ev.get("type")
                            if ev_type == "issues":
                                cidx = int(ev["chunk_index"])
                                succeeded_indices.add(cidx)
                                chunk_drafts: list[DraftIssue] = list(ev.get("issues") or [])
                                retry_l3_drafts.extend(chunk_drafts)
                                yield {
                                    "type": "issues",
                                    "stage": "llm_retry",
                                    "chunk_index": cidx,
                                    "block_ids": list(ev.get("block_ids") or []),
                                    "issues": [d.model_dump() for d in chunk_drafts],
                                }
                            elif ev_type == "chunk_error":
                                cidx = int(ev["chunk_index"])
                                entry = {
                                    "chunk_index": cidx,
                                    "block_ids": list(ev.get("block_ids") or []),
                                    "error": str(ev.get("error") or ""),
                                }
                                new_failed_by_idx[cidx] = entry
                                yield {
                                    "type": "chunk_error",
                                    "stage": "llm_retry",
                                    **entry,
                                }
                            elif ev_type == "progress":
                                yield {
                                    "type": "progress",
                                    "stage": "llm_retry",
                                    "completed": int(ev.get("completed", 0)),
                                    "total": int(ev.get("total", 0)),
                                    "percent": int(ev.get("percent", 0)),
                                }
                            elif ev_type == "cancelled":
                                cancelled = True
                                yield {
                                    "type": "cancelled",
                                    "stage": "llm_retry",
                                    "completed": int(ev.get("completed", 0)),
                                    "total": int(ev.get("total", 0)),
                                    "percent": int(ev.get("percent", 0)),
                                }
                                break
                    except (asyncio.CancelledError, GeneratorExit):
                        cancel_event.set()
                        raise

                merged_failed_map: dict[int, dict[str, Any]] = {}
                for old_entry in existing_failed:
                    old_idx = int(old_entry.get("chunk_index", 0))
                    if old_idx not in succeeded_indices:
                        merged_failed_map[old_idx] = old_entry
                for failed_idx, failed_entry in new_failed_by_idx.items():
                    merged_failed_map[failed_idx] = failed_entry
                updated_failed = _sort_failed_chunks(list(merged_failed_map.values()))

                is_owner = self._cancel_events.get(session_id) is cancel_event
                if is_owner:
                    final_status = (
                        "cancelled"
                        if cancelled
                        else ("partial_failed" if updated_failed else "reviewed")
                    )
                    total_issues = self._persist_retry_results(
                        session_id=session_id,
                        blocks=blocks,
                        retry_drafts=retry_l3_drafts,
                        updated_failed_chunks=updated_failed,
                        final_status=final_status,
                    )
                else:
                    cancelled = True
                    final_status = "cancelled"
                    with self.db.connect() as conn:
                        total_issues = int(
                            conn.execute(
                                "SELECT COUNT(*) FROM review_issues WHERE session_id = ?",
                                (session_id,),
                            ).fetchone()[0]
                        )

                yield {
                    "type": "done",
                    "session_id": session_id,
                    "status": final_status,
                    "cancelled": cancelled,
                    "retried_chunks": retry_list,
                    "total_issues": total_issues,
                    "failed_chunks": updated_failed,
                }
                return

            # ------------------------------------------------------------------
            # Path B: Full Review (L1 + optional L1.5 CSC + L2 + optional L3)
            # ------------------------------------------------------------------
            yield {
                "type": "progress",
                "stage": "init",
                "completed": 0,
                "total": 100,
                "percent": 0,
                "message": "开始审校...",
            }

            l1_drafts: list[DraftIssue] = []
            csc_drafts: list[DraftIssue] = []
            l2_drafts: list[DraftIssue] = []
            l3_drafts: list[DraftIssue] = []
            failed_chunks: list[dict[str, Any]] = []
            cancelled = False

            # Layer 1: Local lexicon, pinyin/edit-distance & confusion rules
            if cancel_event.is_set():
                cancelled = True
                yield {"type": "cancelled", "stage": "lexicon", "percent": 0}
            else:
                l1_drafts = await asyncio.to_thread(
                    LexiconChecker(self.db).check, blocks, profile["id"]
                )
                if cancel_event.is_set():
                    cancelled = True
                    yield {"type": "cancelled", "stage": "lexicon", "percent": 0}
                else:
                    l1_pct = 20 if mode == "hybrid" else 50
                    yield {
                        "type": "progress",
                        "stage": "lexicon",
                        "percent": l1_pct,
                        "message": f"本地词库检出 {len(l1_drafts)} 条候选问题",
                    }
                    if l1_drafts:
                        yield {
                            "type": "issues",
                            "stage": "lexicon",
                            "issues": [d.model_dump() for d in l1_drafts],
                        }

            # Load active lexicon terms once for Layer 1.5 CSC shielding and Layer 2 HardRules
            active_terms: list[dict[str, Any]] = []
            if not cancelled and tag_ids:
                active_terms = self._corpus_repo.list_terms(
                    tag_ids=tag_ids, active_only=True
                )

            # Layer 1.5: Optional local offline ONNX MacBERT4CSC homophone checker
            pre_l2_pct = 20 if mode == "hybrid" else 50
            if (
                not cancelled
                and self._csc_checker is not None
                and self._csc_checker.is_ready()
            ):
                csc_start_pct = pre_l2_pct
                csc_end_pct = 30 if mode == "hybrid" else 70
                last_csc_pct = csc_start_pct

                if cancel_event.is_set():
                    cancelled = True
                    yield {
                        "type": "cancelled",
                        "stage": "csc",
                        "percent": csc_start_pct,
                    }
                else:
                    whitelist_terms = {
                        t["term"]
                        for t in active_terms
                        if t.get("term") and t.get("term_type") == "whitelist"
                    }
                    protected_terms = {
                        t["term"]
                        for t in active_terms
                        if t.get("term")
                        and t.get("term_type") in ("auto_mined", "manual_standard")
                    }

                    yield {
                        "type": "progress",
                        "stage": "csc",
                        "completed": 0,
                        "total": len(blocks),
                        "percent": csc_start_pct,
                        "message": "正在运行本地离线谐音模型 (MacBERT4CSC)...",
                    }

                    loop = asyncio.get_running_loop()
                    progress_queue: asyncio.Queue[tuple[int, int] | None] = asyncio.Queue()

                    def _enqueue_progress(item: tuple[int, int] | None) -> None:
                        with contextlib.suppress(RuntimeError):
                            loop.call_soon_threadsafe(progress_queue.put_nowait, item)

                    def _on_csc_progress(completed: int, total: int) -> None:
                        _enqueue_progress((completed, total))

                    def _run_csc_sync() -> list[DraftIssue]:
                        try:
                            return self._csc_checker.check(
                                blocks,
                                whitelist_terms=whitelist_terms,
                                protected_terms=protected_terms,
                                cancel_event=cancel_event,
                                on_progress=_on_csc_progress,
                            )
                        finally:
                            _enqueue_progress(None)

                    csc_task = asyncio.create_task(asyncio.to_thread(_run_csc_sync))
                    try:
                        while True:
                            item = await progress_queue.get()
                            if item is None:
                                break
                            comp, tot = item
                            ratio = (comp / tot) if tot > 0 else 1.0
                            last_csc_pct = min(
                                csc_end_pct,
                                csc_start_pct
                                + int(round((csc_end_pct - csc_start_pct) * ratio)),
                            )
                            yield {
                                "type": "progress",
                                "stage": "csc",
                                "completed": comp,
                                "total": tot,
                                "percent": last_csc_pct,
                                "message": f"本地离线谐音模型推理中 ({comp}/{tot})...",
                            }
                        csc_drafts = await csc_task
                    except (asyncio.CancelledError, GeneratorExit):
                        cancel_event.set()
                        if not csc_task.done():
                            csc_task.add_done_callback(
                                lambda t: t.exception() if not t.cancelled() else None
                            )
                        raise

                    if cancel_event.is_set():
                        cancelled = True
                        yield {
                            "type": "cancelled",
                            "stage": "csc",
                            "percent": last_csc_pct,
                        }
                    else:
                        pre_l2_pct = csc_end_pct
                        yield {
                            "type": "progress",
                            "stage": "csc",
                            "percent": csc_end_pct,
                            "message": f"离线谐音模型检出 {len(csc_drafts)} 条候选问题",
                        }
                        if csc_drafts:
                            yield {
                                "type": "issues",
                                "stage": "csc",
                                "issues": [d.model_dump() for d in csc_drafts],
                            }

            # Layer 2: Offline hard rules & structural consistency
            if not cancelled:
                if cancel_event.is_set():
                    cancelled = True
                    yield {
                        "type": "cancelled",
                        "stage": "hard_rules",
                        "percent": pre_l2_pct,
                    }
                else:
                    canonical_terms = {t["term"] for t in active_terms if t.get("term")}
                    l2_drafts = await asyncio.to_thread(
                        HardRulesChecker().check,
                        blocks,
                        profile.get("enabled_rules"),
                        canonical_terms,
                    )
                    if cancel_event.is_set():
                        cancelled = True
                        yield {
                            "type": "cancelled",
                            "stage": "hard_rules",
                            "percent": pre_l2_pct,
                        }
                    else:
                        l2_pct = 40 if mode == "hybrid" else 90
                        yield {
                            "type": "progress",
                            "stage": "hard_rules",
                            "percent": l2_pct,
                            "message": f"硬规范引擎检出 {len(l2_drafts)} 条候选问题",
                        }
                        if l2_drafts:
                            yield {
                                "type": "issues",
                                "stage": "hard_rules",
                                "issues": [d.model_dump() for d in l2_drafts],
                            }

            # Layer 3: OpenAI v1 LLM review (strictly skipped in offline mode!)
            if not cancelled and mode == "hybrid":
                assert endpoint_cfg is not None
                des_session_full: DesensitizeSession | None = None
                if use_desensitize:
                    des_rules = self._profile_repo.list_desensitize_rules(active_only=True)
                    des_session_full = Desensitizer.from_dicts(des_rules).create_session()

                confusion_hints = (
                    self._corpus_repo.list_confusion_rules(tag_ids=tag_ids, active_only=True)
                    if tag_ids
                    else []
                )
                doc_terms = await asyncio.to_thread(
                    extract_top_doc_terms, blocks, 30, 2, des_session_full
                )
                reviewer = self._create_llm_reviewer()

                async with contextlib.aclosing(
                    reviewer.review_chunks(
                        blocks=blocks,
                        endpoint=endpoint_cfg,
                        system_prompt=str(profile.get("llm_system_prompt") or ""),
                        checklist=list(profile.get("llm_checklist") or []),
                        confusion_hints=confusion_hints,
                        desensitize_session=des_session_full,
                        summary_check=summary_check,
                        target_chunk_indices=None,
                        cancel_event=cancel_event,
                        doc_terms=doc_terms,
                    )
                ) as llm_stream:
                    try:
                        async for ev in llm_stream:
                            ev_type = ev.get("type")
                            if ev_type == "issues":
                                chunk_drafts = list(ev.get("issues") or [])
                                l3_drafts.extend(chunk_drafts)
                                yield {
                                    "type": "issues",
                                    "stage": "llm",
                                    "chunk_index": int(ev["chunk_index"]),
                                    "block_ids": list(ev.get("block_ids") or []),
                                    "issues": [d.model_dump() for d in chunk_drafts],
                                }
                            elif ev_type == "chunk_error":
                                entry = {
                                    "chunk_index": int(ev["chunk_index"]),
                                    "block_ids": list(ev.get("block_ids") or []),
                                    "error": str(ev.get("error") or ""),
                                }
                                failed_chunks.append(entry)
                                yield {
                                    "type": "chunk_error",
                                    "stage": "llm",
                                    **entry,
                                }
                            elif ev_type == "progress":
                                llm_pct = int(ev.get("percent", 0))
                                scaled_pct = 40 + int(round(llm_pct * 0.55))
                                yield {
                                    "type": "progress",
                                    "stage": "llm",
                                    "completed": int(ev.get("completed", 0)),
                                    "total": int(ev.get("total", 0)),
                                    "percent": min(95, scaled_pct),
                                }
                            elif ev_type == "cancelled":
                                cancelled = True
                                llm_pct = int(ev.get("percent", 0))
                                scaled_pct = 40 + int(round(llm_pct * 0.55))
                                yield {
                                    "type": "cancelled",
                                    "stage": "llm",
                                    "completed": int(ev.get("completed", 0)),
                                    "total": int(ev.get("total", 0)),
                                    "percent": min(95, scaled_pct),
                                }
                                break
                    except (asyncio.CancelledError, GeneratorExit):
                        cancel_event.set()
                        raise

            merged_drafts = merge_issues(l1_drafts + csc_drafts + l2_drafts + l3_drafts)
            sorted_failed = _sort_failed_chunks(failed_chunks)
            is_owner = self._cancel_events.get(session_id) is cancel_event
            if is_owner:
                final_status = (
                    "cancelled"
                    if cancelled
                    else ("partial_failed" if sorted_failed else "reviewed")
                )
                inserted = self._persist_full_review_results(
                    session_id=session_id,
                    blocks=blocks,
                    merged_drafts=merged_drafts,
                    failed_chunks=sorted_failed,
                    final_status=final_status,
                )
            else:
                cancelled = True
                final_status = "cancelled"
                inserted = []

            with self.db.connect() as conn:
                total_count = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM review_issues WHERE session_id = ?",
                        (session_id,),
                    ).fetchone()[0]
                )

            if not cancelled:
                yield {
                    "type": "progress",
                    "stage": "complete",
                    "percent": 100,
                    "message": f"审校完成，共 {total_count} 条问题",
                }

            yield {
                "type": "done",
                "session_id": session_id,
                "status": final_status,
                "cancelled": cancelled,
                "total_issues": total_count,
                "new_issues": len(inserted),
                "failed_chunks": sorted_failed,
            }
        except (asyncio.CancelledError, GeneratorExit):
            cancel_event.set()
            if status_set_reviewing and self._cancel_events.get(session_id) is cancel_event:
                with self.db.connect() as conn:
                    conn.execute(
                        """
                        UPDATE review_sessions
                        SET status = 'cancelled',
                            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                        WHERE id = ? AND status = 'reviewing'
                        """,
                        (session_id,),
                    )
            raise
        except Exception:
            if status_set_reviewing and self._cancel_events.get(session_id) is cancel_event:
                with self.db.connect() as conn:
                    conn.execute(
                        """
                        UPDATE review_sessions
                        SET status = 'failed',
                            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                        WHERE id = ? AND status = 'reviewing'
                        """,
                        (session_id,),
                    )
            raise
        finally:
            if self._cancel_events.get(session_id) is cancel_event:
                del self._cancel_events[session_id]
