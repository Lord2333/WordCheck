from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
import zipfile

import openpyxl
import pymupdf
import pytest

from app.config import RuntimeConfig
from app.corpus.repository import CorpusRepository, ProfileRepository
from app.db.crypto import SecretBox
from app.db.database import Database
from app.documents.text_pdf_parser import UnsupportedFormatError
from app.engine.llm_reviewer import (
    LanPolicyViolationError,
    LlmReviewer,
    OfflineModeViolationError,
)
from app.models.schemas import ProtectedSpan
from app.services.offsets import (
    BlockReadOnlyError,
    apply_block_edit,
    redo_edit,
    undo_edit,
)
from app.services.review_orchestrator import ReviewOrchestrator
from app.services.session_service import (
    BlockNotFoundError,
    IssueNotFoundError,
    SessionNotFoundError,
    SessionService,
    UploadTooLargeError,
)
from tests.helpers import build_sample_docx, make_block, make_issue


class _FakeCompletions:
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        result = self._handler(kwargs, len(self.calls) - 1)
        if asyncio.iscoroutine(result):
            result = await result
        if isinstance(result, Exception):
            raise result
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=result))]
        )


class _FakeOpenAIClient:
    def __init__(self, handler: Any) -> None:
        self._completions = _FakeCompletions(handler)
        self.chat = SimpleNamespace(completions=self._completions)

    @property
    def calls(self) -> list[dict[str, Any]]:
        return self._completions.calls


def _insert_endpoint(
    db: Database,
    config: RuntimeConfig,
    *,
    endpoint_id: str = "ep_test",
    name: str = "Test LLM",
    base_url: str = "http://127.0.0.1:11434/v1",
    api_key: str = "sk-test-12345678",
    model: str = "qwen2.5",
    max_chunk_chars: int = 3000,
    concurrency: int = 1,
    timeout_sec: int = 10,
    is_default: bool = True,
) -> str:
    box = SecretBox(config.secret_key_path)
    encrypted = box.encrypt(api_key) if api_key else ""
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO llm_endpoints (
                id, name, base_url, api_key_encrypted, model,
                temperature, max_chunk_chars, concurrency, timeout_sec, is_default
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                endpoint_id,
                name,
                base_url,
                encrypted,
                model,
                0.1,
                max_chunk_chars,
                concurrency,
                timeout_sec,
                1 if is_default else 0,
            ),
        )
    return endpoint_id


def _build_sample_pdf(path: Path, pages: list[str]) -> Path:
    doc = pymupdf.open()
    try:
        for text in pages:
            page = doc.new_page()
            page.insert_text((72, 72), text)
        doc.save(str(path))
    finally:
        doc.close()
    return path


# ---------------------------------------------------------------------------
# 1. Offset Engine Tests (Review Focus #2)
# ---------------------------------------------------------------------------


def test_multi_edit_grow_shrink_overlap_and_undo_redo_preserves_orig_offsets():
    # Review Focus #2
    block = make_block("b1", "核心组健通过500Mpa并法处理")
    i1 = make_issue("i1", "b1", 2, 4, 2, 4, "组健", "分布式组件")
    i2 = make_issue("i2", "b1", 9, 12, 9, 12, "Mpa", "MPa")
    i3 = make_issue("i3", "b1", 12, 14, 12, 14, "并法", "并发")
    i4 = make_issue("i4", "b1", 12, 16, 12, 16, "并法处理", "并行处理")
    issues = [i1, i2, i3, i4]

    b1, issues, op1 = apply_block_edit(
        block, issues, 2, 4, "分布式组件", trigger_issue_id="i1"
    )  # +3
    # Pure/non-mutating check on inputs
    assert block.text == "核心组健通过500Mpa并法处理"
    assert i1.status == "pending"
    assert (i2.start_offset, i2.end_offset) == (9, 12)

    b2, issues, op2 = apply_block_edit(
        b1, issues, 7, 9, "", trigger_issue_id=None
    )  # 删去"通过"(-2)
    i3_live = next(i for i in issues if i.issue_id == "i3")
    b3, issues, op3 = apply_block_edit(
        b2,
        issues,
        i3_live.start_offset,
        i3_live.end_offset,
        "并发",
        trigger_issue_id="i3",
    )

    i2_live = next(i for i in issues if i.issue_id == "i2")
    i4_live = next(i for i in issues if i.issue_id == "i4")
    assert b3.text[i2_live.start_offset : i2_live.end_offset] == "Mpa"
    assert i4_live.status == "superseded"
    # 原稿不可变坐标始终不变
    assert (i2_live.orig_start_offset, i2_live.orig_end_offset) == (9, 12)
    assert (i3_live.orig_start_offset, i3_live.orig_end_offset) == (12, 14)
    assert (i4_live.orig_start_offset, i4_live.orig_end_offset) == (12, 16)

    # 连续 Undo 3 次完全回到原稿，再 Redo 3 次回到 b3
    u2, issues = undo_edit(b3, issues, op3)
    u1, issues = undo_edit(u2, issues, op2)
    u0, issues = undo_edit(u1, issues, op1)
    assert u0.text == "核心组健通过500Mpa并法处理"
    assert all(i.status == "pending" for i in issues)
    for iss in issues:
        assert (iss.start_offset, iss.end_offset) == (
            iss.orig_start_offset,
            iss.orig_end_offset,
        )

    r1, issues = redo_edit(u0, issues, op1)
    r2, issues = redo_edit(r1, issues, op2)
    r3, issues = redo_edit(r2, issues, op3)
    assert r3.text == b3.text
    i2_after = next(i for i in issues if i.issue_id == "i2")
    i4_after = next(i for i in issues if i.issue_id == "i4")
    assert r3.text[i2_after.start_offset : i2_after.end_offset] == "Mpa"
    assert i4_after.status == "superseded"
    assert (i2_after.orig_start_offset, i2_after.orig_end_offset) == (9, 12)


def test_apply_block_edit_readonly_protected_spans_paragraph_and_other_blocks():
    readonly_block = make_block("ro", "只读内容", editable=False)
    with pytest.raises(BlockReadOnlyError):
        apply_block_edit(readonly_block, [], 0, 2, "修改")

    # Block with protected Word field "图 1" at [3, 6)
    block = make_block(
        "b1",
        "部暑见图 1的500Mpa结果",
        protected_spans=[ProtectedSpan(start=3, end=6, kind="field")],
    )
    # Overlap replace/delete/insert strictly inside protected span -> BlockReadOnlyError
    with pytest.raises(BlockReadOnlyError):
        apply_block_edit(block, [], 3, 6, "图 2")
    with pytest.raises(BlockReadOnlyError):
        apply_block_edit(block, [], 2, 4, "看")
    with pytest.raises(BlockReadOnlyError):
        apply_block_edit(block, [], 4, 4, "X")

    para_issue = make_issue(
        "ip",
        "b1",
        0,
        len(block.text),
        0,
        len(block.text),
        block.text,
        "",
        is_paragraph_level=True,
        source="llm",
    )
    unit_issue = make_issue("iu", "b1", 10, 13, 10, 13, "Mpa", "MPa", source="hard_rule")
    other_block_issue = make_issue("io", "b2", 0, 2, 0, 2, "组健", "组件")

    # Replace "部暑" [0, 2) -> "分布式部署" (+3) before protected span [3, 6)
    b1, updated, op1 = apply_block_edit(
        block, [para_issue, unit_issue, other_block_issue], 0, 2, "分布式部署"
    )
    assert b1.protected_spans == [ProtectedSpan(start=6, end=9, kind="field")]
    assert b1.text[6:9] == "图 1"

    ip1 = next(i for i in updated if i.issue_id == "ip")
    iu1 = next(i for i in updated if i.issue_id == "iu")
    io1 = next(i for i in updated if i.issue_id == "io")
    assert (ip1.start_offset, ip1.end_offset) == (0, len(b1.text))
    assert ip1.status == "pending"
    assert b1.text[iu1.start_offset : iu1.end_offset] == "Mpa"
    assert (io1.start_offset, io1.end_offset) == (0, 2)

    # Pure insertion right before protected span start (6) shifts span right; right after end keeps span
    b2, updated2, op2 = apply_block_edit(b1, updated, 6, 6, "【")
    assert b2.protected_spans == [ProtectedSpan(start=7, end=10, kind="field")]
    assert b2.text[7:10] == "图 1"

    b3, updated3, op3 = apply_block_edit(b2, updated2, 10, 10, "】")
    assert b3.protected_spans == [ProtectedSpan(start=7, end=10, kind="field")]
    assert b3.text[7:10] == "图 1"

    # Undo back to original restores exact protected_spans and paragraph-level span
    u2, u_issues = undo_edit(b3, updated3, op3)
    u1, u_issues = undo_edit(u2, u_issues, op2)
    u0, u_issues = undo_edit(u1, u_issues, op1)
    assert u0.text == block.text
    assert u0.protected_spans == block.protected_spans
    ip0 = next(i for i in u_issues if i.issue_id == "ip")
    assert (ip0.start_offset, ip0.end_offset) == (0, len(block.text))


