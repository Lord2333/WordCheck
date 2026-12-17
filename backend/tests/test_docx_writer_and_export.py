from __future__ import annotations

import zipfile
from pathlib import Path

import docx
import openpyxl
import pytest
from lxml import etree

from app.documents.docx_parser import parse_docx
from app.documents.docx_writer import (
    ProtectedSpanEditError,
    export_commented_edited_docx,
    export_commented_original_docx,
    export_modified_docx,
)
from app.documents.numbering import W, W_NS, _make_xml_parser
from app.documents.summary_exporter import (
    export_modified_plain_text,
    export_summary_markdown,
    export_summary_xlsx,
)
from app.documents.text_pdf_parser import parse_markdown, parse_text
from app.models.schemas import ProtectedSpan
from tests.helpers import build_sample_docx, make_block, make_issue

CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
COMMENTS_REL_TYPE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments"
)
COMMENTS_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"
)

CONTENT_TYPES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>
"""

RELS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>
"""

DOC_RELS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
</Relationships>
"""


def _write_raw_docx(
    path: Path,
    document_xml: str,
    *,
    extra_files: dict[str, bytes | str] | None = None,
    content_types_xml: str = CONTENT_TYPES_XML,
    doc_rels_xml: str = DOC_RELS_XML,
) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", RELS_XML)
        zf.writestr("word/_rels/document.xml.rels", doc_rels_xml)
        zf.writestr("word/document.xml", document_xml)
        if extra_files:
            for name, data in extra_files.items():
                zf.writestr(name, data)
    return path


def build_formatted_field_docx(path: Path) -> Path:
    """Build Review Focus #1 fixture:
    Run0("核心", bold=True) + Run1("组健", color="FF0000") + Field("图 3-2") + Run2("说明")
    """
    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W_NS}">
  <w:body>
    <w:p>
      <w:r>
        <w:rPr><w:b/></w:rPr>
        <w:t>核心</w:t>
      </w:r>
      <w:r>
        <w:rPr><w:color w:val="FF0000"/></w:rPr>
        <w:t>组健</w:t>
      </w:r>
      <w:r><w:fldChar w:fldCharType="begin"/></w:r>
      <w:r><w:instrText xml:space="preserve"> REF _Ref1001 \\h </w:instrText></w:r>
      <w:r><w:fldChar w:fldCharType="separate"/></w:r>
      <w:r><w:t>图 3-2</w:t></w:r>
      <w:r><w:fldChar w:fldCharType="end"/></w:r>
      <w:r><w:t>说明</w:t></w:r>
    </w:p>
  </w:body>
</w:document>
"""
    return _write_raw_docx(path, document_xml)


def build_docx_with_revisions(path: Path) -> Path:
    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W_NS}">
  <w:body>
    <w:p>
      <w:r><w:t>保留</w:t></w:r>
      <w:del w:id="1" w:author="reviewer"><w:r><w:delText>删除旧词</w:delText></w:r></w:del>
      <w:ins w:id="2" w:author="reviewer"><w:r><w:t>新增文本</w:t></w:r></w:ins>
    </w:p>
    <w:p>
      <w:r><w:t>普通可编辑段落</w:t></w:r>
    </w:p>
  </w:body>
