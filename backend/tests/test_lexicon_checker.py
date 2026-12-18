from __future__ import annotations

import time

import pytest

from app.corpus.repository import CorpusRepository, ProfileRepository
from app.engine.builtin_data import BUILTIN_CONFUSIONS, BUILTIN_UNIT_RULES
from app.engine.lexicon_checker import LexiconChecker
from app.models.schemas import ProtectedSpan
from tests.helpers import make_block


def _assert_valid_issues(blocks_by_id: dict[str, str], issues: list) -> None:
    by_block: dict[str, list[tuple[int, int]]] = {}
    for issue in issues:
        assert issue.source == "lexicon"
        assert issue.is_paragraph_level is False
        text = blocks_by_id[issue.block_id]
        assert 0 <= issue.start_offset < issue.end_offset <= len(text)
        assert text[issue.start_offset : issue.end_offset] == issue.original_text
        by_block.setdefault(issue.block_id, []).append(
            (issue.start_offset, issue.end_offset)
        )

    for block_id, spans in by_block.items():
        spans.sort()
        for prev, curr in zip(spans, spans[1:]):
            assert prev[1] <= curr[0], f"Overlapping issues in {block_id}: {prev} vs {curr}"


# ---------------------------------------------------------------------------
# Required tests from Task 5 brief
# ---------------------------------------------------------------------------


def test_homophone_and_edit_distance_typo_against_domain_lexicon(tmp_db):
    repo = CorpusRepository(tmp_db)
    repo.upsert_term(
        term="微服务组件", term_type="manual_standard", frequency=15, tag_id="global"
    )
    repo.upsert_term(
        term="部署架构", term_type="manual_standard", frequency=12, tag_id="global"
    )
    checker = LexiconChecker(tmp_db)
    block = make_block("b1", "核心微服务组健采用高可用部暑架构上线。")
    issues = checker.check([block], "default")
    _assert_valid_issues({"b1": block.text}, issues)
    fixes = {(i.original_text, i.suggested_text) for i in issues}
    assert ("微服务组健", "微服务组件") in fixes
    assert ("部暑架构", "部署架构") in fixes
    # Lexicon multi-char matches must not be shadowed by 2-char BUILTIN_CONFUSIONS
    assert ("组健", "组件") not in fixes
    assert ("部暑", "部署") not in fixes


def test_confused_concept_context_keywords_and_advisory_mode(tmp_db):
    repo = CorpusRepository(tmp_db)
    repo.upsert_confusion_rule(
        wrong_text="并发",
        canonical_text="并行",
        rule_kind="confused_concept",
        context_keywords=["多核同时执行", "物理同时"],
        explanation="多核物理同时执行应称并行",
        severity="warning",
        tag_id="global",
    )
    repo.upsert_confusion_rule(
        wrong_text="吞吐量",
        canonical_text="带宽",
        rule_kind="confused_concept",
        context_keywords=[],
        explanation="请核对吞吐量（实际处理速率）与带宽（理论容量上限）的语境区分",
        severity="warning",
        tag_id="global",
    )
    checker = LexiconChecker(tmp_db)

    b1 = make_block("b1", "两个线程在多核同时执行属于并发计算。")
    issues_hit = checker.check([b1], "default")
    _assert_valid_issues({"b1": b1.text}, issues_hit)
    assert len(issues_hit) == 1
    assert issues_hit[0].original_text == "并发"
    assert issues_hit[0].suggested_text == "并行"
    assert issues_hit[0].category == "confused_concept"
    assert "并行" in issues_hit[0].reason

    b2 = make_block("b2", "系统支持高并发连接。")
    assert len(checker.check([b2], "default")) == 0

    # Keyword in a DIFFERENT sentence of the same block must not trigger
    b3 = make_block("b3", "两个线程在多核同时执行完成计算。系统另外支持高并发连接。")
    assert len(checker.check([b3], "default")) == 0

    # Empty context_keywords -> advisory mode with severity="info" and explanation
    b4 = make_block("b4", "链路实测吞吐量达到预期指标。")
    advisory_issues = checker.check([b4], "default")
    _assert_valid_issues({"b4": b4.text}, advisory_issues)
    assert len(advisory_issues) == 1
    assert advisory_issues[0].original_text == "吞吐量"
    assert advisory_issues[0].category == "confused_concept"
    assert advisory_issues[0].severity == "info"
    assert "带宽" in advisory_issues[0].reason


def test_two_char_false_positive_guard_and_whitelist_highest_precedence(tmp_db):
    # Review Focus #5
    repo = CorpusRepository(tmp_db)
    profiles = ProfileRepository(tmp_db)
    repo.upsert_term(term="组件", term_type="auto_mined", frequency=20, tag_id="global")
    repo.upsert_term(term="网关", term_type="auto_mined", frequency=20, tag_id="global")
    repo.upsert_confusion_rule(
        wrong_text="阻容",
        canonical_text="阻容元件",
        rule_kind="typo",
        context_keywords=[],
        explanation="测试全局规则",
        severity="error",
        tag_id="global",
    )
    tag = repo.create_tag("硬件组", "")
    repo.upsert_term(term="阻容", term_type="whitelist", frequency=1, tag_id=tag["id"])
    profiles.bind_tags("default", ["global", tag["id"]], primary_tag_id=tag["id"])

    block = make_block("b1", "本组织负责网络运维，采用阻容滤波。")
    issues = LexiconChecker(tmp_db).check([block], "default")
    _assert_valid_issues({"b1": block.text}, issues)
    assert all(i.original_text not in {"组织", "网络", "阻容"} for i in issues)


# ---------------------------------------------------------------------------
# Built-in data verification
# ---------------------------------------------------------------------------


def test_builtin_data_completeness_and_hygiene():
    assert len(BUILTIN_CONFUSIONS) >= 60
    wrong_seen: set[str] = set()
    pairs: set[tuple[str, str]] = set()
    for wrong, canonical, explanation in BUILTIN_CONFUSIONS:
        assert wrong and canonical and explanation
        assert wrong != canonical
        assert wrong not in wrong_seen, f"Duplicate wrong_text in BUILTIN_CONFUSIONS: {wrong}"
        wrong_seen.add(wrong)
        pairs.add((wrong, canonical))

    # Required by downstream Tasks 8 & 9 integration tests
    assert ("部暑", "部署") in pairs
    assert ("组健", "组件") in pairs
    assert ("并法", "并发") in pairs

    required_units = {
        "Mpa": "MPa",
        "mpa": "MPa",
        "kw": "kW",
        "khz": "kHz",
        "mhz": "MHz",
        "ghz": "GHz",
        "mbps": "Mbps",
        "gbps": "Gbps",
        "kbps": "kbps",
        "kpa": "kPa",
        "gpa": "GPa",
        "mw": "MW",
        "kv": "kV",
        "mv": "mV",
        "ma": "mA",
        "ka": "kA",
        "db": "dB",
        "hz": "Hz",
    }
    for k, expected in required_units.items():
        assert BUILTIN_UNIT_RULES.get(k) == expected

    # Valid canonical SI units must not be corrupted into different units
    for valid_unit in ("mW", "MW", "mV", "MV", "mA", "MA", "MB", "Mb", "MPa", "kW", "kHz", "MHz", "GHz"):
        if valid_unit in BUILTIN_UNIT_RULES:
            assert BUILTIN_UNIT_RULES[valid_unit] == valid_unit


# ---------------------------------------------------------------------------
# Strict 5-tier conflict priority & tag/active isolation
# ---------------------------------------------------------------------------


