from __future__ import annotations

import hashlib
import html
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal


CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
PAGE_NUMBER_RE = re.compile(
    r"^\s*(?:[-–—~]*\s*\d+\s*[-–—~]*|page\s+\d+(?:\s*(?:of|/)\s*\d+)?|第\s*\d+\s*页(?:\s*[/共]\s*\d+\s*页?)?)\s*$",
    re.IGNORECASE,
)
WATERMARK_RE = re.compile(
    r"^\s*(?:confidential|internal\s+use\s+only|draft|watermark|机密|绝密|内部资料|严禁外传|仅供内部参考)\s*$",
    re.IGNORECASE,
)
MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$")
PDF_HEADING_RE = re.compile(
    r"^(?:第[一二三四五六七八九十百0-9]+[章节条款]\s*.+|(?:\d+\.)+\d*\s+\S+|[一二三四五六七八九十]+、\s*\S+)$"
)
DOCX_HEADING_STYLE_RE = re.compile(r"^(?:heading|标题)\s*([1-6])$", re.IGNORECASE)
HTML_TAG_RE = re.compile(r"<[^>]+>")


@dataclass
class ParsedBlock:
    kind: Literal["heading", "paragraph", "table", "code"]
    text: str
    section_path: str
    heading_level: int = 0
    page: int | None = None
    line_start: int = 1
    line_end: int = 1
    char_start: int = 0
    char_end: int = 0
    table_header: list[str] | None = None


@dataclass
class ParsedDocument:
    title: str
    source: str
    normalized_text: str
    content_hash: str
    total_lines: int
    blocks: list[ParsedBlock] = field(default_factory=list)


def compute_sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def compute_sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _clean_line(line: str) -> str:
    cleaned = CONTROL_CHAR_RE.sub("", line).replace("\u00a0", " ")
    return cleaned.rstrip()


def _update_heading_stack(stack: list[tuple[int, str]], level: int, title: str) -> str:
    title = title.strip()
    while stack and stack[-1][0] >= level:
        stack.pop()
    stack.append((level, title))
    return " > ".join(item[1] for item in stack)


def _format_markdown_table(rows: list[list[str]]) -> tuple[str, list[str]]:
    if not rows:
        return "", []
    max_cols = max(len(r) for r in rows)
    normalized_rows: list[list[str]] = []
    for row in rows:
        padded = [
            re.sub(r"\s+", " ", cell.replace("|", "\\|")).strip() for cell in row
        ]
        if len(padded) < max_cols:
            padded.extend([""] * (max_cols - len(padded)))
        normalized_rows.append(padded)

    header = normalized_rows[0]
    header_line = "| " + " | ".join(header) + " |"
    sep_line = "| " + " | ".join("---" for _ in range(max_cols)) + " |"
    body_lines = [
        "| " + " | ".join(row) + " |" for row in normalized_rows[1:]
    ]
    all_lines = [header_line, sep_line, *body_lines]
    return "\n".join(all_lines), [header_line, sep_line]


def _extract_heading_level_from_style(style_name: str | None) -> int:
    if not style_name:
        return 0
    match = DOCX_HEADING_STYLE_RE.match(style_name.strip())
    if match:
        return int(match.group(1))
    if style_name.strip().lower() == "title":
        return 1
    return 0


