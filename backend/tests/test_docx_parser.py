from __future__ import annotations

import zipfile
from pathlib import Path

from lxml import etree

from app.documents.docx_parser import parse_docx
from app.documents.numbering import NumberingResolver
from tests.helpers import build_sample_docx

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

CONTENT_TYPES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
  <Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>
</Types>
"""

RELS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>
"""

DOC_RELS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" Target="numbering.xml"/>
</Relationships>
"""


def _write_raw_docx(
    path: Path,
    document_xml: str,
    styles_xml: str | None = None,
    numbering_xml: str | None = None,
) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", RELS_XML)
        zf.writestr("word/_rels/document.xml.rels", DOC_RELS_XML)
        zf.writestr("word/document.xml", document_xml)
        if styles_xml is not None:
            zf.writestr("word/styles.xml", styles_xml)
        if numbering_xml is not None:
            zf.writestr("word/numbering.xml", numbering_xml)
    return path


def build_auto_numbered_docx(path: Path) -> Path:
    """Build a .docx where Heading 1/2 inherit <w:numPr> via styles.xml basedOn chain
    and use <w:lvlOverride><w:startOverride/> to override abstractNum start values.
    """
    styles_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="{W_NS}">
  <w:style w:type="paragraph" w:styleId="HeadingBase">
    <w:name w:val="Heading Base"/>
    <w:pPr>
      <w:numPr>
        <w:numId w:val="1"/>
      </w:numPr>
    </w:pPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading1">
    <w:name w:val="heading 1"/>
    <w:basedOn w:val="HeadingBase"/>
    <w:pPr>
      <w:numPr>
        <w:ilvl w:val="0"/>
      </w:numPr>
      <w:outlineLvl w:val="0"/>
    </w:pPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading2">
    <w:name w:val="heading 2"/>
    <w:basedOn w:val="HeadingBase"/>
    <w:pPr>
      <w:numPr>
        <w:ilvl w:val="1"/>
      </w:numPr>
      <w:outlineLvl w:val="1"/>
    </w:pPr>
  </w:style>
</w:styles>
"""
    numbering_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:numbering xmlns:w="{W_NS}">
  <w:abstractNum w:abstractNumId="10">
    <w:lvl w:ilvl="0">
      <w:start w:val="9"/>
      <w:numFmt w:val="decimal"/>
      <w:lvlText w:val="%1"/>
    </w:lvl>
    <w:lvl w:ilvl="1">
      <w:start w:val="5"/>
      <w:numFmt w:val="decimal"/>
      <w:lvlText w:val="%1.%2"/>
    </w:lvl>
  </w:abstractNum>
  <w:num w:numId="1">
    <w:abstractNumId w:val="10"/>
    <w:lvlOverride w:ilvl="0">
      <w:startOverride w:val="1"/>
    </w:lvlOverride>
    <w:lvlOverride w:ilvl="1">
      <w:startOverride w:val="1"/>
    </w:lvlOverride>
  </w:num>
</w:numbering>
"""
    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W_NS}">
  <w:body>
    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>总体架构</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>背景</w:t></w:r></w:p>
    <w:p><w:r><w:t>这是正文段落。</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>目标</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>详细设计</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>接口定义</w:t></w:r></w:p>
  </w:body>
</w:document>
"""
    return _write_raw_docx(path, document_xml, styles_xml=styles_xml, numbering_xml=numbering_xml)


def build_docx_with_fields(path: Path) -> Path:
    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W_NS}">
  <w:body>
    <w:p>
      <w:r><w:t>见</w:t></w:r>
      <w:r><w:fldChar w:fldCharType="begin"/></w:r>
      <w:r><w:instrText xml:space="preserve"> REF _Ref1001 \\h </w:instrText></w:r>
      <w:r><w:fldChar w:fldCharType="separate"/></w:r>
      <w:r><w:t>图 3-2</w:t></w:r>
      <w:r><w:fldChar w:fldCharType="end"/></w:r>
      <w:r><w:t>所示</w:t></w:r>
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


