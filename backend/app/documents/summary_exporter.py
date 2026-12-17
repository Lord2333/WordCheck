from __future__ import annotations

import re
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from app.models.schemas import DocumentBlock, ReviewIssue

_INVALID_EXCEL_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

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

_XLSX_HEADERS: tuple[str, ...] = (
    "序号",
    "位置/章节",
    "原文片段",
    "建议修改",
    "问题分类",
    "严重级别",
    "来源",
    "理由/说明",
    "处理状态",
)

_XLSX_COL_WIDTHS: tuple[int, ...] = (8, 28, 28, 28, 14, 10, 12, 42, 12)


def _clean_text(value: str) -> str:
    return _INVALID_EXCEL_CTRL_RE.sub("", value)


def _meta_int(meta: dict[str, object], key: str, default: int) -> int:
    raw = meta.get(key)
    if raw is None:
        return default
    try:
        return int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _build_block_location_map(blocks: list[DocumentBlock]) -> dict[str, str]:
    """Resolve human-readable section + block location label for each block_id."""
    ordered = sorted(blocks, key=lambda b: b.order_index)
    heading_stack: list[tuple[int, str]] = []
    locations: dict[str, str] = {}

    for block in ordered:
        if block.block_type == "heading":
            level = block.heading_level or 1
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            label = (
                f"{block.auto_number_prefix} {block.text}".strip()
                if block.auto_number_prefix
                else block.text.strip()
            )
            heading_stack.append((level, label or block.block_id))
            locations[block.block_id] = " / ".join(lbl for _, lbl in heading_stack)
            continue

        heading_path = " / ".join(lbl for _, lbl in heading_stack)
        if block.block_type == "table_cell":
            t_idx = _meta_int(block.source_meta, "table_idx", 0) + 1
            r_idx = _meta_int(block.source_meta, "row_idx", 0) + 1
            c_idx = _meta_int(block.source_meta, "col_idx", 0) + 1
            local_pos = f"表{t_idx} 第{r_idx}行第{c_idx}列"
        elif block.block_type == "pdf_page_block":
            page_no = block.page_number or _meta_int(block.source_meta, "page_number", 1)
            local_pos = f"第 {page_no} 页"
        else:
            local_pos = f"第 {block.order_index + 1} 段"

        locations[block.block_id] = f"{heading_path} · {local_pos}" if heading_path else local_pos

    return locations


def _format_issue_row(
    idx: int, issue: ReviewIssue, loc_map: dict[str, str]
) -> tuple[int, str, str, str, str, str, str, str, str]:
    location = loc_map.get(issue.block_id, issue.block_id)
    original_snippet = _clean_text(issue.original_text)
    suggested = _clean_text(issue.suggested_text) if issue.suggested_text else "（仅提示）"
    category = _CATEGORY_LABELS.get(issue.category, _clean_text(issue.category))
    severity = _SEVERITY_LABELS.get(issue.severity, _clean_text(issue.severity))
    source = _SOURCE_LABELS.get(issue.source, _clean_text(issue.source))
    reason = _clean_text(issue.reason)
    status = _STATUS_LABELS.get(issue.status, _clean_text(issue.status))
    return (idx, location, original_snippet, suggested, category, severity, source, reason, status)


