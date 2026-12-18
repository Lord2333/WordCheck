from __future__ import annotations

import json

import pytest

from app.corpus import (
    CorpusRepository,
    MinedCollocation,
    MinedTerm,
    ProfileRepository,
    compute_pinyin,
    extract_terms_and_collocations,
)
from tests.helpers import build_sample_docx


def test_miner_extracts_alnum_chinese_terms_and_collocations():
    texts = [
        "系统通过RS-485总线连接光伏逆变器，实测隔离耐压满足ISO 9001要求。",
        "现场RS-485总线与光伏逆变器通信稳定，隔离耐压测试全部通过。",
    ]
    terms, collocs = extract_terms_and_collocations(texts, min_freq=2)
    term_map = {t.term: t for t in terms}
    assert "RS-485" in term_map and term_map["RS-485"].frequency == 2
    assert any("逆变器" in k for k in term_map)
    assert len(collocs) >= 1
    assert all(isinstance(t, MinedTerm) for t in terms)
    assert all(isinstance(c, MinedCollocation) for c in collocs)


def test_miner_standards_oov_subsumption_filtering_and_determinism(capsys):
    texts = [
        (
            "视频接入遵循GB/T 28181-2022与ISO 9001规范，采用TCP/IP协议连接Kubernetes集群，"
            "前端配备光耦隔离电路，详情参见 https://example.com/docs 或联系 ops@example.com，"
            "主机 10.20.30.40 输出功率 500 MPa / 12kW，读取 config.json。"
        ),
        (
            "二期工程仍遵循GB/T 28181-2022与ISO 9001标准，通过TCP/IP部署Kubernetes服务，"
            "模块内部增加光耦隔离保护，备份主机 10.20.30.41，峰值 600 MPa / 15kW，更新 config.json。"
        ),
    ]
    terms1, collocs1 = extract_terms_and_collocations(texts, min_freq=2)
    terms2, collocs2 = extract_terms_and_collocations(texts, min_freq=2)
    captured = capsys.readouterr()
    assert captured.err == ""
    assert terms1 == terms2
    assert collocs1 == collocs2

    term_map = {t.term: t for t in terms1}
    assert "GB/T 28181-2022" in term_map and term_map["GB/T 28181-2022"].frequency == 2
    assert "ISO 9001" in term_map and term_map["ISO 9001"].frequency == 2
    assert "TCP/IP" in term_map and term_map["TCP/IP"].frequency == 2
    assert "Kubernetes" in term_map and term_map["Kubernetes"].frequency == 2
    assert "光耦隔离" in term_map and term_map["光耦隔离"].frequency == 2
    assert term_map["光耦隔离"].pinyin_full == "guang ou ge li"
    assert term_map["光耦隔离"].pinyin_initials == "gogl"

    # URLs, emails, filenames, bare units, and stopwords must not leak into mined terms
    for noise in ("https", "example", "ops", "MPa", "kW", "config", "json", "通过"):
        assert noise not in term_map

    # Empty input and invalid min_freq
    assert extract_terms_and_collocations([], min_freq=2) == ([], [])
    assert extract_terms_and_collocations(["   ", "\n"], min_freq=2) == ([], [])
    with pytest.raises(ValueError):
        extract_terms_and_collocations(["光伏逆变器"], min_freq=0)


def test_compute_pinyin_syllable_separation_and_mixed_terms():
    full_fa, init_fa = compute_pinyin("方案")
    full_fg, init_fg = compute_pinyin("反感")
    assert full_fa == "fang an"
    assert full_fg == "fan gan"
    assert full_fa != full_fg
    assert init_fa == "fa" and init_fg == "fg"

    full_mixed, init_mixed = compute_pinyin("RS-485总线")
    assert full_mixed == "rs-485 zong xian"
    assert init_mixed == "rs-485zx"

    assert compute_pinyin("RS-485") == ("", "")
    assert compute_pinyin("ISO 9001") == ("", "")