def build_docx_with_table(path: Path) -> Path:
    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W_NS}">
  <w:body>
    <w:tbl>
      <w:tblGrid>
        <w:gridCol w:w="2400"/>
        <w:gridCol w:w="2400"/>
      </w:tblGrid>
      <w:tr>
        <w:tc><w:p><w:r><w:t>参数名</w:t></w:r></w:p></w:tc>
        <w:tc><w:p><w:r><w:t>指标值</w:t></w:r></w:p></w:tc>
      </w:tr>
      <w:tr>
        <w:tc><w:p><w:r><w:t>额定功率</w:t></w:r></w:p></w:tc>
        <w:tc><w:p><w:r><w:t>500 kW</w:t></w:r></w:p></w:tc>
      </w:tr>
    </w:tbl>
  </w:body>
</w:document>
"""
    return _write_raw_docx(path, document_xml)


def test_docx_inherited_multilevel_numbering_reset_and_override(tmp_path: Path) -> None:
    # Review Focus #3: Heading 1/2 在 styles.xml 继承 <w:numPr>，二级随一级递增归 1，且含 lvlOverride
    doc_path = build_auto_numbered_docx(tmp_path / "numbered.docx")
    parsed = parse_docx(doc_path)
    headings = [b for b in parsed.blocks if b.block_type == "heading"]
    prefixes = [b.auto_number_prefix for b in headings]
    assert prefixes == ["1", "1.1", "1.2", "2", "2.1"]
    assert [b.heading_level for b in headings] == [1, 2, 2, 1, 2]
    assert parsed.file_format == "docx"
    assert parsed.has_tracked_changes is False
    assert parsed.char_count == sum(len(b.text) for b in parsed.blocks)
    for b in parsed.blocks:
        assert b.original_text == b.text
        assert "para_idx" in b.source_meta
        assert "table_idx" not in b.source_meta


def test_docx_field_cached_text_and_protected_spans(tmp_path: Path) -> None:
    doc_path = build_docx_with_fields(tmp_path / "fields.docx")
    parsed = parse_docx(doc_path)
    para = parsed.blocks[0]
    assert para.text == "见图 3-2所示"
    assert para.original_text == "见图 3-2所示"
    assert len(para.protected_spans) == 1
    span = para.protected_spans[0]
    assert span.kind == "field"
    assert para.text[span.start:span.end] == "图 3-2"


def test_docx_fldsimple_and_nested_complex_fields(tmp_path: Path) -> None:
    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W_NS}">
  <w:body>
    <w:p>
      <w:r><w:t>图 </w:t></w:r>
      <w:fldSimple w:instr=" STYLEREF 1 \\s "><w:r><w:t>3</w:t></w:r></w:fldSimple>
      <w:r><w:t>-</w:t></w:r>
      <w:fldSimple w:instr=" SEQ Figure \\* ARABIC "><w:r><w:t>2</w:t></w:r></w:fldSimple>
      <w:r><w:t> 架构图</w:t></w:r>
    </w:p>
    <w:p>
      <w:r><w:t>参见</w:t></w:r>
      <w:r><w:fldChar w:fldCharType="begin"/></w:r>
      <w:r><w:instrText> IF </w:instrText></w:r>
      <w:r><w:fldChar w:fldCharType="begin"/></w:r>
      <w:r><w:instrText> SEQ Fig </w:instrText></w:r>
      <w:r><w:fldChar w:fldCharType="separate"/></w:r>
      <w:r><w:t>HIDDEN_INNER</w:t></w:r>
      <w:r><w:fldChar w:fldCharType="end"/></w:r>
      <w:r><w:instrText> = 1 </w:instrText></w:r>
      <w:r><w:fldChar w:fldCharType="separate"/></w:r>
      <w:r><w:t>表 </w:t></w:r>
      <w:r><w:fldChar w:fldCharType="begin"/></w:r>
      <w:r><w:instrText> SEQ Tbl </w:instrText></w:r>
      <w:r><w:fldChar w:fldCharType="separate"/></w:r>
      <w:r><w:t>2-1</w:t></w:r>
      <w:r><w:fldChar w:fldCharType="end"/></w:r>
      <w:r><w:fldChar w:fldCharType="end"/></w:r>
      <w:r><w:t>结果</w:t></w:r>
    </w:p>
  </w:body>
</w:document>
"""
    doc_path = _write_raw_docx(tmp_path / "nested_fields.docx", document_xml)
    parsed = parse_docx(doc_path)

    p0 = parsed.blocks[0]
    assert p0.text == "图 3-2 架构图"
    assert [(p0.text[s.start:s.end], s.kind) for s in p0.protected_spans] == [
        ("3", "field"),
        ("2", "field"),
    ]

    p1 = parsed.blocks[1]
    assert p1.text == "参见表 2-1结果"
    assert "HIDDEN_INNER" not in p1.text
    assert len(p1.protected_spans) == 1
    s = p1.protected_spans[0]
    assert p1.text[s.start:s.end] == "表 2-1"


