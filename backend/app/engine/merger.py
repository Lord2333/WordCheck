from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from app.models.schemas import DraftIssue

_SEVERITY_RANK: dict[str, int] = {
    "error": 3,
    "warning": 2,
    "info": 1,
}
_CSC_RULE_CODE = "offline_csc_homophone"
_CHANNEL_ANCHOR_PRIORITY: dict[str, int] = {
    "hard_rule": 4,
    "lexicon": 3,
    "offline_csc": 2,
    "hybrid": 1,
    "llm": 0,
}


def _issue_channels(issue: DraftIssue) -> set[str]:
    """Classify an issue's corroborating detection channels.

    Layer 1.5 ``offline_csc_homophone`` emits ``source="lexicon"`` to keep SQLite's
    4-value ``source`` CHECK constraint intact, while still acting as an independent
    corroborating channel alongside Layer 1 lexicon rules and Layer 3 LLM checks.
    """
    codes = {c.strip() for c in (issue.rule_code or "").split(",") if c.strip()}
    if issue.source == "lexicon" and _CSC_RULE_CODE in codes:
        if len(codes) > 1:
            return {"lexicon", "offline_csc"}
        return {"offline_csc"}
    return {issue.source}


def _issue_anchor_priority(issue: DraftIssue) -> int:
    channels = _issue_channels(issue)
    if len(channels) > 1:
        return _CHANNEL_ANCHOR_PRIORITY["hybrid"]
    channel = next(iter(channels), issue.source)
    return _CHANNEL_ANCHOR_PRIORITY.get(channel, 0)


def _spans_overlap(start_a: int, end_a: int, start_b: int, end_b: int) -> bool:
    if start_a < end_a and start_b < end_b:
        return start_a < end_b and start_b < end_a
    return start_a == start_b and end_a == end_b


def _pick_higher_severity(
    a: Literal["error", "warning", "info"],
    b: Literal["error", "warning", "info"],
) -> Literal["error", "warning", "info"]:
    return a if _SEVERITY_RANK.get(a, 0) >= _SEVERITY_RANK.get(b, 0) else b


def _merge_reasons(existing: list[str], incoming: str) -> list[str]:
    cleaned = (incoming or "").strip()
    if not cleaned:
        return existing
    for part in existing:
        if cleaned == part or cleaned in part:
            return existing
    filtered = [part for part in existing if part not in cleaned]
    filtered.append(cleaned)
    return filtered


def _merge_rule_codes(existing: list[str], incoming: str) -> list[str]:
    for raw in (incoming or "").split(","):
        code = raw.strip()
        if code and code not in existing:
            existing.append(code)
    return existing


def _canonical_edit_key(issue: DraftIssue) -> tuple[int, int, str, str] | None:
    """Return minimal ``(start, end, orig_core, sugg_core)`` by trimming identical prefix/suffix."""
    if issue.is_paragraph_level or not issue.original_text or not issue.suggested_text:
        return None
    orig = issue.original_text
    sugg = issue.suggested_text
    if issue.end_offset - issue.start_offset != len(orig):
        return None
    o_len = len(orig)
    s_len = len(sugg)
    prefix = 0
    max_prefix = min(o_len, s_len)
    while prefix < max_prefix and orig[prefix] == sugg[prefix]:
        prefix += 1
    suffix = 0
    max_suffix = min(o_len - prefix, s_len - prefix)
    while (
        suffix < max_suffix
        and orig[o_len - 1 - suffix] == sugg[s_len - 1 - suffix]
    ):
        suffix += 1
    return (
        issue.start_offset + prefix,
        issue.end_offset - suffix,
        orig[prefix : o_len - suffix],
        sugg[prefix : s_len - suffix],
    )


