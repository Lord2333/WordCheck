from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
import re
from typing import Any, Literal

from app.models.schemas import DocumentBlock

_PLACEHOLDER_TOKEN_RE = re.compile(r"\[\[[^\[\]\r\n]+\]\]")
_CATEGORY_SANITIZE_RE = re.compile(r"[\[\]\s]+")


def _sanitize_category(category: str) -> str:
    cleaned = _CATEGORY_SANITIZE_RE.sub("_", (category or "").strip()).strip("_")
    return cleaned or "SENSITIVE"


_IPV4_OCTETS_RE = re.compile(r"^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$")
_PROTOCOL_PREFIX_RE = re.compile(
    r"(?:https?|ssh|tcp|udp|ftp|sftp|ws|wss|rtsp|socks5?)://$",
    re.IGNORECASE,
)
_PORT_SUFFIX_RE = re.compile(r"^:(\d{1,5})(?![0-9.])")
_CIDR_SUFFIX_RE = re.compile(r"^/(3[0-2]|[12]?\d)(?![0-9.])")
_EXPLICIT_IP_LABEL_RE = re.compile(r"(?<![A-Za-z])(?:ipv4|ip)(?![A-Za-z])", re.IGNORECASE)
_NETWORK_CONTEXT_RE = re.compile(
    r"(?:地址|主机|服务器|网关|网段|节点|代理|内网|公网|外网|局域网|子网|端口|防火墙|路由器)"
    r"|(?<![A-Za-z])(?:ipv4|ip|host|server|gateway|dns|vpn|proxy|subnet|cidr|ssh|tcp|udp)(?![A-Za-z])",
    re.IGNORECASE,
)
_CLAUSE_BREAK_RE = re.compile(r"[\r\n。！？；;!?,，]")
_SECTION_OR_VERSION_PREFIX_RE = re.compile(
    r"(?:(?:第|章节?|条款?|款|项|节|详见|参见|见|按照|按|依据|依|参照|版本号?|目录|(?<!视)(?<!意)图|(?<!列)(?<!代)(?<!发)表|附录)\s*[:：]?\s*$"
    r"|(?<![A-Za-z])(?:ver\.?|version|v)\s*[:：=]?\s*$)",
    re.IGNORECASE,
)
_LINE_START_CHINESE_AFTER_RE = re.compile(r"^[ \t\u3000]*[\u4e00-\u9fff]")


def _clip_before_context(text: str, start: int, window: int = 12) -> str:
    raw = text[max(0, start - window) : start]
    last_break = -1
    for match in _CLAUSE_BREAK_RE.finditer(raw):
        last_break = match.end()
    return raw[last_break:] if last_break >= 0 else raw


def _clip_after_context(text: str, end: int, window: int = 12) -> str:
    raw = text[end : min(len(text), end + window)]
    match = _CLAUSE_BREAK_RE.search(raw)
    return raw[: match.start()] if match is not None else raw


