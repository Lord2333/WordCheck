from __future__ import annotations

import copy
import difflib
import os
import re
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from lxml import etree

from app.documents.numbering import W, W_NS, _make_xml_parser
from app.models.schemas import DocumentBlock, ReviewIssue

XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

COMMENTS_PART_NAME = "/word/comments.xml"
COMMENTS_ZIP_PATH = "word/comments.xml"
COMMENTS_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"
)
COMMENTS_REL_TYPE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments"
)
DOC_RELS_ZIP_PATH = "word/_rels/document.xml.rels"

DEFAULT_COMMENT_AUTHOR = "技术报告检验工作台"

# Illegal XML 1.0 control characters (keep \t, \n, \r).
_INVALID_XML_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_CATEGORY_LABELS: dict[str, str] = {
    "typo": "错别字",
    "confused_concept": "易混概念",
    "deprecated_term": "不规范术语",
    "numbering": "编号规范",
    "cross_ref": "交叉引用",
    "term_consistency": "术语一致",
    "unit": "工程单位",
    "punctuation": "标点格式",
    "grammar": "语病/表达",
    "logic": "逻辑一致性",
    "general": "通用审校",
}
_SEVERITY_LABELS: dict[str, str] = {
    "error": "错误",
    "warning": "警告",
    "info": "提示",
}
_SOURCE_LABELS: dict[str, str] = {
    "lexicon": "本地词库",
    "hard_rule": "硬规范",
    "llm": "大模型",
    "hybrid": "双源确认",
}
_STATUS_LABELS: dict[str, str] = {
    "pending": "待处理",
    "accepted": "已采纳",
    "ignored": "已忽略",
    "superseded": "已覆盖",
}


class ProtectedSpanEditError(ValueError):
    """Raised when an attempted .docx writeback overlaps a Word field or protected span."""


@dataclass
class _RunSpan:
    run_elem: etree._Element
    orig_start: int
    orig_end: int
    is_inside_field: bool
    orig_text: str
    current_text: str
    in_revision: bool = False
    has_fld_char: bool = False


@dataclass(frozen=True)
class _FieldSpan:
    start: int
    end: int
    begin_elem: etree._Element
    end_elem: etree._Element


@dataclass
class _FieldFrame:
    state: str  # "instr" | "result"
    begin_elem: etree._Element
    start: int | None = None


@dataclass
class _ParagraphAnalysis:
    text: str
    run_spans: list[_RunSpan]
    field_spans: list[_FieldSpan]
    has_revision: bool


def _w_attr(elem: etree._Element, name: str) -> str | None:
    return elem.get(f"{W}{name}")


def _sanitize_xml_text(value: str) -> str:
    return _INVALID_XML_CTRL_RE.sub("", value)


def _is_soft_break(elem: etree._Element) -> bool:
    if elem.tag != f"{W}br":
        return False
    return _w_attr(elem, "type") not in ("page", "column")


def _is_text_bearing_child(elem: etree._Element) -> bool:
    tag = elem.tag
    if tag in (f"{W}t", f"{W}tab", f"{W}cr", f"{W}noBreakHyphen"):
        return True
    return _is_soft_break(elem)


