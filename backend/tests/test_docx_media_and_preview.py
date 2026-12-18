from __future__ import annotations

import zipfile
from pathlib import Path

from app.config import RuntimeConfig
from app.documents.docx_parser import parse_docx
from app.documents.docx_writer import (
    export_commented_edited_docx,
    export_modified_docx,
)
from app.documents.numbering import W_NS, W, _make_xml_parser
from app.main import create_app
from fastapi.testclient import TestClient
from lxml import etree
from tests.helpers import make_issue

R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
PIC_NS = "http://schemas.openxmlformats.org/drawingml/2006/picture"
V_NS = "urn:schemas-microsoft-com:vml"
O_NS = "urn:schemas-microsoft-com:office:office"
MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"
WPS_NS = "http://schemas.microsoft.com/office/word/2010/wordprocessingShape"

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

# Minimal valid 1x1 transparent PNG bytes.
SAMPLE_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)
SAMPLE_JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
SAMPLE_EMF_BYTES = b"\x01\x00\x00\x00EMF-PLACEHOLDER-BYTES"
SAMPLE_WMF_BYTES = b"\xd7\xcd\xc6\x9aWMF-PLACEHOLDER-BYTES"
SAMPLE_SVG_BYTES = (
    b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
    b'<rect width="10" height="10" fill="red"/></svg>'
)

CONTENT_TYPES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Default Extension="png" ContentType="image/png"/>
  <Default Extension="jpeg" ContentType="image/jpeg"/>
  <Default Extension="emf" ContentType="image/x-emf"/>
  <Default Extension="wmf" ContentType="image/x-wmf"/>
  <Default Extension="svg" ContentType="image/svg+xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>
"""

ROOT_RELS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>
"""


def _build_doc_rels(entries: list[tuple[str, str, str | None]]) -> str:
    """Build word/_rels/document.xml.rels from (id, target, target_mode) tuples."""
    lines = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">',
    ]
    for rid, target, mode in entries:
        mode_attr = f' TargetMode="{mode}"' if mode else ""
        lines.append(
            f'  <Relationship Id="{rid}" '
            f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
            f'Target="{target}"{mode_attr}/>'
        )
    lines.append("</Relationships>")
    return "\n".join(lines)


def _write_docx(
    path: Path,
    document_xml: str,
    *,
    styles_xml: str | None = None,
    doc_rels_xml: str | None = None,
    media_files: dict[str, bytes] | None = None,
) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", ROOT_RELS_XML)
        zf.writestr("word/document.xml", document_xml)
        if styles_xml is not None:
            zf.writestr("word/styles.xml", styles_xml)
        if doc_rels_xml is not None:
            zf.writestr("word/_rels/document.xml.rels", doc_rels_xml)
        if media_files:
            for name, data in media_files.items():
                zf.writestr(f"word/media/{name}", data)
    return path


def _drawingml_run(rel_id: str, cx: int = 2540000, cy: int = 1270000) -> str:
    return f"""
      <w:r>
        <w:drawing>
          <wp:inline distT="0" distB="0" distL="0" distR="0">
            <wp:extent cx="{cx}" cy="{cy}"/>
            <a:graphic>
              <a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">
                <pic:pic>
                  <pic:blipFill>
                    <a:blip r:embed="{rel_id}"/>
                  </pic:blipFill>
                </pic:pic>
              </a:graphicData>
            </a:graphic>
          </wp:inline>
        </w:drawing>
      </w:r>
    """


def _vml_image_run(rel_id: str, style: str = "width:300pt;height:150pt", *, use_relid: bool = False) -> str:
    attr = f'o:relid="{rel_id}"' if use_relid else f'r:id="{rel_id}"'
    return f"""
      <w:r>
        <w:pict>
          <v:shape id="_x0000_i1025" style="{style}">
            <v:imagedata {attr}/>
          </v:shape>
        </w:pict>
      </w:r>
    """


def _doc_envelope(body_inner: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W_NS}"
            xmlns:r="{R_NS}"
            xmlns:a="{A_NS}"
            xmlns:wp="{WP_NS}"
            xmlns:pic="{PIC_NS}"
            xmlns:v="{V_NS}"
            xmlns:o="{O_NS}"
            xmlns:mc="{MC_NS}"
            xmlns:wps="{WPS_NS}">
  <w:body>
{body_inner}
  </w:body>