@dataclass
class _IssueCluster:
    issue: DraftIssue
    channels: set[str] = field(default_factory=set)
    anchor_priority: int = 0
    reasons: list[str] = field(default_factory=list)
    rule_codes: list[str] = field(default_factory=list)

    @classmethod
    def from_issue(cls, issue: DraftIssue) -> _IssueCluster:
        copied = issue.model_copy(deep=True)
        reasons = _merge_reasons([], copied.reason)
        rule_codes = _merge_rule_codes([], copied.rule_code)
        return cls(
            issue=copied,
            channels=_issue_channels(copied),
            anchor_priority=_issue_anchor_priority(copied),
            reasons=reasons,
            rule_codes=rule_codes,
        )

    def can_merge(self, other: DraftIssue) -> bool:
        rep = self.issue
        if rep.block_id != other.block_id:
            return False
        if rep.is_paragraph_level != other.is_paragraph_level:
            return False

        if rep.is_paragraph_level:
            if rep.suggested_text or other.suggested_text:
                return rep.suggested_text == other.suggested_text
            return rep.category == other.category

        if not _spans_overlap(rep.start_offset, rep.end_offset, other.start_offset, other.end_offset):
            return False

        if rep.suggested_text or other.suggested_text:
            if rep.suggested_text == other.suggested_text:
                return True
            rep_edit = _canonical_edit_key(rep)
            other_edit = _canonical_edit_key(other)
            return rep_edit is not None and other_edit is not None and rep_edit == other_edit

        return (
            rep.start_offset == other.start_offset
            and rep.end_offset == other.end_offset
            and rep.category == other.category
        )

    def absorb(self, other: DraftIssue) -> None:
        rep = self.issue
        self.channels.update(_issue_channels(other))
        self.reasons = _merge_reasons(self.reasons, other.reason)
        self.rule_codes = _merge_rule_codes(self.rule_codes, other.rule_code)

        # Keep narrower/more deterministic character anchor (and paired suggestion) atomically.
        other_priority = _issue_anchor_priority(other)
        if not rep.is_paragraph_level:
            rep_len = max(0, rep.end_offset - rep.start_offset)
            other_len = max(0, other.end_offset - other.start_offset)
            other_has_better_anchor = (
                other_len < rep_len
                or (other_len == rep_len and other_priority > self.anchor_priority)
            )
            if other_has_better_anchor:
                rep.start_offset = other.start_offset
                rep.end_offset = other.end_offset
                rep.original_text = other.original_text
                rep.suggested_text = other.suggested_text
                self.anchor_priority = other_priority

        if len(self.channels) > 1 or "hybrid" in self.channels:
            rep.source = "hybrid"
        else:
            rep.source = other.source

        rep.confidence = round(min(0.99, max(rep.confidence, other.confidence) + 0.1), 4)
        rep.severity = _pick_higher_severity(rep.severity, other.severity)
        if rep.category == "general" and other.category and other.category != "general":
            rep.category = other.category
        rep.reason = "；".join(self.reasons)
        rep.rule_code = ",".join(self.rule_codes)


def merge_issues(issues: list[DraftIssue]) -> list[DraftIssue]:
    """Deduplicate and cross-layer merge draft issues without mutating inputs.

    Rules:
    - Issues in different blocks never merge.
    - Same-block overlapping character spans (or matching paragraph-level issues)
      with agreeing ``suggested_text`` merge into one issue:
        - Distinct sources (including Layer 1 lexicon + Layer 1.5 ``offline_csc_homophone``)
          combine into ``source="hybrid"``; identical channels preserve the original source label.
        - Confidence is boosted via ``min(0.99, max(c1, c2) + 0.1)``.
        - Reasons are deduplicated and joined cleanly; highest severity wins.
    - Same-block overlapping issues with conflicting ``suggested_text`` are both
      preserved with their distinct ``source`` labels.
    """
    if not issues:
        return []

    block_order: list[str] = []
    clusters_by_block: dict[str, list[_IssueCluster]] = {}

    for issue in issues:
        block_id = issue.block_id
        if block_id not in clusters_by_block:
            block_order.append(block_id)
            clusters_by_block[block_id] = []

        block_clusters = clusters_by_block[block_id]
        merged = False
        for cluster in block_clusters:
            if cluster.can_merge(issue):
                cluster.absorb(issue)
                merged = True
                break
        if not merged:
            block_clusters.append(_IssueCluster.from_issue(issue))

    result: list[DraftIssue] = []
    for block_id in block_order:
        block_issues = [cluster.issue for cluster in clusters_by_block[block_id]]
        block_issues.sort(key=lambda item: (item.start_offset, item.end_offset, item.is_paragraph_level))
        result.extend(block_issues)
    return result