</w:document>
"""
    return _write_raw_docx(path, document_xml)


def count_docx_comments(path: Path) -> int:
    with zipfile.ZipFile(path, "r") as zf:
        if "word/comments.xml" not in zf.namelist():
            return 0
        root = etree.fromstring(zf.read("word/comments.xml"), parser=_make_xml_parser())
        return len(root.findall(f"{W}comment"))


def read_comment_texts(path: Path) -> dict[str, str]:
    with zipfile.ZipFile(path, "r") as zf:
        if "word/comments.xml" not in zf.namelist():
            return {}
        root = etree.fromstring(zf.read("word/comments.xml"), parser=_make_xml_parser())
        result: dict[str, str] = {}
        for elem in root.findall(f"{W}comment"):
            cid = elem.get(f"{W}id") or ""
            texts = [t.text or "" for t in elem.findall(f".//{W}t")]
            result[cid] = "\n".join(texts)
        return result


def extract_comment_anchored_text(path: Path) -> dict[str, str]:
    """Return mapping of comment_id -> concatenated <w:t> between commentRangeStart and commentRangeEnd."""
    with zipfile.ZipFile(path, "r") as zf:
        doc_root = etree.fromstring(zf.read("word/document.xml"), parser=_make_xml_parser())

    active: set[str] = set()
    captured: dict[str, list[str]] = {}
    for elem in doc_root.iter():
        if elem.tag == f"{W}commentRangeStart":
            cid = elem.get(f"{W}id") or ""
            active.add(cid)
            captured.setdefault(cid, [])
        elif elem.tag == f"{W}commentRangeEnd":
            cid = elem.get(f"{W}id") or ""
            active.discard(cid)
        elif elem.tag == f"{W}t" and elem.text:
            for cid in active:
                captured[cid].append(elem.text)
    return {cid: "".join(parts) for cid, parts in captured.items()}


def test_mode1_cross_run_edit_preserves_formatting_and_protects_fields(tmp_path: Path) -> None:
    # Review Focus #1: Run0("核心", bold=True) + Run1("组健", color="FF0000") + Field("图 3-2") + Run2("说明")
    src = build_formatted_field_docx(tmp_path / "src.docx")
    parsed = parse_docx(src)
    b = parsed.blocks[0].model_copy(update={"text": "核心组件图 3-2说明"})
    out = export_modified_docx(src, [b], tmp_path / "mode1.docx")
    reopened = docx.Document(out)
    assert reopened.paragraphs[0].runs[0].bold is True
    assert parse_docx(out).blocks[0].text == "核心组件图 3-2说明"
    assert len(parse_docx(out).blocks[0].protected_spans) == 1

    # 覆盖域保护区时必须拒绝改写
    bad = parsed.blocks[0].model_copy(update={"text": "核心组健图 9-9说明"})
    with pytest.raises(ProtectedSpanEditError):
        export_modified_docx(src, [bad], tmp_path / "bad.docx")


def test_mode1_cross_three_runs_preserves_first_rpr_truncates_last_clears_middle(
    tmp_path: Path,
) -> None:
    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W_NS}">
  <w:body>
    <w:p>
      <w:r>
        <w:rPr><w:b/></w:rPr>
        <w:t>前缀错</w:t>
      </w:r>
      <w:r>
        <w:rPr><w:i/></w:rPr>
        <w:t>中间被删</w:t>
      </w:r>
      <w:r>
        <w:rPr><w:color w:val="0000FF"/></w:rPr>
        <w:t>误后缀</w:t>
      </w:r>
    </w:p>
  </w:body>
</w:document>
"""
    src = _write_raw_docx(tmp_path / "three_runs.docx", document_xml)
    parsed = parse_docx(src)
    assert parsed.blocks[0].text == "前缀错中间被删误后缀"

    edited = parsed.blocks[0].model_copy(update={"text": "前缀 规范词 后缀"})
    out = export_modified_docx(src, [edited], tmp_path / "three_runs_out.docx")

    assert parse_docx(out).blocks[0].text == "前缀 规范词 后缀"
    reopened = docx.Document(out)
    runs = reopened.paragraphs[0].runs
    assert runs[0].bold is True
    assert runs[0].text == "前缀 规范词 "
    assert runs[1].text == ""
    assert runs[2].text == "后缀"
    assert str(runs[2].font.color.rgb) == "0000FF"

    # Verify xml:space="preserve" on modified <w:t>
    with zipfile.ZipFile(out, "r") as zf:
        root = etree.fromstring(zf.read("word/document.xml"), parser=_make_xml_parser())
    first_t = root.find(f".//{W}p/{W}r[1]/{W}t")
    assert first_t is not None
    assert first_t.get("{http://www.w3.org/XML/1998/namespace}space") == "preserve"


def test_mode1_fldsimple_and_adjacent_edits_and_shifted_protected_spans(
    tmp_path: Path,
) -> None:
    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W_NS}">
  <w:body>
    <w:p>
      <w:r><w:t>见</w:t></w:r>
      <w:fldSimple w:instr=" SEQ Figure \\* ARABIC "><w:r><w:t>图 3-2</w:t></w:r></w:fldSimple>
      <w:r><w:t>说名</w:t></w:r>
    </w:p>
  </w:body>
