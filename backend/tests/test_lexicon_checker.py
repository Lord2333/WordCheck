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


