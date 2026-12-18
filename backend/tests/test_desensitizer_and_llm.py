from __future__ import annotations

import asyncio
import socket
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.config import RuntimeConfig
from app.db.database import DEFAULT_DESENSITIZE_RULES
from app.engine.desensitizer import DesensitizeRule, Desensitizer
from app.engine.llm_reviewer import (
    LanPolicyViolationError,
    LlmEndpointConfig,
    LlmReviewer,
    OfflineModeViolationError,
    test_endpoint_connectivity,
    validate_llm_egress,
)
from app.engine.merger import merge_issues
from app.models.schemas import DraftIssue
from tests.helpers import make_block


class _FakeCompletions:
    def __init__(self, parent: FakeOpenAIClient) -> None:
        self._parent = parent

    async def create(self, **kwargs: Any) -> Any:
        self._parent.calls.append(kwargs)
        self._parent.in_flight += 1
        self._parent.max_in_flight = max(self._parent.max_in_flight, self._parent.in_flight)
        try:
            if self._parent.delay_sec > 0:
                await asyncio.sleep(self._parent.delay_sec)
            idx = self._parent._cursor
            if idx < len(self._parent.responses):
                self._parent._cursor += 1
                item = self._parent.responses[idx]
            else:
                item = self._parent.responses[-1]
            if callable(item):
                item = item(kwargs)
                if asyncio.iscoroutine(item):
                    item = await item
            if isinstance(item, BaseException):
                raise item
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=str(item)))]
            )
        finally:
            self._parent.in_flight -= 1


class FakeOpenAIClient:
    def __init__(self, responses: list[Any], *, delay_sec: float = 0.0) -> None:
        self.responses = list(responses)
        self.delay_sec = delay_sec
        self.calls: list[dict[str, Any]] = []
        self._cursor = 0
        self.in_flight = 0
        self.max_in_flight = 0
        self.chat = SimpleNamespace(completions=_FakeCompletions(self))


# ---------------------------------------------------------------------------
# Desensitizer tests (Review Focus #4 part 1)
# ---------------------------------------------------------------------------


def test_desensitizer_longest_first_no_collision_and_full_restoration():
    # Review Focus #4 (part 1)
    rules = [
        DesensitizeRule("short", "exact", "星辰科技", "ORG"),
        DesensitizeRule("long", "exact", "星辰科技有限公司", "ORG"),
        DesensitizeRule("ip", "regex", r"\b(?:\d{1,3}\.){3}\d{1,3}\b", "IP"),
    ]
    ds = Desensitizer(rules).create_session()
    masked = ds.mask_text("星辰科技有限公司（简称星辰科技）主机 10.20.30.40 故障。")
    assert "星辰科技" not in masked and "10.20.30.40" not in masked
    assert "[[ORG_01]]" in masked and "[[ORG_02]]" in masked and "[[IP_01]]" in masked
    assert ds.restore_text(masked) == "星辰科技有限公司（简称星辰科技）主机 10.20.30.40 故障。"


def test_desensitizer_protects_placeholders_and_is_deterministic_across_calls():
    rules = [
        DesensitizeRule("org", "exact", "星辰科技", "ORG"),
        # Rule that would corrupt [[ORG_01]] if placeholders were not protected
        DesensitizeRule("org_code", "exact", "ORG", "TAG"),
        DesensitizeRule("digits", "regex", r"\b\d{2}\b", "NUM"),
    ]
    ds = Desensitizer(rules).create_session()
    first = ds.mask_text("星辰科技提交了 ORG 文档编号 01。")
    second = ds.mask_text("星辰科技再次确认编号 01。")

    assert "星辰科技" not in first
    assert "[[ORG_01]]" in first
    assert "[[TAG_01]]" in first
    assert "[[NUM_01]]" in first
    # Deterministic mapping across calls in the same session
    assert "[[ORG_01]]" in second
    assert "[[NUM_01]]" in second
    assert ds.restore_text(first) == "星辰科技提交了 ORG 文档编号 01。"
    assert ds.restore_text(second) == "星辰科技再次确认编号 01。"


def test_desensitizer_avoids_collision_with_preexisting_literal_placeholder():
    rules = [DesensitizeRule("org", "exact", "星辰科技", "ORG")]
    ds = Desensitizer(rules).create_session()
    source = "模板示例 [[ORG_01]] 由星辰科技维护。"
    masked = ds.mask_text(source)
    assert "星辰科技" not in masked
    assert "[[ORG_02]]" in masked
    assert ds.restore_text(masked) == source


def test_desensitizer_inactive_rules_builtin_regex_and_preview():
    rules = [
        DesensitizeRule("inactive_org", "exact", "星辰科技", "ORG", is_active=False),
        DesensitizeRule("project", "exact", "天枢项目", "PROJECT", is_active=True),
        *[
            DesensitizeRule(name, match_type, pattern, category, bool(is_active))
            for _id, name, match_type, pattern, category, is_active in DEFAULT_DESENSITIZE_RULES
        ],
    ]
    ds = Desensitizer(rules).create_session()
    blocks = [
        make_block(
            "b1",
            "星辰科技的天枢项目服务器 192.168.10.8 联系人 ops@example.com 电话 13812345678。",
            order_index=0,
        ),
        make_block("b2", "本段不含任何敏感信息。", order_index=1),
        make_block("b3", "天枢项目备份节点 192.168.10.8。", order_index=2),
    ]
    preview = ds.preview(blocks)

    assert preview["total_hits"] == 6
    assert len(preview["items"]) == 3
    assert preview["items"][0]["block_id"] == "b1"
    assert preview["items"][0]["changed"] is True
    assert "星辰科技" in preview["items"][0]["masked_text"]  # inactive rule untouched
    assert "天枢项目" not in preview["items"][0]["masked_text"]
    assert "192.168.10.8" not in preview["items"][0]["masked_text"]
    assert "ops@example.com" not in preview["items"][0]["masked_text"]
    assert "13812345678" not in preview["items"][0]["masked_text"]
    assert preview["items"][1]["changed"] is False
    assert preview["items"][2]["changed"] is True

    # Distinct mappings: PROJECT, IP, EMAIL, PHONE
    assert len(preview["mappings"]) == 4
    categories = {m["category"] for m in preview["mappings"]}
    assert categories == {"PROJECT", "IP", "EMAIL", "PHONE"}
    for item in preview["items"]:
        assert ds.restore_text(item["masked_text"]) == item["original_text"]


def test_desensitizer_rejects_invalid_regex():
    with pytest.raises(ValueError, match="regex"):
        Desensitizer([DesensitizeRule("bad", "regex", "[unclosed", "BAD")])


def test_desensitizer_builtin_ipv4_and_email_before_sentence_period():
    builtin_rules = [
        DesensitizeRule(name, match_type, pattern, category, bool(is_active))
        for _id, name, match_type, pattern, category, is_active in DEFAULT_DESENSITIZE_RULES
    ]
    ds = Desensitizer(builtin_rules).create_session()
    source = (
        "Gateway is 10.20.30.40. Contact alice@corp.com. "
        "Fallback a@b.com.cn. Release 1.2.3.4.5."
    )
    masked = ds.mask_text(source)

    assert "10.20.30.40" not in masked
    assert "alice@corp.com" not in masked
    assert "a@b.com.cn" not in masked
    assert "1.2.3.4.5" in masked
    assert "[[IP_01]]." in masked
    assert "[[EMAIL_01]]." in masked
    assert "[[EMAIL_02]]." in masked
    assert ds.restore_text(masked) == source