def test_strict_conflict_priority_hierarchy_and_tag_scoping(tmp_db):
    repo = CorpusRepository(tmp_db)
    profiles = ProfileRepository(tmp_db)
    domain_tag = repo.create_tag("电力工程", "电力领域词库")
    unbound_tag = repo.create_tag("未绑定组", "不应生效")

    # Domain confusion rule vs global confusion rule on same wrong_text
    repo.upsert_confusion_rule(
        wrong_text="过载保护器",
        canonical_text="热过载继电器",
        rule_kind="deprecated_term",
        explanation="电力领域规范术语",
        severity="warning",
        tag_id=domain_tag["id"],
    )
    repo.upsert_confusion_rule(
        wrong_text="过载保护器",
        canonical_text="过载保护装置",
        rule_kind="deprecated_term",
        explanation="全局规范术语",
        severity="warning",
        tag_id="global",
    )

    # Global confusion rule overrides lexicon & builtin
    repo.upsert_confusion_rule(
        wrong_text="部暑",
        canonical_text="现场部署",
        rule_kind="typo",
        explanation="全局强制改写",
        severity="error",
        tag_id="global",
    )

    # Whitelist overrides even domain confusion rule and builtin
    repo.upsert_confusion_rule(
        wrong_text="双碳网关",
        canonical_text="碳排网关",
        rule_kind="typo",
        explanation="不应生效，已被白名单覆盖",
        severity="error",
        tag_id=domain_tag["id"],
    )
    repo.upsert_term(term="双碳", term_type="whitelist", frequency=1, tag_id=domain_tag["id"])

    # Inactive rule and unbound-tag rule must not trigger
    repo.upsert_confusion_rule(
        wrong_text="停用测试词",
        canonical_text="正常词",
        rule_kind="typo",
        explanation="已停用",
        severity="error",
        tag_id="global",
        is_active=False,
    )
    repo.upsert_confusion_rule(
        wrong_text="未绑定测试词",
        canonical_text="正常词",
        rule_kind="typo",
        explanation="未绑定分组",
        severity="error",
        tag_id=unbound_tag["id"],
    )

    profiles.bind_tags("default", ["global", domain_tag["id"]], primary_tag_id=domain_tag["id"])

    # Also keep one untouched builtin typo ("组健" -> "组件")
    block = make_block(
        "b1",
        "装置采用过载保护器完成部暑，核心组健连接双碳网关，忽略停用测试词和未绑定测试词。",
    )
    issues = LexiconChecker(tmp_db).check([block], "default")
    _assert_valid_issues({"b1": block.text}, issues)
    by_orig = {i.original_text: i for i in issues}

    assert by_orig["过载保护器"].suggested_text == "热过载继电器"
    assert by_orig["过载保护器"].category == "deprecated_term"
    assert by_orig["部暑"].suggested_text == "现场部署"
    assert by_orig["组健"].suggested_text == "组件"
    assert "双碳网关" not in by_orig
    assert "停用测试词" not in by_orig
    assert "未绑定测试词" not in by_orig


def test_unknown_profile_and_empty_tags_behavior(tmp_db):
    checker = LexiconChecker(tmp_db)
    with pytest.raises(KeyError):
        checker.check([make_block("b1", "系统部暑完成。")], "nonexistent_profile")

    profiles = ProfileRepository(tmp_db)
    empty_prof = profiles.create_profile("空分组规则包", tag_ids=[])
    block = make_block("b1", "系统部暑完成，核心组健与并法正常。")
    issues = checker.check([block], empty_prof["id"])
    _assert_valid_issues({"b1": block.text}, issues)
    fixes = {(i.original_text, i.suggested_text) for i in issues}
    assert ("部暑", "部署") in fixes
    assert ("组健", "组件") in fixes
    assert ("并法", "并发") in fixes


# ---------------------------------------------------------------------------
# Fuzzy pinyin & edit-distance=1 & false-positive guards
# ---------------------------------------------------------------------------


def test_fuzzy_pinyin_all_four_confusion_classes(tmp_db):
    repo = CorpusRepository(tmp_db)
    for term in ("性能测试", "部署架构", "链路监控", "负荷均衡", "组件", "网关"):
        repo.upsert_term(term=term, term_type="manual_standard", frequency=10, tag_id="global")

    checker = LexiconChecker(tmp_db)
    # 1. 前后鼻音 (n/ng): 信能测试 -> 性能测试, 网光 -> 网关
    # 2. 平翘舌 (z/zh, s/sh): 部素架构 -> 部署架构, 主健 -> 组件
    # 3. l/n: 念路监控 -> 链路监控
    # 4. f/h: 户荷均衡 -> 负荷均衡
    block = make_block(
        "b1",
        "执行信能测试与部素架构验证，开启念路监控和户荷均衡，检查主健与网光。",
    )
    issues = checker.check([block], "default")
    _assert_valid_issues({"b1": block.text}, issues)
    fixes = {(i.original_text, i.suggested_text) for i in issues}
    assert ("信能测试", "性能测试") in fixes
    assert ("部素架构", "部署架构") in fixes
    assert ("念路监控", "链路监控") in fixes
    assert ("户荷均衡", "负荷均衡") in fixes
    assert ("主健", "组件") in fixes
    assert ("网光", "网关") in fixes


def test_edit_distance_one_variants_and_clean_prose_false_positive_guard(tmp_db):
    repo = CorpusRepository(tmp_db)
    for term in ("微服务组件", "部署架构", "光伏逆变器", "数据库", "控制器", "计算机"):
        repo.upsert_term(term=term, term_type="manual_standard", frequency=15, tag_id="global")

    checker = LexiconChecker(tmp_db)
    # Substitution, transposition, interior deletion, interior stutter insertion
    b_typos = make_block(
        "b_typos",
        "光伏逆变哭异常，微服组件与微服务件组需要按部署架钩及部署署架构修复。",
    )
    issues = checker.check([b_typos], "default")
    _assert_valid_issues({"b_typos": b_typos.text}, issues)
    fixes = {(i.original_text, i.suggested_text) for i in issues}
    assert ("光伏逆变哭", "光伏逆变器") in fixes
    assert ("微服组件", "微服务组件") in fixes
    assert ("微服务件组", "微服务组件") in fixes
    assert ("部署架钩", "部署架构") in fixes
    assert ("部署署架构", "部署架构") in fixes

    # Clean prose that looks close by edit distance or straddles valid words must produce ZERO false positives
    b_clean = make_block(
        "b_clean",
        (
            "系统部署了架构并部署新架构，通过数据源加载数据表与数据集，"
            "使用计算器核对控制层参数。小组健康检查通过，总部暑假安排发布，一并法律审查。"
        ),
    )
    clean_issues = checker.check([b_clean], "default")
    assert clean_issues == [], f"Unexpected false positives: {clean_issues}"


def test_two_char_collocation_support_and_jieba_dict_guard(tmp_db):
    repo = CorpusRepository(tmp_db)
    repo.upsert_term(term="边缘计算", term_type="auto_mined", frequency=10, tag_id="global")
    repo.upsert_term(term="网关", term_type="auto_mined", frequency=20, tag_id="global")
    with tmp_db.connect() as conn:
        conn.execute(
            """
            INSERT INTO term_collocations (left_term, right_term, frequency, tag_id)
            VALUES (?, ?, ?, ?)
            """,
            ("边缘计算", "网关", 5, "global"),
        )

    checker = LexiconChecker(tmp_db)

    # Without collocation context, non-homophone edit-dist=1 ("网块") must NOT trigger for 2-char term
    b_no_ctx = make_block("b1", "该设备通过网块转发状态。")
    assert checker.check([b_no_ctx], "default") == []

    # With historical collocation ("边缘计算" + "网关"), non-jieba "网块" DOES trigger
    b_with_ctx = make_block("b2", "该设备通过边缘计算网块转发状态。")
    issues = checker.check([b_with_ctx], "default")
    _assert_valid_issues({"b2": b_with_ctx.text}, issues)
    assert {(i.original_text, i.suggested_text) for i in issues} == {("网块", "网关")}

    # Even WITH collocation context, valid jieba word "网络" must NEVER trigger
    b_valid_word = make_block("b3", "该设备通过边缘计算网络转发状态。")
    assert checker.check([b_valid_word], "default") == []


# ---------------------------------------------------------------------------
# Protected spans & offline performance
# ---------------------------------------------------------------------------