def test_docx_tracked_changes_accepted_view_and_readonly_lock(tmp_path: Path) -> None:
    doc_path = build_docx_with_revisions(tmp_path / "revisions.docx")
    parsed = parse_docx(doc_path)
    assert parsed.has_tracked_changes is True
    assert parsed.blocks[0].text == "保留新增文本"
    assert parsed.blocks[0].original_text == "保留新增文本"
    assert parsed.blocks[0].editable is False
    assert parsed.blocks[1].text == "普通可编辑段落"
    assert parsed.blocks[1].editable is True
    assert any("修订" in w for w in parsed.warnings)


def test_docx_tables_preserve_cell_locators(tmp_path: Path) -> None:
    doc_path = build_docx_with_table(tmp_path / "table.docx")
    parsed = parse_docx(doc_path)
    cell_blocks = [b for b in parsed.blocks if b.block_type == "table_cell"]
    assert len(parsed.tables) == 1
    assert parsed.tables[0].rows == 2
    assert parsed.tables[0].cols == 2
    assert cell_blocks[0].source_meta == {"table_idx": 0, "row_idx": 0, "col_idx": 0, "para_idx": 0}
    assert cell_blocks[3].source_meta == {"table_idx": 0, "row_idx": 1, "col_idx": 1, "para_idx": 0}


def test_docx_tables_reading_order_and_merged_cells(tmp_path: Path) -> None:
    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W_NS}">
  <w:body>
    <w:p><w:r><w:t>表前段落</w:t></w:r></w:p>
    <w:p/>
    <w:tbl>
      <w:tblGrid>
        <w:gridCol w:w="2000"/>
        <w:gridCol w:w="2000"/>
        <w:gridCol w:w="2000"/>
      </w:tblGrid>
      <w:tr>
        <w:tc>
          <w:tcPr><w:vMerge w:val="restart"/></w:tcPr>
          <w:p><w:r><w:t>类别</w:t></w:r></w:p>
        </w:tc>
        <w:tc>
          <w:tcPr><w:gridSpan w:val="2"/></w:tcPr>
          <w:p><w:r><w:t>合并标题</w:t></w:r></w:p>
        </w:tc>
      </w:tr>
      <w:tr>
        <w:tc>
          <w:tcPr><w:vMerge/></w:tcPr>
          <w:p/>
        </w:tc>
        <w:tc>
          <w:p><w:r><w:t>值A1</w:t></w:r></w:p>
          <w:p><w:r><w:t>值A2</w:t></w:r></w:p>
        </w:tc>
        <w:tc>
          <w:p><w:r><w:t>值B</w:t></w:r></w:p>
        </w:tc>
      </w:tr>
    </w:tbl>
    <w:p><w:r><w:t>表后段落</w:t></w:r></w:p>
  </w:body>