</w:document>
"""


# ---------------------------------------------------------------------------
# Case 1: DrawingML & VML image extraction (renderable vs non-renderable, table cell)
# ---------------------------------------------------------------------------
def test_extract_drawingml_and_vml_images_with_renderable_flags_and_table_cells(
    tmp_path: Path,
) -> None:
    rels = _build_doc_rels(
        [
            ("rId1", "media/photo.png", None),
            ("rId2", "/word/media/legacy.jpeg", None),
            ("rId3", "../word/media/diagram.emf", None),
            ("rId4", "media/vector.wmf", None),
            ("rId5", "media/cell_pic.png", None),
            ("rIdExt", "https://example.com/remote.png", "External"),
        ]
    )
    body = f"""
    <w:p><w:r><w:t>图前说明段落</w:t></w:r></w:p>
    <w:p>{_drawingml_run("rId1", cx=3810000, cy=2540000)}</w:p>
    <w:p>{_vml_image_run("rId2", style="mso-width-percent:100;width:5in;height:2.54cm")}</w:p>
    <w:p>{_vml_image_run("rId3", style="width:100mm;height:96px", use_relid=True)}</w:p>
    <w:p>{_drawingml_run("rId4", cx=1270000, cy=635000)}</w:p>
    <w:p>{_drawingml_run("rIdExt", cx=1270000, cy=635000)}<w:r><w:t>外部链接图片段落</w:t></w:r></w:p>
    <w:tbl>
      <w:tr>
        <w:tc><w:p>{_drawingml_run("rId5", cx=1270000, cy=1270000)}</w:p></w:tc>
        <w:tc><w:p><w:r><w:t>单元格文字</w:t></w:r></w:p></w:tc>
      </w:tr>
    </w:tbl>
    """
    doc_path = _write_docx(
        tmp_path / "images.docx",
        _doc_envelope(body),
        doc_rels_xml=rels,
        media_files={
            "photo.png": SAMPLE_PNG_BYTES,
            "legacy.jpeg": SAMPLE_JPEG_BYTES,
            "diagram.emf": SAMPLE_EMF_BYTES,
            "vector.wmf": SAMPLE_WMF_BYTES,
            "cell_pic.png": SAMPLE_PNG_BYTES,
        },
    )

    parsed = parse_docx(doc_path)
    # Reading order: text(0), png(1), jpeg(2), emf(3), wmf(4), ext-text(5), cell-img(6), cell-text(7)
    assert len(parsed.blocks) == 8
    assert [b.order_index for b in parsed.blocks] == list(range(8))

    # Pure DrawingML PNG paragraph
    png_blk = parsed.blocks[1]
    assert png_blk.block_type == "paragraph"
    assert png_blk.text == ""
    assert png_blk.original_text == ""
    assert png_blk.editable is False
    assert png_blk.source_meta["para_idx"] == 1
    assert "has_drawing" not in png_blk.source_meta
    assert png_blk.source_meta["images"] == [
        {
            "media_name": "photo.png",
            "rel_id": "rId1",
            "content_type": "image/png",
            "renderable": True,
            "width_pt": 300.0,
            "height_pt": 200.0,
            "source_kind": "drawingml",
        }
    ]

    # Pure VML JPEG paragraph (5in = 360pt, 2.54cm = 72pt)
    jpeg_blk = parsed.blocks[2]
    assert jpeg_blk.editable is False
    assert jpeg_blk.source_meta["para_idx"] == 2
    assert jpeg_blk.source_meta["images"] == [
        {
            "media_name": "legacy.jpeg",
            "rel_id": "rId2",
            "content_type": "image/jpeg",
            "renderable": True,
            "width_pt": 360.0,
            "height_pt": 72.0,
            "source_kind": "vml",
        }
    ]

    # Pure VML EMF via o:relid (non-renderable, 100mm ~= 283.46pt, 96px = 72pt)
    emf_blk = parsed.blocks[3]
    assert emf_blk.editable is False
    emf_img = emf_blk.source_meta["images"][0]
    assert emf_img["media_name"] == "diagram.emf"
    assert emf_img["rel_id"] == "rId3"
    assert emf_img["content_type"] == "image/x-emf"
    assert emf_img["renderable"] is False
    assert emf_img["source_kind"] == "vml"
    assert abs(emf_img["width_pt"] - 283.46) < 0.05
    assert emf_img["height_pt"] == 72.0

    # DrawingML WMF (non-renderable)
    wmf_blk = parsed.blocks[4]
    assert wmf_blk.editable is False
    wmf_img = wmf_blk.source_meta["images"][0]
    assert wmf_img["media_name"] == "vector.wmf"
    assert wmf_img["content_type"] == "image/x-wmf"
    assert wmf_img["renderable"] is False
    assert wmf_img["width_pt"] == 100.0
    assert wmf_img["height_pt"] == 50.0
    assert wmf_img["source_kind"] == "drawingml"

    # External TargetMode="External" must be skipped cleanly
    ext_blk = parsed.blocks[5]
    assert ext_blk.text == "外部链接图片段落"
    assert "images" not in ext_blk.source_meta

    # Table cell pure-image block preserved as read-only table_cell in TableContainer
    cell_img_blk = parsed.blocks[6]
    assert cell_img_blk.block_type == "table_cell"
    assert cell_img_blk.text == ""
    assert cell_img_blk.original_text == ""
    assert cell_img_blk.editable is False
    assert cell_img_blk.source_meta["table_idx"] == 0
    assert cell_img_blk.source_meta["row_idx"] == 0
    assert cell_img_blk.source_meta["col_idx"] == 0
    assert cell_img_blk.source_meta["para_idx"] == 0
    assert len(cell_img_blk.source_meta["images"]) == 1
    assert cell_img_blk.source_meta["images"][0]["media_name"] == "cell_pic.png"
    assert parsed.tables[0].cells[0]["block_ids"] == [cell_img_blk.block_id]


# ---------------------------------------------------------------------------
# Case 2: Review Focus #2 — <mc:AlternateContent> deduplication
# ---------------------------------------------------------------------------
def test_alternate_content_deduplicates_choice_and_fallback_images(tmp_path: Path) -> None:
    rels = _build_doc_rels([("rId10", "media/unique_fig.png", None)])
    body = f"""
    <w:p>
      <w:r>
        <mc:AlternateContent>
          <mc:Choice Requires="wps">
            <w:drawing>
              <wp:inline>
                <wp:extent cx="2540000" cy="1270000"/>
                <a:graphic>
                  <a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">
                    <pic:pic>
                      <pic:blipFill>
                        <a:blip r:embed="rId10"/>
                      </pic:blipFill>
                    </pic:pic>
                  </a:graphicData>
                </a:graphic>
              </wp:inline>
            </w:drawing>
          </mc:Choice>
          <mc:Fallback>
            <w:pict>
              <v:shape id="_x0000_i2000" style="width:200pt;height:100pt">
                <v:imagedata r:id="rId10"/>
              </v:shape>
            </w:pict>
          </mc:Fallback>
        </mc:AlternateContent>
      </w:r>
    </w:p>
    <w:p>
      <mc:AlternateContent>
        <mc:Choice Requires="wps">
          {_drawingml_run("rId10", cx=1270000, cy=1270000)}
        </mc:Choice>
        <mc:Fallback>
          {_vml_image_run("rId10", style="width:100pt;height:100pt")}
        </mc:Fallback>
      </mc:AlternateContent>
    </w:p>
    """
    doc_path = _write_docx(
        tmp_path / "alternate_content.docx",
        _doc_envelope(body),
        doc_rels_xml=rels,
        media_files={"unique_fig.png": SAMPLE_PNG_BYTES},
    )

    parsed = parse_docx(doc_path)
    assert len(parsed.blocks) == 2

    # First paragraph: AlternateContent inside <w:r> yields exactly 1 DrawingML image
    imgs0 = parsed.blocks[0].source_meta["images"]
    assert len(imgs0) == 1
    assert imgs0[0]["media_name"] == "unique_fig.png"
    assert imgs0[0]["source_kind"] == "drawingml"
    assert imgs0[0]["width_pt"] == 200.0
    assert imgs0[0]["height_pt"] == 100.0

    # Second paragraph: AlternateContent directly inside <w:p> also yields exactly 1 image
    imgs1 = parsed.blocks[1].source_meta["images"]
    assert len(imgs1) == 1
    assert imgs1[0]["media_name"] == "unique_fig.png"
    assert imgs1[0]["source_kind"] == "drawingml"


# ---------------------------------------------------------------------------
# Case 3: Pure VML flowchart drawing with <w:txbxContent> preview (<= 200 chars)
# ---------------------------------------------------------------------------
def test_vml_flowchart_preserves_has_drawing_and_text_preview_readonly(tmp_path: Path) -> None:
    long_step = "超长工艺节点描述" * 35  # > 200 chars to verify truncation cap
    body = f"""
    <w:p>
      <w:r>
        <w:pict>
          <v:group style="width:420pt;height:160pt">
            <v:rect style="width:100pt;height:40pt">
              <v:textbox>
                <w:txbxContent>
                  <w:p><w:r><w:t>原料领用</w:t></w:r></w:p>
                </w:txbxContent>
              </v:textbox>
            </v:rect>
            <v:line from="100pt,20pt" to="140pt,20pt"/>
            <v:rect style="width:120pt;height:40pt">
              <v:textbox>
                <w:txbxContent>
                  <w:p><w:r><w:t>电极涂敷</w:t></w:r></w:p>
                  <w:p><w:r><w:t>喷砂烘干</w:t></w:r></w:p>
                </w:txbxContent>
              </v:textbox>
            </v:rect>
          </v:group>
        </w:pict>
      </w:r>
    </w:p>
    <w:p>
      <w:r>
        <w:pict>
          <v:rect style="width:300pt;height:80pt">
            <v:textbox>
              <w:txbxContent>
                <w:p><w:r><w:t>{long_step}</w:t></w:r></w:p>
              </w:txbxContent>
            </v:textbox>
          </v:rect>
        </w:pict>
      </w:r>
    </w:p>
    """
    doc_path = _write_docx(tmp_path / "flowchart.docx", _doc_envelope(body))

    parsed = parse_docx(doc_path)
    assert len(parsed.blocks) == 2

    flow_blk = parsed.blocks[0]
    assert flow_blk.block_type == "paragraph"
    assert flow_blk.text == ""
    assert flow_blk.original_text == ""
    assert flow_blk.editable is False
    assert flow_blk.source_meta["para_idx"] == 0
    assert flow_blk.source_meta["has_drawing"] is True
    preview = flow_blk.source_meta["drawing_text_preview"]
    assert "原料领用" in preview
    assert "电极涂敷" in preview
    assert "喷砂烘干" in preview
    assert len(preview) <= 200
    assert "images" not in flow_blk.source_meta

    long_blk = parsed.blocks[1]
    assert long_blk.editable is False
    assert long_blk.source_meta["has_drawing"] is True
    assert 0 < len(long_blk.source_meta["drawing_text_preview"]) <= 200


# ---------------------------------------------------------------------------
# Case 4: Alignment (direct & inherited), Caption/题注 style, TOC1 + PAGEREF
# ---------------------------------------------------------------------------
def test_alignment_inheritance_caption_style_and_toc_markers(tmp_path: Path) -> None:
    styles_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="{W_NS}">
  <w:style w:type="paragraph" w:styleId="CenteredBase">
    <w:name w:val="Centered Base"/>
    <w:pPr><w:jc w:val="center"/></w:pPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="FigCaption">
    <w:name w:val="题注"/>
    <w:basedOn w:val="CenteredBase"/>
  </w:style>
  <w:style w:type="paragraph" w:styleId="TOC1">
    <w:name w:val="toc 1"/>
    <w:pPr><w:jc w:val="both"/></w:pPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="LoopA">
    <w:name w:val="Loop A"/>
    <w:basedOn w:val="LoopB"/>
  </w:style>
  <w:style w:type="paragraph" w:styleId="LoopB">
    <w:name w:val="Loop B"/>
    <w:basedOn w:val="LoopA"/>
  </w:style>
</w:styles>
"""
    body = """
    <w:p>
      <w:pPr><w:pStyle w:val="FigCaption"/></w:pPr>
      <w:r><w:t>图 2.2-1  区域位置图</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="FigCaption"/><w:jc w:val="start"/></w:pPr>
      <w:r><w:t>覆盖为左对齐的图注</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:jc w:val="end"/></w:pPr>
      <w:r><w:t>右对齐落款</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="TOC1"/></w:pPr>
      <w:hyperlink w:anchor="_Toc1001">
        <w:r><w:t>15 附表</w:t></w:r>
        <w:r><w:tab/></w:r>
        <w:r><w:fldChar w:fldCharType="begin"/></w:r>
        <w:r><w:instrText xml:space="preserve"> PAGEREF _Toc1001 \\h </w:instrText></w:r>
        <w:r><w:fldChar w:fldCharType="separate"/></w:r>
        <w:r><w:t>90</w:t></w:r>
        <w:r><w:fldChar w:fldCharType="end"/></w:r>
      </w:hyperlink>
    </w:p>
    <w:p>
      <w:r><w:t>无样式但含 PAGEREF 域的目录行</w:t></w:r>
      <w:r><w:tab/></w:r>
      <w:fldSimple w:instr=" PAGEREF _Toc2002 \\h "><w:r><w:t>12</w:t></w:r></w:fldSimple>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="LoopA"/></w:pPr>
      <w:r><w:t>循环样式安全终止</w:t></w:r>
    </w:p>
    <w:p>
      <w:r><w:t>普通无样式段落</w:t></w:r>
    </w:p>
    """
    doc_path = _write_docx(tmp_path / "styles_meta.docx", _doc_envelope(body), styles_xml=styles_xml)
    parsed = parse_docx(doc_path)
    assert len(parsed.blocks) == 7

    # Inherited center alignment + 题注 caption style
    b0 = parsed.blocks[0]
    assert b0.source_meta["alignment"] == "center"
    assert b0.source_meta["style_id"] == "FigCaption"
    assert b0.source_meta["style_name"] == "题注"
    assert b0.source_meta["is_caption_style"] is True
    assert "is_toc" not in b0.source_meta

    # Direct start -> left overrides inherited center
    b1 = parsed.blocks[1]
    assert b1.source_meta["alignment"] == "left"
    assert b1.source_meta["is_caption_style"] is True

    # Direct end -> right
    b2 = parsed.blocks[2]
    assert b2.source_meta["alignment"] == "right"
    assert "style_id" not in b2.source_meta

    # TOC1 + PAGEREF
    b3 = parsed.blocks[3]
    assert b3.source_meta["style_id"] == "TOC1"
    assert b3.source_meta["style_name"] == "toc 1"
    assert b3.source_meta["alignment"] == "both"
    assert b3.source_meta["is_toc"] is True
    assert "is_caption_style" not in b3.source_meta

    # Unstyled paragraph with PAGEREF fldSimple -> is_toc=True
    b4 = parsed.blocks[4]
    assert b4.source_meta["is_toc"] is True

    # Circular basedOn terminates safely without alignment
    b5 = parsed.blocks[5]
    assert b5.source_meta["style_id"] == "LoopA"
    assert "alignment" not in b5.source_meta

    # Plain unstyled paragraph stays compact (backward-compatible)
    b6 = parsed.blocks[6]
    assert b6.source_meta == {"para_idx": 6}


