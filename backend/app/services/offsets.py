from __future__ import annotations

import difflib
from datetime import datetime, timezone
import uuid
from typing import Any

from app.models.schemas import DocumentBlock, EditOperation, ProtectedSpan, ReviewIssue


class BlockReadOnlyError(ValueError):
    """Raised when editing a read-only block or a range overlapping protected spans."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _new_op_id() -> str:
    return f"op_{uuid.uuid4().hex[:12]}"


def _range_overlaps_span(edit_start: int, edit_end: int, span_start: int, span_end: int) -> bool:
    if span_end <= span_start:
        return False
    if edit_start == edit_end:
        # Pure insertion strictly inside [span_start, span_end) splits the protected span;
        # inserting right at span_start (before) or span_end (after) is safe.
        return span_start < edit_start < span_end
    return edit_start < span_end and edit_end > span_start


def _opcode_overlaps_ranges(
    tag: str,
    i1: int,
    i2: int,
    protected_ranges: list[tuple[int, int]],
) -> bool:
    for span_start, span_end in protected_ranges:
        if span_end <= span_start:
            continue
        if tag in ("replace", "delete"):
            if i1 < span_end and i2 > span_start:
                return True
        elif tag == "insert":
            if span_start < i1 < span_end:
                return True
    return False


def canonicalize_diff_opcodes(
    old_text: str,
    new_text: str,
    opcodes: list[tuple[str, int, int, int, int]],
    protected_ranges: list[tuple[int, int]],
) -> list[tuple[str, int, int, int, int]]:
    """Slide ambiguous delete/insert opcodes across identical adjacent chars out of protected spans."""
    if not protected_ranges:
        return list(opcodes)

    ops: list[list[Any]] = [[tag, i1, i2, j1, j2] for tag, i1, i2, j1, j2 in opcodes]
    idx = 0
    while idx < len(ops):
        tag = str(ops[idx][0])
        i1 = int(ops[idx][1])
        i2 = int(ops[idx][2])
        j1 = int(ops[idx][3])
        j2 = int(ops[idx][4])

        if tag not in ("delete", "insert") or not _opcode_overlaps_ranges(
            tag, i1, i2, protected_ranges
        ):
            idx += 1
            continue

        # Find minimal valid left slide within the preceding equal opcode.
        best_left: int | None = None
        if idx > 0 and ops[idx - 1][0] == "equal":
            prev_i1 = int(ops[idx - 1][1])
            max_left = i1 - prev_i1
            cur_i1, cur_i2, cur_j1, cur_j2 = i1, i2, j1, j2
            for step in range(1, max_left + 1):
                if tag == "delete":
                    can_shift = old_text[cur_i1 - 1] == old_text[cur_i2 - 1]
                else:
                    can_shift = old_text[cur_i1 - 1] == new_text[cur_j2 - 1]
                if not can_shift:
                    break
                cur_i1 -= 1
                cur_i2 -= 1
                cur_j1 -= 1
                cur_j2 -= 1
                if not _opcode_overlaps_ranges(tag, cur_i1, cur_i2, protected_ranges):
                    best_left = step
                    break

        # Find minimal valid right slide within the following equal opcode.
        best_right: int | None = None
        if idx + 1 < len(ops) and ops[idx + 1][0] == "equal":
            next_i2 = int(ops[idx + 1][2])
            max_right = next_i2 - i2
            cur_i1, cur_i2, cur_j1, cur_j2 = i1, i2, j1, j2
            for step in range(1, max_right + 1):
                if tag == "delete":
                    can_shift = old_text[cur_i1] == old_text[cur_i2]
                else:
                    can_shift = old_text[cur_i2] == new_text[cur_j1]
                if not can_shift:
                    break
                cur_i1 += 1
                cur_i2 += 1
                cur_j1 += 1
                cur_j2 += 1
                if not _opcode_overlaps_ranges(tag, cur_i1, cur_i2, protected_ranges):
                    best_right = step
                    break

        shift_dir: str | None = None
        shift_steps = 0
        if best_left is not None and (best_right is None or best_left <= best_right):
            shift_dir = "left"
            shift_steps = best_left
        elif best_right is not None:
            shift_dir = "right"
            shift_steps = best_right

        if shift_dir == "left":
            ops[idx - 1][2] = int(ops[idx - 1][2]) - shift_steps
            ops[idx - 1][4] = int(ops[idx - 1][4]) - shift_steps
            ops[idx][1] = i1 - shift_steps
            ops[idx][2] = i2 - shift_steps
            ops[idx][3] = j1 - shift_steps
            ops[idx][4] = j2 - shift_steps
            if idx + 1 < len(ops) and ops[idx + 1][0] == "equal":
                ops[idx + 1][1] = int(ops[idx + 1][1]) - shift_steps
                ops[idx + 1][3] = int(ops[idx + 1][3]) - shift_steps
            else:
                ops.insert(idx + 1, ["equal", i2 - shift_steps, i2, j2 - shift_steps, j2])
            if ops[idx - 1][1] == ops[idx - 1][2]:
                ops.pop(idx - 1)
            else:
                idx += 1
        elif shift_dir == "right":
            if idx > 0 and ops[idx - 1][0] == "equal":
                ops[idx - 1][2] = int(ops[idx - 1][2]) + shift_steps
                ops[idx - 1][4] = int(ops[idx - 1][4]) + shift_steps
                cur_pos = idx
            else:
                ops.insert(idx, ["equal", i1, i1 + shift_steps, j1, j1 + shift_steps])
                cur_pos = idx + 1
            ops[cur_pos][1] = i1 + shift_steps
            ops[cur_pos][2] = i2 + shift_steps
            ops[cur_pos][3] = j1 + shift_steps
            ops[cur_pos][4] = j2 + shift_steps
            ops[cur_pos + 1][1] = int(ops[cur_pos + 1][1]) + shift_steps
            ops[cur_pos + 1][3] = int(ops[cur_pos + 1][3]) + shift_steps
            if ops[cur_pos + 1][1] == ops[cur_pos + 1][2]:
                ops.pop(cur_pos + 1)
            idx = cur_pos + 1
        else:
            idx += 1

    merged: list[tuple[str, int, int, int, int]] = []
    for raw in ops:
        op = (str(raw[0]), int(raw[1]), int(raw[2]), int(raw[3]), int(raw[4]))
        if (
            merged
            and merged[-1][0] == op[0]
            and merged[-1][2] == op[1]
            and merged[-1][4] == op[3]
        ):
            prev = merged[-1]
            merged[-1] = (prev[0], prev[1], op[2], prev[3], op[4])
        else:
            merged.append(op)
    return merged


def plan_manual_edits(
    old_text: str,
    new_text: str,
    protected_spans: list[ProtectedSpan] | None = None,
    *,
    block_id: str = "",
) -> list[tuple[int, int, str]]:
    """Compute minimal edit range(s) from ``old_text`` to ``new_text`` respecting protected spans.

    Returns a list of ``(edit_start, edit_end, replacement)`` tuples ordered so they can be
    applied sequentially via :func:`apply_block_edit` onto ``old_text``.
    Raises :class:`BlockReadOnlyError` if any edit touches a protected span.
    """
    if old_text == new_text:
        return []

    protected_ranges = [
        (ps.start, ps.end) for ps in (protected_spans or []) if ps.start < ps.end
    ]
    matcher = difflib.SequenceMatcher(None, old_text, new_text, autojunk=False)
    opcodes = canonicalize_diff_opcodes(
        old_text, new_text, matcher.get_opcodes(), protected_ranges
    )
    non_equal = [op for op in opcodes if op[0] != "equal"]
    if not non_equal:
        return []

    for tag, i1, i2, _j1, _j2 in non_equal:
        if _opcode_overlaps_ranges(tag, i1, i2, protected_ranges):
            raise BlockReadOnlyError(
                f"Block {block_id or '(unknown)'}: manual edit [{i1}, {i2}) overlaps a protected span."
            )

    if len(non_equal) == 1:
        _tag, i1, i2, j1, j2 = non_equal[0]
        return [(i1, i2, new_text[j1:j2])]

    # Collapse multiple disjoint hunks into a single edit operation unless they straddle
    # an untouched protected span; when straddling a protected span, emit hunks right-to-left.
    bound_start = non_equal[0][1]
    bound_end = non_equal[-1][2]
    bound_overlaps = any(
        _range_overlaps_span(bound_start, bound_end, ps_start, ps_end)
        for ps_start, ps_end in protected_ranges
    )
    if not bound_overlaps:
        return [(bound_start, bound_end, new_text[non_equal[0][3] : non_equal[-1][4]])]

    return [
        (i1, i2, new_text[j1:j2])
        for _tag, i1, i2, j1, j2 in reversed(non_equal)
    ]


def apply_block_edit(
    block: DocumentBlock,
    issues: list[ReviewIssue],
    edit_start: int,
    edit_end: int,
    new_text: str,
    trigger_issue_id: str | None = None,
) -> tuple[DocumentBlock, list[ReviewIssue], EditOperation]:
    """Pure block-scoped dual-coordinate edit engine.

    Never mutates ``block``, ``issues``, ``block.original_text``, or any issue's
    immutable ``orig_start_offset`` / ``orig_end_offset``.
    """
    if not block.editable:
        raise BlockReadOnlyError(
            f"Block {block.block_id} is read-only and cannot be edited."
        )

    before_text = block.text
    if edit_start < 0 or edit_end < edit_start or edit_end > len(before_text):
        raise ValueError(
            f"Edit range [{edit_start}, {edit_end}) is out of bounds for block "
            f"{block.block_id} (len={len(before_text)})."
        )

    for ps in block.protected_spans:
        if _range_overlaps_span(edit_start, edit_end, ps.start, ps.end):
            raise BlockReadOnlyError(
                f"Block {block.block_id}: edit [{edit_start}, {edit_end}) overlaps "
                f"protected span [{ps.start}, {ps.end}) ({ps.kind})."
            )

    after_text = before_text[:edit_start] + new_text + before_text[edit_end:]
    delta = len(new_text) - (edit_end - edit_start)
    after_len = len(after_text)

    before_protected = [ps.model_copy(deep=True) for ps in block.protected_spans]
    after_protected: list[ProtectedSpan] = []
    for ps in before_protected:
        if ps.start >= edit_end:
            after_protected.append(
                ProtectedSpan(start=ps.start + delta, end=ps.end + delta, kind=ps.kind)
            )
        else:
            after_protected.append(ps.model_copy(deep=True))

    updated_block = block.model_copy(deep=True)
    updated_block.text = after_text
    updated_block.protected_spans = after_protected

    updated_issues: list[ReviewIssue] = []
    snapshots_before: list[dict[str, Any]] = []
    snapshots_after: list[dict[str, Any]] = []

    for raw_issue in issues:
        iss = raw_issue.model_copy(deep=True)
        if iss.block_id != block.block_id:
            updated_issues.append(iss)
            continue

        before_snap = {
            "issue_id": iss.issue_id,
            "start_offset": iss.start_offset,
            "end_offset": iss.end_offset,
            "status": iss.status,
        }

        if trigger_issue_id is not None and iss.issue_id == trigger_issue_id:
            iss.status = "accepted"
            iss.start_offset = edit_start
            iss.end_offset = edit_start + len(new_text)
        elif iss.is_paragraph_level:
            iss.start_offset = 0
            iss.end_offset = after_len
        elif iss.start_offset >= edit_end:
            iss.start_offset += delta
            iss.end_offset += delta
        elif iss.end_offset <= edit_start:
            pass
        else:
            # Overlaps [edit_start, edit_end)
            if iss.status == "pending":
                iss.status = "superseded"
            iss.start_offset = min(iss.start_offset, after_len)
            iss.end_offset = max(iss.start_offset, min(iss.end_offset, after_len))

        after_snap = {
            "issue_id": iss.issue_id,
            "start_offset": iss.start_offset,
            "end_offset": iss.end_offset,
            "status": iss.status,
        }
        if after_snap != before_snap:
            snapshots_before.append(before_snap)
            snapshots_after.append(after_snap)

        updated_issues.append(iss)

    edit_op = EditOperation(
        op_id=_new_op_id(),
        session_id="",
        block_id=block.block_id,
        before_text=before_text,
        after_text=after_text,
        edit_start=edit_start,
        edit_end=edit_end,
        new_text=new_text,
        before_protected_spans=before_protected,
        after_protected_spans=after_protected,
        issue_snapshots_before=snapshots_before,
        issue_snapshots_after=snapshots_after,
        trigger_issue_id=trigger_issue_id,
        created_at=_utc_now_iso(),
    )
    return updated_block, updated_issues, edit_op


def _restore_from_snapshots(
    block: DocumentBlock,
    issues: list[ReviewIssue],
    *,
    op_block_id: str,
    target_text: str,
    target_protected_spans: list[ProtectedSpan],
    snapshots: list[dict[str, Any]],
    trans_start: int,
    trans_end: int,
    delta: int,
) -> tuple[DocumentBlock, list[ReviewIssue]]:
    if block.block_id != op_block_id:
        raise ValueError(
            f"EditOperation block_id {op_block_id!r} does not match block {block.block_id!r}."
        )

    restored_block = block.model_copy(deep=True)
    restored_block.text = target_text
    restored_block.protected_spans = [ps.model_copy(deep=True) for ps in target_protected_spans]

    snap_by_id: dict[str, dict[str, Any]] = {
        str(snap["issue_id"]): snap for snap in snapshots
    }
    target_len = len(target_text)

    restored_issues: list[ReviewIssue] = []
    for raw_issue in issues:
        iss = raw_issue.model_copy(deep=True)
        if iss.block_id != op_block_id:
            restored_issues.append(iss)
            continue

        snap = snap_by_id.get(iss.issue_id)
        if snap is not None:
            iss.start_offset = int(snap["start_offset"])
            iss.end_offset = int(snap["end_offset"])
            iss.status = snap["status"]
        elif iss.is_paragraph_level:
            iss.start_offset = 0
            iss.end_offset = target_len
        elif iss.start_offset >= trans_end:
            iss.start_offset = max(0, min(target_len, iss.start_offset + delta))
            iss.end_offset = max(iss.start_offset, min(target_len, iss.end_offset + delta))
        elif iss.end_offset <= trans_start:
            iss.start_offset = max(0, min(target_len, iss.start_offset))
            iss.end_offset = max(iss.start_offset, min(target_len, iss.end_offset))
        else:
            # Un-snapshotted issue created after the edit overlaps the reverted/re-applied span.
            if iss.status == "pending":
                iss.status = "superseded"
            iss.start_offset = max(0, min(iss.start_offset, target_len))
            iss.end_offset = max(iss.start_offset, min(iss.end_offset, target_len))

        restored_issues.append(iss)

    return restored_block, restored_issues


def undo_edit(
    block: DocumentBlock,
    issues: list[ReviewIssue],
    op: EditOperation,
) -> tuple[DocumentBlock, list[ReviewIssue]]:
    """Purely revert ``op`` on ``block`` and ``issues`` without touching orig offsets."""
    inv_start = op.edit_start
    inv_end = op.edit_start + len(op.new_text)
    inv_delta = (op.edit_end - op.edit_start) - len(op.new_text)
    return _restore_from_snapshots(
        block,
        issues,
        op_block_id=op.block_id,
        target_text=op.before_text,
        target_protected_spans=op.before_protected_spans,
        snapshots=op.issue_snapshots_before,
        trans_start=inv_start,
        trans_end=inv_end,
        delta=inv_delta,
    )


def redo_edit(
    block: DocumentBlock,
    issues: list[ReviewIssue],
    op: EditOperation,
) -> tuple[DocumentBlock, list[ReviewIssue]]:
    """Purely re-apply ``op`` on ``block`` and ``issues`` without touching orig offsets."""
    fwd_delta = len(op.new_text) - (op.edit_end - op.edit_start)
    return _restore_from_snapshots(
        block,
        issues,
        op_block_id=op.block_id,
        target_text=op.after_text,
        target_protected_spans=op.after_protected_spans,
        snapshots=op.issue_snapshots_after,
        trans_start=op.edit_start,
        trans_end=op.edit_end,
        delta=fwd_delta,
    )