</w:document>
"""
    doc_path = _write_raw_docx(tmp_path / "merged_table.docx", document_xml)
    parsed = parse_docx(doc_path)

    # Reading order: body para 0 -> table cells -> body para 2 (skipping empty para 1)
    assert [b.text for b in parsed.blocks] == ["表前段落", "类别", "合并标题", "值A1", "值A2", "值B", "表后段落"]
    assert [b.order_index for b in parsed.blocks] == list(range(len(parsed.blocks)))
    assert parsed.blocks[0].source_meta == {"para_idx": 0}
    assert parsed.blocks[-1].source_meta == {"para_idx": 2}

    # Multi-paragraph cell preserves para_idx 0 and 1
    assert parsed.blocks[3].source_meta == {"table_idx": 0, "row_idx": 1, "col_idx": 1, "para_idx": 0}
    assert parsed.blocks[4].source_meta == {"table_idx": 0, "row_idx": 1, "col_idx": 1, "para_idx": 1}

    # TableContainer preserves row_span, col_span, and block_ids
    tbl = parsed.tables[0]
    assert tbl.table_idx == 0
    assert tbl.rows == 2
    assert tbl.cols == 3
    by_pos = {(c["row_idx"], c["col_idx"]): c for c in tbl.cells}
    assert by_pos[(0, 0)]["row_span"] == 2
    assert by_pos[(0, 0)]["col_span"] == 1
    assert by_pos[(0, 0)]["block_ids"] == [parsed.blocks[1].block_id]
    assert by_pos[(0, 1)]["col_span"] == 2
    assert by_pos[(0, 1)]["row_span"] == 1
    assert by_pos[(1, 1)]["block_ids"] == [parsed.blocks[3].block_id, parsed.blocks[4].block_id]
    assert (1, 0) not in by_pos  # vMerge continuation absorbed into (0, 0)


def test_numbering_resolver_formats_lvl_restart_override_and_suppression() -> None:
    numbering_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:numbering xmlns:w="{W_NS}">
  <w:abstractNum w:abstractNumId="1">
    <w:lvl w:ilvl="0">
      <w:start w:val="1"/>
      <w:numFmt w:val="chineseCounting"/>
      <w:lvlText w:val="第%1章"/>
    </w:lvl>
    <w:lvl w:ilvl="1">
      <w:start w:val="1"/>
      <w:numFmt w:val="upperLetter"/>
      <w:lvlText w:val="%2)"/>
    </w:lvl>
    <w:lvl w:ilvl="2">
      <w:start w:val="1"/>
      <w:lvlRestart w:val="1"/>
      <w:numFmt w:val="lowerLetter"/>
      <w:lvlText w:val="(%3)"/>
    </w:lvl>
  </w:abstractNum>
  <w:abstractNum w:abstractNumId="2">
    <w:lvl w:ilvl="0">
      <w:start w:val="10"/>
      <w:numFmt w:val="chineseCountingThousand"/>
      <w:lvlText w:val="%1、"/>
    </w:lvl>
    <w:lvl w:ilvl="1">
      <w:start w:val="1"/>
      <w:lvlRestart w:val="0"/>
      <w:numFmt w:val="decimal"/>
      <w:lvlText w:val="条目%2"/>
    </w:lvl>
  </w:abstractNum>
  <w:abstractNum w:abstractNumId="3">
    <w:lvl w:ilvl="0">
      <w:start w:val="1"/>
      <w:numFmt w:val="bullet"/>
      <w:lvlText w:val=""/>
    </w:lvl>
  </w:abstractNum>
  <w:num w:numId="1">
    <w:abstractNumId w:val="1"/>
  </w:num>
  <w:num w:numId="2">
    <w:abstractNumId w:val="2"/>
  </w:num>
  <w:num w:numId="3">
    <w:abstractNumId w:val="2"/>
    <w:lvlOverride w:ilvl="0">
      <w:startOverride w:val="101"/>
    </w:lvlOverride>
  </w:num>
  <w:num w:numId="4">
    <w:abstractNumId w:val="1"/>
    <w:lvlOverride w:ilvl="0">
      <w:lvl w:ilvl="0">
        <w:start w:val="1"/>
        <w:numFmt w:val="chineseCountingThousand"/>
        <w:lvlText w:val="附录%1"/>
      </w:lvl>
    </w:lvlOverride>
  </w:num>
  <w:num w:numId="5">
    <w:abstractNumId w:val="3"/>
  </w:num>
</w:numbering>
""".encode("utf-8")

    styles_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="{W_NS}">
  <w:style w:type="paragraph" w:styleId="LoopA">
    <w:basedOn w:val="LoopB"/>
  </w:style>
  <w:style w:type="paragraph" w:styleId="LoopB">
    <w:basedOn w:val="LoopA"/>
  </w:style>
  <w:style w:type="paragraph" w:styleId="NumParent">
    <w:pPr><w:numPr><w:numId w:val="1"/><w:ilvl w:val="0"/></w:numPr></w:pPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="NumSuppressed">
    <w:basedOn w:val="NumParent"/>
    <w:pPr><w:numPr><w:numId w:val="0"/></w:numPr></w:pPr>
  </w:style>