# ---------------------------------------------------------------------------
# Case 5: GET /api/v1/sessions/{session_id}/media/{media_name}
# ---------------------------------------------------------------------------
def test_media_streaming_endpoint_security_headers_and_errors(tmp_path: Path) -> None:
    rels = _build_doc_rels(
        [
            ("rId1", "media/chart.png", None),
            ("rId2", "media/logo.svg", None),
            ("rId3", "media/legacy.emf", None),
        ]
    )
    body = (
        f"<w:p>{_drawingml_run('rId1')}</w:p>"
        f"<w:p>{_drawingml_run('rId2')}</w:p>"
        f"<w:p>{_vml_image_run('rId3')}</w:p>"
    )
    doc_path = _write_docx(
        tmp_path / "media_api.docx",
        _doc_envelope(body),
        doc_rels_xml=rels,
        media_files={
            "chart.png": SAMPLE_PNG_BYTES,
            "logo.svg": SAMPLE_SVG_BYTES,
            "legacy.emf": SAMPLE_EMF_BYTES,
        },
    )

    client = TestClient(create_app(RuntimeConfig(data_dir=tmp_path / "data")))

    upload_resp = client.post(
        "/api/v1/sessions/upload",
        files={"file": ("media_api.docx", doc_path.read_bytes(), DOCX_MIME)},
    )
    assert upload_resp.status_code == 200
    session_id = upload_resp.json()["id"]

    # 1. Valid PNG fetch
    png_resp = client.get(f"/api/v1/sessions/{session_id}/media/chart.png")
    assert png_resp.status_code == 200
    assert png_resp.content == SAMPLE_PNG_BYTES
    assert png_resp.headers["content-type"].startswith("image/png")
    assert png_resp.headers["cache-control"] == "private, max-age=3600"
    assert png_resp.headers["x-content-type-options"] == "nosniff"
    assert "content-security-policy" not in png_resp.headers

    # 2. Valid SVG fetch includes Content-Security-Policy: sandbox
    svg_resp = client.get(f"/api/v1/sessions/{session_id}/media/logo.svg")
    assert svg_resp.status_code == 200
    assert svg_resp.content == SAMPLE_SVG_BYTES
    assert svg_resp.headers["content-type"].startswith("image/svg+xml")
    assert svg_resp.headers["content-security-policy"] == "sandbox"
    assert svg_resp.headers["x-content-type-options"] == "nosniff"

    # 3. Valid EMF fetch returns image/x-emf
    emf_resp = client.get(f"/api/v1/sessions/{session_id}/media/legacy.emf")
    assert emf_resp.status_code == 200
    assert emf_resp.content == SAMPLE_EMF_BYTES
    assert emf_resp.headers["content-type"].startswith("image/x-emf")

    # 4. Path traversal attempts must NEVER read outside word/media/ and return 400/404
    for bad_path in [
        "..%2Fdocument.xml",
        "..%5Cdocument.xml",
        "sub/chart.png",
        "../document.xml",
        "..%2F..%2F_rels%2F.rels",
    ]:
        resp = client.get(f"/api/v1/sessions/{session_id}/media/{bad_path}")
        assert resp.status_code in (400, 404), f"Unexpected {resp.status_code} for {bad_path}"
        assert b"<w:document" not in resp.content

    # 5. Missing media asset -> 404
    missing_resp = client.get(f"/api/v1/sessions/{session_id}/media/missing.png")
    assert missing_resp.status_code == 404

    # 6. Missing session -> 404
    missing_sess_resp = client.get("/api/v1/sessions/sess_doesnotexist/media/chart.png")
    assert missing_sess_resp.status_code == 404

    # 7. Non-DOCX session (.txt) -> 400
    txt_upload = client.post(
        "/api/v1/sessions/upload",
        files={"file": ("plain.txt", "纯文本文档内容".encode(), "text/plain")},
    )
    assert txt_upload.status_code == 200
    txt_session_id = txt_upload.json()["id"]
    txt_media_resp = client.get(f"/api/v1/sessions/{txt_session_id}/media/chart.png")
    assert txt_media_resp.status_code == 400


# ---------------------------------------------------------------------------
# Case 6: Lossless export with pure-image & VML-drawing read-only blocks
# ---------------------------------------------------------------------------
def test_lossless_export_preserves_pure_image_and_drawing_readonly_blocks(tmp_path: Path) -> None:
    rels = _build_doc_rels(
        [
            ("rId1", "media/fig1.png", None),
            ("rId2", "media/fig2.jpeg", None),
        ]
    )
    body = f"""
    <w:p><w:r><w:t>这是第一段包含错别字：组健测试。</w:t></w:r></w:p>
    <w:p>{_drawingml_run("rId1", cx=2540000, cy=1270000)}</w:p>
    <w:p>{_vml_image_run("rId2", style="width:240pt;height:120pt")}</w:p>
    <w:p>
      <w:r>
        <w:pict>
          <v:rect style="width:180pt;height:60pt">
            <v:textbox>
              <w:txbxContent><w:p><w:r><w:t>工艺流程图节点</w:t></w:r></w:p></w:txbxContent>
            </v:textbox>
          </v:rect>
        </w:pict>
      </w:r>
    </w:p>
    <w:p><w:r><w:t>图后段落存在待批注的问提说明。</w:t></w:r></w:p>
    """
    src_path = _write_docx(
        tmp_path / "with_media.docx",
        _doc_envelope(body),
        doc_rels_xml=rels,
        media_files={
            "fig1.png": SAMPLE_PNG_BYTES,
            "fig2.jpeg": SAMPLE_JPEG_BYTES,
        },
    )

    parsed = parse_docx(src_path)
    assert len(parsed.blocks) == 5
    assert parsed.blocks[0].editable is True
    assert parsed.blocks[1].editable is False  # DrawingML image
    assert parsed.blocks[2].editable is False  # VML image
    assert parsed.blocks[3].editable is False  # VML flowchart
    assert parsed.blocks[4].editable is True

    # Edit first paragraph ("组健" -> "组件"), keep image/drawing blocks untouched
    edited_blocks = [b.model_copy(deep=True) for b in parsed.blocks]
    edited_blocks[0].text = edited_blocks[0].text.replace("组健", "组件")

    # Mode 1: export_modified_docx
    mod_out = export_modified_docx(src_path, edited_blocks, tmp_path / "modified.docx")
    reparsed_mod = parse_docx(mod_out)
    assert reparsed_mod.blocks[0].text == "这是第一段包含错别字：组件测试。"
    assert reparsed_mod.blocks[1].source_meta["images"][0]["media_name"] == "fig1.png"
    assert reparsed_mod.blocks[2].source_meta["images"][0]["media_name"] == "fig2.jpeg"
    assert reparsed_mod.blocks[3].source_meta["has_drawing"] is True
    assert "工艺流程图节点" in reparsed_mod.blocks[3].source_meta["drawing_text_preview"]
    assert reparsed_mod.blocks[4].text == "图后段落存在待批注的问提说明。"

    with zipfile.ZipFile(mod_out, "r") as zf:
        assert zf.read("word/media/fig1.png") == SAMPLE_PNG_BYTES
        assert zf.read("word/media/fig2.jpeg") == SAMPLE_JPEG_BYTES

    # Mode 2: export_commented_edited_docx with pending issue on paragraph after images
    tail_blk = edited_blocks[4]
    start = tail_blk.text.index("问提")
    issue = make_issue(
        "iss_1",
        tail_blk.block_id,
        start,
        start + 2,
        start,
        start + 2,
        "问提",
        "问题",
        status="pending",
    )
    commented_out = export_commented_edited_docx(
        src_path,
        edited_blocks,
        [issue],
        tmp_path / "commented_edited.docx",
    )
    reparsed_commented = parse_docx(commented_out)
    assert reparsed_commented.blocks[0].text == "这是第一段包含错别字：组件测试。"
    assert reparsed_commented.blocks[1].source_meta["images"][0]["media_name"] == "fig1.png"
    assert reparsed_commented.blocks[2].source_meta["images"][0]["media_name"] == "fig2.jpeg"
    assert reparsed_commented.blocks[3].source_meta["has_drawing"] is True
    assert reparsed_commented.blocks[4].text == "图后段落存在待批注的问提说明。"

    with zipfile.ZipFile(commented_out, "r") as zf:
        comments_root = etree.fromstring(zf.read("word/comments.xml"), parser=_make_xml_parser())
        assert len(comments_root.findall(f"{W}comment")) == 1
        assert zf.read("word/media/fig1.png") == SAMPLE_PNG_BYTES
        assert zf.read("word/media/fig2.jpeg") == SAMPLE_JPEG_BYTES


def test_edge_cases_missing_rels_split_pageref_alternate_flowchart_and_deleted_images(
    tmp_path: Path,
) -> None:
    styles_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="{W_NS}">
  <w:style w:type="paragraph" w:styleId="ProtocolText">
    <w:name w:val="Protocol Text"/>
  </w:style>