class _ParagraphAnalyzer:
    """Walks a <w:p> identically to docx_parser._ParagraphExtractor to map chars to runs/fields."""

    def __init__(self) -> None:
        self._parts: list[str] = []
        self._length: int = 0
        self._run_spans: list[_RunSpan] = []
        self._field_spans: list[_FieldSpan] = []
        self._has_revision: bool = False
        self._field_stack: list[_FieldFrame] = []
        self._in_simple_field: bool = False
        self._in_revision: bool = False

    def _can_emit(self) -> bool:
        return all(frame.state == "result" for frame in self._field_stack)

    def _process_run(self, r_elem: etree._Element) -> None:
        run_start = self._length
        run_parts: list[str] = []
        run_inside_field = False
        has_fld_char = False

        for child in r_elem:
            tag = child.tag
            if tag == f"{W}rPr" or tag in (f"{W}instrText", f"{W}delText", f"{W}delInstrText"):
                continue
            if tag == f"{W}fldChar":
                has_fld_char = True
                fld_type = _w_attr(child, "fldCharType")
                if fld_type == "begin":
                    self._field_stack.append(_FieldFrame(state="instr", begin_elem=r_elem))
                elif fld_type == "separate":
                    if self._field_stack:
                        self._field_stack[-1].state = "result"
                        if len(self._field_stack) == 1:
                            self._field_stack[0].start = self._length
                elif fld_type == "end":
                    if self._field_stack:
                        frame = self._field_stack.pop()
                        if (
                            not self._field_stack
                            and not self._in_simple_field
                            and frame.start is not None
                            and self._length > frame.start
                        ):
                            self._field_spans.append(
                                _FieldSpan(
                                    start=frame.start,
                                    end=self._length,
                                    begin_elem=frame.begin_elem,
                                    end_elem=r_elem,
                                )
                            )
            elif tag == f"{W}t":
                if child.text and self._can_emit():
                    if self._field_stack or self._in_simple_field:
                        run_inside_field = True
                    run_parts.append(child.text)
                    self._parts.append(child.text)
                    self._length += len(child.text)
            elif tag == f"{W}tab":
                if self._can_emit():
                    if self._field_stack or self._in_simple_field:
                        run_inside_field = True
                    run_parts.append("\t")
                    self._parts.append("\t")
                    self._length += 1
            elif tag == f"{W}br":
                if _is_soft_break(child) and self._can_emit():
                    if self._field_stack or self._in_simple_field:
                        run_inside_field = True
                    run_parts.append("\n")
                    self._parts.append("\n")
                    self._length += 1
            elif tag == f"{W}cr":
                if self._can_emit():
                    if self._field_stack or self._in_simple_field:
                        run_inside_field = True
                    run_parts.append("\n")
                    self._parts.append("\n")
                    self._length += 1
            elif tag == f"{W}noBreakHyphen":
                if self._can_emit():
                    if self._field_stack or self._in_simple_field:
                        run_inside_field = True
                    run_parts.append("-")
                    self._parts.append("-")
                    self._length += 1

        if run_parts:
            run_text = "".join(run_parts)
            self._run_spans.append(
                _RunSpan(
                    run_elem=r_elem,
                    orig_start=run_start,
                    orig_end=self._length,
                    is_inside_field=run_inside_field or has_fld_char,
                    orig_text=run_text,
                    current_text=run_text,
                    in_revision=self._in_revision,
                    has_fld_char=has_fld_char,
                )
            )

    def _walk_children(self, container: etree._Element) -> None:
        for child in container:
            tag = child.tag
            if tag == f"{W}pPr":
                if (
                    child.find(f".//{W}ins") is not None
                    or child.find(f".//{W}del") is not None
                    or child.find(f".//{W}moveFrom") is not None
                    or child.find(f".//{W}moveTo") is not None
                ):
                    self._has_revision = True
                continue
            if tag == f"{W}r":
                self._process_run(child)
            elif tag == f"{W}fldSimple":
                is_outer = not self._field_stack and not self._in_simple_field
                start = self._length
                prev_simple = self._in_simple_field
                self._in_simple_field = True
                try:
                    self._walk_children(child)
                finally:
                    self._in_simple_field = prev_simple
                if is_outer and self._length > start:
                    self._field_spans.append(
                        _FieldSpan(
                            start=start,
                            end=self._length,
                            begin_elem=child,
                            end_elem=child,
                        )
                    )
            elif tag in (f"{W}ins", f"{W}moveTo"):
                self._has_revision = True
                prev_rev = self._in_revision
                self._in_revision = True
                try:
                    self._walk_children(child)
                finally:
                    self._in_revision = prev_rev
            elif tag in (f"{W}del", f"{W}moveFrom"):
                self._has_revision = True
                continue
            elif tag == f"{W}sdt":
                sdt_content = child.find(f"{W}sdtContent")
                if sdt_content is not None:
                    self._walk_children(sdt_content)
            elif tag in (
                f"{W}hyperlink",
                f"{W}smartTag",
                f"{W}sdtContent",
                f"{W}customXml",
                f"{W}dir",
                f"{W}bdo",
            ):
                self._walk_children(child)

    def analyze(self, p_elem: etree._Element) -> _ParagraphAnalysis:
        self._walk_children(p_elem)
        if (
            self._field_stack
            and not self._in_simple_field
            and self._field_stack[0].start is not None
            and self._length > self._field_stack[0].start
        ):
            frame = self._field_stack[0]
            end_elem = self._run_spans[-1].run_elem if self._run_spans else frame.begin_elem
            self._field_spans.append(
                _FieldSpan(
                    start=frame.start,
                    end=self._length,
                    begin_elem=frame.begin_elem,
                    end_elem=end_elem,
                )
            )
        return _ParagraphAnalysis(
            text="".join(self._parts),
            run_spans=self._run_spans,
            field_spans=self._field_spans,
            has_revision=self._has_revision,
        )


def _analyze_paragraph(p_elem: etree._Element) -> _ParagraphAnalysis:
    return _ParagraphAnalyzer().analyze(p_elem)


def _locate_paragraph(
    body_paras: list[etree._Element],
    body_tables: list[etree._Element],
    source_meta: dict[str, object],
) -> etree._Element | None:
    if not source_meta:
        return None
    if "table_idx" in source_meta:
        try:
            t_idx = int(source_meta["table_idx"])  # type: ignore[arg-type]
            r_idx = int(source_meta["row_idx"])  # type: ignore[arg-type]
            c_idx = int(source_meta["col_idx"])  # type: ignore[arg-type]
            p_idx = int(source_meta["para_idx"])  # type: ignore[arg-type]
        except (KeyError, TypeError, ValueError):
            return None
        if not (0 <= t_idx < len(body_tables)):
            return None
        trs = body_tables[t_idx].findall(f"{W}tr")
        if not (0 <= r_idx < len(trs)):
            return None
        tcs = trs[r_idx].findall(f"{W}tc")
        if not (0 <= c_idx < len(tcs)):
            return None
        ps = tcs[c_idx].findall(f"{W}p")
        if not (0 <= p_idx < len(ps)):
            return None
        return ps[p_idx]

    if "para_idx" in source_meta:
        try:
            para_idx = int(source_meta["para_idx"])  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
        if 0 <= para_idx < len(body_paras):
            return body_paras[para_idx]
    return None


def _make_text_nodes(text: str) -> list[etree._Element]:
    """Convert plain text (possibly containing \\t or \\n) into OOXML run child elements."""
    if not text:
        return []
    clean = _sanitize_xml_text(text)
    nodes: list[etree._Element] = []
    buf: list[str] = []

    def flush() -> None:
        if buf:
            t_elem = etree.Element(f"{W}t")
            t_elem.set(XML_SPACE, "preserve")
            t_elem.text = "".join(buf)
            nodes.append(t_elem)
            buf.clear()

    for ch in clean:
        if ch == "\t":
            flush()
            nodes.append(etree.Element(f"{W}tab"))
        elif ch == "\n":
            flush()
            nodes.append(etree.Element(f"{W}br"))
        else:
            buf.append(ch)
    flush()
    return nodes


