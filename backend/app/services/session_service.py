from __future__ import annotations

import asyncio
import hashlib
import json
import os
import posixpath
import sqlite3
import tempfile
import uuid
import zipfile
import zlib
from pathlib import Path
from typing import Any, Literal

from app.config import RuntimeConfig, _validate_path_segment
from app.corpus.repository import CorpusRepository, ProfileRepository
from app.db.database import Database
from app.documents.docx_parser import guess_media_content_type
from app.documents.docx_preview_prep import build_preview_docx
from app.documents.docx_writer import (
    export_commented_edited_docx,
    export_commented_original_docx,
    export_modified_docx,
)
from app.documents.libreoffice_converter import (
    LibreOfficeConverter,
    LibreOfficeUnavailableError,
)
from app.documents.summary_exporter import (
    export_modified_plain_text,
    export_summary_markdown,
    export_summary_xlsx,
)
from app.documents.text_pdf_parser import UnsupportedFormatError, parse_document
from app.engine.csc_checker import CscChecker
from app.engine.hard_rules import HardRulesChecker
from app.engine.lexicon_checker import LexiconChecker
from app.engine.merger import merge_issues
from app.models.schemas import (
    DocumentBlock,
    DraftIssue,
    EditOperation,
    ProtectedSpan,
    ReviewIssue,
)
from app.services.offsets import (
    BlockReadOnlyError,
    apply_block_edit,
    plan_manual_edits,
    redo_edit,
    undo_edit,
)

ExportMode = Literal[
    "modified_docx",
    "commented_edited_docx",
    "commented_original_docx",
    "modified_text",
    "summary_xlsx",
    "summary_md",
]

DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PDF_MEDIA_TYPE = "application/pdf"
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MD_MEDIA_TYPE = "text/markdown; charset=utf-8"
TXT_MEDIA_TYPE = "text/plain; charset=utf-8"

_BATCH_ACCEPTABLE_SOURCES: frozenset[str] = frozenset({"lexicon", "hard_rule", "hybrid"})
_BATCH_EXCLUDED_CATEGORIES: frozenset[str] = frozenset({"confused_concept"})
_BATCH_EXCLUDED_RULE_CODES: frozenset[str] = frozenset(
    {
        "lexicon_indoc_homophone",
        "lexicon_indoc_fuzzy_pinyin",
        "lexicon_fuzzy_pinyin",
        "lexicon_edit_distance",
        "offline_csc_homophone",
    }
)
_BATCH_REAL_WORD_MIN_CONFIDENCE: float = 0.90
_MAX_PREVIEW_CACHE_FILES = 8


def is_issue_batch_acceptable(
    issue: ReviewIssue,
    block: DocumentBlock | None,
    min_confidence: float = 0.85,
) -> bool:
    """Return True if ``issue`` satisfies the batch-accept safety contract.

    Mirrors frontend ``isIssueBatchAcceptable`` 1:1 across ``status``, ``is_paragraph_level``,
    ``suggested_text``, ``block.editable``, ``source``, ``category``, ``rule_code``,
    ``confidence``, dual-evidence ``lexicon_real_word_homophone >= 0.90``, and protected spans.
    """
    if issue.status != "pending":
        return False
    if issue.is_paragraph_level:
        return False
    if not issue.suggested_text or issue.original_text == issue.suggested_text:
        return False
    if block is None or not block.editable:
        return False
    if issue.source not in _BATCH_ACCEPTABLE_SOURCES:
        return False
    if issue.category in _BATCH_EXCLUDED_CATEGORIES:
        return False

    rule_code = (issue.rule_code or "").strip()
    if rule_code in _BATCH_EXCLUDED_RULE_CODES:
        return False
    raw_codes = [c.strip() for c in rule_code.split(",") if c.strip()]
    if (
        raw_codes
        and issue.source != "hybrid"
        and all(c in _BATCH_EXCLUDED_RULE_CODES for c in raw_codes)
    ):
        return False

    if issue.confidence < min_confidence:
        return False
    if (
        rule_code == "lexicon_real_word_homophone"
        and issue.confidence < max(min_confidence, _BATCH_REAL_WORD_MIN_CONFIDENCE)
    ):
        return False

    for ps in block.protected_spans:
        if ps.start < ps.end and issue.start_offset < ps.end and issue.end_offset > ps.start:
            return False

    return True


class UploadTooLargeError(ValueError):
    """Raised when an uploaded file exceeds ``RuntimeConfig.max_upload_bytes``."""


class SessionNotFoundError(LookupError):
    """Raised when a requested review session does not exist."""


class IssueNotFoundError(LookupError):
    """Raised when a requested review issue does not exist in the session."""


class BlockNotFoundError(LookupError):
    """Raised when a requested document block does not exist in the session."""


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _row_to_block(row: sqlite3.Row) -> DocumentBlock:
    raw_spans = json.loads(row["protected_spans_json"] or "[]")
    spans = [ProtectedSpan.model_validate(item) for item in raw_spans]
    source_meta = json.loads(row["source_meta_json"] or "{}")
    if not isinstance(source_meta, dict):
        source_meta = {}
    return DocumentBlock(
        block_id=row["block_id"],
        block_type=row["block_type"],
        order_index=int(row["order_index"]),
        heading_level=row["heading_level"],
        auto_number_prefix=row["auto_number_prefix"],
        original_text=row["original_text"],
        text=row["text"],
        editable=bool(row["editable"]),
        protected_spans=spans,
        source_meta=source_meta,
        page_number=row["page_number"],
    )


def _row_to_issue(row: sqlite3.Row) -> ReviewIssue:
    return ReviewIssue(
        issue_id=row["issue_id"],
        session_id=row["session_id"],
        block_id=row["block_id"],
        start_offset=int(row["start_offset"]),
        end_offset=int(row["end_offset"]),
        orig_start_offset=(
            int(row["orig_start_offset"]) if row["orig_start_offset"] is not None else None
        ),
        orig_end_offset=(
            int(row["orig_end_offset"]) if row["orig_end_offset"] is not None else None
        ),
        original_text=row["original_text"],
        suggested_text=row["suggested_text"],
        category=row["category"],
        severity=row["severity"],
        source=row["source"],
        reason=row["reason"],
        status=row["status"],
        is_paragraph_level=bool(row["is_paragraph_level"]),
        confidence=float(row["confidence"]),
        rule_code=row["rule_code"],
    )


def _row_to_edit_op(row: sqlite3.Row) -> EditOperation:
    before_spans = [
        ProtectedSpan.model_validate(item)
        for item in json.loads(row["before_protected_spans_json"] or "[]")
    ]
    after_spans = [
        ProtectedSpan.model_validate(item)
        for item in json.loads(row["after_protected_spans_json"] or "[]")
    ]
    snaps_before = json.loads(row["issue_snapshots_before_json"] or "[]")
    snaps_after = json.loads(row["issue_snapshots_after_json"] or "[]")
    return EditOperation(
        op_id=row["op_id"],
        session_id=row["session_id"],
        block_id=row["block_id"],
        before_text=row["before_text"],
        after_text=row["after_text"],
        edit_start=int(row["edit_start"]),
        edit_end=int(row["edit_end"]),
        new_text=row["new_text"],
        before_protected_spans=before_spans,
        after_protected_spans=after_spans,
        issue_snapshots_before=snaps_before if isinstance(snaps_before, list) else [],
        issue_snapshots_after=snaps_after if isinstance(snaps_after, list) else [],
        trigger_issue_id=row["trigger_issue_id"],
        created_at=row["created_at"],
    )


