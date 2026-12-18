from __future__ import annotations

import asyncio
import inspect
import ipaddress
import json
import math
import re
import socket
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from openai import AsyncOpenAI

from app.config import RuntimeConfig
from app.corpus.miner import _extract_alnum_terms
from app.engine.desensitizer import _PLACEHOLDER_TOKEN_RE, DesensitizeSession
from app.engine.lexicon_checker import extract_indoc_high_freq_terms
from app.models.schemas import DocumentBlock, DraftIssue

# Explicit allowlist for --lan-llm-only:
# loopback, RFC1918 private IPv4, IPv6 loopback, and IPv6 ULA (plus IPv4-mapped IPv6 of those IPv4 ranges).
# Public IPs, link-local / cloud metadata (169.254.0.0/16, fe80::/10), unspecified (0.0.0.0, ::),
# multicast, CGNAT, and broadcast are all explicitly excluded.
_ALLOWED_IPV4_NETWORKS: tuple[ipaddress.IPv4Network, ...] = (
    ipaddress.IPv4Network("127.0.0.0/8"),
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
)
_ALLOWED_IPV6_NETWORKS: tuple[ipaddress.IPv6Network, ...] = (
    ipaddress.IPv6Network("::1/128"),
    ipaddress.IPv6Network("fc00::/7"),
)

_VALID_SEVERITIES: frozenset[str] = frozenset({"error", "warning", "info"})
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_SUMMARY_SIGNAL_RE = re.compile(
    r"(?:\d+(?:\.\d+)?\s*(?:%|‰|ms|s|us|μs|ns|KB|MB|GB|TB|B/s|Mbps|Gbps|TPS|QPS|RPS|"
    r"Hz|kHz|MHz|GHz|W|kW|MW|V|mV|A|mA|℃|°C|万|亿|倍|次|个|台|项|条|人|天|小时|分钟)"
    r"|综上|结论|总结|摘要|实测|指标|达到|共计|合计|平均|最大|最小|提升|降低|同比|环比)",
    re.IGNORECASE,
)
_MAX_HINTS_PER_CHUNK = 20
_MAX_DOC_TERMS = 30
_MAX_DOC_TERMS_CHARS = 600
_SUMMARY_CHUNK_INDEX = -1


class OfflineModeViolationError(PermissionError):
    """Raised when any LLM network call is attempted while ``offline_only=True``."""


class LanPolicyViolationError(PermissionError):
    """Raised when an LLM endpoint violates the ``lan_llm_only=True`` egress policy."""


@dataclass
class LlmEndpointConfig:
    """Configuration for an OpenAI v1 compatible LLM endpoint."""

    base_url: str
    api_key: str
    model: str
    temperature: float = 0.1
    max_chunk_chars: int = 3000
    concurrency: int = 2
    timeout_sec: int = 60

    def __post_init__(self) -> None:
        if self.max_chunk_chars <= 0:
            raise ValueError("max_chunk_chars must be a positive integer")
        if self.concurrency <= 0:
            raise ValueError("concurrency must be a positive integer")
        if self.timeout_sec <= 0:
            raise ValueError("timeout_sec must be a positive integer")


@dataclass(frozen=True)
class ReviewChunk:
    """A chapter/size-bounded slice of blocks submitted to the LLM in one request."""

    chunk_index: int
    blocks: tuple[DocumentBlock, ...]
    heading_path: str
    char_count: int