</w:styles>
"""
    body = f"""
    <w:p>
      <w:pPr><w:pStyle w:val="ProtocolText"/></w:pPr>
      <w:r><w:t>通信协议正文段落</w:t></w:r>
    </w:p>
    <w:p>
      <w:r><w:t>1 概述</w:t></w:r>
      <w:r><w:tab/></w:r>
      <w:r><w:fldChar w:fldCharType="begin"/></w:r>
      <w:r><w:instrText xml:space="preserve"> PAGE</w:instrText></w:r>
      <w:r><w:instrText xml:space="preserve">REF _Toc888 \\h </w:instrText></w:r>
      <w:r><w:fldChar w:fldCharType="separate"/></w:r>
      <w:r><w:t>5</w:t></w:r>
      <w:r><w:fldChar w:fldCharType="end"/></w:r>
    </w:p>
    <w:p>
      <w:r>
        <mc:AlternateContent>
          <mc:Choice Requires="wps">
            <w:drawing>
              <wp:anchor>
                <wp:extent cx="2540000" cy="1270000"/>
                <a:graphic>
                  <a:graphicData uri="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">
                    <wps:wsp>
                      <wps:txbx>
                        <w:txbxContent>
                          <w:p><w:r><w:t>唯一流程节点</w:t></w:r></w:p>
                        </w:txbxContent>
                      </wps:txbx>
                    </wps:wsp>
                  </a:graphicData>
                </a:graphic>
              </wp:anchor>
            </w:drawing>
          </mc:Choice>
          <mc:Fallback>
            <w:pict>
              <v:rect style="width:200pt;height:100pt">
                <v:textbox>
                  <w:txbxContent>
                    <w:p><w:r><w:t>唯一流程节点</w:t></w:r></w:p>
                  </w:txbxContent>
                </v:textbox>
              </v:rect>
            </w:pict>
          </mc:Fallback>
        </mc:AlternateContent>
      </w:r>
    </w:p>
    <w:p>
      <w:r><w:t>含已删除图片的段落</w:t></w:r>
      <w:del w:id="1" w:author="reviewer">{_drawingml_run("rId1")}</w:del>
    </w:p>
    """
    # Intentionally omit word/_rels/document.xml.rels to verify graceful fallback
    doc_path = _write_docx(
        tmp_path / "edge_cases.docx",
        _doc_envelope(body),
        styles_xml=styles_xml,
        doc_rels_xml=None,
    )

    parsed = parse_docx(doc_path)
    assert len(parsed.blocks) == 4

    # "ProtocolText" must NOT falsely match "toc"
    assert "is_toc" not in parsed.blocks[0].source_meta

    # Split PAGEREF field across two <w:instrText> runs sets is_toc=True
    assert parsed.blocks[1].source_meta["is_toc"] is True

    # AlternateContent flowchart Choice vs Fallback deduplicates textbox preview
    flow = parsed.blocks[2]
    assert flow.editable is False
    assert flow.source_meta["has_drawing"] is True
    assert flow.source_meta["drawing_text_preview"] == "唯一流程节点"

    # Deleted image inside <w:del> is not extracted and marks block read-only
    rev_blk = parsed.blocks[3]
    assert rev_blk.editable is False
    assert parsed.has_tracked_changes is True
    assert "images" not in rev_blk.source_meta


def test_media_endpoint_blocks_active_non_image_xss_payloads(tmp_path: Path) -> None:
    """Regression: non-image files under word/media/ must never be served as unsandboxed HTML/XML/JS."""
    from app.documents.docx_parser import guess_media_content_type

    payloads: dict[str, bytes] = {
        "evil.html": b"<!doctype html><script>alert(1)</script>",
        "evil.htm": b"<html><body><script>alert(2)</script></body></html>",
        "evil.xhtml": b'<html xmlns="http://www.w3.org/1999/xhtml"><script>alert(3)</script></html>',
        "evil.xml": b'<?xml version="1.0"?><x:script xmlns:x="http://www.w3.org/1999/xhtml">alert(4)</x:script>',
        "evil.js": b"alert(document.domain);",
    }

    for name in payloads:
        assert guess_media_content_type(name) == ("application/octet-stream", False)

    body = "<w:p><w:r><w:t>安全测试文档</w:t></w:r></w:p>"
    doc_path = _write_docx(
        tmp_path / "xss_media.docx",
        _doc_envelope(body),
        media_files=payloads,
    )

    client = TestClient(create_app(RuntimeConfig(data_dir=tmp_path / "data")))
    upload_resp = client.post(
        "/api/v1/sessions/upload",
        files={"file": ("xss_media.docx", doc_path.read_bytes(), DOCX_MIME)},
    )
    assert upload_resp.status_code == 200
    session_id = upload_resp.json()["id"]

    for name, expected_bytes in payloads.items():
        resp = client.get(f"/api/v1/sessions/{session_id}/media/{name}")
        assert resp.status_code == 200
        assert resp.content == expected_bytes
        assert resp.headers["content-type"].startswith("application/octet-stream"), (
            f"{name} served with unsafe Content-Type: {resp.headers['content-type']}"
        )
        assert resp.headers["content-security-policy"] == "sandbox"
        assert resp.headers["x-content-type-options"] == "nosniff"


# ---------------------------------------------------------------------------
# Task 5: VML -> DrawingML preview.docx + optional LibreOffice 1:1 PDF preview
# ---------------------------------------------------------------------------
def _sha256_file(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_fake_soffice(
    tmp_path: Path,
    log_path: Path,
    *,
    version_str: str = "LibreOffice 24.8.3.2 480(Build:2)",
    sleep_on_convert_sec: float = 0.0,
    exit_code_on_convert: int = 0,
) -> Path:
    """Create an executable mock `soffice` script that logs argv and converts DOCX->PDF / vector->PNG."""
    import stat
    import sys

    script = tmp_path / "fake_soffice.py"
    script.write_text(
        f"""#!{sys.executable}
import json
import sys
import time
import zipfile
from pathlib import Path
from urllib.parse import urlparse
import xml.etree.ElementTree as ET

log_path = Path({str(log_path)!r})
args = sys.argv[1:]
with log_path.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(args, ensure_ascii=False) + "\\n")

if "--version" in args:
    print({version_str!r})
    sys.exit(0)

if "--convert-to" in args:
    sleep_sec = {sleep_on_convert_sec!r}
    if sleep_sec > 0:
        time.sleep(sleep_sec)
    exit_code = {exit_code_on_convert!r}
    if exit_code != 0:
        sys.stderr.write("Simulated soffice conversion failure\\n")
        sys.exit(exit_code)

    fmt_idx = args.index("--convert-to") + 1
    out_fmt = args[fmt_idx]
    out_dir = Path(args[args.index("--outdir") + 1])
    src_path = Path(args[-1])

    user_inst = [a for a in args if a.startswith("-env:UserInstallation=")]
    if not user_inst:
        sys.stderr.write("Missing -env:UserInstallation\\n")
        sys.exit(2)
    profile_uri = user_inst[0].split("=", 1)[1]
    profile_path = Path(urlparse(profile_uri).path)
    if not profile_path.is_dir():
        sys.stderr.write(f"UserInstallation directory does not exist: {{profile_path}}\\n")
        sys.exit(3)

    if out_fmt == "pdf":
        text_preview = ""
        if src_path.suffix.lower() == ".docx":
            with zipfile.ZipFile(src_path, "r") as zf:
                root = ET.fromstring(zf.read("word/document.xml"))
                texts = [el.text for el in root.iter() if el.tag.endswith("}}t") and el.text]
                text_preview = "".join(texts)
        pdf_bytes = (
            b"%PDF-1.4\\n%WORDCHECK-MOCK-PDF:"
            + text_preview.encode("utf-8")
            + b"\\n1 0 obj<<>>endobj\\ntrailer<<>>\\n%%EOF\\n"
        )
        (out_dir / f"{{src_path.stem}}.pdf").write_bytes(pdf_bytes)
        sys.exit(0)

    if out_fmt == "png":
        png_bytes = {SAMPLE_PNG_BYTES!r}
        (out_dir / f"{{src_path.stem}}.png").write_bytes(png_bytes)
        sys.exit(0)