# ---------------------------------------------------------------------------
# 2. SessionService & Offline E2E Tests
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_session_offline_mode_zero_llm_calls_whitelist_sibling_and_all_exports(
    tmp_db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(
        "app.engine.llm_reviewer.AsyncOpenAI",
        lambda *a, **kw: pytest.fail("LLM invoked in offline mode"),
    )
    cfg = RuntimeConfig(data_dir=tmp_path)
    svc = SessionService(tmp_db, cfg)
    orch = ReviewOrchestrator(tmp_db, cfg)
    raw = build_sample_docx(
        tmp_path / "in.docx",
        [
            "系统采用部暑方案，实测 500Mpa。",
            "二期继续沿用部暑架构并验证 200Mpa 阈值。",
        ],
    ).read_bytes()
    session = svc.create_session_from_upload(raw, "in.docx")
    assert session["file_format"] == "docx"
    assert session["block_count"] == 2

    events = [ev async for ev in orch.run_review_stream(session["id"], "default", "offline")]
    assert events[-1]["type"] == "done"

    detail = svc.get_session_detail(session["id"])
    assert len(detail["issues"]) >= 4
    assert detail["status"] == "reviewed"

    # Accept first Mpa issue, verify edits apply
    mpa_issues = [i for i in detail["issues"] if i["original_text"] == "Mpa"]
    bushu_issues = [i for i in detail["issues"] if i["original_text"] == "部暑"]
    assert len(mpa_issues) >= 2
    assert len(bushu_issues) >= 2

    svc.accept_issue(session["id"], mpa_issues[0]["issue_id"])

    # Whitelist first "部暑" -> BOTH sibling "部暑" issues become ignored + term added to whitelist
    wl_res = svc.whitelist_issue(session["id"], bushu_issues[0]["issue_id"])
    assert len(wl_res["ignored_issue_ids"]) == 2
    detail_after_wl = svc.get_session_detail(session["id"])
    for item in detail_after_wl["issues"]:
        if item["original_text"] == "部暑":
            assert item["status"] == "ignored"
    wl_terms = CorpusRepository(tmp_db).list_terms(term_type="whitelist", active_only=True)
    assert any(t["term"] == "部暑" for t in wl_terms)

    # All 5 export modes succeed and produce valid files/payloads
    for mode in (
        "modified_docx",
        "commented_edited_docx",
        "commented_original_docx",
        "summary_xlsx",
        "summary_md",
    ):
        payload, fname, mime = svc.export_session(session["id"], mode)
        assert payload and fname and mime
        if isinstance(payload, Path):
            assert payload.exists() and payload.stat().st_size > 0
            if mode.endswith("_docx"):
                with zipfile.ZipFile(payload, "r") as zf:
                    assert zf.testzip() is None
            elif mode == "summary_xlsx":
                wb = openpyxl.load_workbook(payload)
                try:
                    ws = wb.active
                    assert ws is not None and ws.max_row >= 5
                finally:
                    wb.close()
        else:
            assert isinstance(payload, bytes) and len(payload) > 0
            assert "审校意见汇总" in payload.decode("utf-8")


def test_upload_guards_formats_and_export_restrictions(tmp_db: Database, tmp_path: Path):
    cfg = RuntimeConfig(data_dir=tmp_path, max_upload_bytes=128)
    svc = SessionService(tmp_db, cfg)

    # 1. Size limit -> UploadTooLargeError
    with pytest.raises(UploadTooLargeError):
        svc.create_session_from_upload(b"x" * 200, "big.txt")

    # 2. Path traversal -> ValueError, no files created
    with pytest.raises(ValueError):
        svc.create_session_from_upload(b"hello", "../escape.txt")
    with pytest.raises(ValueError):
        svc.create_session_from_upload(b"hello", "sub/file.txt")

    # 3. Unsupported format -> UnsupportedFormatError, no leaked upload file
    with pytest.raises(UnsupportedFormatError):
        svc.create_session_from_upload(b"legacy binary", "old.doc")
    assert list(cfg.uploads_dir.rglob("old.doc")) == []

    # 4. Markdown upload & modified_text export, while docx export raises UnsupportedFormatError
    cfg_large = RuntimeConfig(data_dir=tmp_path)
    svc_large = SessionService(tmp_db, cfg_large)
    md_sess = svc_large.create_session_from_upload(
        "# 概述\n\n系统采用部暑方案。\n".encode("utf-8"),
        "report.md",
    )
    assert md_sess["file_format"] == "md"
    with pytest.raises(UnsupportedFormatError):
        svc_large.export_session(md_sess["id"], "modified_docx")
    txt_bytes, txt_name, txt_mime = svc_large.export_session(md_sess["id"], "modified_text")
    assert isinstance(txt_bytes, bytes)
    assert txt_name.endswith(".md")
    assert "text/markdown" in txt_mime
    assert "# 概述" in txt_bytes.decode("utf-8")

    # 5. PDF upload -> read-only blocks, docx/modified_text rejected, summary exports work
    pdf_path = _build_sample_pdf(
        tmp_path / "sample.pdf",
        ["System test output reached 500Mpa across all nodes."],
    )
    pdf_sess = svc_large.create_session_from_upload(pdf_path.read_bytes(), "sample.pdf")
    assert pdf_sess["file_format"] == "pdf"
    pdf_detail = svc_large.get_session_detail(pdf_sess["id"])
    assert pdf_detail["blocks"][0]["editable"] is False
    with pytest.raises(UnsupportedFormatError):
        svc_large.export_session(pdf_sess["id"], "commented_edited_docx")
    with pytest.raises(UnsupportedFormatError):
        svc_large.export_session(pdf_sess["id"], "modified_text")
    md_sum, _, _ = svc_large.export_session(pdf_sess["id"], "summary_md")
    assert isinstance(md_sum, bytes) and len(md_sum) > 0

    # 6. Lookup errors
    with pytest.raises(SessionNotFoundError):
        svc_large.get_session_detail("sess_missing")
    with pytest.raises(IssueNotFoundError):
        svc_large.accept_issue(md_sess["id"], "iss_missing")
    with pytest.raises(BlockNotFoundError):
        svc_large.manual_edit_block(md_sess["id"], "blk_missing", "text")

    sessions = svc_large.list_sessions()
    assert len(sessions) == 2


@pytest.mark.anyio
async def test_accept_remember_rule_batch_accept_undo_redo_and_manual_recheck(
    tmp_db: Database, tmp_path: Path
):
    cfg = RuntimeConfig(data_dir=tmp_path)
    corpus = CorpusRepository(tmp_db)
    profiles = ProfileRepository(tmp_db)
    tag = corpus.create_tag("电力域", "电力专业词库")
    prof = profiles.create_profile(
        name="电力报告",
        tag_ids=["global", tag["id"]],
        primary_tag_id=tag["id"],
    )

    svc = SessionService(tmp_db, cfg)
    orch = ReviewOrchestrator(tmp_db, cfg)
    raw = build_sample_docx(
        tmp_path / "power.docx",
        [
            "系统采用部暑策略，母线压力 500Mpa，功率 20kw。",
            "详见图 9-9 的对比说明。",
        ],
    ).read_bytes()
    session = svc.create_session_from_upload(raw, "power.docx", profile_id=prof["id"])
    events = [
        ev async for ev in orch.run_review_stream(session["id"], prof["id"], "offline")
    ]
    assert events[-1]["type"] == "done"

    detail = svc.get_session_detail(session["id"])
    # Insert a synthetic paragraph-level LLM issue and a low-confidence LLM char issue
    b0_id = detail["blocks"][0]["block_id"]
    with tmp_db.connect() as conn:
        conn.execute(
            """
            INSERT INTO review_issues (
                issue_id, session_id, block_id, start_offset, end_offset,
                orig_start_offset, orig_end_offset, original_text, suggested_text,
                category, severity, source, reason, status, is_paragraph_level,
                confidence, rule_code
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)
            """,
            (
                "iss_para_llm",
                session["id"],
                b0_id,
                0,
                len(detail["blocks"][0]["text"]),
                0,
                len(detail["blocks"][0]["text"]),
                detail["blocks"][0]["text"],
                "",
                "logic",
                "info",
                "llm",
                "段落级建议",
                1,
                0.95,
                "llm_review",
            ),
        )
        conn.execute(
            """
            INSERT INTO review_issues (
                issue_id, session_id, block_id, start_offset, end_offset,
                orig_start_offset, orig_end_offset, original_text, suggested_text,
                category, severity, source, reason, status, is_paragraph_level,
                confidence, rule_code
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)
            """,
            (
                "iss_char_llm",
                session["id"],
                b0_id,
                0,
                2,
                0,
                2,
                "系统",
                "平台",
                "grammar",
                "info",
                "llm",
                "LLM 润色建议",
                0,
                0.92,
                "llm_review",
            ),
        )

    # Reject paragraph-level issue on accept_issue
    with pytest.raises(ValueError):
        svc.accept_issue(session["id"], "iss_para_llm")

    # Accept "部暑" with remember_rule=True -> promoted into profile primary tag ("电力域")
    bushu = next(i for i in detail["issues"] if i["original_text"] == "部暑")
    acc_res = svc.accept_issue(session["id"], bushu["issue_id"], remember_rule=True)
    assert acc_res["feedback"]["promoted_rule"] is not None
    assert acc_res["feedback"]["promoted_rule"]["tag_id"] == tag["id"]
    assert acc_res["can_undo"] is True and acc_res["can_redo"] is False

    # Re-accepting an already-accepted issue raises ValueError
    with pytest.raises(ValueError):
        svc.accept_issue(session["id"], bushu["issue_id"])

    # Batch accept remaining high-confidence offline issues (500Mpa -> MPa, 20kw -> kW)
    batch_res = svc.batch_accept_high_confidence(session["id"], min_confidence=0.85)
    assert batch_res["accepted_count"] >= 2
    assert "iss_para_llm" not in batch_res["accepted_issue_ids"]
    assert "iss_char_llm" not in batch_res["accepted_issue_ids"]

    after_batch = svc.get_session_detail(session["id"])
    b0_text = after_batch["blocks"][0]["text"]
    assert "部署" in b0_text and "500MPa" in b0_text and "20kW" in b0_text

    # Undo all edits step-by-step and verify exact return to original text, then Redo
    cursor_before_undo = after_batch["edit_cursor"]
    assert cursor_before_undo >= 3
    for _ in range(cursor_before_undo):
        u_res = svc.undo(session["id"])
        assert u_res["applied"] is True
    at_zero = svc.get_session_detail(session["id"])
    assert at_zero["edit_cursor"] == 0
    assert at_zero["can_undo"] is False and at_zero["can_redo"] is True
    assert at_zero["blocks"][0]["text"] == at_zero["blocks"][0]["original_text"]

    # Redo once, then manual_edit_block -> redo stack beyond cursor must be truncated!
    r_res = svc.redo(session["id"])
    assert r_res["applied"] is True and r_res["edit_cursor"] == 1
    manual_res = svc.manual_edit_block(
        session["id"],
        b0_id,
        "系统采用部署策略，母线压力 500Mpa，功率 20kW，新增并法模块。",
    )
    assert manual_res["changed"] is True
    assert manual_res["can_redo"] is False

    # Recheck modified block: stale pending/superseded offline issues replaced,
    # newly detected "并法" has orig_start_offset=None because block.text != block.original_text,
    # while existing accepted & llm issues are preserved!
    rechecked = svc.recheck_block(session["id"], b0_id)
    pending_rechecked = [i for i in rechecked if i.status == "pending" and i.source != "llm"]
    assert any(i.original_text == "并法" and i.suggested_text == "并发" for i in pending_rechecked)
    assert any(i.original_text == "Mpa" and i.suggested_text == "MPa" for i in pending_rechecked)
    for item in pending_rechecked:
        assert item.orig_start_offset is None
        assert item.orig_end_offset is None
    assert any(i.issue_id == bushu["issue_id"] and i.status == "accepted" for i in rechecked)
    assert any(i.issue_id == "iss_para_llm" and i.status == "pending" for i in rechecked)

    # Recheck unmodified block b1 (dangling ref "图 9-9"): orig offsets MUST equal live offsets
    b1_id = detail["blocks"][1]["block_id"]
    b1_rechecked = svc.recheck_block(session["id"], b1_id)
    assert any("9-9" in i.original_text for i in b1_rechecked)
    for item in b1_rechecked:
        assert (item.orig_start_offset, item.orig_end_offset) == (
            item.start_offset,
            item.end_offset,
        )


def test_manual_edit_block_canonicalizes_around_protected_spans(
    tmp_db: Database, tmp_path: Path
):
    cfg = RuntimeConfig(data_dir=tmp_path)
    svc = SessionService(tmp_db, cfg)
    sess = svc.create_session_from_upload("参见11结论".encode("utf-8"), "p.txt")
    detail = svc.get_session_detail(sess["id"])
    b0_id = detail["blocks"][0]["block_id"]

    # Inject a protected span at [3, 4) (the second '1')
    with tmp_db.connect() as conn:
        conn.execute(
            """
            UPDATE review_blocks
            SET protected_spans_json = ?
            WHERE session_id = ? AND block_id = ?
            """,
            (json.dumps([{"start": 3, "end": 4, "kind": "field"}]), sess["id"], b0_id),
        )

    # Deleting the duplicate '1' adjacent to protected span [3, 4) canonicalizes to deleting [2, 3)
    res = svc.manual_edit_block(sess["id"], b0_id, "参见1结论")
    assert res["changed"] is True
    assert res["block"]["text"] == "参见1结论"
    assert res["block"]["protected_spans"] == [{"start": 2, "end": 3, "kind": "field"}]

    # Attempting to edit the remaining protected '1' itself MUST raise BlockReadOnlyError
    with pytest.raises(BlockReadOnlyError):
        svc.manual_edit_block(sess["id"], b0_id, "参见2结论")


# ---------------------------------------------------------------------------
# 3. ReviewOrchestrator Tests (Offline Hard Lock, Hybrid, Retry, Cancel, Preview)
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_orchestrator_offline_only_and_lan_only_guards(
    tmp_db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(
        "app.engine.llm_reviewer.AsyncOpenAI",
        lambda *a, **kw: pytest.fail("AsyncOpenAI should never be constructed"),
    )
    cfg_offline = RuntimeConfig(data_dir=tmp_path, offline_only=True)
    svc = SessionService(tmp_db, cfg_offline)
    orch_offline = ReviewOrchestrator(tmp_db, cfg_offline)

    sess = svc.create_session_from_upload("测试部暑文本。".encode("utf-8"), "doc.txt")
    _insert_endpoint(tmp_db, cfg_offline, endpoint_id="ep_pub", base_url="https://api.openai.com/v1")

    with pytest.raises(OfflineModeViolationError):
        _ = [
            ev
            async for ev in orch_offline.run_review_stream(
                sess["id"], "default", "hybrid", endpoint_id="ep_pub"
            )
        ]

    # Offline review still works seamlessly when offline_only=True
    offline_events = [
        ev async for ev in orch_offline.run_review_stream(sess["id"], "default", "offline")
    ]
    assert offline_events[-1]["type"] == "done"
    assert offline_events[-1]["total_issues"] >= 1

    # LAN-only policy blocks public endpoint before starting review
    cfg_lan = RuntimeConfig(data_dir=tmp_path, lan_llm_only=True)
    orch_lan = ReviewOrchestrator(tmp_db, cfg_lan)
    with pytest.raises(LanPolicyViolationError):
        _ = [
            ev
            async for ev in orch_lan.run_review_stream(
                sess["id"], "default", "hybrid", endpoint_id="ep_pub"
            )
        ]


@pytest.mark.anyio
async def test_orchestrator_hybrid_desensitize_merge_partial_failure_and_retry_chunks(
    tmp_db: Database, tmp_path: Path
):
    cfg = RuntimeConfig(data_dir=tmp_path)
    profiles = ProfileRepository(tmp_db)
    profiles.upsert_desensitize_rule(
        name="客户名",
        match_type="exact",
        pattern="华星光电",
        category="CLIENT",
        is_active=True,
    )
    ep_id = _insert_endpoint(
        tmp_db,
        cfg,
        endpoint_id="ep_local",
        base_url="http://127.0.0.1:11434/v1",
        api_key="sk-local-secret-9999",
        max_chunk_chars=120,
        concurrency=1,
    )

    svc = SessionService(tmp_db, cfg)
    md_content = (
        "# 第一章 架构概述\n\n"
        "华星光电系统采用部暑方案，吞吐量达到 5000 TPS。\n\n"
        "# 第二章 性能压测\n\n"
        "华星光电平台实测负载为 500Mpa，吞吐量结论为 3200 TPS。\n"
    )
    sess = svc.create_session_from_upload(md_content.encode("utf-8"), "arch.md")
    detail0 = svc.get_session_detail(sess["id"])
    b_ch1 = detail0["blocks"][1]["block_id"]
    b_ch2 = detail0["blocks"][3]["block_id"]

    # First run: chunk 0 succeeds (agrees on "部暑"->"部署" + reports masked CLIENT),
    # chunk 1 fails, summary_check (-1) fails.
    seen_prompts_run1: list[str] = []

    def _run1_handler(kwargs: dict[str, Any], _idx: int) -> str:
        user_msg = kwargs["messages"][-1]["content"]
        seen_prompts_run1.append(user_msg)
        # Sensitive term MUST NEVER leak into LLM payload!
        assert "华星光电" not in user_msg
        if "跨章节数据" in user_msg:
            raise RuntimeError("summary timeout")
        if b_ch1 in user_msg:
            return json.dumps(
                [
                    {
                        "block_id": b_ch1,
                        "original_text": "部暑",
                        "suggested_text": "部署",
                        "category": "typo",
                        "severity": "error",
                        "reason": "[[CLIENT_01]]技术报告中应写作部署",
                    }
                ],
                ensure_ascii=False,
            )
        raise RuntimeError("chunk 1 network failure")

    client1 = _FakeOpenAIClient(_run1_handler)
    orch1 = ReviewOrchestrator(
        tmp_db,
        cfg,
        llm_reviewer_factory=lambda c: LlmReviewer(
            c, client_factory=lambda _ep: client1, max_retries=0
        ),
    )

    events1 = [
        ev
        async for ev in orch1.run_review_stream(
            sess["id"],
            "default",
            "hybrid",
            endpoint_id=ep_id,
            use_desensitize=True,
            summary_check=True,
        )
    ]
    assert events1[-1]["type"] == "done"
    assert any(ev["type"] == "chunk_error" and ev["chunk_index"] == 1 for ev in events1)
    assert any(ev["type"] == "chunk_error" and ev["chunk_index"] == -1 for ev in events1)

    detail1 = svc.get_session_detail(sess["id"])
    assert detail1["status"] == "partial_failed"
    failed_indices = {fc["chunk_index"] for fc in detail1["failed_chunks"]}
    assert failed_indices == {1, -1}

    # Verify desensitization restored in reason AND L1+L3 merged into source="hybrid"
    bushu_iss = next(i for i in detail1["issues"] if i["original_text"] == "部暑")
    assert bushu_iss["source"] == "hybrid"
    assert "华星光电" in bushu_iss["reason"]
    assert "[[CLIENT_01]]" not in bushu_iss["reason"]

    # Accept the chunk-0 issue before retrying chunk 1 & summary (-1)
    svc.accept_issue(sess["id"], bushu_iss["issue_id"])

    # Retry ONLY failed chunks [1, -1] (also testing default endpoint_id=None resolution!)
    seen_prompts_run2: list[str] = []

    def _run2_handler(kwargs: dict[str, Any], _idx: int) -> str:
        user_msg = kwargs["messages"][-1]["content"]
        seen_prompts_run2.append(user_msg)
        assert "华星光电" not in user_msg
        if "跨章节数据" in user_msg:
            return json.dumps(
                [
                    {
                        "block_id": b_ch2,
                        "original_text": "3200 TPS",
                        "suggested_text": "",
                        "category": "logic",
                        "severity": "warning",
                        "reason": "与第一章 5000 TPS 数据存在矛盾",
                    }
                ],
                ensure_ascii=False,
            )
        assert b_ch2 in user_msg
        assert b_ch1 not in user_msg
        return json.dumps(
            [
                {
                    "block_id": b_ch2,
                    "original_text": "Mpa",
                    "suggested_text": "MPa",
                    "category": "unit",
                    "severity": "error",
                    "reason": "压强单位大小写应为 MPa",
                }
            ],
            ensure_ascii=False,
        )

    client2 = _FakeOpenAIClient(_run2_handler)
    orch2 = ReviewOrchestrator(
        tmp_db,
        cfg,
        llm_reviewer_factory=lambda c: LlmReviewer(
            c, client_factory=lambda _ep: client2, max_retries=0
        ),
    )

    events2 = [
        ev
        async for ev in orch2.run_review_stream(
            sess["id"],
            "default",
            "hybrid",
            endpoint_id=None,
            use_desensitize=True,
            summary_check=False,  # -1 in retry_chunk_indices must still run summary check!
            retry_chunk_indices=[1, -1],
        )
    ]
    assert events2[-1]["type"] == "done"
    assert len(seen_prompts_run2) == 2

    detail2 = svc.get_session_detail(sess["id"])
    assert detail2["status"] == "reviewed"
    assert detail2["failed_chunks"] == []
    # Previously accepted issue on chunk 0 was NOT clobbered!
    bushu_after = next(i for i in detail2["issues"] if i["issue_id"] == bushu_iss["issue_id"])
    assert bushu_after["status"] == "accepted"
    # Existing pending L2 "Mpa" issue on chunk 1 merged with retried L3 -> hybrid
    mpa_after = next(i for i in detail2["issues"] if i["original_text"] == "Mpa")
    assert mpa_after["source"] == "hybrid"
    # New summary check logic issue persisted
    assert any(
        i["original_text"] == "3200 TPS" and i["category"] == "logic"
        for i in detail2["issues"]
    )


@pytest.mark.anyio
async def test_orchestrator_cancel_review_and_preview_desensitization(
    tmp_db: Database, tmp_path: Path
):
    cfg = RuntimeConfig(data_dir=tmp_path)
    profiles = ProfileRepository(tmp_db)
    profiles.upsert_desensitize_rule(
        name="项目代号",
        match_type="exact",
        pattern="天穹二期",
        category="PROJ",
        is_active=True,
    )
    ep_id = _insert_endpoint(
        tmp_db,
        cfg,
        endpoint_id="ep_cancel",
        base_url="http://127.0.0.1:11434/v1",
        max_chunk_chars=25,
        concurrency=1,
    )

    svc = SessionService(tmp_db, cfg)
    doc_text = "\n\n".join(
        [
            "天穹二期网关节点部署在 10.20.30.40 机房。",
            "天穹二期采用部暑机制，支持自动故障切换。",
            "天穹二期压测报告第三段说明。",
            "天穹二期压测报告第四段说明。",
        ]
    )
    sess = svc.create_session_from_upload(doc_text.encode("utf-8"), "proj.txt")

    orch_preview = ReviewOrchestrator(tmp_db, cfg)
    assert orch_preview.cancel_review(sess["id"]) is False

    preview = orch_preview.preview_desensitization(sess["id"])
    assert preview["total_hits"] >= 5
    assert any(m["original"] == "天穹二期" for m in preview["mappings"])
    assert any(m["original"] == "10.20.30.40" for m in preview["mappings"])
    assert all("天穹二期" not in item["masked_text"] for item in preview["items"])

    # Cooperative cancellation after first LLM chunk completes
    call_count = 0

    async def _slow_handler(_kwargs: dict[str, Any], idx: int) -> str:
        nonlocal call_count
        call_count += 1
        if idx > 0:
            await asyncio.sleep(5)
        return "[]"

    fake_client = _FakeOpenAIClient(_slow_handler)
    orch = ReviewOrchestrator(
        tmp_db,
        cfg,
        llm_reviewer_factory=lambda c: LlmReviewer(
            c, client_factory=lambda _ep: fake_client, max_retries=0
        ),
    )

    events: list[dict[str, Any]] = []
    async for ev in orch.run_review_stream(
        sess["id"], "default", "hybrid", endpoint_id=ep_id
    ):
        events.append(ev)
        if ev["type"] == "progress" and ev.get("stage") == "llm" and ev.get("completed") == 1:
            assert orch.cancel_review(sess["id"]) is True

    assert any(ev["type"] == "cancelled" for ev in events)
    assert events[-1]["type"] == "done"
    assert events[-1]["cancelled"] is True
    assert call_count < 4
    detail = svc.get_session_detail(sess["id"])
    assert detail["status"] == "cancelled"
    # L1 findings ("部暑") collected prior to cancel were still persisted
    assert any(i["original_text"] == "部暑" for i in detail["issues"])
    # Cancel event cleaned up after stream ends
    assert orch.cancel_review(sess["id"]) is False


@pytest.mark.anyio
async def test_docx_dual_coordinate_exports_ignore_and_straddling_manual_edit(
    tmp_db: Database, tmp_path: Path
):
    from app.documents.docx_parser import parse_docx
    from app.services.review_orchestrator import EndpointNotFoundError

    cfg = RuntimeConfig(data_dir=tmp_path)
    svc = SessionService(tmp_db, cfg)
    orch = ReviewOrchestrator(tmp_db, cfg)

    # No endpoints configured yet -> hybrid raises EndpointNotFoundError cleanly
    raw = build_sample_docx(
        tmp_path / "dual.docx",
        ["系统采用部暑方案，实测压力 500Mpa，功率 20kw。"],
    ).read_bytes()
    sess = svc.create_session_from_upload(raw, "dual.docx")

    with pytest.raises(EndpointNotFoundError):
        _ = [ev async for ev in orch.run_review_stream(sess["id"], "default", "hybrid")]

    # Undo/Redo at boundaries are clean no-ops
    assert svc.undo(sess["id"])["applied"] is False
    assert svc.redo(sess["id"])["applied"] is False

    # Run offline review
    events = [ev async for ev in orch.run_review_stream(sess["id"], "default", "offline")]
    assert events[-1]["type"] == "done"
    detail = svc.get_session_detail(sess["id"])

    # Accept "部暑" -> "部署" (length-preserving) & ignore "kw" -> leave "Mpa" pending
    bushu = next(i for i in detail["issues"] if i["original_text"] == "部暑")
    kw = next(i for i in detail["issues"] if i["original_text"] == "kw")
    svc.accept_issue(sess["id"], bushu["issue_id"])
    ign = svc.ignore_issue(sess["id"], kw["issue_id"])
    assert ign["issue"]["status"] == "ignored"
    assert ign["feedback"]["action"] == "ignored"

    # Also grow text before "Mpa" via manual edit so live offsets shift relative to orig offsets
    b0_id = detail["blocks"][0]["block_id"]
    cur_text = svc.get_session_detail(sess["id"])["blocks"][0]["text"]
    svc.manual_edit_block(sess["id"], b0_id, cur_text.replace("部署", "分布式部署"))

    # Verify Mode 1 (modified_docx): edited text present
    p1, _, _ = svc.export_session(sess["id"], "modified_docx")
    assert isinstance(p1, Path)
    parsed_m1 = parse_docx(p1)
    assert "分布式部署" in parsed_m1.blocks[0].text

    # Verify Mode 2 (commented_edited_docx): edited text + comments ONLY for remaining pending ("Mpa")
    p2, _, _ = svc.export_session(sess["id"], "commented_edited_docx")
    assert isinstance(p2, Path)
    parsed_m2 = parse_docx(p2)
    assert "分布式部署" in parsed_m2.blocks[0].text
    with zipfile.ZipFile(p2, "r") as zf:
        comments_xml_2 = zf.read("word/comments.xml").decode("utf-8")
        assert "Mpa" in comments_xml_2
        assert "部暑" not in comments_xml_2
        assert "kw" not in comments_xml_2

    # Verify Mode 3 (commented_original_docx): original text untouched + comments for accepted & pending (not ignored)
    p3, _, _ = svc.export_session(sess["id"], "commented_original_docx")
    assert isinstance(p3, Path)
    parsed_m3 = parse_docx(p3)
    assert parsed_m3.blocks[0].text == "系统采用部暑方案，实测压力 500Mpa，功率 20kw。"
    with zipfile.ZipFile(p3, "r") as zf:
        comments_xml_3 = zf.read("word/comments.xml").decode("utf-8")
        assert "部暑" in comments_xml_3
        assert "Mpa" in comments_xml_3
        assert "kw" not in comments_xml_3

    # Disjoint manual edits on both sides of a protected span succeed without touching the span
    straddle_sess = svc.create_session_from_upload("甲[FIELD]乙".encode("utf-8"), "s.txt")
    sb0 = svc.get_session_detail(straddle_sess["id"])["blocks"][0]["block_id"]
    with tmp_db.connect() as conn:
        conn.execute(
            """
            UPDATE review_blocks
            SET protected_spans_json = ?
            WHERE session_id = ? AND block_id = ?
            """,
            (json.dumps([{"start": 1, "end": 8, "kind": "field"}]), straddle_sess["id"], sb0),
        )
    res_straddle = svc.manual_edit_block(straddle_sess["id"], sb0, "丙丁[FIELD]戊")
    assert res_straddle["block"]["text"] == "丙丁[FIELD]戊"
    assert res_straddle["block"]["protected_spans"] == [
        {"start": 2, "end": 9, "kind": "field"}
    ]
    assert res_straddle["block"]["text"][2:9] == "[FIELD]"
    # Undo both hunks restores original text and protected span cleanly
    while svc.get_session_detail(straddle_sess["id"])["can_undo"]:
        svc.undo(straddle_sess["id"])
    reverted = svc.get_session_detail(straddle_sess["id"])["blocks"][0]
    assert reverted["text"] == "甲[FIELD]乙"
    assert reverted["protected_spans"] == [{"start": 1, "end": 8, "kind": "field"}]


@pytest.mark.anyio
async def test_orchestrator_external_task_cancellation_resets_reviewing_status(
    tmp_db: Database, tmp_path: Path
):
    cfg = RuntimeConfig(data_dir=tmp_path)
    ep_id = _insert_endpoint(
        tmp_db,
        cfg,
        endpoint_id="ep_ext_cancel",
        base_url="http://127.0.0.1:11434/v1",
        max_chunk_chars=200,
        concurrency=1,
    )
    svc = SessionService(tmp_db, cfg)
    sess = svc.create_session_from_upload("这是一段测试文本，等待外部取消。".encode("utf-8"), "ext.txt")

    entered = asyncio.Event()

    async def _blocking_handler(_kwargs: dict[str, Any], _idx: int) -> str:
        entered.set()
        await asyncio.sleep(10)
        return "[]"

    fake_client = _FakeOpenAIClient(_blocking_handler)
    orch = ReviewOrchestrator(
        tmp_db,
        cfg,
        llm_reviewer_factory=lambda c: LlmReviewer(
            c, client_factory=lambda _ep: fake_client, max_retries=0
        ),
    )

    async def _consume() -> None:
        async for _ev in orch.run_review_stream(
            sess["id"], "default", "hybrid", endpoint_id=ep_id
        ):
            pass

    task = asyncio.create_task(_consume())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert orch.cancel_review(sess["id"]) is False
    detail = svc.get_session_detail(sess["id"])
    assert detail["status"] == "cancelled"


@pytest.mark.anyio
async def test_recheck_then_undo_redo_syncs_new_issues_and_accept_issue_guards_text_mismatch(
    tmp_db: Database, tmp_path: Path
):
    cfg = RuntimeConfig(data_dir=tmp_path)
    svc = SessionService(tmp_db, cfg)
    orch = ReviewOrchestrator(tmp_db, cfg)

    orig_text = "系统采用方案，实测 500Mpa。"
    sess = svc.create_session_from_upload(orig_text.encode("utf-8"), "recheck_undo.txt")
    events = [ev async for ev in orch.run_review_stream(sess["id"], "default", "offline")]
    assert events[-1]["type"] == "done"

    detail0 = svc.get_session_detail(sess["id"])
    b0_id = detail0["blocks"][0]["block_id"]

    # Manual edit grows prefix ("系统" -> "分布式并法系统", +5) and introduces "并法" inside edited span,
    # shifting downstream "Mpa" right by +5.
    edited_text = "分布式并法系统采用方案，实测 500Mpa。"
    svc.manual_edit_block(sess["id"], b0_id, edited_text)

    # Recheck deletes old pending offline issues and inserts brand-new issue_ids NOT in op snapshots.
    rechecked = svc.recheck_block(sess["id"], b0_id)
    bingfa_new = next(i for i in rechecked if i.original_text == "并法")
    mpa_new = next(i for i in rechecked if i.original_text == "Mpa")
    assert edited_text[bingfa_new.start_offset : bingfa_new.end_offset] == "并法"
    assert edited_text[mpa_new.start_offset : mpa_new.end_offset] == "Mpa"
    assert bingfa_new.orig_start_offset is None and mpa_new.orig_start_offset is None

    # Also add an un-snapshotted paragraph-level issue on the edited text.
    with tmp_db.connect() as conn:
        conn.execute(
            """
            INSERT INTO review_issues (
                issue_id, session_id, block_id, start_offset, end_offset,
                orig_start_offset, orig_end_offset, original_text, suggested_text,
                category, severity, source, reason, status, is_paragraph_level,
                confidence, rule_code
            )
            VALUES (?, ?, ?, 0, ?, NULL, NULL, ?, '', 'logic', 'info', 'llm', '段落建议', 'pending', 1, 0.7, 'llm_review')
            """,
            ("iss_para_after", sess["id"], b0_id, len(edited_text), edited_text),
        )

    # Undo reverts block text back to orig_text (len 16):
    # - un-snapshotted downstream "Mpa" MUST shift back by -5 to match orig_text[start:end] == "Mpa"
    # - un-snapshotted "并法" (inside reverted edit span) MUST become superseded with in-bounds offsets
    # - un-snapshotted paragraph-level issue MUST clamp to (0, len(orig_text))
    # - orig_start_offset/orig_end_offset remain untouched (None)
    undo_res = svc.undo(sess["id"])
    assert undo_res["applied"] is True
    detail_after_undo = svc.get_session_detail(sess["id"])
    b0_after_undo = detail_after_undo["blocks"][0]["text"]
    assert b0_after_undo == orig_text

    mpa_after_undo = next(
        i for i in detail_after_undo["issues"] if i["issue_id"] == mpa_new.issue_id
    )
    bingfa_after_undo = next(
        i for i in detail_after_undo["issues"] if i["issue_id"] == bingfa_new.issue_id
    )
    para_after_undo = next(
        i for i in detail_after_undo["issues"] if i["issue_id"] == "iss_para_after"
    )
    assert mpa_after_undo["status"] == "pending"
    assert (
        b0_after_undo[mpa_after_undo["start_offset"] : mpa_after_undo["end_offset"]] == "Mpa"
    )
    assert mpa_after_undo["orig_start_offset"] is None
    assert bingfa_after_undo["status"] == "superseded"
    assert 0 <= bingfa_after_undo["start_offset"] <= bingfa_after_undo["end_offset"] <= len(orig_text)
    assert (para_after_undo["start_offset"], para_after_undo["end_offset"]) == (0, len(orig_text))

    # Redo re-applies edited_text:
    # - downstream "Mpa" shifts forward by +5 back to exact "Mpa" in edited_text
    # - paragraph-level issue updates back to (0, len(edited_text))
    redo_res = svc.redo(sess["id"])
    assert redo_res["applied"] is True
    detail_after_redo = svc.get_session_detail(sess["id"])
    b0_after_redo = detail_after_redo["blocks"][0]["text"]
    assert b0_after_redo == edited_text

    mpa_after_redo = next(
        i for i in detail_after_redo["issues"] if i["issue_id"] == mpa_new.issue_id
    )
    para_after_redo = next(
        i for i in detail_after_redo["issues"] if i["issue_id"] == "iss_para_after"
    )
    assert mpa_after_redo["status"] == "pending"
    assert (
        b0_after_redo[mpa_after_redo["start_offset"] : mpa_after_redo["end_offset"]] == "Mpa"
    )
    assert (para_after_redo["start_offset"], para_after_redo["end_offset"]) == (0, len(edited_text))

    # Accepting the synced "Mpa" issue succeeds cleanly
    svc.accept_issue(sess["id"], mpa_new.issue_id)
    assert "500MPa" in svc.get_session_detail(sess["id"])["blocks"][0]["text"]

    # Direct accept_issue text-mismatch guard: drifted pending issue raises ValueError without mutating text
    with tmp_db.connect() as conn:
        conn.execute(
            """
            INSERT INTO review_issues (
                issue_id, session_id, block_id, start_offset, end_offset,
                orig_start_offset, orig_end_offset, original_text, suggested_text,
                category, severity, source, reason, status, is_paragraph_level,
                confidence, rule_code
            )
            VALUES (?, ?, ?, 0, 3, 0, 3, 'Mpa', 'MPa', 'unit', 'error', 'hard_rule', '漂移测试', 'pending', 0, 0.9, 'unit_casing')
            """,
            ("iss_drifted", sess["id"], b0_id),
        )
    text_before_drift_attempt = svc.get_session_detail(sess["id"])["blocks"][0]["text"]
    with pytest.raises(ValueError, match="does not match current block text"):
        svc.accept_issue(sess["id"], "iss_drifted")
    assert svc.get_session_detail(sess["id"])["blocks"][0]["text"] == text_before_drift_attempt


@pytest.mark.anyio
async def test_ignore_and_whitelist_reject_non_pending_issues_without_duplicate_feedback(
    tmp_db: Database, tmp_path: Path
):
    cfg = RuntimeConfig(data_dir=tmp_path)
    svc = SessionService(tmp_db, cfg)
    orch = ReviewOrchestrator(tmp_db, cfg)

    raw = build_sample_docx(
        tmp_path / "status_guard.docx",
        ["系统采用部暑方案，峰值 500Mpa，功率 20kw。"],
    ).read_bytes()
    sess = svc.create_session_from_upload(raw, "status_guard.docx")
    events = [ev async for ev in orch.run_review_stream(sess["id"], "default", "offline")]
    assert events[-1]["type"] == "done"

    detail = svc.get_session_detail(sess["id"])
    b0_id = detail["blocks"][0]["block_id"]
    bushu = next(i for i in detail["issues"] if i["original_text"] == "部暑")
    mpa = next(i for i in detail["issues"] if i["original_text"] == "Mpa")
    kw = next(i for i in detail["issues"] if i["original_text"] == "kw")

    # 1. Accepted issue: ignore_issue & whitelist_issue MUST raise ValueError and preserve accepted status
    svc.accept_issue(sess["id"], bushu["issue_id"])
    with tmp_db.connect() as conn:
        fb_after_accept = int(
            conn.execute("SELECT COUNT(*) FROM feedback_events WHERE session_id = ?", (sess["id"],)).fetchone()[0]
        )
    with pytest.raises(ValueError, match="status is 'accepted'"):
        svc.ignore_issue(sess["id"], bushu["issue_id"])
    with pytest.raises(ValueError, match="status is 'accepted'"):
        svc.whitelist_issue(sess["id"], bushu["issue_id"])

    # 2. Ignored issue: repeated ignore_issue & whitelist_issue MUST raise ValueError (no duplicate feedback)
    svc.ignore_issue(sess["id"], kw["issue_id"])
    with tmp_db.connect() as conn:
        fb_after_ignore = int(
            conn.execute("SELECT COUNT(*) FROM feedback_events WHERE session_id = ?", (sess["id"],)).fetchone()[0]
        )
    assert fb_after_ignore == fb_after_accept + 1
    with pytest.raises(ValueError, match="status is 'ignored'"):
        svc.ignore_issue(sess["id"], kw["issue_id"])
    with pytest.raises(ValueError, match="status is 'ignored'"):
        svc.whitelist_issue(sess["id"], kw["issue_id"])

    # 3. Superseded issue: manual edit overlaps "Mpa" -> superseded -> ignore/whitelist MUST reject
    cur_text = svc.get_session_detail(sess["id"])["blocks"][0]["text"]
    svc.manual_edit_block(sess["id"], b0_id, cur_text.replace("500Mpa", "600千帕"))
    mpa_sup = next(
        i for i in svc.get_session_detail(sess["id"])["issues"] if i["issue_id"] == mpa["issue_id"]
    )
    assert mpa_sup["status"] == "superseded"
    with pytest.raises(ValueError, match="status is 'superseded'"):
        svc.ignore_issue(sess["id"], mpa["issue_id"])
    with pytest.raises(ValueError, match="status is 'superseded'"):
        svc.whitelist_issue(sess["id"], mpa["issue_id"])

    # Verify zero extra feedback rows were written and accepted "部暑" stayed accepted
    with tmp_db.connect() as conn:
        fb_final = int(
            conn.execute("SELECT COUNT(*) FROM feedback_events WHERE session_id = ?", (sess["id"],)).fetchone()[0]
        )
    assert fb_final == fb_after_ignore
    bushu_final = next(
        i for i in svc.get_session_detail(sess["id"])["issues"] if i["issue_id"] == bushu["issue_id"]
    )
    assert bushu_final["status"] == "accepted"


@pytest.mark.anyio
async def test_superseded_concurrent_review_stream_does_not_clobber_replacement_stream(
    tmp_db: Database, tmp_path: Path
):
    cfg = RuntimeConfig(data_dir=tmp_path)
    ep_id = _insert_endpoint(
        tmp_db,
        cfg,
        endpoint_id="ep_race",
        base_url="http://127.0.0.1:11434/v1",
        max_chunk_chars=200,
        concurrency=1,
    )
    svc = SessionService(tmp_db, cfg)
    sess = svc.create_session_from_upload("系统采用部暑方案，实测 500Mpa。".encode("utf-8"), "race.txt")
    b0_id = svc.get_session_detail(sess["id"])["blocks"][0]["block_id"]

    # Scenario A: Stream 1 blocks in LLM; Stream 2 supersedes Stream 1 and finishes with a distinct
    # LLM finding; Stream 1 then drains its cancellation without clobbering Stream 2's status/issues.
    stream1_in_llm = asyncio.Event()
    allow_stream1_finish = asyncio.Event()
    call_idx = 0

    async def _racing_handler(_kwargs: dict[str, Any], _idx: int) -> str:
        nonlocal call_idx
        my_call = call_idx
        call_idx += 1
        if my_call == 0:
            # Stream 1's LLM call blocks until Stream 2 starts
            stream1_in_llm.set()
            await allow_stream1_finish.wait()
            return "[]"
        # Stream 2's LLM call returns a distinctive issue immediately
        return json.dumps(
            [
                {
                    "block_id": b0_id,
                    "original_text": "方案",
                    "suggested_text": "架构方案",
                    "category": "grammar",
                    "severity": "info",
                    "reason": "来自新审校流的唯一意见",
                }
            ],
            ensure_ascii=False,
        )

    fake_client = _FakeOpenAIClient(_racing_handler)
    orch = ReviewOrchestrator(
        tmp_db,
        cfg,
        llm_reviewer_factory=lambda c: LlmReviewer(
            c, client_factory=lambda _ep: fake_client, max_retries=0
        ),
    )

    stream1_events: list[dict[str, Any]] = []

    async def _run_stream1() -> None:
        async for ev in orch.run_review_stream(
            sess["id"], "default", "hybrid", endpoint_id=ep_id
        ):
            stream1_events.append(ev)

    task1 = asyncio.create_task(_run_stream1())
    await stream1_in_llm.wait()

    # Stream 2 starts and supersedes Stream 1, finishing completely while Stream 1 drains.
    stream2_events = [
        ev
        async for ev in orch.run_review_stream(
            sess["id"], "default", "hybrid", endpoint_id=ep_id
        )
    ]
    assert stream2_events[-1]["type"] == "done"
    assert stream2_events[-1]["status"] == "reviewed"

    allow_stream1_finish.set()
    await task1
    assert stream1_events[-1]["type"] == "done"
    assert stream1_events[-1]["cancelled"] is True

    # DB MUST reflect Stream 2's completed state, NOT Stream 1's cancelled cleanup!
    detail = svc.get_session_detail(sess["id"])
    assert detail["status"] == "reviewed"
    assert any(i["reason"] == "来自新审校流的唯一意见" for i in detail["issues"])

    # Scenario B: Superseded stream crashing with CancelledError while Stream 2 is still reviewing
    # MUST NOT flip review_sessions.status from 'reviewing' to 'cancelled'.
    s1_entered = asyncio.Event()
    s2_entered = asyncio.Event()
    s2_release = asyncio.Event()
    call_idx_b = 0

    async def _cancel_race_handler(_kwargs: dict[str, Any], _idx: int) -> str:
        nonlocal call_idx_b
        my_call = call_idx_b
        call_idx_b += 1
        if my_call == 0:
            s1_entered.set()
            await asyncio.sleep(10)
            return "[]"
        s2_entered.set()
        await s2_release.wait()
        return "[]"

    fake_client_b = _FakeOpenAIClient(_cancel_race_handler)
    orch_b = ReviewOrchestrator(
        tmp_db,
        cfg,
        llm_reviewer_factory=lambda c: LlmReviewer(
            c, client_factory=lambda _ep: fake_client_b, max_retries=0
        ),
    )

    async def _consume_b() -> list[dict[str, Any]]:
        return [
            ev
            async for ev in orch_b.run_review_stream(
                sess["id"], "default", "hybrid", endpoint_id=ep_id
            )
        ]

    t1 = asyncio.create_task(_consume_b())
    await s1_entered.wait()
    t2 = asyncio.create_task(_consume_b())
    await s2_entered.wait()

    # Externally cancel superseded t1 while t2 is actively reviewing
    t1.cancel()
    await asyncio.gather(t1, return_exceptions=True)

    # t2 is still actively reviewing — status MUST still be 'reviewing'
    assert svc.get_session_detail(sess["id"])["status"] == "reviewing"

    s2_release.set()
    t2_events = await t2
    assert t2_events[-1]["status"] == "reviewed"
    assert svc.get_session_detail(sess["id"])["status"] == "reviewed"


@pytest.mark.anyio
async def test_orchestrator_aclose_mid_review_and_retry_cancels_workers_and_resets_status(
    tmp_db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cfg = RuntimeConfig(data_dir=tmp_path)
    ep_id = _insert_endpoint(
        tmp_db,
        cfg,
        endpoint_id="ep_aclose",
        base_url="http://127.0.0.1:11434/v1",
        max_chunk_chars=25,
        concurrency=2,
    )
    svc = SessionService(tmp_db, cfg)
    doc_text = "\n\n".join(
        [
            "第一段工程测试内容，用于验证分块零立即返回。",
            "第二段工程测试内容，用于模拟正在运行中的大模型任务。",
            "第三段工程测试内容，用于验证取消后不会继续后台执行。",
        ]
    )
    sess = svc.create_session_from_upload(doc_text.encode("utf-8"), "aclose.txt")

    # 1. Full hybrid review (Path B): close generator via aclose() mid-stream after chunk 0 yields
    #    while chunk 1 worker is actively blocked in LLM request.
    worker2_started = asyncio.Event()
    worker2_cancelled = asyncio.Event()

    async def _blocking_second_chunk(_kwargs: dict[str, Any], idx: int) -> str:
        if idx == 0:
            return "[]"
        worker2_started.set()
        try:
            await asyncio.sleep(10)
            return "[]"
        except asyncio.CancelledError:
            worker2_cancelled.set()
            raise

    fake_client = _FakeOpenAIClient(_blocking_second_chunk)
    orch = ReviewOrchestrator(
        tmp_db,
        cfg,
        llm_reviewer_factory=lambda c: LlmReviewer(
            c, client_factory=lambda _ep: fake_client, max_retries=0
        ),
    )

    gen = orch.run_review_stream(sess["id"], "default", "hybrid", endpoint_id=ep_id)
    captured_event: asyncio.Event | None = None
    while True:
        ev = await anext(gen)
        if ev["type"] == "issues" and ev.get("stage") == "llm":
            captured_event = orch._cancel_events.get(sess["id"])
            break

    assert captured_event is not None
    assert not captured_event.is_set()
    await asyncio.wait_for(worker2_started.wait(), timeout=2.0)
    assert svc.get_session_detail(sess["id"])["status"] == "reviewing"

    # Simulate Starlette/client SSE disconnect calling await gen.aclose() directly
    await gen.aclose()

    assert captured_event.is_set()
    await asyncio.wait_for(worker2_cancelled.wait(), timeout=2.0)
    assert sess["id"] not in orch._cancel_events
    assert orch.cancel_review(sess["id"]) is False
    assert svc.get_session_detail(sess["id"])["status"] == "cancelled"

    # 2. Targeted failed-chunk retry (Path A): aclose() mid-retry also cancels workers & resets status
    retry_worker2_started = asyncio.Event()
    retry_worker2_cancelled = asyncio.Event()

    async def _retry_handler(_kwargs: dict[str, Any], idx: int) -> str:
        if idx == 0:
            return "[]"
        retry_worker2_started.set()
        try:
            await asyncio.sleep(10)
            return "[]"
        except asyncio.CancelledError:
            retry_worker2_cancelled.set()
            raise

    retry_client = _FakeOpenAIClient(_retry_handler)
    orch_retry = ReviewOrchestrator(
        tmp_db,
        cfg,
        llm_reviewer_factory=lambda c: LlmReviewer(
            c, client_factory=lambda _ep: retry_client, max_retries=0
        ),
    )
    retry_gen = orch_retry.run_review_stream(
        sess["id"],
        "default",
        "hybrid",
        endpoint_id=ep_id,
        retry_chunk_indices=[0, 1],
    )
    retry_cancel_event: asyncio.Event | None = None
    while True:
        ev = await anext(retry_gen)
        if ev["type"] == "issues" and ev.get("stage") == "llm_retry":
            retry_cancel_event = orch_retry._cancel_events.get(sess["id"])
            break

    assert retry_cancel_event is not None
    await asyncio.wait_for(retry_worker2_started.wait(), timeout=2.0)
    await retry_gen.aclose()

    assert retry_cancel_event.is_set()
    await asyncio.wait_for(retry_worker2_cancelled.wait(), timeout=2.0)
    assert sess["id"] not in orch_retry._cancel_events
    assert svc.get_session_detail(sess["id"])["status"] == "cancelled"

    # 3. Initial status UPDATE failure must NOT leak _cancel_events[session_id]
    orch_fail = ReviewOrchestrator(tmp_db, cfg)
    real_connect = tmp_db.connect
    connect_calls = 0

    def _failing_on_status_update():
        nonlocal connect_calls
        connect_calls += 1
        # Call 1 loads session & blocks, Call 2 is ProfileRepository.get_profile -> Call 3 is status UPDATE
        if connect_calls == 3:
            raise RuntimeError("simulated sqlite failure on initial status UPDATE")
        return real_connect()

    monkeypatch.setattr(tmp_db, "connect", _failing_on_status_update)
    fail_gen = orch_fail.run_review_stream(sess["id"], "default", "offline")
    with pytest.raises(RuntimeError, match="simulated sqlite failure"):
        await anext(fail_gen)
    monkeypatch.undo()
    assert sess["id"] not in orch_fail._cancel_events
    assert orch_fail.cancel_review(sess["id"]) is False


@pytest.mark.anyio
async def test_sse_stream_endpoint_early_disconnect_cancels_review_and_workers(tmp_path: Path):
    from app.main import create_app

    cfg = RuntimeConfig(data_dir=tmp_path)
    app = create_app(cfg)
    db: Database = app.state.db
    ep_id = _insert_endpoint(
        db,
        cfg,
        endpoint_id="ep_sse_drop",
        base_url="http://127.0.0.1:11434/v1",
        max_chunk_chars=25,
        concurrency=2,
        timeout_sec=30,
    )
    svc: SessionService = app.state.session_service
    sess = svc.create_session_from_upload(
        "第一段文本内容用于SSE测试。\n\n第二段文本内容用于模拟客户端断开连接。".encode("utf-8"),
        "sse_drop.txt",
    )

    worker_started = asyncio.Event()
    worker_cancelled = asyncio.Event()

    async def _slow_llm(_kwargs: dict[str, Any], idx: int) -> str:
        if idx == 0:
            return "[]"
        worker_started.set()
        try:
            await asyncio.sleep(30)
            return "[]"
        except asyncio.CancelledError:
            worker_cancelled.set()
            raise

    fake_client = _FakeOpenAIClient(_slow_llm)
    orchestrator = ReviewOrchestrator(
        db,
        cfg,
        llm_reviewer_factory=lambda c: LlmReviewer(
            c, client_factory=lambda _ep: fake_client, max_retries=0
        ),
    )
    cancel_calls: list[str] = []
    orig_cancel = orchestrator.cancel_review

    def _tracked_cancel(sid: str) -> bool:
        cancel_calls.append(sid)
        return orig_cancel(sid)

    orchestrator.cancel_review = _tracked_cancel  # type: ignore[method-assign]
    app.state.review_orchestrator = orchestrator

    req_body = json.dumps({"mode": "hybrid", "endpoint_id": ep_id}).encode("utf-8")
    llm_frame_sent = asyncio.Event()
    sent_messages: list[dict[str, Any]] = []
    request_sent = False

    async def _receive() -> dict[str, Any]:
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": req_body, "more_body": False}
        # Wait until chunk 0 SSE frame is flushed and chunk 1 worker is in-flight,
        # then simulate browser tab switch / close (ASGI http.disconnect).
        await asyncio.wait_for(llm_frame_sent.wait(), timeout=2.0)
        await asyncio.wait_for(worker_started.wait(), timeout=2.0)
        return {"type": "http.disconnect"}

    async def _send(message: dict[str, Any]) -> None:
        sent_messages.append(message)
        if message.get("type") == "http.response.body":
            chunk = message.get("body", b"").decode("utf-8", errors="ignore")
            if '"stage": "llm"' in chunk:
                llm_frame_sent.set()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": f"/api/v1/sessions/{sess['id']}/review/stream",
        "raw_path": f"/api/v1/sessions/{sess['id']}/review/stream".encode("ascii"),
        "query_string": b"",
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(req_body)).encode("ascii")),
        ],
        "client": ("127.0.0.1", 54321),
        "server": ("testserver", 80),
    }

    await asyncio.wait_for(app(scope, _receive, _send), timeout=5.0)

    assert any(
        m.get("type") == "http.response.start" and m.get("status") == 200
        for m in sent_messages
    )
    assert sess["id"] in cancel_calls
    await asyncio.wait_for(worker_cancelled.wait(), timeout=2.0)
    assert sess["id"] not in orchestrator._cancel_events
    assert svc.get_session_detail(sess["id"])["status"] == "cancelled"