def test_protected_spans_skipped_while_unprotected_spans_reported(tmp_db):
    checker = LexiconChecker(tmp_db)
    text = "引用部暑方案后，系统实际部暑结果符合预期。"
    first_idx = text.index("部暑")
    second_idx = text.index("部暑", first_idx + 2)
    block = make_block(
        "b1",
        text,
        protected_spans=[ProtectedSpan(start=first_idx, end=first_idx + 2, kind="field")],
    )
    issues = checker.check([block], "default")
    _assert_valid_issues({"b1": text}, issues)
    assert len(issues) == 1
    assert issues[0].start_offset == second_idx
    assert issues[0].end_offset == second_idx + 2
    assert issues[0].original_text == "部暑"
    assert issues[0].suggested_text == "部署"


def test_offline_performance_on_large_document(tmp_db):
    import re

    repo = CorpusRepository(tmp_db)
    pure_cjk_terms = [
        # Length 2 (12 terms)
        "网关", "集群", "节点", "缓存", "队列", "链路",
        "协议", "接口", "熔断", "限流", "滤波", "隔离",
        # Length 3 (12 terms)
        "逆变器", "控制器", "路由器", "传感器", "服务器", "数据库",
        "防火墙", "交换机", "光耦管", "继电器", "稳压器", "采集卡",
        # Length 4 (16 terms)
        "部署架构", "高可用性", "负载均衡", "故障恢复",
        "边缘计算", "光耦隔离", "热备切换", "性能指标",
        "消息队列", "数据中心", "信息安全", "技术方案",
        "核心模块", "主控制器", "云数据库", "单点故障",
        # Length 5 (12 terms)
        "微服务组件", "分布式存储", "分布式缓存", "光伏逆变器",
        "高可用集群", "动态路由表", "实时监控台", "告警收敛器",
        "一致性协议", "链路追踪器", "熔断降级器", "零信任网关",
        # Length 6 (12 terms)
        "边缘计算网关", "光耦隔离电路", "多节点热备组", "全链路压测仪",
        "高并发调度器", "分布式锁服务", "时序数据引擎", "智能告警平台",
        "自动化运维台", "双活容灾中心", "网络拓扑发现", "安全审计网关",
    ]
    unique_terms = list(dict.fromkeys(pure_cjk_terms))
    assert len(unique_terms) >= 60
    assert all(re.fullmatch(r"[\u4e00-\u9fff]{2,6}", t) for t in unique_terms)
    assert {len(t) for t in unique_terms} == {2, 3, 4, 5, 6}

    for term in unique_terms:
        repo.upsert_term(
            term=term,
            term_type="manual_standard" if term in {"微服务组件", "部署架构"} else "auto_mined",
            frequency=15,
            tag_id="global",
        )

    clean_para = (
        "本系统采用高可用集群与分布式存储技术，支持多节点动态负载均衡与故障自动恢复，"
        "各项性能指标均满足设计要求，并通过长期稳定性测试验证。"
    )
    typo_para = "本节点微服务组健采用高可用部暑架构完成上线，系统并法吞吐稳定。"

    blocks = [
        make_block(f"b{i}", typo_para if i % 25 == 0 else clean_para * 2, order_index=i)
        for i in range(120)
    ]
    total_chars = sum(len(b.text) for b in blocks)
    assert total_chars >= 12000

    checker = LexiconChecker(tmp_db)
    loaded_index = checker._load_profile_index("default")
    assert len(loaded_index.exact_cjk_by_len) == 5
    assert sum(len(bucket) for bucket in loaded_index.exact_cjk_by_len.values()) >= 60

    t0 = time.perf_counter()
    issues = checker.check(blocks, "default")
    elapsed = time.perf_counter() - t0

    assert elapsed < 3.0, f"Layer 1 check too slow for {total_chars} chars: {elapsed:.2f}s"
    blocks_by_id = {b.block_id: b.text for b in blocks}
    _assert_valid_issues(blocks_by_id, issues)
    # 5 typo paragraphs (0, 25, 50, 75, 100), each has 3 typos: 微服务组健, 部暑架构, 并法
    assert len(issues) == 15


def test_builtin_two_char_boundary_guard_and_ambiguous_entry_regression(tmp_db):
    checker = LexiconChecker(tmp_db)

    clean_sentences = [
        "按装置分类管理所有设备。",
        "系统既使用缓存又使用队列。",
        "实测数据较准确，测量结果较准。",
        "请使用带框架的模板，表格带框显示清晰。",
        "各组健康状态良好，该部暑期停机维护，支架够高。",
    ]
    clean_blocks = [make_block(f"c{idx}", text, order_index=idx) for idx, text in enumerate(clean_sentences)]
    clean_issues = checker.check(clean_blocks, "default")
    assert clean_issues == [], f"Unexpected builtin false positives: {clean_issues}"

    typo_block = make_block(
        "t1",
        "系统采用部暑方案，微服务组健现场按装设备，既使故障也可恢复，并完成仪表较准与网络带框升级。",
    )
    issues = checker.check([typo_block], "default")
    _assert_valid_issues({"t1": typo_block.text}, issues)
    fixes = {(i.original_text, i.suggested_text) for i in issues}
    assert ("部暑", "部署") in fixes
    assert ("组健", "组件") in fixes
    assert ("按装", "安装") in fixes
    assert ("既使", "即使") in fixes
    assert ("仪表较准", "仪表校准") in fixes
    assert ("网络带框", "网络带宽") in fixes


def test_tier3_edit_distance_and_collocation_boundary_guards_regression(tmp_db):
    repo = CorpusRepository(tmp_db)
    for term in (
        "数据中心",
        "数据分析",
        "信息安全",
        "技术方案",
        "核心模块",
        "主控制器",
        "云数据库",
        "高可靠性",
        "单点故障",
        "上行链路",
        "微服务组件",
        "光耦隔离电路",
        "边缘计算",
        "网关",
    ):
        repo.upsert_term(term=term, term_type="auto_mined", frequency=20, tag_id="global")

    with tmp_db.connect() as conn:
        conn.execute(
            """
            INSERT INTO term_collocations (left_term, right_term, frequency, tag_id)
            VALUES (?, ?, ?, ?)
            """,
            ("边缘计算", "网关", 6, "global"),
        )

    checker = LexiconChecker(tmp_db)

    clean_blocks = [
        make_block("d1", "在数据中查找异常，保证信息全覆盖，执行数据分库，由技术方负责单核模块联调。"),
        make_block("d2", "副控制器与该控制器访问新数据库，评估低可靠性、多点故障与下行链路状态。"),
        make_block("d3", "分析边缘计算网的特征以及边缘计算网中延迟分布。"),
    ]
    clean_issues = checker.check(clean_blocks, "default")
    assert clean_issues == [], f"Unexpected Tier 3 false positives: {clean_issues}"

    typo_block = make_block(
        "t2",
        "排查微服组件与光耦离电路，核查高可告性指标并修复边缘计算网块异常。",
    )
    issues = checker.check([typo_block], "default")
    _assert_valid_issues({"t2": typo_block.text}, issues)
    fixes = {(i.original_text, i.suggested_text) for i in issues}
    assert ("微服组件", "微服务组件") in fixes
    assert ("光耦离电路", "光耦隔离电路") in fixes
    assert ("高可告性", "高可靠性") in fixes
    assert ("网块", "网关") in fixes