def _insert_edit_op(conn: sqlite3.Connection, session_id: str, seq_no: int, op: EditOperation) -> None:
    conn.execute(
        """
        INSERT INTO review_edits (
            op_id, session_id, seq_no, block_id,
            before_text, after_text, edit_start, edit_end, new_text,
            before_protected_spans_json, after_protected_spans_json,
            issue_snapshots_before_json, issue_snapshots_after_json,
            trigger_issue_id
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            op.op_id,
            session_id,
            seq_no,
            op.block_id,
            op.before_text,
            op.after_text,
            op.edit_start,
            op.edit_end,
            op.new_text,
            json.dumps([ps.model_dump() for ps in op.before_protected_spans], ensure_ascii=False),
            json.dumps([ps.model_dump() for ps in op.after_protected_spans], ensure_ascii=False),
            json.dumps(op.issue_snapshots_before, ensure_ascii=False),
            json.dumps(op.issue_snapshots_after, ensure_ascii=False),
            op.trigger_issue_id,
        ),
    )


def _persist_block_state(conn: sqlite3.Connection, session_id: str, block: DocumentBlock) -> None:
    conn.execute(
        """
        UPDATE review_blocks
        SET text = ?,
            protected_spans_json = ?
        WHERE session_id = ? AND block_id = ?
        """,
        (
            block.text,
            json.dumps([ps.model_dump() for ps in block.protected_spans], ensure_ascii=False),
            session_id,
            block.block_id,
        ),
    )


def _persist_issue_live_updates(
    conn: sqlite3.Connection,
    session_id: str,
    issues: list[ReviewIssue],
    affected_ids: set[str],
) -> None:
    """Persist ONLY live coordinates and status — NEVER mutate orig_start_offset/orig_end_offset."""
    if not affected_ids:
        return
    rows = [
        (iss.start_offset, iss.end_offset, iss.status, session_id, iss.issue_id)
        for iss in issues
        if iss.issue_id in affected_ids
    ]
    if rows:
        conn.executemany(
            """
            UPDATE review_issues
            SET start_offset = ?,
                end_offset = ?,
                status = ?,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE session_id = ? AND issue_id = ?
            """,
            rows,
        )


def _load_session_row(conn: sqlite3.Connection, session_id: str) -> sqlite3.Row:
    row = conn.execute(
        """
        SELECT id, title, filename, file_format, source_path, profile_id, mode,
               status, has_tracked_changes, warnings_json, tables_json,
               edit_cursor, failed_chunks_json, created_at, updated_at
        FROM review_sessions
        WHERE id = ?
        """,
        (session_id,),
    ).fetchone()
    if row is None:
        raise SessionNotFoundError(f"Review session not found: {session_id}")
    return row


def _load_session_blocks(conn: sqlite3.Connection, session_id: str) -> list[DocumentBlock]:
    rows = conn.execute(
        """
        SELECT block_id, block_type, order_index, heading_level, auto_number_prefix,
               original_text, text, editable, protected_spans_json, source_meta_json, page_number
        FROM review_blocks
        WHERE session_id = ?
        ORDER BY order_index ASC
        """,
        (session_id,),
    ).fetchall()
    return [_row_to_block(r) for r in rows]


def _load_block(conn: sqlite3.Connection, session_id: str, block_id: str) -> DocumentBlock:
    row = conn.execute(
        """
        SELECT block_id, block_type, order_index, heading_level, auto_number_prefix,
               original_text, text, editable, protected_spans_json, source_meta_json, page_number
        FROM review_blocks
        WHERE session_id = ? AND block_id = ?
        """,
        (session_id, block_id),
    ).fetchone()
    if row is None:
        raise BlockNotFoundError(f"Block {block_id!r} not found in session {session_id!r}")
    return _row_to_block(row)


def _load_block_issues(
    conn: sqlite3.Connection, session_id: str, block_id: str
) -> list[ReviewIssue]:
    rows = conn.execute(
        """
        SELECT issue_id, session_id, block_id, start_offset, end_offset,
               orig_start_offset, orig_end_offset, original_text, suggested_text,
               category, severity, source, reason, status, is_paragraph_level,
               confidence, rule_code
        FROM review_issues
        WHERE session_id = ? AND block_id = ?
        ORDER BY start_offset ASC, end_offset ASC, is_paragraph_level ASC, issue_id ASC
        """,
        (session_id, block_id),
    ).fetchall()
    return [_row_to_issue(r) for r in rows]


def _load_session_issues_ordered(
    conn: sqlite3.Connection, session_id: str
) -> list[ReviewIssue]:
    rows = conn.execute(
        """
        SELECT i.issue_id, i.session_id, i.block_id, i.start_offset, i.end_offset,
               i.orig_start_offset, i.orig_end_offset, i.original_text, i.suggested_text,
               i.category, i.severity, i.source, i.reason, i.status, i.is_paragraph_level,
               i.confidence, i.rule_code
        FROM review_issues i
        JOIN review_blocks b
          ON b.session_id = i.session_id AND b.block_id = i.block_id
        WHERE i.session_id = ?
        ORDER BY b.order_index ASC, i.start_offset ASC, i.end_offset ASC,
                 i.is_paragraph_level ASC, i.issue_id ASC
        """,
        (session_id,),
    ).fetchall()
    return [_row_to_issue(r) for r in rows]


def _max_edit_seq(conn: sqlite3.Connection, session_id: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(seq_no), 0) FROM review_edits WHERE session_id = ?",
        (session_id,),
    ).fetchone()
    return int(row[0]) if row is not None else 0


def _resolve_feedback_tag_in_conn(
    conn: sqlite3.Connection,
    profile_id: str | None,
    target_tag_id: str | None,
) -> str:
    if target_tag_id is not None and target_tag_id.strip():
        chosen = target_tag_id.strip()
        exists = conn.execute("SELECT 1 FROM lexicon_tags WHERE id = ?", (chosen,)).fetchone()
        if exists is None:
            raise ValueError(f"Unknown lexicon tag: {chosen}")
        return chosen

    if profile_id:
        row = conn.execute(
            """
            SELECT tag_id
            FROM profile_lexicon_tags
            WHERE profile_id = ? AND is_primary_write_target = 1
            LIMIT 1
            """,
            (profile_id,),
        ).fetchone()
        if row is not None and row["tag_id"]:
            return str(row["tag_id"])

    return "global"


def _cleanup_upload_file(upload_path: Path) -> None:
    try:
        if upload_path.exists():
            upload_path.unlink()
        parent = upload_path.parent
        if parent.exists() and not any(parent.iterdir()):
            parent.rmdir()
    except OSError:
        pass


def _draft_to_review_issue(
    session_id: str,
    draft: DraftIssue,
    block: DocumentBlock,
) -> ReviewIssue:
    unmodified = block.text == block.original_text
    return ReviewIssue(
        issue_id=_new_id("iss"),
        session_id=session_id,
        block_id=draft.block_id,
        start_offset=draft.start_offset,
        end_offset=draft.end_offset,
        orig_start_offset=draft.start_offset if unmodified else None,
        orig_end_offset=draft.end_offset if unmodified else None,
        original_text=draft.original_text,
        suggested_text=draft.suggested_text,
        category=draft.category,
        severity=draft.severity,
        source=draft.source,
        reason=draft.reason,
        status="pending",
        is_paragraph_level=draft.is_paragraph_level,
        confidence=draft.confidence,
        rule_code=draft.rule_code,
    )


def _load_head_edit_op_id(
    conn: sqlite3.Connection,
    session_id: str,
    edit_cursor: int,
) -> str:
    if edit_cursor <= 0:
        return "root"
    row = conn.execute(
        "SELECT op_id FROM review_edits WHERE session_id = ? AND seq_no = ?",
        (session_id, edit_cursor),
    ).fetchone()
    if row is not None and row["op_id"]:
        return str(row["op_id"])
    return f"seq{edit_cursor}"


def _preview_state_hash(
    edit_cursor: int,
    head_op_id: str,
    blocks: list[DocumentBlock],
    *,
    extra: str = "",
) -> str:
    h = hashlib.sha256()
    h.update(f"c={edit_cursor}\x00op={head_op_id}\x00x={extra}\x00".encode())
    for blk in blocks:
        h.update(blk.block_id.encode())
        h.update(b"\x1f")
        h.update(blk.text.encode())
        h.update(b"\x1e")
    return h.hexdigest()[:16]


def _prune_preview_cache(
    cache_dir: Path,
    suffix: str,
    keep_path: Path,
    max_files: int = _MAX_PREVIEW_CACHE_FILES,
) -> None:
    try:
        candidates = [
            p
            for p in cache_dir.glob(f"*{suffix}")
            if p.is_file() and p != keep_path
        ]
        if len(candidates) + 1 <= max_files:
            return
        candidates.sort(key=lambda p: p.stat().st_mtime_ns, reverse=True)
        for stale in candidates[max_files - 1 :]:
            try:
                stale.unlink()
            except OSError:
                pass
    except OSError:
        pass


class SessionService:
    """Lifecycle, persistence, block editing, Undo/Redo, feedback, and export service."""

    def __init__(
        self,
        db: Database,
        config: RuntimeConfig,
        libreoffice_converter: LibreOfficeConverter | None = None,
        csc_checker: CscChecker | None = None,
    ) -> None:
        self.db = db
        self.config = config
        self.libreoffice_converter = libreoffice_converter
        self.csc_checker = csc_checker
        self._corpus_repo = CorpusRepository(db)
        self._profile_repo = ProfileRepository(db)

    # ------------------------------------------------------------------
    # Upload & Session Queries
    # ------------------------------------------------------------------
    def create_session_from_upload(
        self,
        file_bytes: bytes,
        filename: str,
        profile_id: str = "default",
    ) -> dict[str, Any]:
        if len(file_bytes) > self.config.max_upload_bytes:
            raise UploadTooLargeError(
                f"Uploaded file size ({len(file_bytes)} bytes) exceeds limit "
                f"({self.config.max_upload_bytes} bytes)."
            )

        session_id = _new_id("sess")
        # Validate filename & session_id strictly before touching disk.
        upload_path = self.config.safe_upload_path(session_id, filename)

        # Verify profile exists before creating files on disk.
        with self.db.connect() as conn:
            prof_row = conn.execute(
                "SELECT id FROM review_profiles WHERE id = ?",
                (profile_id,),
            ).fetchone()
            if prof_row is None:
                raise ValueError(f"Unknown review profile: {profile_id}")

        self.config.ensure_dirs()
        upload_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            upload_path.write_bytes(file_bytes)
            parsed = parse_document(upload_path)
        except Exception:
            _cleanup_upload_file(upload_path)
            raise

        title = Path(filename).stem.strip() or filename
        warnings_json = json.dumps(parsed.warnings, ensure_ascii=False)
        tables_json = json.dumps(
            [tbl.model_dump() for tbl in parsed.tables],
            ensure_ascii=False,
        )

        try:
            with self.db.connect() as conn:
                conn.execute(
                    """
                    INSERT INTO review_sessions (
                        id, title, filename, file_format, source_path, profile_id,
                        mode, status, has_tracked_changes, warnings_json, tables_json,
                        edit_cursor, failed_chunks_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, 'offline', 'uploaded', ?, ?, ?, 0, '[]')
                    """,
                    (
                        session_id,
                        title,
                        filename,
                        parsed.file_format,
                        str(upload_path),
                        profile_id,
                        1 if parsed.has_tracked_changes else 0,
                        warnings_json,
                        tables_json,
                    ),
                )
                conn.executemany(
                    """
                    INSERT INTO review_blocks (
                        session_id, block_id, block_type, order_index, heading_level,
                        auto_number_prefix, original_text, text, editable,
                        protected_spans_json, source_meta_json, page_number
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            session_id,
                            blk.block_id,
                            blk.block_type,
                            blk.order_index,
                            blk.heading_level,
                            blk.auto_number_prefix,
                            blk.original_text,
                            blk.text,
                            1 if blk.editable else 0,
                            json.dumps(
                                [ps.model_dump() for ps in blk.protected_spans],
                                ensure_ascii=False,
                            ),
                            json.dumps(blk.source_meta, ensure_ascii=False),
                            blk.page_number,
                        )
                        for blk in parsed.blocks
                    ],
                )
                row = conn.execute(
                    "SELECT created_at, updated_at FROM review_sessions WHERE id = ?",
                    (session_id,),
                ).fetchone()
                assert row is not None
                created_at = row["created_at"]
                updated_at = row["updated_at"]
        except Exception:
            _cleanup_upload_file(upload_path)
            raise

        return {
            "id": session_id,
            "title": title,
            "filename": filename,
            "file_format": parsed.file_format,
            "profile_id": profile_id,
            "mode": "offline",
            "status": "uploaded",
            "has_tracked_changes": parsed.has_tracked_changes,
            "warnings": list(parsed.warnings),
            "block_count": len(parsed.blocks),
            "char_count": parsed.char_count,
            "created_at": created_at,
            "updated_at": updated_at,
        }

    def list_sessions(self) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    s.id,
                    s.title,
                    s.filename,
                    s.file_format,
                    s.profile_id,
                    s.mode,
                    s.status,
                    s.has_tracked_changes,
                    s.warnings_json,
                    s.created_at,
                    s.updated_at,
                    (SELECT COUNT(*) FROM review_blocks b WHERE b.session_id = s.id) AS block_count,
                    (SELECT COUNT(*) FROM review_issues i WHERE i.session_id = s.id) AS issue_count,
                    (SELECT COUNT(*) FROM review_issues i
                      WHERE i.session_id = s.id AND i.status = 'pending') AS pending_issue_count
                FROM review_sessions s
                ORDER BY s.updated_at DESC, s.created_at DESC, s.id DESC
                """
            ).fetchall()
            result: list[dict[str, Any]] = []
            for row in rows:
                warnings = json.loads(row["warnings_json"] or "[]")
                result.append(
                    {
                        "id": row["id"],
                        "title": row["title"],
                        "filename": row["filename"],
                        "file_format": row["file_format"],
                        "profile_id": row["profile_id"],
                        "mode": row["mode"],
                        "status": row["status"],
                        "has_tracked_changes": bool(row["has_tracked_changes"]),
                        "warnings": warnings if isinstance(warnings, list) else [],
                        "block_count": int(row["block_count"]),
                        "issue_count": int(row["issue_count"]),
                        "pending_issue_count": int(row["pending_issue_count"]),
                        "created_at": row["created_at"],
                        "updated_at": row["updated_at"],
                    }
                )
            return result

    def get_session_detail(self, session_id: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = _load_session_row(conn, session_id)
            blocks = _load_session_blocks(conn, session_id)
            issues = _load_session_issues_ordered(conn, session_id)
            edit_cursor = int(row["edit_cursor"])
            max_seq = _max_edit_seq(conn, session_id)

        warnings = json.loads(row["warnings_json"] or "[]")
        tables = json.loads(row["tables_json"] or "[]")
        failed_chunks = json.loads(row["failed_chunks_json"] or "[]")
        return {
            "id": row["id"],
            "title": row["title"],
            "filename": row["filename"],
            "file_format": row["file_format"],
            "profile_id": row["profile_id"],
            "mode": row["mode"],
            "status": row["status"],
            "has_tracked_changes": bool(row["has_tracked_changes"]),
            "warnings": warnings if isinstance(warnings, list) else [],
            "tables": tables if isinstance(tables, list) else [],
            "blocks": [b.model_dump() for b in blocks],
            "issues": [i.model_dump() for i in issues],
            "can_undo": edit_cursor > 0,
            "can_redo": edit_cursor < max_seq,
            "edit_cursor": edit_cursor,
            "failed_chunks": failed_chunks if isinstance(failed_chunks, list) else [],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    # ------------------------------------------------------------------
    # Issue Actions & Feedback Loop
    # ------------------------------------------------------------------
    def accept_issue(
        self,
        session_id: str,
        issue_id: str,
        remember_rule: bool = False,
        target_tag_id: str | None = None,
    ) -> dict[str, Any]:
        with self.db.connect() as conn:
            session_row = _load_session_row(conn, session_id)
            effective_tag_id = _resolve_feedback_tag_in_conn(
                conn, session_row["profile_id"], target_tag_id
            )
            issue_row = conn.execute(
                """
                SELECT issue_id, session_id, block_id, start_offset, end_offset,
                       orig_start_offset, orig_end_offset, original_text, suggested_text,
                       category, severity, source, reason, status, is_paragraph_level,
                       confidence, rule_code
                FROM review_issues
                WHERE session_id = ? AND issue_id = ?
                """,
                (session_id, issue_id),
            ).fetchone()
            if issue_row is None:
                raise IssueNotFoundError(
                    f"Issue {issue_id!r} not found in session {session_id!r}"
                )
            issue = _row_to_issue(issue_row)

            if issue.status != "pending":
                raise ValueError(
                    f"Issue {issue_id!r} cannot be accepted because status is {issue.status!r}."
                )
            if issue.is_paragraph_level:
                raise ValueError(
                    "Paragraph-level advisory issues cannot be automatically replaced."
                )
            if not issue.suggested_text:
                raise ValueError(
                    f"Issue {issue_id!r} has an empty suggested_text and cannot be auto-replaced."
                )

            block = _load_block(conn, session_id, issue.block_id)
            if (
                issue.start_offset < 0
                or issue.end_offset < issue.start_offset
                or issue.end_offset > len(block.text)
                or block.text[issue.start_offset : issue.end_offset] != issue.original_text
            ):
                raise ValueError(
                    f"Issue {issue_id!r} offset [{issue.start_offset}, {issue.end_offset}) "
                    f"does not match current block text (expected {issue.original_text!r})."
                )
            block_issues = _load_block_issues(conn, session_id, issue.block_id)

            updated_block, updated_issues, edit_op = apply_block_edit(
                block,
                block_issues,
                issue.start_offset,
                issue.end_offset,
                issue.suggested_text,
                trigger_issue_id=issue.issue_id,
            )
            edit_op.session_id = session_id

            edit_cursor = int(session_row["edit_cursor"])
            conn.execute(
                "DELETE FROM review_edits WHERE session_id = ? AND seq_no > ?",
                (session_id, edit_cursor),
            )
            next_seq = edit_cursor + 1
            _insert_edit_op(conn, session_id, next_seq, edit_op)
            _persist_block_state(conn, session_id, updated_block)

            affected_ids = {
                str(snap["issue_id"]) for snap in edit_op.issue_snapshots_after
            }
            _persist_issue_live_updates(conn, session_id, updated_issues, affected_ids)

            conn.execute(
                """
                UPDATE review_sessions
                SET edit_cursor = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (next_seq, session_id),
            )

        feedback: dict[str, Any] | None = None
        if issue.original_text.strip():
            feedback = self._corpus_repo.record_feedback(
                session_id=session_id,
                issue_id=issue_id,
                action="accepted",
                wrong_text=issue.original_text,
                canonical_text=issue.suggested_text,
                tag_id=effective_tag_id,
                promote_to_rule=remember_rule,
            )

        updated_trigger = next(
            i for i in updated_issues if i.issue_id == issue_id
        )
        return {
            "session_id": session_id,
            "issue": updated_trigger.model_dump(),
            "block": updated_block.model_dump(),
            "block_issues": [i.model_dump() for i in updated_issues],
            "edit_op": edit_op.model_dump(),
            "edit_cursor": next_seq,
            "can_undo": next_seq > 0,
            "can_redo": False,
            "feedback": feedback,
        }

    def ignore_issue(self, session_id: str, issue_id: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            session_row = _load_session_row(conn, session_id)
            effective_tag_id = _resolve_feedback_tag_in_conn(
                conn, session_row["profile_id"], None
            )
            issue_row = conn.execute(
                """
                SELECT issue_id, session_id, block_id, start_offset, end_offset,
                       orig_start_offset, orig_end_offset, original_text, suggested_text,
                       category, severity, source, reason, status, is_paragraph_level,
                       confidence, rule_code
                FROM review_issues
                WHERE session_id = ? AND issue_id = ?
                """,
                (session_id, issue_id),
            ).fetchone()
            if issue_row is None:
                raise IssueNotFoundError(
                    f"Issue {issue_id!r} not found in session {session_id!r}"
                )
            issue = _row_to_issue(issue_row)
            if issue.status != "pending":
                raise ValueError(
                    f"Issue {issue_id!r} cannot be ignored because status is {issue.status!r}."
                )

            conn.execute(
                """
                UPDATE review_issues
                SET status = 'ignored',
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE session_id = ? AND issue_id = ?
                """,
                (session_id, issue_id),
            )
            conn.execute(
                """
                UPDATE review_sessions
                SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (session_id,),
            )

        issue.status = "ignored"
        feedback: dict[str, Any] | None = None
        if issue.original_text.strip():
            feedback = self._corpus_repo.record_feedback(
                session_id=session_id,
                issue_id=issue_id,
                action="ignored",
                wrong_text=issue.original_text,
                canonical_text=issue.suggested_text or None,
                tag_id=effective_tag_id,
                promote_to_rule=False,
            )

        return {
            "session_id": session_id,
            "issue": issue.model_dump(),
            "feedback": feedback,
        }

    def whitelist_issue(
        self,
        session_id: str,
        issue_id: str,
        target_tag_id: str | None = None,
    ) -> dict[str, Any]:
        with self.db.connect() as conn:
            session_row = _load_session_row(conn, session_id)
            effective_tag_id = _resolve_feedback_tag_in_conn(
                conn, session_row["profile_id"], target_tag_id
            )
            issue_row = conn.execute(
                """
                SELECT issue_id, session_id, block_id, start_offset, end_offset,
                       orig_start_offset, orig_end_offset, original_text, suggested_text,
                       category, severity, source, reason, status, is_paragraph_level,
                       confidence, rule_code
                FROM review_issues
                WHERE session_id = ? AND issue_id = ?
                """,
                (session_id, issue_id),
            ).fetchone()
            if issue_row is None:
                raise IssueNotFoundError(
                    f"Issue {issue_id!r} not found in session {session_id!r}"
                )
            issue = _row_to_issue(issue_row)
            if issue.status != "pending":
                raise ValueError(
                    f"Issue {issue_id!r} cannot be whitelisted because status is {issue.status!r}."
                )

        cleaned_term = issue.original_text.strip()
        if not cleaned_term:
            raise ValueError("Cannot whitelist an issue with empty original_text.")

        feedback = self._corpus_repo.record_feedback(
            session_id=session_id,
            issue_id=issue_id,
            action="whitelisted",
            wrong_text=cleaned_term,
            canonical_text=None,
            tag_id=effective_tag_id,
            promote_to_rule=False,
        )

        with self.db.connect() as conn:
            sibling_rows = conn.execute(
                """
                SELECT issue_id
                FROM review_issues
                WHERE session_id = ?
                  AND status = 'pending'
                  AND (
                      issue_id = ?
                      OR original_text = ?
                      OR TRIM(original_text) = ?
                  )
                """,
                (session_id, issue_id, issue.original_text, cleaned_term),
            ).fetchall()
            ignored_ids = [str(r["issue_id"]) for r in sibling_rows]
            if ignored_ids:
                placeholders = ",".join("?" for _ in ignored_ids)
                conn.execute(
                    f"""
                    UPDATE review_issues
                    SET status = 'ignored',
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE session_id = ? AND issue_id IN ({placeholders})
                    """,
                    [session_id, *ignored_ids],
                )
            conn.execute(
                """
                UPDATE review_sessions
                SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (session_id,),
            )

        issue.status = "ignored"
        return {
            "session_id": session_id,
            "issue": issue.model_dump(),
            "ignored_issue_ids": ignored_ids,
            "feedback": feedback,
        }

    def batch_accept_high_confidence(
        self,
        session_id: str,
        min_confidence: float = 0.85,
    ) -> dict[str, Any]:
        accepted_feedback_items: list[tuple[str, str, str]] = []
        accepted_issue_ids: list[str] = []
        skipped_issue_ids: list[str] = []

        with self.db.connect() as conn:
            session_row = _load_session_row(conn, session_id)
            effective_tag_id = _resolve_feedback_tag_in_conn(
                conn, session_row["profile_id"], None
            )
            blocks = _load_session_blocks(conn, session_id)
            all_issues = _load_session_issues_ordered(conn, session_id)

            issues_by_block: dict[str, list[ReviewIssue]] = {}
            for iss in all_issues:
                issues_by_block.setdefault(iss.block_id, []).append(iss)

            edit_cursor = int(session_row["edit_cursor"])
            redo_truncated = False

            for blk in blocks:
                blk_issues = issues_by_block.get(blk.block_id, [])
                if not blk_issues:
                    continue

                candidates: list[ReviewIssue] = []
                for iss in blk_issues:
                    if iss.status != "pending":
                        continue
                    if (
                        not is_issue_batch_acceptable(iss, blk, min_confidence=min_confidence)
                        or iss.start_offset < 0
                        or iss.end_offset <= iss.start_offset
                        or iss.end_offset > len(blk.text)
                        or blk.text[iss.start_offset : iss.end_offset] != iss.original_text
                    ):
                        skipped_issue_ids.append(iss.issue_id)
                        continue
                    candidates.append(iss)

                if not candidates:
                    continue

                # Select a deterministic non-overlapping subset preferring higher confidence.
                candidates.sort(
                    key=lambda item: (
                        -item.confidence,
                        -(item.end_offset - item.start_offset),
                        item.start_offset,
                        item.issue_id,
                    )
                )
                selected: list[ReviewIssue] = []
                claimed_spans: list[tuple[int, int]] = []
                for cand in candidates:
                    if any(
                        cand.start_offset < c_end and c_start < cand.end_offset
                        for c_start, c_end in claimed_spans
                    ):
                        skipped_issue_ids.append(cand.issue_id)
                        continue
                    selected.append(cand)
                    claimed_spans.append((cand.start_offset, cand.end_offset))

                # Apply in reverse offset order so earlier spans stay untouched while every
                # individual edit produces a full Undo/Redo-able EditOperation.
                selected.sort(
                    key=lambda item: (item.start_offset, item.end_offset),
                    reverse=True,
                )

                cur_block = blk
                cur_issues = blk_issues
                for cand in selected:
                    live_cand = next(
                        (i for i in cur_issues if i.issue_id == cand.issue_id), None
                    )
                    if live_cand is None or live_cand.status != "pending":
                        skipped_issue_ids.append(cand.issue_id)
                        continue
                    try:
                        next_block, next_issues, edit_op = apply_block_edit(
                            cur_block,
                            cur_issues,
                            live_cand.start_offset,
                            live_cand.end_offset,
                            live_cand.suggested_text,
                            trigger_issue_id=live_cand.issue_id,
                        )
                    except (BlockReadOnlyError, ValueError):
                        skipped_issue_ids.append(cand.issue_id)
                        continue

                    if not redo_truncated:
                        conn.execute(
                            "DELETE FROM review_edits WHERE session_id = ? AND seq_no > ?",
                            (session_id, edit_cursor),
                        )
                        redo_truncated = True

                    edit_cursor += 1
                    edit_op.session_id = session_id
                    _insert_edit_op(conn, session_id, edit_cursor, edit_op)
                    _persist_block_state(conn, session_id, next_block)
                    affected_ids = {
                        str(snap["issue_id"]) for snap in edit_op.issue_snapshots_after
                    }
                    _persist_issue_live_updates(conn, session_id, next_issues, affected_ids)

                    cur_block = next_block
                    cur_issues = next_issues
                    accepted_issue_ids.append(live_cand.issue_id)
                    if live_cand.original_text.strip():
                        accepted_feedback_items.append(
                            (
                                live_cand.issue_id,
                                live_cand.original_text,
                                live_cand.suggested_text,
                            )
                        )

            if accepted_issue_ids:
                conn.execute(
                    """
                    UPDATE review_sessions
                    SET edit_cursor = ?,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE id = ?
                    """,
                    (edit_cursor, session_id),
                )
            max_seq = _max_edit_seq(conn, session_id)

        for iss_id, wrong_text, canonical_text in accepted_feedback_items:
            self._corpus_repo.record_feedback(
                session_id=session_id,
                issue_id=iss_id,
                action="accepted",
                wrong_text=wrong_text,
                canonical_text=canonical_text,
                tag_id=effective_tag_id,
                promote_to_rule=False,
            )

        return {
            "session_id": session_id,
            "accepted_count": len(accepted_issue_ids),
            "accepted_issue_ids": accepted_issue_ids,
            "skipped_issue_ids": skipped_issue_ids,
            "edit_cursor": edit_cursor,
            "can_undo": edit_cursor > 0,
            "can_redo": edit_cursor < max_seq,
        }

    # ------------------------------------------------------------------
    # Manual Block Editing & Block Recheck
    # ------------------------------------------------------------------
    def manual_edit_block(
        self,
        session_id: str,
        block_id: str,
        new_text: str,
    ) -> dict[str, Any]:
        with self.db.connect() as conn:
            session_row = _load_session_row(conn, session_id)
            block = _load_block(conn, session_id, block_id)
            block_issues = _load_block_issues(conn, session_id, block_id)

            if not block.editable:
                raise BlockReadOnlyError(
                    f"Block {block_id} is read-only and cannot be edited."
                )

            edit_cursor = int(session_row["edit_cursor"])
            if new_text == block.text:
                max_seq = _max_edit_seq(conn, session_id)
                return {
                    "session_id": session_id,
                    "block": block.model_dump(),
                    "block_issues": [i.model_dump() for i in block_issues],
                    "changed": False,
                    "edit_ops": [],
                    "edit_cursor": edit_cursor,
                    "can_undo": edit_cursor > 0,
                    "can_redo": edit_cursor < max_seq,
                }

            planned_edits = plan_manual_edits(
                block.text,
                new_text,
                block.protected_spans,
                block_id=block.block_id,
            )
            if not planned_edits:
                max_seq = _max_edit_seq(conn, session_id)
                return {
                    "session_id": session_id,
                    "block": block.model_dump(),
                    "block_issues": [i.model_dump() for i in block_issues],
                    "changed": False,
                    "edit_ops": [],
                    "edit_cursor": edit_cursor,
                    "can_undo": edit_cursor > 0,
                    "can_redo": edit_cursor < max_seq,
                }

            cur_block = block
            cur_issues = block_issues
            applied_ops: list[EditOperation] = []

            conn.execute(
                "DELETE FROM review_edits WHERE session_id = ? AND seq_no > ?",
                (session_id, edit_cursor),
            )

            for edit_start, edit_end, replacement in planned_edits:
                next_block, next_issues, edit_op = apply_block_edit(
                    cur_block,
                    cur_issues,
                    edit_start,
                    edit_end,
                    replacement,
                    trigger_issue_id=None,
                )
                edit_cursor += 1
                edit_op.session_id = session_id
                _insert_edit_op(conn, session_id, edit_cursor, edit_op)
                _persist_block_state(conn, session_id, next_block)
                affected_ids = {
                    str(snap["issue_id"]) for snap in edit_op.issue_snapshots_after
                }
                _persist_issue_live_updates(conn, session_id, next_issues, affected_ids)
                cur_block = next_block
                cur_issues = next_issues
                applied_ops.append(edit_op)

            conn.execute(
                """
                UPDATE review_sessions
                SET edit_cursor = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (edit_cursor, session_id),
            )

        return {
            "session_id": session_id,
            "block": cur_block.model_dump(),
            "block_issues": [i.model_dump() for i in cur_issues],
            "changed": True,
            "edit_ops": [op.model_dump() for op in applied_ops],
            "edit_cursor": edit_cursor,
            "can_undo": edit_cursor > 0,
            "can_redo": False,
        }

    def recheck_block(self, session_id: str, block_id: str) -> list[ReviewIssue]:
        with self.db.connect() as conn:
            session_row = _load_session_row(conn, session_id)
            all_blocks = _load_session_blocks(conn, session_id)

        target_block = next((b for b in all_blocks if b.block_id == block_id), None)
        if target_block is None:
            raise BlockNotFoundError(f"Block {block_id!r} not found in session {session_id!r}")

        profile_id = session_row["profile_id"] or "default"
        try:
            profile = self._profile_repo.get_profile(profile_id)
        except KeyError:
            profile = self._profile_repo.get_profile("default")

        tag_ids = list(profile.get("tag_ids") or [])
        active_terms: list[dict[str, Any]] = (
            self._corpus_repo.list_terms(tag_ids=tag_ids, active_only=True)
            if tag_ids
            else []
        )
        canonical_terms: set[str] = {t["term"] for t in active_terms if t.get("term")}

        l1_drafts = LexiconChecker(self.db).check(
            all_blocks,
            profile_id=profile["id"],
            target_block_ids={block_id},
        )
        csc_drafts: list[DraftIssue] = []
        if self.csc_checker is not None and self.csc_checker.is_ready():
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
            csc_drafts = self.csc_checker.check(
                all_blocks,
                whitelist_terms=whitelist_terms,
                protected_terms=protected_terms,
                target_block_ids={block_id},
            )
        l2_all_drafts = HardRulesChecker().check(
            all_blocks,
            enabled_rules=profile.get("enabled_rules"),
            canonical_terms=canonical_terms,
        )
        l2_block_drafts = [d for d in l2_all_drafts if d.block_id == block_id]
        merged_drafts = merge_issues(l1_drafts + csc_drafts + l2_block_drafts)

        with self.db.connect() as conn:
            existing_issues = _load_block_issues(conn, session_id, block_id)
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

            conn.execute(
                """
                DELETE FROM review_issues
                WHERE session_id = ?
                  AND block_id = ?
                  AND status IN ('pending', 'superseded')
                  AND source IN ('lexicon', 'hard_rule', 'hybrid')
                """,
                (session_id, block_id),
            )

            new_rows: list[tuple[Any, ...]] = []
            for draft in merged_drafts:
                key = (
                    draft.start_offset,
                    draft.end_offset,
                    draft.original_text,
                    draft.suggested_text,
                    draft.is_paragraph_level,
                )
                if key in ignored_keys:
                    continue
                iss = _draft_to_review_issue(session_id, draft, target_block)
                new_rows.append(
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
                )

            if new_rows:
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
                    new_rows,
                )

            conn.execute(
                """
                UPDATE review_sessions
                SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (session_id,),
            )
            return _load_block_issues(conn, session_id, block_id)

    # ------------------------------------------------------------------
    # Undo / Redo
    # ------------------------------------------------------------------
    def undo(self, session_id: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            session_row = _load_session_row(conn, session_id)
            cursor = int(session_row["edit_cursor"])
            max_seq = _max_edit_seq(conn, session_id)

            if cursor <= 0:
                return {
                    "session_id": session_id,
                    "applied": False,
                    "op_id": None,
                    "block": None,
                    "block_issues": [],
                    "edit_cursor": cursor,
                    "can_undo": False,
                    "can_redo": cursor < max_seq,
                }

            op_row = conn.execute(
                """
                SELECT op_id, session_id, seq_no, block_id,
                       before_text, after_text, edit_start, edit_end, new_text,
                       before_protected_spans_json, after_protected_spans_json,
                       issue_snapshots_before_json, issue_snapshots_after_json,
                       trigger_issue_id, created_at
                FROM review_edits
                WHERE session_id = ? AND seq_no = ?
                """,
                (session_id, cursor),
            ).fetchone()
            if op_row is None:
                raise RuntimeError(
                    f"Missing edit history entry seq_no={cursor} for session {session_id!r}."
                )

            op = _row_to_edit_op(op_row)
            block = _load_block(conn, session_id, op.block_id)
            block_issues = _load_block_issues(conn, session_id, op.block_id)

            restored_block, restored_issues = undo_edit(block, block_issues, op)
            _persist_block_state(conn, session_id, restored_block)
            before_state = {
                iss.issue_id: (iss.start_offset, iss.end_offset, iss.status)
                for iss in block_issues
            }
            affected_ids = {
                iss.issue_id
                for iss in restored_issues
                if before_state.get(iss.issue_id)
                != (iss.start_offset, iss.end_offset, iss.status)
            }
            _persist_issue_live_updates(conn, session_id, restored_issues, affected_ids)

            new_cursor = cursor - 1
            conn.execute(
                """
                UPDATE review_sessions
                SET edit_cursor = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (new_cursor, session_id),
            )

        return {
            "session_id": session_id,
            "applied": True,
            "op_id": op.op_id,
            "block": restored_block.model_dump(),
            "block_issues": [i.model_dump() for i in restored_issues],
            "edit_cursor": new_cursor,
            "can_undo": new_cursor > 0,
            "can_redo": new_cursor < max_seq,
        }

    def redo(self, session_id: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            session_row = _load_session_row(conn, session_id)
            cursor = int(session_row["edit_cursor"])
            max_seq = _max_edit_seq(conn, session_id)
            next_seq = cursor + 1

            op_row = conn.execute(
                """
                SELECT op_id, session_id, seq_no, block_id,
                       before_text, after_text, edit_start, edit_end, new_text,
                       before_protected_spans_json, after_protected_spans_json,
                       issue_snapshots_before_json, issue_snapshots_after_json,
                       trigger_issue_id, created_at
                FROM review_edits
                WHERE session_id = ? AND seq_no = ?
                """,
                (session_id, next_seq),
            ).fetchone()
            if op_row is None:
                return {
                    "session_id": session_id,
                    "applied": False,
                    "op_id": None,
                    "block": None,
                    "block_issues": [],
                    "edit_cursor": cursor,
                    "can_undo": cursor > 0,
                    "can_redo": False,
                }

            op = _row_to_edit_op(op_row)
            block = _load_block(conn, session_id, op.block_id)
            block_issues = _load_block_issues(conn, session_id, op.block_id)

            redone_block, redone_issues = redo_edit(block, block_issues, op)
            _persist_block_state(conn, session_id, redone_block)
            before_state = {
                iss.issue_id: (iss.start_offset, iss.end_offset, iss.status)
                for iss in block_issues
            }
            affected_ids = {
                iss.issue_id
                for iss in redone_issues
                if before_state.get(iss.issue_id)
                != (iss.start_offset, iss.end_offset, iss.status)
            }
            _persist_issue_live_updates(conn, session_id, redone_issues, affected_ids)

            conn.execute(
                """
                UPDATE review_sessions
                SET edit_cursor = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (next_seq, session_id),
            )

        return {
            "session_id": session_id,
            "applied": True,
            "op_id": op.op_id,
            "block": redone_block.model_dump(),
            "block_issues": [i.model_dump() for i in redone_issues],
            "edit_cursor": next_seq,
            "can_undo": next_seq > 0,
            "can_redo": next_seq < max_seq,
        }

    # ------------------------------------------------------------------
    # Exports
    # ------------------------------------------------------------------
    def export_session(
        self,
        session_id: str,
        mode: ExportMode,
    ) -> tuple[Path | bytes, str, str]:
        with self.db.connect() as conn:
            session_row = _load_session_row(conn, session_id)
            blocks = _load_session_blocks(conn, session_id)
            issues = _load_session_issues_ordered(conn, session_id)

        file_format = str(session_row["file_format"])
        source_path = Path(session_row["source_path"])
        stem = Path(session_row["filename"]).stem.strip() or session_row["title"] or session_id

        self.config.ensure_dirs()
        export_dir = self.config.exports_dir / session_id
        export_dir.mkdir(parents=True, exist_ok=True)

        if mode in ("modified_docx", "commented_edited_docx", "commented_original_docx"):
            if file_format != "docx":
                raise UnsupportedFormatError(
                    f"导出模式 {mode} 仅支持 .docx 文档，当前会话格式为 .{file_format}。"
                )
            if not source_path.exists():
                raise FileNotFoundError(f"Source .docx file not found: {source_path}")

            if mode == "modified_docx":
                out_path = export_dir / "modified.docx"
                export_modified_docx(source_path, blocks, out_path)
                return out_path, f"{stem}_修改版.docx", DOCX_MEDIA_TYPE
            if mode == "commented_edited_docx":
                out_path = export_dir / "commented_edited.docx"
                export_commented_edited_docx(source_path, blocks, issues, out_path)
                return out_path, f"{stem}_修改版含批注.docx", DOCX_MEDIA_TYPE

            out_path = export_dir / "commented_original.docx"
            export_commented_original_docx(source_path, blocks, issues, out_path)
            return out_path, f"{stem}_原稿批注版.docx", DOCX_MEDIA_TYPE

        if mode == "modified_text":
            if file_format == "pdf":
                raise UnsupportedFormatError(
                    "PDF 文档仅支持只读审校与审校意见汇总导出，不支持回写文本。"
                )
            is_md = file_format == "md"
            rendered = export_modified_plain_text(blocks, is_markdown=is_md)
            ext = "md" if is_md else "txt"
            media = MD_MEDIA_TYPE if is_md else TXT_MEDIA_TYPE
            return rendered.encode("utf-8"), f"{stem}_修改版.{ext}", media

        if mode == "summary_xlsx":
            out_path = export_dir / "summary.xlsx"
            fd, tmp_name = tempfile.mkstemp(
                prefix=".summary.", suffix=".xlsx", dir=str(export_dir)
            )
            os.close(fd)
            tmp_path = Path(tmp_name)
            try:
                export_summary_xlsx(session_row["title"], blocks, issues, tmp_path)
                tmp_path.replace(out_path)
            except Exception:
                if tmp_path.exists():
                    tmp_path.unlink()
                raise
            return out_path, f"{stem}_审校意见汇总.xlsx", XLSX_MEDIA_TYPE

        if mode == "summary_md":
            rendered_md = export_summary_markdown(session_row["title"], blocks, issues)
            return rendered_md.encode("utf-8"), f"{stem}_审校意见汇总.md", MD_MEDIA_TYPE

        raise ValueError(f"Unsupported export mode: {mode!r}")

    # ------------------------------------------------------------------
    # Media Assets
    # ------------------------------------------------------------------
    def read_session_media(self, session_id: str, media_name: str) -> tuple[bytes, str]:
        _validate_path_segment(media_name, "media_name", allow_edge_spaces=False)
        if ".." in media_name:
            raise ValueError("media_name must not contain '..'")

        member_name = f"word/media/{media_name}"
        if posixpath.normpath(member_name) != member_name:
            raise ValueError("media_name resolves outside word/media/")

        with self.db.connect() as conn:
            session_row = _load_session_row(conn, session_id)

        file_format = str(session_row["file_format"])
        if file_format != "docx":
            raise UnsupportedFormatError(
                f"媒体资源预览仅支持 .docx 文档，当前会话格式为 .{file_format}。"
            )

        source_path = Path(session_row["source_path"])
        if not source_path.is_file():
            raise FileNotFoundError(f"Source .docx file not found: {source_path}")

        try:
            with zipfile.ZipFile(source_path, "r") as zf:
                try:
                    info = zf.getinfo(member_name)
                except KeyError as exc:
                    raise FileNotFoundError(
                        f"Media asset {media_name!r} not found in session {session_id!r}"
                    ) from exc
                if info.is_dir():
                    raise FileNotFoundError(
                        f"Media asset {media_name!r} not found in session {session_id!r}"
                    )
                data = zf.read(info)
        except (zipfile.BadZipFile, zlib.error, EOFError) as exc:
            raise UnsupportedFormatError(
                "无法读取该会话原 .docx 中的媒体资源：文件可能已损坏。"
            ) from exc

        content_type, _ = guess_media_content_type(media_name)
        return data, content_type

    # ------------------------------------------------------------------
    # Preview Streams (.docx VML-normalized & optional 1:1 .pdf)
    # ------------------------------------------------------------------
    def _load_preview_snapshot(
        self,
        session_id: str,
    ) -> tuple[str, Path, int, str, list[DocumentBlock]]:
        with self.db.connect() as conn:
            session_row = _load_session_row(conn, session_id)
            file_format = str(session_row["file_format"])
            source_path = Path(session_row["source_path"])
            edit_cursor = int(session_row["edit_cursor"])
            if file_format != "docx":
                return file_format, source_path, edit_cursor, "root", []
            head_op_id = _load_head_edit_op_id(conn, session_id, edit_cursor)
            blocks = _load_session_blocks(conn, session_id)
        return file_format, source_path, edit_cursor, head_op_id, blocks

    def _preview_cache_dir(self, session_id: str) -> Path:
        _validate_path_segment(session_id, "session_id", allow_edge_spaces=False)
        self.config.ensure_dirs()
        return self.config.exports_dir / session_id / "preview_cache"

    def get_preview_docx(
        self,
        session_id: str,
        converter: LibreOfficeConverter | None = None,
    ) -> Path:
        file_format, source_path, edit_cursor, head_op_id, blocks = (
            self._load_preview_snapshot(session_id)
        )
        if file_format != "docx":
            raise UnsupportedFormatError(
                f"DOCX 预览流仅支持 .docx 文档，当前会话格式为 .{file_format}。"
            )
        if not source_path.is_file():
            raise FileNotFoundError(f"Source .docx file not found: {source_path}")

        eff_converter = converter if converter is not None else self.libreoffice_converter
        lo_tag = "lo1" if (eff_converter is not None and eff_converter.available) else "lo0"
        state_hash = _preview_state_hash(edit_cursor, head_op_id, blocks, extra=lo_tag)

        cache_dir = self._preview_cache_dir(session_id)
        cached_docx = cache_dir / f"preview_c{edit_cursor}_{state_hash}.docx"
        if cached_docx.is_file() and cached_docx.stat().st_size > 0:
            return cached_docx

        cache_dir.mkdir(parents=True, exist_ok=True)
        build_preview_docx(
            source_path,
            blocks,
            cached_docx,
            libreoffice_converter=eff_converter,
        )
        _prune_preview_cache(cache_dir, ".docx", cached_docx)
        return cached_docx

    async def get_preview_pdf(
        self,
        session_id: str,
        converter: LibreOfficeConverter | None = None,
    ) -> Path:
        file_format, source_path, edit_cursor, head_op_id, blocks = await asyncio.to_thread(
            self._load_preview_snapshot,
            session_id,
        )
        if file_format == "pdf":
            if not source_path.is_file():
                raise FileNotFoundError(f"Source .pdf file not found: {source_path}")
            return source_path

        if file_format != "docx":
            raise UnsupportedFormatError(
                f"PDF 预览仅支持 .docx 或 .pdf 文档，当前会话格式为 .{file_format}。"
            )
        if not source_path.is_file():
            raise FileNotFoundError(f"Source .docx file not found: {source_path}")

        eff_converter = converter if converter is not None else self.libreoffice_converter
        if eff_converter is None:
            raise LibreOfficeUnavailableError(
                "当前服务未启用 LibreOffice 1:1 预览服务，请安装 LibreOffice 并重启服务。"
            )
        eff_converter.ensure_available()

        state_hash = _preview_state_hash(edit_cursor, head_op_id, blocks)
        cache_dir = self._preview_cache_dir(session_id)
        cached_pdf = cache_dir / f"preview_c{edit_cursor}_{state_hash}.pdf"
        if cached_pdf.is_file() and cached_pdf.stat().st_size > 0:
            return cached_pdf

        cache_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="wordcheck_pdf_src_") as tmp_dir_str:
            tmp_docx = Path(tmp_dir_str) / f"preview_c{edit_cursor}.docx"
            await asyncio.to_thread(export_modified_docx, source_path, blocks, tmp_docx)
            await eff_converter.convert_docx_to_pdf(
                tmp_docx,
                cached_pdf,
                session_key=session_id,
                reuse_existing=True,
            )

        _prune_preview_cache(cache_dir, ".pdf", cached_pdf)
        return cached_pdf