def parse_markdown_text(text: str, title: str, source: str) -> ParsedDocument:
    """Parse Markdown preserving H1-H6 breadcrumbs, code fences, and structured tables."""
    normalized = CONTROL_CHAR_RE.sub("", text).replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")

    # Compute character start offset per 1-based line number
    line_offsets: list[int] = []
    offset = 0
    for ln in lines:
        line_offsets.append(offset)
        offset += len(ln) + 1

    blocks: list[ParsedBlock] = []
    heading_stack: list[tuple[int, str]] = []
    doc_title = title
    i = 0
    n = len(lines)

    while i < n:
        raw_line = lines[i]
        stripped = raw_line.strip()
        if not stripped:
            i += 1
            continue

        # Code fence block
        if stripped.startswith("```"):
            fence = stripped[:3]
            start_idx = i
            i += 1
            while i < n and not lines[i].strip().startswith(fence):
                i += 1
            end_idx = min(i, n - 1)
            block_text = "\n".join(lines[start_idx : end_idx + 1])
            section_path = " > ".join(h[1] for h in heading_stack) or doc_title
            blocks.append(
                ParsedBlock(
                    kind="code",
                    text=block_text,
                    section_path=section_path,
                    line_start=start_idx + 1,
                    line_end=end_idx + 1,
                    char_start=line_offsets[start_idx],
                    char_end=line_offsets[end_idx] + len(lines[end_idx]),
                )
            )
            i += 1
            continue

        # Markdown heading
        h_match = MD_HEADING_RE.match(stripped)
        if h_match:
            level = len(h_match.group(1))
            h_text = h_match.group(2).strip()
            if level == 1 and doc_title == title:
                doc_title = h_text
            section_path = _update_heading_stack(heading_stack, level, h_text)
            blocks.append(
                ParsedBlock(
                    kind="heading",
                    text=raw_line.strip(),
                    section_path=section_path,
                    heading_level=level,
                    line_start=i + 1,
                    line_end=i + 1,
                    char_start=line_offsets[i],
                    char_end=line_offsets[i] + len(raw_line),
                )
            )
            i += 1
            continue

        # Markdown pipe table: current line contains '|' and next line is separator
        if (
            "|" in stripped
            and i + 1 < n
            and TABLE_SEP_RE.match(lines[i + 1].strip())
        ):
            start_idx = i
            header_lines = [lines[i].strip(), lines[i + 1].strip()]
            i += 2
            while i < n and lines[i].strip() and "|" in lines[i]:
                i += 1
            end_idx = i - 1
            table_text = "\n".join(lines[start_idx : end_idx + 1])
            section_path = " > ".join(h[1] for h in heading_stack) or doc_title
            blocks.append(
                ParsedBlock(
                    kind="table",
                    text=table_text,
                    section_path=section_path,
                    line_start=start_idx + 1,
                    line_end=end_idx + 1,
                    char_start=line_offsets[start_idx],
                    char_end=line_offsets[end_idx] + len(lines[end_idx]),
                    table_header=header_lines,
                )
            )
            continue

        # Regular paragraph / bullet list block
        start_idx = i
        para_lines = [raw_line.rstrip()]
        i += 1
        while i < n:
            nxt = lines[i]
            nxt_s = nxt.strip()
            if not nxt_s:
                break
            if (
                nxt_s.startswith("```")
                or MD_HEADING_RE.match(nxt_s)
                or ("|" in nxt_s and i + 1 < n and TABLE_SEP_RE.match(lines[i + 1].strip()))
            ):
                break
            para_lines.append(nxt.rstrip())
            i += 1
        end_idx = i - 1
        section_path = " > ".join(h[1] for h in heading_stack) or doc_title
        blocks.append(
            ParsedBlock(
                kind="paragraph",
                text="\n".join(para_lines),
                section_path=section_path,
                line_start=start_idx + 1,
                line_end=end_idx + 1,
                char_start=line_offsets[start_idx],
                char_end=line_offsets[end_idx] + len(lines[end_idx]),
            )
        )

    return ParsedDocument(
        title=doc_title,
        source=source,
        normalized_text=normalized,
        content_hash=compute_sha256_text(normalized),
        total_lines=len(lines),
        blocks=blocks,
    )


def parse_docx_file(path: Path, title: str | None = None) -> ParsedDocument:
    """
    Parse Word .docx by iterating document.element.body children in EXACT document order.

    Preserves Heading 1..6 hierarchy and renders inline tables as Markdown tables directly
    under their enclosing section_path so table semantics never detach from headings.
    """
    from docx import Document as DocxDocument
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = DocxDocument(str(path))
    doc_title = title or path.stem
    heading_stack: list[tuple[int, str]] = []
    blocks: list[ParsedBlock] = []
    assembled_lines: list[str] = []
    char_cursor = 0

    def _append_block(
        kind: Literal["heading", "paragraph", "table", "code"],
        block_text: str,
        section_path: str,
        heading_level: int = 0,
        table_header: list[str] | None = None,
    ) -> None:
        nonlocal char_cursor
        block_lines = block_text.split("\n")
        line_start = len(assembled_lines) + 1
        char_start = char_cursor
        assembled_lines.extend(block_lines)
        line_end = len(assembled_lines)
        char_end = char_start + len(block_text)
        assembled_lines.append("")  # blank separator line in normalized markdown view
        char_cursor = char_end + 2
        blocks.append(
            ParsedBlock(
                kind=kind,
                text=block_text,
                section_path=section_path,
                heading_level=heading_level,
                page=None,
                line_start=line_start,
                line_end=line_end,
                char_start=char_start,
                char_end=char_end,
                table_header=table_header,
            )
        )

    for child in doc.element.body.iterchildren():
        if isinstance(child, CT_P):
            para = Paragraph(child, doc)
            text = _clean_line(para.text).strip()
            if not text:
                continue
            style_name = para.style.name if para.style is not None else ""
            level = _extract_heading_level_from_style(style_name)
            if level > 0:
                if level == 1 and (title is None and doc_title == path.stem):
                    doc_title = text
                section_path = _update_heading_stack(heading_stack, level, text)
                md_heading = f"{'#' * level} {text}"
                _append_block("heading", md_heading, section_path, heading_level=level)
            else:
                section_path = " > ".join(h[1] for h in heading_stack) or doc_title
                _append_block("paragraph", text, section_path)

        elif isinstance(child, CT_Tbl):
            table = Table(child, doc)
            rows: list[list[str]] = []
            for row in table.rows:
                cells = [_clean_line(cell.text).strip() for cell in row.cells]
                if any(cells):
                    rows.append(cells)
            if not rows:
                continue
            md_table, header_lines = _format_markdown_table(rows)
            section_path = " > ".join(h[1] for h in heading_stack) or doc_title
            _append_block("table", md_table, section_path, table_header=header_lines)

    normalized_text = "\n".join(assembled_lines).strip()
    raw_hash = compute_sha256_bytes(path.read_bytes())
    return ParsedDocument(
        title=doc_title,
        source=str(path),
        normalized_text=normalized_text,
        content_hash=raw_hash,
        total_lines=len(normalized_text.split("\n")) if normalized_text else 0,
        blocks=blocks,
    )


