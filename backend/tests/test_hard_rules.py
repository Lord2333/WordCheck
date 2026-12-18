from __future__ import annotations

from pathlib import Path
import zipfile

from app.documents.docx_parser import parse_docx
from app.documents.text_pdf_parser import parse_markdown
from app.engine import DEFAULT_ENABLED_RULES, HardRulesChecker
from app.engine.builtin_data import BUILTIN_UNIT_RULES
from app.models.schemas import DocumentBlock, DraftIssue, ProtectedSpan
from tests.helpers import make_block


def _assert_issue_invariants(blocks: list[DocumentBlock], issues: list[DraftIssue]) -> None:
    block_map = {b.block_id: b for b in blocks}
    for issue in issues:
        assert issue.source == "hard_rule"
        assert issue.block_id in block_map
        block = block_map[issue.block_id]
        assert 0 <= issue.start_offset <= issue.end_offset <= len(block.text)
        if not issue.is_paragraph_level:
            assert issue.start_offset < issue.end_offset
            assert block.text[issue.start_offset : issue.end_offset] == issue.original_text


def test_heading_sequence_caption_chapter_mismatch_and_dangling_ref():
    blocks = [
        make_block(
            "h1",
            "系统总体架构",
            block_type="heading",
            heading_level=1,
            auto_number_prefix="1",
        ),
        make_block(
            "h2",
            "详细设计",
            block_type="heading",
            heading_level=1,
            auto_number_prefix="3",
        ),
        make_block("c1", "图 2-1 架构图"),
        make_block("c2", "图 3-1 部署图"),
        make_block("c3", "图 3-1 冗余图"),
        make_block("p1", "如见图 3-1 与见图 3-9 所示，系统稳定。"),
    ]
    issues = HardRulesChecker().check(blocks)
    _assert_issue_invariants(blocks, issues)
    codes = {i.rule_code for i in issues}
    assert {
        "heading_skip",
        "caption_chapter_mismatch",
        "caption_duplicate",
        "dangling_reference",
    }.issubset(codes)
    dangling = next(i for i in issues if i.rule_code == "dangling_reference")
    assert "3-9" in dangling.original_text
    assert dangling.block_id == "p1"
    assert dangling.category == "cross_ref"


def test_term_consistency_units_punctuation_and_rule_toggle():
    blocks = [
        make_block("p1", "通过 API 接口获取数据, 峰值压力 500Mpa（未闭合括号。"),
        make_block("p2", "调用 api 接口输出功率 12kw，温度 ２５℃。"),
    ]
    issues = HardRulesChecker().check(blocks, canonical_terms={"API"})
    _assert_issue_invariants(blocks, issues)
    by_code = {i.rule_code: i for i in issues}
    assert (
        by_code["term_consistency"].original_text == "api"
        and by_code["term_consistency"].suggested_text == "API"
    )
    assert any(i.rule_code == "unit_casing" and i.suggested_text == "MPa" for i in issues)
    assert any(i.rule_code == "unit_casing" and i.suggested_text == "kW" for i in issues)
    assert {"ascii_punct_in_zh", "unclosed_bracket", "fullwidth_digits"}.issubset(by_code)

    disabled = HardRulesChecker().check(blocks, enabled_rules={"unit_casing": False})
    _assert_issue_invariants(blocks, disabled)
    assert all(i.rule_code != "unit_casing" for i in disabled)
    # Partial override preserves other defaults
    assert any(i.rule_code == "fullwidth_digits" for i in disabled)


def test_default_enabled_rules_contract():
    assert DEFAULT_ENABLED_RULES == {
        "numbering_and_refs": True,
        "term_consistency": True,
        "undefined_acronym": False,
        "unit_casing": True,
        "punctuation_and_width": True,
    }


def test_manual_and_chinese_heading_numbering_skip_and_duplicate():
    blocks = [
        make_block("h1", "第1章 引言", block_type="heading", heading_level=1),
        make_block("h1_1", "1.1 项目背景", block_type="heading", heading_level=2),
        make_block("h1_3", "1.3 技术指标", block_type="heading", heading_level=2),
        make_block("h1_3b", "1.3 补充说明", block_type="heading", heading_level=2),
        make_block("h2", "第二章 系统设计", block_type="heading", heading_level=1),
        make_block("h4", "第四章 总结", block_type="heading", heading_level=1),
    ]
    issues = HardRulesChecker().check(blocks)
    _assert_issue_invariants(blocks, issues)

    skip_blocks = {i.block_id for i in issues if i.rule_code == "heading_skip"}
    dup_blocks = {i.block_id for i in issues if i.rule_code == "heading_duplicate"}
    assert "h1_3" in skip_blocks
    assert "h4" in skip_blocks
    assert "h2" not in skip_blocks
    assert "h1_3b" in dup_blocks


def test_captions_english_tables_skips_forward_refs_and_sentence_start_refs():
    blocks = [
        make_block("h1", "Overview", block_type="heading", heading_level=1, auto_number_prefix="1"),
        # Forward reference to 表 1.1 and Table 1-2 (defined later) + dangling 表 1.9
        make_block("p1", "详见表 1.1、Table 1-2 及 Figure 1，但表 1.9 不存在。"),
        # Body sentences starting with caption-like labels must be treated as references, not captions
        make_block("p2", "图 1-9 展示了不存在的拓扑结构。"),
        make_block("p3", "Figure 9 shows a missing diagram."),
        make_block("c1", "表 1.1 核心指标"),
        make_block("c2", "表 1.3 跳跃指标"),  # skips 1.2 -> caption_skip
        make_block("c3", "Table 1-1 Baseline"),
        make_block("c4", "Table 1-2 Optimized"),
        make_block("c5", "Figure 1 System Overview"),
        make_block("c6", "Figure 3 Final Architecture"),  # skips Figure 2 -> caption_skip
        # False-positive guards for non-reference words containing 图/表
        make_block("p4", "列表 1 与仪表 2 代表 100 项常规数据，视图 3 为预览。"),
    ]
    issues = HardRulesChecker().check(blocks)
    _assert_issue_invariants(blocks, issues)

    skips = {i.block_id for i in issues if i.rule_code == "caption_skip"}
    assert {"c2", "c6"}.issubset(skips)

    dangling = [i for i in issues if i.rule_code == "dangling_reference"]
    dangling_texts = [i.original_text for i in dangling]
    assert any("1.9" in t for t in dangling_texts)
    assert any("1-9" in t for t in dangling_texts)
    assert any("Figure 9" in t for t in dangling_texts)
    # Valid forward references must NOT be flagged
    assert all("1.1" not in t for t in dangling_texts)
    assert all("Table 1-2" not in t for t in dangling_texts)
    assert all("Figure 1" not in t for t in dangling_texts)
    # Non-reference words must NOT be flagged
    assert all(i.block_id != "p4" for i in dangling)