</w:document>
"""
    src = _write_raw_docx(tmp_path / "fldsimple.docx", document_xml)
    parsed = parse_docx(src)
    orig = parsed.blocks[0]
    assert orig.text == "见图 3-2说名"
    assert orig.protected_spans == [ProtectedSpan(start=1, end=6, kind="field")]

    # Simulate Task 9 shifting protected_spans after editing before AND after fldSimple
    edited = orig.model_copy(
        update={
            "text": "详细参见图 3-2说明",
            "protected_spans": [ProtectedSpan(start=4, end=9, kind="field")],
        }
    )
    out = export_modified_docx(src, [edited], tmp_path / "fldsimple_out.docx")
    reparsed = parse_docx(out)
    assert reparsed.blocks[0].text == "详细参见图 3-2说明"
    assert reparsed.blocks[0].protected_spans == [ProtectedSpan(start=4, end=9, kind="field")]

    # Editing inside fldSimple must raise ProtectedSpanEditError
    bad = orig.model_copy(update={"text": "见图 4-1说名"})
    with pytest.raises(ProtectedSpanEditError):
        export_modified_docx(src, [bad], tmp_path / "fldsimple_bad.docx")


def test_mode1_custom_non_field_protected_span_rejected(tmp_path: Path) -> None:
    src = build_sample_docx(tmp_path / "plain.docx", ["系统编号ABC-01待审核"])
    parsed = parse_docx(src)
    block = parsed.blocks[0].model_copy(
        update={
            "protected_spans": [ProtectedSpan(start=4, end=10, kind="custom")],
            "text": "系统编号XYZ-99待审核",
        }
    )
    with pytest.raises(ProtectedSpanEditError):
        export_modified_docx(src, [block], tmp_path / "rejected.docx")


def test_mode2_and_mode3_dual_commented_docx_exports(tmp_path: Path) -> None:
    src = build_sample_docx(tmp_path / "src.docx", ["核心组健达到500Mpa，语句略显重复。"])
    parsed = parse_docx(src)
    edited = parsed.blocks[0].model_copy(
        update={"text": "核心分布式组件达到500Mpa，语句略显重复。"}
    )
    issues = [
        make_issue("i1", edited.block_id, 2, 7, 2, 4, "组健", "分布式组件", status="accepted"),
        make_issue("i2", edited.block_id, 12, 15, 9, 12, "Mpa", "MPa", status="pending"),
        make_issue(
            "i3",
            edited.block_id,
            0,
            len(edited.text),
            0,
            len(parsed.blocks[0].text),
            parsed.blocks[0].text,
            "",
            status="pending",
            is_paragraph_level=True,
        ),
        make_issue("i4", edited.block_id, 16, 18, 13, 15, "语句", "措辞", status="ignored"),
    ]
    m2 = export_commented_edited_docx(src, [edited], issues, tmp_path / "m2.docx")
    m3 = export_commented_original_docx(src, [edited], issues, tmp_path / "m3.docx")

    assert parse_docx(m2).blocks[0].text == "核心分布式组件达到500Mpa，语句略显重复。"
    assert count_docx_comments(m2) == 2  # 仅 pending (i2, i3)
    assert parse_docx(m3).blocks[0].text == "核心组健达到500Mpa，语句略显重复。"
    assert count_docx_comments(m3) == 3  # pending + accepted (i1, i2, i3)，不含 ignored
    assert docx.Document(m2) is not None and docx.Document(m3) is not None

    # Verify exact anchored spans in Mode 2 and Mode 3
    m2_anchors = set(extract_comment_anchored_text(m2).values())
    assert "Mpa" in m2_anchors
    assert "核心分布式组件达到500Mpa，语句略显重复。" in m2_anchors

    m3_anchors = set(extract_comment_anchored_text(m3).values())
    assert "组健" in m3_anchors
    assert "Mpa" in m3_anchors
    assert "核心组健达到500Mpa，语句略显重复。" in m3_anchors


def test_mode3_excludes_superseded_and_handles_missing_orig_offsets_and_field_fallback(
    tmp_path: Path,
) -> None:
    src = build_formatted_field_docx(tmp_path / "field_src.docx")
    parsed = parse_docx(src)
    b = parsed.blocks[0]  # "核心组健图 3-2说明", field at [4, 9)

    issues = [
        # Valid pending on non-field span
        make_issue("i1", b.block_id, 2, 4, 2, 4, "组健", "组件", status="pending"),
        # Overlapping field -> must fall back cleanly outside field without tearing fldChar
        make_issue("i2", b.block_id, 4, 9, 4, 9, "图 3-2", "图 3-1", status="pending"),
        # Missing orig_start_offset -> must fall back to paragraph-level anchor in Mode 3
        make_issue("i3", b.block_id, 9, 11, None, None, "说明", "阐述", status="pending"),
        # Superseded -> excluded in Mode 3
        make_issue("i4", b.block_id, 0, 2, 0, 2, "核心", "关键", status="superseded"),
    ]
    m3 = export_commented_original_docx(src, [b], issues, tmp_path / "m3_field.docx")

    assert count_docx_comments(m3) == 3  # i1, i2, i3 (not i4)
    reparsed = parse_docx(m3)
    assert reparsed.blocks[0].text == "核心组健图 3-2说明"
    assert len(reparsed.blocks[0].protected_spans) == 1

    # Verify no commentRangeStart/End or commentReference sits inside fldChar begin..end
    with zipfile.ZipFile(m3, "r") as zf:
        doc_root = etree.fromstring(zf.read("word/document.xml"), parser=_make_xml_parser())
    p_elem = doc_root.find(f".//{W}p")
    assert p_elem is not None
    in_field = 0
    for child in p_elem:
        if child.tag in (f"{W}commentRangeStart", f"{W}commentRangeEnd"):
            assert in_field == 0
        elif child.tag == f"{W}r":
            if child.find(f"{W}commentReference") is not None:
                assert in_field == 0
            for fc in child.findall(f"{W}fldChar"):
                ft = fc.get(f"{W}fldCharType")
                if ft == "begin":
                    in_field += 1
                elif ft == "end":
                    in_field -= 1
    assert in_field == 0


def test_comment_appends_to_existing_comments_without_clobbering_ids_or_parts(
    tmp_path: Path,
) -> None:
    existing_comments = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:comments xmlns:w="{W_NS}">
  <w:comment w:id="5" w:author="OldAuthor" w:date="2026-01-01T00:00:00Z">
    <w:p><w:r><w:t>原有批注内容</w:t></w:r></w:p>
  </w:comment>
</w:comments>
"""
    content_types = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="{CT_NS}">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/comments.xml" ContentType="{COMMENTS_CONTENT_TYPE}"/>
