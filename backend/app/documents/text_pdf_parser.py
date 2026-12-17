from __future__ import annotations

import re
from pathlib import Path

import pymupdf

from app.documents.docx_parser import parse_docx
from app.documents.errors import UnsupportedFormatError
from app.models.schemas import DocumentBlock, ParsedDocument

_ATX_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)(?:\s+#+\s*)?$")
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_BLANK_LINE_SEP_RE = re.compile(r"\n[ \t]*\n")
_WHITESPACE_RE = re.compile(r"\s+")

_SCANNED_PDF_MIN_AVG_CHARS = 15
_SCANNED_PDF_WARNING = (
    "检测到该 PDF 文本层字符极少（平均每页不足 15 字），疑似扫描件或图片型 PDF；"
    "当前版本不支持 OCR 识别，建议转换为含文本层的 PDF 或 .docx 后重新上传。"
)


def _read_text_file(file_path: Path) -> str:
    raw = Path(file_path).read_bytes()
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def parse_markdown(file_path: Path) -> ParsedDocument:
    content = _read_text_file(Path(file_path))
    lines = content.split("\n")

    blocks: list[DocumentBlock] = []
    para_lines: list[str] = []
    para_start_line: int | None = None
    in_fence = False
    fence_char = ""
    fence_len = 0

    def flush_paragraph(end_line: int) -> None:
        nonlocal para_lines, para_start_line
        if not para_lines:
            return
        text = "\n".join(para_lines)
        if text.strip():
            order_index = len(blocks)
            blocks.append(
                DocumentBlock(
                    block_id=f"b{order_index}",
                    block_type="paragraph",
                    order_index=order_index,
                    original_text=text,
                    text=text,
                    editable=True,
                    source_meta={
                        "line_start": para_start_line or end_line,
                        "line_end": end_line,
                    },
                )
            )
        para_lines = []
        para_start_line = None

    for line_no, line in enumerate(lines, start=1):
        fence_match = _FENCE_RE.match(line)
        if in_fence:
            para_lines.append(line)
            if (
                fence_match
                and fence_match.group(1)[0] == fence_char
                and len(fence_match.group(1)) >= fence_len
                and line[fence_match.end() :].strip() == ""
            ):
                in_fence = False
                flush_paragraph(line_no)
            continue

        if fence_match:
            flush_paragraph(line_no - 1)
            in_fence = True
            fence_char = fence_match.group(1)[0]
            fence_len = len(fence_match.group(1))
            para_start_line = line_no
            para_lines = [line]
            continue

        if not line.strip():
            flush_paragraph(line_no - 1)
            continue

        heading_match = _ATX_HEADING_RE.match(line)
        if heading_match:
            flush_paragraph(line_no - 1)
            level = len(heading_match.group(1))
            heading_text = heading_match.group(2).strip()
            if heading_text:
                order_index = len(blocks)
                blocks.append(
                    DocumentBlock(
                        block_id=f"b{order_index}",
                        block_type="heading",
                        order_index=order_index,
                        heading_level=level,
                        original_text=heading_text,
                        text=heading_text,
                        editable=True,
                        source_meta={"line_start": line_no, "line_end": line_no},
                    )
                )
            continue

        if para_start_line is None:
            para_start_line = line_no
        para_lines.append(line)

    flush_paragraph(len(lines))

    return ParsedDocument(
        file_format="md",
        blocks=blocks,
        tables=[],
        has_tracked_changes=False,
        warnings=[],
        char_count=sum(len(b.text) for b in blocks),
    )


def parse_text(file_path: Path) -> ParsedDocument:
    content = _read_text_file(Path(file_path))
    if _BLANK_LINE_SEP_RE.search(content):
        raw_chunks = _BLANK_LINE_SEP_RE.split(content)
    else:
        raw_chunks = content.split("\n")

    blocks: list[DocumentBlock] = []
    for chunk in raw_chunks:
        text = chunk.strip()
        if not text:
            continue
        order_index = len(blocks)
        blocks.append(
            DocumentBlock(
                block_id=f"b{order_index}",
                block_type="paragraph",
                order_index=order_index,
                original_text=text,
                text=text,
                editable=True,
                source_meta={"para_idx": order_index},
            )
        )

    return ParsedDocument(
        file_format="txt",
        blocks=blocks,
        tables=[],
        has_tracked_changes=False,
        warnings=[],
        char_count=sum(len(b.text) for b in blocks),
    )


def parse_pdf(file_path: Path) -> ParsedDocument:
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(str(path))
    blocks: list[DocumentBlock] = []
    total_non_ws_chars = 0

    try:
        with pymupdf.open(str(path)) as doc:
            if doc.needs_pass:
                raise UnsupportedFormatError(
                    "该 PDF 文件受密码保护/已加密，暂不支持直接解析；请先解除密码保护后再上传。"
                )
            page_count = len(doc)
            for idx, page in enumerate(doc):
                page_num = idx + 1
                raw_text = page.get_text("text")
                page_text = raw_text.replace("\r\n", "\n").replace("\r", "\n").strip()
                total_non_ws_chars += len(_WHITESPACE_RE.sub("", page_text))
                if not page_text:
                    continue
                order_index = len(blocks)
                blocks.append(
                    DocumentBlock(
                        block_id=f"b{order_index}",
                        block_type="pdf_page_block",
                        order_index=order_index,
                        original_text=page_text,
                        text=page_text,
                        editable=False,
                        page_number=page_num,
                        source_meta={"page_number": page_num},
                    )
                )
    except UnsupportedFormatError:
        raise
    except (pymupdf.FileDataError, RuntimeError) as exc:
        raise UnsupportedFormatError(
            "无法解析该 PDF 文件：文件可能已损坏、为空或格式无效，请检查文件或重新导出标准 PDF 后再上传。"
        ) from exc

    warnings: list[str] = []
    avg_chars = (total_non_ws_chars / page_count) if page_count > 0 else 0.0
    if page_count == 0 or avg_chars < _SCANNED_PDF_MIN_AVG_CHARS:
        warnings.append(_SCANNED_PDF_WARNING)

    return ParsedDocument(
        file_format="pdf",
        blocks=blocks,
        tables=[],
        has_tracked_changes=False,
        warnings=warnings,
        char_count=sum(len(b.text) for b in blocks),
    )


def parse_document(file_path: Path) -> ParsedDocument:
    path = Path(file_path)
    suffix = path.suffix.lower()
    if suffix == ".docx":
        return parse_docx(path)
    if suffix in (".md", ".markdown"):
        return parse_markdown(path)
    if suffix == ".txt":
        return parse_text(path)
    if suffix == ".pdf":
        return parse_pdf(path)
    if suffix in (".doc", ".wps"):
        raise UnsupportedFormatError(
            f"暂不支持旧版二进制 {suffix} 格式，请先在 Word 或 WPS 中另存为 .docx 格式后再导入。"
        )
    raise UnsupportedFormatError(
        f"不支持的文件格式 {suffix or '(无扩展名)'}，当前仅支持 .docx、.md、.txt、.pdf。"
    )