def _is_likely_section_or_version_number(
    text: str,
    start: int,
    end: int,
    *,
    block: DocumentBlock | None = None,
) -> bool:
    """Return True when a regex-matched IPv4 candidate looks like a section/clause/version number.

    Only evaluates valid 4-octet dotted IPv4 literals. High-confidence IPv4 ranges,
    octets >= 100, URL/port/CIDR syntax, and explicit networking context always return
    ``False`` so real IPv4 addresses are masked reliably.
    """
    matched = text[start:end]
    oct_match = _IPV4_OCTETS_RE.match(matched)
    if oct_match is None:
        return False

    parts = oct_match.groups()
    o1, o2, o3, o4 = (int(p) for p in parts)
    if o1 > 255 or o2 > 255 or o3 > 255 or o4 > 255:
        return False

    # 1. Strong allow: high-confidence network ranges, octets >= 100, protocol/port/CIDR.
    if (
        (o1 == 192 and o2 == 168)
        or (o1 == 172 and 16 <= o2 <= 31)
        or o1 == 127
        or (o1 == 169 and o2 == 254)
        or (o1 == 0 and o2 == 0 and o3 == 0 and o4 == 0)
        or o1 == 255
        or max(o1, o2, o3, o4) >= 100
    ):
        return False

    before_text = text[:start]
    after_text = text[end:]

    if _PROTOCOL_PREFIX_RE.search(before_text):
        return False

    port_match = _PORT_SUFFIX_RE.match(after_text)
    if port_match is not None and 1 <= int(port_match.group(1)) <= 65535:
        return False

    if _CIDR_SUFFIX_RE.match(after_text) is not None:
        return False

    before_ctx = _clip_before_context(text, start, window=12)
    after_ctx = _clip_after_context(text, end, window=12)

    line_start = text.rfind("\n", 0, start) + 1
    at_line_start = text[line_start:start].strip() == ""
    is_heading_or_toc = block is not None and (
        block.block_type == "heading" or bool((block.source_meta or {}).get("is_toc"))
    )
    has_section_prefix = _SECTION_OR_VERSION_PREFIX_RE.search(before_ctx) is not None

    if _NETWORK_CONTEXT_RE.search(before_ctx):
        return False
    if _EXPLICIT_IP_LABEL_RE.search(after_ctx):
        return False
    if (
        not (is_heading_or_toc and at_line_start)
        and not has_section_prefix
        and _NETWORK_CONTEXT_RE.search(after_ctx)
    ):
        return False

    # 2. Strong block: heading/TOC structure, line-start Chinese heading, section/version prefix,
    #    or typical small 4-level section/version octets without leading zeros.
    if is_heading_or_toc:
        return True

    if at_line_start and _LINE_START_CHINESE_AFTER_RE.match(after_text) is not None:
        return True

    if has_section_prefix:
        return True

    has_leading_zero = any(len(p) > 1 and p.startswith("0") for p in parts)
    if not has_leading_zero and o1 <= 29 and o2 <= 29 and o3 <= 29 and o4 <= 50:
        return True

    return False


@dataclass
class DesensitizeRule:
    """Single reversible desensitization rule (exact term or regular expression)."""

    name: str
    match_type: Literal["exact", "regex"]
    pattern: str
    category: str = "SENSITIVE"
    is_active: bool = True

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DesensitizeRule:
        match_type = str(data.get("match_type", "exact"))
        if match_type not in ("exact", "regex"):
            raise ValueError(f"Unsupported desensitize rule match_type: {match_type!r}")
        return cls(
            name=str(data.get("name", "")),
            match_type=match_type,  # type: ignore[arg-type]
            pattern=str(data.get("pattern", "")),
            category=str(data.get("category", "SENSITIVE") or "SENSITIVE"),
            is_active=bool(data.get("is_active", True)),
        )


@dataclass(frozen=True)
class _CompiledExactRule:
    pattern: str
    category: str


@dataclass(frozen=True)
class _CompiledRegexRule:
    regex: re.Pattern[str]
    category: str


class _ClaimedSpans:
    """Sorted non-overlapping half-open intervals [start, end) claimed on original text."""

    def __init__(self) -> None:
        self._starts: list[int] = []
        self._spans: list[tuple[int, int, str]] = []

    def try_claim(self, start: int, end: int, category: str) -> int | None:
        """Claim [start, end) if disjoint from all existing spans.

        Returns ``None`` on success, or the furthest ``end`` among overlapping
        spans so callers can advance past the collision.
        """
        idx = bisect_right(self._starts, start)
        overlap_end: int | None = None

        if idx > 0 and self._spans[idx - 1][1] > start:
            overlap_end = self._spans[idx - 1][1]

        cursor = idx
        while cursor < len(self._spans) and self._spans[cursor][0] < end:
            span_end = self._spans[cursor][1]
            overlap_end = span_end if overlap_end is None else max(overlap_end, span_end)
            cursor += 1

        if overlap_end is not None:
            return overlap_end

        self._starts.insert(idx, start)
        self._spans.insert(idx, (start, end, category))
        return None

    def unclaimed_gaps(self, text_len: int) -> list[tuple[int, int]]:
        """Return sorted half-open [start, end) ranges not covered by any claimed span."""
        gaps: list[tuple[int, int]] = []
        cursor = 0
        for start, end, _category in self._spans:
            if start > cursor:
                gaps.append((cursor, start))
            if end > cursor:
                cursor = end
        if cursor < text_len:
            gaps.append((cursor, text_len))
        return gaps

    def spans(self) -> list[tuple[int, int, str]]:
        return self._spans


