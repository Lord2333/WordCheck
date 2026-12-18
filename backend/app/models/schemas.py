from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class ProtectedSpan(BaseModel):
    start: int
    end: int
    kind: str


class DocumentBlock(BaseModel):
    block_id: str
    block_type: Literal["heading", "paragraph", "table_cell", "pdf_page_block"]
    order_index: int
    heading_level: int | None = None
    auto_number_prefix: str | None = None
    original_text: str
    text: str
    editable: bool = True
    protected_spans: list[ProtectedSpan] = Field(default_factory=list)
    source_meta: dict[str, Any] = Field(default_factory=dict)
    page_number: int | None = None


class TableContainer(BaseModel):
    table_idx: int
    rows: int
    cols: int
    cells: list[dict[str, Any]] = Field(default_factory=list)


class ParsedDocument(BaseModel):
    file_format: Literal["docx", "md", "txt", "pdf"]
    blocks: list[DocumentBlock]
    tables: list[TableContainer] = Field(default_factory=list)
    has_tracked_changes: bool = False
    warnings: list[str] = Field(default_factory=list)
    char_count: int = 0


class DraftIssue(BaseModel):
    block_id: str
    start_offset: int
    end_offset: int
    original_text: str
    suggested_text: str = ""
    category: str = "general"
    severity: Literal["error", "warning", "info"] = "warning"
    source: Literal["lexicon", "hard_rule", "llm", "hybrid"] = "lexicon"
    reason: str = ""
    is_paragraph_level: bool = False
    confidence: float = 0.8
    rule_code: str = ""


class ReviewIssue(BaseModel):
    issue_id: str
    session_id: str
    block_id: str
    start_offset: int
    end_offset: int
    orig_start_offset: int | None = None
    orig_end_offset: int | None = None
    original_text: str
    suggested_text: str = ""
    category: str = "general"
    severity: Literal["error", "warning", "info"] = "warning"
    source: Literal["lexicon", "hard_rule", "llm", "hybrid"]
    reason: str = ""
    status: Literal["pending", "accepted", "ignored", "superseded"] = "pending"
    is_paragraph_level: bool = False
    confidence: float = 0.8
    rule_code: str = ""


class EditOperation(BaseModel):
    op_id: str
    session_id: str = ""
    block_id: str
    before_text: str
    after_text: str
    edit_start: int
    edit_end: int
    new_text: str
    before_protected_spans: list[ProtectedSpan] = Field(default_factory=list)
    after_protected_spans: list[ProtectedSpan] = Field(default_factory=list)
    issue_snapshots_before: list[dict[str, Any]] = Field(default_factory=list)
    issue_snapshots_after: list[dict[str, Any]] = Field(default_factory=list)
    trigger_issue_id: str | None = None
    created_at: str = ""


class RuntimeStatus(BaseModel):
    status: str = "ok"
    version: str = "1.1.1"
    offline_only: bool = False
    lan_llm_only: bool = False
    max_upload_bytes: int = 20 * 1024 * 1024
    libreoffice_available: bool = False
    libreoffice_version: str | None = None
    csc_enabled: bool = True
    csc_model_ready: bool = False
    csc_model_dir: str | None = None


class ReviewStartResponse(BaseModel):
    job_id: str
    session_id: str
    status: str = "reviewing"
    stage: str = "init"
    percent: int = 0
    message: str = ""
    next_cursor: int = 0
    done: bool = False
    events: list[dict[str, Any]] = Field(default_factory=list)


class ReviewStatusResponse(BaseModel):
    job_id: str = ""
    session_id: str
    status: str = "reviewing"
    stage: str = ""
    percent: int = 0
    completed: int = 0
    total: int = 0
    message: str = ""
    streamed_issue_count: int = 0
    total_issues: int = 0
    failed_chunks: list[dict[str, Any]] = Field(default_factory=list)
    cancelled: bool = False
    error_detail: str | None = None
    done: bool = False
    next_cursor: int = 0
    events: list[dict[str, Any]] = Field(default_factory=list)
