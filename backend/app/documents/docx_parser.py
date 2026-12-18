from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
import posixpath
import re
from typing import Any
from urllib.parse import unquote
import zipfile
import zlib

from lxml import etree

from app.documents.errors import UnsupportedFormatError
from app.documents.numbering import NumberingResolver, W, _make_xml_parser
from app.models.schemas import DocumentBlock, ParsedDocument, ProtectedSpan, TableContainer

REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
REL = f"{{{REL_NS}}}"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
R = f"{{{R_NS}}}"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
A = f"{{{A_NS}}}"
WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
WP = f"{{{WP_NS}}}"
V_NS = "urn:schemas-microsoft-com:vml"
V = f"{{{V_NS}}}"
O_NS = "urn:schemas-microsoft-com:office:office"
O = f"{{{O_NS}}}"  # noqa: E741
MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"
MC = f"{{{MC_NS}}}"

_HEADING_NAME_RE = re.compile(r"^(?:heading|标题)\s*([1-9])$", re.IGNORECASE)
_CAPTION_STYLE_RE = re.compile(r"(?:caption|题注|图注|表注)", re.IGNORECASE)
_TOC_STYLE_RE = re.compile(
    r"(?:(?:^|[^a-z])toc(?:\s*\d+)?(?:$|[^a-z])|(?:^|[^a-z])toc\s*heading|目录)",
    re.IGNORECASE,
)
_TOC_FIELD_INSTR_RE = re.compile(r"^\s*(?:TOC\b|PAGEREF\s+_Toc\w*)", re.IGNORECASE)
_VML_DIM_RE = re.compile(
    r"^([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*(pt|in|cm|mm|px|pc|emu)?$",
    re.IGNORECASE,
)
_WHITESPACE_RE = re.compile(r"\s+")
_DRAWING_PREVIEW_MAX_CHARS = 200

_RENDERABLE_MEDIA_TYPES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".svg": "image/svg+xml",
}
_NON_RENDERABLE_MEDIA_TYPES: dict[str, str] = {
    ".emf": "image/x-emf",
    ".wmf": "image/x-wmf",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".ico": "image/x-icon",
    ".wdp": "image/vnd.ms-photo",
    ".hdp": "image/vnd.ms-photo",
}

_VML_VECTOR_LINE_TAGS: frozenset[str] = frozenset(
    {
        f"{V}line",
        f"{V}polyline",
        f"{V}curve",
        f"{V}arc",
    }
)
_VML_VECTOR_BOX_TAGS: frozenset[str] = frozenset(
    {
        f"{V}shape",
        f"{V}rect",
        f"{V}roundrect",
        f"{V}oval",
    }
)
_VML_DIMENSION_HOST_TAGS: frozenset[str] = frozenset(
    {
        f"{V}shape",
        f"{V}rect",
        f"{V}roundrect",
        f"{V}oval",
        f"{V}group",
    }
)

_TRACKED_CHANGES_WARNING = (
    "文档包含未合并的修订记录，已按接受修订后的文本视图解析；"
    "含修订的段落已锁定为只读，导出时将保持原修订结构不变。"
)


def guess_media_content_type(media_name: str) -> tuple[str, bool]:
    """Return ``(content_type, renderable)`` for a DOCX ``word/media/*`` filename."""
    ext = Path(media_name).suffix.lower()
    if ext in _RENDERABLE_MEDIA_TYPES:
        return _RENDERABLE_MEDIA_TYPES[ext], True
    if ext in _NON_RENDERABLE_MEDIA_TYPES:
        return _NON_RENDERABLE_MEDIA_TYPES[ext], False
    return "application/octet-stream", False


def _w_attr(elem: etree._Element, name: str) -> str | None:
    return elem.get(f"{W}{name}")