def test_corpus_dedup_csv_roundtrip_feedback_and_profile_mn_tags(tmp_db, tmp_path):
    repo = CorpusRepository(tmp_db)
    profiles = ProfileRepository(tmp_db)
    f = tmp_path / "hist.txt"
    f.write_text("边缘计算网关支持边缘计算网关热备切换。边缘计算网关运行稳定。", encoding="utf-8")
    r1 = repo.ingest_historical_report(f, "hist.txt", tag_id="global")
    r2 = repo.ingest_historical_report(f, "hist_copy.txt", tag_id="global")
    assert r1["duplicate"] is False and r2["duplicate"] is True
    assert r1["document_id"] == r2["document_id"]
    assert r1["term_extracted_count"] >= 1
    assert any(t["term"] == "边缘计算网关" for t in r1["mined_terms"])

    repo.record_feedback("s1", "i1", "whitelisted", "微内核", None, "global")
    assert any(
        t["term"] == "微内核" and t["term_type"] == "whitelist"
        for t in repo.list_terms(tag_id="global")
    )
    repo.record_feedback("s1", "i2", "accepted", "组健", "组件", "global", promote_to_rule=True)
    assert any(
        c["wrong_text"] == "组健" and c["canonical_text"] == "组件"
        for c in repo.list_confusion_rules(tag_id="global")
    )

    tag = repo.create_tag("电力工程", "电力专业词库")
    exported = repo.export_terms("csv", tag_id="global")
    assert exported.startswith("\ufeff")
    assert repo.import_terms(exported, "csv", tag_id=tag["id"]) >= 1

    profiles.bind_tags("default", ["global", tag["id"]], primary_tag_id=tag["id"])
    prof = profiles.get_profile("default")
    assert set(prof["tag_ids"]) == {"global", tag["id"]}
    assert prof["primary_tag_id"] == tag["id"]


def test_ingest_docx_cross_tag_accumulation_and_manual_type_protection(tmp_db, tmp_path):
    repo = CorpusRepository(tmp_db)
    # Pre-register manual_standard term before ingesting historical report
    manual = repo.upsert_term(
        term="光伏逆变器",
        term_type="manual_standard",
        frequency=5,
        doc_frequency=1,
        tag_id="global",
        note="核心设备标准称谓",
    )
    assert manual["pinyin_full"] == "guang fu ni bian qi"
    assert manual["pinyin_initials"] == "gfnbq"

    doc1 = build_sample_docx(
        tmp_path / "report_1.docx",
        [
            "系统通过RS-485总线连接光伏逆变器，实现隔离耐压监测。",
            "现场RS-485总线与光伏逆变器通信稳定，隔离耐压达标。",
        ],
    )
    doc2 = tmp_path / "report_2.md"
    doc2.write_text(
        "# 验收报告\n\n采用RS-485总线接入光伏逆变器。\n\n二次联调RS-485总线连接光伏逆变器正常。\n",
        encoding="utf-8",
    )

    res1 = repo.ingest_historical_report(doc1, "report_1.docx", tag_id="global")
    res2 = repo.ingest_historical_report(doc2, "report_2.md", tag_id="global")
    assert res1["duplicate"] is False and res2["duplicate"] is False
    assert len(repo.list_documents(tag_id="global")) == 2

    # Same file ingested into a DIFFERENT tag is NOT a duplicate
    power_tag = repo.create_tag("新能源", "光伏与储能词库")
    res_other = repo.ingest_historical_report(doc1, "report_1.docx", tag_id=power_tag["id"])
    assert res_other["duplicate"] is False
    assert len(repo.list_documents(tag_id=power_tag["id"])) == 1
    assert len(repo.list_documents()) == 3

    # Manual term must keep term_type='manual_standard' and note while accumulating freq & doc_freq
    terms_global = {t["term"]: t for t in repo.list_terms(tag_id="global")}
    assert terms_global["光伏逆变器"]["term_type"] == "manual_standard"
    assert terms_global["光伏逆变器"]["note"] == "核心设备标准称谓"
    assert terms_global["光伏逆变器"]["frequency"] == 9  # 5 + 2 + 2
    assert terms_global["光伏逆变器"]["doc_frequency"] == 3  # 1 + 1 + 1
    assert terms_global["RS-485"]["frequency"] == 4
    assert terms_global["RS-485"]["doc_frequency"] == 2

    # Collocations accumulated across both documents
    collocs = repo.list_collocations(tag_id="global", limit=50)
    colloc_map = {(c["left_term"], c["right_term"]): c["frequency"] for c in collocs}
    assert colloc_map.get(("RS-485", "总线"), 0) == 4
    assert colloc_map.get(("总线", "光伏逆变器"), 0) >= 2