def _set_run_text(run_elem: etree._Element, new_text: str) -> None:
    """Replace text-bearing children of a <w:r> while preserving <w:rPr> and non-text nodes."""
    insert_pos: int | None = None
    to_remove: list[etree._Element] = []
    for idx, child in enumerate(run_elem):
        if _is_text_bearing_child(child):
            if insert_pos is None:
                insert_pos = idx
            to_remove.append(child)

    for child in to_remove:
        run_elem.remove(child)

    if insert_pos is None:
        insert_pos = 1 if (len(run_elem) > 0 and run_elem[0].tag == f"{W}rPr") else 0
    else:
        insert_pos = min(insert_pos, len(run_elem))

    for offset, node in enumerate(_make_text_nodes(new_text)):
        run_elem.insert(insert_pos + offset, node)


def _create_plain_run(text: str) -> etree._Element:
    run_elem = etree.Element(f"{W}r")
    for node in _make_text_nodes(text):
        run_elem.append(node)
    return run_elem


def _opcode_overlaps_span(tag: str, i1: int, i2: int, span_start: int, span_end: int) -> bool:
    if span_end <= span_start:
        return False
    if tag in ("replace", "delete"):
        return i1 < span_end and i2 > span_start
    if tag == "insert":
        return span_start < i1 < span_end
    return False


def _collect_xml_field_ranges(analysis: _ParagraphAnalysis) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = [(fs.start, fs.end) for fs in analysis.field_spans]
    for rs in analysis.run_spans:
        if rs.is_inside_field:
            ranges.append((rs.orig_start, rs.orig_end))
    return ranges


def _overlaps_any_span(
    tag: str, i1: int, i2: int, protected_ranges: list[tuple[int, int]]
) -> bool:
    return any(
        _opcode_overlaps_span(tag, i1, i2, span_start, span_end)
        for span_start, span_end in protected_ranges
    )


def _canonicalize_opcodes_for_protected_spans(
    xml_text: str,
    target_text: str,
    opcodes: list[tuple[str, int, int, int, int]],
    protected_ranges: list[tuple[int, int]],
) -> list[tuple[str, int, int, int, int]]:
    """Slide ambiguous delete/insert opcodes across identical adjacent chars out of protected spans."""
    if not protected_ranges:
        return opcodes

    ops: list[list[object]] = [[tag, i1, i2, j1, j2] for tag, i1, i2, j1, j2 in opcodes]
    idx = 0
    while idx < len(ops):
        tag = str(ops[idx][0])
        i1 = int(ops[idx][1])  # type: ignore[arg-type]
        i2 = int(ops[idx][2])  # type: ignore[arg-type]
        j1 = int(ops[idx][3])  # type: ignore[arg-type]
        j2 = int(ops[idx][4])  # type: ignore[arg-type]

        if tag not in ("delete", "insert") or not _overlaps_any_span(
            tag, i1, i2, protected_ranges
        ):
            idx += 1
            continue

        # Find the minimal valid left slide within the preceding equal opcode.
        best_left: int | None = None
        if idx > 0 and ops[idx - 1][0] == "equal":
            prev_i1 = int(ops[idx - 1][1])  # type: ignore[arg-type]
            max_left = i1 - prev_i1
            cur_i1, cur_i2, cur_j1, cur_j2 = i1, i2, j1, j2
            for step in range(1, max_left + 1):
                if tag == "delete":
                    can_shift = xml_text[cur_i1 - 1] == xml_text[cur_i2 - 1]
                else:
                    can_shift = xml_text[cur_i1 - 1] == target_text[cur_j2 - 1]
                if not can_shift:
                    break
                cur_i1 -= 1
                cur_i2 -= 1
                cur_j1 -= 1
                cur_j2 -= 1
                if not _overlaps_any_span(tag, cur_i1, cur_i2, protected_ranges):
                    best_left = step
                    break

        # Find the minimal valid right slide within the following equal opcode.
        best_right: int | None = None
        if idx + 1 < len(ops) and ops[idx + 1][0] == "equal":
            next_i2 = int(ops[idx + 1][2])  # type: ignore[arg-type]
            max_right = next_i2 - i2
            cur_i1, cur_i2, cur_j1, cur_j2 = i1, i2, j1, j2
            for step in range(1, max_right + 1):
                if tag == "delete":
                    can_shift = xml_text[cur_i1] == xml_text[cur_i2]
                else:
                    can_shift = xml_text[cur_i2] == target_text[cur_j1]
                if not can_shift:
                    break
                cur_i1 += 1
                cur_i2 += 1
                cur_j1 += 1
                cur_j2 += 1
                if not _overlaps_any_span(tag, cur_i1, cur_i2, protected_ranges):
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
            ops[idx - 1][2] = int(ops[idx - 1][2]) - shift_steps  # type: ignore[arg-type]
            ops[idx - 1][4] = int(ops[idx - 1][4]) - shift_steps  # type: ignore[arg-type]
            ops[idx][1] = i1 - shift_steps
            ops[idx][2] = i2 - shift_steps
            ops[idx][3] = j1 - shift_steps
            ops[idx][4] = j2 - shift_steps
            if idx + 1 < len(ops) and ops[idx + 1][0] == "equal":
                ops[idx + 1][1] = int(ops[idx + 1][1]) - shift_steps  # type: ignore[arg-type]
                ops[idx + 1][3] = int(ops[idx + 1][3]) - shift_steps  # type: ignore[arg-type]
            else:
                ops.insert(idx + 1, ["equal", i2 - shift_steps, i2, j2 - shift_steps, j2])
            if ops[idx - 1][1] == ops[idx - 1][2]:
                ops.pop(idx - 1)
            else:
                idx += 1
        elif shift_dir == "right":
            if idx > 0 and ops[idx - 1][0] == "equal":
                ops[idx - 1][2] = int(ops[idx - 1][2]) + shift_steps  # type: ignore[arg-type]
                ops[idx - 1][4] = int(ops[idx - 1][4]) + shift_steps  # type: ignore[arg-type]
                cur_pos = idx
            else:
                ops.insert(idx, ["equal", i1, i1 + shift_steps, j1, j1 + shift_steps])
                cur_pos = idx + 1
            ops[cur_pos][1] = i1 + shift_steps
            ops[cur_pos][2] = i2 + shift_steps
            ops[cur_pos][3] = j1 + shift_steps
            ops[cur_pos][4] = j2 + shift_steps
            ops[cur_pos + 1][1] = int(ops[cur_pos + 1][1]) + shift_steps  # type: ignore[arg-type]
            ops[cur_pos + 1][3] = int(ops[cur_pos + 1][3]) + shift_steps  # type: ignore[arg-type]
            if ops[cur_pos + 1][1] == ops[cur_pos + 1][2]:
                ops.pop(cur_pos + 1)
            idx = cur_pos + 1
        else:
            idx += 1

    merged: list[tuple[str, int, int, int, int]] = []
    for raw in ops:
        op = (
            str(raw[0]),
            int(raw[1]),  # type: ignore[arg-type]
            int(raw[2]),  # type: ignore[arg-type]
            int(raw[3]),  # type: ignore[arg-type]
            int(raw[4]),  # type: ignore[arg-type]
        )
        if merged and merged[-1][0] == op[0] and merged[-1][2] == op[1] and merged[-1][4] == op[3]:
            prev = merged[-1]
            merged[-1] = (prev[0], prev[1], op[2], prev[3], op[4])
        else:
            merged.append(op)
    return merged