</Types>
"""
    doc_rels = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="{REL_NS}">
  <Relationship Id="rId7" Type="{COMMENTS_REL_TYPE}" Target="comments.xml"/>
</Relationships>
"""
    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W_NS}">
  <w:body>
    <w:p>
      <w:commentRangeStart w:id="5"/>
      <w:r><w:t>原有批注段落组健测试</w:t></w:r>
      <w:commentRangeEnd w:id="5"/>
      <w:r><w:commentReference w:id="5"/></w:r>
    </w:p>
  </w:body>
</w:document>
"""
    src = _write_raw_docx(
        tmp_path / "with_comments.docx",
        document_xml,
        extra_files={"word/comments.xml": existing_comments},
        content_types_xml=content_types,
        doc_rels_xml=doc_rels,
    )
    parsed = parse_docx(src)
    b = parsed.blocks[0]
    issue = make_issue("i1", b.block_id, 6, 8, 6, 8, "组健", "组件", status="pending")
    out = export_commented_original_docx(src, [b], [issue], tmp_path / "appended.docx")

    texts = read_comment_texts(out)
    assert "5" in texts and "原有批注内容" in texts["5"]
    assert "6" in texts and "组件" in texts["6"]
    assert len(texts) == 2

    # Ensure no duplicate Content_Types Override or document.xml.rels Relationship
    with zipfile.ZipFile(out, "r") as zf:
        ct_root = etree.fromstring(zf.read("[Content_Types].xml"), parser=_make_xml_parser())
        overrides = [
            e
            for e in ct_root.findall(f"{{{CT_NS}}}Override")
            if e.get("PartName") == "/word/comments.xml"
        ]
        assert len(overrides) == 1

        rel_root = etree.fromstring(
            zf.read("word/_rels/document.xml.rels"), parser=_make_xml_parser()
        )
        rels = [
            e
            for e in rel_root.findall(f"{{{REL_NS}}}Relationship")
            if e.get("Type") == COMMENTS_REL_TYPE
        ]
        assert len(rels) == 1


def test_table_cells_and_assets_preserved_across_modes(tmp_path: Path) -> None:
    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W_NS}">
  <w:body>
    <w:tbl>
      <w:tblGrid>
        <w:gridCol w:w="2400"/>
        <w:gridCol w:w="2400"/>
      </w:tblGrid>
      <w:tr>
        <w:tc>
          <w:tcPr><w:gridSpan w:val="2"/></w:tcPr>
          <w:p><w:r><w:t>表头信息</w:t></w:r></w:p>
        </w:tc>
      </w:tr>
      <w:tr>
        <w:tc><w:p><w:r><w:t>额定功率</w:t></w:r></w:p></w:tc>
        <w:tc><w:p><w:r><w:t>500Mpa</w:t></w:r></w:p></w:tc>
      </w:tr>
    </w:tbl>
  </w:body>
</w:document>
"""
    fake_png = b"\x89PNG\r\n\x1a\nfake-image-bytes"
    header_xml = f'<?xml version="1.0" encoding="UTF-8"?><w:hdr xmlns:w="{W_NS}"><w:p><w:r><w:t>页眉</w:t></w:r></w:p></w:hdr>'
    src = _write_raw_docx(
        tmp_path / "tbl_assets.docx",
        document_xml,
        extra_files={
            "word/media/image1.png": fake_png,
            "word/header1.xml": header_xml,
        },
    )
    parsed = parse_docx(src)
    assert [b.text for b in parsed.blocks] == ["表头信息", "额定功率", "500Mpa"]

    blocks = [
        parsed.blocks[0],
        parsed.blocks[1],
        parsed.blocks[2].model_copy(update={"text": "500MPa"}),
    ]
    issue = make_issue("i1", blocks[2].block_id, 3, 6, 3, 6, "Mpa", "MPa", status="pending")

    out_m1 = export_modified_docx(src, blocks, tmp_path / "tbl_m1.docx")
    out_m2 = export_commented_edited_docx(src, blocks, [issue], tmp_path / "tbl_m2.docx")
    out_m3 = export_commented_original_docx(src, blocks, [issue], tmp_path / "tbl_m3.docx")

    assert [b.text for b in parse_docx(out_m1).blocks] == ["表头信息", "额定功率", "500MPa"]
    assert count_docx_comments(out_m2) == 1
    assert count_docx_comments(out_m3) == 1
    assert [b.text for b in parse_docx(out_m3).blocks] == ["表头信息", "额定功率", "500Mpa"]

    for out_file in (out_m1, out_m2, out_m3):
        with zipfile.ZipFile(out_file, "r") as zf:
            assert zf.read("word/media/image1.png") == fake_png
            assert zf.read("word/header1.xml").decode("utf-8") == header_xml