def test_desensitizer_skips_four_level_section_numbers_while_masking_real_ipv4():
    from app.engine.desensitizer import _is_likely_section_or_version_number

    builtin_rules = [
        DesensitizeRule(name, match_type, pattern, category, bool(is_active))
        for _id, name, match_type, pattern, category, is_active in DEFAULT_DESENSITIZE_RULES
    ]

    # 1. Section numbers, clause refs, version numbers, TOC rows -> 0 false masks
    false_positive_blocks = [
        make_block(
            "h_sec",
            "1.2.4.1 警示标识与个体防护类",
            block_type="heading",
            heading_level=4,
            order_index=0,
        ),
        make_block("p_sec", "1.2.4.1 警示标识与个体防护类", order_index=1),
        make_block("p_nospace", "12.1.6.1主要负责人及职业卫生管理人员培训", order_index=2),
        make_block("p_ref", "详见 1.8.4.3 相关规定。", order_index=3),
        make_block("p_ver", "软件版本 2.1.3.4（含 v2.1.3.4 与 V2.1.3.4）已发布。", order_index=4),
        make_block(
            "toc_sec",
            "目录 1.6.2.1\t8",
            source_meta={"is_toc": True},
            order_index=5,
        ),
        make_block("tbl_std", "GBZ1-2010 5.2.1.1", block_type="table_cell", order_index=6),
        make_block("tbl_clause", "第7.2.3.3条", block_type="table_cell", order_index=7),
        make_block(
            "h_high_chap",
            "35.2.4.1 补充附录说明",
            block_type="heading",
            heading_level=4,
            order_index=8,
        ),
        make_block(
            "h_server_title",
            "1.2.4.1 服务器安全配置要求",
            block_type="heading",
            heading_level=4,
            order_index=9,
        ),
        make_block(
            "p_comma_clause",
            "参见第1.2.4.1节，本服务器采用双机热备。",
            order_index=10,
        ),
        make_block(
            "p_ascii_word",
            "请核对 script 1.2.3.4 与 zip 2.1.3.4 文件。",
            order_index=11,
        ),
    ]

    ds_fp = Desensitizer(builtin_rules).create_session()
    fp_preview = ds_fp.preview(false_positive_blocks)
    assert fp_preview["total_hits"] == 0, f"Unexpected false masks: {fp_preview['mappings']}"
    assert fp_preview["mappings"] == []
    for item in fp_preview["items"]:
        assert item["changed"] is False
        assert item["masked_text"] == item["original_text"]

    # Consistency check: mask_text() and mask_block() agree on section/version/TOC text
    for blk in false_positive_blocks:
        ds_blk = Desensitizer(builtin_rules).create_session()
        assert ds_blk.mask_block(blk) == blk.text
        if blk.block_id not in {"h_high_chap", "h_server_title"}:
            ds_txt = Desensitizer(builtin_rules).create_session()
            assert ds_txt.mask_text(blk.text) == blk.text

    # Direct helper check on multiline text (e.g. desensitize live test box)
    multiline = "1.2.4.1 警示标识与个体防护类\n1.2.4.2 职业病危害因素防护类\n详见 1.8.4.3 相关规定"
    ds_multi = Desensitizer(builtin_rules).create_session()
    assert ds_multi.mask_text(multiline) == multiline
    assert _is_likely_section_or_version_number(
        "1.2.4.1 警示标识与个体防护类", 0, 7, block=false_positive_blocks[0]
    )

    # 2. Real IPv4 addresses -> 100% masked as [[IP_xx]] and restored losslessly
    real_ip_cases = [
        ("ip_rfc1918_192", "业务网段 192.168.10.25 告警。", "192.168.10.25"),
        ("ip_rfc1918_10_ctx", "内网主机 10.0.1.8 连接超时。", "10.0.1.8"),
        ("ip_octet_ge_100", "上游出口 10.128.20.5 响应缓慢。", "10.128.20.5"),
        ("ip_rfc1918_172", "数据库地址 172.16.5.2 主备切换。", "172.16.5.2"),
        ("ip_public", "回调源站 203.0.113.10 认证失败。", "203.0.113.10"),
        ("ip_url_port", "请勿直接访问 http://1.2.3.4:8080/health 接口。", "1.2.3.4"),
        ("ip_explicit_ctx", "服务器 IP 1.2.4.1 需切换至只读模式。", "1.2.4.1"),
        ("ip_cidr", "允许网段 10.0.1.0/24 访问。", "10.0.1.0"),
        ("ip_loopback", "本地监听 127.0.0.1 正常。", "127.0.0.1"),
        ("ip_zero", "绑定 0.0.0.0 存在暴露风险。", "0.0.0.0"),
    ]
    real_blocks = [
        make_block(bid, text, order_index=idx)
        for idx, (bid, text, _ip) in enumerate(real_ip_cases)
    ]

    ds_real = Desensitizer(builtin_rules).create_session()
    real_preview = ds_real.preview(real_blocks)
    assert real_preview["total_hits"] == len(real_ip_cases)
    assert len(real_preview["mappings"]) == len(real_ip_cases)
    assert all(m["category"] == "IP" for m in real_preview["mappings"])

    for (bid, text, expected_ip), item in zip(real_ip_cases, real_preview["items"], strict=True):
        assert item["block_id"] == bid
        assert item["changed"] is True
        assert expected_ip not in item["masked_text"]
        assert "[[IP_" in item["masked_text"]
        assert ds_real.restore_text(item["masked_text"]) == text

        # mask_text() and mask_block() produce identical output for each case
        ds_a = Desensitizer(builtin_rules).create_session()
        ds_b = Desensitizer(builtin_rules).create_session()
        blk = make_block(bid, text, order_index=0)
        masked_txt = ds_a.mask_text(text)
        masked_blk = ds_b.mask_block(blk)
        assert masked_txt == masked_blk
        assert expected_ip not in masked_txt
        assert ds_a.restore_text(masked_txt) == text
        assert ds_b.restore_text(masked_blk) == text

    # Real IPv4 inside a heading must still be masked
    ip_heading = make_block(
        "h_real_ip",
        "2.1 服务器 IP 1.2.4.1 与 192.168.10.25 核查",
        block_type="heading",
        heading_level=2,
        order_index=0,
    )
    ds_h = Desensitizer(builtin_rules).create_session()
    masked_h = ds_h.mask_block(ip_heading)
    assert "1.2.4.1" not in masked_h and "192.168.10.25" not in masked_h
    assert ds_h.restore_text(masked_h) == ip_heading.text

    # 3. Custom rules isolation: exact IP rule, non-IPv4 IP regex, and non-IP regex are NOT suppressed
    custom_ds = Desensitizer(
        [
            DesensitizeRule("exact_ip", "exact", "1.2.4.1", "IP"),
            DesensitizeRule("ipv6", "regex", r"2001:db8::\d+", "IP"),
            DesensitizeRule("clause_tag", "regex", r"1\.8\.4\.3", "CLAUSE"),
        ]
    ).create_session()
    custom_src = "1.2.4.1 警示标识；节点 2001:db8::1；详见 1.8.4.3。"
    custom_masked = custom_ds.mask_text(custom_src)
    assert "1.2.4.1" not in custom_masked
    assert "2001:db8::1" not in custom_masked
    assert "1.8.4.3" not in custom_masked
    assert custom_ds.restore_text(custom_masked) == custom_src

    # 4. Existing/legacy DB regex compatibility via Desensitizer.from_dicts
    legacy_rows = [
        {
            "id": "builtin_ipv4",
            "name": "IPv4 地址",
            "match_type": "regex",
            "pattern": r"\b(?:\d{1,3}\.){3}\d{1,3}\b",
            "category": "IP",
            "is_active": 1,
        }
    ]
    legacy_ds = Desensitizer.from_dicts(legacy_rows).create_session()
    assert legacy_ds.mask_text("1.2.4.1 警示标识与个体防护类") == "1.2.4.1 警示标识与个体防护类"
    assert legacy_ds.mask_text("详见 1.8.4.3 相关规定") == "详见 1.8.4.3 相关规定"
    legacy_real = legacy_ds.mask_text("服务器 IP 1.2.4.1 与 192.168.10.25")
    assert "1.2.4.1" not in legacy_real and "192.168.10.25" not in legacy_real
    assert legacy_ds.restore_text(legacy_real) == "服务器 IP 1.2.4.1 与 192.168.10.25"

    # Words ending in 表 (like 列表) must not falsely block real non-small IPv4 addresses
    list_ds = Desensitizer(builtin_rules).create_session()
    list_masked = list_ds.mask_text("白名单列表：47.52.10.20")
    assert "47.52.10.20" not in list_masked
    assert list_ds.restore_text(list_masked) == "白名单列表：47.52.10.20"


# ---------------------------------------------------------------------------
# Egress guard tests (Review Focus #4 part 2)
# ---------------------------------------------------------------------------


def test_offline_only_and_lan_llm_only_egress_guards(monkeypatch, tmp_path):
    # Review Focus #4 (part 2)
    with pytest.raises(OfflineModeViolationError):
        validate_llm_egress(
            "http://127.0.0.1:11434/v1",
            RuntimeConfig(data_dir=tmp_path, offline_only=True),
        )
    lan_cfg = RuntimeConfig(data_dir=tmp_path, lan_llm_only=True)
    validate_llm_egress("http://127.0.0.1:11434/v1", lan_cfg)
    validate_llm_egress("http://192.168.1.50:8000/v1", lan_cfg)
    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda host, *a, **kw: [(2, 1, 6, "", ("8.8.8.8", 443))],
    )
    with pytest.raises(LanPolicyViolationError):
        validate_llm_egress("https://api.openai.com/v1", lan_cfg)
    with pytest.raises(LanPolicyViolationError):
        validate_llm_egress("http://[2001:4860:4860::8888]/v1", lan_cfg)