def export_summary_xlsx(
    session_title: str,
    blocks: list[DocumentBlock],
    issues: list[ReviewIssue],
    out_path: Path,
) -> Path:
    """Mode 4 (.xlsx): Export styled review summary workbook with header row + 1 row per issue."""
    dst = Path(out_path)
    dst.parent.mkdir(parents=True, exist_ok=True)

    wb = openpyxl.Workbook()
    wb.properties.title = _clean_text(session_title)
    ws = wb.active
    assert ws is not None
    ws.title = "审校意见汇总"

    header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
    header_font = Font(name="Microsoft YaHei", size=11, bold=True, color="FFFFFF")
    header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    zebra_fill = PatternFill(start_color="F5F8FC", end_color="F5F8FC", fill_type="solid")
    body_font = Font(name="Microsoft YaHei", size=10)
    body_alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
    center_alignment = Alignment(horizontal="center", vertical="top", wrap_text=True)

    thin_side = Side(style="thin", color="D9E1EC")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    # Row 1: Styled table headers
    for col_idx, header_text in enumerate(_XLSX_HEADERS, start=1):
        cell = ws.cell(row=1, column=col_idx, value=header_text)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = header_alignment
        cell.border = cell_border
    ws.row_dimensions[1].height = 24

    loc_map = _build_block_location_map(blocks)
    for row_offset, issue in enumerate(issues, start=1):
        row_num = row_offset + 1
        row_values = _format_issue_row(row_offset, issue, loc_map)
        for col_idx, val in enumerate(row_values, start=1):
            cell = ws.cell(row=row_num, column=col_idx)
            if isinstance(val, int):
                cell.value = val
                cell.alignment = center_alignment
            else:
                cell.value = val
                # Explicitly store text cells as strings so values starting with '=' are never formulas.
                cell.data_type = "s"
                cell.alignment = center_alignment if col_idx in (5, 6, 7, 9) else body_alignment
            cell.font = body_font
            cell.border = cell_border
            if row_offset % 2 == 0:
                cell.fill = zebra_fill

    for col_idx, width in enumerate(_XLSX_COL_WIDTHS, start=1):
        ws.column_dimensions[get_column_letter(col_idx)].width = width

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(_XLSX_HEADERS))}{max(1, len(issues) + 1)}"

    try:
        wb.save(str(dst))
    finally:
        wb.close()
    return dst


def _escape_md_cell(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("|", "\\|")
    return escaped.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>")


def export_summary_markdown(
    session_title: str,
    blocks: list[DocumentBlock],
    issues: list[ReviewIssue],
) -> str:
    """Mode 4 (.md): Export structured Markdown summary table of all review issues."""
    total = len(issues)
    pending = sum(1 for i in issues if i.status == "pending")
    accepted = sum(1 for i in issues if i.status == "accepted")
    ignored = sum(1 for i in issues if i.status == "ignored")
    superseded = sum(1 for i in issues if i.status == "superseded")

    lines: list[str] = [
        f"# 审校意见汇总 — {_clean_text(session_title)}",
        "",
        f"- 总计：{total} 条 | 待处理：{pending} | 已采纳：{accepted} | 已忽略：{ignored} | 已覆盖：{superseded}",
        "",
    ]

    if not issues:
        lines.append("暂无审校意见。")
        lines.append("")
        return "\n".join(lines)

    lines.append("| " + " | ".join(_XLSX_HEADERS) + " |")
    lines.append("| " + " | ".join("---" for _ in _XLSX_HEADERS) + " |")

    loc_map = _build_block_location_map(blocks)
    for idx, issue in enumerate(issues, start=1):
        row = _format_issue_row(idx, issue, loc_map)
        cells = [_escape_md_cell(str(v)) for v in row]
        lines.append("| " + " | ".join(cells) + " |")

    lines.append("")
    return "\n".join(lines)


def export_modified_plain_text(blocks: list[DocumentBlock], is_markdown: bool) -> str:
    """Export edited .md or .txt document blocks back to plain text / Markdown."""
    if not blocks:
        return ""

    ordered = sorted(blocks, key=lambda b: b.order_index)
    rendered: list[str] = []
    for block in ordered:
        body_text = block.text if block.editable else block.original_text
        if is_markdown and block.block_type == "heading":
            level = max(1, min(6, block.heading_level or 1))
            prefix = f"{block.auto_number_prefix} " if block.auto_number_prefix else ""
            rendered.append(f"{'#' * level} {prefix}{body_text}".rstrip())
        else:
            if block.auto_number_prefix:
                rendered.append(f"{block.auto_number_prefix} {body_text}".rstrip())
            else:
                rendered.append(body_text)

    return "\n\n".join(rendered) + "\n"