def _parse_int(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _normalize_alignment(value: str | None) -> str | None:
    if not value:
        return None
    norm = value.strip().lower()
    if norm == "center":
        return "center"
    if norm in ("left", "start"):
        return "left"
    if norm in ("right", "end"):
        return "right"
    if norm in ("both", "distribute"):
        return "both"
    return None


def _is_safe_media_filename(name: str) -> bool:
    return (
        bool(name)
        and name not in {".", ".."}
        and "/" not in name
        and "\\" not in name
        and "\x00" not in name
        and ".." not in name
    )


def _load_document_media_rels(
    rels_xml: bytes | None,
    zip_names: set[str] | None = None,
) -> dict[str, str]:
    """Parse ``word/_rels/document.xml.rels`` into a safe ``{rel_id: media_name}`` map."""
    if not rels_xml:
        return {}
    root = etree.fromstring(rels_xml, parser=_make_xml_parser())
    media_map: dict[str, str] = {}
    for rel in root.findall(f"{REL}Relationship"):
        if (rel.get("TargetMode") or "").strip().lower() == "external":
            continue
        rel_id = (rel.get("Id") or "").strip()
        raw_target = (rel.get("Target") or "").strip()
        if not rel_id or not raw_target:
            continue

        normalized_target = raw_target.replace("\\", "/")
        if normalized_target.startswith("/"):
            resolved = posixpath.normpath(normalized_target.lstrip("/"))
        else:
            resolved = posixpath.normpath(posixpath.join("word", normalized_target))

        if not resolved.startswith("word/media/"):
            continue
        media_name = resolved[len("word/media/") :]
        if not _is_safe_media_filename(media_name):
            continue

        if (
            zip_names is not None
            and f"word/media/{media_name}" not in zip_names
            and "%" in media_name
        ):
            decoded = unquote(media_name)
            if _is_safe_media_filename(decoded) and f"word/media/{decoded}" in zip_names:
                media_name = decoded

        media_map[rel_id] = media_name
    return media_map


def _emu_to_pt(value: str | None) -> float | None:
    emu = _parse_int(value)
    if emu is None or emu <= 0:
        return None
    return round(emu / 12700.0, 2)


def _parse_vml_dimension_pt(value: str) -> float | None:
    match = _VML_DIM_RE.match(value.strip())
    if not match:
        return None
    num = float(match.group(1))
    if num <= 0:
        return None
    unit = (match.group(2) or "pt").lower()
    if unit == "pt":
        pt = num
    elif unit == "in":
        pt = num * 72.0
    elif unit == "cm":
        pt = num * (72.0 / 2.54)
    elif unit == "mm":
        pt = num * (72.0 / 25.4)
    elif unit == "px":
        pt = num * 0.75
    elif unit == "pc":
        pt = num * 12.0
    elif unit == "emu":
        pt = num / 12700.0
    else:
        return None
    return round(pt, 2)


def _parse_vml_style_dimensions(style_str: str | None) -> tuple[float | None, float | None]:
    if not style_str:
        return None, None
    width_pt: float | None = None
    height_pt: float | None = None
    for item in style_str.split(";"):
        if ":" not in item:
            continue
        key, val = item.split(":", 1)
        k = key.strip().lower()
        if k == "width":
            width_pt = _parse_vml_dimension_pt(val)
        elif k == "height":
            height_pt = _parse_vml_dimension_pt(val)
    return width_pt, height_pt


def _iter_active_children(elem: etree._Element) -> Iterator[etree._Element]:
    """Yield active child elements, selecting only the first ``<mc:Choice>`` in AlternateContent."""
    for child in elem:
        if child.tag == f"{MC}AlternateContent":
            choice = child.find(f"{MC}Choice")
            branch = choice if choice is not None else child.find(f"{MC}Fallback")
            if branch is not None:
                yield from _iter_active_children(branch)
        else:
            yield child


def _walk_active_subtree(elem: etree._Element) -> Iterator[etree._Element]:
    """Depth-first walk of active descendants, skipping AlternateContent fallbacks and deletions."""
    for child in _iter_active_children(elem):
        if child.tag in (f"{W}del", f"{W}moveFrom"):
            continue
        yield child
        yield from _walk_active_subtree(child)


@dataclass(frozen=True)
class _StyleHeadingInfo:
    style_id: str
    name: str | None
    based_on: str | None
    outline_lvl: int | None
    jc: str | None = None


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
        jc: str | None = None
        if p_pr is not None:
            outline_elem = p_pr.find(f"{W}outlineLvl")
            if outline_elem is not None:
                outline_lvl = _parse_int(_w_attr(outline_elem, "val"))
            jc_elem = p_pr.find(f"{W}jc")
            if jc_elem is not None:
                jc = _normalize_alignment(_w_attr(jc_elem, "val"))
        styles[style_id] = _StyleHeadingInfo(
            style_id=style_id,
            name=name,
            based_on=based_on,
            outline_lvl=outline_lvl,
            jc=jc,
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


def _resolve_paragraph_style_meta(
    p_elem: etree._Element,
    styles: dict[str, _StyleHeadingInfo],
    field_instructions: list[str],
) -> tuple[str | None, str | None, str | None, bool, bool]:
    """Return ``(alignment, style_id, style_name, is_caption_style, is_toc)``."""
    p_pr = p_elem.find(f"{W}pPr")
    alignment: str | None = None
    style_id: str | None = None
    style_name: str | None = None
    is_caption_style = False
    is_toc = False

    if p_pr is not None:
        jc_elem = p_pr.find(f"{W}jc")
        if jc_elem is not None:
            alignment = _normalize_alignment(_w_attr(jc_elem, "val"))
        p_style_elem = p_pr.find(f"{W}pStyle")
        if p_style_elem is not None:
            style_id = _w_attr(p_style_elem, "val")

    if style_id:
        direct_info = styles.get(style_id)
        if direct_info is not None:
            style_name = direct_info.name

        visited: set[str] = set()
        current_id: str | None = style_id
        while current_id and current_id not in visited:
            visited.add(current_id)
            info = styles.get(current_id)
            names_to_check = (
                (info.style_id, info.name) if info is not None else (current_id, None)
            )
            for candidate in names_to_check:
                if not candidate:
                    continue
                if not is_caption_style and _CAPTION_STYLE_RE.search(candidate):
                    is_caption_style = True
                if not is_toc and _TOC_STYLE_RE.search(candidate):
                    is_toc = True
            if info is None:
                break
            if alignment is None and info.jc is not None:
                alignment = info.jc
            current_id = info.based_on

    if not is_toc and field_instructions:
        for instr in field_instructions:
            if _TOC_FIELD_INSTR_RE.match(instr):
                is_toc = True
                break

    return alignment, style_id, style_name, is_caption_style, is_toc


@dataclass
class _FieldFrame:
    state: str  # "instr" | "result"
    start: int | None = None
    instr_parts: list[str] = field(default_factory=list)


class _ParagraphExtractor:
    """Walks a <w:p> element extracting accepted-view text, field ProtectedSpans, and revision presence."""

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.length: int = 0
        self.protected_spans: list[ProtectedSpan] = []
        self.has_revision: bool = False
        self.field_instructions: list[str] = []
        self._field_stack: list[_FieldFrame] = []
        self._in_simple_field: bool = False

    def _can_emit(self) -> bool:
        return all(frame.state == "result" for frame in self._field_stack)

    def _emit(self, chunk: str) -> None:
        if chunk and self._can_emit():
            self.parts.append(chunk)
            self.length += len(chunk)

    def _flush_frame_instr(self, frame: _FieldFrame) -> None:
        if frame.instr_parts:
            instr = "".join(frame.instr_parts)
            if instr.strip():
                self.field_instructions.append(instr)
            frame.instr_parts.clear()

    def _process_run(self, r_elem: etree._Element) -> None:
        for child in r_elem:
            tag = child.tag
            if tag == f"{W}rPr" or tag in (f"{W}delText", f"{W}delInstrText"):
                continue
            if tag == f"{W}instrText":
                if child.text:
                    if self._field_stack:
                        self._field_stack[-1].instr_parts.append(child.text)
                    elif child.text.strip():
                        self.field_instructions.append(child.text)
                continue
            if tag == f"{W}fldChar":
                fld_type = _w_attr(child, "fldCharType")
                if fld_type == "begin":
                    self._field_stack.append(_FieldFrame(state="instr", start=None))
                elif fld_type == "separate":
                    if self._field_stack:
                        self._flush_frame_instr(self._field_stack[-1])
                        self._field_stack[-1].state = "result"
                        if len(self._field_stack) == 1:
                            self._field_stack[0].start = self.length
                elif fld_type == "end":
                    if self._field_stack:
                        frame = self._field_stack.pop()
                        self._flush_frame_instr(frame)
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
                instr = _w_attr(child, "instr")
                if instr and instr.strip():
                    self.field_instructions.append(instr)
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

    def extract(self, p_elem: etree._Element) -> tuple[str, list[ProtectedSpan], bool, list[str]]:
        self._walk_children(p_elem)
        for frame in self._field_stack:
            self._flush_frame_instr(frame)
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
        return "".join(self.parts), self.protected_spans, self.has_revision, self.field_instructions


def _extract_paragraph(
    p_elem: etree._Element,
) -> tuple[str, list[ProtectedSpan], bool, list[str]]:
    return _ParagraphExtractor().extract(p_elem)


def _extract_txbx_content_text(txbx_elem: etree._Element) -> str:
    parts: list[str] = []

    def walk(container: etree._Element) -> None:
        for child in _iter_active_children(container):
            tag = child.tag
            if tag in (f"{W}del", f"{W}moveFrom", f"{W}txbxContent"):
                continue
            if tag == f"{W}p":
                p_text, _, _, _ = _extract_paragraph(child)
                cleaned = _WHITESPACE_RE.sub(" ", p_text).strip()
                if cleaned:
                    parts.append(cleaned)
            elif tag in (f"{W}tbl", f"{W}tr", f"{W}tc", f"{W}sdt", f"{W}sdtContent"):
                walk(child)

    walk(txbx_elem)
    return " ".join(parts)


def _join_drawing_preview(chunks: list[str]) -> str:
    non_empty = [c for c in chunks if c]
    if not non_empty:
        return ""
    joined = " / ".join(non_empty)
    if len(joined) > _DRAWING_PREVIEW_MAX_CHARS:
        return joined[: _DRAWING_PREVIEW_MAX_CHARS - 1].rstrip() + "…"
    return joined


def _find_drawing_extent_pt(drawing_elem: etree._Element) -> tuple[float | None, float | None]:
    for node in _walk_active_subtree(drawing_elem):
        if node.tag == f"{WP}extent":
            w_pt = _emu_to_pt(node.get("cx"))
            h_pt = _emu_to_pt(node.get("cy"))
            if w_pt is not None or h_pt is not None:
                return w_pt, h_pt
    for node in _walk_active_subtree(drawing_elem):
        if node.tag == f"{A}ext":
            w_pt = _emu_to_pt(node.get("cx"))
            h_pt = _emu_to_pt(node.get("cy"))
            if w_pt is not None or h_pt is not None:
                return w_pt, h_pt
    return None, None


def _find_vml_dimensions_pt(
    imagedata_elem: etree._Element,
    stop_elem: etree._Element,
) -> tuple[float | None, float | None]:
    curr = imagedata_elem.getparent()
    while curr is not None and curr is not stop_elem:
        if curr.tag in _VML_DIMENSION_HOST_TAGS or curr.get("style"):
            w_pt, h_pt = _parse_vml_style_dimensions(curr.get("style"))
            if w_pt is not None or h_pt is not None:
                return w_pt, h_pt
        curr = curr.getparent()
    return None, None


def _extract_drawing(
    drawing_elem: etree._Element,
    rel_media_map: dict[str, str],
) -> tuple[list[dict[str, Any]], bool, list[str]]:
    images: list[dict[str, Any]] = []
    txbx_texts: list[str] = []
    has_any_blip = False
    has_txbx = False
    width_pt, height_pt = _find_drawing_extent_pt(drawing_elem)

    for node in _walk_active_subtree(drawing_elem):
        if node.tag == f"{A}blip":
            has_any_blip = True
            rel_id = node.get(f"{R}embed") or node.get(f"{R}link")
            if rel_id and rel_id in rel_media_map:
                media_name = rel_media_map[rel_id]
                content_type, renderable = guess_media_content_type(media_name)
                images.append(
                    {
                        "media_name": media_name,
                        "rel_id": rel_id,
                        "content_type": content_type,
                        "renderable": renderable,
                        "width_pt": width_pt,
                        "height_pt": height_pt,
                        "source_kind": "drawingml",
                    }
                )
        elif node.tag == f"{W}txbxContent":
            has_txbx = True
            text = _extract_txbx_content_text(node)
            if text:
                txbx_texts.append(text)

    has_drawing = has_txbx or not has_any_blip
    return images, has_drawing, txbx_texts


def _extract_pict(
    pict_elem: etree._Element,
    rel_media_map: dict[str, str],
) -> tuple[list[dict[str, Any]], bool, list[str]]:
    images: list[dict[str, Any]] = []
    txbx_texts: list[str] = []
    has_vector_drawing = False
    has_txbx = False

    for node in _walk_active_subtree(pict_elem):
        tag = node.tag
        if tag == f"{V}imagedata":
            rel_id = node.get(f"{R}id") or node.get(f"{O}relid")
            if rel_id and rel_id in rel_media_map:
                media_name = rel_media_map[rel_id]
                content_type, renderable = guess_media_content_type(media_name)
                width_pt, height_pt = _find_vml_dimensions_pt(node, pict_elem)
                images.append(
                    {
                        "media_name": media_name,
                        "rel_id": rel_id,
                        "content_type": content_type,
                        "renderable": renderable,
                        "width_pt": width_pt,
                        "height_pt": height_pt,
                        "source_kind": "vml",
                    }
                )
        elif tag == f"{W}txbxContent":
            has_txbx = True
            text = _extract_txbx_content_text(node)
            if text:
                txbx_texts.append(text)
        elif tag in _VML_VECTOR_LINE_TAGS:
            has_vector_drawing = True
        elif tag in _VML_VECTOR_BOX_TAGS:
            if node.find(f".//{V}imagedata") is None:
                has_vector_drawing = True
        elif tag == f"{V}group":
            if node.find(f".//{V}imagedata") is None:
                has_vector_drawing = True

    return images, (has_txbx or has_vector_drawing), txbx_texts


def _extract_paragraph_visuals(
    p_elem: etree._Element,
    rel_media_map: dict[str, str],
) -> tuple[list[dict[str, Any]], bool, str]:
    images: list[dict[str, Any]] = []
    has_drawing = False
    txbx_texts: list[str] = []

    def walk(container: etree._Element) -> None:
        nonlocal has_drawing
        for child in _iter_active_children(container):
            tag = child.tag
            if tag in (f"{W}pPr", f"{W}rPr", f"{W}del", f"{W}moveFrom"):
                continue
            if tag == f"{W}drawing":
                d_imgs, d_has_drawing, d_texts = _extract_drawing(child, rel_media_map)
                images.extend(d_imgs)
                if d_has_drawing:
                    has_drawing = True
                txbx_texts.extend(d_texts)
            elif tag in (f"{W}pict", f"{W}object"):
                p_imgs, p_has_drawing, p_texts = _extract_pict(child, rel_media_map)
                images.extend(p_imgs)
                if p_has_drawing:
                    has_drawing = True
                txbx_texts.extend(p_texts)
            elif tag == f"{W}sdt":
                sdt_content = child.find(f"{W}sdtContent")
                if sdt_content is not None:
                    walk(sdt_content)
            elif tag in (
                f"{W}r",
                f"{W}ins",
                f"{W}moveTo",
                f"{W}hyperlink",
                f"{W}smartTag",
                f"{W}sdtContent",
                f"{W}customXml",
                f"{W}dir",
                f"{W}bdo",
                f"{W}fldSimple",
            ):
                walk(child)

    walk(p_elem)
    return images, has_drawing, _join_drawing_preview(txbx_texts)


def _enrich_source_meta(
    base_meta: dict[str, Any],
    *,
    alignment: str | None,
    style_id: str | None,
    style_name: str | None,
    is_toc: bool,
    is_caption_style: bool,
    images: list[dict[str, Any]],
    has_drawing: bool,
    drawing_text_preview: str,
) -> dict[str, Any]:
    meta = dict(base_meta)
    if alignment is not None:
        meta["alignment"] = alignment
    if style_id is not None:
        meta["style_id"] = style_id
    if style_name is not None:
        meta["style_name"] = style_name
    if is_toc:
        meta["is_toc"] = True
    if is_caption_style:
        meta["is_caption_style"] = True
    if images:
        meta["images"] = images
    if has_drawing:
        meta["has_drawing"] = True
    if drawing_text_preview:
        meta["drawing_text_preview"] = drawing_text_preview
    return meta


def _read_zip_member(zf: zipfile.ZipFile, name: str) -> bytes | None:
    try:
        return zf.read(name)
    except KeyError:
        return None


def parse_docx(file_path: Path) -> ParsedDocument:
    path = Path(file_path)
    try:
        with zipfile.ZipFile(path, "r") as zf:
            zip_names = set(zf.namelist())
            document_xml = zf.read("word/document.xml")
            styles_xml = _read_zip_member(zf, "word/styles.xml")
            numbering_xml = _read_zip_member(zf, "word/numbering.xml")
            rels_xml = _read_zip_member(zf, "word/_rels/document.xml.rels")

        doc_root = etree.fromstring(document_xml, parser=_make_xml_parser())
        body = doc_root.find(f"{W}body")
        if body is None:
            return ParsedDocument(file_format="docx", blocks=[], tables=[], has_tracked_changes=False)

        style_headings = _load_style_heading_map(styles_xml)
        numbering = NumberingResolver(numbering_xml, styles_xml)
        rel_media_map = _load_document_media_rels(rels_xml, zip_names)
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
            text, protected_spans, has_revision, field_instructions = _extract_paragraph(child)
            images, has_drawing, drawing_text_preview = _extract_paragraph_visuals(
                child, rel_media_map
            )
            if has_revision:
                has_tracked_changes = True

            has_text_or_prefix = bool(text.strip() or auto_prefix is not None)
            has_visual = bool(images or has_drawing)
            if has_text_or_prefix or has_visual:
                alignment, style_id, style_name, is_caption_style, is_toc = (
                    _resolve_paragraph_style_meta(child, style_headings, field_instructions)
                )
                source_meta = _enrich_source_meta(
                    {"para_idx": body_para_idx},
                    alignment=alignment,
                    style_id=style_id,
                    style_name=style_name,
                    is_toc=is_toc,
                    is_caption_style=is_caption_style,
                    images=images,
                    has_drawing=has_drawing,
                    drawing_text_preview=drawing_text_preview,
                )
                order_index = len(blocks)
                if has_text_or_prefix:
                    heading_level = _detect_heading_level(child, style_headings)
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
                            source_meta=source_meta,
                        )
                    )
                else:
                    blocks.append(
                        DocumentBlock(
                            block_id=f"b{order_index}",
                            block_type="paragraph",
                            order_index=order_index,
                            heading_level=None,
                            auto_number_prefix=None,
                            original_text="",
                            text="",
                            editable=False,
                            protected_spans=[],
                            source_meta=source_meta,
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
                        text, protected_spans, has_revision, field_instructions = (
                            _extract_paragraph(p_elem)
                        )
                        images, has_drawing, drawing_text_preview = _extract_paragraph_visuals(
                            p_elem, rel_media_map
                        )
                        if has_revision:
                            has_tracked_changes = True

                        has_text_or_prefix = bool(text.strip() or auto_prefix is not None)
                        has_visual = bool(images or has_drawing)
                        if has_text_or_prefix or has_visual:
                            alignment, style_id, style_name, is_caption_style, is_toc = (
                                _resolve_paragraph_style_meta(
                                    p_elem, style_headings, field_instructions
                                )
                            )
                            source_meta = _enrich_source_meta(
                                {
                                    "table_idx": table_idx,
                                    "row_idx": r_idx,
                                    "col_idx": tc_idx,
                                    "para_idx": p_idx,
                                },
                                alignment=alignment,
                                style_id=style_id,
                                style_name=style_name,
                                is_toc=is_toc,
                                is_caption_style=is_caption_style,
                                images=images,
                                has_drawing=has_drawing,
                                drawing_text_preview=drawing_text_preview,
                            )
                            order_index = len(blocks)
                            block_id = f"b{order_index}"
                            if has_text_or_prefix:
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
                                        source_meta=source_meta,
                                    )
                                )
                            else:
                                blocks.append(
                                    DocumentBlock(
                                        block_id=block_id,
                                        block_type="table_cell",
                                        order_index=order_index,
                                        heading_level=None,
                                        auto_number_prefix=None,
                                        original_text="",
                                        text="",
                                        editable=False,
                                        protected_spans=[],
                                        source_meta=source_meta,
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
