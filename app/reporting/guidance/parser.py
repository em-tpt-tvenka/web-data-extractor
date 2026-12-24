"""Turn an uploaded PDF/DOCX/text file into heading-tagged text blocks.

No chart/image content is extracted -- only text a report spec can be drafted
from. Each block keeps its heading path (e.g. "Methodology > Limitations") so
the chunker and spec extractor can reason about document structure.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Block:
    heading_path: str
    text: str


SUPPORTED_EXTENSIONS = (".pdf", ".docx", ".txt", ".md")


def _split_paragraphs(text: str) -> list[str]:
    return [p.strip() for p in text.split("\n\n") if p.strip()]


def _parse_pdf(path: str) -> list[Block]:
    from pypdf import PdfReader  # noqa: PLC0415

    reader = PdfReader(path)
    blocks: list[Block] = []
    for i, page in enumerate(reader.pages, start=1):
        for para in _split_paragraphs(page.extract_text() or ""):
            blocks.append(Block(f"Page {i}", para))
    return blocks


def _heading_level(style_name: str) -> int:
    digits = "".join(c for c in style_name if c.isdigit())
    return int(digits) if digits else 1


def _parse_docx(path: str) -> list[Block]:
    import docx  # noqa: PLC0415

    doc = docx.Document(path)
    blocks: list[Block] = []
    heading_stack: list[str] = []
    for para in doc.paragraphs:
        text = para.text.strip()
        if not text:
            continue
        style = para.style.name if para.style else ""
        if style and style.startswith("Heading"):
            level = _heading_level(style)
            heading_stack = heading_stack[: level - 1] + [text]
            continue
        blocks.append(Block(" > ".join(heading_stack) or "Document", text))
    for table in doc.tables:
        rows = [[cell.text.strip() for cell in row.cells] for row in table.rows]
        text = "\n".join(" | ".join(row) for row in rows if any(row))
        if text:
            blocks.append(Block(" > ".join(heading_stack) or "Table", text))
    return blocks


def _parse_text(path: str) -> list[Block]:
    text = Path(path).read_text(encoding="utf-8", errors="ignore")
    blocks: list[Block] = []
    heading_stack: list[str] = []
    for para in _split_paragraphs(text):
        lines = para.splitlines()
        first = lines[0].strip()
        if first.startswith("#"):
            level = len(first) - len(first.lstrip("#"))
            heading_stack = heading_stack[: level - 1] + [first.lstrip("#").strip()]
            rest = "\n".join(lines[1:]).strip()
            if rest:
                blocks.append(Block(" > ".join(heading_stack), rest))
            continue
        blocks.append(Block(" > ".join(heading_stack) or "Document", para))
    return blocks


def parse_document(path: str, filename: str) -> list[Block]:
    suffix = Path(filename).suffix.lower()
    if suffix == ".pdf":
        return _parse_pdf(path)
    if suffix == ".docx":
        return _parse_docx(path)
    if suffix in (".txt", ".md"):
        return _parse_text(path)
    raise ValueError(f"unsupported file type '{suffix}'; allowed: {SUPPORTED_EXTENSIONS}")