def test_word_field_protected_spans_policy():
    # Advisory structural checks inside Word fields MUST still be reported;
    # auto-replacement text fixes inside protected spans MUST be skipped.
    text_ref = "详见图 3-9 所示。"
    ref_span = ProtectedSpan(start=2, end=7, kind="field")  # "图 3-9"

    text_auto = "压力 500Mpa，接口 api，数字 ２５, 结束。"
    # Protect "500Mpa" and "２５" and "," inside fields, leave "api" outside
    protected_auto = [
        ProtectedSpan(start=3, end=9, kind="field"),  # "500Mpa"
        ProtectedSpan(start=20, end=24, kind="field"),  # "２５, "
    ]

    blocks = [
        make_block("h1", "系统设计", block_type="heading", heading_level=1, auto_number_prefix="1"),
        make_block(
            "c1",
            "图 2-1 域题注",
            protected_spans=[ProtectedSpan(start=0, end=5, kind="field")],
        ),
        make_block("p_ref", text_ref, protected_spans=[ref_span]),
        make_block("p_norm", "通过 API 接口获取数据。"),
        make_block("p_auto", text_auto, protected_spans=protected_auto),
    ]
    issues = HardRulesChecker().check(blocks, canonical_terms={"API"})
    _assert_issue_invariants(blocks, issues)

    # Structural issues in protected field spans MUST still fire
    assert any(i.block_id == "c1" and i.rule_code == "caption_chapter_mismatch" for i in issues)
    assert any(i.block_id == "p_ref" and i.rule_code == "dangling_reference" for i in issues)

    # Auto-replacement issues inside protected spans MUST be suppressed
    auto_issues = [i for i in issues if i.block_id == "p_auto"]
    assert all(i.rule_code != "unit_casing" for i in auto_issues)
    assert all(i.rule_code != "fullwidth_digits" for i in auto_issues)
    assert all(i.rule_code != "ascii_punct_in_zh" for i in auto_issues)
    # Unprotected "api" in p_auto IS still flagged
    assert any(i.rule_code == "term_consistency" and i.original_text == "api" for i in auto_issues)


def test_term_consistency_hyphenation_frequency_and_english_prose_guard():
    blocks = [
        make_block("p1", "设备支持 Wi-Fi 连接，并将数据写入 MySQL 数据库。"),
        make_block("p2", "开启 WiFi 热点后同步 mysql 日志。"),
        # Normal English prose with sentence-initial capitalization must NOT trigger false positives
        make_block("p3", "The system performs well. In the test, system latency remained low."),
    ]
    issues = HardRulesChecker().check(blocks)
    _assert_issue_invariants(blocks, issues)

    term_issues = [i for i in issues if i.rule_code == "term_consistency"]
    pairs = {(i.original_text, i.suggested_text) for i in term_issues}
    assert ("WiFi", "Wi-Fi") in pairs
    assert ("mysql", "MySQL") in pairs
    assert all(i.block_id != "p3" for i in term_issues)


def test_undefined_acronym_toggle_and_definition_detection():
    blocks = [
        make_block("p1", "电池管理系统（BMS）负责采集电压，BMS 还执行均衡控制。"),
        make_block("p2", "协议采用 MQTT（消息队列遥测传输）上报状态。"),
        make_block("p3", "边缘节点通过 RTOS 调度任务，并在 RTOS 内核中记录告警。"),
        make_block("p4", "设备满足 GB/T 28181 和 ISO 9001 合规要求。"),
    ]
    # Disabled by default
    default_issues = HardRulesChecker().check(blocks)
    assert all(i.rule_code != "undefined_acronym" for i in default_issues)

    # Enabled explicitly
    enabled_issues = HardRulesChecker().check(blocks, enabled_rules={"undefined_acronym": True})
    _assert_issue_invariants(blocks, enabled_issues)
    acronyms = [i for i in enabled_issues if i.rule_code == "undefined_acronym"]
    assert [i.original_text for i in acronyms] == ["RTOS"]
    assert acronyms[0].block_id == "p3"
    assert acronyms[0].start_offset == blocks[2].text.index("RTOS")


def test_unit_casing_skips_canonical_kbps_and_handles_edge_cases():
    assert BUILTIN_UNIT_RULES["kbps"] == "kbps"
    blocks = [
        make_block(
            "p1",
            "链路速率 100 kbps 符合规范，但 200 Kbps、300 KBPS、500Mpa、12 kw、100 khz 均不规范。",
        ),
        make_block("p2", "型号 A500Mpa 与十六进制 0x10pa 以及 100 kb/s 不应误报。"),
    ]
    issues = HardRulesChecker().check(blocks)
    _assert_issue_invariants(blocks, issues)

    unit_issues = [i for i in issues if i.rule_code == "unit_casing"]
    fixes = [(i.original_text, i.suggested_text) for i in unit_issues]
    assert ("kbps", "kbps") not in fixes
    assert ("Kbps", "kbps") in fixes
    assert ("KBPS", "kbps") in fixes
    assert ("Mpa", "MPa") in fixes
    assert ("kw", "kW") in fixes
    assert ("khz", "kHz") in fixes
    assert all(i.block_id != "p2" for i in unit_issues)


def test_punctuation_and_width_false_positive_guards():
    blocks = [
        make_block(
            "p_clean",
            "于 12:30:00 访问 https://example.com:8080/a,b?k=1 测得 3.14 倍，"
            "共 1,000 条记录，比例 16:9，复杂度 O(n)，调用 `fn(a, b)`，"
            "标准 19\" 机柜，步骤如下：1) 检查电源；2) 启动服务。",
        ),
        make_block(
            "p_code",
            "```python\ndef check(a, b):\n    # 未闭合（注释\n    return a + b\n```",
        ),
        make_block("p_en", "Hello, world! Value is 3.14: (see Section 1)."),
        make_block("p_bad", "说明: 请核对《未闭合书名号，温度 ３６．５℃，系统(核心模块)。"),
    ]
    issues = HardRulesChecker().check(blocks)
    _assert_issue_invariants(blocks, issues)

    assert all(i.block_id != "p_clean" for i in issues)
    assert all(i.block_id != "p_code" for i in issues)
    assert all(i.block_id != "p_en" for i in issues)

    bad_issues = [i for i in issues if i.block_id == "p_bad"]
    bad_codes = {i.rule_code for i in bad_issues}
    assert {"ascii_punct_in_zh", "unclosed_bracket", "fullwidth_digits"}.issubset(bad_codes)
    fw = next(i for i in bad_issues if i.rule_code == "fullwidth_digits")
    assert fw.original_text == "３６．５" and fw.suggested_text == "36.5"
    assert any(
        i.rule_code == "ascii_punct_in_zh" and i.original_text == ":" and i.suggested_text == "："
        for i in bad_issues
    )
    assert any(
        i.rule_code == "unclosed_bracket" and i.original_text == "《" for i in bad_issues
    )


def test_all_rules_can_be_disabled_independently():
    blocks = [
        make_block("h1", "概述", block_type="heading", heading_level=1, auto_number_prefix="1"),
        make_block("h2", "设计", block_type="heading", heading_level=1, auto_number_prefix="3"),
        make_block("p1", "通过 API 与 api 访问，见图 3-9，压力 500Mpa, 温度 ２５℃，采用 RTOS。"),
    ]
    all_off = {
        "numbering_and_refs": False,
        "term_consistency": False,
        "undefined_acronym": False,
        "unit_casing": False,
        "punctuation_and_width": False,
    }
    assert HardRulesChecker().check(blocks, enabled_rules=all_off, canonical_terms={"API"}) == []


