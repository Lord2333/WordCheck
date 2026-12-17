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

    def _collect_claims(self, text: str) -> list[tuple[int, int, str]]:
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
            for gap_start, gap_end in claimed.unclaimed_gaps(text_len):
                for match in rule.regex.finditer(text, gap_start, gap_end):
                    start, end = match.span()
                    if start == end:
                        continue
                    claimed.try_claim(start, end, rule.category)

        return claimed.spans()

    def _mask_text_with_hits(self, text: str) -> tuple[str, int, list[str]]:
        if not text or (not self._exact_rules and not self._regex_rules):
            return text, 0, []

        self._reserve_literal_placeholders(text)
        spans = self._collect_claims(text)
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
            masked, hits, used = self._mask_text_with_hits(block.text)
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
