from __future__ import annotations

import os
import posixpath
import re
import tempfile
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from lxml import etree

from app.documents.docx_parser import (
    A_NS,
    MC_NS,
    O_NS,
    R_NS,
    V_NS,
    WP_NS,
    _is_safe_media_filename,
    _load_document_media_rels,
)
from app.documents.docx_writer import (
    CT_NS,
    DOC_RELS_ZIP_PATH,
    REL_NS,
    _sanitize_xml_text,
    export_modified_docx,
)
from app.documents.numbering import W_NS, W, _make_xml_parser
from app.models.schemas import DocumentBlock

PIC_NS = "http://schemas.openxmlformats.org/drawingml/2006/picture"
PIC_URI = "http://schemas.openxmlformats.org/drawingml/2006/picture"

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_VECTOR_MEDIA_EXTS: frozenset[str] = frozenset({".emf", ".wmf"})

# Default fallback dimensions (300pt x 200pt) when legacy VML shape omits style dimensions.
_DEFAULT_WIDTH_EMU = 300 * 12700
_DEFAULT_HEIGHT_EMU = 200 * 12700
_MIN_DIM_EMU = 12700  # 1pt floor for computed aspect fallbacks

_VML_DIM_RE = re.compile(
    r"^([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*(pt|in|cm|mm|px|pc|emu)?$",
    re.IGNORECASE,
)
_UNIT_TO_EMU: dict[str, float] = {
    "pt": 12700.0,
    "in": 914400.0,
    "cm": 360000.0,
    "mm": 36000.0,
    "px": 9525.0,
    "pc": 152400.0,
    "emu": 1.0,
}

_SKIPPED_ANCESTOR_TAGS: frozenset[str] = frozenset(
    {
        f"{{{MC_NS}}}Fallback",
        f"{W}del",
        f"{W}moveFrom",
    }
)


def _parse_vml_dimension_emu(value: str) -> int | None:
    match = _VML_DIM_RE.match(value.strip())
    if not match:
        return None
    num = float(match.group(1))
    if num <= 0:
        return None
    unit = (match.group(2) or "pt").lower()
    factor = _UNIT_TO_EMU.get(unit)
    if factor is None:
        return None
    emu = round(num * factor)
    return emu if emu > 0 else None


def _parse_vml_style_emu(style_str: str | None) -> tuple[int | None, int | None]:
    if not style_str:
        return None, None
    width_emu: int | None = None
    height_emu: int | None = None
    for item in style_str.split(";"):
        if ":" not in item:
            continue
        key, val = item.split(":", 1)
        k = key.strip().lower()
        if k == "width":
            width_emu = _parse_vml_dimension_emu(val)
        elif k == "height":
            height_emu = _parse_vml_dimension_emu(val)
    return width_emu, height_emu


def _extract_vml_dimensions_emu(
    imagedata_elem: etree._Element,
    pict_elem: etree._Element,
) -> tuple[int, int]:
    cx: int | None = None
    cy: int | None = None
    curr = imagedata_elem.getparent()
    while curr is not None and curr is not pict_elem:
        style_str = curr.get("style")
        if style_str:
            w_emu, h_emu = _parse_vml_style_emu(style_str)
            if cx is None and w_emu is not None:
                cx = w_emu
            if cy is None and h_emu is not None:
                cy = h_emu
            if cx is not None and cy is not None:
                break
        curr = curr.getparent()

    if cx is None and cy is None:
        return _DEFAULT_WIDTH_EMU, _DEFAULT_HEIGHT_EMU
    if cx is not None and cy is None:
        return cx, max(_MIN_DIM_EMU, round(cx * 2 / 3))
    if cy is not None and cx is None:
        return max(_MIN_DIM_EMU, round(cy * 3 / 2)), cy
    assert cx is not None and cy is not None
    return cx, cy


def _is_inside_skipped_ancestor(elem: etree._Element) -> bool:
    curr = elem.getparent()
    while curr is not None:
        if curr.tag in _SKIPPED_ANCESTOR_TAGS:
            return True
        curr = curr.getparent()
    return False


def _find_max_drawing_id(doc_root: etree._Element) -> int:
    max_id = 0
    for tag in (f"{{{WP_NS}}}docPr", f"{{{PIC_NS}}}cNvPr"):
        for elem in doc_root.findall(f".//{tag}"):
            raw_id = elem.get("id")
            if raw_id is None:
                continue
            try:
                val = int(raw_id)
            except ValueError:
                continue
            max_id = max(max_id, val)
    return max_id