def _parse_ip_address(raw_ip: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    cleaned = raw_ip.strip()
    if not cleaned:
        return None
    # Strip IPv6 zone identifier (e.g. fe80::1%eth0) before network checks.
    if ":" in cleaned and "%" in cleaned:
        cleaned = cleaned.split("%", 1)[0]
    try:
        return ipaddress.ip_address(cleaned)
    except ValueError:
        return None


def _is_allowed_lan_ip(raw_ip: str) -> bool:
    addr = _parse_ip_address(raw_ip)
    if addr is None:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if isinstance(addr, ipaddress.IPv4Address):
        return any(addr in net for net in _ALLOWED_IPV4_NETWORKS)
    if isinstance(addr, ipaddress.IPv6Address):
        return any(addr in net for net in _ALLOWED_IPV6_NETWORKS)
    return False


def validate_llm_egress(base_url: str, config: RuntimeConfig) -> None:
    """Enforce two-tier offline/LAN egress guards before any LLM network activity.

    1. ``config.offline_only == True``: unconditionally raises
       :class:`OfflineModeViolationError` before any URL/DNS/HTTP operation.
    2. ``config.lan_llm_only == True``: validates URL scheme/host and ensures
       the literal IP or every IP returned by ``socket.getaddrinfo`` belongs to
       loopback, RFC1918 private IPv4, IPv6 ULA, or IPv4-mapped forms thereof.
    """
    if config.offline_only:
        raise OfflineModeViolationError(
            "Offline-only mode (--offline-only) forbids all external and local LLM network calls."
        )

    raw_url = (base_url or "").strip()
    err_cls: type[Exception] = LanPolicyViolationError if config.lan_llm_only else ValueError

    if not raw_url or "\\" in raw_url or any(ch.isspace() or ord(ch) < 32 for ch in raw_url):
        raise err_cls(f"Invalid LLM base_url: {base_url!r}")

    parsed = urlsplit(raw_url)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise err_cls(f"Unsupported LLM URL scheme {parsed.scheme!r}; only http/https are allowed.")

    hostname = parsed.hostname
    if not hostname:
        raise err_cls(f"LLM base_url is missing a valid hostname: {base_url!r}")

    try:
        port = parsed.port
    except ValueError as exc:
        raise err_cls(f"LLM base_url has an invalid port: {base_url!r}") from exc

    if not config.lan_llm_only:
        return

    # Direct IP literal check (no DNS needed).
    if _parse_ip_address(hostname) is not None:
        if not _is_allowed_lan_ip(hostname):
            raise LanPolicyViolationError(
                f"LLM endpoint IP {hostname!r} is forbidden under --lan-llm-only policy."
            )
        return

    # Resolve hostname via socket.getaddrinfo and verify EVERY returned address.
    effective_port = port if port is not None else (443 if scheme == "https" else 80)
    try:
        addr_infos = socket.getaddrinfo(hostname, effective_port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise LanPolicyViolationError(
            f"DNS resolution failed for LLM host {hostname!r} under --lan-llm-only policy: {exc}"
        ) from exc

    if not addr_infos:
        raise LanPolicyViolationError(
            f"DNS resolution returned no addresses for LLM host {hostname!r} under --lan-llm-only policy."
        )

    for info in addr_infos:
        sockaddr = info[4] if len(info) > 4 else ()
        resolved_ip = str(sockaddr[0]) if sockaddr else ""
        if not _is_allowed_lan_ip(resolved_ip):
            raise LanPolicyViolationError(
                f"LLM host {hostname!r} resolved to disallowed IP {resolved_ip!r} "
                f"under --lan-llm-only policy."
            )


@asynccontextmanager
async def _managed_openai_client(
    endpoint: LlmEndpointConfig,
    config: RuntimeConfig,
    client_factory: Callable[[LlmEndpointConfig], Any] | None = None,
) -> AsyncIterator[Any]:
    """Yield an OpenAI-compatible async client and always close self-created resources."""
    if client_factory is not None:
        yield client_factory(endpoint)
        return

    http_client: httpx.AsyncClient | None = None
    client: Any = None
    try:
        client_kwargs: dict[str, Any] = {
            "base_url": endpoint.base_url,
            "api_key": endpoint.api_key or "EMPTY",
            "timeout": float(endpoint.timeout_sec),
            "max_retries": 0,
        }
        if config.lan_llm_only:
            # Disable cross-host HTTP redirects and environment proxies to prevent LAN bypass.
            http_client = httpx.AsyncClient(
                follow_redirects=False,
                trust_env=False,
                timeout=float(endpoint.timeout_sec),
            )
            client_kwargs["http_client"] = http_client

        client = AsyncOpenAI(**client_kwargs)
        yield client
    finally:
        if client is not None:
            close_fn = getattr(client, "close", None)
            if callable(close_fn):
                result = close_fn()
                if inspect.isawaitable(result):
                    await result
        if http_client is not None and not http_client.is_closed:
            await http_client.aclose()


def _extract_response_content(response: Any) -> str:
    choices = getattr(response, "choices", None)
    if not choices:
        return ""
    message = getattr(choices[0], "message", None)
    if message is None:
        return ""
    content = getattr(message, "content", "")
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
            else:
                text_attr = getattr(item, "text", None)
                if isinstance(text_attr, str):
                    parts.append(text_attr)
        return "".join(parts)
    return str(content)


async def test_endpoint_connectivity(
    endpoint: LlmEndpointConfig,
    config: RuntimeConfig,
    client_factory: Callable[[LlmEndpointConfig], Any] | None = None,
) -> dict[str, Any]:
    """Verify an LLM endpoint's policy compliance and basic OpenAI v1 chat reachability."""
    validate_llm_egress(endpoint.base_url, config)

    started = time.perf_counter()
    try:
        async with _managed_openai_client(endpoint, config, client_factory=client_factory) as client:
            response = await asyncio.wait_for(
                client.chat.completions.create(
                    model=endpoint.model,
                    messages=[{"role": "user", "content": "ping"}],
                    temperature=0.0,
                    max_tokens=8,
                ),
                timeout=float(endpoint.timeout_sec),
            )
        latency_ms = round((time.perf_counter() - started) * 1000.0, 1)
        preview = _extract_response_content(response).strip()[:120]
        return {
            "ok": True,
            "model": endpoint.model,
            "base_url": endpoint.base_url,
            "latency_ms": latency_ms,
            "reply_preview": preview,
            "error": None,
        }
    except (OfflineModeViolationError, LanPolicyViolationError):
        raise
    except Exception as exc:
        latency_ms = round((time.perf_counter() - started) * 1000.0, 1)
        return {
            "ok": False,
            "model": endpoint.model,
            "base_url": endpoint.base_url,
            "latency_ms": latency_ms,
            "reply_preview": "",
            "error": str(exc),
        }


# Prevent pytest from collecting this helper when imported in test modules.
test_endpoint_connectivity.__test__ = False  # type: ignore[attr-defined]


def build_review_chunks(blocks: list[DocumentBlock], max_chunk_chars: int) -> list[ReviewChunk]:
    """Pack ``blocks`` into deterministic chapter-aware chunks within ``max_chunk_chars``."""
    limit = max(1, int(max_chunk_chars))
    chunks: list[ReviewChunk] = []
    heading_stack: list[tuple[int, str]] = []
    current_blocks: list[DocumentBlock] = []
    current_chars = 0
    current_heading_path = ""

    def _flush() -> None:
        nonlocal current_blocks, current_chars, current_heading_path
        if not current_blocks:
            return
        chunks.append(
            ReviewChunk(
                chunk_index=len(chunks),
                blocks=tuple(current_blocks),
                heading_path=current_heading_path,
                char_count=current_chars,
            )
        )
        current_blocks = []
        current_chars = 0
        current_heading_path = ""

    for block in blocks:
        if bool((block.source_meta or {}).get("is_toc")):
            continue
        text = block.text or ""
        stripped = text.strip()
        is_heading = block.block_type == "heading"

        if is_heading and stripped:
            level = block.heading_level if block.heading_level and block.heading_level > 0 else 1
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            heading_stack.append((level, stripped))

        if not stripped:
            continue

        active_heading_path = " > ".join(title for _, title in heading_stack)
        block_len = len(text)

        if current_blocks:
            is_chapter_heading = is_heading and (
                block.heading_level is None or block.heading_level <= 1
            )
            is_sub_heading_soft_split = (
                is_heading
                and block.heading_level == 2
                and current_chars >= int(limit * 0.6)
            )
            exceeds_limit = current_chars + block_len > limit
            if is_chapter_heading or is_sub_heading_soft_split or exceeds_limit:
                _flush()

        if not current_blocks:
            current_heading_path = active_heading_path

        current_blocks.append(block)
        current_chars += block_len

    _flush()
    return chunks


def _select_relevant_confusion_hints(
    chunk_raw_text: str,
    confusion_hints: list[Any] | None,
) -> list[str]:
    if not confusion_hints:
        return []
    selected: list[str] = []
    for hint in confusion_hints:
        if len(selected) >= _MAX_HINTS_PER_CHUNK:
            break
        if isinstance(hint, str):
            cleaned = hint.strip()
            if cleaned:
                selected.append(cleaned)
        elif isinstance(hint, dict):
            wrong = str(hint.get("wrong_text", "") or "").strip()
            canonical = str(hint.get("canonical_text", "") or "").strip()
            explanation = str(hint.get("explanation", "") or "").strip()
            keywords = hint.get("context_keywords") or []
            if isinstance(keywords, str):
                keywords = [keywords]
            probe_terms = [t for t in [wrong, canonical, *(str(k).strip() for k in keywords)] if t]
            if probe_terms and not any(term in chunk_raw_text for term in probe_terms):
                continue
            if wrong and canonical:
                desc = f"易混项：{wrong} -> {canonical}"
                if explanation:
                    desc = f"{desc}（{explanation}）"
                selected.append(desc)
            elif explanation:
                selected.append(explanation)
        elif isinstance(hint, (tuple, list)) and len(hint) >= 2:
            wrong = str(hint[0] or "").strip()
            canonical = str(hint[1] or "").strip()
            explanation = str(hint[2] or "").strip() if len(hint) >= 3 else ""
            if (wrong and wrong in chunk_raw_text) or (canonical and canonical in chunk_raw_text):
                desc = f"易混项：{wrong} -> {canonical}"
                if explanation:
                    desc = f"{desc}（{explanation}）"
                selected.append(desc)
    return selected


def _unwrap_parsed_issue_list(parsed: Any) -> list[dict[str, Any]] | None:
    if isinstance(parsed, list):
        if not parsed:
            return []
        dicts = [item for item in parsed if isinstance(item, dict)]
        return dicts if dicts else None
    if isinstance(parsed, dict):
        for key in ("issues", "items", "results", "data"):
            val = parsed.get(key)
            if isinstance(val, list):
                if not val:
                    return []
                dicts = [item for item in val if isinstance(item, dict)]
                return dicts if dicts else None
    return None


def _parse_llm_issues_json(raw_text: str) -> list[dict[str, Any]]:
    text = (raw_text or "").strip()
    if not text:
        return []

    # 1. Direct JSON parse.
    try:
        unwrapped = _unwrap_parsed_issue_list(json.loads(text))
        if unwrapped is not None:
            return unwrapped
    except json.JSONDecodeError:
        pass

    # 2. Markdown fenced code blocks (```json ... ``` or ``` ... ```).
    for match in _CODE_FENCE_RE.finditer(text):
        candidate = match.group(1).strip()
        if not candidate:
            continue
        try:
            unwrapped = _unwrap_parsed_issue_list(json.loads(candidate))
            if unwrapped is not None:
                return unwrapped
        except json.JSONDecodeError:
            continue

    # 3. Fallback: scan for first valid JSON array/object embedded in prose.
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(text):
        if ch not in "[{":
            continue
        try:
            parsed, _end = decoder.raw_decode(text, idx)
        except json.JSONDecodeError:
            continue
        unwrapped = _unwrap_parsed_issue_list(parsed)
        if unwrapped is not None:
            return unwrapped

    raise ValueError("LLM response did not contain a valid JSON issue array")


def _find_anchor_offset(block: DocumentBlock, needle: str) -> int:
    """Locate ``needle`` in ``block.text``, preferring spans outside protected_spans."""
    if not needle:
        return -1
    first_idx = block.text.find(needle)
    if first_idx == -1 or not block.protected_spans:
        return first_idx

    needle_len = len(needle)
    pos = first_idx
    while pos != -1:
        end = pos + needle_len
        overlaps_protected = any(
            ps.start < end and pos < ps.end for ps in block.protected_spans
        )
        if not overlaps_protected:
            return pos
        pos = block.text.find(needle, pos + 1)

    return first_idx


def _parse_and_verify_issues(
    raw_content: str,
    chunk_blocks: tuple[DocumentBlock, ...],
    desensitize_session: DesensitizeSession | None,
    *,
    rule_code: str = "llm_review",
) -> list[DraftIssue]:
    items = _parse_llm_issues_json(raw_content)
    block_map = {block.block_id: block for block in chunk_blocks}
    issues: list[DraftIssue] = []

    def _restore(value: str) -> str:
        if desensitize_session is None or not value:
            return value
        return desensitize_session.restore_text(value)

    for item in items:
        block_id = str(item.get("block_id", "") or "").strip()
        block = block_map.get(block_id)
        if block is None:
            if not block_id and len(chunk_blocks) == 1:
                block = chunk_blocks[0]
            else:
                continue

        original_text = _restore(str(item.get("original_text", "") or ""))
        suggested_text = _restore(str(item.get("suggested_text", "") or ""))
        reason = _restore(str(item.get("reason", "") or "")).strip()
        category = str(item.get("category", "general") or "general").strip() or "general"

        raw_severity = str(item.get("severity", "warning") or "warning").strip().lower()
        severity: Literal["error", "warning", "info"] = (
            raw_severity if raw_severity in _VALID_SEVERITIES else "warning"  # type: ignore[assignment]
        )

        raw_conf = item.get("confidence", 0.78)
        try:
            confidence = float(raw_conf)
            if not math.isfinite(confidence):
                confidence = 0.78
        except (TypeError, ValueError):
            confidence = 0.78
        confidence = max(0.1, min(0.95, confidence))

        anchor_idx = _find_anchor_offset(block, original_text)
        if anchor_idx >= 0 and original_text:
            final_suggested = "" if suggested_text == original_text else suggested_text
            issues.append(
                DraftIssue(
                    block_id=block.block_id,
                    start_offset=anchor_idx,
                    end_offset=anchor_idx + len(original_text),
                    original_text=original_text,
                    suggested_text=final_suggested,
                    category=category,
                    severity=severity,
                    source="llm",
                    reason=reason,
                    is_paragraph_level=False,
                    confidence=confidence,
                    rule_code=rule_code,
                )
            )
        else:
            # Degrade hallucinated or unanchored snippet safely to paragraph-level advisory.
            issues.append(
                DraftIssue(
                    block_id=block.block_id,
                    start_offset=0,
                    end_offset=len(block.text),
                    original_text=block.text,
                    suggested_text="",
                    category=category,
                    severity=severity,
                    source="llm",
                    reason=reason,
                    is_paragraph_level=True,
                    confidence=min(confidence, 0.6),
                    rule_code=rule_code,
                )
            )

    return issues


def _build_summary_check_blocks(
    blocks: list[DocumentBlock],
    max_chunk_chars: int,
) -> tuple[DocumentBlock, ...]:
    """Select key data/conclusion blocks across the document for cross-section verification."""
    non_empty = [
        b
        for b in blocks
        if (b.text or "").strip() and not bool((b.source_meta or {}).get("is_toc"))
    ]
    if len(non_empty) < 2:
        return ()

    limit = max(200, int(max_chunk_chars))
    selected: list[DocumentBlock] = []
    seen_ids: set[str] = set()
    used_chars = 0

    def _try_add(blk: DocumentBlock) -> bool:
        nonlocal used_chars
        if blk.block_id in seen_ids:
            return False
        blen = len(blk.text)
        if selected and used_chars + blen > limit:
            return False
        selected.append(blk)
        seen_ids.add(blk.block_id)
        used_chars += blen
        return True

    # Prefer blocks with numeric metrics, units, or conclusion markers (plus headings for context).
    for blk in non_empty:
        if blk.block_type == "heading" or _SUMMARY_SIGNAL_RE.search(blk.text):
            _try_add(blk)

    # Fallback: include opening and closing blocks if very few signal blocks matched.
    if len(selected) < 2:
        _try_add(non_empty[0])
        _try_add(non_empty[-1])

    return tuple(selected) if len(selected) >= 2 else ()


def _redact_text_for_term_mining(
    text: str,
    desensitize_session: DesensitizeSession | None,
    *,
    block: DocumentBlock | None = None,
) -> str:
    """Replace sensitive spans and ``[[...]]`` placeholders with spaces without mutating counters."""
    cleaned = _PLACEHOLDER_TOKEN_RE.sub(" ", text)
    if desensitize_session is None or not cleaned:
        return cleaned
    spans = desensitize_session._collect_claims(cleaned, block=block)
    if not spans:
        return cleaned
    parts: list[str] = []
    cursor = 0
    for start, end, _category in spans:
        if start > cursor:
            parts.append(cleaned[cursor:start])
        parts.append(" ")
        cursor = end
    if cursor < len(cleaned):
        parts.append(cleaned[cursor:])
    return "".join(parts)


def extract_top_doc_terms(
    blocks: list[DocumentBlock],
    limit: int = _MAX_DOC_TERMS,
    min_freq: int = 2,
    desensitize_session: DesensitizeSession | None = None,
) -> list[str]:
    """Extract up to ``limit`` high-frequency core domain terms from non-TOC document blocks.

    When ``desensitize_session`` is provided, every matched sensitive span (and any
    ``[[CATEGORY_NN]]`` placeholder) is stripped into whitespace *before* n-gram/token
    mining so neither sensitive sub-tokens nor placeholder tokens ever enter the returned
    term list, without mutating ``desensitize_session`` placeholder counters.
    """
    cap = max(0, int(limit))
    if cap == 0 or not blocks:
        return []

    sanitized_blocks: list[DocumentBlock] = []
    sanitized_texts: list[str] = []
    for block in blocks:
        if not block.text or not block.text.strip():
            continue
        if bool((block.source_meta or {}).get("is_toc")):
            continue
        redacted = _redact_text_for_term_mining(block.text, desensitize_session, block=block)
        if not redacted.strip():
            continue
        sanitized_texts.append(redacted)
        sanitized_blocks.append(
            block if redacted == block.text else block.model_copy(update={"text": redacted})
        )

    if not sanitized_texts:
        return []

    term_freqs: dict[str, int] = extract_indoc_high_freq_terms(sanitized_blocks, min_freq=min_freq)
    for term, freq in _extract_alnum_terms(sanitized_texts, min_freq=min_freq).items():
        if term and freq >= min_freq and not _PLACEHOLDER_TOKEN_RE.search(term):
            term_freqs[term] = max(term_freqs.get(term, 0), freq)

    ranked = sorted(term_freqs.items(), key=lambda kv: (-kv[1], -len(kv[0]), kv[0]))
    return [term for term, _ in ranked[:cap]]


class LlmReviewer:
    """Chunked OpenAI v1 async reviewer with reversible desensitization and egress guards."""

    def __init__(
        self,
        config: RuntimeConfig,
        client_factory: Callable[[LlmEndpointConfig], Any] | None = None,
        max_retries: int = 1,
        retry_backoff_sec: float = 0.05,
    ) -> None:
        self.config = config
        self.client_factory = client_factory
        self.max_retries = max(0, int(max_retries))
        self.retry_backoff_sec = max(0.0, float(retry_backoff_sec))

    @staticmethod
    def build_chunks(blocks: list[DocumentBlock], max_chunk_chars: int) -> list[ReviewChunk]:
        return build_review_chunks(blocks, max_chunk_chars)

    @staticmethod
    def _build_chunk_messages(
        *,
        system_prompt: str,
        masked_heading_path: str,
        masked_blocks: list[tuple[str, str]],
        checklist: list[str] | None,
        masked_hints: list[str],
        masked_doc_terms: list[str] | None = None,
        is_summary_check: bool = False,
    ) -> list[dict[str, str]]:
        effective_system = (system_prompt or "").strip() or (
            "你是一名严谨的技术报告审校专家。请重点检查同音/谐音真词错别字"
            "（如“电极屠夫工艺”→“电极涂敷工艺”）、专业术语错用、语病与逻辑矛盾，"
            "仅输出严格 JSON 数组，原样保留任何 [[CATEGORY_NN]] 脱敏占位符。"
        )
        lines: list[str] = []
        if is_summary_check:
            lines.append("任务：跨章节数据、指标与结论一致性核对。")
            lines.append("请仅指出不同段落之间存在明确数值、单位、范围或结论矛盾的位置。")
        else:
            if masked_heading_path:
                lines.append(f"当前章节路径：{masked_heading_path}")
            if checklist:
                lines.append("审校检查清单：")
                for idx, item in enumerate(checklist, start=1):
                    item_str = str(item).strip()
                    if item_str:
                        lines.append(f"{idx}. {item_str}")
            if masked_doc_terms:
                bounded_terms: list[str] = []
                used_chars = 0
                seen_terms: set[str] = set()
                for raw_term in masked_doc_terms:
                    cleaned_term = str(raw_term).strip()
                    if (
                        not cleaned_term
                        or cleaned_term in seen_terms
                        or _PLACEHOLDER_TOKEN_RE.search(cleaned_term)
                    ):
                        continue
                    extra = len(cleaned_term) + (1 if bounded_terms else 0)
                    if bounded_terms and (
                        len(bounded_terms) >= _MAX_DOC_TERMS
                        or used_chars + extra > _MAX_DOC_TERMS_CHARS
                    ):
                        break
                    seen_terms.add(cleaned_term)
                    bounded_terms.append(cleaned_term)
                    used_chars += extra
                if bounded_terms:
                    lines.append(
                        "本文档高频核心术语（请结合上下文排查同音/谐音真词错别字与术语误写）："
                        + "、".join(bounded_terms)
                    )
            if masked_hints:
                lines.append("相关术语/易混词提示：")
                for hint in masked_hints:
                    lines.append(f"- {hint}")

        lines.append("")
        lines.append("待审校文本块：")
        for block_id, masked_text in masked_blocks:
            lines.append(f"[block_id={block_id}]")
            lines.append(masked_text)
            lines.append("")

        lines.append(
            "请仅输出严格 JSON 数组（不要输出额外解释），每项包含字段："
            '{"block_id": "...", "original_text": "...", "suggested_text": "...", '
            '"category": "...", "severity": "error|warning|info", "reason": "..."}。'
            "original_text 必须精确摘录自对应文本块原文；占位符如 [[ORG_01]] 必须原样保留；"
            "若无问题请输出 []。"
        )

        return [
            {"role": "system", "content": effective_system},
            {"role": "user", "content": "\n".join(lines)},
        ]

    async def _call_with_cancel_and_timeout(
        self,
        client: Any,
        endpoint: LlmEndpointConfig,
        messages: list[dict[str, str]],
        cancel_event: asyncio.Event | None,
    ) -> str:
        async def _invoke() -> Any:
            return await client.chat.completions.create(
                model=endpoint.model,
                messages=messages,
                temperature=endpoint.temperature,
            )

        if cancel_event is None:
            response = await asyncio.wait_for(_invoke(), timeout=float(endpoint.timeout_sec))
            return _extract_response_content(response)

        call_task = asyncio.create_task(
            asyncio.wait_for(_invoke(), timeout=float(endpoint.timeout_sec))
        )

        if cancel_event.is_set():
            call_task.cancel()
            await asyncio.gather(call_task, return_exceptions=True)
            raise asyncio.CancelledError("Review cancelled")

        cancel_task = asyncio.create_task(cancel_event.wait())
        try:
            done, pending = await asyncio.wait(
                {call_task, cancel_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            if cancel_task in done and cancel_event.is_set():
                raise asyncio.CancelledError("Review cancelled")
            response = await call_task
            return _extract_response_content(response)
        except BaseException:
            for task in (call_task, cancel_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(call_task, cancel_task, return_exceptions=True)
            raise

    async def _sleep_with_cancel(
        self,
        delay_sec: float,
        cancel_event: asyncio.Event | None,
    ) -> None:
        if delay_sec <= 0:
            return
        if cancel_event is None:
            await asyncio.sleep(delay_sec)
            return
        if cancel_event.is_set():
            raise asyncio.CancelledError("Review cancelled")
        try:
            await asyncio.wait_for(cancel_event.wait(), timeout=delay_sec)
            raise asyncio.CancelledError("Review cancelled")
        except TimeoutError:
            return

    async def _run_single_request_with_retries(
        self,
        *,
        client: Any,
        endpoint: LlmEndpointConfig,
        messages: list[dict[str, str]],
        chunk_blocks: tuple[DocumentBlock, ...],
        desensitize_session: DesensitizeSession | None,
        cancel_event: asyncio.Event | None,
        rule_code: str,
    ) -> list[DraftIssue]:
        last_exc: Exception | None = None
        total_attempts = 1 + self.max_retries

        for attempt in range(total_attempts):
            if cancel_event is not None and cancel_event.is_set():
                raise asyncio.CancelledError("Review cancelled")
            try:
                raw_content = await self._call_with_cancel_and_timeout(
                    client, endpoint, messages, cancel_event
                )
                return _parse_and_verify_issues(
                    raw_content,
                    chunk_blocks,
                    desensitize_session,
                    rule_code=rule_code,
                )
            except (asyncio.CancelledError, OfflineModeViolationError, LanPolicyViolationError):
                raise
            except Exception as exc:
                last_exc = exc
                if attempt + 1 < total_attempts:
                    backoff = min(5.0, self.retry_backoff_sec * (2**attempt))
                    await self._sleep_with_cancel(backoff, cancel_event)

        assert last_exc is not None
        raise last_exc

    async def review_chunks(
        self,
        blocks: list[DocumentBlock],
        endpoint: LlmEndpointConfig,
        system_prompt: str,
        checklist: list[str] | None = None,
        confusion_hints: list[Any] | None = None,
        desensitize_session: DesensitizeSession | None = None,
        summary_check: bool = False,
        target_chunk_indices: list[int] | None = None,
        cancel_event: asyncio.Event | None = None,
        doc_terms: list[str] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Stream LLM review events across document chunks with desensitization & retry."""
        # Pre-flight egress guard MUST run before creating any client or touching the network.
        validate_llm_egress(endpoint.base_url, self.config)

        all_chunks = build_review_chunks(blocks, endpoint.max_chunk_chars)
        if target_chunk_indices is not None:
            target_set = set(target_chunk_indices)
            selected_chunks = [c for c in all_chunks if c.chunk_index in target_set]
        else:
            target_set = set()
            selected_chunks = all_chunks

        summary_blocks: tuple[DocumentBlock, ...] = ()
        if summary_check and (target_chunk_indices is None or _SUMMARY_CHUNK_INDEX in target_set):
            summary_blocks = _build_summary_check_blocks(blocks, endpoint.max_chunk_chars)

        total_units = len(selected_chunks) + (1 if summary_blocks else 0)
        if total_units == 0:
            return

        if cancel_event is not None and cancel_event.is_set():
            yield {"type": "cancelled", "completed": 0, "total": total_units, "percent": 0}
            return

        def _mask(text: str) -> str:
            if desensitize_session is None or not text:
                return text
            return desensitize_session.mask_text(text)

        def _mask_block(block: DocumentBlock) -> str:
            if desensitize_session is None or not block.text:
                return block.text
            return desensitize_session.mask_block(block)

        def _mask_heading_path(heading_path: str) -> str:
            if desensitize_session is None or not heading_path:
                return heading_path
            parts: list[str] = []
            for segment in heading_path.split(" > "):
                if not segment:
                    parts.append(segment)
                    continue
                probe = DocumentBlock(
                    block_id="__heading_path__",
                    block_type="heading",
                    order_index=-1,
                    original_text=segment,
                    text=segment,
                )
                parts.append(desensitize_session.mask_block(probe))
            return " > ".join(parts)

        # Pre-reserve literal placeholders & build masked payloads in deterministic document order.
        if desensitize_session is not None:
            for blk in blocks:
                if blk.text:
                    desensitize_session._reserve_literal_placeholders(blk.text)

        masked_checklist = [_mask(str(item)) for item in (checklist or []) if str(item).strip()]
        staged_chunks: list[
            tuple[ReviewChunk, str, list[tuple[str, str]], list[str]]
        ] = []
        for chunk in selected_chunks:
            raw_joined = "\n".join(b.text for b in chunk.blocks)
            raw_hints = _select_relevant_confusion_hints(raw_joined, confusion_hints)
            masked_heading = _mask_heading_path(chunk.heading_path)
            masked_blocks = [(b.block_id, _mask_block(b)) for b in chunk.blocks]
            masked_hints = [_mask(h) for h in raw_hints]
            staged_chunks.append((chunk, masked_heading, masked_blocks, masked_hints))

        # Mine top-30 document core terms from redacted text so neither sensitive entity
        # sub-tokens nor [[CATEGORY_NN]] placeholders leak into prompts or shift counters.
        masked_doc_terms: list[str] = []
        if staged_chunks:
            if doc_terms is None:
                masked_doc_terms = extract_top_doc_terms(
                    blocks,
                    limit=_MAX_DOC_TERMS,
                    desensitize_session=desensitize_session,
                )
            else:
                for raw_t in doc_terms:
                    cleaned_t = str(raw_t).strip()
                    if not cleaned_t or _PLACEHOLDER_TOKEN_RE.search(cleaned_t):
                        continue
                    if desensitize_session is not None and desensitize_session._collect_claims(
                        cleaned_t
                    ):
                        continue
                    masked_doc_terms.append(cleaned_t)
                    if len(masked_doc_terms) >= _MAX_DOC_TERMS:
                        break

        chunk_payloads: list[tuple[ReviewChunk, list[dict[str, str]]]] = []
        for chunk, masked_heading, masked_blocks, masked_hints in staged_chunks:
            messages = self._build_chunk_messages(
                system_prompt=system_prompt,
                masked_heading_path=masked_heading,
                masked_blocks=masked_blocks,
                checklist=masked_checklist,
                masked_hints=masked_hints,
                masked_doc_terms=masked_doc_terms,
                is_summary_check=False,
            )
            chunk_payloads.append((chunk, messages))

        summary_messages: list[dict[str, str]] | None = None
        if summary_blocks:
            masked_summary_blocks = [(b.block_id, _mask_block(b)) for b in summary_blocks]
            summary_messages = self._build_chunk_messages(
                system_prompt=system_prompt,
                masked_heading_path="",
                masked_blocks=masked_summary_blocks,
                checklist=None,
                masked_hints=[],
                is_summary_check=True,
            )

        completed = 0
        sem = asyncio.Semaphore(max(1, endpoint.concurrency))

        async with _managed_openai_client(
            endpoint, self.config, client_factory=self.client_factory
        ) as client:
            result_queue: asyncio.Queue[tuple[str, ReviewChunk, Any]] = asyncio.Queue()

            async def _worker(chunk: ReviewChunk, messages: list[dict[str, str]]) -> None:
                if cancel_event is not None and cancel_event.is_set():
                    return
                async with sem:
                    if cancel_event is not None and cancel_event.is_set():
                        return
                    try:
                        issues = await self._run_single_request_with_retries(
                            client=client,
                            endpoint=endpoint,
                            messages=messages,
                            chunk_blocks=chunk.blocks,
                            desensitize_session=desensitize_session,
                            cancel_event=cancel_event,
                            rule_code="llm_review",
                        )
                        await result_queue.put(("ok", chunk, issues))
                    except asyncio.CancelledError:
                        if cancel_event is not None and cancel_event.is_set():
                            return
                        current_task = asyncio.current_task()
                        if current_task is not None and current_task.cancelling() > 0:
                            raise
                        await result_queue.put(
                            ("err", chunk, RuntimeError("Chunk execution cancelled unexpectedly"))
                        )
                    except Exception as exc:
                        await result_queue.put(("err", chunk, exc))

            worker_tasks = [
                asyncio.create_task(_worker(chunk, messages))
                for chunk, messages in chunk_payloads
            ]

            try:
                remaining = len(worker_tasks)
                while remaining > 0:
                    if cancel_event is not None and cancel_event.is_set():
                        for task in worker_tasks:
                            if not task.done():
                                task.cancel()
                        await asyncio.gather(*worker_tasks, return_exceptions=True)
                        yield {
                            "type": "cancelled",
                            "completed": completed,
                            "total": total_units,
                            "percent": int(round(completed * 100 / total_units)),
                        }
                        return

                    if cancel_event is None:
                        status, chunk, payload = await result_queue.get()
                    else:
                        get_task = asyncio.create_task(result_queue.get())
                        cancel_task = asyncio.create_task(cancel_event.wait())
                        try:
                            done, pending = await asyncio.wait(
                                {get_task, cancel_task},
                                return_when=asyncio.FIRST_COMPLETED,
                            )
                            for p in pending:
                                p.cancel()
                            if pending:
                                await asyncio.gather(*pending, return_exceptions=True)
                            if cancel_task in done and cancel_event.is_set():
                                for task in worker_tasks:
                                    if not task.done():
                                        task.cancel()
                                await asyncio.gather(*worker_tasks, return_exceptions=True)
                                yield {
                                    "type": "cancelled",
                                    "completed": completed,
                                    "total": total_units,
                                    "percent": int(round(completed * 100 / total_units)),
                                }
                                return
                            status, chunk, payload = await get_task
                        except BaseException:
                            for t in (get_task, cancel_task):
                                if not t.done():
                                    t.cancel()
                            await asyncio.gather(get_task, cancel_task, return_exceptions=True)
                            raise

                    remaining -= 1
                    completed += 1
                    block_ids = [b.block_id for b in chunk.blocks]
                    if status == "ok":
                        yield {
                            "type": "issues",
                            "chunk_index": chunk.chunk_index,
                            "block_ids": block_ids,
                            "issues": payload,
                        }
                    else:
                        yield {
                            "type": "chunk_error",
                            "chunk_index": chunk.chunk_index,
                            "block_ids": block_ids,
                            "error": str(payload),
                        }
                    yield {
                        "type": "progress",
                        "completed": completed,
                        "total": total_units,
                        "percent": int(round(completed * 100 / total_units)),
                    }

                await asyncio.gather(*worker_tasks, return_exceptions=True)

                # Optional cross-section summary/conclusion consistency check.
                if summary_messages is not None and summary_blocks:
                    if cancel_event is not None and cancel_event.is_set():
                        yield {
                            "type": "cancelled",
                            "completed": completed,
                            "total": total_units,
                            "percent": int(round(completed * 100 / total_units)),
                        }
                        return
                    summary_block_ids = [b.block_id for b in summary_blocks]
                    try:
                        summary_issues = await self._run_single_request_with_retries(
                            client=client,
                            endpoint=endpoint,
                            messages=summary_messages,
                            chunk_blocks=summary_blocks,
                            desensitize_session=desensitize_session,
                            cancel_event=cancel_event,
                            rule_code="llm_summary_check",
                        )
                    except asyncio.CancelledError:
                        if cancel_event is not None and cancel_event.is_set():
                            yield {
                                "type": "cancelled",
                                "completed": completed,
                                "total": total_units,
                                "percent": int(round(completed * 100 / total_units)),
                            }
                            return
                        raise
                    except Exception as exc:
                        completed += 1
                        yield {
                            "type": "chunk_error",
                            "chunk_index": _SUMMARY_CHUNK_INDEX,
                            "block_ids": summary_block_ids,
                            "error": str(exc),
                        }
                        yield {
                            "type": "progress",
                            "completed": completed,
                            "total": total_units,
                            "percent": int(round(completed * 100 / total_units)),
                        }
                    else:
                        completed += 1
                        yield {
                            "type": "issues",
                            "chunk_index": _SUMMARY_CHUNK_INDEX,
                            "block_ids": summary_block_ids,
                            "issues": summary_issues,
                        }
                        yield {
                            "type": "progress",
                            "completed": completed,
                            "total": total_units,
                            "percent": int(round(completed * 100 / total_units)),
                        }
            finally:
                pending_workers = [task for task in worker_tasks if not task.done()]
                for task in pending_workers:
                    task.cancel()
                if pending_workers:
                    await asyncio.gather(*pending_workers, return_exceptions=True)