def test_nospace_captions_continued_tables_appendix_and_chained_refs():
    blocks = [
        make_block("h1", "第1章系统概述", block_type="heading", heading_level=1),
        make_block("h1_s1", "第1节背景", block_type="heading", heading_level=2),
        make_block("h1_s3", "第3节目标", block_type="heading", heading_level=2),
        make_block("c1", "图1-1系统总体架构图"),
        make_block("c2", "表 1-1 参数配置表"),
        make_block("c2_cont", "表 1-1（续）参数配置表"),
        make_block("h_app", "附录A 接线说明", block_type="heading", heading_level=1),
        make_block("c_app1", "图 A-1 端子接线图"),
        make_block("c_af1", "附图 1 辅助拓扑"),
        make_block("c_f1", "图 1 独立示意"),
        make_block("p1", "详见图1-1、1-9 以及表 1-1~1-8，另有附图 1 与图 A-1。"),
    ]
    issues = HardRulesChecker().check(blocks)
    _assert_issue_invariants(blocks, issues)

    # 第3节 skips 第2节
    assert any(i.block_id == "h1_s3" and i.rule_code == "heading_skip" for i in issues)
    # Continued table caption 表 1-1（续） must NOT trigger caption_duplicate
    assert all(i.block_id != "c2_cont" for i in issues)
    # 附图 1 and 图 1 must NOT collide as duplicates, and 图 A-1 matches 附录A
    assert all(i.block_id not in {"c_app1", "c_af1", "c_f1"} for i in issues)
    # Chained & range dangling refs 1-9 and 1-8 MUST be caught, while valid refs pass
    dangling_texts = {i.original_text for i in issues if i.rule_code == "dangling_reference"}
    assert "1-9" in dangling_texts
    assert "1-8" in dangling_texts
    assert all("1-1" not in t and "A-1" not in t and "附图 1" not in t for t in dangling_texts)


def test_single_number_subheading_skip_from_start():
    blocks = [
        make_block("h1", "总览", block_type="heading", heading_level=1, auto_number_prefix="1"),
        make_block("h1_2", "二级跳号", block_type="heading", heading_level=2, auto_number_prefix="2"),
    ]
    issues = HardRulesChecker().check(blocks)
    _assert_issue_invariants(blocks, issues)
    assert any(i.block_id == "h1_2" and i.rule_code == "heading_skip" for i in issues)


def test_term_consistency_special_terms_frequency_override_and_en_heading():
    blocks = [
        make_block("h1", "Performance Evaluation", block_type="heading", heading_level=1),
        make_block("p_en", "The evaluation confirms steady performance."),
        make_block("p1", "通过 RS-485 与 TCP/IP 连接，后端采用 Node.js 和 api。"),
        make_block("p2", "备链路使用 RS485 与 tcp/ip，测试 node.js、api、api 和 API。"),
    ]
    # Without canonical_terms: frequency wins for api (3 vs 1)
    freq_issues = HardRulesChecker().check(blocks)
    _assert_issue_invariants(blocks, freq_issues)
    freq_pairs = {(i.original_text, i.suggested_text) for i in freq_issues if i.rule_code == "term_consistency"}
    assert ("RS485", "RS-485") in freq_pairs
    assert ("tcp/ip", "TCP/IP") in freq_pairs
    assert ("API", "api") in freq_pairs
    # English Title-Case heading words must NOT conflict with lowercase prose
    assert all(i.block_id not in {"h1", "p_en"} for i in freq_issues)

    # With canonical_terms: canonical overrides frequency and catches Node.js vs node.js
    canon_issues = HardRulesChecker().check(blocks, canonical_terms={"API", "Node.js"})
    _assert_issue_invariants(blocks, canon_issues)
    canon_pairs = {(i.original_text, i.suggested_text) for i in canon_issues if i.rule_code == "term_consistency"}
    assert ("api", "API") in canon_pairs
    assert ("node.js", "Node.js") in canon_pairs
    assert ("API", "api") not in canon_pairs


def test_undefined_acronym_glossary_and_non_def_parenthetical():
    blocks = [
        make_block("h_g", "缩略语", block_type="heading", heading_level=1),
        make_block("p_g", "SCADA 监控与数据采集系统"),
        make_block("h_1", "1 系统方案", block_type="heading", heading_level=1),
        make_block("p1", "使用 SCADA 采集数据，并通过 RTOS（见图 1-1）运行。"),
        make_block("p2", "本节介绍 MQTT，简称消息队列遥测传输协议。"),
    ]
    issues = HardRulesChecker().check(blocks, enabled_rules={"undefined_acronym": True})
    _assert_issue_invariants(blocks, issues)
    acronyms = [i.original_text for i in issues if i.rule_code == "undefined_acronym"]
    assert acronyms == ["RTOS"]


def test_unit_casing_ph_celsius_and_distinct_si_units():
    blocks = [
        make_block("p1", "溶液 PH 7.2 且 PH值为中性，实测温度 25°c 与 30 oC。"),
        make_block("p2", "合规写法：pH 7.0，温度 25℃，25 °C，功率 10 mW 与 10 MW，容量 10 MB 与 10 Mb。"),
    ]
    issues = HardRulesChecker().check(blocks)
    _assert_issue_invariants(blocks, issues)
    unit_issues = [i for i in issues if i.rule_code == "unit_casing"]
    fixes = [(i.original_text, i.suggested_text) for i in unit_issues]
    assert fixes.count(("PH", "pH")) == 2
    assert ("°c", "℃") in fixes
    assert ("oC", "℃") in fixes
    assert all(i.block_id != "p2" for i in unit_issues)


def test_brackets_mismatch_quotes_and_markdown_link_integration(tmp_path: Path):
    md_file = tmp_path / "sample.md"
    md_file.write_text(
        "# 1 概述\n\n"
        "详见[设计文档](https://example.com \"说明\")即可。\n\n"
        "系统（核心)存在混用，所谓“未闭合引号，参数 \"abc。\n\n"
        "```bash\n"
        "echo \"500Mpa, （未闭合\"\n"
        "```\n",
        encoding="utf-8",
    )
    parsed = parse_markdown(md_file)
    issues = HardRulesChecker().check(parsed.blocks)
    _assert_issue_invariants(parsed.blocks, issues)

    # Markdown link paragraph and fenced code block must have zero issues
    assert all(i.block_id != parsed.blocks[1].block_id for i in issues)
    assert all(i.block_id != parsed.blocks[3].block_id for i in issues)

    bad_block_issues = [i for i in issues if i.block_id == parsed.blocks[2].block_id]
    unclosed = [i for i in bad_block_issues if i.rule_code == "unclosed_bracket"]
    assert {i.original_text for i in unclosed} == {")", "“", '"'}
    # Cross-width mismatch ")" must not double-emit as ascii_punct_in_zh
    assert all(i.rule_code != "ascii_punct_in_zh" for i in bad_block_issues)


def test_docx_auto_numbering_and_field_integration(tmp_path: Path):
    w_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    content_types = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
  <Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>
</Types>"""
    rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""
    doc_rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" Target="numbering.xml"/>
</Relationships>"""
    styles_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="{w_ns}">
  <w:style w:type="paragraph" w:styleId="Heading1">
    <w:name w:val="heading 1"/>
    <w:pPr><w:outlineLvl w:val="0"/></w:pPr>
  </w:style>