def test_exports_domain_lexicon_tiebreak_right_collocation_and_readonly_blocks(tmp_db):
    import app.engine as engine_pkg

    assert engine_pkg.LexiconChecker is LexiconChecker
    assert engine_pkg.BUILTIN_CONFUSIONS is BUILTIN_CONFUSIONS
    assert engine_pkg.BUILTIN_UNIT_RULES is BUILTIN_UNIT_RULES

    repo = CorpusRepository(tmp_db)
    profiles = ProfileRepository(tmp_db)
    domain_tag = repo.create_tag("运维组", "运维领域词库")
    profiles.bind_tags("default", ["global", domain_tag["id"]], primary_tag_id=domain_tag["id"])

    # Domain lexicon homophone wins over global lexicon homophone even with lower frequency
    repo.upsert_term(term="边缘网关", term_type="manual_standard", frequency=30, tag_id="global")
    repo.upsert_term(
        term="边缘网管", term_type="manual_standard", frequency=5, tag_id=domain_tag["id"]
    )
    # Right-side collocation support for 2-char lexicon term
    repo.upsert_term(term="网关", term_type="auto_mined", frequency=15, tag_id="global")
    repo.upsert_term(term="热备", term_type="auto_mined", frequency=15, tag_id="global")
    with tmp_db.connect() as conn:
        conn.execute(
            """
            INSERT INTO term_collocations (left_term, right_term, frequency, tag_id)
            VALUES (?, ?, ?, ?)
            """,
            ("网关", "热备", 4, "global"),
        )
    # Longer whitelist suppresses shorter builtin/global match inside it
    repo.upsert_term(term="特种部暑室", term_type="whitelist", frequency=1, tag_id=domain_tag["id"])

    text = "边缘网官支持网块热备，特种部暑室留存文档，另有受保护的部暑字段。"
    protected_idx = text.rindex("部暑")
    pdf_block = make_block(
        "pdf_1",
        text,
        block_type="pdf_page_block",
        editable=False,
        protected_spans=[ProtectedSpan(start=protected_idx, end=protected_idx + 2, kind="field")],
    )
    assert pdf_block.text[protected_idx : protected_idx + 2] == "部暑"

    issues = LexiconChecker(tmp_db).check([pdf_block], "default")
    _assert_valid_issues({"pdf_1": pdf_block.text}, issues)
    fixes = {(i.original_text, i.suggested_text) for i in issues}
    assert ("边缘网官", "边缘网管") in fixes
    assert ("网块", "网关") in fixes
    # Neither whitelisted "特种部暑室" nor protected_span "部暑" should be flagged
    assert all(i.original_text != "部暑" for i in issues)


# ---------------------------------------------------------------------------
# Task 8: In-doc self-consistency, context-gated real-word homophones & 300+ builtin
# ---------------------------------------------------------------------------


def test_indoc_cold_start_real_word_homophone_with_heading_and_para_echo_dual_evidence(tmp_db):
    """Review Focus #5 Scenario 1: empty DB cold-start catches 屠夫 -> 涂敷 with dual evidence."""
    from app.engine.merger import merge_issues
    from app.models.schemas import DraftIssue

    blocks = [
        make_block(
            "h1",
            "（2）电极涂敷及喷砂",
            block_type="heading",
            heading_level=3,
            order_index=0,
        ),
        make_block(
            "b1",
            "电极屠夫工艺目的是将中子灵敏物质（如10B或235U）均匀涂敷在探测器电极上，涂敷工艺直接决定探测器的灵敏度与长期稳定性。",
            block_type="paragraph",
            order_index=1,
        ),
    ]

    issues = LexiconChecker(tmp_db).check(blocks, "default")
    blocks_by_id = {b.block_id: b.text for b in blocks}
    _assert_valid_issues(blocks_by_id, issues)

    merged = merge_issues(issues)
    assert len(merged) == 1
    hit = merged[0]
    assert hit.block_id == "b1"
    assert hit.source == "lexicon"
    assert hit.rule_code == "lexicon_real_word_homophone"
    assert hit.original_text == "屠夫"
    assert hit.suggested_text == "涂敷"
    assert hit.confidence == pytest.approx(0.90)

    # Merger must also cleanly deduplicate overlapping 4-char vs 2-char equivalent edits across layers
    wide_issue = DraftIssue(
        block_id="b1",
        start_offset=0,
        end_offset=4,
        original_text="电极屠夫",
        suggested_text="电极涂敷",
        category="typo",
        severity="error",
        source="llm",
        reason="AI检出",
        confidence=0.82,
        rule_code="llm_review",
    )
    cross_merged = merge_issues([wide_issue, hit])
    assert len(cross_merged) == 1
    assert cross_merged[0].source == "hybrid"
    assert cross_merged[0].original_text == "屠夫"
    assert cross_merged[0].suggested_text == "涂敷"
    assert (cross_merged[0].start_offset, cross_merged[0].end_offset) == (2, 4)


def test_indoc_isolated_real_word_homophone_with_collocation_only_single_evidence(tmp_db):
    """Review Focus #5 Scenario 2: isolated 电极屠夫工艺 caught via in-doc collocations alone."""
    blocks = [
        make_block(
            "b1",
            "本设备采用成熟的电极涂敷方案，并在试制阶段反复优化了电极涂敷参数。",
            order_index=0,
        ),
        make_block(
            "b2",
            "涂敷工艺是探测器制造的核心工序，涂敷工艺稳定性直接决定成品良率。",
            order_index=1,
        ),
        make_block(
            "b3",
            "其余章节说明外壳机械装配与包装运输规范。",
            order_index=2,
        ),
        make_block(
            "b4",
            "现场试制阶段发现电极屠夫工艺存在局部厚度偏差。",
            order_index=3,
        ),
    ]

    issues = LexiconChecker(tmp_db).check(blocks, "default")
    blocks_by_id = {b.block_id: b.text for b in blocks}
    _assert_valid_issues(blocks_by_id, issues)

    assert len(issues) == 1
    hit = issues[0]
    assert hit.block_id == "b4"
    assert hit.source == "lexicon"
    assert hit.rule_code == "lexicon_real_word_homophone"
    assert hit.original_text == "屠夫"
    assert hit.suggested_text == "涂敷"
    assert hit.confidence == pytest.approx(0.86)


def test_real_word_homophone_false_positive_storm_whitelist_protected_and_toc_guards(tmp_db):
    """Review Focus #5 Scenario 3: zero false positives on high-freq/isolated words + strict shields."""
    repo = CorpusRepository(tmp_db)
    repo.upsert_term(term="公式", term_type="manual_standard", frequency=20, tag_id="global")
    repo.upsert_term(term="目潜", term_type="manual_standard", frequency=20, tag_id="global")
    repo.upsert_term(term="涂敷", term_type="manual_standard", frequency=20, tag_id="global")

    checker = LexiconChecker(tmp_db)

    # 3a. 公司 appears 5 times, DB has 公式 -> zero false positives
    company_blocks = [
        make_block(f"c{i}", f"第{i}节说明公司运营状况及质量管理体系。", order_index=i)
        for i in range(5)
    ]
    assert checker.check(company_blocks, "default") == []

    # 3b. Isolated 目前 (stopword, no collocation, no echo) & isolated 屠夫 (no collocation, no echo) -> zero FP
    isolated_blocks = [
        make_block("iso1", "目前设备整体运行稳定。", order_index=0),
        make_block("iso2", "案例故事中提及一名屠夫。", order_index=1),
    ]
    assert checker.check(isolated_blocks, "default") == []

    # 3c. Legitimate semantic homophone pair (检测 vs 监测) co-occurring in same paragraph -> zero FP
    semantic_pair_blocks = [
        make_block(
            "sem1",
            "探测器用于环境辐射监测，出厂前须经过严格的灵敏度检测。监测数据实时上传。",
            order_index=0,
        )
    ]
    assert checker.check(semantic_pair_blocks, "default") == []

    # 3d. Protected span covering 屠夫 must suppress flagging
    prot_text = "电极屠夫工艺目的是将中子灵敏物质均匀涂敷在电极上，涂敷工艺要求严格。"
    prot_start = prot_text.index("屠夫")
    prot_blocks = [
        make_block("ph1", "（2）电极涂敷及喷砂", block_type="heading", heading_level=3, order_index=0),
        make_block(
            "pb1",
            prot_text,
            protected_spans=[ProtectedSpan(start=prot_start, end=prot_start + 2, kind="field")],
            order_index=1,
        ),
    ]
    assert checker.check(prot_blocks, "default") == []

    # 3e. TOC block must be skipped for homophone flagging & must not pollute doc n-grams;
    #     pure-image empty blocks must be skipped cleanly
    toc_blocks = [
        make_block(
            "toc1",
            "（2）电极涂敷及喷砂............12",
            source_meta={"is_toc": True, "style_id": "TOC2"},
            order_index=0,
        ),
        make_block(
            "toc2",
            "电极屠夫工艺说明............15",
            source_meta={"is_toc": True, "style_id": "TOC2"},
            order_index=1,
        ),
        make_block(
            "img1",
            "",
            editable=False,
            source_meta={"images": [{"media_name": "image1.png", "content_type": "image/png"}]},
            order_index=2,
        ),
        # Body mentions 喷砂 only once (the other mention was in TOC) -> must not treat TOC as freq=2
        make_block("body1", "现场采用普通工艺处理表面。", order_index=3),
    ]
    assert checker.check(toc_blocks, "default") == []

    # 3f. Adding 屠夫 to whitelist MUST strictly suppress Scenario 1 & Scenario 2
    repo.upsert_term(term="屠夫", term_type="whitelist", frequency=1, tag_id="global")
    whitelisted_blocks = [
        make_block("wh1", "（2）电极涂敷及喷砂", block_type="heading", heading_level=3, order_index=0),
        make_block(
            "wb1",
            "电极屠夫工艺目的是将中子灵敏物质均匀涂敷在探测器电极上，涂敷工艺直接决定探测器性能。",
            order_index=1,
        ),
    ]
    assert checker.check(whitelisted_blocks, "default") == []