def test_egress_guard_comprehensive_ip_and_dns_matrix(monkeypatch, tmp_path):
    # offline_only must fail BEFORE any DNS lookup
    dns_called = False

    def _fail_if_dns(*args: Any, **kwargs: Any) -> Any:
        nonlocal dns_called
        dns_called = True
        raise AssertionError("DNS should not be called under offline_only=True")

    monkeypatch.setattr("socket.getaddrinfo", _fail_if_dns)
    with pytest.raises(OfflineModeViolationError):
        validate_llm_egress(
            "https://ollama.local/v1",
            RuntimeConfig(data_dir=tmp_path, offline_only=True, lan_llm_only=True),
        )
    assert dns_called is False

    lan_cfg = RuntimeConfig(data_dir=tmp_path, lan_llm_only=True)

    # Allowed IP literals: loopback, RFC1918, IPv6 ULA, and IPv4-mapped versions
    for allowed_url in [
        "http://127.0.0.1:11434/v1",
        "http://127.1.2.3:8080/v1",
        "http://[::1]:11434/v1",
        "http://10.0.0.5:8000/v1",
        "http://172.16.0.1:8000/v1",
        "http://172.31.255.254:8000/v1",
        "http://192.168.0.10:8000/v1",
        "http://[fc00::1]:8000/v1",
        "http://[fd12:3456:789a::1]:8000/v1",
        "http://[::ffff:127.0.0.1]:11434/v1",
        "http://[::ffff:192.168.1.50]:8000/v1",
        "http://[::ffff:10.1.2.3]:8000/v1",
    ]:
        validate_llm_egress(allowed_url, lan_cfg)

    # Rejected IP literals: public, link-local/metadata, unspecified, multicast, boundary RFC1918, invalid scheme/host
    for forbidden_url in [
        "http://8.8.8.8/v1",
        "http://172.15.255.255:8000/v1",
        "http://172.32.0.1:8000/v1",
        "http://169.254.169.254/latest/meta-data",
        "http://[fe80::1]:8000/v1",
        "http://0.0.0.0:8000/v1",
        "http://[::]:8000/v1",
        "http://224.0.0.1:8000/v1",
        "http://[ff02::1]:8000/v1",
        "http://[::ffff:8.8.8.8]:8000/v1",
        "http://[::ffff:169.254.169.254]/v1",
        "http://[::ffff:0.0.0.0]/v1",
        "ftp://127.0.0.1:21/v1",
        "http:///v1",
        "",
    ]:
        with pytest.raises(LanPolicyViolationError, match="."):
            validate_llm_egress(forbidden_url, lan_cfg)

    # Hostname resolving purely to LAN IPs -> allowed
    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda host, *a, **kw: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.10.20", 8000)),
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fd00::20", 8000, 0, 0)),
        ],
    )
    validate_llm_egress("http://ollama.internal:8000/v1", lan_cfg)

    # Mixed DNS result (one LAN IP + one public IP) -> MUST reject
    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda host, *a, **kw: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.10.20", 8000)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 8000)),
        ],
    )
    with pytest.raises(LanPolicyViolationError):
        validate_llm_egress("http://dual-home.example/v1", lan_cfg)

    # DNS failure -> MUST reject with LanPolicyViolationError
    def _raise_gaierror(*args: Any, **kwargs: Any) -> Any:
        raise socket.gaierror("Name or service not known")

    monkeypatch.setattr("socket.getaddrinfo", _raise_gaierror)
    with pytest.raises(LanPolicyViolationError):
        validate_llm_egress("http://unresolvable.invalid/v1", lan_cfg)


@pytest.mark.anyio
async def test_default_openai_client_disables_redirects_under_lan_only_and_closes(
    monkeypatch, tmp_path
):
    captured_kwargs: list[dict[str, Any]] = []
    closed_flags: list[bool] = []

    class CapturingAsyncOpenAI:
        def __init__(self, **kwargs: Any) -> None:
            captured_kwargs.append(kwargs)
            self.chat = FakeOpenAIClient(["[]"]).chat

        async def close(self) -> None:
            closed_flags.append(True)

    monkeypatch.setattr("app.engine.llm_reviewer.AsyncOpenAI", CapturingAsyncOpenAI)

    lan_cfg = RuntimeConfig(data_dir=tmp_path, lan_llm_only=True)
    ep = LlmEndpointConfig("http://127.0.0.1:11434/v1", "", "qwen2.5", timeout_sec=12)

    reviewer = LlmReviewer(lan_cfg)
    blocks = [make_block("b1", "系统正常运行。")]
    events = [ev async for ev in reviewer.review_chunks(blocks, ep, "sys")]

    assert any(ev["type"] == "progress" and ev["percent"] == 100 for ev in events)
    assert len(captured_kwargs) == 1
    http_client = captured_kwargs[0].get("http_client")
    assert isinstance(http_client, httpx.AsyncClient)
    assert http_client.follow_redirects is False
    assert http_client.is_closed is True
    assert closed_flags == [True]


@pytest.mark.anyio
async def test_endpoint_connectivity_enforces_guard_and_reports_status(monkeypatch, tmp_path):
    ep = LlmEndpointConfig("https://api.openai.com/v1", "sk-test", "gpt-4o-mini", timeout_sec=5)

    with pytest.raises(OfflineModeViolationError):
        await test_endpoint_connectivity(ep, RuntimeConfig(data_dir=tmp_path, offline_only=True))

    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda host, *a, **kw: [(2, 1, 6, "", ("8.8.8.8", 443))],
    )
    with pytest.raises(LanPolicyViolationError):
        await test_endpoint_connectivity(ep, RuntimeConfig(data_dir=tmp_path, lan_llm_only=True))

    lan_ep = LlmEndpointConfig("http://127.0.0.1:11434/v1", "k", "qwen", timeout_sec=5)
    ok_res = await test_endpoint_connectivity(
        lan_ep,
        RuntimeConfig(data_dir=tmp_path, lan_llm_only=True),
        client_factory=lambda _e: FakeOpenAIClient(["pong"]),
    )
    assert ok_res["ok"] is True
    assert ok_res["model"] == "qwen"
    assert ok_res["latency_ms"] >= 0
    assert ok_res["error"] is None

    err_res = await test_endpoint_connectivity(
        lan_ep,
        RuntimeConfig(data_dir=tmp_path, lan_llm_only=True),
        client_factory=lambda _e: FakeOpenAIClient([RuntimeError("connection refused")]),
    )
    assert err_res["ok"] is False
    assert "connection refused" in err_res["error"]


# ---------------------------------------------------------------------------
# LlmReviewer tests
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_llm_reviewer_anchor_verify_degradation_restoration_and_partial_retry(tmp_path):
    ds = Desensitizer([DesensitizeRule("org", "exact", "星辰科技", "ORG")]).create_session()
    blocks = [make_block("b1", "星辰科技系统发生组健异常。"), make_block("b2", "第二分块文本。" * 20)]
    mock_client = FakeOpenAIClient([
        '[{"block_id":"b1","original_text":"[[ORG_01]]系统发生组健","suggested_text":"[[ORG_01]]系统发生组件","category":"typo","severity":"error","reason":"[[ORG_01]]处错别字"},'
        '{"block_id":"b1","original_text":"不存在的幻觉片段","suggested_text":"乱改","category":"style","severity":"info","reason":"语义不清晰"}]',
        TimeoutError("chunk 2 timeout"),
    ])
    reviewer = LlmReviewer(RuntimeConfig(data_dir=tmp_path), client_factory=lambda ep: mock_client)
    ep = LlmEndpointConfig("http://127.0.0.1:11434/v1", "k", "qwen", max_chunk_chars=30, timeout_sec=5)
    events = [ev async for ev in reviewer.review_chunks(blocks, ep, "sys", [], [], ds)]
    found = [i for ev in events if ev["type"] == "issues" for i in ev["issues"]]
    assert any(
        i.original_text == "星辰科技系统发生组健"
        and i.suggested_text == "星辰科技系统发生组件"
        and "星辰科技" in i.reason
        and i.is_paragraph_level is False
        and i.start_offset == 0
        and i.end_offset == len("星辰科技系统发生组健")
        for i in found
    )
    assert any(
        i.is_paragraph_level is True
        and i.suggested_text == ""
        and i.original_text == blocks[0].text
        and i.start_offset == 0
        and i.end_offset == len(blocks[0].text)
        for i in found
    )
    assert any(
        ev["type"] == "chunk_error" and ev["chunk_index"] == 1 and ev["block_ids"] == ["b2"]
        for ev in events
    )
    # Verify raw sensitive organization name was never sent to LLM
    for call in mock_client.calls:
        for msg in call["messages"]:
            assert "星辰科技" not in msg["content"]

    # Partial retry targeting ONLY chunk_index=1
    retry_client = FakeOpenAIClient([
        '```json\n[{"block_id":"b2","original_text":"第二分块文本。","suggested_text":"第二分块正文。","category":"style","severity":"warning","reason":"措辞优化"}]\n```'
    ])
    retry_reviewer = LlmReviewer(
        RuntimeConfig(data_dir=tmp_path),
        client_factory=lambda ep: retry_client,
    )
    retry_events = [
        ev
        async for ev in retry_reviewer.review_chunks(
            blocks, ep, "sys", [], [], ds, target_chunk_indices=[1]
        )
    ]
    assert len(retry_client.calls) == 1
    retry_found = [i for ev in retry_events if ev["type"] == "issues" for i in ev["issues"]]
    assert len(retry_found) == 1
    assert retry_found[0].block_id == "b2"
    assert retry_found[0].suggested_text == "第二分块正文。"
    assert not any(ev["type"] == "chunk_error" for ev in retry_events)