</w:styles>"""
    numbering_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:numbering xmlns:w="{w_ns}">
  <w:abstractNum w:abstractNumId="1">
    <w:lvl w:ilvl="0">
      <w:start w:val="1"/>
      <w:numFmt w:val="decimal"/>
      <w:lvlText w:val="%1"/>
    </w:lvl>
  </w:abstractNum>
  <w:num w:numId="1"><w:abstractNumId w:val="1"/></w:num>
  <w:num w:numId="2">
    <w:abstractNumId w:val="1"/>
    <w:lvlOverride w:ilvl="0"><w:startOverride w:val="3"/></w:lvlOverride>
  </w:num>
</w:numbering>"""
    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{w_ns}">
  <w:body>
    <w:p>
      <w:pPr><w:pStyle w:val="Heading1"/><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr>
      <w:r><w:t>总体架构</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Heading1"/><w:numPr><w:ilvl w:val="0"/><w:numId w:val="2"/></w:numPr></w:pPr>
      <w:r><w:t>详细设计</w:t></w:r>
    </w:p>
    <w:p>
      <w:r><w:t>图 </w:t></w:r>
      <w:fldSimple w:instr=" STYLEREF 1 \\s "><w:r><w:t>2</w:t></w:r></w:fldSimple>
      <w:r><w:t>-</w:t></w:r>
      <w:fldSimple w:instr=" SEQ Figure \\* ARABIC "><w:r><w:t>1</w:t></w:r></w:fldSimple>
      <w:r><w:t> 域题注</w:t></w:r>
    </w:p>
    <w:p>
      <w:r><w:t>如见</w:t></w:r>
      <w:fldSimple w:instr=" REF _Ref123 \\h "><w:r><w:t>图 3-9</w:t></w:r></w:fldSimple>
      <w:r><w:t>所示，压力 500Mpa。</w:t></w:r>
    </w:p>
  </w:body>