def test_exported_indoc_and_fuzzy_helpers_for_downstream_csc():
    """Verify reusable helpers exported for Task 9 csc_checker.py."""
    import app.engine as engine_pkg
    from app.engine.lexicon_checker import (
        extract_indoc_high_freq_terms,
        normalize_fuzzy_pinyin,
        normalize_fuzzy_syllable,
    )

    assert engine_pkg.normalize_fuzzy_syllable is normalize_fuzzy_syllable
    assert engine_pkg.normalize_fuzzy_pinyin is normalize_fuzzy_pinyin
    assert engine_pkg.extract_indoc_high_freq_terms is extract_indoc_high_freq_terms

    assert normalize_fuzzy_syllable("zheng") == "zen"
    assert normalize_fuzzy_syllable("fang") == "han"
    assert normalize_fuzzy_pinyin(("zhong", "zi")) == ("zong", "zi")
    assert normalize_fuzzy_pinyin(("ling", "min")) == ("lin", "min")

    blocks = [
        make_block(
            "toc1",
            "目录项专用词条目录项专用词条............1",
            source_meta={"is_toc": True},
            order_index=0,
        ),
        make_block(
            "img1",
            "",
            editable=False,
            source_meta={"has_drawing": True},
            order_index=1,
        ),
        make_block("h1", "（2）电极涂敷及喷砂", block_type="heading", heading_level=3, order_index=2),
        make_block(
            "b1",
            "电极涂敷工艺采用中子灵敏物质涂敷在探测器电极上，涂敷工艺保证探测器稳定。",
            order_index=3,
        ),
    ]
    terms = extract_indoc_high_freq_terms(blocks, min_freq=2)
    assert terms.get("涂敷", 0) >= 3
    assert terms.get("电极", 0) >= 2
    assert terms.get("探测器", 0) >= 2
    assert "目录项专用词条" not in terms
    assert all(freq >= 2 for freq in terms.values())


def test_builtin_confusions_expanded_300_plus_and_zero_high_freq_word_collisions():
    """Review Focus #5 Scenario 4: BUILTIN_CONFUSIONS >= 300 entries, clean & collision-free."""
    import jieba

    jieba.initialize()
    freq_map = jieba.dt.FREQ

    assert len(BUILTIN_CONFUSIONS) >= 300

    wrong_seen: set[str] = set()
    high_freq_collisions: list[tuple[str, str, int]] = []
    for wrong, canonical, explanation in BUILTIN_CONFUSIONS:
        assert isinstance(wrong, str) and wrong.strip() == wrong and len(wrong) >= 2
        assert isinstance(canonical, str) and canonical.strip() == canonical and len(canonical) >= 2
        assert isinstance(explanation, str) and explanation.strip()
        assert wrong != canonical
        assert wrong not in wrong_seen, f"Duplicate wrong_text: {wrong}"
        wrong_seen.add(wrong)

        jfreq = freq_map.get(wrong) or 0
        if jfreq >= 200:
            high_freq_collisions.append((wrong, canonical, jfreq))

    assert high_freq_collisions == [], (
        f"BUILTIN_CONFUSIONS contains high-frequency legitimate Chinese words: {high_freq_collisions}"
    )

    # Common legitimate Chinese words must never appear as wrong_text
    legitimate_words = {
        "公司", "目前", "检测", "监测", "实验", "试验", "节电", "形式",
        "反应", "反映", "组织", "网络", "设备", "系统", "方案", "接口", "参数",
    }
    assert wrong_seen.isdisjoint(legitimate_words)


def test_builtin_confusions_zero_false_positives_on_clean_engineering_prose(tmp_db):
    """Fix Round 1 regression (Finding 2): zero builtin_confusion hits on clean engineering terms."""
    checker = LexiconChecker(tmp_db)
    clean_sentences = [
        "系统正常排放大气污染物浓度远低于限值，化学反应推动传质并由反应推断动力学规律。",
        "装置配备稳压气罐、稳压气囊与稳压气室，用于储存稳压气体并监测稳压气罐压力。",
        "工艺段采用变压气化反应，经导流板形成整流气流，并抑制振荡气流与减速气流脉动。",
        "光伏阵列由太阳能电池单片及组件构成，外壳满足 IK10 防暴等级与防尘防水要求。",
        "路线穿越偏坡地形与偏坡路基，控制箱体（含盖）配有含盖板防护并加固原侧墙结构。",
        "结构设计具备大刚度与大刚性特征，详见法兰图，并在校准侧开展桩基抗拔承载力测试。",
        "表单填写真实姓名与完整姓名，验证结果通过数字端采集后按指令排队顺序执行规范维护。",
        "金属工件经打磨顺滑处理并送入电镀模具工序，确保表面质量符合出厂标准。",
    ]
    blocks = [make_block(f"eng_{idx}", text, order_index=idx) for idx, text in enumerate(clean_sentences)]
    issues = checker.check(blocks, "default")
    builtin_hits = [i for i in issues if i.rule_code == "builtin_confusion"]
    assert builtin_hits == [], f"Unexpected builtin_confusion false positives: {builtin_hits}"
    assert issues == [], f"Unexpected issues on clean engineering prose: {issues}"

    # Valid OOV engineering compound '稳压气罐' must remain eligible for in-doc overlay mining
    index = checker._load_profile_index("default")
    overlay = checker._build_indoc_overlay(blocks, index)
    assert "稳压气罐" in overlay.indoc_term_set