def _validate_edits_against_protected_spans(
    block: DocumentBlock,
    analysis: _ParagraphAnalysis,
    opcodes: list[tuple[str, int, int, int, int]],
) -> None:
    non_equal = [op for op in opcodes if op[0] != "equal"]
    if not non_equal:
        return

    # 1. Check against ground-truth XML field spans and field runs.
    xml_field_ranges = _collect_xml_field_ranges(analysis)

    for tag, i1, i2, _j1, _j2 in non_equal:
        for fs_start, fs_end in xml_field_ranges:
            if _opcode_overlaps_span(tag, i1, i2, fs_start, fs_end):
                raise ProtectedSpanEditError(
                    f"Block {block.block_id}: edit [{i1}, {i2}) overlaps protected Word field "
                    f"[{fs_start}, {fs_end})."
                )

    # 2. Check against block.protected_spans, accounting for live-coordinate shifts of XML fields.
    if not block.protected_spans:
        return

    equal_ops = [op for op in opcodes if op[0] == "equal"]
    known_field_coords: set[tuple[int, int]] = set(xml_field_ranges)
    for fs_start, fs_end in xml_field_ranges:
        for _tag, eq_i1, eq_i2, eq_j1, _eq_j2 in equal_ops:
            if eq_i1 <= fs_start and fs_end <= eq_i2:
                delta = eq_j1 - eq_i1
                known_field_coords.add((fs_start + delta, fs_end + delta))
                break

    for ps in block.protected_spans:
        if (ps.start, ps.end) in known_field_coords:
            continue
        for tag, i1, i2, _j1, _j2 in non_equal:
            if _opcode_overlaps_span(tag, i1, i2, ps.start, ps.end):
                raise ProtectedSpanEditError(
                    f"Block {block.block_id}: edit [{i1}, {i2}) overlaps protected span "
                    f"[{ps.start}, {ps.end}) ({ps.kind})."
                )


def _insert_text_outside_fields(
    p_elem: etree._Element,
    analysis: _ParagraphAnalysis,
    pos: int,
    text: str,
) -> None:
    """Insert pure text at offset `pos` without touching any field run."""
    if not text:
        return

    # 1. Strictly inside a non-field run
    for rs in analysis.run_spans:
        if not rs.is_inside_field and rs.orig_start < pos < rs.orig_end:
            local = pos - rs.orig_start
            rs.current_text = rs.current_text[:local] + text + rs.current_text[local:]
            return

    # 2. Immediately at the end of a non-field run
    for rs in reversed(analysis.run_spans):
        if not rs.is_inside_field and rs.orig_end == pos:
            rs.current_text = rs.current_text + text
            return

    # 3. Immediately at the start of a non-field run
    for rs in analysis.run_spans:
        if not rs.is_inside_field and rs.orig_start == pos:
            rs.current_text = text + rs.current_text
            return

    # 4. At a field boundary with no adjacent non-field run (leading/trailing/between fields)
    new_run = _create_plain_run(text)
    for fs in analysis.field_spans:
        if fs.start == pos:
            parent = fs.begin_elem.getparent()
            if parent is not None:
                parent.insert(parent.index(fs.begin_elem), new_run)
                return
    for fs in reversed(analysis.field_spans):
        if fs.end == pos:
            parent = fs.end_elem.getparent()
            if parent is not None:
                parent.insert(parent.index(fs.end_elem) + 1, new_run)
                return

    # 5. Paragraph had no text runs at all
    p_elem.append(new_run)


