from __future__ import annotations

import asyncio
import sys
import threading
import tomllib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import RuntimeConfig
from app.corpus.repository import CorpusRepository
from app.engine.csc_checker import (
    CSC_RULE_CODE,
    CscChecker,
    CscTokenPrediction,
    is_phonetic_or_visual_confusable,
)
from app.engine.merger import merge_issues
from app.main import create_app
from app.models.schemas import DraftIssue, ProtectedSpan, RuntimeStatus
from app.services.review_orchestrator import ReviewOrchestrator
from app.services.session_service import SessionService
from tests.helpers import make_block


def _make_single_char_runner(
    replacements: dict[str, tuple[str, float, float]],
    *,
    calls_log: list[list[str]] | None = None,
    on_call: Any = None,
):
    """Build a deterministic fake batch CSC runner keyed by substring/character rules.

    ``replacements`` maps ``needle`` (e.g. ``"规订"`` or ``"订"``) to
    ``(replacement_sub, pred_prob, orig_prob)`` of the same length.
    """

    def _runner(segments: list[str]) -> list[list[CscTokenPrediction]]:
        if calls_log is not None:
            calls_log.append(list(segments))
        if on_call is not None:
            on_call(segments)

        batch_preds: list[list[CscTokenPrediction]] = []
        for seg in segments:
            preds: list[CscTokenPrediction] = []
            for needle, (target, pred_prob, orig_prob) in replacements.items():
                assert len(needle) == len(target)
                start = 0
                while True:
                    idx = seg.find(needle, start)
                    if idx < 0:
                        break
                    for rel, (orig_ch, pred_ch) in enumerate(zip(needle, target, strict=True)):
                        if orig_ch != pred_ch:
                            preds.append(
                                CscTokenPrediction(
                                    char_index=idx + rel,
                                    orig_char=orig_ch,
                                    pred_char=pred_ch,
                                    pred_prob=pred_prob,
                                    orig_prob=orig_prob,
                                )
                            )
                    start = idx + 1
            batch_preds.append(preds)
        return batch_preds

    return _runner


# ---------------------------------------------------------------------------
# Case 1: Graceful degradation & /api/v1/health reporting (Review Focus #5.1)
# ---------------------------------------------------------------------------