def test_terms_confusions_crud_filtering_and_json_csv_roundtrips(tmp_db):
    repo = CorpusRepository(tmp_db)
    t1 = repo.upsert_term("微服务组件", term_type="manual_standard", frequency=15, note="架构术语")
    t2 = repo.upsert_term("部署架构", term_type="auto_mined", frequency=12, is_active=False)
    assert t1["pinyin_full"] == "wei fu wu zu jian"
    assert t1["pinyin_initials"] == "wfwzj"
    assert t2["is_active"] is False

    # Filter by q (term, pinyin, LIKE wildcards), term_type, active_only
    assert [t["term"] for t in repo.list_terms(q="wfwzj")] == ["微服务组件"]
    assert [t["term"] for t in repo.list_terms(q="架构术语")] == ["微服务组件"]
    assert [t["term"] for t in repo.list_terms(term_type="manual_standard")] == ["微服务组件"]
    assert [t["term"] for t in repo.list_terms(active_only=True)] == ["微服务组件"]
    assert repo.list_terms(q="%") == []

    # JSON roundtrip for terms
    tag_b = repo.create_tag("导入测试", "")
    terms_json = repo.export_terms("json", tag_id="global")
    assert len(json.loads(terms_json)) == 2
    assert repo.import_terms(terms_json, "json", tag_id=tag_b["id"]) == 2
    imported_terms = {t["term"]: t for t in repo.list_terms(tag_id=tag_b["id"])}
    assert imported_terms["微服务组件"]["pinyin_full"] == "wei fu wu zu jian"
    assert imported_terms["部署架构"]["is_active"] is False

    # CSV import without pinyin columns auto-computes pinyin
    csv_minimal = "term,term_type,note\n异构算力,manual_standard,AI基础设施\n"
    assert repo.import_terms(csv_minimal, "csv", tag_id=tag_b["id"]) == 1
    yi = next(t for t in repo.list_terms(tag_id=tag_b["id"]) if t["term"] == "异构算力")
    assert yi["pinyin_full"] == "yi gou suan li" and yi["pinyin_initials"] == "ygsl"

    repo.delete_term(t2["id"])
    assert len(repo.list_terms(tag_id="global")) == 1

    # Confusion rules CRUD + context_keywords + update by rule_id
    c1 = repo.upsert_confusion_rule(
        wrong_text="并发",
        canonical_text="并行",
        rule_kind="confused_concept",
        context_keywords=["多核同时执行", "物理同时"],
        explanation="多核物理同时执行应称并行",
        severity="warning",
        tag_id="global",
    )
    assert c1["context_keywords"] == ["多核同时执行", "物理同时"]
    c1_updated = repo.upsert_confusion_rule(
        wrong_text="并发",
        canonical_text="并行",
        rule_kind="confused_concept",
        context_keywords=["多核同时执行"],
        explanation="更新后的释义",
        severity="error",
        tag_id="global",
        rule_id=c1["id"],
    )
    assert c1_updated["id"] == c1["id"]
    assert c1_updated["severity"] == "error"
    assert c1_updated["context_keywords"] == ["多核同时执行"]

    c2 = repo.upsert_confusion_rule(
        wrong_text="旧平台",
        canonical_text="统一底座",
        rule_kind="deprecated_term",
        explanation="已弃用旧称",
        severity="info",
        tag_id="global",
    )
    assert len(repo.list_confusion_rules(tag_id="global", rule_kind="deprecated_term")) == 1
    assert len(repo.list_confusion_rules(tag_id="global", q="统一底座")) == 1

    # CSV & JSON roundtrips for confusions
    conf_csv = repo.export_confusions("csv", tag_id="global")
    assert conf_csv.startswith("\ufeff")
    assert repo.import_confusions(conf_csv, "csv", tag_id=tag_b["id"]) == 2
    tag_b_confs = {c["wrong_text"]: c for c in repo.list_confusion_rules(tag_id=tag_b["id"])}
    assert tag_b_confs["并发"]["context_keywords"] == ["多核同时执行"]
    assert tag_b_confs["并发"]["severity"] == "error"

    tag_c = repo.create_tag("JSON导入测试", "")
    conf_json = repo.export_confusions("json", tag_id="global")
    assert repo.import_confusions(conf_json, "json", tag_id=tag_c["id"]) == 2
    assert len(repo.list_confusion_rules(tag_id=tag_c["id"])) == 2

    repo.delete_confusion_rule(c2["id"])
    assert len(repo.list_confusion_rules(tag_id="global")) == 1

    with pytest.raises(ValueError):
        repo.export_terms("xml", tag_id="global")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        repo.import_confusions("[]", "xml", tag_id="global")  # type: ignore[arg-type]