@pytest.mark.anyio
async def test_llm_reviewer_retries_transient_error_and_respects_concurrency(tmp_path):
    b1_attempts = 0

    def _responder(kwargs: dict[str, Any]) -> Any:
        nonlocal b1_attempts
        user_msg = kwargs["messages"][-1]["content"]
        if "[block_id=b1]" in user_msg:
            b1_attempts += 1
            if b1_attempts == 1:
                return RuntimeError("temporary 503")
            return '[{"block_id":"b1","original_text":"错别字","suggested_text":"正确词","category":"typo","severity":"error","reason":"重试成功"}]'
        return "[]"

    mock_client = FakeOpenAIClient([_responder], delay_sec=0.02)
    blocks = [
        make_block("b1", "包含错别字的段落。" * 3, order_index=0),
        make_block("b2", "第二段正常文本内容。" * 3, order_index=1),
        make_block("b3", "第三段正常文本内容。" * 3, order_index=2),
    ]
    reviewer = LlmReviewer(
        RuntimeConfig(data_dir=tmp_path),
        client_factory=lambda ep: mock_client,
        max_retries=1,
        retry_backoff_sec=0.01,
    )
    ep = LlmEndpointConfig(
        "http://127.0.0.1:11434/v1",
        "k",
        "qwen",
        max_chunk_chars=25,
        concurrency=2,
        timeout_sec=5,
    )
    events = [ev async for ev in reviewer.review_chunks(blocks, ep, "sys")]
    assert b1_attempts == 2
    assert mock_client.max_in_flight <= 2
    assert not any(ev["type"] == "chunk_error" for ev in events)
    issues = [i for ev in events if ev["type"] == "issues" for i in ev["issues"]]
    assert any(i.block_id == "b1" and i.suggested_text == "正确词" for i in issues)
    progress_events = [ev for ev in events if ev["type"] == "progress"]
    assert progress_events[-1]["completed"] == 3
    assert progress_events[-1]["total"] == 3
    assert progress_events[-1]["percent"] == 100


@pytest.mark.anyio
async def test_llm_reviewer_cancel_event_stops_remaining_chunks(tmp_path):
    cancel_event = asyncio.Event()
    blocks = [
        make_block(f"b{i}", f"第{i}分块正文内容测试。" * 4, order_index=i)
        for i in range(6)
    ]
    mock_client = FakeOpenAIClient(["[]"] * 6, delay_sec=0.03)
    reviewer = LlmReviewer(RuntimeConfig(data_dir=tmp_path), client_factory=lambda ep: mock_client)
    ep = LlmEndpointConfig(
        "http://127.0.0.1:11434/v1",
        "k",
        "qwen",
        max_chunk_chars=30,
        concurrency=1,
        timeout_sec=5,
    )

    events: list[dict[str, Any]] = []
    async for ev in reviewer.review_chunks(blocks, ep, "sys", cancel_event=cancel_event):
        events.append(ev)
        if ev["type"] == "progress" and ev["completed"] == 1:
            cancel_event.set()

    assert len(mock_client.calls) < 6
    assert any(ev["type"] == "cancelled" for ev in events)


@pytest.mark.anyio
async def test_llm_reviewer_summary_check_and_heading_masking(tmp_path):
    ds = Desensitizer([DesensitizeRule("org", "exact", "星辰科技", "ORG")]).create_session()
    blocks = [
        make_block("h1", "第1章 星辰科技系统摘要", block_type="heading", heading_level=1, order_index=0),
        make_block("b1", "综上，星辰科技平台实测吞吐量达到 5000 TPS。", order_index=1),
        make_block("h2", "第2章 压测结果", block_type="heading", heading_level=1, order_index=2),
        make_block("b2", "压测结论显示系统最大吞吐量为 3200 TPS。", order_index=3),
    ]
    mock_client = FakeOpenAIClient([
        "[]",  # chapter 1
        "[]",  # chapter 2
        '[{"block_id":"b2","original_text":"3200 TPS","suggested_text":"5000 TPS","category":"consistency","severity":"error","reason":"[[ORG_01]]摘要与压测结论数值不一致"}]',
    ])
    reviewer = LlmReviewer(RuntimeConfig(data_dir=tmp_path), client_factory=lambda ep: mock_client)
    ep = LlmEndpointConfig(
        "http://127.0.0.1:11434/v1",
        "k",
        "qwen",
        max_chunk_chars=200,
        concurrency=1,
        timeout_sec=5,
    )
    events = [
        ev
        async for ev in reviewer.review_chunks(
            blocks,
            ep,
            "sys",
            ["检查数值一致性"],
            [{"wrong_text": "星辰科技旧称", "canonical_text": "星辰科技", "explanation": "规范称谓"}],
            ds,
            summary_check=True,
        )
    ]
    # 2 chapter chunks + 1 summary_check call
    assert len(mock_client.calls) == 3
    for call in mock_client.calls:
        for msg in call["messages"]:
            assert "星辰科技" not in msg["content"]

    issues = [i for ev in events if ev["type"] == "issues" for i in ev["issues"]]
    assert any(
        i.block_id == "b2"
        and i.original_text == "3200 TPS"
        and i.suggested_text == "5000 TPS"
        and "星辰科技" in i.reason
        for i in issues
    )


@pytest.mark.anyio
async def test_llm_reviewer_blocks_before_creating_client_when_offline(tmp_path):
    factory_called = False

    def _bad_factory(_ep: LlmEndpointConfig) -> Any:
        nonlocal factory_called
        factory_called = True
        return FakeOpenAIClient(["[]"])

    reviewer = LlmReviewer(
        RuntimeConfig(data_dir=tmp_path, offline_only=True),
        client_factory=_bad_factory,
    )
    ep = LlmEndpointConfig("http://127.0.0.1:11434/v1", "k", "qwen")
    with pytest.raises(OfflineModeViolationError):
        async for _ in reviewer.review_chunks([make_block("b1", "测试")], ep, "sys"):
            pass
    assert factory_called is False


# ---------------------------------------------------------------------------
# Merger tests
# ---------------------------------------------------------------------------


def test_merge_issues_dedup_boost_and_keep_conflicts():
    i1 = DraftIssue(
        block_id="b1",
        start_offset=2,
        end_offset=4,
        original_text="组健",
        suggested_text="组件",
        source="lexicon",
        category="typo",
        severity="error",
        reason="词库",
    )
    i2 = DraftIssue(
        block_id="b1",
        start_offset=2,
        end_offset=4,
        original_text="组健",
        suggested_text="组件",
        source="llm",
        category="typo",
        severity="error",
        reason="AI",
    )
    i3 = DraftIssue(
        block_id="b1",
        start_offset=2,
        end_offset=4,
        original_text="组健",
        suggested_text="模块",
        source="llm",
        category="concept",
        severity="warning",
        reason="AI改模块",
    )
    merged = merge_issues([i1, i2, i3])
    assert len(merged) == 2
    hybrid = next(m for m in merged if m.source == "hybrid")
    assert hybrid.suggested_text == "组件"
    assert hybrid.confidence == pytest.approx(0.9)
    assert "词库" in hybrid.reason and "AI" in hybrid.reason
    conflict = next(m for m in merged if m.suggested_text == "模块")
    assert conflict.source == "llm"


def test_merge_issues_same_source_preserved_paragraph_level_and_no_input_mutation():
    same_a = DraftIssue(
        block_id="b1",
        start_offset=0,
        end_offset=2,
        original_text="登陆",
        suggested_text="登录",
        source="lexicon",
        category="typo",
        severity="warning",
        confidence=0.95,
        reason="词库规则",
    )
    same_b = DraftIssue(
        block_id="b1",
        start_offset=0,
        end_offset=2,
        original_text="登陆",
        suggested_text="登录",
        source="lexicon",
        category="typo",
        severity="error",
        confidence=0.92,
        reason="词库规则",
    )
    para_a = DraftIssue(
        block_id="b1",
        start_offset=0,
        end_offset=20,
        original_text="登陆系统后进行测试检查。",
        suggested_text="",
        source="hard_rule",
        category="consistency",
        severity="warning",
        is_paragraph_level=True,
        confidence=0.7,
        reason="跨段数值不一致",
    )
    para_b = DraftIssue(
        block_id="b1",
        start_offset=0,
        end_offset=20,
        original_text="登陆系统后进行测试检查。",
        suggested_text="",
        source="llm",
        category="consistency",
        severity="error",
        is_paragraph_level=True,
        confidence=0.75,
        reason="AI核对发现指标冲突",
    )

    merged = merge_issues([same_a, same_b, para_a, para_b])
    assert len(merged) == 2

    char_issue = next(m for m in merged if not m.is_paragraph_level)
    assert char_issue.source == "lexicon"  # same source does NOT become hybrid
    assert char_issue.severity == "error"
    assert char_issue.confidence == pytest.approx(0.99)  # capped at 0.99
    assert char_issue.reason == "词库规则"  # deduplicated reason

    para_issue = next(m for m in merged if m.is_paragraph_level)
    assert para_issue.source == "hybrid"
    assert para_issue.severity == "error"
    assert para_issue.confidence == pytest.approx(0.85)
    assert "跨段数值不一致" in para_issue.reason and "AI核对发现指标冲突" in para_issue.reason

    # Inputs were not mutated
    assert same_a.severity == "warning"
    assert same_a.confidence == pytest.approx(0.95)