def test_csc_graceful_degradation_missing_deps_missing_dir_and_health(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Default model dir absent -> never created, is_ready() == False, check() == []
    cfg = RuntimeConfig(data_dir=tmp_path)
    default_dir = tmp_path / "models" / "macbert4csc"
    checker = CscChecker(cfg)
    assert checker.model_dir == default_dir
    assert not default_dir.exists()
    assert checker.model_ready is False
    assert checker.is_ready() is False
    assert checker.check([make_block("b1", "严格按规订执行。")]) == []
    assert not default_dir.exists()

    # 2. Explicit non-existent model dir -> is_ready() == False, /health reports accurately
    missing_dir = tmp_path / "missing_csc_weights"
    cfg_missing = RuntimeConfig(data_dir=tmp_path, csc_model_dir=missing_dir)
    app_missing = create_app(cfg_missing)
    client = TestClient(app_missing)
    health = client.get("/api/v1/health").json()
    assert health["csc_enabled"] is True
    assert health["csc_model_ready"] is False
    assert health["csc_model_dir"] == str(missing_dir)

    # 3. Incomplete model dir (missing tokenizer/vocab or empty model.onnx) -> not ready
    incomplete_dir = tmp_path / "incomplete_csc"
    incomplete_dir.mkdir()
    (incomplete_dir / "model.onnx").write_bytes(b"fake-onnx-header")
    assert CscChecker(RuntimeConfig(data_dir=tmp_path, csc_model_dir=incomplete_dir)).is_ready() is False

    empty_onnx_dir = tmp_path / "empty_onnx"
    empty_onnx_dir.mkdir()
    (empty_onnx_dir / "model.onnx").write_bytes(b"")
    (empty_onnx_dir / "vocab.txt").write_text("[PAD]\n[UNK]\n", encoding="utf-8")
    assert CscChecker(RuntimeConfig(data_dir=tmp_path, csc_model_dir=empty_onnx_dir)).is_ready() is False

    # 4. Complete model files on disk, but onnxruntime missing -> is_ready() == False, no exception
    valid_files_dir = tmp_path / "valid_files"
    valid_files_dir.mkdir()
    (valid_files_dir / "model.onnx").write_bytes(b"fake-onnx-bytes")
    (valid_files_dir / "vocab.txt").write_text("[PAD]\n[UNK]\n订\n定\n", encoding="utf-8")
    monkeypatch.setitem(sys.modules, "onnxruntime", None)
    checker_no_ort = CscChecker(RuntimeConfig(data_dir=tmp_path, csc_model_dir=valid_files_dir))
    assert checker_no_ort.model_ready is False
    assert checker_no_ort.is_ready() is False
    assert checker_no_ort.check([make_block("b1", "严格按规订执行。")]) == []

    # 5. Disabled via csc_enabled=False even when model/runner is ready -> is_ready() == False,
    #    check() returns [], while /health distinguishes csc_enabled=False & csc_model_ready=True
    runner = _make_single_char_runner({"规订": ("规定", 0.96, 0.01)})
    cfg_disabled = RuntimeConfig(
        data_dir=tmp_path,
        csc_enabled=False,
        csc_model_dir=valid_files_dir,
    )
    checker_disabled = CscChecker(cfg_disabled, runner=runner)
    assert checker_disabled.model_ready is True
    assert checker_disabled.is_ready() is False
    assert checker_disabled.check([make_block("b1", "严格按规订执行。")]) == []

    app_disabled = create_app(cfg_disabled)
    app_disabled.state.csc_checker = checker_disabled
    health_disabled = TestClient(app_disabled).get("/api/v1/health").json()
    assert health_disabled["csc_enabled"] is False
    assert health_disabled["csc_model_ready"] is True
    assert health_disabled["csc_model_dir"] == str(valid_files_dir)


def test_csc_corrupt_onnx_model_degrades_cleanly_without_raising(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    corrupt_dir = tmp_path / "corrupt_model"
    corrupt_dir.mkdir()
    (corrupt_dir / "model.onnx").write_bytes(b"not-a-valid-onnx-protobuf")
    (corrupt_dir / "vocab.txt").write_text("[PAD]\n[UNK]\n[CLS]\n[SEP]\n订\n定\n", encoding="utf-8")

    class _FailingOrt:
        class GraphOptimizationLevel:
            ORT_ENABLE_ALL = 99

        class SessionOptions:
            graph_optimization_level = 0

        @staticmethod
        def InferenceSession(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("InvalidProtobuf: corrupt model.onnx")

    class _FakeTokenizers:
        class BertWordPieceTokenizer:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                pass

    monkeypatch.setitem(sys.modules, "numpy", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "onnxruntime", _FailingOrt)
    monkeypatch.setitem(sys.modules, "tokenizers", _FakeTokenizers)

    checker = CscChecker(RuntimeConfig(data_dir=tmp_path, csc_model_dir=corrupt_dir))
    assert checker.is_ready() is True
    # Attempting inference catches load failure gracefully, returns [], and marks model unavailable.
    issues = checker.check([make_block("b1", "严格按规订执行。")])
    assert issues == []
    assert checker.model_ready is False
    assert checker.is_ready() is False


# ---------------------------------------------------------------------------
# Case 2: Isolated general homophone typo detection & gates (Review Focus #5.2)
# ---------------------------------------------------------------------------


def test_csc_detects_isolated_homophone_fuzzy_visual_and_enforces_prob_margin_gates(
    tmp_path: Path,
) -> None:
    cfg = RuntimeConfig(data_dir=tmp_path, csc_min_prob=0.85, csc_min_margin=0.50)

    # 1. Single-occurrence homophone typo: 严格按规订执行 -> 订 -> 定
    runner = _make_single_char_runner({"规订": ("规定", 0.94, 0.02)})
    checker = CscChecker(cfg, runner=runner)
    assert checker.is_ready() is True

    block = make_block("b1", "该项目须严格按规订执行验收。")
    issues = checker.check([block], whitelist_terms=set(), protected_terms=set())
    assert len(issues) == 1
    issue = issues[0]
    assert issue.block_id == "b1"
    assert issue.original_text == "订"
    assert issue.suggested_text == "定"
    assert block.text[issue.start_offset : issue.end_offset] == "订"
    assert issue.source == "lexicon"
    assert issue.rule_code == CSC_RULE_CODE == "offline_csc_homophone"
    assert issue.category == "typo"
    assert issue.severity == "warning"
    assert issue.confidence == pytest.approx(0.82)
    assert issue.is_paragraph_level is False

    # 2. Gate 1 (Prob + Margin): below min_prob or below min_margin rejected; exact boundary passes
    below_prob_block = make_block("b2a", "甲按规订执行验收。")
    below_margin_block = make_block("b2b", "乙按规订执行验收。")
    exact_boundary_block = make_block("b2c", "丙按规订执行验收。")

    # Below min_prob (0.84 < 0.85) -> REJECT
    assert (
        CscChecker(cfg, runner=_make_single_char_runner({"规订": ("规定", 0.84, 0.01)})).check(
            [below_prob_block]
        )
        == []
    )
    # Above min_prob (0.90) but margin 0.45 < 0.50 -> REJECT
    assert (
        CscChecker(cfg, runner=_make_single_char_runner({"规订": ("规定", 0.90, 0.45)})).check(
            [below_margin_block]
        )
        == []
    )
    # Exact boundary (0.85, margin 0.50) -> PASS
    exact_issues = CscChecker(
        cfg, runner=_make_single_char_runner({"规订": ("规定", 0.85, 0.35)})
    ).check([exact_boundary_block])
    assert len(exact_issues) == 1
    assert exact_issues[0].original_text == "订"
    assert exact_issues[0].suggested_text == "定"

    # 3. Fuzzy pinyin (normalize_fuzzy_syllable) & curated visual confusion set (形近字) pass Gate 2
    assert is_phonetic_or_visual_confusable("订", "定")[0] is True
    assert is_phonetic_or_visual_confusable("平", "频")[0] is True  # ping vs pin (fuzzy)
    assert is_phonetic_or_visual_confusable("蓝", "南")[0] is True  # lan vs nan (fuzzy l/n)
    assert is_phonetic_or_visual_confusable("已", "己")[0] is True  # visual confusion
    assert is_phonetic_or_visual_confusable("末", "未")[0] is True  # visual confusion
    assert is_phonetic_or_visual_confusable("拆", "折")[0] is True  # visual confusion
    assert is_phonetic_or_visual_confusable("阈", "阀")[0] is True  # technical visual confusion

    visual_runner = _make_single_char_runner({"自已": ("自己", 0.93, 0.01)})
    visual_issues = CscChecker(cfg, runner=visual_runner).check(
        [make_block("b3", "操作员核对自已记录的数据。")]
    )
    assert len(visual_issues) == 1
    assert visual_issues[0].original_text == "已"
    assert visual_issues[0].suggested_text == "己"


# ---------------------------------------------------------------------------
# Case 3: Phonetic / visual gate blocks semantic hallucinations (Review Focus #5.3)
# ---------------------------------------------------------------------------


def test_csc_phonetic_visual_gate_blocks_semantic_synonym_rewrites(tmp_path: Path) -> None:
    cfg = RuntimeConfig(data_dir=tmp_path)
    assert is_phonetic_or_visual_confusable("采", "选")[0] is False
    assert is_phonetic_or_visual_confusable("用", "使")[0] is False

    hallucinating_runner = _make_single_char_runner(
        {
            "采用": ("选用", 0.99, 0.001),
            "方案": ("计划", 0.98, 0.002),
            "规订": ("规定", 0.95, 0.01),
        }
    )
    checker = CscChecker(cfg, runner=hallucinating_runner)
    block = make_block("b1", "本项目采用该方案，并严格按规订落实。")
    issues = checker.check([block])

    # Only the true homophone typo (订 -> 定) survives; semantic rewrites are blocked!
    assert len(issues) == 1
    assert issues[0].original_text == "订"
    assert issues[0].suggested_text == "定"


# ---------------------------------------------------------------------------
# Case 4: Terminology, Whitelist, Standard Code, Protected Spans & TOC Shield
#         (Review Focus #5.4)
# ---------------------------------------------------------------------------


def test_csc_shields_whitelist_indoc_terms_db_terms_standards_protected_spans_and_toc(
    tmp_path: Path,
) -> None:
    cfg = RuntimeConfig(data_dir=tmp_path)

    # Runner tries to alter EVERY target with ultra-high confidence and exact homophones:
    # - 涂硼 -> 图棚 (whitelist / in-doc high-freq)
    # - 中核 -> 忠合 (in-doc high-freq)
    # - 堆芯 -> 队心 (DB canonical protected_terms)
    # - 规测 -> 规则 inside standard title, 部暑 -> 部署 inside protected span,
    # - 规订 -> 规定 inside TOC block AND normal prose (non-TOC freq=1)
    aggressive_runner = _make_single_char_runner(
        {
            "涂硼": ("图棚", 0.98, 0.005),
            "中核": ("忠合", 0.97, 0.005),
            "堆芯": ("队心", 0.97, 0.005),
            "规测": ("规则", 0.96, 0.01),
            "部暑": ("部署", 0.96, 0.01),
            "规订": ("规定", 0.96, 0.01),
            "国标": ("果标", 0.96, 0.01),
        }
    )
    checker = CscChecker(cfg, runner=aggressive_runner)

    protected_text = "此处引文按部暑执行不可改写。"
    prot_idx = protected_text.index("部暑")
    blocks = [
        # TOC block -> completely skipped (and must NOT count toward in-doc high-freq terms)
        make_block(
            "toc1",
            "1.1 严格按规订执行............1",
            source_meta={"is_toc": True},
            order_index=0,
        ),
        # Contains whitelist term (涂硼), in-doc high-freq terms (涂硼, 中核 appear 2x),
        # DB protected term (堆芯), and standard code citations
        make_block(
            "b1",
            "中核研究院采用涂硼工艺检测堆芯，满足国标GB/T 12345-2020《核电厂涂敷规测》与Q/中核 001-2024要求。",
            order_index=1,
        ),
        make_block(
            "b2",
            "中核团队复核涂硼性能指标，同时须按NB/T 20001-2013严格按规订落实验收。",
            order_index=2,
        ),
        make_block(
            "b3",
            protected_text,
            protected_spans=[ProtectedSpan(start=prot_idx, end=prot_idx + 2, kind="field")],
            order_index=3,
        ),
    ]

    # Note: "中核" is NOT passed in whitelist_terms or protected_terms — it must be auto-shielded
    # by in-document high-frequency term extraction (freq >= 2)!
    issues = checker.check(
        blocks,
        whitelist_terms={"涂硼"},
        protected_terms={"堆芯"},
    )

    # ONLY the prose typo "规订" outside NB/T 20001-2013 in b2 should be flagged!
    assert len(issues) == 1
    assert issues[0].block_id == "b2"
    assert issues[0].original_text == "订"
    assert issues[0].suggested_text == "定"
    assert blocks[2].text[issues[0].start_offset : issues[0].end_offset] == "订"


def test_csc_groups_contiguous_multi_char_homophone_edits(tmp_path: Path) -> None:
    cfg = RuntimeConfig(data_dir=tmp_path)
    runner = _make_single_char_runner({"屠夫": ("涂敷", 0.95, 0.01)})
    checker = CscChecker(cfg, runner=runner)

    block = make_block("b1", "电极屠夫工艺用于制备均匀灵敏层。")
    issues = checker.check([block])
    assert len(issues) == 1
    assert issues[0].original_text == "屠夫"
    assert issues[0].suggested_text == "涂敷"
    assert block.text[issues[0].start_offset : issues[0].end_offset] == "屠夫"
    assert issues[0].rule_code == CSC_RULE_CODE
    assert issues[0].confidence == pytest.approx(0.82)


# ---------------------------------------------------------------------------
# Case 5: Cancellation, progress, merger boost & ReviewOrchestrator integration
#         (Review Focus #5.5)
# ---------------------------------------------------------------------------


def test_csc_cancellation_stops_remaining_batches_and_reports_progress(tmp_path: Path) -> None:
    cfg = RuntimeConfig(data_dir=tmp_path)
    cancel_event = threading.Event()
    calls_log: list[list[str]] = []
    progress_log: list[tuple[int, int]] = []

    def _on_progress(completed: int, total: int) -> None:
        progress_log.append((completed, total))
        if completed >= 1:
            cancel_event.set()

    runner = _make_single_char_runner({"规订": ("规定", 0.95, 0.01)}, calls_log=calls_log)
    checker = CscChecker(cfg, runner=runner, batch_size=1)

    blocks = [
        make_block("b0", "第0条须严格按规订执行。", order_index=0),
        *[
            make_block(f"b{i}", f"第{i}条记录系统运行参数。", order_index=i)
            for i in range(1, 6)
        ],
    ]
    issues = checker.check(blocks, cancel_event=cancel_event, on_progress=_on_progress)

    assert len(calls_log) == 1
    assert progress_log == [(1, 6)]
    assert len(issues) == 1
    assert issues[0].block_id == "b0"


def test_merge_issues_boosts_l1_plus_csc_and_csc_plus_llm_to_hybrid_ge_092() -> None:
    # 1. L1 word-level (规订 -> 规定) + CSC char-level (订 -> 定) -> merged & boosted >= 0.92
    l1_issue = DraftIssue(
        block_id="b1",
        start_offset=3,
        end_offset=5,
        original_text="规订",
        suggested_text="规定",
        category="typo",
        severity="error",
        source="lexicon",
        reason="词库规则命中",
        confidence=0.86,
        rule_code="lexicon_exact_homophone",
    )
    csc_issue = DraftIssue(
        block_id="b1",
        start_offset=4,
        end_offset=5,
        original_text="订",
        suggested_text="定",
        category="typo",
        severity="warning",
        source="lexicon",
        reason="离线谐音模型命中",
        confidence=0.82,
        rule_code=CSC_RULE_CODE,
    )
    merged_l1_csc = merge_issues([l1_issue, csc_issue])
    assert len(merged_l1_csc) == 1
    m = merged_l1_csc[0]
    assert m.source == "hybrid"
    assert m.confidence >= 0.92
    assert m.confidence == pytest.approx(0.96)
    assert m.severity == "error"
    assert "lexicon_exact_homophone" in m.rule_code
    assert CSC_RULE_CODE in m.rule_code
    assert "词库规则命中" in m.reason and "离线谐音模型命中" in m.reason

    # 2. L1 + CSC with same 2-char span (屠夫 -> 涂敷)
    l1_two = DraftIssue(
        block_id="b2",
        start_offset=2,
        end_offset=4,
        original_text="屠夫",
        suggested_text="涂敷",
        category="typo",
        severity="warning",
        source="lexicon",
        reason="本文档高频术语同音错别字",
        confidence=0.86,
        rule_code="lexicon_indoc_homophone",
    )
    csc_two = DraftIssue(
        block_id="b2",
        start_offset=2,
        end_offset=4,
        original_text="屠夫",
        suggested_text="涂敷",
        category="typo",
        severity="warning",
        source="lexicon",
        reason="离线谐音模型建议",
        confidence=0.82,
        rule_code=CSC_RULE_CODE,
    )
    merged_two = merge_issues([l1_two, csc_two])
    assert len(merged_two) == 1
    assert merged_two[0].source == "hybrid"
    assert merged_two[0].confidence == pytest.approx(0.96)
    assert merged_two[0].original_text == "屠夫"
    assert merged_two[0].suggested_text == "涂敷"

    # 3. CSC (0.82) + L3 LLM (0.80) -> hybrid & boosted to 0.92
    llm_issue = DraftIssue(
        block_id="b3",
        start_offset=4,
        end_offset=5,
        original_text="订",
        suggested_text="定",
        category="typo",
        severity="warning",
        source="llm",
        reason="大模型发现同音错别字",
        confidence=0.80,
        rule_code="llm_review",
    )
    csc_b3 = csc_issue.model_copy(update={"block_id": "b3"})
    merged_csc_llm = merge_issues([csc_b3, llm_issue])
    assert len(merged_csc_llm) == 1
    assert merged_csc_llm[0].source == "hybrid"
    assert merged_csc_llm[0].confidence == pytest.approx(0.92)


@pytest.mark.anyio
async def test_orchestrator_runs_csc_stage_merges_with_l1_shields_whitelist_and_supports_cancel(
    tmp_db, tmp_path: Path
) -> None:
    cfg = RuntimeConfig(data_dir=tmp_path)
    # Add whitelist term "涂硼" in global lexicon tag
    CorpusRepository(tmp_db).upsert_term(term="涂硼", term_type="whitelist", tag_id="global")

    sample_text = (
        "（1）电极涂敷及喷砂\n"
        "本项目采用涂硼与电极涂敷工艺，系统测试过程须严格按规订执行。\n"
        "电极屠夫工艺用于将中子灵敏物质均匀涂敷在探测器电极上。\n"
    )
    created = SessionService(tmp_db, cfg).create_session_from_upload(
        sample_text.encode("utf-8"), "csc_demo.txt"
    )
    session_id = created["id"]

    fake_runner = _make_single_char_runner(
        {
            "涂硼": ("图棚", 0.98, 0.005),  # must be shielded by DB whitelist
            "规订": ("规定", 0.95, 0.01),   # standalone CSC typo -> 0.82, source="lexicon"
            "屠夫": ("涂敷", 0.96, 0.01),   # overlaps L1 indoc homophone -> hybrid >= 0.92
        }
    )
    csc_checker = CscChecker(cfg, runner=fake_runner, batch_size=2)
    orchestrator = ReviewOrchestrator(tmp_db, cfg, csc_checker=csc_checker)

    events = [
        ev
        async for ev in orchestrator.run_review_stream(
            session_id=session_id,
            profile_id="default",
            mode="offline",
        )
    ]

    assert any(ev["type"] == "progress" and ev.get("stage") == "csc" for ev in events)
    assert any(ev["type"] == "issues" and ev.get("stage") == "csc" for ev in events)
    assert events[-1]["type"] == "done" and events[-1]["status"] == "reviewed"

    detail = SessionService(tmp_db, cfg).get_session_detail(session_id)
    issues = detail["issues"]

    # Whitelisted term "涂硼" must NOT be flagged
    assert not any("涂硼" in i["original_text"] or "硼" in i["original_text"] for i in issues)

    # Isolated homophone typo "订 -> 定" persisted cleanly as standalone CSC hit
    isolated = [
        i
        for i in issues
        if i["original_text"] == "订" and i["suggested_text"] == "定"
    ]
    assert len(isolated) == 1
    assert isolated[0]["source"] == "lexicon"
    assert isolated[0]["rule_code"] == CSC_RULE_CODE
    assert isolated[0]["confidence"] == pytest.approx(0.82)

    # Co-detected L1 + CSC typo "屠夫 -> 涂敷" merged into ONE hybrid issue with confidence >= 0.92
    tufu_issues = [
        i
        for i in issues
        if i["original_text"] == "屠夫" and i["suggested_text"] == "涂敷"
    ]
    assert len(tufu_issues) == 1
    assert tufu_issues[0]["source"] == "hybrid"
    assert tufu_issues[0]["confidence"] >= 0.92
    assert CSC_RULE_CODE in tufu_issues[0]["rule_code"]

    # Also verify JSON polling job path handles stage="csc" cleanly
    start_resp = await orchestrator.start_review_job(
        session_id=session_id,
        profile_id="default",
        mode="offline",
    )
    cursor = start_resp.next_cursor
    polled_events = list(start_resp.events)
    for _ in range(50):
        status = orchestrator.get_review_job_status(
            session_id=session_id,
            job_id=start_resp.job_id,
            after=cursor,
        )
        polled_events.extend(status.events)
        cursor = status.next_cursor
        if status.done:
            break
        await asyncio.sleep(0.01)
    assert status.done is True
    assert status.status == "reviewed"
    assert any(ev.get("stage") == "csc" for ev in polled_events)

    # Verify cooperative cancellation during CSC stage stops remaining batches
    cancel_event = asyncio.Event()
    calls_during_cancel: list[list[str]] = []

    def _cancel_after_first(_segs: list[str]) -> None:
        cancel_event.set()

    cancel_runner = _make_single_char_runner(
        {"规订": ("规定", 0.95, 0.01)},
        calls_log=calls_during_cancel,
        on_call=_cancel_after_first,
    )
    cancel_text = "\n".join(f"第{i}段严格按规订执行验收。" for i in range(6))
    cancel_sess = SessionService(tmp_db, cfg).create_session_from_upload(
        cancel_text.encode("utf-8"), "cancel_csc.txt"
    )
    cancel_orch = ReviewOrchestrator(
        tmp_db,
        cfg,
        csc_checker=CscChecker(cfg, runner=cancel_runner, batch_size=1),
    )
    cancel_events = [
        ev
        async for ev in cancel_orch.run_review_stream(
            session_id=cancel_sess["id"],
            profile_id="default",
            mode="offline",
            cancel_event=cancel_event,
        )
    ]
    assert len(calls_during_cancel) == 1
    assert any(ev["type"] == "cancelled" and ev.get("stage") == "csc" for ev in cancel_events)
    assert cancel_events[-1]["type"] == "done" and cancel_events[-1]["cancelled"] is True


# ---------------------------------------------------------------------------
# Real ONNX Runtime backend path test (mocked ort + tokenizers, zero download)
# ---------------------------------------------------------------------------


def test_csc_real_onnx_backend_tokenization_softmax_unk_skip_and_offset_alignment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    np = pytest.importorskip("numpy")

    model_dir = tmp_path / "macbert4csc"
    model_dir.mkdir()
    (model_dir / "model.onnx").write_bytes(b"mock-onnx-model")
    (model_dir / "tokenizer.json").write_text("{}", encoding="utf-8")

    # Tiny vocabulary: 0=[PAD], 1=[UNK], 2=[CLS], 3=[SEP], 4=严, 5=格, 6=按, 7=规, 8=订, 9=定, 10=执, 11=行, 12=。
    vocab = ["[PAD]", "[UNK]", "[CLS]", "[SEP]", "严", "格", "按", "规", "订", "定", "执", "行", "。"]
    tok_to_id = {tok: idx for idx, tok in enumerate(vocab)}
    captured_feeds: list[dict[str, Any]] = []

    class _FakeEncoding:
        def __init__(self, text: str) -> None:
            self.ids = [tok_to_id["[CLS]"]]
            self.offsets: list[tuple[int, int]] = [(0, 0)]
            for idx, ch in enumerate(text):
                self.ids.append(tok_to_id.get(ch, tok_to_id["[UNK]"]))
                self.offsets.append((idx, idx + 1))
            self.ids.append(tok_to_id["[SEP]"])
            self.offsets.append((0, 0))
            self.attention_mask = [1] * len(self.ids)
            self.type_ids = [0] * len(self.ids)

    class _FakeTokenizer:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        @classmethod
        def from_file(cls, _path: str) -> _FakeTokenizer:
            return cls()

        def encode(self, text: str, add_special_tokens: bool = True) -> _FakeEncoding:
            return _FakeEncoding(text)

        def id_to_token(self, token_id: int) -> str | None:
            if 0 <= token_id < len(vocab):
                return vocab[token_id]
            return None

        def token_to_id(self, token: str) -> int | None:
            return tok_to_id.get(token)

    def _make_fake_session_cls(include_token_type_ids: bool):
        class _FakeSession:
            def __init__(self, path: str, sess_options: Any = None, providers: Any = None) -> None:
                assert path.endswith("model.onnx")
                assert providers == ["CPUExecutionProvider"]

            def get_inputs(self) -> list[Any]:
                inputs = [
                    SimpleNamespace(name="input_ids"),
                    SimpleNamespace(name="attention_mask"),
                ]
                if include_token_type_ids:
                    inputs.append(SimpleNamespace(name="token_type_ids"))
                return inputs

            def run(self, _output_names: Any, feed: dict[str, Any]) -> list[Any]:
                captured_feeds.append(feed)
                input_ids = feed["input_ids"]
                bsz, seq_len = input_ids.shape
                logits = np.zeros((bsz, seq_len, len(vocab)), dtype=np.float32)
                for b in range(bsz):
                    for t in range(seq_len):
                        tid = int(input_ids[b, t])
                        if tid == tok_to_id["订"]:
                            # Strongly predict "定" (id=9) over "订" (id=8)
                            logits[b, t, tok_to_id["定"]] = 8.0
                            logits[b, t, tok_to_id["订"]] = 0.0
                        elif tid == tok_to_id["[UNK]"]:
                            # Even if model strongly predicts "定" for an [UNK] char, backend MUST skip [UNK]
                            logits[b, t, tok_to_id["定"]] = 9.0
                        else:
                            logits[b, t, tid] = 8.0
                return [logits]

        return _FakeSession

    fake_ort = SimpleNamespace(
        GraphOptimizationLevel=SimpleNamespace(ORT_ENABLE_ALL=99),
        SessionOptions=lambda: SimpleNamespace(graph_optimization_level=0),
        InferenceSession=_make_fake_session_cls(include_token_type_ids=True),
    )
    fake_tokenizers = SimpleNamespace(
        Tokenizer=_FakeTokenizer,
        BertWordPieceTokenizer=_FakeTokenizer,
    )

    monkeypatch.setitem(sys.modules, "onnxruntime", fake_ort)
    monkeypatch.setitem(sys.modules, "tokenizers", fake_tokenizers)

    cfg = RuntimeConfig(data_dir=tmp_path, csc_model_dir=model_dir)
    checker = CscChecker(cfg)
    assert checker.is_ready() is True

    # Block has two sentences + an OOV char "硼" (which maps to [UNK] and must NOT be replaced!)
    block = make_block("b1", "硼正常。严格按规订执行。")
    issues = checker.check([block])

    assert len(captured_feeds) == 1
    assert set(captured_feeds[0].keys()) == {"input_ids", "attention_mask", "token_type_ids"}
    assert len(issues) == 1
    assert issues[0].original_text == "订"
    assert issues[0].suggested_text == "定"
    assert block.text[issues[0].start_offset : issues[0].end_offset] == "订"

    # Also verify vocab.txt-only fallback + 2-input ONNX model (no token_type_ids)
    vocab_only_dir = tmp_path / "macbert4csc_vocab_only"
    vocab_only_dir.mkdir()
    (vocab_only_dir / "model.onnx").write_bytes(b"mock-onnx-model")
    (vocab_only_dir / "vocab.txt").write_text("\n".join(vocab) + "\n", encoding="utf-8")
    captured_feeds.clear()
    fake_ort.InferenceSession = _make_fake_session_cls(include_token_type_ids=False)

    vocab_checker = CscChecker(RuntimeConfig(data_dir=tmp_path, csc_model_dir=vocab_only_dir))
    assert vocab_checker.is_ready() is True
    vocab_issues = vocab_checker.check([block])
    assert len(captured_feeds) == 1
    assert set(captured_feeds[0].keys()) == {"input_ids", "attention_mask"}
    assert len(vocab_issues) == 1
    assert vocab_issues[0].original_text == "订"
    assert vocab_issues[0].suggested_text == "定"


def test_csc_long_sentence_chunk_splitting_preserves_exact_block_offsets(tmp_path: Path) -> None:
    cfg = RuntimeConfig(data_dir=tmp_path)
    calls_log: list[list[str]] = []
    runner = _make_single_char_runner({"规订": ("规定", 0.95, 0.01)}, calls_log=calls_log)
    checker = CscChecker(cfg, runner=runner, max_seq_len=32, batch_size=2)

    long_text = (
        "第一分句说明背景信息与参数边界，"
        "第二分句描述结构布置及工艺条件，"
        "第三分句强调系统验收须严格按规订执行。"
    )
    block = make_block("b_long", long_text)
    issues = checker.check([block])

    assert sum(len(batch) for batch in calls_log) >= 2
    assert len(issues) == 1
    assert issues[0].original_text == "订"
    assert issues[0].suggested_text == "定"
    assert block.text[issues[0].start_offset : issues[0].end_offset] == "订"
    assert issues[0].start_offset == long_text.index("订")


# ---------------------------------------------------------------------------
# Config, CLI/env flags, RuntimeStatus schema & pyproject.toml validation
# ---------------------------------------------------------------------------


def test_csc_config_cli_env_flags_schema_and_pyproject(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.engine as engine
    from app.__main__ import parse_cli_args

    # 0. Package exports
    for symbol in (
        "CSC_RULE_CODE",
        "CscChecker",
        "CscTokenPrediction",
        "is_phonetic_or_visual_confusable",
    ):
        assert hasattr(engine, symbol), f"Missing export {symbol} in app.engine"

    # 1. RuntimeConfig defaults & validation
    cfg = RuntimeConfig(data_dir=tmp_path)
    assert cfg.csc_enabled is True
    assert cfg.csc_model_dir is None
    assert cfg.csc_min_prob == pytest.approx(0.85)
    assert cfg.csc_min_margin == pytest.approx(0.50)

    cfg_blank = RuntimeConfig(data_dir=tmp_path, csc_model_dir="   ")  # type: ignore[arg-type]
    assert cfg_blank.csc_model_dir is None

    with pytest.raises(ValueError, match="csc_min_prob"):
        RuntimeConfig(data_dir=tmp_path, csc_min_prob=0.0)
    with pytest.raises(ValueError, match="csc_min_prob"):
        RuntimeConfig(data_dir=tmp_path, csc_min_prob=1.5)
    with pytest.raises(ValueError, match="csc_min_margin"):
        RuntimeConfig(data_dir=tmp_path, csc_min_margin=-0.1)

    # 2. RuntimeStatus defaults
    status = RuntimeStatus()
    assert status.csc_enabled is True
    assert status.csc_model_ready is False
    assert status.csc_model_dir is None

    # 3. CLI & env flags
    for key in (
        "WORKBENCH_DATA_DIR",
        "WORKBENCH_OFFLINE_ONLY",
        "WORKBENCH_LAN_LLM_ONLY",
        "WORKBENCH_MAX_UPLOAD_MB",
        "WORKBENCH_STATIC_DIR",
        "WORKBENCH_HOST",
        "WORKBENCH_PORT",
        "WORKBENCH_ENABLE_LIBREOFFICE_PREVIEW",
        "WORKBENCH_LIBREOFFICE_BIN",
        "WORKBENCH_LIBREOFFICE_TIMEOUT",
        "WORKBENCH_CSC_ENABLED",
        "WORKBENCH_CSC_MODEL_DIR",
    ):
        monkeypatch.delenv(key, raising=False)

    cfg_default, _, _ = parse_cli_args([])
    assert cfg_default.csc_enabled is True
    assert cfg_default.csc_model_dir is None

    cfg_disable, _, _ = parse_cli_args(["--disable-csc"])
    assert cfg_disable.csc_enabled is False

    monkeypatch.setenv("WORKBENCH_CSC_ENABLED", "0")
    monkeypatch.setenv("WORKBENCH_CSC_MODEL_DIR", "/opt/models/macbert4csc")
    cfg_env, _, _ = parse_cli_args([])
    assert cfg_env.csc_enabled is False
    assert cfg_env.csc_model_dir == Path("/opt/models/macbert4csc")

    # CLI flags override env vars
    monkeypatch.setenv("WORKBENCH_CSC_ENABLED", "1")
    cfg_cli, _, _ = parse_cli_args(
        ["--disable-csc", "--csc-model-dir", "/srv/models/macbert4csc"]
    )
    assert cfg_cli.csc_enabled is False
    assert cfg_cli.csc_model_dir == Path("/srv/models/macbert4csc")

    # Fail-fast on invalid boolean env
    monkeypatch.setenv("WORKBENCH_CSC_ENABLED", "sometimes")
    with pytest.raises(SystemExit) as exc:
        parse_cli_args([])
    assert exc.value.code == 2

    # 4. pyproject.toml optional dependency group & preserved version
    repo_root = Path(__file__).resolve().parents[2]
    pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["version"] == "1.1.1"
    csc_deps = pyproject["project"]["optional-dependencies"]["csc"]
    assert "onnxruntime>=1.18" in csc_deps
    assert "tokenizers>=0.19,<1.0" in csc_deps
    assert "numpy>=1.26" in csc_deps


def test_recheck_block_preserves_indoc_homophone_context_csc_and_app_wiring(
    tmp_db, tmp_path: Path
) -> None:
    """Final review Finding 4: single-block recheck_block must retain full-document in-doc
    homophone self-consistency (e.g. heading/doc context '电极涂敷' -> '屠夫 -> 涂敷') AND
    Layer 1.5 CSC checks (including whitelist shielding and L1+CSC hybrid boost)."""
    import mimetypes

    cfg = RuntimeConfig(data_dir=tmp_path)
    CorpusRepository(tmp_db).upsert_term(term="涂硼", term_type="whitelist", tag_id="global")

    # Notice: target paragraph b2 does NOT itself contain '涂敷' — only heading b0 and
    # sibling paragraph b1 establish '电极涂敷'. Checking [b2] alone would drop '屠夫 -> 涂敷'.
    sample_text = (
        "（2）电极涂敷及喷砂\n"
        "本项目采用涂硼与电极涂敷工艺，用于保护中子探测器电极。\n"
        "电极屠夫工艺须严格按规订执行，并涂硼防护。\n"
    )
    created = SessionService(tmp_db, cfg).create_session_from_upload(
        sample_text.encode("utf-8"), "recheck_csc_demo.txt"
    )
    session_id = created["id"]
    blocks = SessionService(tmp_db, cfg).get_session_detail(session_id)["blocks"]
    assert len(blocks) == 3
    target_block = blocks[2]
    assert "屠夫" in target_block["text"]
    assert "涂敷" not in target_block["text"]

    # 1. Even WITHOUT CSC (cold-start L1 only), recheck_block must catch '屠夫 -> 涂敷' via full-doc context
    l1_only_issues = SessionService(tmp_db, cfg).recheck_block(session_id, target_block["block_id"])
    tufu_l1 = [i for i in l1_only_issues if i.original_text == "屠夫" and i.suggested_text == "涂敷"]
    assert len(tufu_l1) == 1
    assert tufu_l1[0].source == "lexicon"

    # 2. With ready CscChecker wired into SessionService, recheck_block runs CSC ONLY on target_block,
    # shields DB whitelist '涂硼', emits standalone CSC '订 -> 定', and boosts overlapping '屠夫 -> 涂敷' to hybrid
    csc_calls: list[list[str]] = []
    fake_runner = _make_single_char_runner(
        {
            "涂硼": ("图棚", 0.98, 0.005),  # must be shielded by DB whitelist
            "规订": ("规定", 0.95, 0.01),   # standalone CSC finding
            "屠夫": ("涂敷", 0.96, 0.01),   # overlaps L1 indoc homophone -> hybrid >= 0.92
        },
        calls_log=csc_calls,
    )
    csc_checker = CscChecker(cfg, runner=fake_runner, batch_size=2)
    svc = SessionService(tmp_db, cfg, csc_checker=csc_checker)

    rechecked = svc.recheck_block(session_id, target_block["block_id"])

    # CSC inference must have been called ONLY for target_block (not sibling heading/body blocks)
    assert len(csc_calls) == 1
    assert csc_calls[0] == [target_block["text"]]

    # Whitelisted term '涂硼' must remain shielded
    assert not any("涂硼" in i.original_text or "硼" in i.original_text for i in rechecked)

    # Standalone Layer 1.5 CSC finding preserved
    isolated = [i for i in rechecked if i.original_text == "订" and i.suggested_text == "定"]
    assert len(isolated) == 1
    assert isolated[0].source == "lexicon"
    assert isolated[0].rule_code == CSC_RULE_CODE
    assert isolated[0].confidence == pytest.approx(0.82)

    # Overlapping L1 in-doc homophone + CSC finding boosted to hybrid >= 0.92
    tufu_hybrid = [i for i in rechecked if i.original_text == "屠夫" and i.suggested_text == "涂敷"]
    assert len(tufu_hybrid) == 1
    assert tufu_hybrid[0].source == "hybrid"
    assert tufu_hybrid[0].confidence >= 0.92
    assert CSC_RULE_CODE in tufu_hybrid[0].rule_code

    # 3. Verify create_app wires csc_checker into SessionService and registers .mjs MIME type
    app = create_app(RuntimeConfig(data_dir=tmp_path / "app_data"))
    assert app.state.session_service.csc_checker is app.state.csc_checker
    assert mimetypes.guess_type("pdf.worker.min.mjs")[0] == "text/javascript"