def _apply_block_edits_to_paragraph(p_elem: etree._Element, block: DocumentBlock) -> bool:
    """Apply Mode 1 text edits from `block` onto `p_elem`. Returns True if XML was modified."""
    analysis = _analyze_paragraph(p_elem)
    if not block.editable or analysis.has_revision:
        return False

    xml_text = analysis.text
    target_text = block.text
    if target_text == xml_text:
        return False

    matcher = difflib.SequenceMatcher(None, xml_text, target_text, autojunk=False)
    raw_opcodes = matcher.get_opcodes()
    canonical_ranges = _collect_xml_field_ranges(analysis) or [
        (ps.start, ps.end) for ps in block.protected_spans
    ]
    opcodes = _canonicalize_opcodes_for_protected_spans(
        xml_text, target_text, raw_opcodes, canonical_ranges
    )
    _validate_edits_against_protected_spans(block, analysis, opcodes)

    non_equal = [op for op in opcodes if op[0] != "equal"]
    if not non_equal:
        return False

    for tag, i1, i2, j1, j2 in reversed(non_equal):
        replacement = target_text[j1:j2]
        if tag == "insert":
            _insert_text_outside_fields(p_elem, analysis, i1, replacement)
            continue

        # replace or delete over [i1, i2)
        hit_runs = [
            rs
            for rs in analysis.run_spans
            if rs.orig_start < i2 and rs.orig_end > i1
        ]
        if not hit_runs:
            _insert_text_outside_fields(p_elem, analysis, i1, replacement)
            continue

        # Safety net: none of the hit runs may be inside a field
        for rs in hit_runs:
            if rs.is_inside_field:
                raise ProtectedSpanEditError(
                    f"Block {block.block_id}: edit [{i1}, {i2}) intersects a protected field run."
                )

        if len(hit_runs) == 1:
            rs = hit_runs[0]
            local_start = max(0, i1 - rs.orig_start)
            local_end = max(local_start, i2 - rs.orig_start)
            rs.current_text = (
                rs.current_text[:local_start] + replacement + rs.current_text[local_end:]
            )
        else:
            first_rs = hit_runs[0]
            last_rs = hit_runs[-1]
            local_start = max(0, i1 - first_rs.orig_start)
            first_rs.current_text = first_rs.current_text[:local_start] + replacement

            for mid_rs in hit_runs[1:-1]:
                mid_rs.current_text = ""

            local_end = max(0, i2 - last_rs.orig_start)
            last_rs.current_text = last_rs.current_text[local_end:]

    for rs in analysis.run_spans:
        if rs.current_text != rs.orig_text:
            _set_run_text(rs.run_elem, rs.current_text)

    return True


def _split_run_at_offset(
    run_elem: etree._Element, local_offset: int
) -> tuple[etree._Element, etree._Element]:
    """Split a non-field <w:r> at `local_offset`, cloning <w:rPr> and preserving xml:space."""
    right_run = etree.Element(f"{W}r")
    for attr_name, attr_val in run_elem.attrib.items():
        right_run.set(attr_name, attr_val)

    r_pr = run_elem.find(f"{W}rPr")
    if r_pr is not None:
        right_run.append(copy.deepcopy(r_pr))

    consumed = 0
    children = [c for c in run_elem if c.tag != f"{W}rPr"]
    for child in children:
        tag = child.tag
        if tag == f"{W}t":
            text = child.text or ""
            seg_len = len(text)
            if consumed + seg_len <= local_offset:
                consumed += seg_len
                continue
            if consumed >= local_offset:
                run_elem.remove(child)
                right_run.append(child)
                consumed += seg_len
                continue
            cut = local_offset - consumed
            child.text = text[:cut]
            child.set(XML_SPACE, "preserve")
            right_t = etree.Element(f"{W}t")
            right_t.set(XML_SPACE, "preserve")
            right_t.text = text[cut:]
            right_run.append(right_t)
            consumed += seg_len
        elif tag in (f"{W}tab", f"{W}cr", f"{W}noBreakHyphen") or _is_soft_break(child):
            if consumed >= local_offset:
                run_elem.remove(child)
                right_run.append(child)
            consumed += 1
        else:
            if consumed >= local_offset:
                run_elem.remove(child)
                right_run.append(child)

    parent = run_elem.getparent()
    if parent is None:
        raise RuntimeError("Cannot split a detached <w:r> element.")
    parent.insert(parent.index(run_elem) + 1, right_run)
    return run_elem, right_run


def _insert_comment_markers_around_runs(
    start_run: etree._Element,
    end_run: etree._Element,
    comment_id: int,
) -> None:
    cid = str(comment_id)
    start_parent = start_run.getparent()
    end_parent = end_run.getparent()
    if start_parent is None or end_parent is None:
        raise RuntimeError("Cannot anchor comment on detached run element.")

    range_start = etree.Element(f"{W}commentRangeStart")
    range_start.set(f"{W}id", cid)
    start_parent.insert(start_parent.index(start_run), range_start)

    range_end = etree.Element(f"{W}commentRangeEnd")
    range_end.set(f"{W}id", cid)
    ref_run = etree.Element(f"{W}r")
    ref_elem = etree.SubElement(ref_run, f"{W}commentReference")
    ref_elem.set(f"{W}id", cid)

    end_idx = end_parent.index(end_run)
    end_parent.insert(end_idx + 1, range_end)
    end_parent.insert(end_idx + 2, ref_run)