@pytest.mark.anyio
async def test_llm_reviewer_json_wrappers_prose_decoys_and_invalid_json_isolation(tmp_path):
    blocks = [
        make_block("b1", "第一段包含错字示例。", order_index=0),
        make_block("b2", "第二段也是需要检查的正文内容。", order_index=1),
        make_block("b3", "第三段内容用于验证无效JSON隔离。", order_index=2),
    ]
    mock_client = FakeOpenAIClient([
        # Chunk 0: prose with decoy non-dict JSON array [1, 2] before real issues array
        '参考条款 [1, 2]，审校结果如下：[{"block_id":"b1","original_text":"错字","suggested_text":"正字","category":"typo","severity":"error","reason":"错别字"}]',
        # Chunk 1: wrapper dict {"issues": [...]} inside markdown fence
        '```json\n{"issues":[{"block_id":"b2","original_text":"检查","suggested_text":"核验","category":"style","severity":"info","reason":"术语规范"}]}\n```',
        # Chunk 2: unparseable non-JSON garbage -> should emit chunk_error without aborting
        "抱歉，模型输出被截断且不是有效JSON",
    ])
    reviewer = LlmReviewer(
        RuntimeConfig(data_dir=tmp_path),
        client_factory=lambda ep: mock_client,
        max_retries=0,
    )
    ep = LlmEndpointConfig(
        "http://127.0.0.1:11434/v1",
        "k",
        "qwen",
        max_chunk_chars=15,
        concurrency=1,
        timeout_sec=5,
    )
    events = [ev async for ev in reviewer.review_chunks(blocks, ep, "sys")]
    issues = [i for ev in events if ev["type"] == "issues" for i in ev["issues"]]
    assert any(i.block_id == "b1" and i.suggested_text == "正字" for i in issues)
    assert any(i.block_id == "b2" and i.suggested_text == "核验" for i in issues)
    assert any(ev["type"] == "chunk_error" and ev["chunk_index"] == 2 for ev in events)


def test_merge_issues_partial_overlap_prefers_narrower_anchor_and_preserves_cross_block():
    wide_llm = DraftIssue(
        block_id="b1",
        start_offset=2,
        end_offset=5,
        original_text="组健 ",
        suggested_text="组件",
        source="llm",
        category="general",
        severity="warning",
        confidence=0.75,
        reason="AI提示",
        rule_code="llm_review",
    )
    narrow_lex = DraftIssue(
        block_id="b1",
        start_offset=2,
        end_offset=4,
        original_text="组健",
        suggested_text="组件",
        source="lexicon",
        category="typo",
        severity="error",
        confidence=0.85,
        reason="词库命中",
        rule_code="lex_typo",
    )
    other_block = DraftIssue(
        block_id="b2",
        start_offset=2,
        end_offset=4,
        original_text="组健",
        suggested_text="组件",
        source="lexicon",
        category="typo",
        severity="error",
        confidence=0.85,
        reason="词库命中",
    )
    merged = merge_issues([wide_llm, narrow_lex, other_block])
    assert len(merged) == 2
    b1_issue = next(m for m in merged if m.block_id == "b1")
    assert b1_issue.source == "hybrid"
    assert (b1_issue.start_offset, b1_issue.end_offset, b1_issue.original_text) == (2, 4, "组健")
    assert b1_issue.category == "typo"
    assert b1_issue.severity == "error"
    assert b1_issue.confidence == pytest.approx(0.95)
    assert b1_issue.rule_code == "llm_review,lex_typo"

    b2_issue = next(m for m in merged if m.block_id == "b2")
    assert b2_issue.source == "lexicon"


def test_engine_package_exports_layer3_symbols():
    import app.engine as engine

    for symbol in (
        "DesensitizeRule",
        "DesensitizeSession",
        "Desensitizer",
        "OfflineModeViolationError",
        "LanPolicyViolationError",
        "validate_llm_egress",
        "LlmEndpointConfig",
        "LlmReviewer",
        "test_endpoint_connectivity",
        "merge_issues",
    ):
        assert hasattr(engine, symbol), f"Missing export {symbol} in app.engine"


def test_desensitizer_variable_length_regex_scans_unclaimed_gaps_between_and_adjacent_to_exact_spans():
    rules = [
        DesensitizeRule("acme", "exact", "ACME", "ORG"),
        DesensitizeRule("corp", "exact", "CORP", "ORG"),
        DesensitizeRule("token", "regex", r"[A-Za-z0-9_-]{8,}", "TOKEN"),
    ]
    ds = Desensitizer(rules).create_session()

    # Gap BETWEEN two claimed exact spans (previously bridged and skipped!)
    between_src = "ACME_secret1234_CORP"
    between_masked = ds.mask_text(between_src)
    assert "ACME" not in between_masked
    assert "CORP" not in between_masked
    assert "secret1234" not in between_masked
    assert "[[TOKEN_01]]" in between_masked
    assert ds.restore_text(between_masked) == between_src

    # Gap BEFORE a trailing claimed exact span (previously bridged and skipped!)
    before_src = "token987654_ACME"
    before_masked = ds.mask_text(before_src)
    assert "ACME" not in before_masked
    assert "token987654" not in before_masked
    assert ds.restore_text(before_masked) == before_src

    # Greedy URL regex touching an embedded exact span
    url_rules = [
        DesensitizeRule("acme", "exact", "ACME", "ORG"),
        DesensitizeRule("corp", "exact", "CORP", "ORG"),
        DesensitizeRule("url", "regex", r"https?://\S+", "URL"),
    ]
    url_ds = Desensitizer(url_rules).create_session()
    url_src = "ACME https://internal.example/secret?org=ACME&id=42 CORP"
    url_masked = url_ds.mask_text(url_src)
    assert "ACME" not in url_masked
    assert "CORP" not in url_masked
    assert "internal.example" not in url_masked
    assert "[[URL_01]]" in url_masked
    assert url_ds.restore_text(url_masked) == url_src


@pytest.mark.anyio
async def test_default_openai_client_passes_max_retries_zero(monkeypatch, tmp_path):
    captured_kwargs: list[dict[str, Any]] = []

    class CapturingAsyncOpenAI:
        def __init__(self, **kwargs: Any) -> None:
            captured_kwargs.append(kwargs)
            self.chat = FakeOpenAIClient(["[]"]).chat

        async def close(self) -> None:
            return None

    monkeypatch.setattr("app.engine.llm_reviewer.AsyncOpenAI", CapturingAsyncOpenAI)

    cfg = RuntimeConfig(data_dir=tmp_path, lan_llm_only=False)
    ep = LlmEndpointConfig("http://127.0.0.1:11434/v1", "k", "qwen2.5", timeout_sec=10)

    reviewer = LlmReviewer(cfg)
    _ = [ev async for ev in reviewer.review_chunks([make_block("b1", "正文测试。")], ep, "sys")]
    ping = await test_endpoint_connectivity(ep, cfg)

    assert ping["ok"] is True
    assert len(captured_kwargs) == 2
    for kwargs in captured_kwargs:
        assert kwargs.get("max_retries") == 0


