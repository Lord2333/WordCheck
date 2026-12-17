from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import docx

from app.models.schemas import DocumentBlock, ProtectedSpan, ReviewIssue


def build_sample_docx(path: Path, paragraphs: list[str]) -> Path:
    doc = docx.Document()
    for text in paragraphs:
        doc.add_paragraph(text)
    doc.save(str(path))
    return path


def make_block(
    block_id: str,
    text: str,
    *,
    block_type: Literal["heading", "paragraph", "table_cell", "pdf_page_block"] = "paragraph",
    order_index: int = 0,
    heading_level: int | None = None,
    auto_number_prefix: str | None = None,
    original_text: str | None = None,
    editable: bool = True,
    protected_spans: list[ProtectedSpan] | None = None,
    source_meta: dict[str, Any] | None = None,
    page_number: int | None = None,
) -> DocumentBlock:
    return DocumentBlock(
        block_id=block_id,
        block_type=block_type,
        order_index=order_index,
        heading_level=heading_level,
        auto_number_prefix=auto_number_prefix,
        original_text=text if original_text is None else original_text,
        text=text,
        editable=editable,
        protected_spans=list(protected_spans) if protected_spans is not None else [],
        source_meta=dict(source_meta) if source_meta is not None else {},
        page_number=page_number,
    )


def make_issue(
    issue_id: str,
    block_id: str,
    start_offset: int,
    end_offset: int,
    orig_start_offset: int | None,
    orig_end_offset: int | None,
    original_text: str,
    suggested_text: str = "",
    *,
    session_id: str = "test-session",
    category: str = "typo",
    severity: Literal["error", "warning", "info"] = "warning",
    source: Literal["lexicon", "hard_rule", "llm", "hybrid"] = "lexicon",
    reason: str = "测试问题",
    status: Literal["pending", "accepted", "ignored", "superseded"] = "pending",
    is_paragraph_level: bool = False,
    confidence: float = 0.9,
    rule_code: str = "",
) -> ReviewIssue:
    return ReviewIssue(
        issue_id=issue_id,
        session_id=session_id,
        block_id=block_id,
        start_offset=start_offset,
        end_offset=end_offset,
        orig_start_offset=orig_start_offset,
        orig_end_offset=orig_end_offset,
        original_text=original_text,
        suggested_text=suggested_text,
        category=category,
        severity=severity,
        source=source,
        reason=reason,
        status=status,
        is_paragraph_level=is_paragraph_level,
        confidence=confidence,
        rule_code=rule_code,
    )