def _insert_paragraph_level_comment_markers(
    p_elem: etree._Element,
    analysis: _ParagraphAnalysis,
    comment_id: int,
) -> None:
    """Anchor a comment to the paragraph safely outside all field structures and revisions."""
    if not analysis.has_revision:
        non_field_runs = [rs for rs in analysis.run_spans if not rs.is_inside_field]
        if non_field_runs:
            _insert_comment_markers_around_runs(
                non_field_runs[0].run_elem,
                non_field_runs[-1].run_elem,
                comment_id,
            )
            return

    # Fallback directly on <w:p> (after <w:pPr> .. end of <w:p>), strictly outside fields/revisions.
    cid = str(comment_id)
    insert_idx = 1 if (len(p_elem) > 0 and p_elem[0].tag == f"{W}pPr") else 0
    range_start = etree.Element(f"{W}commentRangeStart")
    range_start.set(f"{W}id", cid)
    p_elem.insert(insert_idx, range_start)

    range_end = etree.Element(f"{W}commentRangeEnd")
    range_end.set(f"{W}id", cid)
    ref_run = etree.Element(f"{W}r")
    ref_elem = etree.SubElement(ref_run, f"{W}commentReference")
    ref_elem.set(f"{W}id", cid)
    p_elem.append(range_end)
    p_elem.append(ref_run)


def _attach_comment_to_paragraph(
    p_elem: etree._Element,
    start_offset: int | None,
    end_offset: int | None,
    is_paragraph_level: bool,
    comment_id: int,
) -> None:
    analysis = _analyze_paragraph(p_elem)
    para_len = len(analysis.text)

    use_paragraph_fallback = (
        is_paragraph_level
        or analysis.has_revision
        or start_offset is None
        or end_offset is None
        or start_offset < 0
        or end_offset <= start_offset
        or end_offset > para_len
    )

    if not use_paragraph_fallback:
        assert start_offset is not None and end_offset is not None
        # Fall back to paragraph anchor if target range touches any field span or field run.
        for fs in analysis.field_spans:
            if start_offset < fs.end and end_offset > fs.start:
                use_paragraph_fallback = True
                break
        if not use_paragraph_fallback:
            for rs in analysis.run_spans:
                if rs.is_inside_field and start_offset < rs.orig_end and end_offset > rs.orig_start:
                    use_paragraph_fallback = True
                    break

    if use_paragraph_fallback:
        _insert_paragraph_level_comment_markers(p_elem, analysis, comment_id)
        return

    assert start_offset is not None and end_offset is not None
    hit_runs = [
        rs
        for rs in analysis.run_spans
        if rs.orig_start < end_offset and rs.orig_end > start_offset
    ]
    if not hit_runs or any(rs.is_inside_field or rs.has_fld_char for rs in hit_runs):
        _insert_paragraph_level_comment_markers(p_elem, analysis, comment_id)
        return

    first_rs = hit_runs[0]
    last_rs = hit_runs[-1]

    if first_rs is last_rs:
        target_run = first_rs.run_elem
        if end_offset < first_rs.orig_end:
            target_run, _ = _split_run_at_offset(target_run, end_offset - first_rs.orig_start)
        if start_offset > first_rs.orig_start:
            _, target_run = _split_run_at_offset(target_run, start_offset - first_rs.orig_start)
        _insert_comment_markers_around_runs(target_run, target_run, comment_id)
        return

    # Distinct start and end runs: split end first, then start.
    end_run = last_rs.run_elem
    if end_offset < last_rs.orig_end:
        end_run, _ = _split_run_at_offset(end_run, end_offset - last_rs.orig_start)

    start_run = first_rs.run_elem
    if start_offset > first_rs.orig_start:
        _, start_run = _split_run_at_offset(start_run, start_offset - first_rs.orig_start)

    _insert_comment_markers_around_runs(start_run, end_run, comment_id)


def _format_comment_lines(issue: ReviewIssue, *, include_status: bool) -> list[str]:
    sev = _SEVERITY_LABELS.get(issue.severity, issue.severity)
    cat = _CATEGORY_LABELS.get(issue.category, issue.category)
    src = _SOURCE_LABELS.get(issue.source, issue.source)
    header = f"[{sev} | {cat} | {src}]"
    if include_status:
        status_label = _STATUS_LABELS.get(issue.status, issue.status)
        header = f"{header} ({status_label})"

    lines: list[str] = [header]
    if issue.is_paragraph_level:
        if issue.suggested_text:
            lines.append(f"段落建议：{issue.suggested_text}")
    elif issue.suggested_text:
        lines.append(f"建议修改：「{issue.original_text}」→「{issue.suggested_text}」")
    elif issue.original_text:
        lines.append(f"原文片段：「{issue.original_text}」")

    if issue.reason:
        lines.append(f"说明：{issue.reason}")
    return lines


def _find_max_comment_id(
    doc_root: etree._Element, comments_root: etree._Element | None
) -> int:
    max_id = -1
    for tag in (f"{W}commentRangeStart", f"{W}commentRangeEnd", f"{W}commentReference"):
        for elem in doc_root.findall(f".//{tag}"):
            raw = _w_attr(elem, "id")
            if raw is not None:
                try:
                    max_id = max(max_id, int(raw))
                except ValueError:
                    pass
    if comments_root is not None:
        for elem in comments_root.findall(f"{W}comment"):
            raw = _w_attr(elem, "id")
            if raw is not None:
                try:
                    max_id = max(max_id, int(raw))
                except ValueError:
                    pass
    return max_id


def _append_comment_element(
    comments_root: etree._Element,
    comment_id: int,
    author: str,
    timestamp_iso: str,
    lines: list[str],
) -> None:
    clean_author = _sanitize_xml_text(author or DEFAULT_COMMENT_AUTHOR)
    initials = (clean_author[:2] or "RW").upper()

    comment_elem = etree.SubElement(comments_root, f"{W}comment")
    comment_elem.set(f"{W}id", str(comment_id))
    comment_elem.set(f"{W}author", clean_author)
    comment_elem.set(f"{W}date", timestamp_iso)
    comment_elem.set(f"{W}initials", initials)

    for line in lines or [""]:
        p_elem = etree.SubElement(comment_elem, f"{W}p")
        r_elem = etree.SubElement(p_elem, f"{W}r")
        for node in _make_text_nodes(line):
            r_elem.append(node)