def test_real_word_homophone_zero_false_positives_on_legitimate_engineering_pairs(tmp_db):
    """Fix Round 1 regression (Finding 3): engineering exact-homophone pairs produce zero FP."""
    checker = LexiconChecker(tmp_db)

    # 1. Exact electrode domain scenario: 电机 + 电极 must produce zero false positives
    electrode_clean = [
        make_block("h1", "（2）电极涂敷及喷砂", block_type="heading", heading_level=3, order_index=0),
        make_block(
            "b1",
            "电极涂敷设备由步进电机驱动，将中子灵敏物质均匀涂敷在电极表面。",
            order_index=1,
        ),
    ]
    assert checker.check(electrode_clean, "default") == []

    # 2. All 10 verified engineering homophone pairs co-occurring under cold-start empty DB
    pair_blocks = [
        make_block(
            "p1",
            "本报告采用表格形式汇总型式试验结果，并通过型式试验验证可靠性。",
            order_index=0,
        ),
        make_block(
            "p2",
            "完成系统参数配置后，按工艺单配制校准溶液并复核参数配置清单。",
            order_index=1,
        ),
        make_block(
            "p3",
            "平台完成多子系统集成测试，模块类设计遵循标准继承关系，系统集成状态稳定。",
            order_index=2,
        ),
        make_block(
            "p4",
            "温度分布均匀性满足要求，改造方案按分步实施计划推进并复核温度分布曲线。",
            order_index=3,
        ),
        make_block(
            "p5",
            "核电厂高压区电场分布受屏蔽结构影响，电厂运维人员定期核查电厂安全间距。",
            order_index=4,
        ),
        make_block(
            "p6",
            "关键电子元件需核对检定证书原件，确保所有电子元件批次可追溯。",
            order_index=5,
        ),
        make_block(
            "p7",
            "在线监测系统连续采集运行数据，并在实验室实现故障再现与在线故障诊断。",
            order_index=6,
        ),
        make_block(
            "p8",
            "材料耐火极限与性能基线均达到设计标准，实测耐火极限留有安全裕度。",
            order_index=7,
        ),
        make_block(
            "p9",
            "支座受力合理且满足合力平衡条件，结构布置合理并经过复核。",
            order_index=8,
        ),
    ]
    pair_issues = checker.check(pair_blocks, "default")
    assert pair_issues == [], f"Unexpected real-word homophone false positives: {pair_issues}"

    # 3. Genuine real-word typo 电极屠夫工艺 -> 涂敷 is STILL accurately detected alongside 步进电机
    mixed_blocks = [
        make_block("mh1", "（2）电极涂敷及喷砂", block_type="heading", heading_level=3, order_index=0),
        make_block(
            "mb1",
            "电极屠夫工艺由步进电机驱动完成，将中子灵敏物质均匀涂敷在探测器电极上，涂敷工艺要求严格。",
            order_index=1,
        ),
    ]
    mixed_issues = checker.check(mixed_blocks, "default")
    _assert_valid_issues({b.block_id: b.text for b in mixed_blocks}, mixed_issues)
    assert len(mixed_issues) == 1
    assert mixed_issues[0].original_text == "屠夫"
    assert mixed_issues[0].suggested_text == "涂敷"
    assert mixed_issues[0].rule_code == "lexicon_real_word_homophone"


def test_builtin_four_char_typos_not_suppressed_in_extended_compounds_or_overlay(tmp_db):
    """Fix Round 2 regression: 4-char BUILTIN_CONFUSIONS must never be suppressed by jieba splits
    in extended compounds and must never pollute the in-doc overlay into inverted suggestions."""
    checker = LexiconChecker(tmp_db)

    cases = [
        ("c1", "防暴电气设备需要定期检验。", "防暴电气", "防爆电气"),
        ("c2", "禁止窜改数据库记录。", "窜改数据", "篡改数据"),
        ("c3", "采用边沿计算能力提升实时响应。", "边沿计算", "边缘计算"),
        ("c4", "用户登陆系统管理后台查看日志。", "登陆系统", "登录系统"),
        ("c5", "登陆界面设计应符合规范要求。", "登陆界面", "登录界面"),
        ("c6", "统计用户登陆失败率。", "登陆失败", "登录失败"),
        ("c7", "开展登陆认证工作前需完成配置。", "登陆认证", "登录认证"),
        ("c8", "系统配制文件系统异常导致启动失败。", "配制文件", "配置文件"),
        ("c9", "检查配制文件传输通道。", "配制文件", "配置文件"),
    ]
    blocks = [make_block(bid, text, order_index=idx) for idx, (bid, text, _, _) in enumerate(cases)]
    issues = checker.check(blocks, "default")
    _assert_valid_issues({b.block_id: b.text for b in blocks}, issues)

    by_block = {i.block_id: i for i in issues if i.rule_code == "builtin_confusion"}
    for bid, _text, expected_orig, expected_sugg in cases:
        assert bid in by_block, f"Missing builtin_confusion hit for {bid} ({expected_orig})"
        assert by_block[bid].original_text == expected_orig
        assert by_block[bid].suggested_text == expected_sugg

    # Repeating '配制文件系统' twice alongside '配置文件系统' must catch both typos and
    # NEVER mine '配制文件系统' into the in-doc overlay or suggest inverting '配置文件系统'.
    overlay_blocks = [
        make_block("o1", "系统初始化时加载配制文件系统并校验完整性。", order_index=0),
        make_block("o2", "维护人员更新配制文件系统后需重启服务。", order_index=1),
        make_block("o3", "标准配置文件系统应启用只读保护与备份策略。", order_index=2),
    ]
    index = checker._load_profile_index("default")
    overlay = checker._build_indoc_overlay(overlay_blocks, index)
    assert "配制文件系统" not in overlay.indoc_term_set

    overlay_issues = checker.check(overlay_blocks, "default")
    _assert_valid_issues({b.block_id: b.text for b in overlay_blocks}, overlay_issues)
    builtin_overlay_hits = [i for i in overlay_issues if i.rule_code == "builtin_confusion"]
    assert [(i.block_id, i.original_text, i.suggested_text) for i in builtin_overlay_hits] == [
        ("o1", "配制文件", "配置文件"),
        ("o2", "配制文件", "配置文件"),
    ]
    assert [i for i in overlay_issues if i.block_id == "o3"] == []


def test_extract_indoc_high_freq_terms_excludes_builtin_typos_from_csc_shield_and_llm_terms(
    tmp_path,
):
    """Final review Finding 2: repeated builtin typos (e.g. 阀值, 部暑, 配制文件系统) must never
    enter extract_indoc_high_freq_terms, extract_top_doc_terms, or CscChecker's term shield,
    while valid repeated domain compounds (电极涂敷, 稳压气罐, 完整姓名) remain included."""
    from app.config import RuntimeConfig
    from app.engine.csc_checker import CscChecker, CscTokenPrediction
    from app.engine.lexicon_checker import extract_indoc_high_freq_terms
    from app.engine.llm_reviewer import extract_top_doc_terms

    blocks = [
        make_block(
            "b1",
            "系统初始化时加载配制文件系统并设定报警阀值，同时完成首轮部暑检查。",
            order_index=0,
        ),
        make_block(
            "b2",
            "运维更新配制文件系统后复核报警阀值，确认二次部暑稳定运行。",
            order_index=1,
        ),
        make_block(
            "b3",
            "本工艺采用电极涂敷与稳压气罐结构，登记操作员完整姓名后执行电极涂敷检验。",
            order_index=2,
        ),
        make_block(
            "b4",
            "验收记录包含稳压气罐压力曲线及复核人完整姓名。",
            order_index=3,
        ),
    ]

    indoc_terms = extract_indoc_high_freq_terms(blocks, min_freq=2)
    top_doc_terms = extract_top_doc_terms(blocks, limit=30, min_freq=2)

    # Builtin typos & compounds containing active builtin typos must be excluded
    for forbidden in ("阀值", "部暑", "配制文件系统", "配制文件", "配制", "报警阀"):
        assert forbidden not in indoc_terms, f"Builtin typo leaked into indoc terms: {forbidden}"
        assert forbidden not in top_doc_terms, f"Builtin typo leaked into LLM top terms: {forbidden}"

    # Valid engineering compounds (including boundary-crossing 3-char '完整姓' inside '完整姓名') stay included
    for expected in ("电极涂敷", "稳压气罐", "完整姓名"):
        assert expected in indoc_terms, f"Valid domain term missing from indoc terms: {expected}"
        assert expected in top_doc_terms, f"Valid domain term missing from LLM top terms: {expected}"

    # Verify CscChecker does NOT shield repeated '阀值' or '配制文件系统', while shielding '电极涂敷' & '稳压气罐'
    def _fake_csc_runner(segments: list[str]) -> list[list[CscTokenPrediction]]:
        out: list[list[CscTokenPrediction]] = []
        rules = (
            ("阀值", 0, "阀", "阈"),
            ("配制文件", 1, "制", "置"),
            ("电极涂敷", 2, "涂", "屠"),
            ("稳压气罐", 2, "气", "器"),
        )
        for seg in segments:
            preds: list[CscTokenPrediction] = []
            for needle, rel_idx, orig_ch, pred_ch in rules:
                pos = seg.find(needle)
                if pos != -1:
                    preds.append(
                        CscTokenPrediction(
                            char_index=pos + rel_idx,
                            orig_char=orig_ch,
                            pred_char=pred_ch,
                            pred_prob=0.96,
                            orig_prob=0.01,
                        )
                    )
            out.append(preds)
        return out

    csc_checker = CscChecker(RuntimeConfig(data_dir=tmp_path), runner=_fake_csc_runner)
    csc_issues = csc_checker.check(blocks)
    csc_pairs = [(i.block_id, i.original_text, i.suggested_text) for i in csc_issues]

    assert ("b1", "阀", "阈") in csc_pairs
    assert ("b2", "阀", "阈") in csc_pairs
    assert ("b1", "制", "置") in csc_pairs
    assert ("b2", "制", "置") in csc_pairs
    # Valid repeated domain compounds remain shielded in CSC
    assert not any(i.block_id in {"b3", "b4"} for i in csc_issues)