def test_feedback_auto_promotion_threshold_and_guards(tmp_db):
    repo = CorpusRepository(tmp_db)
    # 1st and 2nd accepted feedback should NOT promote automatically
    fb1 = repo.record_feedback("s1", "i1", "accepted", "部暑", "部署", "global")
    fb2 = repo.record_feedback("s2", "i2", "custom_fix", "部暑", "部署", "global")
    assert fb1["promoted_rule"] is None
    assert fb2["promoted_rule"] is None
    assert repo.list_confusion_rules(tag_id="global") == []

    # 3rd accepted/custom_fix feedback auto-promotes to confusion_rules
    fb3 = repo.record_feedback("s3", "i3", "accepted", "部暑", "部署", "global")
    assert fb3["promoted_rule"] is not None
    assert fb3["promoted_rule"]["rule_kind"] == "typo"
    assert fb3["promoted_rule"]["source"] == "feedback"
    rules = repo.list_confusion_rules(tag_id="global")
    assert len(rules) == 1 and rules[0]["wrong_text"] == "部暑" and rules[0]["canonical_text"] == "部署"

    # Ignored action must never promote even if repeated 3 times
    for idx in range(3):
        res = repo.record_feedback(f"s{idx}", f"ign{idx}", "ignored", "架构", "框架", "global")
        assert res["promoted_rule"] is None
    assert len(repo.list_confusion_rules(tag_id="global")) == 1

    # Invalid action rejected
    with pytest.raises(ValueError):
        repo.record_feedback("s1", "i9", "invalid_action", "错", "对", "global")


def test_tag_protection_and_profile_desensitize_crud(tmp_db):
    repo = CorpusRepository(tmp_db)
    profiles = ProfileRepository(tmp_db)

    # Builtin global tag cannot be deleted
    with pytest.raises(ValueError):
        repo.delete_tag("global")

    # Duplicate tag name rejected
    t_elec = repo.create_tag("嵌入式", "MCU与驱动")
    with pytest.raises(ValueError):
        repo.create_tag("嵌入式", "重复")

    # Default profile seeded and protected from deletion
    default_prof = profiles.get_profile("default")
    assert default_prof["tag_ids"] == ["global"]
    assert default_prof["primary_tag_id"] == "global"
    assert isinstance(default_prof["enabled_rules"], dict)
    assert isinstance(default_prof["llm_checklist"], list)
    with pytest.raises(ValueError):
        profiles.delete_profile("default")
    with pytest.raises(KeyError):
        profiles.get_profile("does_not_exist")

    # Create, update, bind_tags validation, and delete custom profile
    custom = profiles.create_profile(
        name="嵌入式测试报告",
        description="固件验收模板",
        enabled_rules={"unit_casing": True, "undefined_acronym": True},
        llm_system_prompt="严格检查寄存器与时序",
        llm_checklist=["检查时序参数"],
        tag_ids=["global", t_elec["id"]],
        primary_tag_id=t_elec["id"],
    )
    assert set(custom["tag_ids"]) == {"global", t_elec["id"]}
    assert custom["primary_tag_id"] == t_elec["id"]
    assert custom["enabled_rules"]["undefined_acronym"] is True
    assert custom["llm_checklist"] == ["检查时序参数"]

    # primary_tag_id must be in tag_ids
    with pytest.raises(ValueError):
        profiles.bind_tags(custom["id"], ["global"], primary_tag_id=t_elec["id"])

    # bind_tags defaults primary_tag_id to first tag when omitted
    profiles.bind_tags(custom["id"], [t_elec["id"], "global"], primary_tag_id=None)
    reloaded = profiles.get_profile(custom["id"])
    assert reloaded["primary_tag_id"] == t_elec["id"]

    # Deleting a tag that was primary repairs profile primary_tag_id to remaining bound tag
    repo.delete_tag(t_elec["id"])
    repaired = profiles.get_profile(custom["id"])
    assert repaired["tag_ids"] == ["global"]
    assert repaired["primary_tag_id"] == "global"

    updated = profiles.update_profile(
        custom["id"],
        description="更新说明",
        enabled_rules={"unit_casing": False},
    )
    assert updated["description"] == "更新说明"
    assert updated["enabled_rules"] == {"unit_casing": False}
    assert len(profiles.list_profiles()) == 2

    profiles.delete_profile(custom["id"])
    assert len(profiles.list_profiles()) == 1

    # Desensitize rules CRUD & regex validation
    seeded = profiles.list_desensitize_rules(active_only=True)
    assert len(seeded) == 3

    created_rule = profiles.upsert_desensitize_rule(
        name="客户简称",
        match_type="exact",
        pattern="华星光电",
        category="CLIENT",
        is_active=True,
    )
    assert created_rule["category"] == "CLIENT" and created_rule["is_active"] is True

    edited_rule = profiles.upsert_desensitize_rule(
        name="客户简称(停用)",
        match_type="exact",
        pattern="华星光电",
        category="CLIENT",
        is_active=False,
        rule_id=created_rule["id"],
    )
    assert edited_rule["id"] == created_rule["id"] and edited_rule["is_active"] is False
    assert len(profiles.list_desensitize_rules(active_only=False)) == 4
    assert len(profiles.list_desensitize_rules(active_only=True)) == 3

    with pytest.raises(ValueError):
        profiles.upsert_desensitize_rule("坏正则", "regex", "[unclosed", "CUSTOM")
    with pytest.raises(ValueError):
        profiles.upsert_desensitize_rule("坏类型", "glob", "abc*", "CUSTOM")

    profiles.delete_desensitize_rule(created_rule["id"])
    assert len(profiles.list_desensitize_rules()) == 3