def _ensure_content_types_for_comments(content_types_bytes: bytes) -> bytes:
    root = etree.fromstring(content_types_bytes, parser=_make_xml_parser())
    for override in root.findall(f"{{{CT_NS}}}Override"):
        part_name = override.get("PartName") or ""
        if part_name.lower() == COMMENTS_PART_NAME.lower():
            return content_types_bytes

    override_elem = etree.SubElement(root, f"{{{CT_NS}}}Override")
    override_elem.set("PartName", COMMENTS_PART_NAME)
    override_elem.set("ContentType", COMMENTS_CONTENT_TYPE)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _ensure_doc_rels_for_comments(doc_rels_bytes: bytes | None) -> bytes:
    if doc_rels_bytes:
        root = etree.fromstring(doc_rels_bytes, parser=_make_xml_parser())
    else:
        root = etree.Element(f"{{{REL_NS}}}Relationships", nsmap={None: REL_NS})

    used_ids: set[str] = set()
    max_num = 0
    for rel in root.findall(f"{{{REL_NS}}}Relationship"):
        if rel.get("Type") == COMMENTS_REL_TYPE:
            return doc_rels_bytes if doc_rels_bytes is not None else etree.tostring(
                root, xml_declaration=True, encoding="UTF-8", standalone=True
            )
        rid = rel.get("Id") or ""
        used_ids.add(rid)
        if rid.startswith("rId") and rid[3:].isdigit():
            max_num = max(max_num, int(rid[3:]))

    next_num = max_num + 1
    while f"rId{next_num}" in used_ids:
        next_num += 1

    new_rel = etree.SubElement(root, f"{{{REL_NS}}}Relationship")
    new_rel.set("Id", f"rId{next_num}")
    new_rel.set("Type", COMMENTS_REL_TYPE)
    new_rel.set("Target", "comments.xml")
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _self_check_docx(path: Path, expected_comment_ids: list[int]) -> None:
    with zipfile.ZipFile(path, "r") as zf:
        bad_member = zf.testzip()
        if bad_member is not None:
            raise ValueError(f"Exported .docx failed zip CRC check on member: {bad_member}")

        required_xml = ["word/document.xml", "[Content_Types].xml"]
        if expected_comment_ids:
            required_xml.extend([COMMENTS_ZIP_PATH, DOC_RELS_ZIP_PATH])

        parsed_roots: dict[str, etree._Element] = {}
        for member in required_xml:
            raw = zf.read(member)
            parsed_roots[member] = etree.fromstring(raw, parser=_make_xml_parser())

        if expected_comment_ids:
            doc_root = parsed_roots["word/document.xml"]
            comments_root = parsed_roots[COMMENTS_ZIP_PATH]
            ct_root = parsed_roots["[Content_Types].xml"]
            rels_root = parsed_roots[DOC_RELS_ZIP_PATH]

            comment_ids = {
                _w_attr(c, "id") for c in comments_root.findall(f"{W}comment")
            }
            start_ids = {
                _w_attr(e, "id") for e in doc_root.findall(f".//{W}commentRangeStart")
            }
            end_ids = {
                _w_attr(e, "id") for e in doc_root.findall(f".//{W}commentRangeEnd")
            }
            ref_ids = {
                _w_attr(e, "id") for e in doc_root.findall(f".//{W}commentReference")
            }
            for cid_int in expected_comment_ids:
                cid = str(cid_int)
                if not (cid in comment_ids and cid in start_ids and cid in end_ids and cid in ref_ids):
                    raise ValueError(f"Exported .docx comment integrity mismatch for id={cid}")

            has_override = any(
                (e.get("PartName") or "").lower() == COMMENTS_PART_NAME.lower()
                for e in ct_root.findall(f"{{{CT_NS}}}Override")
            )
            if not has_override:
                raise ValueError("Exported .docx missing comments.xml Content_Types Override")

            has_rel = any(
                e.get("Type") == COMMENTS_REL_TYPE
                for e in rels_root.findall(f"{{{REL_NS}}}Relationship")
            )
            if not has_rel:
                raise ValueError("Exported .docx missing comments.xml Relationship")