class DesensitizeSession:
    """Stateful deterministic bidirectional masking/restoration session."""

    def __init__(
        self,
        exact_rules: tuple[_CompiledExactRule, ...],
        regex_rules: tuple[_CompiledRegexRule, ...],
    ) -> None:
        self._exact_rules = exact_rules
        self._regex_rules = regex_rules
        self._original_to_placeholder: dict[str, str] = {}
        self._placeholder_to_original: dict[str, str] = {}
        self._placeholder_categories: dict[str, str] = {}
        self._category_counters: dict[str, int] = {}
        self._reserved_literal_tokens: set[str] = set()

    @property
    def placeholder_to_original(self) -> dict[str, str]:
        return dict(self._placeholder_to_original)

    @property
    def original_to_placeholder(self) -> dict[str, str]:
        return dict(self._original_to_placeholder)

    def list_mappings(self) -> list[dict[str, str]]:
        return [
            {
                "placeholder": placeholder,
                "original": original,
                "category": self._placeholder_categories[placeholder],
            }
            for placeholder, original in self._placeholder_to_original.items()
        ]

    def _reserve_literal_placeholders(self, text: str) -> None:
        for match in _PLACEHOLDER_TOKEN_RE.finditer(text):
            token = match.group(0)
            if token not in self._placeholder_to_original:
                self._reserved_literal_tokens.add(token)

    def _allocate_placeholder(self, original: str, category: str) -> str:
        existing = self._original_to_placeholder.get(original)
        if existing is not None:
            return existing

        counter = self._category_counters.get(category, 0)
        while True:
            counter += 1
            candidate = f"[[{category}_{counter:02d}]]"
            if (
                candidate not in self._placeholder_to_original
                and candidate not in self._reserved_literal_tokens
            ):
                break

        self._category_counters[category] = counter
        self._original_to_placeholder[original] = candidate
        self._placeholder_to_original[candidate] = original
        self._placeholder_categories[candidate] = category
        return candidate

    def _collect_claims(
        self,
        text: str,
        *,
        block: DocumentBlock | None = None,
    ) -> list[tuple[int, int, str]]:
        claimed = _ClaimedSpans()
        text_len = len(text)

        # 1. Exact rules in descending length order (longest-first prevents partial tearing).
        for rule in self._exact_rules:
            pat = rule.pattern
            pat_len = len(pat)
            pos = 0
            while pos <= text_len - pat_len:
                idx = text.find(pat, pos)
                if idx == -1:
                    break
                end = idx + pat_len
                overlap_end = claimed.try_claim(idx, end, rule.category)
                if overlap_end is not None:
                    pos = max(idx + 1, overlap_end)
                else:
                    pos = end

        # 2. Regex rules scanned over unclaimed gaps on original text so variable-length
        #    or greedy regexes cannot bridge across claimed spans and skip sensitive gaps,
        #    while keeping generated [[CATEGORY_NN]] placeholders invisible to later rules.
        for rule in self._regex_rules:
            is_ip_rule = rule.category.upper() == "IP"
            for gap_start, gap_end in claimed.unclaimed_gaps(text_len):
                for match in rule.regex.finditer(text, gap_start, gap_end):
                    start, end = match.span()
                    if start == end:
                        continue
                    if is_ip_rule and _is_likely_section_or_version_number(
                        text, start, end, block=block
                    ):
                        continue
                    claimed.try_claim(start, end, rule.category)

        return claimed.spans()

    def _mask_text_with_hits(
        self,
        text: str,
        *,
        block: DocumentBlock | None = None,
    ) -> tuple[str, int, list[str]]:
        if not text or (not self._exact_rules and not self._regex_rules):
            return text, 0, []

        self._reserve_literal_placeholders(text)
        spans = self._collect_claims(text, block=block)
        if not spans:
            return text, 0, []

        parts: list[str] = []
        used_placeholders: list[str] = []
        cursor = 0
        for start, end, category in spans:
            if start > cursor:
                parts.append(text[cursor:start])
            original = text[start:end]
            placeholder = self._allocate_placeholder(original, category)
            parts.append(placeholder)
            used_placeholders.append(placeholder)
            cursor = end
        if cursor < len(text):
            parts.append(text[cursor:])

        return "".join(parts), len(spans), used_placeholders

    def mask_text(self, text: str) -> str:
        """Mask sensitive terms/patterns in ``text`` with deterministic ``[[CAT_NN]]`` tokens."""
        masked, _hits, _used = self._mask_text_with_hits(text)
        return masked

    def mask_block(self, block: DocumentBlock) -> str:
        """Mask sensitive terms/patterns in ``block.text`` with block-level structural context."""
        masked, _hits, _used = self._mask_text_with_hits(block.text, block=block)
        return masked

    def restore_text(self, text: str) -> str:
        """Restore all session placeholders in ``text`` in a single non-cascading pass."""
        if not text or not self._placeholder_to_original:
            return text
        return _PLACEHOLDER_TOKEN_RE.sub(
            lambda m: self._placeholder_to_original.get(m.group(0), m.group(0)),
            text,
        )

    def preview(self, blocks: list[DocumentBlock]) -> dict[str, Any]:
        """Generate structured desensitization preview items and mappings for ``blocks``."""
        # Pre-scan all blocks so pre-existing literal [[...]] tokens never collide.
        for block in blocks:
            if block.text:
                self._reserve_literal_placeholders(block.text)

        items: list[dict[str, Any]] = []
        total_hits = 0
        seen_placeholders: list[str] = []
        seen_set: set[str] = set()

        for block in blocks:
            masked, hits, used = self._mask_text_with_hits(block.text, block=block)
            total_hits += hits
            for ph in used:
                if ph not in seen_set:
                    seen_set.add(ph)
                    seen_placeholders.append(ph)
            items.append(
                {
                    "block_id": block.block_id,
                    "original_text": block.text,
                    "masked_text": masked,
                    "changed": masked != block.text,
                }
            )

        mappings = [
            {
                "placeholder": ph,
                "original": self._placeholder_to_original[ph],
                "category": self._placeholder_categories[ph],
            }
            for ph in seen_placeholders
        ]
        return {
            "items": items,
            "mappings": mappings,
            "total_hits": total_hits,
        }


