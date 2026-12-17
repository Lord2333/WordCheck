from __future__ import annotations

import re
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lxml import etree

from app.documents.errors import UnsupportedFormatError
from app.documents.numbering import NumberingResolver, W, _make_xml_parser
from app.models.schemas import DocumentBlock, ParsedDocument, ProtectedSpan, TableContainer

_HEADING_NAME_RE = re.compile(r"^(?:heading|标题)\s*([1-9])$", re.IGNORECASE)

_TRACKED_CHANGES_WARNING = (
    "文档包含未合并的修订记录，已按接受修订后的文本视图解析；"
    "含修订的段落已锁定为只读，导出时将保持原修订结构不变。"
)


def _w_attr(elem: etree._Element, name: str) -> str | None:
    return elem.get(f"{W}{name}")


def _parse_int(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


@dataclass(frozen=True)
class _StyleHeadingInfo:
    style_id: str
    name: str | None
    based_on: str | None
    outline_lvl: int | None


def _load_style_heading_map(styles_xml: bytes | None) -> dict[str, _StyleHeadingInfo]:
    if not styles_xml:
        return {}
    root = etree.fromstring(styles_xml, parser=_make_xml_parser())
    styles: dict[str, _StyleHeadingInfo] = {}
    for style_elem in root.findall(f"{W}style"):
        style_id = _w_attr(style_elem, "styleId")
        if not style_id:
            continue
        name_elem = style_elem.find(f"{W}name")
        name = _w_attr(name_elem, "val") if name_elem is not None else None
        based_on_elem = style_elem.find(f"{W}basedOn")
        based_on = _w_attr(based_on_elem, "val") if based_on_elem is not None else None
        p_pr = style_elem.find(f"{W}pPr")
        outline_lvl: int | None = None
        if p_pr is not None:
            outline_elem = p_pr.find(f"{W}outlineLvl")
            if outline_elem is not None:
                outline_lvl = _parse_int(_w_attr(outline_elem, "val"))
        styles[style_id] = _StyleHeadingInfo(
            style_id=style_id,
            name=name,
            based_on=based_on,
            outline_lvl=outline_lvl,
        )
    return styles


def _match_heading_name(value: str | None) -> int | None:
    if not value:
        return None
    match = _HEADING_NAME_RE.match(value.strip())
    return int(match.group(1)) if match else None


def _detect_heading_level(
    p_elem: etree._Element,
    styles: dict[str, _StyleHeadingInfo],
) -> int | None:
    p_pr = p_elem.find(f"{W}pPr")
    if p_pr is None:
        return None

    outline_elem = p_pr.find(f"{W}outlineLvl")
    if outline_elem is not None:
        outline_val = _parse_int(_w_attr(outline_elem, "val"))
        if outline_val is not None:
            if 0 <= outline_val <= 8:
                return outline_val + 1
            return None  # outlineLvl >= 9 explicitly marks body text

    p_style_elem = p_pr.find(f"{W}pStyle")
    style_id = _w_attr(p_style_elem, "val") if p_style_elem is not None else None
    if not style_id:
        return None

    visited: set[str] = set()
    current_id: str | None = style_id
    while current_id and current_id not in visited:
        visited.add(current_id)
        info = styles.get(current_id)
        if info is not None:
            if info.outline_lvl is not None:
                if 0 <= info.outline_lvl <= 8:
                    return info.outline_lvl + 1
                return None
            level = _match_heading_name(info.name) or _match_heading_name(info.style_id)
            if level is not None:
                return level
            current_id = info.based_on
        else:
            return _match_heading_name(current_id)
    return None


@dataclass
class _FieldFrame:
    state: str  # "instr" | "result"
    start: int | None = None


class _ParagraphExtractor:
    """Walks a <w:p> element extracting accepted-view text, field ProtectedSpans, and revision presence."""

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.length: int = 0
        self.protected_spans: list[ProtectedSpan] = []
        self.has_revision: bool = False
        self._field_stack: list[_FieldFrame] = []
        self._in_simple_field: bool = False

    def _can_emit(self) -> bool:
        return all(frame.state == "result" for frame in self._field_stack)

    def _emit(self, chunk: str) -> None:
        if chunk and self._can_emit():
            self.parts.append(chunk)
            self.length += len(chunk)

    def _process_run(self, r_elem: etree._Element) -> None:
        for child in r_elem:
            tag = child.tag
            if tag == f"{W}rPr" or tag in (f"{W}instrText", f"{W}delText", f"{W}delInstrText"):
                continue
            if tag == f"{W}fldChar":
                fld_type = _w_attr(child, "fldCharType")
                if fld_type == "begin":
                    self._field_stack.append(_FieldFrame(state="instr", start=None))
                elif fld_type == "separate":
                    if self._field_stack:
                        self._field_stack[-1].state = "result"
                        if len(self._field_stack) == 1:
                            self._field_stack[0].start = self.length
                elif fld_type == "end":
                    if self._field_stack:
                        frame = self._field_stack.pop()
                        if (
                            not self._field_stack
                            and not self._in_simple_field
                            and frame.start is not None
                            and self.length > frame.start
                        ):
                            self.protected_spans.append(
                                ProtectedSpan(start=frame.start, end=self.length, kind="field")
                            )
            elif tag == f"{W}t":
                if child.text:
                    self._emit(child.text)
            elif tag == f"{W}tab":
                self._emit("\t")
            elif tag == f"{W}br":
                br_type = _w_attr(child, "type")
                if br_type not in ("page", "column"):
                    self._emit("\n")
            elif tag == f"{W}cr":
                self._emit("\n")
            elif tag == f"{W}noBreakHyphen":
                self._emit("-")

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
                    self.has_revision = True
                continue
            if tag == f"{W}r":
                self._process_run(child)
            elif tag == f"{W}fldSimple":
                is_outer = not self._field_stack and not self._in_simple_field
                start = self.length
                prev_simple = self._in_simple_field
                self._in_simple_field = True
                try:
                    self._walk_children(child)
                finally:
                    self._in_simple_field = prev_simple
                if is_outer and self.length > start:
                    self.protected_spans.append(
                        ProtectedSpan(start=start, end=self.length, kind="field")
                    )
            elif tag in (f"{W}ins", f"{W}moveTo"):
                self.has_revision = True
                self._walk_children(child)
            elif tag in (f"{W}del", f"{W}moveFrom"):
                self.has_revision = True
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

    def extract(self, p_elem: etree._Element) -> tuple[str, list[ProtectedSpan], bool]:
        self._walk_children(p_elem)
        # Close any unclosed complex field gracefully so its cached text remains protected.
        if (
            self._field_stack
            and not self._in_simple_field
            and self._field_stack[0].start is not None
            and self.length > self._field_stack[0].start
        ):
            self.protected_spans.append(
                ProtectedSpan(start=self._field_stack[0].start, end=self.length, kind="field")
            )
        return "".join(self.parts), self.protected_spans, self.has_revision


def _extract_paragraph(p_elem: etree._Element) -> tuple[str, list[ProtectedSpan], bool]:
    return _ParagraphExtractor().extract(p_elem)


def _read_zip_member(zf: zipfile.ZipFile, name: str) -> bytes | None:
    try:
        return zf.read(name)
    except KeyError:
        return None


def parse_docx(file_path: Path) -> ParsedDocument:
    path = Path(file_path)
    try:
        with zipfile.ZipFile(path, "r") as zf:
            document_xml = zf.read("word/document.xml")
            styles_xml = _read_zip_member(zf, "word/styles.xml")
            numbering_xml = _read_zip_member(zf, "word/numbering.xml")

        doc_root = etree.fromstring(document_xml, parser=_make_xml_parser())
        body = doc_root.find(f"{W}body")
        if body is None:
            return ParsedDocument(file_format="docx", blocks=[], tables=[], has_tracked_changes=False)

        style_headings = _load_style_heading_map(styles_xml)
        numbering = NumberingResolver(numbering_xml, styles_xml)
    except (zipfile.BadZipFile, KeyError, etree.XMLSyntaxError, zlib.error, EOFError) as exc:
        raise UnsupportedFormatError(
            "无法解析该 .docx 文件：文件可能已损坏、已加密、结构不完整，或是由旧版 .doc/.wps 直接修改扩展名得到。"
            "请在 Word 或 WPS 中解除密码并重新另存为标准 .docx 格式后再上传。"
        ) from exc

    blocks: list[DocumentBlock] = []
    tables: list[TableContainer] = []
    has_tracked_changes = False

    body_para_idx = 0
    table_idx = 0

    for child in body:
        if child.tag == f"{W}p":
            auto_prefix = numbering.resolve_prefix(child)
            text, protected_spans, has_revision = _extract_paragraph(child)
            if has_revision:
                has_tracked_changes = True

            if text.strip() or auto_prefix is not None:
                heading_level = _detect_heading_level(child, style_headings)
                order_index = len(blocks)
                blocks.append(
                    DocumentBlock(
                        block_id=f"b{order_index}",
                        block_type="heading" if heading_level is not None else "paragraph",
                        order_index=order_index,
                        heading_level=heading_level,
                        auto_number_prefix=auto_prefix,
                        original_text=text,
                        text=text,
                        editable=not has_revision,
                        protected_spans=protected_spans,
                        source_meta={"para_idx": body_para_idx},
                    )
                )
            body_para_idx += 1

        elif child.tag == f"{W}tbl":
            tbl_grid = child.find(f"{W}tblGrid")
            grid_col_count = len(tbl_grid.findall(f"{W}gridCol")) if tbl_grid is not None else 0
            tr_elems = child.findall(f"{W}tr")

            table_cells: list[dict[str, Any]] = []
            active_vmerge: dict[int, dict[str, Any]] = {}
            max_cols = grid_col_count

            for r_idx, tr in enumerate(tr_elems):
                grid_col = 0
                vmerged_origins_this_row: set[int] = set()
                tc_elems = tr.findall(f"{W}tc")
                for tc_idx, tc in enumerate(tc_elems):
                    tc_pr = tc.find(f"{W}tcPr")
                    col_span = 1
                    vmerge_state: str | None = None
                    if tc_pr is not None:
                        grid_span_elem = tc_pr.find(f"{W}gridSpan")
                        if grid_span_elem is not None:
                            parsed_span = _parse_int(_w_attr(grid_span_elem, "val"))
                            if parsed_span is not None and parsed_span >= 1:
                                col_span = parsed_span
                        vmerge_elem = tc_pr.find(f"{W}vMerge")
                        if vmerge_elem is not None:
                            vmerge_val = _w_attr(vmerge_elem, "val")
                            vmerge_state = "restart" if vmerge_val == "restart" else "continue"

                    cell_block_ids: list[str] = []
                    for p_idx, p_elem in enumerate(tc.findall(f"{W}p")):
                        auto_prefix = numbering.resolve_prefix(p_elem)
                        text, protected_spans, has_revision = _extract_paragraph(p_elem)
                        if has_revision:
                            has_tracked_changes = True
                        if text.strip() or auto_prefix is not None:
                            order_index = len(blocks)
                            block_id = f"b{order_index}"
                            blocks.append(
                                DocumentBlock(
                                    block_id=block_id,
                                    block_type="table_cell",
                                    order_index=order_index,
                                    heading_level=None,
                                    auto_number_prefix=auto_prefix,
                                    original_text=text,
                                    text=text,
                                    editable=not has_revision,
                                    protected_spans=protected_spans,
                                    source_meta={
                                        "table_idx": table_idx,
                                        "row_idx": r_idx,
                                        "col_idx": tc_idx,
                                        "para_idx": p_idx,
                                    },
                                )
                            )
                            cell_block_ids.append(block_id)

                    if vmerge_state == "continue" and grid_col in active_vmerge:
                        origin_cell = active_vmerge[grid_col]
                        origin_key = id(origin_cell)
                        if origin_key not in vmerged_origins_this_row:
                            origin_cell["row_span"] += 1
                            vmerged_origins_this_row.add(origin_key)
                        if cell_block_ids:
                            origin_cell["block_ids"].extend(cell_block_ids)
                    else:
                        cell_info: dict[str, Any] = {
                            "row_idx": r_idx,
                            "col_idx": grid_col,
                            "row_span": 1,
                            "col_span": col_span,
                            "block_ids": cell_block_ids,
                        }
                        table_cells.append(cell_info)
                        if vmerge_state == "restart":
                            for c in range(grid_col, grid_col + col_span):
                                active_vmerge[c] = cell_info
                        else:
                            for c in range(grid_col, grid_col + col_span):
                                active_vmerge.pop(c, None)

                    grid_col += col_span

                if grid_col > max_cols:
                    max_cols = grid_col

            tables.append(
                TableContainer(
                    table_idx=table_idx,
                    rows=len(tr_elems),
                    cols=max_cols,
                    cells=table_cells,
                )
            )
            table_idx += 1

    warnings = [_TRACKED_CHANGES_WARNING] if has_tracked_changes else []
    char_count = sum(len(b.text) for b in blocks)
    return ParsedDocument(
        file_format="docx",
        blocks=blocks,
        tables=tables,
        has_tracked_changes=has_tracked_changes,
        warnings=warnings,
        char_count=char_count,
    )