</w:styles>
""".encode("utf-8")

    resolver = NumberingResolver(numbering_xml, styles_xml)

    def make_p(num_id: int | None = None, ilvl: int | None = None, style: str | None = None):
        parts = []
        if style is not None:
            parts.append(f'<w:pStyle w:val="{style}"/>')
        if num_id is not None or ilvl is not None:
            inner = ""
            if ilvl is not None:
                inner += f'<w:ilvl w:val="{ilvl}"/>'
            if num_id is not None:
                inner += f'<w:numId w:val="{num_id}"/>'
            parts.append(f"<w:numPr>{inner}</w:numPr>")
        xml = f'<w:p xmlns:w="{W_NS}"><w:pPr>{"".join(parts)}</w:pPr></w:p>'
        return etree.fromstring(xml.encode("utf-8"))

    # lvlRestart=1 on ilvl=2: does NOT reset when ilvl=1 increments, DOES reset when ilvl=0 increments
    assert resolver.resolve_prefix(make_p(1, 0)) == "第一章"
    assert resolver.resolve_prefix(make_p(1, 1)) == "A)"
    assert resolver.resolve_prefix(make_p(1, 2)) == "(a)"
    assert resolver.resolve_prefix(make_p(1, 1)) == "B)"
    assert resolver.resolve_prefix(make_p(1, 2)) == "(b)"  # NOT reset by level 1!
    assert resolver.resolve_prefix(make_p(1, 0)) == "第二章"
    assert resolver.resolve_prefix(make_p(1, 2)) == "(a)"  # Reset by level 0!

    # chineseCountingThousand & lvlRestart=0 (never resets) & startOverride across numIds
    assert resolver.resolve_prefix(make_p(2, 0)) == "十、"
    assert resolver.resolve_prefix(make_p(2, 1)) == "条目1"
    assert resolver.resolve_prefix(make_p(2, 0)) == "十一、"
    assert resolver.resolve_prefix(make_p(2, 1)) == "条目2"  # lvlRestart=0 never resets
    assert resolver.resolve_prefix(make_p(3, 0)) == "一百零一、"
    assert resolver.resolve_prefix(make_p(3, 0)) == "一百零二、"

    # lvlOverride with nested <w:lvl>
    assert resolver.resolve_prefix(make_p(4, 0)) == "附录三"

    # Bullet returns None
    assert resolver.resolve_prefix(make_p(5, 0)) is None

    # Style suppression (numId=0) & circular basedOn guard
    assert resolver.resolve_prefix(make_p(style="NumSuppressed")) is None
    assert resolver.resolve_prefix(make_p(num_id=0, style="NumParent")) is None
    assert resolver.resolve_prefix(make_p(style="LoopA")) is None


def test_docx_heading_detection_variants_and_sample_helper(tmp_path: Path) -> None:
    styles_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="{W_NS}">
  <w:style w:type="paragraph" w:styleId="ZhHeading2">
    <w:name w:val="标题 2"/>
  </w:style>
</w:styles>
"""
    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W_NS}">
  <w:body>
    <w:p><w:pPr><w:pStyle w:val="ZhHeading2"/></w:pPr><w:r><w:t>中文标题</w:t></w:r></w:p>
    <w:p><w:pPr><w:outlineLvl w:val="2"/></w:pPr><w:r><w:t>大纲三级</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="ZhHeading2"/><w:outlineLvl w:val="9"/></w:pPr><w:r><w:t>正文覆盖</w:t></w:r></w:p>
  </w:body>