def test_tracked_changes_paragraph_untouched_and_summary_exports(tmp_path: Path) -> None:
    rev_src = build_docx_with_revisions(tmp_path / "rev.docx")
    parsed = parse_docx(rev_src)
    # Attempt to mutate the read-only revision paragraph must be ignored in Mode 1/2
    mutated_blocks = [
        parsed.blocks[0].model_copy(update={"text": "试图篡改修订段落"}),
        parsed.blocks[1].model_copy(update={"text": "普通已编辑段落"}),
    ]
    out = export_modified_docx(rev_src, mutated_blocks, tmp_path / "rev_out.docx")
    reparsed = parse_docx(out)
    assert reparsed.has_tracked_changes is True
    assert reparsed.blocks[0].text == parsed.blocks[0].text
    assert reparsed.blocks[1].text == "普通已编辑段落"

    # Mode 2 on revision doc keeps tracked changes intact and attaches paragraph-level comment safely
    rev_issue = make_issue(
        "i1",
        parsed.blocks[0].block_id,
        0,
        2,
        0,
        2,
        "保留",
        "保持",
        status="pending",
    )
    out_m2 = export_commented_edited_docx(
        rev_src, mutated_blocks, [rev_issue], tmp_path / "rev_m2.docx"
    )
    reparsed_m2 = parse_docx(out_m2)
    assert reparsed_m2.has_tracked_changes is True
    assert reparsed_m2.blocks[0].text == parsed.blocks[0].text
    assert count_docx_comments(out_m2) == 1

    xlsx_path = export_summary_xlsx(
        "报告A.docx",
        parsed.blocks,
        [rev_issue],
        tmp_path / "s.xlsx",
    )
    wb = openpyxl.load_workbook(xlsx_path)
    try:
        assert wb.active is not None
        assert wb.active.max_row == 2
        assert wb.active.cell(row=1, column=1).font.bold is True
    finally:
        wb.close()

    md = export_summary_markdown("报告A.docx", parsed.blocks, [rev_issue])
    assert "报告A.docx" in md and "保留" in md


def test_summary_exporters_and_modified_plain_text_roundtrip(tmp_path: Path) -> None:
    md_path = tmp_path / "sample.md"
    md_path.write_text("# 第一章 概述\n\n这是核心组健正文。\n\n## 1.1 指标\n\n达到500Mpa。\n", encoding="utf-8")
    parsed_md = parse_markdown(md_path)
    edited_md_blocks = [
        parsed_md.blocks[0],
        parsed_md.blocks[1].model_copy(update={"text": "这是核心组件正文。"}),
        parsed_md.blocks[2],
        parsed_md.blocks[3].model_copy(update={"text": "达到500MPa。"}),
    ]
    exported_md = export_modified_plain_text(edited_md_blocks, is_markdown=True)
    re_md_path = tmp_path / "re_sample.md"
    re_md_path.write_text(exported_md, encoding="utf-8")
    reparsed_md = parse_markdown(re_md_path)
    assert [b.text for b in reparsed_md.blocks] == [b.text for b in edited_md_blocks]
    assert [b.heading_level for b in reparsed_md.blocks] == [1, None, 2, None]

    txt_path = tmp_path / "sample.txt"
    txt_path.write_text("第一段原稿。\n\n第二段原稿。\n", encoding="utf-8")
    parsed_txt = parse_text(txt_path)
    edited_txt_blocks = [
        parsed_txt.blocks[0].model_copy(update={"text": "第一段改稿。"}),
        parsed_txt.blocks[1],
    ]
    exported_txt = export_modified_plain_text(edited_txt_blocks, is_markdown=False)
    re_txt_path = tmp_path / "re_sample.txt"
    re_txt_path.write_text(exported_txt, encoding="utf-8")
    reparsed_txt = parse_text(re_txt_path)
    assert [b.text for b in reparsed_txt.blocks] == ["第一段改稿。", "第二段原稿。"]

    # Markdown escaping & xlsx formula-safe string handling
    formula_issue = make_issue(
        "i_formula",
        edited_md_blocks[1].block_id,
        0,
        4,
        0,
        4,
        "=A|B\nline2",
        "正常|文本",
        reason="含管道符|和\n换行",
        status="pending",
    )
    summary_md = export_summary_markdown("测试|报告.md", edited_md_blocks, [formula_issue])
    assert "\\|" in summary_md
    assert "<br>" in summary_md
    assert "第一章 概述" in summary_md

    summary_xlsx = export_summary_xlsx(
        "测试报告.md", edited_md_blocks, [formula_issue], tmp_path / "formula.xlsx"
    )
    wb = openpyxl.load_workbook(summary_xlsx, data_only=False)
    try:
        ws = wb.active
        assert ws is not None
        assert ws.max_row == 2
        orig_cell = ws.cell(row=2, column=3)
        assert orig_cell.data_type == "s"
        assert orig_cell.value == "=A|B\nline2"
    finally:
        wb.close()

    # Empty issues summary should still be valid
    empty_xlsx = export_summary_xlsx("空报告.md", edited_md_blocks, [], tmp_path / "empty.xlsx")
    wb_empty = openpyxl.load_workbook(empty_xlsx)
    try:
        assert wb_empty.active is not None
        assert wb_empty.active.max_row == 1
    finally:
        wb_empty.close()
    empty_md = export_summary_markdown("空报告.md", edited_md_blocks, [])
    assert "空报告.md" in empty_md