</w:document>"""

    docx_path = tmp_path / "hard_rules_fields.docx"
    with zipfile.ZipFile(docx_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/_rels/document.xml.rels", doc_rels)
        zf.writestr("word/styles.xml", styles_xml)
        zf.writestr("word/numbering.xml", numbering_xml)
        zf.writestr("word/document.xml", document_xml)

    parsed = parse_docx(docx_path)
    assert [b.auto_number_prefix for b in parsed.blocks[:2]] == ["1", "3"]
    assert parsed.blocks[2].protected_spans
    assert parsed.blocks[3].protected_spans

    issues = HardRulesChecker().check(parsed.blocks)
    _assert_issue_invariants(parsed.blocks, issues)
    codes = {i.rule_code for i in issues}
    assert {"heading_skip", "caption_chapter_mismatch", "dangling_reference", "unit_casing"}.issubset(
        codes
    )


def test_appendix_captions_mismatch_duplicate_skip_and_dangling_ref():
    blocks = [
        make_block("h_app", "附录A 接线说明", block_type="heading", heading_level=1),
        make_block("c_a1", "图 A-1 端子接线图"),
        make_block("c_a1_dup", "图 A-1 重复端子图"),
        make_block("c_a3_skip", "图 A-3 跳号端子图"),
        make_block("c_b1_mis", "图 B-1 错章接线图"),
        make_block("c_ta1", "表 A.1 参数汇总"),
        make_block("c_en_t1", "Table A-1 Baseline"),
        make_block("c_en_t3", "Table A-3 Skipped"),
        make_block(
            "p_refs",
            "详见图 A-1、A-9 与表 A.1，另有 Table A-1、Figure A-8 及表 B.2。",
        ),
    ]
    issues = HardRulesChecker().check(blocks)
    _assert_issue_invariants(blocks, issues)

    assert any(i.block_id == "c_a1_dup" and i.rule_code == "caption_duplicate" for i in issues)
    assert any(i.block_id == "c_a3_skip" and i.rule_code == "caption_skip" for i in issues)
    assert any(i.block_id == "c_b1_mis" and i.rule_code == "caption_chapter_mismatch" for i in issues)
    assert any(i.block_id == "c_en_t3" and i.rule_code == "caption_skip" for i in issues)
    # Valid appendix captions must not emit errors
    assert all(i.block_id not in {"c_a1", "c_ta1", "c_en_t1"} for i in issues)

    dangling_texts = {i.original_text for i in issues if i.rule_code == "dangling_reference"}
    assert "A-9" in dangling_texts
    assert "Figure A-8" in dangling_texts
    assert any("B.2" in t for t in dangling_texts)
    # Valid appendix references must resolve cleanly
    assert all(
        "A-1" not in t and "A.1" not in t and "Table A-1" not in t for t in dangling_texts
    )


def test_quoted_strings_ending_in_digit_and_inch_notation():
    blocks = [
        make_block(
            "p_clean_multi",
            '标准 19" 机柜部署，版本号 "1.0.0"，状态码 "200"，协议 "TLS 1.3"，'
            '标准 "GB/T 28181"，节点 "node-01"。',
        ),
        make_block("p_clean_single", '当前版本号 "1.0.0" 已通过验收。'),
        make_block("p_unclosed", '当前版本号 "1.0.0 未闭合。'),
    ]
    issues = HardRulesChecker().check(blocks)
    _assert_issue_invariants(blocks, issues)

    unclosed = [i for i in issues if i.rule_code == "unclosed_bracket"]
    assert all(i.block_id not in {"p_clean_multi", "p_clean_single"} for i in unclosed)
    assert [i.block_id for i in unclosed] == ["p_unclosed"]
    assert unclosed[0].original_text == '"'


def test_clause_comma_decimals_and_section_numbers_not_chained_refs():
    blocks = [
        make_block("h1", "概述", block_type="heading", heading_level=1, auto_number_prefix="1"),
        make_block("c_f1", "图 1-1 系统架构图"),
        make_block("c_t1", "表 1-1 性能指标表"),
        make_block("p_sec", "结果详见图 1-1，3.2 节进一步分析。"),
        make_block("p_dec", "数据如表 1-1，0.85 秒内完成。"),
        make_block("p_en", "See Figure 1-1, 3.2 ms latency and 0.85 s timeout."),
        make_block("p_enum_unit", "详见图 1-1、3.2 节与表 1-1、1.5 倍增益。"),
        make_block("p_real_dangling", "表 1-9 列出了核心指标，图 1-9 分析了趋势，详见图 1-1、1-8。"),
    ]
    issues = HardRulesChecker().check(blocks)
    _assert_issue_invariants(blocks, issues)

    dangling = [i for i in issues if i.rule_code == "dangling_reference"]
    assert all(
        i.block_id not in {"p_sec", "p_dec", "p_en", "p_enum_unit"} for i in dangling
    )
    real_texts = {i.original_text for i in dangling if i.block_id == "p_real_dangling"}
    assert "表 1-9" in real_texts
    assert "图 1-9" in real_texts
    assert "1-8" in real_texts


def test_smart_apostrophe_in_english_words_vs_unmatched_single_quote():
    blocks = [
        make_block(
            "p_clean",
            "System’s latency follows Shannon’s theorem; we don’t ignore it’s impact "
            "on Dijkstra’s algorithm or users’ permissions, nor ‘don’t stop’.",
        ),
        make_block("p_stray_close", "系统架构’存在多余右单引号。"),
        make_block("p_unclosed_open", "所谓‘未闭合左单引号。"),
    ]
    issues = HardRulesChecker().check(blocks)
    _assert_issue_invariants(blocks, issues)

    unclosed = [i for i in issues if i.rule_code == "unclosed_bracket"]
    assert all(i.block_id != "p_clean" for i in unclosed)
    by_block = {i.block_id: i.original_text for i in unclosed}
    assert by_block == {"p_stray_close": "’", "p_unclosed_open": "‘"}


def test_cn_enum_headings_scoped_across_chapters_and_update_ancestors():
    # Outline pattern 1: 第1章 -> 一、/二、 ; 第2章 -> 一、/二、/二、(dup)
    blocks_1 = [
        make_block("c1", "第1章 引言", block_type="heading", heading_level=1),
        make_block("c1_1", "一、背景", block_type="heading", heading_level=2),
        make_block("c1_2", "二、目标", block_type="heading", heading_level=2),
        make_block("c2", "第2章 方案", block_type="heading", heading_level=1),
        make_block("c2_1", "一、架构", block_type="heading", heading_level=2),
        make_block("c2_2", "二、接口", block_type="heading", heading_level=2),
        make_block("c2_2_dup", "二、重复接口", block_type="heading", heading_level=2),
    ]
    issues_1 = HardRulesChecker().check(blocks_1)
    _assert_issue_invariants(blocks_1, issues_1)
    assert [(i.block_id, i.rule_code) for i in issues_1] == [("c2_2_dup", "heading_duplicate")]

    # Outline pattern 2: 一、概述 -> 1./2. ; 二、设计 -> 1./3.(skip)
    blocks_2 = [
        make_block("h1", "一、概述", block_type="heading", heading_level=1),
        make_block("h1_1", "1. 背景", block_type="heading", heading_level=2),
        make_block("h1_2", "2. 范围", block_type="heading", heading_level=2),
        make_block("h2", "二、设计", block_type="heading", heading_level=1),
        make_block("h2_1", "1. 架构", block_type="heading", heading_level=2),
        make_block("h2_3", "3. 跳号节", block_type="heading", heading_level=2),
    ]
    issues_2 = HardRulesChecker().check(blocks_2)
    _assert_issue_invariants(blocks_2, issues_2)
    assert [(i.block_id, i.rule_code) for i in issues_2] == [("h2_3", "heading_skip")]

    # Outline pattern 3: cn_enum level-2 starting at 二、 skips 一、
    blocks_3 = [
        make_block("h1", "第1章 引言", block_type="heading", heading_level=1),
        make_block("h1_2", "二、跳过第一小节", block_type="heading", heading_level=2),
    ]
    issues_3 = HardRulesChecker().check(blocks_3)
    _assert_issue_invariants(blocks_3, issues_3)
    assert [(i.block_id, i.rule_code) for i in issues_3] == [("h1_2", "heading_skip")]


def test_appendix_leadin_paragraph_does_not_hijack_chapter_context():
    blocks = [
        make_block("h1", "第1章 引言", block_type="heading", heading_level=1),
        make_block("h2", "第2章 方案设计", block_type="heading", heading_level=1),
        make_block("h2_s1", "一、接口概述", block_type="heading", heading_level=2),
        # Short body lead-in paragraphs mentioning 附录A must NOT hijack current_chapter or active_level_nums
        make_block("p_lead1", "附录A给出了以下接口定义："),
        make_block("p_lead2", "附录A中列出了全部参数："),
        make_block("p_lead3", "附录A 给出了以下接口定义："),
        make_block("p_lead4", "附录A 中列出了全部参数："),
        make_block("c2_1", "图 2-1 接口拓扑图"),
        make_block("c2_2", "表 2-1 参数配置表"),
        make_block("h2_s2", "二、参数说明", block_type="heading", heading_level=2),
        # Explicit no-space appendix heading MUST still switch current_chapter to "A"
        make_block("h_app_a", "附录A接线说明", block_type="heading", heading_level=1),
        make_block("c_a1", "图 A-1 端子接线图"),
        make_block("c_wrong_b", "图 B-1 错章图"),
        # Plain-text standalone appendix heading MUST still switch current_chapter to "B"
        make_block("p_app_b", "附录B 补充说明"),
        make_block("c_b2", "图 B-2 补充图"),
    ]
    issues = HardRulesChecker().check(blocks)
    _assert_issue_invariants(blocks, issues)

    # Zero false positives in Chapter 2 after 附录A lead-in paragraphs
    assert all(
        i.block_id not in {"p_lead1", "p_lead2", "p_lead3", "p_lead4", "c2_1", "c2_2", "h2_s2"}
        for i in issues
    )
    # Explicit no-space 附录A heading properly tracks chapter A
    assert all(i.block_id != "c_a1" for i in issues)
    assert any(
        i.block_id == "c_wrong_b" and i.rule_code == "caption_chapter_mismatch" for i in issues
    )
    # Plain-text 附录B heading switches chapter to B (so 图 B-2 is NOT a chapter mismatch)
    assert all(
        not (i.block_id == "c_b2" and i.rule_code == "caption_chapter_mismatch") for i in issues
    )


def test_space_and_tab_separated_captions_with_leading_zhong_or_ge_zero_false_positives():
    blocks_ch2_3 = [
        make_block("h2", "第2章 区域概况", block_type="heading", heading_level=1),
        make_block("c2_1", "图2.2-1  中核控制山东分公司所在地区域位置"),
        make_block("c2_2", "图2.2-2  中核控制山东分公司周边敏感目标分布"),
        make_block("p2", "项目所在地理位置见图2.2-1，周边敏感点分布见图2.2-2。"),
        make_block("h3", "第3章 总平面布置", block_type="heading", heading_level=1),
        make_block("c3_1", "图 3.1-1\t  中核控制山东分公司总平面布置图"),
        make_block("p3", "厂区总体平面布局见图 3.1-1。"),
    ]
    issues_ch2_3 = HardRulesChecker().check(blocks_ch2_3)
    _assert_issue_invariants(blocks_ch2_3, issues_ch2_3)
    assert issues_ch2_3 == []

    blocks_ch10 = [
        make_block("h10", "第10章 个体防护", block_type="heading", heading_level=1),
        make_block("c10_1", "表 10.1-1\t  个人使用的职业病防护用品配备情况一览表"),
        make_block("p10", "各岗位防护用品配备情况见表 10.1-1。"),
    ]
    issues_ch10 = HardRulesChecker().check(blocks_ch10)
    _assert_issue_invariants(blocks_ch10, issues_ch10)
    assert issues_ch10 == []

    # Space-separated captions starting with single-char 是/为 (e.g. 是否..., 为期...) must parse
    # cleanly on plain paragraphs (single-char 是/为 only reject when directly attached).
    blocks_ch5 = [
        make_block("h5", "第5章 标准符合性", block_type="heading", heading_level=1),
        make_block("c5_t1", "表 5-1  是否满足职业卫生标准汇总表"),
        make_block("c5_f1", "图 5-1  为期三年的噪声监测趋势图"),
        make_block("p5", "标准符合性详见表 5-1，历年监测走势见图 5-1。"),
    ]
    issues_ch5 = HardRulesChecker().check(blocks_ch5)
    _assert_issue_invariants(blocks_ch5, issues_ch5)
    assert issues_ch5 == []


def test_attached_preposition_classifier_and_clause_prose_not_treated_as_captions():
    # When captions are NOT defined, prose lines starting with label+attached particle/clause
    # or ending with a lead-in colon must NOT register as captions, so body references remain dangling.
    blocks_undef = [
        make_block("h2", "第2章 系统设计", block_type="heading", heading_level=1),
        make_block("p_attached_zh", "图2.2-1中展示了系统架构"),
        make_block("p_attached_ge", "表10.1-1个参数如下"),
        make_block("p_attached_shi", "表5-2是核心配置参数"),
        make_block("p_attached_wei", "图5-2为整体拓扑结构"),
        make_block("p_clause_period", "图2.2-1所示为整体布局。"),
        make_block("p_plain_trailing_colon", "表 3-1 车间主要检测结果："),
        make_block("p_ref", "综合情况详见图2.2-1、图5-2、表10.1-1、表5-2及表 3-1。"),
    ]
    issues_undef = HardRulesChecker().check(blocks_undef)
    _assert_issue_invariants(blocks_undef, issues_undef)
    assert all(
        i.rule_code not in {"caption_duplicate", "caption_skip", "caption_chapter_mismatch"}
        for i in issues_undef
    )
    dangling_p_ref = {
        i.original_text
        for i in issues_undef
        if i.block_id == "p_ref" and i.rule_code == "dangling_reference"
    }
    assert any("2.2-1" in t for t in dangling_p_ref)
    assert any("5-2" in t for t in dangling_p_ref)
    assert any("10.1-1" in t for t in dangling_p_ref)
    assert any("3-1" in t for t in dangling_p_ref)
    # Plain-paragraph trailing-colon lead-in itself is treated as a body reference (not a caption)
    assert any(
        i.block_id == "p_plain_trailing_colon"
        and i.rule_code == "dangling_reference"
        and "3-1" in i.original_text
        for i in issues_undef
    )

    # When the real captions ARE defined, the same prose lines must NOT trigger caption_duplicate.
    blocks_def = [
        make_block("h2", "第2章 系统设计", block_type="heading", heading_level=1),
        make_block("c_f", "图2.2-1  中核控制山东分公司所在地区域位置"),
        make_block("p_attached_zh", "图2.2-1中展示了系统架构"),
        make_block("p_clause_period", "图2.2-1所示为整体布局。"),
    ]
    issues_def = HardRulesChecker().check(blocks_def)
    _assert_issue_invariants(blocks_def, issues_def)
    assert issues_def == []


def test_wide_space_aligned_caption_uses_collapsed_length():
    wide_caption_1 = "表15-1" + (" " * 60) + "中核控制山东分公司职业病危害现状评价检测结果汇总一览表"
    wide_caption_2 = "表15-2" + (" " * 80) + "职业病危害现状汇总表"
    long_prose_after_collapse = "表15-9 " + ("这是一段即使折叠空白后依然超过九十个字符的普通正文说明段落" * 4)
    assert len(wide_caption_1) > 90
    assert len(wide_caption_2) > 90
    assert len(long_prose_after_collapse) > 90

    blocks = [
        make_block("h15", "第15章 汇总", block_type="heading", heading_level=1),
        make_block("c15_1", wide_caption_1),
        make_block("c15_2", wide_caption_2),
        make_block("p15", "现状评价汇总数据详见表15-1及表15-2。"),
        make_block("p15_long", long_prose_after_collapse),
    ]
    issues = HardRulesChecker().check(blocks)
    _assert_issue_invariants(blocks, issues)
    assert all(i.block_id not in {"h15", "c15_1", "c15_2", "p15"} for i in issues)
    # Over-90-char body prose starting with 表15-9 is still excluded as a caption and flagged as dangling ref
    assert any(
        i.block_id == "p15_long" and i.rule_code == "dangling_reference" and "15-9" in i.original_text
        for i in issues
    )


def test_structural_caption_context_allows_visual_table_centered_and_caption_style():
    blocks = [
        make_block("h3", "第3章 现场调查", block_type="heading", heading_level=1),
        # Adjacent to has_drawing visual block -> allows title starting with 展示
        make_block("img_draw", "", editable=False, source_meta={"has_drawing": True}),
        make_block("c_f1", "图 3-1  展示大厅平面布置图"),
        # Adjacent to images visual block -> allows title starting with 显示
        make_block(
            "img_pic",
            "",
            editable=False,
            source_meta={"images": [{"media_name": "image1.png", "content_type": "image/png"}]},
        ),
        make_block("c_f2", "图 3-2  显示屏安装位置示意图"),
        # alignment="center" -> allows title starting with multi-char clause word 反映
        make_block("c_f3", "图 3-3  反映厂区周边敏感目标分布图", source_meta={"alignment": "center"}),
        # is_caption_style=True -> allows title starting with 统计
        make_block("c_t1", "表 3-1  统计汇总一览表", source_meta={"is_caption_style": True}),
        # Adjacent to table_cell -> allows title starting with 对比
        make_block("c_t2", "表 3-2  对比分析结果表"),
        make_block("tc1", "项目", block_type="table_cell"),
        # Valid references to all 5 captions
        make_block("p_ok", "详见图 3-1、3-2、3-3 及表 3-1、3-2。"),
        # Negative guard: explicit prose sentence adjacent to a drawing must STILL be rejected
        make_block("p_prose_near_img", "图 3-9 展示了不存在的拓扑结构。"),
        make_block("img_draw2", "", editable=False, source_meta={"has_drawing": True}),
    ]
    issues = HardRulesChecker().check(blocks)
    _assert_issue_invariants(blocks, issues)

    # All 5 structurally-signaled captions and valid references produce zero issues
    assert all(
        i.block_id not in {"c_f1", "c_f2", "c_f3", "c_t1", "c_t2", "p_ok"}
        for i in issues
    )
    # Prose sentence next to drawing is still detected as dangling reference
    assert any(
        i.block_id == "p_prose_near_img"
        and i.rule_code == "dangling_reference"
        and "3-9" in i.original_text
        for i in issues
    )


def test_toc_blocks_tab_separated_and_partial_protected_spans_avoid_dangling_ref_fp():
    blocks = [
        # TOC blocks must be ignored in Pass 1, Pass 2, and non-structural rules
        make_block(
            "toc1",
            "15 附表\t90",
            protected_spans=[ProtectedSpan(start=6, end=8, kind="field")],
            source_meta={"is_toc": True, "style_id": "TOC1"},
        ),
        make_block(
            "toc2",
            "表 6.2-2 职业病危害因素检测结果目录项 (500Mpa, RTOS)\t45",
            protected_spans=[ProtectedSpan(start=36, end=38, kind="field")],
            source_meta={"is_toc": True, "style_id": "TOC2"},
        ),
        make_block("h6", "第6章 监测与评价", block_type="heading", heading_level=1),
        # Non-TOC tab-separated lines with protected page numbers -> must NOT join across \t
        make_block(
            "p_tab_field",
            "15 附表\t90",
            protected_spans=[ProtectedSpan(start=6, end=8, kind="field")],
        ),
        make_block("p_bare_zh_tab", "附表\t90"),
        # Non-TOC space-separated line where ONLY page number is inside a protected_span
        # (boundary-crossing partial overlap, unlike a complete Word REF field) -> must NOT fire
        make_block(
            "p_space_partial_field",
            "15 附表 90",
            protected_spans=[ProtectedSpan(start=6, end=8, kind="field")],
        ),
        # English tab-separated line must also NOT join across \t
        make_block("p_en_tab", "Table\t90"),
        # Real missing reference MUST still be detected
        make_block("p_real_dangling", "车间现场检测结果见表6.2-2。"),
    ]
    issues = HardRulesChecker().check(blocks, enabled_rules={"undefined_acronym": True})
    _assert_issue_invariants(blocks, issues)

    assert all(
        i.block_id
        not in {
            "toc1",
            "toc2",
            "p_tab_field",
            "p_bare_zh_tab",
            "p_space_partial_field",
            "p_en_tab",
        }
        for i in issues
    )
    dangling = [i for i in issues if i.rule_code == "dangling_reference"]
    assert len(dangling) == 1
    assert dangling[0].block_id == "p_real_dangling"
    assert dangling[0].original_text == "见表6.2-2"


def test_docx_toc_visual_caption_end_to_end_integration(tmp_path: Path):
    w_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    v_ns = "urn:schemas-microsoft-com:vml"
    content_types = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>"""
    rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""
    doc_rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"""
    styles_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="{w_ns}">
  <w:style w:type="paragraph" w:styleId="Heading1">
    <w:name w:val="heading 1"/>
    <w:pPr><w:outlineLvl w:val="0"/></w:pPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="TOC1">
    <w:name w:val="toc 1"/>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Caption">
    <w:name w:val="caption"/>
  </w:style>
</w:styles>"""
    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{w_ns}" xmlns:v="{v_ns}">
  <w:body>
    <w:p>
      <w:pPr><w:pStyle w:val="TOC1"/></w:pPr>
      <w:r><w:t>15 附表</w:t></w:r>
      <w:r><w:tab/></w:r>
      <w:fldSimple w:instr=" PAGEREF _Toc1 \\h "><w:r><w:t>90</w:t></w:r></w:fldSimple>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Heading1"/></w:pPr>
      <w:r><w:t>第2章 区域概况</w:t></w:r>
    </w:p>
    <w:p>
      <w:r><w:pict><v:shape style="width:120pt;height:60pt"><v:textbox><w:txbxContent><w:p><w:r><w:t>工艺流程图</w:t></w:r></w:p></w:txbxContent></v:textbox></v:shape></w:pict></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:jc w:val="center"/></w:pPr>
      <w:r><w:t xml:space="preserve">图2.2-1  中核控制山东分公司所在地区域位置</w:t></w:r>
    </w:p>
    <w:p>
      <w:r><w:pict><v:shape style="width:120pt;height:60pt"/></w:pict></w:r>
    </w:p>
    <w:p>
      <w:r><w:t xml:space="preserve">图2.2-2  展示大厅总平面布置图</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Caption"/></w:pPr>
      <w:r><w:t>表 2.2-1</w:t></w:r>
      <w:r><w:tab/></w:r>
      <w:r><w:t xml:space="preserve">  统计汇总一览表</w:t></w:r>
    </w:p>
    <w:p>
      <w:r><w:t>详见图2.2-1、图2.2-2、表 2.2-1，以及缺失的表6.2-2。</w:t></w:r>
    </w:p>
  </w:body>
