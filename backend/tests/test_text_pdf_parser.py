from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

from app.documents import (
    NumberingResolver,
    UnsupportedFormatError,
    parse_document,
    parse_docx,
    parse_markdown,
    parse_pdf,
    parse_text,
)


def build_pdf(path: Path, pages: list[str]) -> Path:
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        if text:
            page.insert_text((72, 72), text, fontname="china-s", fontsize=12)
    doc.save(str(path))
    doc.close()
    return path


def test_markdown_text_pdf_scanned_warning_and_legacy_rejection(tmp_path: Path) -> None:
    md = tmp_path / "r.md"
    md.write_text("# 1 概述\n\n正文段落。\n", encoding="utf-8")
    p_md = parse_document(md)
    assert p_md.file_format == "md"
    assert p_md.blocks[0].block_type == "heading" and p_md.blocks[0].heading_level == 1
    assert p_md.blocks[0].text == "1 概述"
    assert p_md.blocks[0].editable is True
    assert p_md.blocks[1].text == "正文段落。"
    assert p_md.char_count == len("1 概述") + len("正文段落。")

    pdf_text = build_pdf(tmp_path / "text.pdf", ["第一页正文内容完整，用于测试文本层抽取效果。"])
    p_pdf = parse_document(pdf_text)
    assert p_pdf.file_format == "pdf"
    assert p_pdf.blocks[0].block_type == "pdf_page_block" and p_pdf.blocks[0].editable is False
    assert p_pdf.blocks[0].page_number == 1
    assert "第一页正文内容完整" in p_pdf.blocks[0].text
    assert not p_pdf.warnings

    pdf_blank = build_pdf(tmp_path / "scan.pdf", [""])
    p_scan = parse_document(pdf_blank)
    assert any("扫描" in w or "OCR" in w for w in p_scan.warnings)

    wps = tmp_path / "old.wps"
    wps.write_bytes(b"legacy")
    with pytest.raises(UnsupportedFormatError, match=r"\.docx"):
        parse_document(wps)


def test_markdown_fenced_code_and_headings(tmp_path: Path) -> None:
    md = tmp_path / "tech.md"
    md.write_text(
        "# 系统设计\n\n"
        "## 2.1 接口说明\n\n"
        "```python\n"
        "# 这不是标题\n"
        "print('hello')\n"
        "```\n\n"
        "总结段落第一行\n总结段落第二行\n",
        encoding="utf-8",
    )
    parsed = parse_markdown(md)
    assert [(b.block_type, b.heading_level) for b in parsed.blocks] == [
        ("heading", 1),
        ("heading", 2),
        ("paragraph", None),
        ("paragraph", None),
    ]
    assert "# 这不是标题" in parsed.blocks[2].text
    assert parsed.blocks[3].text == "总结段落第一行\n总结段落第二行"
    assert all(b.original_text == b.text and b.editable for b in parsed.blocks)


def test_plain_text_splitting_and_bom(tmp_path: Path) -> None:
    txt_blank = tmp_path / "blank_sep.txt"
    txt_blank.write_text("\ufeff第一段。\n\n第二段第一行\n第二段第二行\n", encoding="utf-8")
    p1 = parse_text(txt_blank)
    assert p1.file_format == "txt"
    assert [b.text for b in p1.blocks] == ["第一段。", "第二段第一行\n第二段第二行"]
    assert all(b.editable and b.original_text == b.text for b in p1.blocks)

    txt_lines = tmp_path / "line_sep.txt"
    txt_lines.write_text("行一段落\n行二段落\n", encoding="utf-8")
    p2 = parse_document(txt_lines)
    assert [b.text for b in p2.blocks] == ["行一段落", "行二段落"]


def test_pdf_multipage_and_sparse_warning(tmp_path: Path) -> None:
    pdf_multi = build_pdf(
        tmp_path / "multi.pdf",
        [
            "第一页包含足够长的中文技术报告内容用于正常测试抽取。",
            "第二页同样包含足够长的中文技术报告内容用于多页校验。",
        ],
    )
    p_multi = parse_pdf(pdf_multi)
    assert len(p_multi.blocks) == 2
    assert [b.page_number for b in p_multi.blocks] == [1, 2]
    assert all(b.editable is False and b.original_text == b.text for b in p_multi.blocks)
    assert not p_multi.warnings

    pdf_sparse = build_pdf(tmp_path / "sparse.pdf", ["第1页", "第2页"])
    p_sparse = parse_pdf(pdf_sparse)
    assert any("扫描" in w or "OCR" in w for w in p_sparse.warnings)


def test_legacy_doc_and_unknown_format_rejection(tmp_path: Path) -> None:
    doc_file = tmp_path / "legacy.doc"
    doc_file.write_bytes(b"binary-doc")
    with pytest.raises(UnsupportedFormatError, match=r"\.docx"):
        parse_document(doc_file)

    other_file = tmp_path / "archive.zip"
    other_file.write_bytes(b"PK")
    with pytest.raises(UnsupportedFormatError):
        parse_document(other_file)


def test_documents_package_exports() -> None:
    assert callable(NumberingResolver)
    assert callable(parse_docx)
    assert callable(parse_markdown)
    assert callable(parse_text)
    assert callable(parse_pdf)
    assert callable(parse_document)
    assert issubclass(UnsupportedFormatError, ValueError)


def test_parse_pdf_rejects_corrupted_empty_and_encrypted_files(tmp_path: Path) -> None:
    # 1. Corrupted / non-PDF payload with .pdf extension
    corrupt_pdf = tmp_path / "corrupt.pdf"
    corrupt_pdf.write_bytes(b"not a valid pdf payload at all")
    with pytest.raises(UnsupportedFormatError, match=r"PDF"):
        parse_pdf(corrupt_pdf)

    # 2. Empty 0-byte .pdf file
    empty_pdf = tmp_path / "empty.pdf"
    empty_pdf.write_bytes(b"")
    with pytest.raises(UnsupportedFormatError, match=r"PDF"):
        parse_pdf(empty_pdf)

    # 3. Password-protected / encrypted .pdf file
    encrypted_pdf = tmp_path / "encrypted.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Protected engineering content")
    doc.save(
        str(encrypted_pdf),
        encryption=pymupdf.PDF_ENCRYPT_AES_256,
        user_pw="user123",
        owner_pw="owner456",
    )
    doc.close()
    with pytest.raises(UnsupportedFormatError, match=r"密码|加密"):
        parse_pdf(encrypted_pdf)

    # 4. Nonexistent path still raises FileNotFoundError (not misclassified as UnsupportedFormatError)
    with pytest.raises(FileNotFoundError):
        parse_pdf(tmp_path / "does_not_exist.pdf")