def test_overlapping_and_cross_run_comments_preserve_rpr_and_text(tmp_path: Path) -> None:
    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W_NS}">
  <w:body>
    <w:p>
      <w:r>
        <w:rPr><w:b/></w:rPr>
        <w:t>核心组健</w:t>
      </w:r>
      <w:r>
        <w:rPr><w:color w:val="008000"/></w:rPr>
        <w:t>达到500Mpa指标</w:t>
      </w:r>
    </w:p>
  </w:body>
</w:document>
"""
    src = _write_raw_docx(tmp_path / "overlap.docx", document_xml)
    parsed = parse_docx(src)
    b = parsed.blocks[0]  # "核心组健达到500Mpa指标"
    issues = [
        # Crosses Run0 ("核心组健") and Run1 ("达到500Mpa指标"): "组健达到" [2, 6)
        make_issue("i1", b.block_id, 2, 6, 2, 6, "组健达到", "组件达到", status="pending"),
        # Overlaps i1: "达到500Mpa" [4, 12)
        make_issue("i2", b.block_id, 4, 12, 4, 12, "达到500Mpa", "达到500MPa", status="pending"),
    ]
    out = export_commented_original_docx(src, [b], issues, tmp_path / "overlap_out.docx")
    assert parse_docx(out).blocks[0].text == "核心组健达到500Mpa指标"
    assert count_docx_comments(out) == 2

    anchors = extract_comment_anchored_text(out)
    assert anchors["0"] == "组健达到"
    assert anchors["1"] == "达到500Mpa"

    # Verify cloned <w:rPr> preserved on split runs
    reopened = docx.Document(out)
    text_runs = [r for r in reopened.paragraphs[0].runs if r.text]
    assert text_runs[0].text == "核心" and text_runs[0].bold is True
    assert text_runs[1].text == "组健" and text_runs[1].bold is True
    assert text_runs[2].text == "达到" and str(text_runs[2].font.color.rgb) == "008000"
    assert text_runs[3].text == "500Mpa" and str(text_runs[3].font.color.rgb) == "008000"
    assert text_runs[4].text == "指标" and str(text_runs[4].font.color.rgb) == "008000"


def test_field_only_paragraph_insertions_and_comment_fallback(tmp_path: Path) -> None:
    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W_NS}">
  <w:body>
    <w:p>
      <w:pPr><w:pStyle w:val="Normal"/></w:pPr>
      <w:r><w:fldChar w:fldCharType="begin"/></w:r>
      <w:r><w:instrText xml:space="preserve"> REF _Ref1 \\h </w:instrText></w:r>
      <w:r><w:fldChar w:fldCharType="separate"/></w:r>
      <w:r><w:t>图 3-2</w:t></w:r>
      <w:r><w:fldChar w:fldCharType="end"/></w:r>
    </w:p>
  </w:body>
</w:document>
"""
    src = _write_raw_docx(tmp_path / "field_only.docx", document_xml)
    parsed = parse_docx(src)
    b = parsed.blocks[0]
    assert b.text == "图 3-2"

    # Pure insertions before AND after a field-only paragraph keep the field intact
    edited = b.model_copy(update={"text": "见图 3-2所示"})
    out_m1 = export_modified_docx(src, [edited], tmp_path / "field_only_m1.docx")
    reparsed = parse_docx(out_m1)
    assert reparsed.blocks[0].text == "见图 3-2所示"
    assert reparsed.blocks[0].protected_spans == [ProtectedSpan(start=1, end=6, kind="field")]

    # Mode 3 comment on field-only paragraph anchors after <w:pPr> and outside <w:fldChar>
    issue = make_issue("i1", b.block_id, 0, 5, 0, 5, "图 3-2", "图 3-1", status="pending")
    out_m3 = export_commented_original_docx(src, [b], [issue], tmp_path / "field_only_m3.docx")
    assert count_docx_comments(out_m3) == 1
    with zipfile.ZipFile(out_m3, "r") as zf:
        doc_root = etree.fromstring(zf.read("word/document.xml"), parser=_make_xml_parser())
    p_elem = doc_root.find(f".//{W}p")
    assert p_elem is not None
    # <w:pPr> must remain first child
    assert p_elem[0].tag == f"{W}pPr"
    assert p_elem[1].tag == f"{W}commentRangeStart"