def test_edge_cases_pinyin_whitelist_preservation_and_multitag_queries(tmp_db):
    repo = CorpusRepository(tmp_db)
    profiles = ProfileRepository(tmp_db)

    # Empty string pinyin_full / pinyin_initials must auto-compute via pypinyin
    t = repo.upsert_term(
        term="储能变流器",
        term_type="auto_mined",
        frequency=7,
        doc_frequency=3,
        tag_id="global",
        pinyin_full="",
        pinyin_initials="",
    )
    assert t["pinyin_full"] == "chu neng bian liu qi"
    assert t["pinyin_initials"] == "cnblq"

    # Whitelisting an existing term preserves its frequency and doc_frequency
    fb_wl = repo.record_feedback("s1", "i1", "whitelisted", "储能变流器", None, "global")
    assert fb_wl["whitelisted_term"] is not None
    assert fb_wl["whitelisted_term"]["term_type"] == "whitelist"
    assert fb_wl["whitelisted_term"]["frequency"] == 7
    assert fb_wl["whitelisted_term"]["doc_frequency"] == 3

    # Promoting feedback when a manual rule already exists preserves its custom metadata and reactivates it
    manual_rule = repo.upsert_confusion_rule(
        wrong_text="阻容",
        canonical_text="阻容元件",
        rule_kind="deprecated_term",
        explanation="保留自定义说明",
        severity="error",
        tag_id="global",
        source="manual",
        is_active=False,
    )
    fb_promo = repo.record_feedback("s2", "i2", "accepted", "阻容", "阻容元件", "global", promote_to_rule=True)
    assert fb_promo["promoted_rule"] is not None
    assert fb_promo["promoted_rule"]["id"] == manual_rule["id"]
    assert fb_promo["promoted_rule"]["is_active"] is True
    assert fb_promo["promoted_rule"]["explanation"] == "保留自定义说明"
    assert fb_promo["promoted_rule"]["source"] == "manual"

    # Multi-tag list queries and empty tag_ids
    tag2 = repo.create_tag("通信工程", "")
    repo.upsert_term(term="光模块", term_type="manual_standard", frequency=4, tag_id=tag2["id"])
    multi = repo.list_terms(tag_ids=["global", tag2["id"]], active_only=True)
    assert {"储能变流器", "光模块"}.issubset({item["term"] for item in multi})
    assert repo.list_terms(tag_ids=[]) == []
    assert repo.list_confusion_rules(tag_ids=[]) == []
    assert repo.list_collocations(tag_ids=[]) == []

    # Profile bind_tags deduplication, primary-only update, and empty tag_ids
    p = profiles.create_profile("空分组测试", tag_ids=["global", "global", tag2["id"]], primary_tag_id="global")
    assert set(p["tag_ids"]) == {"global", tag2["id"]}
    p2 = profiles.update_profile(p["id"], primary_tag_id=tag2["id"])
    assert p2["primary_tag_id"] == tag2["id"]
    with pytest.raises(ValueError):
        profiles.update_profile(p["id"], primary_tag_id="nonexistent")
    with pytest.raises(ValueError):
        profiles.bind_tags(p["id"], [], primary_tag_id="global")
    profiles.bind_tags(p["id"], [], primary_tag_id=None)
    p3 = profiles.get_profile(p["id"])
    assert p3["tag_ids"] == [] and p3["primary_tag_id"] is None