</w:document>
"""
    doc_path = _write_raw_docx(tmp_path / "headings.docx", document_xml, styles_xml=styles_xml)
    parsed = parse_docx(doc_path)
    assert [(b.block_type, b.heading_level, b.text) for b in parsed.blocks] == [
        ("heading", 2, "中文标题"),
        ("heading", 3, "大纲三级"),
        ("paragraph", None, "正文覆盖"),
    ]

    sample = build_sample_docx(tmp_path / "sample.docx", ["第一段内容", "第二段内容"])
    parsed_sample = parse_docx(sample)
    assert [b.text for b in parsed_sample.blocks] == ["第一段内容", "第二段内容"]
    assert parsed_sample.char_count == len("第一段内容") + len("第二段内容")


def test_docx_table_2x2_merge_and_cell_tracked_changes(tmp_path: Path) -> None:
    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W_NS}">
  <w:body>
    <w:tbl>
      <w:tr>
        <w:tc>
          <w:tcPr><w:gridSpan w:val="2"/><w:vMerge w:val="restart"/></w:tcPr>
          <w:p>
            <w:r><w:t>指标</w:t></w:r>
            <w:del w:id="1"><w:r><w:delText>旧</w:delText></w:r></w:del>
            <w:ins w:id="2"><w:r><w:t>新</w:t></w:r></w:ins>
          </w:p>
        </w:tc>
        <w:tc><w:p><w:r><w:t>说明</w:t></w:r></w:p></w:tc>
      </w:tr>
      <w:tr>
        <w:tc><w:tcPr><w:vMerge/></w:tcPr><w:p/></w:tc>
        <w:tc><w:tcPr><w:vMerge/></w:tcPr><w:p/></w:tc>
        <w:tc><w:p><w:r><w:t>备注</w:t></w:r></w:p></w:tc>
      </w:tr>
    </w:tbl>
  </w:body>
</w:document>
"""
    doc_path = _write_raw_docx(tmp_path / "merge2x2.docx", document_xml)
    parsed = parse_docx(doc_path)
    assert parsed.has_tracked_changes is True
    assert any("修订" in w for w in parsed.warnings)
    assert parsed.blocks[0].text == "指标新"
    assert parsed.blocks[0].editable is False
    assert parsed.blocks[1].editable is True

    by_pos = {(c["row_idx"], c["col_idx"]): c for c in parsed.tables[0].cells}
    assert by_pos[(0, 0)]["row_span"] == 2
    assert by_pos[(0, 0)]["col_span"] == 2


def test_numbering_format_number_edge_cases() -> None:
    from app.documents.numbering import format_number

    assert format_number(1, "lowerLetter") == "a"
    assert format_number(26, "lowerLetter") == "z"
    assert format_number(27, "lowerLetter") == "aa"
    assert format_number(28, "upperLetter") == "BB"
    assert format_number(10, "chineseCounting") == "十"
    assert format_number(11, "chineseCounting") == "十一"
    assert format_number(20, "chineseCounting") == "二十"
    assert format_number(100, "chineseCountingThousand") == "一百"
    assert format_number(101, "chineseCountingThousand") == "一百零一"
    assert format_number(110, "chineseCountingThousand") == "一百一十"
    assert format_number(1000, "chineseCountingThousand") == "一千"
    assert format_number(1001, "chineseCountingThousand") == "一千零一"
    assert format_number(1010, "chineseCountingThousand") == "一千零一十"
    assert format_number(1023, "chineseCountingThousand") == "一千零二十三"
    assert format_number(10010, "chineseCountingThousand") == "一万零一十"