def test_mode2_zero_pending_comments_leaves_package_without_comments_xml(tmp_path: Path) -> None:
    src = build_sample_docx(tmp_path / "no_pending.docx", ["核心组健测试"])
    parsed = parse_docx(src)
    edited = parsed.blocks[0].model_copy(update={"text": "核心组件测试"})
    issues = [
        make_issue("i1", edited.block_id, 2, 4, 2, 4, "组健", "组件", status="accepted"),
        make_issue("i2", edited.block_id, 0, 2, 0, 2, "核心", "关键", status="ignored"),
    ]
    out = export_commented_edited_docx(src, [edited], issues, tmp_path / "m2_clean.docx")
    assert parse_docx(out).blocks[0].text == "核心组件测试"
    assert count_docx_comments(out) == 0
    with zipfile.ZipFile(out, "r") as zf:
        assert "word/comments.xml" not in zf.namelist()


def test_summary_locations_for_table_and_pdf_and_package_exports(tmp_path: Path) -> None:
    import app.documents as docs_pkg

    for name in (
        "ProtectedSpanEditError",
        "export_modified_docx",
        "export_commented_edited_docx",
        "export_commented_original_docx",
        "export_summary_xlsx",
        "export_summary_markdown",
        "export_modified_plain_text",
    ):
        assert hasattr(docs_pkg, name)

    blocks = [
        make_block("b0", "技术指标", block_type="heading", order_index=0, heading_level=1, auto_number_prefix="2"),
        make_block(
            "b1",
            "500Mpa",
            block_type="table_cell",
            order_index=1,
            source_meta={"table_idx": 0, "row_idx": 1, "col_idx": 2, "para_idx": 0},
        ),
        make_block(
            "b2",
            "PDF正文",
            block_type="pdf_page_block",
            order_index=2,
            editable=False,
            page_number=3,
            source_meta={"page_number": 3},
        ),
    ]
    issues = [
        make_issue("i1", "b1", 3, 6, 3, 6, "Mpa", "MPa", category="unit", source="hard_rule"),
        make_issue("i2", "b2", 0, 5, 0, 5, "PDF正文", "", category="logic", source="llm", is_paragraph_level=True),
    ]
    md = export_summary_markdown("综合报告.pdf", blocks, issues)
    assert "2 技术指标 · 表1 第2行第3列" in md
    assert "2 技术指标 · 第 3 页" in md
    assert "（仅提示）" in md

    xlsx_path = export_summary_xlsx("综合报告.pdf", blocks, issues, tmp_path / "combo.xlsx")
    wb = openpyxl.load_workbook(xlsx_path)
    try:
        ws = wb.active
        assert ws is not None
        assert ws.max_row == 3
        assert ws.cell(row=2, column=2).value == "2 技术指标 · 表1 第2行第3列"
        assert ws.cell(row=3, column=2).value == "2 技术指标 · 第 3 页"
    finally:
        wb.close()


def _build_field_boundary_docx(
    path: Path, prefix: str, field_text: str, suffix: str
) -> Path:
    prefix_xml = f"<w:r><w:t xml:space=\"preserve\">{prefix}</w:t></w:r>" if prefix else ""
    suffix_xml = f"<w:r><w:t xml:space=\"preserve\">{suffix}</w:t></w:r>" if suffix else ""
    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W_NS}">
  <w:body>
    <w:p>
      {prefix_xml}
      <w:r><w:fldChar w:fldCharType="begin"/></w:r>
      <w:r><w:instrText xml:space="preserve"> REF _RefBoundary \\h </w:instrText></w:r>
      <w:r><w:fldChar w:fldCharType="separate"/></w:r>
      <w:r><w:t xml:space="preserve">{field_text}</w:t></w:r>
      <w:r><w:fldChar w:fldCharType="end"/></w:r>
      {suffix_xml}
    </w:p>
  </w:body>