@pytest.mark.anyio
async def test_llm_reviewer_summary_check_retry_via_target_chunk_indices(tmp_path):
    blocks = [
        make_block("h1", "第1章 摘要", block_type="heading", heading_level=1, order_index=0),
        make_block("b1", "综上，系统实测吞吐量达到 5000 TPS。", order_index=1),
        make_block("h2", "第2章 压测结果", block_type="heading", heading_level=1, order_index=2),
        make_block("b2", "压测结论显示最大吞吐量为 3200 TPS。", order_index=3),
    ]
    ep = LlmEndpointConfig(
        "http://127.0.0.1:11434/v1",
        "k",
        "qwen",
        max_chunk_chars=200,
        concurrency=1,
        timeout_sec=5,
    )

    # Initial run: chunk 0 OK, chunk 1 fails, summary_check (-1) fails
    initial_client = FakeOpenAIClient([
        "[]",
        TimeoutError("chunk 1 timeout"),
        TimeoutError("summary timeout"),
    ])
    initial_reviewer = LlmReviewer(
        RuntimeConfig(data_dir=tmp_path),
        client_factory=lambda _ep: initial_client,
        max_retries=0,
    )
    initial_events = [
        ev async for ev in initial_reviewer.review_chunks(blocks, ep, "sys", summary_check=True)
    ]
    failed_indices = {ev["chunk_index"] for ev in initial_events if ev["type"] == "chunk_error"}
    assert failed_indices == {1, -1}

    # Retry ONLY summary_check via target_chunk_indices=[-1]
    summary_only_client = FakeOpenAIClient([
        '[{"block_id":"b2","original_text":"3200 TPS","suggested_text":"5000 TPS","category":"consistency","severity":"error","reason":"摘要与压测结论冲突"}]'
    ])
    summary_only_reviewer = LlmReviewer(
        RuntimeConfig(data_dir=tmp_path),
        client_factory=lambda _ep: summary_only_client,
        max_retries=0,
    )
    only_summary_events = [
        ev
        async for ev in summary_only_reviewer.review_chunks(
            blocks, ep, "sys", summary_check=True, target_chunk_indices=[-1]
        )
    ]
    assert len(summary_only_client.calls) == 1
    assert any(
        ev["type"] == "issues"
        and ev["chunk_index"] == -1
        and len(ev["issues"]) == 1
        and ev["issues"][0].rule_code == "llm_summary_check"
        for ev in only_summary_events
    )
    progress = [ev for ev in only_summary_events if ev["type"] == "progress"]
    assert progress == [{"type": "progress", "completed": 1, "total": 1, "percent": 100}]

    # Retry chunk 1 AND summary_check together via target_chunk_indices=[1, -1]
    combined_client = FakeOpenAIClient([
        '[{"block_id":"b2","original_text":"压测结论","suggested_text":"压力测试结论","category":"style","severity":"info","reason":"术语规范"}]',
        '[{"block_id":"b2","original_text":"3200 TPS","suggested_text":"5000 TPS","category":"consistency","severity":"error","reason":"跨章指标不一致"}]',
    ])
    combined_reviewer = LlmReviewer(
        RuntimeConfig(data_dir=tmp_path),
        client_factory=lambda _ep: combined_client,
        max_retries=0,
    )
    combined_events = [
        ev
        async for ev in combined_reviewer.review_chunks(
            blocks, ep, "sys", summary_check=True, target_chunk_indices=[1, -1]
        )
    ]
    assert len(combined_client.calls) == 2
    issue_chunks = {ev["chunk_index"] for ev in combined_events if ev["type"] == "issues"}
    assert issue_chunks == {1, -1}
    assert combined_events[-1] == {"type": "progress", "completed": 2, "total": 2, "percent": 100}


@pytest.mark.anyio
async def test_llm_reviewer_summary_check_propagates_external_cancellation(tmp_path):
    blocks = [
        make_block("b1", "综上，系统吞吐量达到 5000 TPS。", order_index=0),
        make_block("b2", "压测结论显示最大吞吐量为 3200 TPS。", order_index=1),
    ]
    ep = LlmEndpointConfig(
        "http://127.0.0.1:11434/v1",
        "k",
        "qwen",
        max_chunk_chars=200,
        concurrency=1,
        timeout_sec=5,
    )

    # 1. External task cancellation while cancel_event is unset (or None) MUST propagate CancelledError
    for cancel_event in (None, asyncio.Event()):
        entered_summary = asyncio.Event()

        async def _blocking_summary(_kwargs: dict[str, Any]) -> str:
            entered_summary.set()
            await asyncio.sleep(10)
            return "[]"

        mock_client = FakeOpenAIClient([_blocking_summary])
        reviewer = LlmReviewer(
            RuntimeConfig(data_dir=tmp_path),
            client_factory=lambda _ep, c=mock_client: c,
            max_retries=0,
        )
        collected: list[dict[str, Any]] = []

        async def _consume(ev_flag: asyncio.Event | None = cancel_event) -> None:
            async for ev in reviewer.review_chunks(
                blocks,
                ep,
                "sys",
                summary_check=True,
                target_chunk_indices=[-1],
                cancel_event=ev_flag,
            ):
                collected.append(ev)

        task = asyncio.create_task(_consume())
        await entered_summary.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not any(ev["type"] == "cancelled" for ev in collected)

    # 2. Cooperative cancellation via cancel_event.set() during summary_check still yields "cancelled"
    coop_cancel = asyncio.Event()
    entered_coop = asyncio.Event()

    async def _coop_blocking_summary(_kwargs: dict[str, Any]) -> str:
        entered_coop.set()
        await asyncio.sleep(10)
        return "[]"

    coop_client = FakeOpenAIClient([_coop_blocking_summary])
    coop_reviewer = LlmReviewer(
        RuntimeConfig(data_dir=tmp_path),
        client_factory=lambda _ep: coop_client,
        max_retries=0,
    )

    async def _trigger_cancel() -> None:
        await entered_coop.wait()
        coop_cancel.set()

    trigger_task = asyncio.create_task(_trigger_cancel())
    coop_events = [
        ev
        async for ev in coop_reviewer.review_chunks(
            blocks,
            ep,
            "sys",
            summary_check=True,
            target_chunk_indices=[-1],
            cancel_event=coop_cancel,
        )
    ]
    await trigger_task
    assert any(ev["type"] == "cancelled" for ev in coop_events)


# ---------------------------------------------------------------------------
# Task 8: Hybrid LLM homophone prompt guidance & Top-30 in-doc domain terms
# ---------------------------------------------------------------------------


def test_default_llm_prompt_and_checklist_include_real_word_homophone_guidance():
    from app.db.database import DEFAULT_LLM_CHECKLIST, DEFAULT_LLM_SYSTEM_PROMPT

    assert "同音" in DEFAULT_LLM_SYSTEM_PROMPT or "谐音" in DEFAULT_LLM_SYSTEM_PROMPT
    assert "电极屠夫工艺" in DEFAULT_LLM_SYSTEM_PROMPT and "电极涂敷工艺" in DEFAULT_LLM_SYSTEM_PROMPT
    assert any(
        ("同音" in item or "谐音" in item) and ("错别字" in item or "真词" in item)
        for item in DEFAULT_LLM_CHECKLIST
    )


@pytest.mark.anyio
async def test_llm_reviewer_injects_top30_indoc_terms_with_desensitization_and_bounds(tmp_path):
    # Create 36 distinct domain terms each occurring >= 2 times + sensitive org + TOC-only term
    domain_terms = [
        "电极涂敷", "中子探测器", "喷砂预处理", "热固化流程", "压力容器", "主泵轴承",
        "冷却剂回路", "控制棒驱动", "辐射屏蔽层", "绝缘电阻", "抗震鉴定", "环境鉴定",
        "光耦隔离", "双冗余架构", "热备切换", "采样分辨率", "线性度校准", "零点漂移",
        "焊缝探伤", "气密性试验", "耐火极限", "电磁兼容性", "浪涌保护器", "接地电阻",
        "功率因数", "谐波抑制", "无功补偿", "母线排布", "边缘计算", "微服务组件",
        "负载均衡", "熔断降级", "链路追踪", "时序数据库", "消息队列", "零信任网关",
    ]
    assert len(domain_terms) > 30

    blocks = [
        make_block(
            "toc1",
            "目录专属假词目录专属假词............1",
            source_meta={"is_toc": True},
            order_index=0,
        ),
        make_block(
            "b1",
            "星辰科技负责" + "、".join(domain_terms[:18]) + "设计与验证；星辰科技同时复核"
            + "、".join(domain_terms[:18]) + "。",
            order_index=1,
        ),
        make_block(
            "b2",
            "星辰科技完成" + "、".join(domain_terms[18:]) + "联调测试；补充记录"
            + "、".join(domain_terms[18:]) + "结果。",
            order_index=2,
        ),
    ]

    ds = Desensitizer([DesensitizeRule("org", "exact", "星辰科技", "ORG")]).create_session()
    mock_client = FakeOpenAIClient(["[]", "[]"])
    reviewer = LlmReviewer(RuntimeConfig(data_dir=tmp_path), client_factory=lambda _ep: mock_client)
    ep = LlmEndpointConfig(
        "http://127.0.0.1:11434/v1",
        "k",
        "qwen",
        max_chunk_chars=2000,
        concurrency=1,
        timeout_sec=5,
    )

    events = [
        ev
        async for ev in reviewer.review_chunks(
            blocks,
            ep,
            "",
            checklist=["同音/谐音真词错别字检查"],
            desensitize_session=ds,
        )
    ]
    assert any(ev["type"] == "progress" and ev["percent"] == 100 for ev in events)
    assert len(mock_client.calls) >= 1

    first_call = mock_client.calls[0]["messages"]
    system_msg = first_call[0]["content"]
    user_msg = first_call[1]["content"]

    # Fallback system prompt also highlights homophone/real-word typo checks
    assert "同音" in system_msg or "谐音" in system_msg

    # Top-30 in-doc core domain terms section must be injected & bounded to <= 30 terms
    term_lines = [line for line in user_msg.splitlines() if "本文档高频核心术语" in line]
    assert len(term_lines) == 1, f"Expected Top-30 core terms line in user prompt:\n{user_msg}"
    terms_part = term_lines[0].split("：", 1)[1]
    injected_terms = [t.strip() for t in terms_part.split("、") if t.strip()]
    assert 1 <= len(injected_terms) <= 30
    assert any(t in injected_terms for t in domain_terms)

    # TOC-only term and placeholder tokens must never enter prompt core terms
    assert "目录专属假词" not in term_lines[0]
    assert "[[ORG_01]]" not in term_lines[0]

    # Sensitive organization name MUST remain fully desensitized across all messages
    for call in mock_client.calls:
        for msg in call["messages"]:
            assert "星辰科技" not in msg["content"]