def _build_inline_drawing(
    rel_id: str,
    cx: int,
    cy: int,
    docpr_id: int,
    pic_id: int,
    name: str,
) -> etree._Element:
    safe_name = _sanitize_xml_text(name).strip() or f"Picture {docpr_id}"

    drawing = etree.Element(
        f"{W}drawing",
        nsmap={
            "w": W_NS,
            "wp": WP_NS,
            "a": A_NS,
            "pic": PIC_NS,
            "r": R_NS,
        },
    )
    inline = etree.SubElement(
        drawing,
        f"{{{WP_NS}}}inline",
        attrib={"distT": "0", "distB": "0", "distL": "0", "distR": "0"},
    )
    etree.SubElement(inline, f"{{{WP_NS}}}extent", attrib={"cx": str(cx), "cy": str(cy)})
    etree.SubElement(
        inline,
        f"{{{WP_NS}}}effectExtent",
        attrib={"l": "0", "t": "0", "r": "0", "b": "0"},
    )
    etree.SubElement(
        inline,
        f"{{{WP_NS}}}docPr",
        attrib={"id": str(docpr_id), "name": safe_name},
    )
    cnv_gf_pr = etree.SubElement(inline, f"{{{WP_NS}}}cNvGraphicFramePr")
    etree.SubElement(
        cnv_gf_pr,
        f"{{{A_NS}}}graphicFrameLocks",
        attrib={"noChangeAspect": "1"},
    )

    graphic = etree.SubElement(inline, f"{{{A_NS}}}graphic")
    graphic_data = etree.SubElement(
        graphic,
        f"{{{A_NS}}}graphicData",
        attrib={"uri": PIC_URI},
    )
    pic = etree.SubElement(graphic_data, f"{{{PIC_NS}}}pic")

    nv_pic_pr = etree.SubElement(pic, f"{{{PIC_NS}}}nvPicPr")
    etree.SubElement(
        nv_pic_pr,
        f"{{{PIC_NS}}}cNvPr",
        attrib={"id": str(pic_id), "name": safe_name},
    )
    etree.SubElement(nv_pic_pr, f"{{{PIC_NS}}}cNvPicPr")

    blip_fill = etree.SubElement(pic, f"{{{PIC_NS}}}blipFill")
    etree.SubElement(blip_fill, f"{{{A_NS}}}blip", attrib={f"{{{R_NS}}}embed": rel_id})
    stretch = etree.SubElement(blip_fill, f"{{{A_NS}}}stretch")
    etree.SubElement(stretch, f"{{{A_NS}}}fillRect")

    sp_pr = etree.SubElement(pic, f"{{{PIC_NS}}}spPr")
    xfrm = etree.SubElement(sp_pr, f"{{{A_NS}}}xfrm")
    etree.SubElement(xfrm, f"{{{A_NS}}}off", attrib={"x": "0", "y": "0"})
    etree.SubElement(xfrm, f"{{{A_NS}}}ext", attrib={"cx": str(cx), "cy": str(cy)})
    prst_geom = etree.SubElement(sp_pr, f"{{{A_NS}}}prstGeom", attrib={"prst": "rect"})
    etree.SubElement(prst_geom, f"{{{A_NS}}}avLst")

    return drawing