</w:document>
"""
    return _write_raw_docx(path, document_xml)


def test_mode1_leading_duplicate_deletion_adjacent_to_field_succeeds(tmp_path: Path) -> None:
    # Concrete repro: Run0("经多次试验验证，相关参数指标详见表") + Field("表 3-2") + Run2("。")
    # Deleting the duplicated non-field "表" before the field must NOT trigger ProtectedSpanEditError.
    src = _build_field_boundary_docx(
        tmp_path / "lead_dup_del.docx",
        "经多次试验验证，相关参数指标详见表",
        "表 3-2",
        "。",
    )
    parsed = parse_docx(src)
    orig = parsed.blocks[0]
    assert orig.text == "经多次试验验证，相关参数指标详见表表 3-2。"
    assert orig.protected_spans == [ProtectedSpan(start=17, end=22, kind="field")]

    edited = orig.model_copy(
        update={
            "text": "经多次试验验证，相关参数指标详见表 3-2。",
            "protected_spans": [ProtectedSpan(start=16, end=21, kind="field")],
        }
    )
    out = export_modified_docx(src, [edited], tmp_path / "lead_dup_del_out.docx")
    reparsed = parse_docx(out)
    assert reparsed.blocks[0].text == "经多次试验验证，相关参数指标详见表 3-2。"
    assert reparsed.blocks[0].protected_spans == [ProtectedSpan(start=16, end=21, kind="field")]

    # Symmetric leading insertion whose boundary char matches the field's leading char
    src_ins = _build_field_boundary_docx(
        tmp_path / "lead_ins.docx",
        "经多次试验验证，相关参数指标详见",
        "表 3-2",
        "。",
    )
    parsed_ins = parse_docx(src_ins)
    edited_ins = parsed_ins.blocks[0].model_copy(
        update={"text": "经多次试验验证，相关参数指标详见表X表 3-2。"}
    )
    out_ins = export_modified_docx(src_ins, [edited_ins], tmp_path / "lead_ins_out.docx")
    reparsed_ins = parse_docx(out_ins)
    assert reparsed_ins.blocks[0].text == "经多次试验验证，相关参数指标详见表X表 3-2。"
    assert reparsed_ins.blocks[0].protected_spans == [
        ProtectedSpan(start=18, end=23, kind="field")
    ]

    # Genuine deletion of the field's own leading "表" (no duplicate outside) must still fail
    bad_del = parsed_ins.blocks[0].model_copy(
        update={"text": "经多次试验验证，相关参数指标详见 3-2。"}
    )
    with pytest.raises(ProtectedSpanEditError):
        export_modified_docx(src_ins, [bad_del], tmp_path / "bad_lead_del.docx")


def test_mode1_trailing_boundary_insertion_and_deletion_adjacent_to_field_succeeds(
    tmp_path: Path,
) -> None:
    # Concrete repro: Run0("见") + Field("图 3-2") + Run2("所示，这是很长的一段后文说明。")
    # Inserting "2" immediately after Field("图 3-2") when suffix is longer than prefix.
    src = _build_field_boundary_docx(
        tmp_path / "trail_ins.docx",
        "见",
        "图 3-2",
        "所示，这是很长的一段后文说明。",
    )
    parsed = parse_docx(src)
    orig = parsed.blocks[0]
    assert orig.text == "见图 3-2所示，这是很长的一段后文说明。"
    assert orig.protected_spans == [ProtectedSpan(start=1, end=6, kind="field")]

    edited = orig.model_copy(update={"text": "见图 3-22所示，这是很长的一段后文说明。"})
    out = export_modified_docx(src, [edited], tmp_path / "trail_ins_out.docx")
    reparsed = parse_docx(out)
    assert reparsed.blocks[0].text == "见图 3-22所示，这是很长的一段后文说明。"
    assert reparsed.blocks[0].protected_spans == [ProtectedSpan(start=1, end=6, kind="field")]

    # Symmetric trailing duplicate deletion right after the field (including at start of paragraph)
    src_del = _build_field_boundary_docx(
        tmp_path / "trail_del.docx",
        "",
        "2",
        "2所示，这是很长的一段后文说明。",
    )
    parsed_del = parse_docx(src_del)
    edited_del = parsed_del.blocks[0].model_copy(
        update={"text": "2所示，这是很长的一段后文说明。"}
    )
    out_del = export_modified_docx(src_del, [edited_del], tmp_path / "trail_del_out.docx")
    reparsed_del = parse_docx(out_del)
    assert reparsed_del.blocks[0].text == "2所示，这是很长的一段后文说明。"
    assert reparsed_del.blocks[0].protected_spans == [ProtectedSpan(start=0, end=1, kind="field")]

    # Genuine insertion inside the field (e.g. "图 3--2") or deletion inside repeated-char field must still fail
    bad_ins = orig.model_copy(update={"text": "见图 3--2所示，这是很长的一段后文说明。"})
    with pytest.raises(ProtectedSpanEditError):
        export_modified_docx(src, [bad_ins], tmp_path / "bad_mid_ins.docx")

    src_rep = _build_field_boundary_docx(tmp_path / "rep_field.docx", "前文", "AA", "后文")
    parsed_rep = parse_docx(src_rep)
    bad_rep = parsed_rep.blocks[0].model_copy(update={"text": "前文A后文"})
    with pytest.raises(ProtectedSpanEditError):
        export_modified_docx(src_rep, [bad_rep], tmp_path / "bad_rep.docx")