sys.exit(1)
""",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script


def test_build_preview_docx_normalizes_vml_imagedata_preserves_edits_and_source_immutability(
    tmp_path: Path,
) -> None:
    from app.documents.docx_preview_prep import build_preview_docx

    rels = _build_doc_rels(
        [
            ("rId1", "media/legacy_fig.png", None),
            ("rId2", "media/legacy_photo.jpeg", None),
        ]
    )
    body = f"""
    <w:p><w:r><w:t>系统采用部暑方案并配有旧版图片。</w:t></w:r></w:p>
    <w:p>
      <w:r>
        <w:pict>
          <v:shapetype id="_x0000_t75" coordsize="21600,21600"/>
          <v:shape id="_x0000_i1025" type="#_x0000_t75" style="width:300pt;height:150pt">
            <v:imagedata r:id="rId1" o:title="系统拓扑"/>
          </v:shape>
        </w:pict>
      </w:r>
    </w:p>
    <w:p>{_vml_image_run("rId2", style="width:5in;height:2.54cm", use_relid=True)}</w:p>
    <w:p>
      <w:r>
        <w:pict>
          <v:shape id="_x0000_i1026">
            <v:imagedata r:id="rId1"/>
          </v:shape>
        </w:pict>
      </w:r>
    </w:p>
    <w:p>
      <w:r>
        <mc:AlternateContent>
          <mc:Choice Requires="wps">
            <w:drawing>
              <wp:inline distT="0" distB="0" distL="0" distR="0">
                <wp:extent cx="2540000" cy="1270000"/>
                <wp:docPr id="7" name="Existing Drawing"/>
                <a:graphic>
                  <a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">
                    <pic:pic>
                      <pic:blipFill>
                        <a:blip r:embed="rId1"/>
                      </pic:blipFill>
                    </pic:pic>
                  </a:graphicData>
                </a:graphic>
              </wp:inline>
            </w:drawing>
          </mc:Choice>
          <mc:Fallback>
            <w:pict>
              <v:shape id="_x0000_i2000" style="width:200pt;height:100pt">
                <v:imagedata r:id="rId1"/>
              </v:shape>
            </w:pict>
          </mc:Fallback>
        </mc:AlternateContent>
      </w:r>
    </w:p>
    <w:p>
      <w:r>
        <w:pict>
          <v:group style="width:420pt;height:160pt">
            <v:rect style="width:100pt;height:40pt">
              <v:textbox>
                <w:txbxContent><w:p><w:r><w:t>原料领用</w:t></w:r></w:p></w:txbxContent>
              </v:textbox>
            </v:rect>
            <v:line from="100pt,20pt" to="140pt,20pt"/>
          </v:group>
        </w:pict>
      </w:r>
    </w:p>
    """
    src_path = _write_docx(
        tmp_path / "vml_source.docx",
        _doc_envelope(body),
        doc_rels_xml=rels,
        media_files={
            "legacy_fig.png": SAMPLE_PNG_BYTES,
            "legacy_photo.jpeg": SAMPLE_JPEG_BYTES,
        },
    )
    original_sha = _sha256_file(src_path)

    parsed = parse_docx(src_path)
    edited_blocks = [b.model_copy(deep=True) for b in parsed.blocks]
    edited_blocks[0].text = edited_blocks[0].text.replace("部暑", "部署")

    preview_path = build_preview_docx(src_path, edited_blocks, tmp_path / "preview.docx")
    assert preview_path.is_file()
    # Review Focus #3: source_docx_path SHA-256 MUST have zero byte changes
    assert _sha256_file(src_path) == original_sha

    with zipfile.ZipFile(preview_path, "r") as zf:
        assert zf.testzip() is None
        doc_root = etree.fromstring(zf.read("word/document.xml"), parser=_make_xml_parser())

    body_elem = doc_root.find(f"{W}body")
    assert body_elem is not None
    paras = body_elem.findall(f"{W}p")

    # 1. Paragraph 1: VML r:id="rId1" (300pt x 150pt) -> DrawingML wp:inline + a:blip r:embed="rId1"
    assert paras[1].find(f".//{W}pict") is None
    p1_drawing = paras[1].find(f".//{W}drawing")
    assert p1_drawing is not None
    p1_ext = p1_drawing.find(f".//{{{WP_NS}}}extent")
    assert p1_ext is not None
    assert int(p1_ext.get("cx") or 0) == 300 * 12700
    assert int(p1_ext.get("cy") or 0) == 150 * 12700
    p1_blip = p1_drawing.find(f".//{{{A_NS}}}blip")
    assert p1_blip is not None
    assert p1_blip.get(f"{{{R_NS}}}embed") == "rId1"

    # 2. Paragraph 2: VML o:relid="rId2" (5in x 2.54cm) -> DrawingML with exact EMU dimensions
    assert paras[2].find(f".//{W}pict") is None
    p2_ext = paras[2].find(f".//{{{WP_NS}}}extent")
    assert p2_ext is not None
    assert int(p2_ext.get("cx") or 0) == 360 * 12700
    assert int(p2_ext.get("cy") or 0) == 72 * 12700
    p2_blip = paras[2].find(f".//{{{A_NS}}}blip")
    assert p2_blip is not None
    assert p2_blip.get(f"{{{R_NS}}}embed") == "rId2"

    # 3. Paragraph 3: VML without style -> DrawingML with positive fallback dimensions
    assert paras[3].find(f".//{W}pict") is None
    p3_ext = paras[3].find(f".//{{{WP_NS}}}extent")
    assert p3_ext is not None
    assert int(p3_ext.get("cx") or 0) > 0
    assert int(p3_ext.get("cy") or 0) > 0

    # 4. Paragraph 4: <mc:AlternateContent><mc:Fallback> MUST NOT be rewritten/duplicated
    fallback = paras[4].find(f".//{{{MC_NS}}}Fallback")
    assert fallback is not None
    assert fallback.find(f".//{W}pict") is not None
    assert fallback.find(f".//{W}drawing") is None

    # 5. Paragraph 5: Pure VML flowchart without <v:imagedata> stays intact as <w:pict>
    assert paras[5].find(f".//{W}pict") is not None
    assert paras[5].find(f".//{W}drawing") is None

    # 6. All wp:docPr IDs are unique positive integers (including pre-existing id=7)
    docpr_ids = [int(el.get("id") or 0) for el in doc_root.findall(f".//{{{WP_NS}}}docPr")]
    assert all(i > 0 for i in docpr_ids)
    assert len(docpr_ids) == len(set(docpr_ids))

    # 7. Re-parsing preview.docx reflects edited text, normalized DrawingML images, and no duplication
    reparsed = parse_docx(preview_path)
    assert reparsed.blocks[0].text == "系统采用部署方案并配有旧版图片。"
    assert reparsed.blocks[1].source_meta["images"][0]["source_kind"] == "drawingml"
    assert reparsed.blocks[2].source_meta["images"][0]["source_kind"] == "drawingml"
    assert len(reparsed.blocks[4].source_meta["images"]) == 1
    assert reparsed.blocks[5].source_meta["has_drawing"] is True
    assert "原料领用" in reparsed.blocks[5].source_meta["drawing_text_preview"]


def test_build_preview_docx_emf_wmf_conversion_and_graceful_degradation(tmp_path: Path) -> None:
    from app.documents.docx_preview_prep import build_preview_docx

    rels = _build_doc_rels(
        [
            ("rId1", "media/diagram.emf", None),
            ("rId2", "media/vector.wmf", None),
        ]
    )
    body = f"""
    <w:p>{_vml_image_run("rId1", style="width:240pt;height:120pt")}</w:p>
    <w:p>{_drawingml_run("rId2", cx=2540000, cy=1270000)}</w:p>
    """
    ct_without_png = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Default Extension="emf" ContentType="image/x-emf"/>
  <Default Extension="wmf" ContentType="image/x-wmf"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>
"""
    src_path = tmp_path / "vector_media.docx"
    with zipfile.ZipFile(src_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", ct_without_png)
        zf.writestr("_rels/.rels", ROOT_RELS_XML)
        zf.writestr("word/document.xml", _doc_envelope(body))
        zf.writestr("word/_rels/document.xml.rels", rels)
        zf.writestr("word/media/diagram.emf", SAMPLE_EMF_BYTES)
        zf.writestr("word/media/vector.wmf", SAMPLE_WMF_BYTES)

    original_sha = _sha256_file(src_path)
    parsed = parse_docx(src_path)

    class _PartialMockConverter:
        available = True

        def convert_vector_image_to_png(self, image_bytes: bytes, ext: str) -> bytes | None:
            if ext.lower() == ".emf":
                return SAMPLE_PNG_BYTES
            return None  # Simulate WMF conversion failure -> must degrade gracefully

    out_path = build_preview_docx(
        src_path,
        parsed.blocks,
        tmp_path / "vector_preview.docx",
        libreoffice_converter=_PartialMockConverter(),
    )
    assert _sha256_file(src_path) == original_sha

    with zipfile.ZipFile(out_path, "r") as zf:
        rels_root = etree.fromstring(
            zf.read("word/_rels/document.xml.rels"), parser=_make_xml_parser()
        )
        rel_targets = {
            rel.get("Id"): rel.get("Target")
            for rel in rels_root
            if rel.tag.endswith("Relationship")
        }
        # EMF converted to PNG and registered in [Content_Types].xml
        assert rel_targets["rId1"].endswith(".png")
        converted_member = f"word/{rel_targets['rId1']}"
        assert zf.read(converted_member) == SAMPLE_PNG_BYTES
        ct_root = etree.fromstring(zf.read("[Content_Types].xml"), parser=_make_xml_parser())
        png_defaults = [
            el
            for el in ct_root
            if el.tag.endswith("Default") and (el.get("Extension") or "").lower() == "png"
        ]
        assert len(png_defaults) == 1
        assert png_defaults[0].get("ContentType") == "image/png"

        # WMF failed conversion -> gracefully kept original target & bytes
        assert rel_targets["rId2"] == "media/vector.wmf"
        assert zf.read("word/media/vector.wmf") == SAMPLE_WMF_BYTES


def test_preview_docx_api_endpoint_caching_edits_undo_and_errors(
    tmp_path: Path, monkeypatch
) -> None:
    import app.services.session_service as session_service_mod

    rels = _build_doc_rels([("rId1", "media/pic.png", None)])
    body = f"""
    <w:p><w:r><w:t>原始报告段落文本。</w:t></w:r></w:p>
    <w:p>{_vml_image_run("rId1", style="width:200pt;height:100pt")}</w:p>
    """
    src_path = _write_docx(
        tmp_path / "api_preview.docx",
        _doc_envelope(body),
        doc_rels_xml=rels,
        media_files={"pic.png": SAMPLE_PNG_BYTES},
    )

    data_dir = tmp_path / "data"
    client = TestClient(
        create_app(RuntimeConfig(data_dir=data_dir, enable_libreoffice_preview=False))
    )

    up = client.post(
        "/api/v1/sessions/upload",
        files={"file": ("api_preview.docx", src_path.read_bytes(), DOCX_MIME)},
    )
    assert up.status_code == 200
    sid = up.json()["id"]
    detail = client.get(f"/api/v1/sessions/{sid}").json()
    block_id = detail["blocks"][0]["block_id"]

    # Spy on build_preview_docx to verify edit_cursor caching
    real_build = session_service_mod.build_preview_docx
    call_count = 0

    def _counting_build(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        return real_build(*args, **kwargs)

    monkeypatch.setattr(session_service_mod, "build_preview_docx", _counting_build)

    # 1. First GET /preview.docx builds normalized preview & writes to preview_cache
    r1 = client.get(f"/api/v1/sessions/{sid}/preview.docx")
    assert r1.status_code == 200
    assert r1.headers["x-wordcheck-api"] == "1"
    assert r1.headers["content-type"].startswith(DOCX_MIME)
    assert call_count == 1
    cache_dir = data_dir / "exports" / sid / "preview_cache"
    assert cache_dir.is_dir() and any(cache_dir.glob("*.docx"))

    p1 = tmp_path / "dl1.docx"
    p1.write_bytes(r1.content)
    parsed1 = parse_docx(p1)
    assert parsed1.blocks[0].text == "原始报告段落文本。"
    assert parsed1.blocks[1].source_meta["images"][0]["source_kind"] == "drawingml"

    # 2. Second GET at same edit_cursor hits cache (no rebuild)
    r2 = client.get(f"/api/v1/sessions/{sid}/preview.docx")
    assert r2.status_code == 200
    assert r2.content == r1.content
    assert call_count == 1

    # 3. Edit block (edit_cursor 0 -> 1) triggers fresh preview build with updated text
    patch_resp = client.patch(
        f"/api/v1/sessions/{sid}/blocks/{block_id}",
        json={"text": "第一次修改后的报告段落文本。"},
    )
    assert patch_resp.status_code == 200
    r3 = client.get(f"/api/v1/sessions/{sid}/preview.docx")
    assert r3.status_code == 200
    assert call_count == 2
    p3 = tmp_path / "dl3.docx"
    p3.write_bytes(r3.content)
    assert parse_docx(p3).blocks[0].text == "第一次修改后的报告段落文本。"

    # 4. Undo -> new branch edit at same numeric edit_cursor=1 must NOT serve stale cache
    assert client.post(f"/api/v1/sessions/{sid}/undo").status_code == 200
    assert (
        client.patch(
            f"/api/v1/sessions/{sid}/blocks/{block_id}",
            json={"text": "撤销后新分支修改文本。"},
        ).status_code
        == 200
    )
    r4 = client.get(f"/api/v1/sessions/{sid}/preview.docx")
    assert r4.status_code == 200
    assert call_count == 3
    p4 = tmp_path / "dl4.docx"
    p4.write_bytes(r4.content)
    assert parse_docx(p4).blocks[0].text == "撤销后新分支修改文本。"

    # 5. Non-docx session -> 400; missing session -> 404
    txt_up = client.post(
        "/api/v1/sessions/upload",
        files={"file": ("note.txt", "纯文本".encode(), "text/plain")},
    )
    txt_sid = txt_up.json()["id"]
    bad_fmt = client.get(f"/api/v1/sessions/{txt_sid}/preview.docx")
    assert bad_fmt.status_code == 400
    assert bad_fmt.headers["x-wordcheck-api"] == "1"

    missing = client.get("/api/v1/sessions/sess_missing/preview.docx")
    assert missing.status_code == 404


def test_libreoffice_unavailable_and_disabled_health_and_503(tmp_path: Path, monkeypatch) -> None:
    import json
    import shutil

    # 1. Mock soffice absent on PATH -> /health reports unavailable, /preview.pdf returns 503
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    app_unavail = create_app(RuntimeConfig(data_dir=tmp_path / "d1"))
    client1 = TestClient(app_unavail)

    h1 = client1.get("/api/v1/health")
    assert h1.status_code == 200
    assert h1.headers["x-wordcheck-api"] == "1"
    body1 = h1.json()
    assert body1["version"] == "1.1.1"
    assert body1["libreoffice_available"] is False
    assert body1["libreoffice_version"] is None

    doc_path = _write_docx(
        tmp_path / "no_lo.docx",
        _doc_envelope("<w:p><w:r><w:t>测试正文</w:t></w:r></w:p>"),
    )
    up = client1.post(
        "/api/v1/sessions/upload",
        files={"file": ("no_lo.docx", doc_path.read_bytes(), DOCX_MIME)},
    )
    sid = up.json()["id"]
    pdf_resp = client1.get(f"/api/v1/sessions/{sid}/preview.pdf")
    assert pdf_resp.status_code == 503
    assert pdf_resp.headers["x-wordcheck-api"] == "1"
    assert "LibreOffice" in pdf_resp.json()["detail"]

    # 2. enable_libreoffice_preview=False MUST NOT even probe configured binary!
    monkeypatch.undo()
    log_path = tmp_path / "disabled_probe.jsonl"
    fake_bin = _make_fake_soffice(tmp_path, log_path)
    app_disabled = create_app(
        RuntimeConfig(
            data_dir=tmp_path / "d2",
            enable_libreoffice_preview=False,
            libreoffice_bin=str(fake_bin),
        )
    )
    client2 = TestClient(app_disabled)
    h2 = client2.get("/api/v1/health")
    assert h2.status_code == 200
    assert h2.json()["libreoffice_available"] is False
    assert h2.json()["libreoffice_version"] is None
    assert not log_path.exists(), f"Expected zero probe calls when disabled, got: {log_path.read_text()}"

    # 3. CLI / env WORKBENCH_ENABLE_LIBREOFFICE_PREVIEW=0 end-to-end with create_app
    from app.__main__ import parse_cli_args

    monkeypatch.setenv("WORKBENCH_ENABLE_LIBREOFFICE_PREVIEW", "0")
    monkeypatch.setenv("WORKBENCH_LIBREOFFICE_BIN", str(fake_bin))
    cfg_env, _, _ = parse_cli_args(["--data-dir", str(tmp_path / "d3")])
    client3 = TestClient(create_app(cfg_env))
    h3 = client3.get("/api/v1/health")
    assert h3.status_code == 200
    assert h3.json()["libreoffice_available"] is False
    assert h3.json()["libreoffice_version"] is None
    assert not log_path.exists() or json.loads(log_path.read_text().strip() or "[]") == []


def test_libreoffice_available_isolated_profile_caching_edit_invalidation_and_timeout(
    tmp_path: Path,
) -> None:
    import asyncio
    import json
    from urllib.parse import urlparse

    import pytest
    from app.documents.libreoffice_converter import (
        LibreOfficeConversionError,
        LibreOfficeConverter,
    )

    log_path = tmp_path / "soffice_calls.jsonl"
    fake_bin = _make_fake_soffice(tmp_path, log_path)
    data_dir = tmp_path / "data"

    app = create_app(
        RuntimeConfig(
            data_dir=data_dir,
            enable_libreoffice_preview=True,
            libreoffice_bin=str(fake_bin),
            libreoffice_timeout_sec=30,
        )
    )
    client = TestClient(app)

    # 1. Startup probe runs ONCE; multiple /health calls never re-spawn soffice
    for _ in range(3):
        h = client.get("/api/v1/health")
        assert h.status_code == 200
        assert h.json()["libreoffice_available"] is True
        assert h.json()["libreoffice_version"] == "LibreOffice 24.8.3.2 480(Build:2)"

    calls = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert len(calls) == 1
    assert "--version" in calls[0]

    # 2. Upload DOCX and fetch /preview.pdf
    doc_path = _write_docx(
        tmp_path / "report.docx",
        _doc_envelope("<w:p><w:r><w:t>初始报告内容</w:t></w:r></w:p>"),
    )
    up = client.post(
        "/api/v1/sessions/upload",
        files={"file": ("report.docx", doc_path.read_bytes(), DOCX_MIME)},
    )
    sid = up.json()["id"]
    block_id = client.get(f"/api/v1/sessions/{sid}").json()["blocks"][0]["block_id"]

    pdf1 = client.get(f"/api/v1/sessions/{sid}/preview.pdf")
    assert pdf1.status_code == 200
    assert pdf1.headers["x-wordcheck-api"] == "1"
    assert pdf1.headers["content-type"].startswith("application/pdf")
    assert pdf1.content.startswith(b"%PDF-1.4")
    assert "初始报告内容".encode() in pdf1.content

    calls = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert len(calls) == 2  # 1 probe + 1 convert
    conv1_args = calls[1]
    assert "--headless" in conv1_args
    assert "--convert-to" in conv1_args
    assert "pdf" in conv1_args
    user_inst_args = [a for a in conv1_args if a.startswith("-env:UserInstallation=file://")]
    assert len(user_inst_args) == 1
    profile_dir_1 = Path(urlparse(user_inst_args[0].split("=", 1)[1]).path)
    # Isolated temp profile directory MUST be cleaned up after conversion finishes
    assert not profile_dir_1.exists()

    # 3. Second request at same edit_cursor hits preview_cache (NO second soffice call)
    pdf2 = client.get(f"/api/v1/sessions/{sid}/preview.pdf")
    assert pdf2.status_code == 200
    assert pdf2.content == pdf1.content
    calls = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert len(calls) == 2
    cache_dir = data_dir / "exports" / sid / "preview_cache"
    assert any(cache_dir.glob("*.pdf"))

    # 4. Edit block (advances edit_cursor) -> regenerates PDF with new text & new temp profile
    assert (
        client.patch(
            f"/api/v1/sessions/{sid}/blocks/{block_id}",
            json={"text": "更新后的报告内容"},
        ).status_code
        == 200
    )
    pdf3 = client.get(f"/api/v1/sessions/{sid}/preview.pdf")
    assert pdf3.status_code == 200
    assert "更新后的报告内容".encode() in pdf3.content
    calls = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert len(calls) == 3
    user_inst_2 = next(a for a in calls[2] if a.startswith("-env:UserInstallation=file://"))
    assert user_inst_2 != user_inst_args[0]

    # 5. Concurrent same-session conversions share per-session lock and avoid duplicate runs
    async def _run_concurrent_and_timeout() -> None:
        slow_dir = tmp_path / "slow"
        slow_dir.mkdir(exist_ok=True)
        slow_log = tmp_path / "slow_calls.jsonl"
        slow_bin = _make_fake_soffice(slow_dir, slow_log, sleep_on_convert_sec=0.15)
        conv = LibreOfficeConverter(enabled=True, binary_path=str(slow_bin), timeout_sec=10)
        assert conv.available is True
        shared_out = tmp_path / "concurrent_out.pdf"
        r_a, r_b = await asyncio.gather(
            conv.convert_docx_to_pdf(doc_path, shared_out, session_key="sess_x", reuse_existing=True),
            conv.convert_docx_to_pdf(doc_path, shared_out, session_key="sess_x", reuse_existing=True),
        )
        assert r_a == shared_out and r_b == shared_out
        slow_entries = [
            json.loads(line) for line in slow_log.read_text(encoding="utf-8").splitlines()
        ]
        # 1 version probe + 1 conversion (second concurrent caller reused cached output)
        assert len(slow_entries) == 2

        # Timeout test: kills and reaps hanging subprocess cleanly
        hang_dir = tmp_path / "hang"
        hang_dir.mkdir(exist_ok=True)
        hang_log = tmp_path / "hang_calls.jsonl"
        hang_bin = _make_fake_soffice(hang_dir, hang_log, sleep_on_convert_sec=5.0)
        timeout_conv = LibreOfficeConverter(
            enabled=True, binary_path=str(hang_bin), timeout_sec=1
        )
        with pytest.raises(LibreOfficeConversionError, match="超时"):
            await timeout_conv.convert_docx_to_pdf(doc_path, tmp_path / "timeout_out.pdf")
        assert not (tmp_path / "timeout_out.pdf").exists()

    (tmp_path / "slow").mkdir(exist_ok=True)
    asyncio.run(_run_concurrent_and_timeout())


def test_pdf_session_preview_pdf_returns_original_without_libreoffice_and_rejects_txt_md(
    tmp_path: Path,
) -> None:
    import pymupdf

    pdf_doc = pymupdf.open()
    page = pdf_doc.new_page()
    page.insert_text((72, 72), "Original PDF Preview Content")
    raw_pdf_bytes = pdf_doc.tobytes()
    pdf_doc.close()

    client = TestClient(
        create_app(
            RuntimeConfig(
                data_dir=tmp_path / "data",
                enable_libreoffice_preview=False,
            )
        )
    )

    # 1. PDF session returns original PDF bytes directly without LibreOffice
    pdf_up = client.post(
        "/api/v1/sessions/upload",
        files={"file": ("orig.pdf", raw_pdf_bytes, "application/pdf")},
    )
    assert pdf_up.status_code == 200
    pdf_sid = pdf_up.json()["id"]

    pdf_resp = client.get(f"/api/v1/sessions/{pdf_sid}/preview.pdf")
    assert pdf_resp.status_code == 200
    assert pdf_resp.headers["x-wordcheck-api"] == "1"
    assert pdf_resp.headers["content-type"].startswith("application/pdf")
    assert pdf_resp.content == raw_pdf_bytes

    # 2. .md and .txt sessions return HTTP 400 on /preview.pdf
    for fname, body, mime in (
        ("doc.md", "# 标题\n\n正文内容。".encode(), "text/markdown"),
        ("doc.txt", "纯文本报告内容。".encode(), "text/plain"),
    ):
        up = client.post("/api/v1/sessions/upload", files={"file": (fname, body, mime)})
        assert up.status_code == 200
        sid = up.json()["id"]
        resp = client.get(f"/api/v1/sessions/{sid}/preview.pdf")
        assert resp.status_code == 400
        assert resp.headers["x-wordcheck-api"] == "1"

    missing = client.get("/api/v1/sessions/sess_missing/preview.pdf")
    assert missing.status_code == 404
    assert missing.headers["x-wordcheck-api"] == "1"


def test_task5_edge_cases_minimal_vml_namespaces_vector_png_502_undo_branch_and_cancel(
    tmp_path: Path,
) -> None:
    import asyncio

    import pytest
    from app.documents import (
        LibreOfficeConversionError,
        LibreOfficeConverter,
        LibreOfficeUnavailableError,
        build_preview_docx,
    )

    # Verify package-level public exports are wired cleanly
    assert callable(build_preview_docx)
    assert issubclass(LibreOfficeUnavailableError, RuntimeError)
    assert issubclass(LibreOfficeConversionError, RuntimeError)

    # 1. Minimal legacy <w:document> WITHOUT xmlns:wp / xmlns:a / xmlns:pic + external VML link
    minimal_doc_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W_NS}" xmlns:r="{R_NS}" xmlns:v="{V_NS}" xmlns:o="{O_NS}">
  <w:body>
    <w:p>{_vml_image_run("rId1", style="width:120pt;height:60pt")}</w:p>
    <w:p>{_vml_image_run("rIdExt", style="width:120pt;height:60pt")}</w:p>
  </w:body>
</w:document>
"""
    rels = _build_doc_rels(
        [
            ("rId1", "media/legacy.png", None),
            ("rIdExt", "https://example.com/remote.png", "External"),
        ]
    )
    src_min = _write_docx(
        tmp_path / "minimal_ns.docx",
        minimal_doc_xml,
        doc_rels_xml=rels,
        media_files={"legacy.png": SAMPLE_PNG_BYTES},
    )
    orig_sha = _sha256_file(src_min)
    parsed_min = parse_docx(src_min)
    out_min = build_preview_docx(src_min, parsed_min.blocks, tmp_path / "minimal_out.docx")
    assert _sha256_file(src_min) == orig_sha

    reparsed_min = parse_docx(out_min)
    assert reparsed_min.blocks[0].source_meta["images"][0]["source_kind"] == "drawingml"
    assert reparsed_min.blocks[0].source_meta["images"][0]["width_pt"] == 120.0
    # External VML link must NOT be turned into a broken r:embed DrawingML blip
    with zipfile.ZipFile(out_min, "r") as zf:
        root_min = etree.fromstring(zf.read("word/document.xml"), parser=_make_xml_parser())
    paras_min = root_min.find(f"{W}body").findall(f"{W}p")
    assert paras_min[1].find(f".//{{{A_NS}}}blip") is None

    # 2. Real LibreOfficeConverter.convert_vector_image_to_png with fake soffice (ok / fail / non-vector)
    ok_dir = tmp_path / "vec_ok"
    ok_dir.mkdir()
    ok_bin = _make_fake_soffice(ok_dir, ok_dir / "calls.jsonl")
    conv_ok = LibreOfficeConverter(enabled=True, binary_path=str(ok_bin), timeout_sec=15)
    assert conv_ok.convert_vector_image_to_png(SAMPLE_EMF_BYTES, ".emf") == SAMPLE_PNG_BYTES
    assert conv_ok.convert_vector_image_to_png(SAMPLE_PNG_BYTES, ".png") is None

    fail_dir = tmp_path / "vec_fail"
    fail_dir.mkdir()
    fail_bin = _make_fake_soffice(fail_dir, fail_dir / "calls.jsonl", exit_code_on_convert=1)
    conv_fail = LibreOfficeConverter(enabled=True, binary_path=str(fail_bin), timeout_sec=15)
    assert conv_fail.convert_vector_image_to_png(SAMPLE_EMF_BYTES, ".emf") is None

    # 3. /preview.pdf returns HTTP 502 with Chinese error detail when soffice fails conversion
    client_fail = TestClient(
        create_app(
            RuntimeConfig(
                data_dir=tmp_path / "data_fail",
                enable_libreoffice_preview=True,
                libreoffice_bin=str(fail_bin),
                libreoffice_timeout_sec=15,
            )
        )
    )
    doc_path = _write_docx(
        tmp_path / "fail_case.docx",
        _doc_envelope("<w:p><w:r><w:t>原始正文</w:t></w:r></w:p>"),
    )
    up_fail = client_fail.post(
        "/api/v1/sessions/upload",
        files={"file": ("fail_case.docx", doc_path.read_bytes(), DOCX_MIME)},
    )
    sid_fail = up_fail.json()["id"]
    err_resp = client_fail.get(f"/api/v1/sessions/{sid_fail}/preview.pdf")
    assert err_resp.status_code == 502
    assert err_resp.headers["x-wordcheck-api"] == "1"
    assert "转换失败" in err_resp.json()["detail"]

    # 4. /preview.pdf undo + new branch edit at same edit_cursor=1 must NOT serve stale PDF
    client_ok = TestClient(
        create_app(
            RuntimeConfig(
                data_dir=tmp_path / "data_ok",
                enable_libreoffice_preview=True,
                libreoffice_bin=str(ok_bin),
                libreoffice_timeout_sec=15,
            )
        )
    )
    up_ok = client_ok.post(
        "/api/v1/sessions/upload",
        files={"file": ("branch.docx", doc_path.read_bytes(), DOCX_MIME)},
    )
    sid_ok = up_ok.json()["id"]
    blk_id = client_ok.get(f"/api/v1/sessions/{sid_ok}").json()["blocks"][0]["block_id"]
    assert client_ok.patch(
        f"/api/v1/sessions/{sid_ok}/blocks/{blk_id}",
        json={"text": "分支A文本"},
    ).status_code == 200
    pdf_a = client_ok.get(f"/api/v1/sessions/{sid_ok}/preview.pdf")
    assert pdf_a.status_code == 200
    assert "分支A文本".encode() in pdf_a.content

    assert client_ok.post(f"/api/v1/sessions/{sid_ok}/undo").status_code == 200
    assert client_ok.patch(
        f"/api/v1/sessions/{sid_ok}/blocks/{blk_id}",
        json={"text": "分支B文本"},
    ).status_code == 200
    pdf_b = client_ok.get(f"/api/v1/sessions/{sid_ok}/preview.pdf")
    assert pdf_b.status_code == 200
    assert "分支B文本".encode() in pdf_b.content
    assert "分支A文本".encode() not in pdf_b.content

    # 5. CancelledError kills & reaps subprocess cleanly with zero ResourceWarnings
    async def _run_cancel() -> None:
        cancel_dir = tmp_path / "cancel_case"
        cancel_dir.mkdir()
        cancel_bin = _make_fake_soffice(
            cancel_dir, cancel_dir / "calls.jsonl", sleep_on_convert_sec=5.0
        )
        conv_cancel = LibreOfficeConverter(
            enabled=True, binary_path=str(cancel_bin), timeout_sec=30
        )
        task = asyncio.create_task(
            conv_cancel.convert_docx_to_pdf(doc_path, tmp_path / "cancelled.pdf")
        )
        await asyncio.sleep(0.15)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not (tmp_path / "cancelled.pdf").exists()

    asyncio.run(_run_cancel())


def test_libreoffice_timeout_kills_spawned_child_process_group_on_posix(tmp_path: Path) -> None:
    import asyncio
    import contextlib
    import os
    import signal
    import stat
    import sys
    import time

    import pytest
    from app.documents.libreoffice_converter import (
        LibreOfficeConversionError,
        LibreOfficeConverter,
    )

    if os.name != "posix":
        pytest.skip("POSIX process-group cleanup test applies to POSIX platforms only")

    def _make_spawning_wrapper(wrapper_path: Path, pid_file: Path) -> Path:
        wrapper_path.write_text(
            f"""#!{sys.executable}
import subprocess
import sys
from pathlib import Path

args = sys.argv[1:]
if "--version" in args:
    print("LibreOffice 24.8.3.2 480(Build:2)")
    sys.exit(0)

child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
Path({str(pid_file)!r}).write_text(str(child.pid), encoding="utf-8")
child.wait()
""",
            encoding="utf-8",
        )
        wrapper_path.chmod(wrapper_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        return wrapper_path

    def _wait_pid_dead(pid: int, timeout: float = 2.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            stat_path = Path(f"/proc/{pid}/stat")
            if stat_path.is_file():
                try:
                    if ") Z " in stat_path.read_text(encoding="utf-8", errors="replace"):
                        return True
                except OSError:
                    return True
            time.sleep(0.05)
        return False

    doc_path = _write_docx(
        tmp_path / "pg_src.docx",
        _doc_envelope("<w:p><w:r><w:t>进程组清理测试</w:t></w:r></w:p>"),
    )

    # 1. Async convert_docx_to_pdf timeout kills spawned child process in isolated process group
    pdf_child_pid_file = tmp_path / "pdf_child.pid"
    pdf_wrapper = _make_spawning_wrapper(tmp_path / "soffice_pdf_wrapper.py", pdf_child_pid_file)
    conv_pdf = LibreOfficeConverter(enabled=True, binary_path=str(pdf_wrapper), timeout_sec=1)
    assert conv_pdf.available is True

    async def _run_pdf_timeout() -> None:
        with pytest.raises(LibreOfficeConversionError, match="超时"):
            await conv_pdf.convert_docx_to_pdf(doc_path, tmp_path / "pg_out.pdf")

    pdf_child_pid: int | None = None
    try:
        asyncio.run(_run_pdf_timeout())
        assert pdf_child_pid_file.is_file()
        pdf_child_pid = int(pdf_child_pid_file.read_text(encoding="utf-8").strip())
        assert _wait_pid_dead(pdf_child_pid), f"Orphaned child PID {pdf_child_pid} still alive after PDF timeout"
    finally:
        if pdf_child_pid is not None:
            with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                os.kill(pdf_child_pid, signal.SIGKILL)

    # 2. Sync convert_vector_image_to_png timeout also kills spawned child process group cleanly
    vec_child_pid_file = tmp_path / "vec_child.pid"
    vec_wrapper = _make_spawning_wrapper(tmp_path / "soffice_vec_wrapper.py", vec_child_pid_file)
    conv_vec = LibreOfficeConverter(enabled=True, binary_path=str(vec_wrapper), timeout_sec=1)
    assert conv_vec.available is True

    vec_child_pid: int | None = None
    try:
        result = conv_vec.convert_vector_image_to_png(SAMPLE_EMF_BYTES, ".emf")
        assert result is None
        assert vec_child_pid_file.is_file()
        vec_child_pid = int(vec_child_pid_file.read_text(encoding="utf-8").strip())
        assert _wait_pid_dead(vec_child_pid), f"Orphaned child PID {vec_child_pid} still alive after vector timeout"
    finally:
        if vec_child_pid is not None:
            with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                os.kill(vec_child_pid, signal.SIGKILL)


def test_build_preview_docx_skips_dangling_internal_media_relationships(tmp_path: Path) -> None:
    from app.documents.docx_preview_prep import build_preview_docx

    rels = _build_doc_rels(
        [
            ("rIdValid", "media/existing.png", None),
            ("rIdMissing", "media/missing.png", None),
        ]
    )
    body = f"""
    <w:p>{_vml_image_run("rIdValid", style="width:180pt;height:90pt")}</w:p>
    <w:p>{_vml_image_run("rIdMissing", style="width:180pt;height:90pt")}</w:p>
    """
    src_path = _write_docx(
        tmp_path / "dangling_media_rel.docx",
        _doc_envelope(body),
        doc_rels_xml=rels,
        media_files={"existing.png": SAMPLE_PNG_BYTES},  # intentionally omit missing.png
    )
    orig_sha = _sha256_file(src_path)

    parsed = parse_docx(src_path)
    out_path = build_preview_docx(src_path, parsed.blocks, tmp_path / "dangling_preview.docx")
    assert _sha256_file(src_path) == orig_sha

    with zipfile.ZipFile(out_path, "r") as zf:
        assert zf.testzip() is None
        doc_root = etree.fromstring(zf.read("word/document.xml"), parser=_make_xml_parser())

    body_elem = doc_root.find(f"{W}body")
    assert body_elem is not None
    paras = body_elem.findall(f"{W}p")

    # Valid media relationship IS normalized to DrawingML with r:embed="rIdValid"
    assert paras[0].find(f".//{W}pict") is None
    p0_blip = paras[0].find(f".//{{{A_NS}}}blip")
    assert p0_blip is not None
    assert p0_blip.get(f"{{{R_NS}}}embed") == "rIdValid"

    # Dangling media relationship (missing.png absent from zip) MUST NOT become a broken r:embed blip
    assert paras[1].find(f".//{W}pict") is not None
    assert paras[1].find(f".//{W}drawing") is None
    assert paras[1].find(f".//{{{A_NS}}}blip") is None


def test_toc_detection_excludes_body_pageref_and_custom_styles_while_keeping_genuine_toc(
    tmp_path: Path,
) -> None:
    """Final review Finding 1: body PAGEREF _Ref cross-refs and Protocol1/Autoc2 styles
    must NOT set is_toc (which disables all offline proofreading), while genuine TOC styles
    and TOC/PAGEREF _Toc fields still set is_toc=True."""
    styles_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="{W_NS}">
  <w:style w:type="paragraph" w:styleId="Protocol1">
    <w:name w:val="Protocol1"/>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Autoc2">
    <w:name w:val="Autoc2"/>
  </w:style>
  <w:style w:type="paragraph" w:styleId="TOC1">
    <w:name w:val="toc 1"/>
  </w:style>
  <w:style w:type="paragraph" w:styleId="TOCHeading">
    <w:name w:val="TOC Heading"/>
  </w:style>
  <w:style w:type="paragraph" w:styleId="ZhToc">
    <w:name w:val="目录 1"/>
  </w:style>
</w:styles>
"""
    body = """
    <w:p>
      <w:r><w:t>详见第 3 章（第 </w:t></w:r>
      <w:fldSimple w:instr=" PAGEREF _Ref123 \\h "><w:r><w:t>23</w:t></w:r></w:fldSimple>
      <w:r><w:t> 页）关于系统部暑的说明。</w:t></w:r>
    </w:p>
    <w:p>
      <w:r><w:t>另见第 </w:t></w:r>
      <w:r><w:fldChar w:fldCharType="begin"/></w:r>
      <w:r><w:instrText xml:space="preserve"> PAGEREF _Ref456 \\h </w:instrText></w:r>
      <w:r><w:fldChar w:fldCharType="separate"/></w:r>
      <w:r><w:t>45</w:t></w:r>
      <w:r><w:fldChar w:fldCharType="end"/></w:r>
      <w:r><w:t> 页。</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Protocol1"/></w:pPr>
      <w:r><w:t>Protocol1 正文段落包含部暑错别字。</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Autoc2"/></w:pPr>
      <w:r><w:t>Autoc2 正文段落包含阀值错别字。</w:t></w:r>
    </w:p>
    <w:p>
      <w:r><w:t>1 概述</w:t></w:r>
      <w:r><w:tab/></w:r>
      <w:fldSimple w:instr=" PAGEREF _Toc12345 \\h "><w:r><w:t>1</w:t></w:r></w:fldSimple>
    </w:p>
    <w:p>
      <w:r><w:fldChar w:fldCharType="begin"/></w:r>
      <w:r><w:instrText xml:space="preserve"> TOC \\o "1-3" \\h \\z </w:instrText></w:r>
      <w:r><w:fldChar w:fldCharType="separate"/></w:r>
      <w:r><w:t>1.1 目录域首行</w:t></w:r>
      <w:r><w:fldChar w:fldCharType="end"/></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="TOC1"/></w:pPr>
      <w:r><w:t>2 试验结果</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="TOCHeading"/></w:pPr>
      <w:r><w:t>目录</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="ZhToc"/></w:pPr>
      <w:r><w:t>3 结论</w:t></w:r>
    </w:p>
    """
    doc_path = _write_docx(
        tmp_path / "toc_narrowing.docx",
        _doc_envelope(body),
        styles_xml=styles_xml,
    )

    parsed = parse_docx(doc_path)
    assert len(parsed.blocks) == 9

    # Body cross-references (PAGEREF _Ref...) and custom styles (Protocol1 / Autoc2) -> NOT is_toc
    for idx in (0, 1, 2, 3):
        assert "is_toc" not in parsed.blocks[idx].source_meta, (
            f"Block {idx} ({parsed.blocks[idx].text!r}) should NOT be marked is_toc"
        )

    # Genuine TOC fields (PAGEREF _Toc..., TOC \o "1-3") and TOC styles (TOC1, TOC Heading, 目录 1) -> is_toc=True
    for idx in (4, 5, 6, 7, 8):
        assert parsed.blocks[idx].source_meta.get("is_toc") is True, (
            f"Block {idx} ({parsed.blocks[idx].text!r}) SHOULD be marked is_toc=True"
        )