def parse_pdf_file(path: Path, title: str | None = None) -> ParsedDocument:
    """
    Parse PDF using pypdf with multi-page header/footer noise removal,
    watermark/page-number cleaning, section tracking, and table-line preservation.
    """
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    raw_pages: list[list[str]] = []
    for page in reader.pages:
        extracted = page.extract_text() or ""
        page_lines = [
            _clean_line(ln).strip()
            for ln in extracted.replace("\r\n", "\n").split("\n")
        ]
        page_lines = [ln for ln in page_lines if ln]
        raw_pages.append(page_lines)

    # Detect repeated headers/footers across >= 50% of pages when document has >= 3 pages
    repeated_noise: set[str] = set()
    if len(raw_pages) >= 3:
        edge_counter: Counter[str] = Counter()
        for p_lines in raw_pages:
            edges = set(p_lines[:2] + p_lines[-2:])
            for edge in edges:
                if len(edge) <= 80:
                    edge_counter[edge] += 1
        threshold = max(2, int(len(raw_pages) * 0.5))
        repeated_noise = {
            line for line, cnt in edge_counter.items() if cnt >= threshold
        }

    doc_title = title or path.stem
    heading_stack: list[tuple[int, str]] = []
    blocks: list[ParsedBlock] = []
    assembled_lines: list[str] = []
    char_cursor = 0

    for page_idx, p_lines in enumerate(raw_pages, start=1):
        cleaned_page_lines: list[str] = []
        for ln in p_lines:
            if ln in repeated_noise:
                continue
            if PAGE_NUMBER_RE.match(ln) or WATERMARK_RE.match(ln):
                continue
            cleaned_page_lines.append(ln)

        if not cleaned_page_lines:
            continue

        # Group lines into heading / table-like / paragraph blocks on this page
        i = 0
        while i < len(cleaned_page_lines):
            ln = cleaned_page_lines[i]
            # Heading heuristic
            if len(ln) <= 60 and PDF_HEADING_RE.match(ln):
                level = 1 if ln.startswith("第") or re.match(r"^[一二三四五六七八九十]+、", ln) else 2
                section_path = _update_heading_stack(heading_stack, level, ln)
                line_start = len(assembled_lines) + 1
                char_start = char_cursor
                assembled_lines.append(ln)
                char_cursor += len(ln) + 1
                blocks.append(
                    ParsedBlock(
                        kind="heading",
                        text=ln,
                        section_path=section_path,
                        heading_level=level,
                        page=page_idx,
                        line_start=line_start,
                        line_end=line_start,
                        char_start=char_start,
                        char_end=char_start + len(ln),
                    )
                )
                i += 1
                continue

            # Pipe or multi-column whitespace-aligned table preservation
            if "|" in ln or re.search(r"\S\s{3,}\S", ln):
                tbl_lines = [ln]
                i += 1
                while i < len(cleaned_page_lines) and (
                    "|" in cleaned_page_lines[i]
                    or re.search(r"\S\s{3,}\S", cleaned_page_lines[i])
                ):
                    tbl_lines.append(cleaned_page_lines[i])
                    i += 1
                # Convert multi-space rows into Markdown table if >= 2 lines
                if len(tbl_lines) >= 2 and "|" not in tbl_lines[0]:
                    rows = [re.split(r"\s{3,}", r.strip()) for r in tbl_lines]
                    block_text, header_lines = _format_markdown_table(rows)
                    kind: Literal["table", "paragraph"] = "table"
                else:
                    block_text = "\n".join(tbl_lines)
                    header_lines = (
                        tbl_lines[:2]
                        if len(tbl_lines) >= 2 and TABLE_SEP_RE.match(tbl_lines[1])
                        else None
                    )
                    kind = "table" if header_lines else "paragraph"
                section_path = " > ".join(h[1] for h in heading_stack) or doc_title
                line_start = len(assembled_lines) + 1
                char_start = char_cursor
                b_lines = block_text.split("\n")
                assembled_lines.extend(b_lines)
                line_end = len(assembled_lines)
                char_end = char_start + len(block_text)
                char_cursor = char_end + 1
                blocks.append(
                    ParsedBlock(
                        kind=kind,
                        text=block_text,
                        section_path=section_path,
                        page=page_idx,
                        line_start=line_start,
                        line_end=line_end,
                        char_start=char_start,
                        char_end=char_end,
                        table_header=header_lines,
                    )
                )
                continue

            # Regular paragraph lines on this page
            para_lines = [ln]
            i += 1
            while i < len(cleaned_page_lines):
                nxt = cleaned_page_lines[i]
                if (len(nxt) <= 60 and PDF_HEADING_RE.match(nxt)) or "|" in nxt:
                    break
                para_lines.append(nxt)
                i += 1
                if len("\n".join(para_lines)) >= 360:
                    break
            block_text = "\n".join(para_lines)
            section_path = " > ".join(h[1] for h in heading_stack) or doc_title
            line_start = len(assembled_lines) + 1
            char_start = char_cursor
            assembled_lines.extend(para_lines)
            line_end = len(assembled_lines)
            char_end = char_start + len(block_text)
            char_cursor = char_end + 1
            blocks.append(
                ParsedBlock(
                    kind="paragraph",
                    text=block_text,
                    section_path=section_path,
                    page=page_idx,
                    line_start=line_start,
                    line_end=line_end,
                    char_start=char_start,
                    char_end=char_end,
                )
            )

    normalized_text = "\n".join(assembled_lines)
    raw_hash = compute_sha256_bytes(path.read_bytes())
    return ParsedDocument(
        title=doc_title,
        source=str(path),
        normalized_text=normalized_text,
        content_hash=raw_hash,
        total_lines=len(assembled_lines),
        blocks=blocks,
    )