</w:document>"""

    docx_path = tmp_path / "toc_visual_captions.docx"
    with zipfile.ZipFile(docx_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/_rels/document.xml.rels", doc_rels)
        zf.writestr("word/styles.xml", styles_xml)
        zf.writestr("word/document.xml", document_xml)

    parsed = parse_docx(docx_path)
    issues = HardRulesChecker().check(parsed.blocks)
    _assert_issue_invariants(parsed.blocks, issues)

    assert len(issues) == 1
    assert issues[0].rule_code == "dangling_reference"
    assert issues[0].original_text == "表6.2-2"


def test_table_cell_multiparagraph_brackets_balanced_across_paragraphs_and_unclosed_still_flagged():
    blocks = [
        # Cell (0, 1, 2): Chinese parentheses balanced across 2 paragraphs -> 0 unclosed_bracket
        make_block(
            "cell_ok_paren_0",
            "火焰钎焊（燃料为天然",
            block_type="table_cell",
            order_index=10,
            source_meta={"table_idx": 0, "row_idx": 1, "col_idx": 2, "para_idx": 0},
        ),
        make_block(
            "cell_ok_paren_1",
            "气，由市政供气管道供给）",
            block_type="table_cell",
            order_index=11,
            source_meta={"table_idx": 0, "row_idx": 1, "col_idx": 2, "para_idx": 1},
        ),
        # Cell (0, 1, 3): Book title quotes balanced across 2 paragraphs -> 0 unclosed_bracket
        make_block(
            "cell_ok_book_0",
            "GBZ/T300.60-2017《工作场所空气有毒物质测定 第60部分：戊烷、己烷、",
            block_type="table_cell",
            order_index=20,
            source_meta={"table_idx": 0, "row_idx": 1, "col_idx": 3, "para_idx": 0},
        ),
        make_block(
            "cell_ok_book_1",
            "和壬烷》",
            block_type="table_cell",
            order_index=21,
            source_meta={"table_idx": 0, "row_idx": 1, "col_idx": 3, "para_idx": 1},
        ),
        # Cell (0, 2, 0): Non-contiguous & out-of-order input blocks sorted by order_index -> 0 unclosed_bracket
        make_block(
            "cell_ooo_1",
            "尾段闭合）",
            block_type="table_cell",
            order_index=31,
            source_meta={"table_idx": 0, "row_idx": 2, "col_idx": 0, "para_idx": 1},
        ),
        make_block(
            "cell_interleaved",
            "独立正常单元格",
            block_type="table_cell",
            order_index=32,
            source_meta={"table_idx": 0, "row_idx": 2, "col_idx": 1, "para_idx": 0},
        ),
        make_block(
            "cell_ooo_0",
            "首段开启（内容",
            block_type="table_cell",
            order_index=30,
            source_meta={"table_idx": 0, "row_idx": 2, "col_idx": 0, "para_idx": 0},
        ),
        # Cell (0, 3, 1): Real unclosed bracket in same cell -> flagged at exact original block_id & offset
        make_block(
            "cell_unclosed_0",
            "坐姿：手工作业（正常情况下，",
            block_type="table_cell",
            order_index=40,
            source_meta={"table_idx": 0, "row_idx": 3, "col_idx": 1, "para_idx": 0},
        ),
        make_block(
            "cell_unclosed_1",
            "如打字、缝纫等",
            block_type="table_cell",
            order_index=41,
            source_meta={"table_idx": 0, "row_idx": 3, "col_idx": 1, "para_idx": 1},
        ),
        # Cell (0, 4, 1): Cross-width mismatch across paragraphs in same cell -> anchored to closer
        make_block(
            "cell_cross_width_0",
            "自动氩弧焊机（型号",
            block_type="table_cell",
            order_index=50,
            source_meta={"table_idx": 0, "row_idx": 4, "col_idx": 1, "para_idx": 0},
        ),
        make_block(
            "cell_cross_width_1",
            "艾美特)",
            block_type="table_cell",
            order_index=51,
            source_meta={"table_idx": 0, "row_idx": 4, "col_idx": 1, "para_idx": 1},
        ),
        # Different cells (0, 5, 2) vs (0, 6, 2) must NEVER balance each other
        make_block(
            "cell_diff_row_a",
            "甲单元格（未闭合",
            block_type="table_cell",
            order_index=60,
            source_meta={"table_idx": 0, "row_idx": 5, "col_idx": 2, "para_idx": 0},
        ),
        make_block(
            "cell_diff_row_b",
            "乙单元格闭合）",
            block_type="table_cell",
            order_index=61,
            source_meta={"table_idx": 0, "row_idx": 6, "col_idx": 2, "para_idx": 0},
        ),
        # table_cell blocks lacking cell coordinates must NEVER be grouped together
        make_block(
            "cell_nometa_a",
            "无坐标甲（",
            block_type="table_cell",
            order_index=70,
        ),
        make_block(
            "cell_nometa_b",
            "无坐标乙）",
            block_type="table_cell",
            order_index=71,
        ),
    ]

    issues = HardRulesChecker().check(blocks)
    _assert_issue_invariants(blocks, issues)

    unclosed = [i for i in issues if i.rule_code == "unclosed_bracket"]
    flagged = {(i.block_id, i.start_offset, i.original_text) for i in unclosed}

    # Balanced same-cell multi-paragraph pairs (including out-of-order) must produce 0 issues
    for ok_id in (
        "cell_ok_paren_0",
        "cell_ok_paren_1",
        "cell_ok_book_0",
        "cell_ok_book_1",
        "cell_ooo_0",
        "cell_ooo_1",
        "cell_interleaved",
    ):
        assert all(i.block_id != ok_id for i in unclosed), f"Unexpected FP on {ok_id}"

    # Real unclosed / cross-width / cross-cell / no-meta brackets must be anchored accurately
    assert flagged == {
        ("cell_unclosed_0", 7, "（"),
        ("cell_cross_width_1", 3, ")"),
        ("cell_diff_row_a", 4, "（"),
        ("cell_diff_row_b", 6, "）"),
        ("cell_nometa_a", 4, "（"),
        ("cell_nometa_b", 4, "）"),
    }

    # Nested unclosed bracket + straight quote + is_toc exclusion inside same cell
    nested_blocks = [
        make_block(
            "nest_0",
            '外层（内层《未闭合，带"引号开始',
            block_type="table_cell",
            order_index=0,
            source_meta={"table_idx": 1, "row_idx": 0, "col_idx": 0, "para_idx": 0},
        ),
        make_block(
            "nest_toc",
            "忽略目录行》）",
            block_type="table_cell",
            order_index=1,
            source_meta={"table_idx": 1, "row_idx": 0, "col_idx": 0, "para_idx": 1, "is_toc": True},
        ),
        make_block(
            "nest_1",
            '引号结束"与外层闭合）',
            block_type="table_cell",
            order_index=2,
            source_meta={"table_idx": 1, "row_idx": 0, "col_idx": 0, "para_idx": 2},
        ),
        make_block(
            "quote_unclosed_0",
            '首段未闭合"引号',
            block_type="table_cell",
            order_index=3,
            source_meta={"table_idx": 1, "row_idx": 0, "col_idx": 1, "para_idx": 0},
        ),
        make_block(
            "quote_unclosed_1",
            "次段无闭合引号",
            block_type="table_cell",
            order_index=4,
            source_meta={"table_idx": 1, "row_idx": 0, "col_idx": 1, "para_idx": 1},
        ),
    ]
    nested_issues = HardRulesChecker().check(nested_blocks)
    _assert_issue_invariants(nested_blocks, nested_issues)
    nested_unclosed = {
        (i.block_id, i.start_offset, i.original_text)
        for i in nested_issues
        if i.rule_code == "unclosed_bracket"
    }
    assert nested_unclosed == {
        ("nest_0", 5, "《"),
        ("quote_unclosed_0", 5, '"'),
    }


def test_docx_merged_table_cells_bracket_balance_integration(tmp_path: Path):
    w_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    content_types = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""
    rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""
    # Row 0: col_span=2 merged cell with 2 balanced paragraphs.
    # Row 1: col 0 has vMerge="restart" (row_span=2) with 2 balanced paragraphs; col 1 has unclosed "（".
    # Row 2: col 0 has vMerge continue (empty); col 1 has stray "）" (must NOT balance Row 1 col 1!).
    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{w_ns}">
  <w:body>
    <w:tbl>
      <w:tblGrid><w:gridCol w:w="4000"/><w:gridCol w:w="4000"/></w:tblGrid>
      <w:tr>
        <w:tc>
          <w:tcPr><w:gridSpan w:val="2"/></w:tcPr>
          <w:p><w:r><w:t>横向合并单元格（首段内容</w:t></w:r></w:p>
          <w:p><w:r><w:t>次段闭合）</w:t></w:r></w:p>
        </w:tc>
      </w:tr>
      <w:tr>
        <w:tc>
          <w:tcPr><w:vMerge w:val="restart"/></w:tcPr>
          <w:p><w:r><w:t>纵向合并《工业企业设计卫生标准</w:t></w:r></w:p>
          <w:p><w:r><w:t>第1部分》</w:t></w:r></w:p>
        </w:tc>
        <w:tc>
          <w:p><w:r><w:t>相邻单元格上行（缺闭合</w:t></w:r></w:p>
        </w:tc>
      </w:tr>
      <w:tr>
        <w:tc>
          <w:tcPr><w:vMerge/></w:tcPr>
          <w:p/>
        </w:tc>
        <w:tc>
          <w:p><w:r><w:t>相邻单元格下行多闭合）</w:t></w:r></w:p>
        </w:tc>
      </w:tr>
    </w:tbl>
  </w:body>
</w:document>"""

    docx_path = tmp_path / "merged_cells_brackets.docx"
    with zipfile.ZipFile(docx_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", document_xml)

    parsed = parse_docx(docx_path)
    issues = HardRulesChecker().check(parsed.blocks)
    _assert_issue_invariants(parsed.blocks, issues)

    unclosed = [i for i in issues if i.rule_code == "unclosed_bracket"]
    block_map = {b.block_id: b for b in parsed.blocks}
    assert [(block_map[i.block_id].text, i.start_offset, i.original_text) for i in unclosed] == [
        ("相邻单元格上行（缺闭合", 7, "（"),
        ("相邻单元格下行多闭合）", 10, "）"),
    ]


def test_undefined_acronym_skips_gbz_ws_aq_hj_standard_codes():
    import re

    from app.engine.standard_prefixes import (
        STANDARD_CODE_PREFIX_REGEX_ALT,
        STANDARD_CODE_PREFIXES,
    )

    assert {"GBZ", "WS", "AQ", "HJ", "JJG", "JJF", "HAF", "HAD", "JGJ", "CJJ"}.issubset(
        STANDARD_CODE_PREFIXES
    )
    branches = STANDARD_CODE_PREFIX_REGEX_ALT.split("|")
    bases = [re.match(r"^[A-Z/]+", branch).group(0) for branch in branches]  # type: ignore[union-attr]
    assert bases.index("ISO/IEC") < bases.index("ISO")
    assert bases.index("GBZ") < bases.index("GB")
    assert bases.index("GJB") < bases.index("GB")
    assert all(len(bases[i]) >= len(bases[i + 1]) for i in range(len(bases) - 1))

    blocks = [
        make_block(
            "p_std",
            "依据 GBZ 331-2024、GBZ/T 196-2025、GBZ/T300.60-2017、WS/T 754、"
            "WS/T751-2015、AQ 3013、HJ 2.2、JJG 188、JJF 1059、HAF 003、"
            "HAD 102/01、EJ/T 1042、YY/T 0287、DB 11/T 1234、JGJ 146、CJJ 1、"
            "SL 352、SY/T 6276、MH/T 4001 执行评估。",
            order_index=0,
        ),
        make_block(
            "p_undef",
            "边缘控制器采用 RTOS 调度，并经由 WS 接口回传数据。",
            order_index=1,
        ),
    ]
    issues = HardRulesChecker().check(blocks, enabled_rules={"undefined_acronym": True})
    _assert_issue_invariants(blocks, issues)

    acronyms = [i for i in issues if i.rule_code == "undefined_acronym"]
    assert [(i.block_id, i.original_text) for i in acronyms] == [
        ("p_undef", "RTOS"),
        ("p_undef", "WS"),
    ]