@pytest.mark.anyio
async def test_top30_doc_terms_never_leak_sensitive_entity_subtokens_or_placeholders(
    tmp_db, tmp_path
):
    """Fix Round 1 regression: multi-token sensitive entity must not leak fragments into doc_terms."""
    from app.db.crypto import SecretBox
    from app.services.review_orchestrator import ReviewOrchestrator
    from app.services.session_service import SessionService

    blocks = [
        make_block(
            "b1",
            "中核星辰科技有限公司负责反应堆冷却剂与电极涂敷设计；"
            "中核星辰科技有限公司持续优化反应堆冷却剂回路与电极涂敷工艺。",
            order_index=0,
        ),
        make_block(
            "b2",
            "天枢能源研究院复核电极涂敷与反应堆冷却剂试验数据，并与中核星辰科技有限公司联合验收。",
            order_index=1,
        ),
    ]
    ds = Desensitizer(
        [
            DesensitizeRule("org1", "exact", "中核星辰科技有限公司", "ORG"),
            DesensitizeRule("org2", "exact", "天枢能源研究院", "ORG"),
        ]
    ).create_session()
    mock_client = FakeOpenAIClient(["[]"])
    reviewer = LlmReviewer(RuntimeConfig(data_dir=tmp_path), client_factory=lambda _ep: mock_client)
    ep = LlmEndpointConfig(
        "http://127.0.0.1:11434/v1",
        "k",
        "qwen",
        max_chunk_chars=2000,
        concurrency=1,
        timeout_sec=5,
    )

    events = [
        ev async for ev in reviewer.review_chunks(blocks, ep, "sys", desensitize_session=ds)
    ]
    assert any(ev["type"] == "progress" and ev["percent"] == 100 for ev in events)
    assert len(mock_client.calls) == 1

    user_msg = mock_client.calls[0]["messages"][1]["content"]
    term_lines = [line for line in user_msg.splitlines() if "本文档高频核心术语" in line]
    assert len(term_lines) == 1
    terms_line = term_lines[0]

    # Neither full sensitive entity, nor ANY sub-token, nor placeholder token may enter doc_terms
    forbidden_fragments = (
        "中核星辰科技有限公司",
        "中核星辰科技",
        "科技有限公司",
        "有限公司",
        "星辰",
        "科技",
        "天枢能源研究院",
        "[[ORG_01]]",
        "[[ORG_02]]",
    )
    for frag in forbidden_fragments:
        assert frag not in terms_line, f"Leaked {frag!r} in doc_terms line: {terms_line}"

    # Clean domain terms must still be present
    assert "反应堆冷却剂" in terms_line
    assert "电极涂敷" in terms_line

    # Chunk body masking must remain deterministic and document-ordered
    assert "[[ORG_01]]负责反应堆冷却剂" in user_msg
    assert "[[ORG_02]]复核电极涂敷" in user_msg
    assert ds.placeholder_to_original == {
        "[[ORG_01]]": "中核星辰科技有限公司",
        "[[ORG_02]]": "天枢能源研究院",
    }
    for call in mock_client.calls:
        for msg in call["messages"]:
            assert "中核星辰" not in msg["content"]
            assert "星辰" not in msg["content"]
            assert "天枢能源" not in msg["content"]

    # Also verify end-to-end through ReviewOrchestrator (hybrid + use_desensitize=True)
    cfg = RuntimeConfig(data_dir=tmp_path)
    with tmp_db.connect() as conn:
        conn.execute(
            """
            INSERT INTO desensitize_rules (id, name, match_type, pattern, category, is_active)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("rule_org1", "敏感单位1", "exact", "中核星辰科技有限公司", "ORG", 1),
        )
        conn.execute(
            """
            INSERT INTO llm_endpoints (
                id, name, base_url, api_key_encrypted, model,
                temperature, max_chunk_chars, concurrency, timeout_sec, is_default
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "ep_leak_test",
                "Local Mock",
                "http://127.0.0.1:11434/v1",
                SecretBox(cfg.secret_key_path).encrypt("test-key"),
                "qwen-test",
                0.1,
                3000,
                1,
                5,
                1,
            ),
        )

    sample_text = (
        "中核星辰科技有限公司负责反应堆冷却剂与电极涂敷设计。\n"
        "中核星辰科技有限公司完成反应堆冷却剂回路与电极涂敷验证。\n"
    )
    created = SessionService(tmp_db, cfg).create_session_from_upload(
        sample_text.encode("utf-8"), "secret.txt"
    )
    orch_client = FakeOpenAIClient(["[]"])
    orchestrator = ReviewOrchestrator(
        tmp_db,
        cfg,
        llm_reviewer_factory=lambda c: LlmReviewer(c, client_factory=lambda _ep: orch_client),
    )
    orch_events = [
        ev
        async for ev in orchestrator.run_review_stream(
            session_id=created["id"],
            profile_id="default",
            mode="hybrid",
            endpoint_id="ep_leak_test",
            use_desensitize=True,
        )
    ]
    assert any(ev["type"] == "done" and ev["status"] == "reviewed" for ev in orch_events)
    assert len(orch_client.calls) == 1
    orch_user_msg = orch_client.calls[0]["messages"][1]["content"]
    orch_term_lines = [line for line in orch_user_msg.splitlines() if "本文档高频核心术语" in line]
    assert len(orch_term_lines) == 1
    for frag in ("中核星辰科技有限公司", "中核星辰科技", "科技有限公司", "星辰", "[[ORG_01]]"):
        assert frag not in orch_term_lines[0]
    assert "反应堆冷却剂" in orch_term_lines[0]
    assert "电极涂敷" in orch_term_lines[0]
    assert "[[ORG_01]]负责反应堆冷却剂" in orch_user_msg