def _normalize_vml_images_in_document(
    doc_root: etree._Element,
    valid_rel_ids: set[str],
) -> bool:
    """Rewrite active `<w:pict>` raster image containers to OOXML `<w:drawing>` inline pictures."""
    next_id = _find_max_drawing_id(doc_root) + 1
    modified = False

    # Snapshot candidates first since we mutate the parent element during replacement.
    pict_nodes = doc_root.findall(f".//{W}pict")
    for pict in pict_nodes:
        if _is_inside_skipped_ancestor(pict):
            continue
        # Keep pure VML flowcharts or composite diagrams containing textboxes/vector lines intact.
        if (
            pict.find(f".//{W}txbxContent") is not None
            or pict.find(f".//{{{V_NS}}}textbox") is not None
            or any(
                pict.find(f".//{{{V_NS}}}{line_tag}") is not None
                for line_tag in ("line", "polyline", "curve", "arc")
            )
        ):
            continue

        imagedata_nodes = pict.findall(f".//{{{V_NS}}}imagedata")
        if not imagedata_nodes:
            continue

        specs: list[tuple[str, int, int, str]] = []
        for img_node in imagedata_nodes:
            rel_id = (
                img_node.get(f"{{{R_NS}}}id")
                or img_node.get(f"{{{O_NS}}}relid")
                or ""
            ).strip()
            if not rel_id or rel_id not in valid_rel_ids:
                continue
            cx, cy = _extract_vml_dimensions_emu(img_node, pict)
            parent_shape = img_node.getparent()
            raw_title = (
                img_node.get(f"{{{O_NS}}}title")
                or (parent_shape.get("alt") if parent_shape is not None else None)
                or ""
            )
            specs.append((rel_id, cx, cy, raw_title))

        if not specs:
            continue

        parent = pict.getparent()
        if parent is None:
            continue

        idx = list(parent).index(pict)
        new_drawings: list[etree._Element] = []
        for rel_id, cx, cy, title in specs:
            docpr_id = next_id
            next_id += 1
            pic_id = next_id
            next_id += 1
            new_drawings.append(
                _build_inline_drawing(rel_id, cx, cy, docpr_id, pic_id, title)
            )

        for offset, drawing_elem in enumerate(new_drawings):
            parent.insert(idx + offset, drawing_elem)
        if pict.tail:
            new_drawings[-1].tail = (new_drawings[-1].tail or "") + pict.tail
        parent.remove(pict)
        modified = True

    return modified


def _ensure_png_content_type(content_types_bytes: bytes) -> bytes:
    root = etree.fromstring(content_types_bytes, parser=_make_xml_parser())
    for elem in root.findall(f"{{{CT_NS}}}Default"):
        if (elem.get("Extension") or "").strip().lower() == "png":
            return content_types_bytes

    default_elem = etree.Element(f"{{{CT_NS}}}Default")
    default_elem.set("Extension", "png")
    default_elem.set("ContentType", "image/png")

    first_override_idx: int | None = None
    for idx, child in enumerate(root):
        if child.tag == f"{{{CT_NS}}}Override":
            first_override_idx = idx
            break
    if first_override_idx is not None:
        root.insert(first_override_idx, default_elem)
    else:
        root.append(default_elem)

    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _allocate_png_media_name(orig_media_name: str, used_zip_names: set[str]) -> str:
    stem = Path(orig_media_name).stem or "vector"
    candidate = f"{stem}.png"
    idx = 1
    while f"word/media/{candidate}" in used_zip_names:
        candidate = f"{stem}_preview_{idx}.png"
        idx += 1
    used_zip_names.add(f"word/media/{candidate}")
    return candidate


def _convert_vector_media_for_preview(
    zin: zipfile.ZipFile,
    rels_bytes: bytes | None,
    content_types_bytes: bytes | None,
    libreoffice_converter: Any | None,
) -> tuple[dict[str, bytes], bytes | None]:
    """Optionally convert `.emf`/`.wmf` media referenced by `document.xml.rels` into `.png`."""
    if not rels_bytes or libreoffice_converter is None:
        return {}, rels_bytes
    if not getattr(libreoffice_converter, "available", False):
        return {}, rels_bytes
    convert_fn = getattr(libreoffice_converter, "convert_vector_image_to_png", None)
    if not callable(convert_fn):
        return {}, rels_bytes

    zip_names = set(zin.namelist())
    used_zip_names = set(zip_names)
    rels_root = etree.fromstring(rels_bytes, parser=_make_xml_parser())

    replacements: dict[str, bytes] = {}
    converted_target_by_member: dict[str, str | None] = {}
    rels_changed = False

    for rel in rels_root.findall(f"{{{REL_NS}}}Relationship"):
        if (rel.get("TargetMode") or "").strip().lower() == "external":
            continue
        raw_target = (rel.get("Target") or "").strip()
        if not raw_target:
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

        member = f"word/media/{media_name}"
        if member not in zip_names and "%" in media_name:
            decoded = unquote(media_name)
            if _is_safe_media_filename(decoded) and f"word/media/{decoded}" in zip_names:
                media_name = decoded
                member = f"word/media/{media_name}"

        if member not in zip_names:
            continue

        ext = Path(media_name).suffix.lower()
        if ext not in _VECTOR_MEDIA_EXTS:
            continue

        if member not in converted_target_by_member:
            png_bytes: bytes | None = None
            try:
                raw_bytes = zin.read(member)
                result = convert_fn(raw_bytes, ext)
                if isinstance(result, (bytes, bytearray)) and bytes(result).startswith(
                    _PNG_SIGNATURE
                ):
                    png_bytes = bytes(result)
            except Exception:  # noqa: BLE001
                png_bytes = None

            if png_bytes is not None:
                new_png_name = _allocate_png_media_name(media_name, used_zip_names)
                replacements[f"word/media/{new_png_name}"] = png_bytes
                converted_target_by_member[member] = f"media/{new_png_name}"
            else:
                converted_target_by_member[member] = None

        new_target = converted_target_by_member[member]
        if new_target is not None:
            rel.set("Target", new_target)
            rels_changed = True

    if not rels_changed:
        return {}, rels_bytes

    new_rels_bytes = etree.tostring(
        rels_root, xml_declaration=True, encoding="UTF-8", standalone=True
    )
    replacements[DOC_RELS_ZIP_PATH] = new_rels_bytes
    if content_types_bytes is not None:
        replacements["[Content_Types].xml"] = _ensure_png_content_type(content_types_bytes)
    return replacements, new_rels_bytes