def test_batch_accept_excludes_confused_concept_and_heuristic_lexicon_rules(
    tmp_db: Database, tmp_path: Path
):
    """Task 2 & Review Focus #5: batch_accept_high_confidence accepts only deterministic rules,
    corroborated hybrid issues, and dual-evidence (>= 0.90) real-word homophones while leaving
    confused_concept and single-source heuristic rules pending and in skipped_issue_ids."""
    from app.services.session_service import (
        _BATCH_EXCLUDED_CATEGORIES,
        _BATCH_EXCLUDED_RULE_CODES,
        is_issue_batch_acceptable,
    )

    assert "confused_concept" in _BATCH_EXCLUDED_CATEGORIES
    assert {
        "lexicon_indoc_homophone",
        "lexicon_indoc_fuzzy_pinyin",
        "lexicon_fuzzy_pinyin",
        "lexicon_edit_distance",
        "offline_csc_homophone",
    }.issubset(_BATCH_EXCLUDED_RULE_CODES)

    cfg = RuntimeConfig(data_dir=tmp_path)
    svc = SessionService(tmp_db, cfg)

    text = (
        "压力500Mpa,采用部暑架构、微服组件和电极屠夫工艺；"
        "并发概念、堆用叹测器、堆用堂测器、部素架构、微服组健、测试错字及单证神志保留。"
    )
    sess = svc.create_session_from_upload(text.encode("utf-8"), "batch_contract.txt")
    detail = svc.get_session_detail(sess["id"])
    b0_id = detail["blocks"][0]["block_id"]

    # Helper to compute exact non-overlapping offsets inside `text`.
    def _span(needle: str) -> tuple[int, int]:
        s = text.index(needle)
        return s, s + len(needle)

    issue_specs = [
        # --- MUST BE ACCEPTED (5 deterministic / corroborated / dual-evidence items) ---
        ("iss_unit", "Mpa", "MPa", "unit", "error", "hard_rule", 0.95, "unit_casing"),
        ("iss_punct", ",", "，", "punctuation", "warning", "hard_rule", 0.92, "ascii_punct_in_zh"),
        ("iss_domain_typo", "部暑", "部署", "typo", "error", "lexicon", 0.98, "domain_confusion_typo"),
        ("iss_hybrid", "微服组件", "微服务组件", "typo", "error", "hybrid", 0.96, "lexicon_indoc_homophone,llm_review"),
        ("iss_rw_dual", "屠夫", "涂敷", "typo", "warning", "lexicon", 0.90, "lexicon_real_word_homophone"),
        # --- MUST BE EXCLUDED (stay pending + appear in skipped_issue_ids) ---
        ("iss_confused", "并发", "并行", "confused_concept", "warning", "lexicon", 0.88, "domain_confused_concept"),
        ("iss_indoc_homo", "堆用叹测器", "堆用探测器", "typo", "warning", "lexicon", 0.82, "lexicon_indoc_homophone"),
        ("iss_indoc_homo_hi", "堆用堂测器", "堆用探测器", "typo", "warning", "lexicon", 0.90, "lexicon_indoc_fuzzy_pinyin"),
        ("iss_fuzzy_hi", "部素架构", "部署架构", "typo", "warning", "lexicon", 0.86, "lexicon_fuzzy_pinyin"),
        ("iss_edit_dist", "微服组健", "微服务组件", "typo", "warning", "lexicon", 0.88, "lexicon_edit_distance"),
        ("iss_csc", "错字", "措辞", "typo", "warning", "lexicon", 0.92, "offline_csc_homophone"),
        ("iss_rw_single", "神志", "甚至", "typo", "warning", "lexicon", 0.86, "lexicon_real_word_homophone"),
    ]

    with tmp_db.connect() as conn:
        for iss_id, orig, sugg, cat, sev, src, conf, rcode in issue_specs:
            s, e = _span(orig)
            conn.execute(
                """
                INSERT INTO review_issues (
                    issue_id, session_id, block_id, start_offset, end_offset,
                    orig_start_offset, orig_end_offset, original_text, suggested_text,
                    category, severity, source, reason, status, is_paragraph_level,
                    confidence, rule_code
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?)
                """,
                (iss_id, sess["id"], b0_id, s, e, s, e, orig, sugg, cat, sev, src, "测试", conf, rcode),
            )

    # Verify direct predicate matches batch execution expectations 1:1
    before_detail = svc.get_session_detail(sess["id"])
    from app.models.schemas import DocumentBlock, ReviewIssue

    blk_obj = DocumentBlock.model_validate(before_detail["blocks"][0])
    issues_by_id = {
        i["issue_id"]: ReviewIssue.model_validate(i) for i in before_detail["issues"]
    }
    expected_accepted = {
        "iss_unit",
        "iss_punct",
        "iss_domain_typo",
        "iss_hybrid",
        "iss_rw_dual",
    }
    expected_skipped = {
        "iss_confused",
        "iss_indoc_homo",
        "iss_indoc_homo_hi",
        "iss_fuzzy_hi",
        "iss_edit_dist",
        "iss_csc",
        "iss_rw_single",
    }
    for iss_id in expected_accepted:
        assert is_issue_batch_acceptable(issues_by_id[iss_id], blk_obj, 0.85) is True
    for iss_id in expected_skipped:
        assert is_issue_batch_acceptable(issues_by_id[iss_id], blk_obj, 0.85) is False

    # Read-only block & protected-span overlap are also rejected by predicate
    ro_blk = blk_obj.model_copy(update={"editable": False})
    assert is_issue_batch_acceptable(issues_by_id["iss_unit"], ro_blk, 0.85) is False
    unit_iss = issues_by_id["iss_unit"]
    prot_blk = blk_obj.model_copy(
        update={"protected_spans": [ProtectedSpan(start=unit_iss.start_offset, end=unit_iss.end_offset, kind="field")]}
    )
    assert is_issue_batch_acceptable(unit_iss, prot_blk, 0.85) is False

    # Execute batch accept and verify DB mutations
    res = svc.batch_accept_high_confidence(sess["id"], min_confidence=0.85)
    assert res["accepted_count"] == len(expected_accepted)
    assert set(res["accepted_issue_ids"]) == expected_accepted
    assert set(res["skipped_issue_ids"]) == expected_skipped

    after_detail = svc.get_session_detail(sess["id"])
    status_by_id = {i["issue_id"]: i["status"] for i in after_detail["issues"]}
    for iss_id in expected_accepted:
        assert status_by_id[iss_id] == "accepted"
    for iss_id in expected_skipped:
        assert status_by_id[iss_id] == "pending"

    final_text = after_detail["blocks"][0]["text"]
    assert final_text == (
        "压力500MPa，采用部署架构、微服务组件和电极涂敷工艺；"
        "并发概念、堆用叹测器、堆用堂测器、部素架构、微服组健、测试错字及单证神志保留。"
    )