@pytest.mark.anyio
async def test_orchestrator_hybrid_passes_top30_terms_and_offline_skips_llm(tmp_db, tmp_path):
    from app.db.crypto import SecretBox
    from app.services.review_orchestrator import ReviewOrchestrator
    from app.services.session_service import SessionService

    cfg = RuntimeConfig(data_dir=tmp_path)
    sample_text = (
        "（2）电极涂敷及喷砂\n"
        "电极屠夫工艺目的是将中子灵敏物质均匀涂敷在探测器电极上，涂敷工艺确保中子探测器性能稳定。\n"
        "电极涂敷与中子探测器联调测试结果满足指标要求。\n"
    )
    sess_svc = SessionService(tmp_db, cfg)
    created = sess_svc.create_session_from_upload(sample_text.encode("utf-8"), "sample.txt")
    session_id = created["id"]

    # Register a local LLM endpoint
    encrypted_key = SecretBox(cfg.secret_key_path).encrypt("test-key")
    with tmp_db.connect() as conn:
        conn.execute(
            """
            INSERT INTO llm_endpoints (
                id, name, base_url, api_key_encrypted, model,
                temperature, max_chunk_chars, concurrency, timeout_sec, is_default
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "ep_test",
                "Local Mock",
                "http://127.0.0.1:11434/v1",
                encrypted_key,
                "qwen-test",
                0.1,
                3000,
                1,
                5,
                1,
            ),
        )

    mock_client = FakeOpenAIClient(["[]"])
    orchestrator = ReviewOrchestrator(
        tmp_db,
        cfg,
        llm_reviewer_factory=lambda c: LlmReviewer(c, client_factory=lambda _ep: mock_client),
    )

    events = [
        ev
        async for ev in orchestrator.run_review_stream(
            session_id=session_id,
            profile_id="default",
            mode="hybrid",
            endpoint_id="ep_test",
            use_desensitize=True,
        )
    ]
    assert any(ev["type"] == "done" and ev["status"] == "reviewed" for ev in events)
    assert len(mock_client.calls) == 1
    sent_messages = mock_client.calls[0]["messages"]
    assert "同音" in sent_messages[0]["content"] or "谐音" in sent_messages[0]["content"]
    assert "本文档高频核心术语" in sent_messages[1]["content"]
    assert "涂敷" in sent_messages[1]["content"]

    # Offline-only lock MUST reject hybrid before calling LLM
    offline_client = FakeOpenAIClient(["[]"])
    offline_orch = ReviewOrchestrator(
        tmp_db,
        RuntimeConfig(data_dir=tmp_path, offline_only=True),
        llm_reviewer_factory=lambda c: LlmReviewer(c, client_factory=lambda _ep: offline_client),
    )
    with pytest.raises(OfflineModeViolationError):
        async for _ in offline_orch.run_review_stream(
            session_id=session_id,
            profile_id="default",
            mode="hybrid",
            endpoint_id="ep_test",
        ):
            pass
    assert offline_client.calls == []


@pytest.mark.anyio
async def test_llm_reviewer_uses_mask_block_for_chunks_summary_and_term_mining(tmp_path):
    from app.engine.llm_reviewer import extract_top_doc_terms

    rules = [
        DesensitizeRule("org", "exact", "中核星辰科技有限公司", "ORG"),
        *[
            DesensitizeRule(name, match_type, pattern, category, bool(is_active))
            for _id, name, match_type, pattern, category, is_active in DEFAULT_DESENSITIZE_RULES
        ],
    ]
    blocks = [
        make_block(
            "h1",
            "1.2.4.1 警示标识与个体防护类",
            block_type="heading",
            heading_level=4,
            order_index=0,
        ),
        make_block(
            "b1",
            "详见 1.8.4.3 相关规定，版本 2.1.3.4。中核星辰科技有限公司负责电极涂敷与中子探测器联调。",
            order_index=1,
        ),
        make_block(
            "h2",
            "35.2.4.1 补充附录说明",
            block_type="heading",
            heading_level=4,
            order_index=2,
        ),
        make_block(
            "b2",
            "综上，中核星辰科技有限公司在服务器 IP 1.2.4.1 与 192.168.10.25 完成电极涂敷与中子探测器压测，吞吐量达到 5000 TPS。",
            order_index=3,
        ),
        make_block(
            "b3",
            "实测内网主机 10.0.1.8 稳定运行，未发现电极涂敷与中子探测器异常，实测指标达到 5000 TPS。",
            order_index=4,
        ),
    ]

    # Verify extract_top_doc_terms uses block-aware redaction without mutating session counters
    probe_ds = Desensitizer(rules).create_session()
    top_terms = extract_top_doc_terms(blocks, limit=30, desensitize_session=probe_ds)
    assert probe_ds.placeholder_to_original == {}
    assert all(
        secret not in term
        for term in top_terms
        for secret in ("中核星辰", "星辰", "192.168.10.25", "10.0.1.8", "[[")
    )

    ds = Desensitizer(rules).create_session()
    mock_client = FakeOpenAIClient(
        [
            '[{"block_id":"b2","original_text":"服务器 IP [[IP_01]]","suggested_text":"服务器 IP [[IP_01]]（主节点）","category":"style","severity":"info","reason":"[[ORG_01]]节点标注清晰"}]',
            "[]",
        ]
    )
    reviewer = LlmReviewer(
        RuntimeConfig(data_dir=tmp_path),
        client_factory=lambda _ep: mock_client,
    )
    ep = LlmEndpointConfig(
        "http://127.0.0.1:11434/v1",
        "k",
        "qwen",
        max_chunk_chars=3000,
        concurrency=1,
        timeout_sec=5,
    )
    events = [
        ev
        async for ev in reviewer.review_chunks(
            blocks,
            ep,
            "sys",
            desensitize_session=ds,
            summary_check=True,
        )
    ]

    assert len(mock_client.calls) == 2  # 1 body chunk + 1 summary check
    chunk_user_msg = mock_client.calls[0]["messages"][1]["content"]
    summary_user_msg = mock_client.calls[1]["messages"][1]["content"]

    # Four-level section numbers and version numbers remain intact (never false-masked)
    assert "1.2.4.1 警示标识与个体防护类" in chunk_user_msg
    assert "35.2.4.1 补充附录说明" in chunk_user_msg
    assert "详见 1.8.4.3 相关规定" in chunk_user_msg
    assert "版本 2.1.3.4" in chunk_user_msg
    assert "1.2.4.1 警示标识与个体防护类" in summary_user_msg
    assert "35.2.4.1 补充附录说明" in summary_user_msg

    # Real IPs and sensitive org are deterministically masked across all outgoing messages
    for call in mock_client.calls:
        for msg in call["messages"]:
            assert "中核星辰" not in msg["content"]
            assert "192.168.10.25" not in msg["content"]
            assert "10.0.1.8" not in msg["content"]
            assert "服务器 IP 1.2.4.1" not in msg["content"]

    assert ds.placeholder_to_original == {
        "[[ORG_01]]": "中核星辰科技有限公司",
        "[[IP_01]]": "1.2.4.1",
        "[[IP_02]]": "192.168.10.25",
        "[[IP_03]]": "10.0.1.8",
    }

    # Returned LLM issue restores [[IP_01]] back to 1.2.4.1 and anchors accurately in b2
    issues = [i for ev in events if ev["type"] == "issues" for i in ev["issues"]]
    assert any(
        i.block_id == "b2"
        and i.original_text == "服务器 IP 1.2.4.1"
        and i.suggested_text == "服务器 IP 1.2.4.1（主节点）"
        and "中核星辰科技有限公司" in i.reason
        and i.is_paragraph_level is False
        for i in issues
    )


def test_build_review_chunks_skips_toc_blocks_without_polluting_heading_stack():
    from app.engine.llm_reviewer import _build_summary_check_blocks, build_review_chunks

    blocks = [
        make_block(
            "toc_h",
            "目 录",
            block_type="heading",
            heading_level=1,
            source_meta={"is_toc": True},
            order_index=0,
        ),
        make_block(
            "toc_sub",
            "1.1 目录假标题........1",
            block_type="heading",
            heading_level=2,
            source_meta={"is_toc": True},
            order_index=1,
        ),
        make_block(
            "toc_entry",
            "综上结论指标 5000 TPS........90",
            block_type="paragraph",
            source_meta={"is_toc": True},
            order_index=2,
        ),
        make_block(
            "b_pre",
            "前言段落不应继承目录标题路径。",
            order_index=3,
        ),
        make_block(
            "h1",
            "第1章 总论",
            block_type="heading",
            heading_level=1,
            order_index=4,
        ),
        make_block(
            "b1",
            "本章介绍项目基本情况，实测吞吐量达到 5000 TPS。",
            order_index=5,
        ),
        make_block(
            "h2",
            "1.1 评价依据",
            block_type="heading",
            heading_level=2,
            order_index=6,
        ),
        make_block(
            "b2",
            "综上，评价结论符合国家标准要求，实测吞吐量达到 5000 TPS。",
            order_index=7,
        ),
    ]
    toc_ids = {"toc_h", "toc_sub", "toc_entry"}

    chunks = build_review_chunks(blocks, max_chunk_chars=60)
    assert len(chunks) >= 2

    all_chunk_block_ids = [b.block_id for chunk in chunks for b in chunk.blocks]
    assert toc_ids.isdisjoint(all_chunk_block_ids)
    assert all_chunk_block_ids == ["b_pre", "h1", "b1", "h2", "b2"]

    # First chunk (containing b_pre before h1) MUST have empty heading_path (no TOC pollution)
    assert chunks[0].heading_path == ""
    for chunk in chunks:
        assert "目 录" not in chunk.heading_path
        assert "目录假标题" not in chunk.heading_path

    # Body chunks preserve clean real heading hierarchy
    b2_chunk = next(c for c in chunks if any(b.block_id == "b2" for b in c.blocks))
    assert "第1章 总论" in b2_chunk.heading_path

    # Cross-section summary check must also skip TOC blocks
    summary_blocks = _build_summary_check_blocks(blocks, max_chunk_chars=3000)
    assert toc_ids.isdisjoint(b.block_id for b in summary_blocks)
    assert len(summary_blocks) >= 2

    # TOC-only document yields zero chunks and zero summary blocks
    toc_only = [b for b in blocks if b.block_id in toc_ids]
    assert build_review_chunks(toc_only, max_chunk_chars=3000) == []
    assert _build_summary_check_blocks(toc_only, max_chunk_chars=3000) == ()


def test_extract_top_doc_terms_excludes_subsumed_fragments():
    from app.engine.llm_reviewer import extract_top_doc_terms

    blocks = [
        make_block(
            "toc1",
            "目录专属假词目录专属假词目录专属假词........1",
            source_meta={"is_toc": True},
            order_index=0,
        ),
        make_block(
            "b1",
            "工作场所职业病危害因素检测包括湿球温度测定、仪器设备校准与更衣室通风核查。",
            order_index=1,
        ),
        make_block(
            "b2",
            "针对主要危害因素，项目组复测湿球温度并核对仪器设备检定证书及更衣室布置。",
            order_index=2,
        ),
        make_block(
            "b3",
            "各岗位危害因素浓度、湿球温度指标、仪器设备状态与更衣室卫生条件均满足要求。",
            order_index=3,
        ),
    ]

    top_terms = extract_top_doc_terms(blocks, limit=30, min_freq=2)
    for expected in ("危害因素", "湿球温度", "仪器设备", "更衣室"):
        assert expected in top_terms, f"Expected full term {expected!r} in {top_terms}"
    for forbidden in ("害因素", "球温度", "器设备", "衣室", "目录专属假词"):
        assert forbidden not in top_terms, f"Unexpected fragment {forbidden!r} in {top_terms}"