def test_docx_lvl_pstyle_binding_with_and_without_styles_num_id(tmp_path: Path) -> None:
    """Regression: <w:lvl><w:pStyle> must resolve ilvl even when styles.xml already sets numId without ilvl."""
    numbering_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:numbering xmlns:w="{W_NS}">
  <w:abstractNum w:abstractNumId="0">
    <w:lvl w:ilvl="0">
      <w:start w:val="1"/>
      <w:numFmt w:val="decimal"/>
      <w:pStyle w:val="Heading1"/>
      <w:lvlText w:val="%1"/>
    </w:lvl>
    <w:lvl w:ilvl="1">
      <w:start w:val="1"/>
      <w:numFmt w:val="decimal"/>
      <w:pStyle w:val="Heading2"/>
      <w:lvlText w:val="%1.%2"/>
    </w:lvl>
    <w:lvl w:ilvl="2">
      <w:start w:val="1"/>
      <w:numFmt w:val="decimal"/>
      <w:pStyle w:val="Heading3"/>
      <w:lvlText w:val="%1.%2.%3"/>
    </w:lvl>
  </w:abstractNum>
  <w:num w:numId="1">
    <w:abstractNumId w:val="0"/>
  </w:num>
</w:numbering>
"""
    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W_NS}">
  <w:body>
    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第一章</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>第一节</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading3"/></w:pPr><w:r><w:t>第一小节</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>第二节</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第二章</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>第一节</w:t></w:r></w:p>
  </w:body>
</w:document>
"""

    # Case 1a: styles.xml declares numId without ilvl (direct on Heading1/2, inherited on Heading3)
    styles_with_num_id = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="{W_NS}">
  <w:style w:type="paragraph" w:styleId="HeadingBase">
    <w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading1">
    <w:name w:val="heading 1"/>
    <w:pPr><w:numPr><w:numId w:val="1"/></w:numPr><w:outlineLvl w:val="0"/></w:pPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading2">
    <w:name w:val="heading 2"/>
    <w:pPr><w:numPr><w:numId w:val="1"/></w:numPr><w:outlineLvl w:val="1"/></w:pPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading3">
    <w:name w:val="heading 3"/>
    <w:basedOn w:val="HeadingBase"/>
    <w:pPr><w:outlineLvl w:val="2"/></w:pPr>
  </w:style>
</w:styles>
"""
    doc_with_num_id = _write_raw_docx(
        tmp_path / "pstyle_with_numid.docx",
        document_xml,
        styles_xml=styles_with_num_id,
        numbering_xml=numbering_xml,
    )
    parsed_with_num_id = parse_docx(doc_with_num_id)
    assert [b.auto_number_prefix for b in parsed_with_num_id.blocks] == [
        "1",
        "1.1",
        "1.1.1",
        "1.2",
        "2",
        "2.1",
    ]

    # Case 1b: Heading2 basedOn Heading1 (which sets ilvl=0) relies on <w:lvl><w:pStyle w:val="Heading2"/>
    styles_inherited_from_h1 = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="{W_NS}">
  <w:style w:type="paragraph" w:styleId="Heading1">
    <w:name w:val="heading 1"/>
    <w:pPr><w:numPr><w:numId w:val="1"/><w:ilvl w:val="0"/></w:numPr><w:outlineLvl w:val="0"/></w:pPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading2">
    <w:name w:val="heading 2"/>
    <w:basedOn w:val="Heading1"/>
    <w:pPr><w:outlineLvl w:val="1"/></w:pPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading3">
    <w:name w:val="heading 3"/>
    <w:basedOn w:val="Heading2"/>
    <w:pPr><w:outlineLvl w:val="2"/></w:pPr>
  </w:style>
</w:styles>
"""
    doc_inherited_h1 = _write_raw_docx(
        tmp_path / "pstyle_inherited_h1.docx",
        document_xml,
        styles_xml=styles_inherited_from_h1,
        numbering_xml=numbering_xml,
    )
    parsed_inherited_h1 = parse_docx(doc_inherited_h1)
    assert [b.auto_number_prefix for b in parsed_inherited_h1.blocks] == [
        "1",
        "1.1",
        "1.1.1",
        "1.2",
        "2",
        "2.1",
    ]

    # Case 2: styles.xml omits <w:numPr> entirely; numbering.xml <w:lvl><w:pStyle> supplies both numId and ilvl
    styles_without_num_id = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="{W_NS}">
  <w:style w:type="paragraph" w:styleId="Heading1">
    <w:name w:val="heading 1"/>
    <w:pPr><w:outlineLvl w:val="0"/></w:pPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading2">
    <w:name w:val="heading 2"/>
    <w:pPr><w:outlineLvl w:val="1"/></w:pPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading3">
    <w:name w:val="heading 3"/>
    <w:pPr><w:outlineLvl w:val="2"/></w:pPr>
  </w:style>