def test_miner_preserves_technical_morpheme_terms():
    texts = [
        "系统采用并网逆变器与无功补偿装置，配备有源滤波消除非线性谐波，支持双向馈电。",
        "二期扩容部署并网逆变器并优化无功补偿策略，升级有源滤波模块抑制非线性干扰，保持双向调度。",
        "终端通过无线通信上报在线监测数据，红外探头实时采样电极、正极与负极温度。",
        "运维平台经由无线通信接收在线监测告警，红外仪校准电极及正极、负极接触状态。",
        "核心服务支持并发与并行计算，实测响应时间低于5ms，节省存储空间并保障并网稳定。",
        "压测验证高并发和并行吞吐指标，平均响应时间达标，优化存储空间以配合并网考核。",
    ]
    terms, _ = extract_terms_and_collocations(texts, min_freq=2)
    term_map = {t.term: t for t in terms}

    expected_terms = {
        "并网",
        "并网逆变器",
        "无线通信",
        "无功补偿",
        "有源滤波",
        "非线性",
        "并发",
        "并行",
        "在线监测",
        "红外",
        "电极",
        "正极",
        "负极",
        "响应时间",
        "存储空间",
        "双向",
    }
    missing = expected_terms - set(term_map)
    assert not missing, f"Missing expected technical terms: {missing}"
    assert term_map["并网逆变器"].frequency == 2
    assert term_map["无线通信"].frequency == 2
    assert term_map["响应时间"].frequency == 2


def test_feedback_ignored_and_whitelisted_never_promote_even_with_flag(tmp_db):
    repo = CorpusRepository(tmp_db)

    # Ignored feedback must NOT insert a new confusion rule even when promote_to_rule=True
    fb_ignored = repo.record_feedback(
        "s1", "i1", "ignored", "并发", "并行", "global", promote_to_rule=True
    )
    assert fb_ignored["promoted_rule"] is None
    assert repo.list_confusion_rules(tag_id="global") == []

    # Ignored feedback must NOT reactivate an existing inactive confusion rule either
    inactive = repo.upsert_confusion_rule(
        wrong_text="阻容",
        canonical_text="阻容元件",
        rule_kind="typo",
        severity="warning",
        tag_id="global",
        is_active=False,
    )
    fb_ignored_existing = repo.record_feedback(
        "s1", "i2", "ignored", "阻容", "阻容元件", "global", promote_to_rule=True
    )
    assert fb_ignored_existing["promoted_rule"] is None
    reloaded = next(r for r in repo.list_confusion_rules(tag_id="global") if r["id"] == inactive["id"])
    assert reloaded["is_active"] is False

    # Whitelisted feedback must NOT promote to confusion_rules even when promote_to_rule=True
    fb_wl = repo.record_feedback(
        "s1", "i3", "whitelisted", "微内核", "内核", "global", promote_to_rule=True
    )
    assert fb_wl["whitelisted_term"] is not None
    assert fb_wl["promoted_rule"] is None
    assert all(r["wrong_text"] != "微内核" for r in repo.list_confusion_rules(tag_id="global"))


def test_miner_extracts_gbz_ws_aq_standard_codes():
    texts = [
        (
            "现状评价依据 GBZ 331-2024、GBZ/T 196-2025、WS/T 754-2020、"
            "AQ 3013-2008、HJ 2.2-2018、JJG 188-2017、HAF 003 及 ISO/IEC 27001 开展。"
        ),
        (
            "复核阶段再次核对 GBZ 331-2024、GBZ/T 196-2025、WS/T 754-2020、"
            "AQ 3013-2008、HJ 2.2-2018、JJG 188-2017、HAF 003 与 ISO/IEC 27001 条款。"
        ),
    ]
    terms, _ = extract_terms_and_collocations(texts, min_freq=2)
    term_map = {t.term: t for t in terms}

    expected = {
        "GBZ 331-2024",
        "GBZ/T 196-2025",
        "WS/T 754-2020",
        "AQ 3013-2008",
        "HJ 2.2-2018",
        "JJG 188-2017",
        "HAF 003",
        "ISO/IEC 27001",
    }
    missing = expected - set(term_map)
    assert not missing, f"Missing expected standard codes: {missing}"
    for code in expected:
        assert term_map[code].frequency == 2
        assert term_map[code].pinyin_full == ""
        assert term_map[code].pinyin_initials == ""