def _verify_preview_docx(docx_path: Path) -> None:
    with zipfile.ZipFile(docx_path, "r") as zf:
        bad_member = zf.testzip()
        if bad_member is not None:
            raise ValueError(f"Preview .docx zip corruption in member: {bad_member}")
        names = set(zf.namelist())
        for required in ("word/document.xml", "[Content_Types].xml"):
            if required not in names:
                raise ValueError(f"Preview .docx missing required part: {required}")
            etree.fromstring(zf.read(required), parser=_make_xml_parser())
        if DOC_RELS_ZIP_PATH in names:
            etree.fromstring(zf.read(DOC_RELS_ZIP_PATH), parser=_make_xml_parser())


def _write_repacked_docx(
    base_docx_path: Path,
    output_path: Path,
    replacements: dict[str, bytes],
) -> Path:
    dst = Path(output_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{dst.name}.",
        suffix=".tmp",
        dir=str(dst.parent),
    )
    os.close(fd)
    tmp_path = Path(tmp_name)

    try:
        with zipfile.ZipFile(base_docx_path, "r") as zin, zipfile.ZipFile(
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
                    safe_dt = (
                        info.date_time
                        if info.date_time[0] >= 1980
                        else (1980, 1, 1, 0, 0, 0)
                    )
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

        _verify_preview_docx(tmp_path)
        tmp_path.replace(dst)
        return dst
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def build_preview_docx(
    source_docx_path: Path,
    blocks: list[DocumentBlock],
    output_path: Path,
    libreoffice_converter: Any | None = None,
) -> Path:
    """Build a preview-optimized `.docx` with current edits and VML->DrawingML normalization.

    Never modifies ``source_docx_path``; writes ``output_path`` atomically after integrity checks.
    """
    src = Path(source_docx_path)
    if not src.is_file():
        raise FileNotFoundError(f"Source .docx file not found: {src}")

    with tempfile.TemporaryDirectory(prefix="wordcheck_preview_prep_") as tmp_dir_str:
        edited_tmp = Path(tmp_dir_str) / "edited.docx"
        export_modified_docx(src, blocks, edited_tmp)

        with zipfile.ZipFile(edited_tmp, "r") as zin:
            zip_names = set(zin.namelist())
            doc_xml_bytes = zin.read("word/document.xml")
            rels_bytes = zin.read(DOC_RELS_ZIP_PATH) if DOC_RELS_ZIP_PATH in zip_names else None
            ct_bytes = (
                zin.read("[Content_Types].xml") if "[Content_Types].xml" in zip_names else None
            )

            replacements, effective_rels_bytes = _convert_vector_media_for_preview(
                zin,
                rels_bytes,
                ct_bytes,
                libreoffice_converter,
            )

        effective_zip_names = zip_names | set(replacements.keys())
        media_rels = _load_document_media_rels(effective_rels_bytes, effective_zip_names)
        valid_rel_ids = {
            rid
            for rid, media_name in media_rels.items()
            if f"word/media/{media_name}" in effective_zip_names
        }

        doc_root = etree.fromstring(doc_xml_bytes, parser=_make_xml_parser())
        if _normalize_vml_images_in_document(doc_root, valid_rel_ids):
            replacements["word/document.xml"] = etree.tostring(
                doc_root, xml_declaration=True, encoding="UTF-8", standalone=True
            )

        return _write_repacked_docx(edited_tmp, output_path, replacements)