# ---------------------------------------------------------------------------
# v1.1.1 Task 1: A+B dual-channel in-doc overlay, fragment pruning & guards
# ---------------------------------------------------------------------------


def test_indoc_ab_dual_channel_zero_cross_word_fp_and_preserves_tufu_and_oov(tmp_db):
    """Task 1 & Review Focus #1: zero cross-word FPs across all 15 现状A(1).docx patterns,
    while catching real-word homophone (屠夫->涂敷 0.90), 2-char OOV homophone (涂夫->涂敷),
    and 3+ char OOV domain compound homophone (堆用叹测器->堆用探测器 0.82)."""
    blocks = [
        # Seed high-frequency in-doc target terms (clean, repeated >= 2 times)
        make_block(
            "seed1",
            (
                "本厂区设置卫生室与更衣室，并在车间旁配置卫生间。"
                "各岗位需熟知应急预案，事故应急响应流程应制定清晰。"
                "生产运行状态平稳，中间工序易于控制，作业环境监测湿球温度并定期校准仪器设备。"
                "该试剂易溶于水，项目开展职业卫生检测与职业健康检查。"
            ),
            order_index=0,
        ),
        make_block(
            "seed2",
            (
                "复核卫生室、更衣室及卫生间通风情况，修订应急预案并落实应急措施，"
                "相关制度应制定完善。保障生产运行可靠，中间环节易于排查，"
                "记录湿球温度和仪器设备台账。该物质溶于水后性质稳定，持续实施职业卫生检测与职业健康检查。"
            ),
            order_index=1,
        ),
        make_block(
            "seed3",
            (
                "车间完成堆用探测器装配、堆用探测器性能测试与堆用探测器灵敏度标定，"
                "所有堆用探测器均按工艺规程检验合格。"
            ),
            order_index=2,
        ),
        # 15 realistic clean sentences from 现状A(1).docx that previously triggered false positives
        make_block("clean1", "为建设单位职业卫生实施监督管理提供科学依据。", order_index=3),
        make_block("clean2", "调查原辅材料年用量、总体布局、生产工艺与设备布局及人员配备。", order_index=4),
        make_block("clean3", "评价方案中简述了本次评价项目任务的由来与工作程序。", order_index=5),
        make_block("clean4", "该化学物质微溶于水，易溶于氨水，在空气中燃烧呈蓝色火焰。", order_index=6),
        make_block("clean5", "在地市或县级人民政府职业卫生监督部门进行职业病危害项目申报。", order_index=7),
        make_block("clean6", "用人单位应继续加强职业病防护设施的维护检修工作。", order_index=8),
        make_block("clean7", "厂房内生产车间洁净区工艺要求温度为18至28度，相对湿度受控。", order_index=9),
        make_block("clean8", "采用真空排气设备对探测器充装工作气体并检验密封性。", order_index=10),
        make_block("clean9", "检测单位在分公司正常运行状态下进行现场采样及检测。", order_index=11),
        make_block("clean10", "装架工艺是按照产品结构图纸将清洗后的部件组装成形。", order_index=12),
        make_block("clean11", "浓硫酸具有强烈吸水性能和氧化作用，与水猛烈结合放出大量热。", order_index=13),
        make_block("clean12", "职业健康检查应当由取得《医疗机构执业许可证》的机构承担。", order_index=14),
        make_block("clean13", "急性中毒重者可引起神志丧失甚至死亡，应立即撤离现场。", order_index=15),
        make_block("clean14", "由各相关部门负责职业卫生监测、职业卫生培训与档案管理。", order_index=16),
        make_block("clean15", "分公司还应制订年度安全生产应急演练计划并组织落实。", order_index=17),
        # True typo #1: real-word homophone (dual evidence -> conf == 0.90)
        make_block(
            "h_tufu",
            "（2）电极涂敷及喷砂",
            block_type="heading",
            heading_level=3,
            order_index=18,
        ),
        make_block(
            "typo_real_word",
            "电极屠夫工艺目的是将中子灵敏物质均匀涂敷在探测器电极上，涂敷工艺直接决定探测器稳定性。",
            order_index=19,
        ),
        # True typo #2: 2-char OOV homophone (Review Focus #1: 涂夫 -> 涂敷 via Track B context gate)
        make_block(
            "typo_oov_2char",
            "试制阶段对电极涂夫工艺参数进行了复核，确保灵敏物质涂敷均匀。",
            order_index=20,
        ),
        # True typo #3: 3+ char OOV domain compound homophone (zero-cut Track A -> conf == 0.82)
        make_block(
            "typo_oov_compound",
            "出厂检验发现单台堆用叹测器信号漂移超标，需重新调试。",
            order_index=21,
        ),
    ]

    issues = LexiconChecker(tmp_db).check(blocks, "default")
    blocks_by_id = {b.block_id: b.text for b in blocks}
    _assert_valid_issues(blocks_by_id, issues)

    # Zero false positives across all seed & 15 clean sentences
    clean_ids = {f"seed{i}" for i in range(1, 4)} | {f"clean{i}" for i in range(1, 16)}
    clean_fps = [i for i in issues if i.block_id in clean_ids]
    assert clean_fps == [], f"Unexpected false positives on clean sentences: {clean_fps}"

    by_block = {i.block_id: i for i in issues}

    # 1. 电极屠夫工艺 -> 涂敷 (lexicon_real_word_homophone, conf == 0.90)
    assert "typo_real_word" in by_block
    hit1 = by_block["typo_real_word"]
    assert hit1.original_text == "屠夫"
    assert hit1.suggested_text == "涂敷"
    assert hit1.rule_code == "lexicon_real_word_homophone"
    assert hit1.confidence == pytest.approx(0.90)

    # 2. 电极涂夫工艺 -> 涂敷 (2-char OOV via Track B context gate)
    assert "typo_oov_2char" in by_block
    hit2 = by_block["typo_oov_2char"]
    assert hit2.original_text == "涂夫"
    assert hit2.suggested_text == "涂敷"
    assert hit2.rule_code == "lexicon_real_word_homophone"
    assert hit2.confidence >= 0.86

    # 3. 堆用叹测器 -> 堆用探测器 (Track A zero-cut OOV, lexicon_indoc_homophone, conf == 0.82)
    assert "typo_oov_compound" in by_block
    hit3 = by_block["typo_oov_compound"]
    assert hit3.original_text == "堆用叹测器"
    assert hit3.suggested_text == "堆用探测器"
    assert hit3.rule_code == "lexicon_indoc_homophone"
    assert hit3.confidence == pytest.approx(0.82)