</w:styles>
"""
    doc_without_num_id = _write_raw_docx(
        tmp_path / "pstyle_without_numid.docx",
        document_xml,
        styles_xml=styles_without_num_id,
        numbering_xml=numbering_xml,
    )
    parsed_without_num_id = parse_docx(doc_without_num_id)
    assert [b.auto_number_prefix for b in parsed_without_num_id.blocks] == [
        "1",
        "1.1",
        "1.1.1",
        "1.2",
        "2",
        "2.1",
    ]


def test_docx_parser_thread_safe_concurrent_parsing(tmp_path: Path) -> None:
    """Regression: XMLParser must be instantiated per parse call, not shared as a module singleton."""
    from concurrent.futures import ThreadPoolExecutor

    from app.documents import docx_parser, numbering

    for mod in (docx_parser, numbering):
        assert not any(
            isinstance(val, etree.XMLParser) for val in vars(mod).values()
        ), f"{mod.__name__} must not hold a shared module-level lxml.etree.XMLParser singleton"

    doc_path = build_auto_numbered_docx(tmp_path / "concurrent.docx")

    def _parse_once(_: int) -> list[str | None]:
        parsed = parse_docx(doc_path)
        return [b.auto_number_prefix for b in parsed.blocks if b.block_type == "heading"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_parse_once, range(24)))

    assert all(r == ["1", "1.1", "1.2", "2", "2.1"] for r in results)


def test_parse_docx_rejects_malformed_and_corrupted_archives(tmp_path: Path) -> None:
    import pytest

    from app.documents import UnsupportedFormatError

    # 1. Binary legacy .doc renamed to .docx (OLE2 magic header, not a ZIP)
    fake_docx = tmp_path / "renamed_legacy.docx"
    fake_docx.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1legacy-word-binary")
    with pytest.raises(UnsupportedFormatError, match=r"\.docx"):
        parse_docx(fake_docx)

    # 2. Truncated/corrupted ZIP file
    truncated_docx = tmp_path / "truncated.docx"
    valid_docx = build_auto_numbered_docx(tmp_path / "valid_src.docx")
    truncated_docx.write_bytes(valid_docx.read_bytes()[:64])
    with pytest.raises(UnsupportedFormatError, match=r"\.docx"):
        parse_docx(truncated_docx)

    # 3. Valid ZIP archive missing word/document.xml (previously raised KeyError -> HTTP 404)
    missing_doc_xml = tmp_path / "missing_doc.docx"
    with zipfile.ZipFile(missing_doc_xml, "w") as zf:
        zf.writestr("readme.txt", "not a word document")
    with pytest.raises(UnsupportedFormatError, match=r"\.docx"):
        parse_docx(missing_doc_xml)

    # 4. Malformed XML inside word/document.xml
    bad_xml_docx = _write_raw_docx(tmp_path / "bad_xml.docx", "<w:document><unclosed")
    with pytest.raises(UnsupportedFormatError, match=r"\.docx"):
        parse_docx(bad_xml_docx)

    # 5. Malformed XML inside word/styles.xml
    bad_styles_docx = _write_raw_docx(
        tmp_path / "bad_styles.docx",
        f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{W_NS}"><w:body/></w:document>',
        styles_xml="<w:styles><broken",
    )
    with pytest.raises(UnsupportedFormatError, match=r"\.docx"):
        parse_docx(bad_styles_docx)