class Desensitizer:
    """Compiles desensitization rules and creates isolated per-review masking sessions."""

    def __init__(self, rules: list[DesensitizeRule]) -> None:
        exact_with_order: list[tuple[int, int, _CompiledExactRule]] = []
        regex_compiled: list[_CompiledRegexRule] = []

        for idx, rule in enumerate(rules):
            if not rule.is_active or not rule.pattern:
                continue
            category = _sanitize_category(rule.category)
            if rule.match_type == "exact":
                exact_with_order.append(
                    (-len(rule.pattern), idx, _CompiledExactRule(rule.pattern, category))
                )
            elif rule.match_type == "regex":
                try:
                    compiled = re.compile(rule.pattern)
                except re.error as exc:
                    raise ValueError(
                        f"Invalid regex pattern in desensitize rule {rule.name!r}: {exc}"
                    ) from exc
                regex_compiled.append(_CompiledRegexRule(compiled, category))
            else:
                raise ValueError(f"Unsupported desensitize rule match_type: {rule.match_type!r}")

        exact_with_order.sort(key=lambda item: (item[0], item[1]))
        self._exact_rules: tuple[_CompiledExactRule, ...] = tuple(
            item[2] for item in exact_with_order
        )
        self._regex_rules: tuple[_CompiledRegexRule, ...] = tuple(regex_compiled)

    @classmethod
    def from_dicts(cls, rows: list[dict[str, Any]]) -> Desensitizer:
        return cls([DesensitizeRule.from_dict(row) for row in rows])

    def create_session(self) -> DesensitizeSession:
        return DesensitizeSession(self._exact_rules, self._regex_rules)