def parse_document(
    *,
    source_path: str | Path | None = None,
    content: str | None = None,
    file_name: str = "document.md",
    title: str | None = None,
) -> ParsedDocument:
    """Unified structured parser supporting PDF, Word .docx, Markdown, HTML, JSON, and plain text."""
    if source_path is not None:
        path = Path(source_path)
        ext = path.suffix.lower()
        effective_title = title or path.stem
        if ext == ".pdf":
            return parse_pdf_file(path, title=effective_title)
        if ext == ".docx":
            return parse_docx_file(path, title=effective_title)
        raw_bytes = path.read_bytes()
        raw_text = raw_bytes.decode("utf-8", errors="replace")
        if ext in {".html", ".htm"}:
            raw_text = html.unescape(HTML_TAG_RE.sub("\n", raw_text))
        elif ext == ".json":
            try:
                raw_text = json.dumps(json.loads(raw_text), ensure_ascii=False, indent=2)
            except json.JSONDecodeError:
                pass
        parsed = parse_markdown_text(raw_text, title=effective_title, source=str(path))
        parsed.content_hash = compute_sha256_bytes(raw_bytes)
        return parsed

    if content is None:
        raise ValueError("Either source_path or content must be provided.")

    ext = Path(file_name).suffix.lower()
    effective_title = title or Path(file_name).stem
    raw_text = content
    if ext in {".html", ".htm"}:
        raw_text = html.unescape(HTML_TAG_RE.sub("\n", raw_text))
    elif ext == ".json":
        try:
            raw_text = json.dumps(json.loads(raw_text), ensure_ascii=False, indent=2)
        except json.JSONDecodeError:
            pass
    return parse_markdown_text(raw_text, title=effective_title, source=file_name)