def _write_docx_package(
    source_path: Path,
    out_path: Path,
    replacements: dict[str, bytes],
    expected_comment_ids: list[int],
) -> Path:
    src = Path(source_path)
    dst = Path(out_path)
    dst.parent.mkdir(parents=True, exist_ok=True)

    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=str(dst.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)

    try:
        with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(
            tmp_path, "w", compression=zipfile.ZIP_DEFLATED
        ) as zout:
            written: set[str] = set()
            for info in zin.infolist():
                name = info.filename
                if name in written:
                    continue
                if name in replacements:
                    zout.writestr(name, replacements[name], compress_type=zipfile.ZIP_DEFLATED)
                else:
                    safe_dt = info.date_time if info.date_time[0] >= 1980 else (1980, 1, 1, 0, 0, 0)
                    clean_info = zipfile.ZipInfo(filename=name, date_time=safe_dt)
                    clean_info.compress_type = (
                        info.compress_type
                        if info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                        else zipfile.ZIP_DEFLATED
                    )
                    clean_info.external_attr = info.external_attr
                    zout.writestr(clean_info, zin.read(name))
                written.add(name)

            for name, payload in replacements.items():
                if name not in written:
                    zout.writestr(name, payload, compress_type=zipfile.ZIP_DEFLATED)

        _self_check_docx(tmp_path, expected_comment_ids)
        tmp_path.replace(dst)
        return dst
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def _export_docx_internal(
    source_path: Path,
    blocks: list[DocumentBlock],
    issues: list[ReviewIssue] | None,
    out_path: Path,
    *,
    mode: Literal["mode1", "mode2", "mode3"],
    author: str = DEFAULT_COMMENT_AUTHOR,
) -> Path:
    src = Path(source_path)
    with zipfile.ZipFile(src, "r") as zf:
        doc_xml_bytes = zf.read("word/document.xml")
        content_types_bytes = zf.read("[Content_Types].xml")
        existing_comments_bytes = (
            zf.read(COMMENTS_ZIP_PATH) if COMMENTS_ZIP_PATH in zf.namelist() else None
        )
        existing_doc_rels_bytes = (
            zf.read(DOC_RELS_ZIP_PATH) if DOC_RELS_ZIP_PATH in zf.namelist() else None
        )

    doc_root = etree.fromstring(doc_xml_bytes, parser=_make_xml_parser())
    body = doc_root.find(f"{W}body")
    if body is None:
        return _write_docx_package(src, out_path, {}, [])

    body_paras = body.findall(f"{W}p")
    body_tables = body.findall(f"{W}tbl")

    block_by_id: dict[str, DocumentBlock] = {b.block_id: b for b in blocks}
    para_by_block_id: dict[str, etree._Element] = {}
    for block in blocks:
        p_elem = _locate_paragraph(body_paras, body_tables, block.source_meta)
        if p_elem is not None:
            para_by_block_id[block.block_id] = p_elem

    # Step 1: Apply Mode 1 body edits for Mode 1 and Mode 2 (never for Mode 3).
    if mode in ("mode1", "mode2"):
        for block in blocks:
            p_elem = para_by_block_id.get(block.block_id)
            if p_elem is not None:
                _apply_block_edits_to_paragraph(p_elem, block)

    replacements: dict[str, bytes] = {}
    inserted_comment_ids: list[int] = []

    # Step 2: Attach Word comments for Mode 2 (pending only) or Mode 3 (pending + accepted).
    if mode in ("mode2", "mode3") and issues:
        if mode == "mode2":
            eligible_issues = [iss for iss in issues if iss.status == "pending"]
        else:
            eligible_issues = [iss for iss in issues if iss.status in ("pending", "accepted")]

        if eligible_issues:
            if existing_comments_bytes is not None:
                comments_root = etree.fromstring(
                    existing_comments_bytes, parser=_make_xml_parser()
                )
            else:
                comments_root = etree.Element(f"{W}comments", nsmap={"w": W_NS})

            next_id = _find_max_comment_id(doc_root, comments_root) + 1
            timestamp_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

            for issue in eligible_issues:
                p_elem = para_by_block_id.get(issue.block_id)
                if p_elem is None or issue.block_id not in block_by_id:
                    continue

                if mode == "mode2":
                    start_off: int | None = issue.start_offset
                    end_off: int | None = issue.end_offset
                else:
                    start_off = issue.orig_start_offset
                    end_off = issue.orig_end_offset

                cid = next_id
                next_id += 1
                _attach_comment_to_paragraph(
                    p_elem,
                    start_offset=start_off,
                    end_offset=end_off,
                    is_paragraph_level=issue.is_paragraph_level,
                    comment_id=cid,
                )
                lines = _format_comment_lines(issue, include_status=(mode == "mode3"))
                _append_comment_element(comments_root, cid, author, timestamp_iso, lines)
                inserted_comment_ids.append(cid)

            if inserted_comment_ids:
                replacements[COMMENTS_ZIP_PATH] = etree.tostring(
                    comments_root, xml_declaration=True, encoding="UTF-8", standalone=True
                )
                replacements["[Content_Types].xml"] = _ensure_content_types_for_comments(
                    content_types_bytes
                )
                replacements[DOC_RELS_ZIP_PATH] = _ensure_doc_rels_for_comments(
                    existing_doc_rels_bytes
                )

    replacements["word/document.xml"] = etree.tostring(
        doc_root, xml_declaration=True, encoding="UTF-8", standalone=True
    )
    return _write_docx_package(src, out_path, replacements, inserted_comment_ids)


def export_modified_docx(
    source_path: Path, blocks: list[DocumentBlock], out_path: Path
) -> Path:
    """Mode 1: Apply lossless Run-level edits to source .docx while protecting fields/revisions."""
    return _export_docx_internal(source_path, blocks, None, out_path, mode="mode1")


def export_commented_edited_docx(
    source_path: Path,
    blocks: list[DocumentBlock],
    issues: list[ReviewIssue],
    out_path: Path,
    author: str = DEFAULT_COMMENT_AUTHOR,
) -> Path:
    """Mode 2: Apply Mode 1 edits, then attach Word comments for remaining `pending` issues."""
    return _export_docx_internal(
        source_path, blocks, issues, out_path, mode="mode2", author=author
    )


def export_commented_original_docx(
    source_path: Path,
    blocks: list[DocumentBlock],
    issues: list[ReviewIssue],
    out_path: Path,
    author: str = DEFAULT_COMMENT_AUTHOR,
) -> Path:
    """Mode 3: Keep original text untouched; attach Word comments for `pending`/`accepted` issues."""
    return _export_docx_internal(
        source_path, blocks, issues, out_path, mode="mode3", author=author
    )