def test_db_lexicon_k3_boundary_cut_and_particle_guard(tmp_db):
    """DB k=3 boundary cut (>= 200) and standalone boundary particle guard eliminate
    评价主->评价组 and 与评价->预评价 while preserving genuine 3-char DB typos."""
    repo = CorpusRepository(tmp_db)
    repo.upsert_term(term="预评价", term_type="manual_standard", frequency=15, tag_id="global")
    repo.upsert_term(term="评价组", term_type="manual_standard", frequency=15, tag_id="global")

    checker = LexiconChecker(tmp_db)
    clean_blocks = [
        make_block("c1", "本项目检测与评价依据国家相关卫生标准执行。", order_index=0),
        make_block("c2", "本次评价主要依据现场调查与检测结果开展。", order_index=1),
    ]
    clean_issues = checker.check(clean_blocks, "default")
    assert clean_issues == [], f"Unexpected DB k=3 false positives: {clean_issues}"

    typo_blocks = [
        make_block("t1", "建设单位委托机构开展玉评价工作。", order_index=0),
        make_block("t2", "现场核查由项目平价组组织实施。", order_index=1),
    ]
    typo_issues = checker.check(typo_blocks, "default")
    _assert_valid_issues({b.block_id: b.text for b in typo_blocks}, typo_issues)
    fixes = {(i.original_text, i.suggested_text) for i in typo_issues}
    assert ("玉评价", "预评价") in fixes
    assert ("平价组", "评价组") in fixes


def test_legitimate_homophone_diff_protects_compounds():
    """Compound minimal-diff homophone guard protects legitimate pairs inside longer terms."""
    from app.engine.lexicon_checker import _is_legitimate_homophone_diff

    assert _is_legitimate_homophone_diff("职业卫生监测", "职业卫生检测") is True
    assert _is_legitimate_homophone_diff("危害因素监测", "危害因素检测") is True
    assert _is_legitimate_homophone_diff("应制订", "应制定") is True
    assert _is_legitimate_homophone_diff("执业", "职业") is True
    assert _is_legitimate_homophone_diff("神志", "甚至") is True
    assert _is_legitimate_homophone_diff("资质", "制止") is True
    assert _is_legitimate_homophone_diff("预案", "原案") is True
    assert _is_legitimate_homophone_diff("现场", "现状") is True
    assert _is_legitimate_homophone_diff("电极屠夫", "电极涂敷") is False
    assert _is_legitimate_homophone_diff("堆用叹测器", "堆用探测器") is False


def test_prune_subsumed_fragments_removes_truncated_ngrams():
    """_prune_subsumed_fragments and extract_indoc_high_freq_terms keep full compounds
    and discard truncated fragments like 害因素/球温度/器设备/衣室."""
    from app.engine.lexicon_checker import (
        _get_jieba_freq,
        _prune_subsumed_fragments,
        extract_indoc_high_freq_terms,
    )

    freq_map = _get_jieba_freq()
    pruned = _prune_subsumed_fragments(
        {
            "危害因素": 97,
            "有害因素": 27,
            "害因素": 124,
            "湿球温度": 6,
            "球温度": 6,
            "仪器设备": 5,
            "器设备": 5,
            "更衣室": 4,
            "存衣室": 5,
            "衣室": 10,
            "生产运行": 4,
            "产运行": 4,
            "溶于水": 8,
            "于水": 8,
            "涂敷": 10,
            "电极涂敷": 10,
        },
        freq_map,
    )
    for kept in ("危害因素", "有害因素", "湿球温度", "仪器设备", "更衣室", "生产运行", "溶于水", "涂敷"):
        assert kept in pruned, f"Expected full term {kept} to be retained"
    for dropped in ("害因素", "球温度", "器设备", "衣室", "产运行", "于水"):
        assert dropped not in pruned, f"Expected fragment {dropped} to be pruned"

    blocks = [
        make_block(
            f"b{idx}",
            (
                f"第{idx}节对职业病危害因素进行识别，记录湿球温度并核查仪器设备台账，"
                "员工进入更衣室更换防护服后开展作业。"
            ),
            order_index=idx,
        )
        for idx in range(4)
    ]
    terms = extract_indoc_high_freq_terms(blocks, min_freq=2)
    for expected in ("危害因素", "湿球温度", "仪器设备", "更衣室"):
        assert expected in terms, f"Expected full term {expected} in indoc high-freq terms"
    for frag in ("害因素", "球温度", "器设备", "衣室"):
        assert frag not in terms, f"Truncated fragment {frag} leaked into indoc high-freq terms"


def test_track_b_single_evidence_high_freq_guard_and_track_a_fuzzy_conf(tmp_db):
    """Verify Track B single-evidence guard on high-freq real words & 2-char OOV isolation,
    collocation-only & echo-only 2-char OOV recall, and Track A fuzzy pinyin conf == 0.80."""
    blocks = [
        make_block(
            "b1",
            "车间配置堆用探测器并校验堆用探测器精度，人员佩戴防化靴开展化学品防护作业。"
            "电极涂敷工序和涂敷工艺参数由气液分离系统监控，现场事件记录完整。",
            order_index=0,
        ),
        make_block(
            "b2",
            "现场定期维护堆用探测器，防化靴存放于专用化学品防护柜内。"
            "核查电极涂敷质量与涂敷工艺指标，复核气液分离效率及异常事件台账。",
            order_index=1,
        ),
        # 2-char OOV '化靴' inside 3-char OOV '防化靴' with same-paragraph '化学' echo -> 0 FP
        make_block(
            "b3",
            "作业人员穿戴耐酸碱防化靴，防范现场化学灼伤风险。",
            order_index=2,
        ),
        # Isolated 2-char OOV without collocation or echo -> 0 FP
        make_block(
            "b4",
            "外部报告提及某涂幅样例。",
            order_index=3,
        ),
        # High-freq real words (实践/企业 freq >= 100) NOT in _LEGITIMATE_HOMOPHONE_PAIRS,
        # echo-only without collocation -> 0 FP
        make_block(
            "b4_highfreq",
            "该企业结合工程实践总结气液分离经验，并归档年度异常事件分析报告。",
            order_index=4,
        ),
        # 2-char OOV with collocation-only (no echo in paragraph or heading) -> caught at 0.86
        make_block(
            "b4_oov_colloc",
            "试制阶段发现电极涂夫工艺厚度略微偏薄。",
            order_index=5,
        ),
        # 2-char OOV with echo-only (bounded by intact words/particles, not slicing 3-char OOV) -> caught at 0.86
        make_block(
            "b4_oov_echo",
            "作业人员将灵敏物质涂符在样品表面，随后复测涂敷层附着力。",
            order_index=6,
        ),
        # Track A 3+ char OOV fuzzy pinyin (前后鼻音 tan/tang): 堆用堂测器 -> 堆用探测器 (0.80)
        make_block(
            "b5",
            "测试记录显示堆用堂测器响应延迟偏大。",
            order_index=7,
        ),
    ]

    issues = LexiconChecker(tmp_db).check(blocks, "default")
    blocks_by_id = {b.block_id: b.text for b in blocks}
    _assert_valid_issues(blocks_by_id, issues)

    assert [i for i in issues if i.block_id in {"b1", "b2", "b3", "b4", "b4_highfreq"}] == []

    colloc_hits = [i for i in issues if i.block_id == "b4_oov_colloc"]
    assert len(colloc_hits) == 1
    assert (colloc_hits[0].original_text, colloc_hits[0].suggested_text) == ("涂夫", "涂敷")
    assert colloc_hits[0].rule_code == "lexicon_real_word_homophone"
    assert colloc_hits[0].confidence == pytest.approx(0.86)

    echo_hits = [i for i in issues if i.block_id == "b4_oov_echo"]
    assert len(echo_hits) == 1
    assert (echo_hits[0].original_text, echo_hits[0].suggested_text) == ("涂符", "涂敷")
    assert echo_hits[0].rule_code == "lexicon_real_word_homophone"
    assert echo_hits[0].confidence == pytest.approx(0.86)

    b5_hits = [i for i in issues if i.block_id == "b5"]
    assert len(b5_hits) == 1
    assert b5_hits[0].original_text == "堆用堂测器"
    assert b5_hits[0].suggested_text == "堆用探测器"
    assert b5_hits[0].rule_code == "lexicon_indoc_fuzzy_pinyin"
    assert b5_hits[0].confidence == pytest.approx(0.80)


