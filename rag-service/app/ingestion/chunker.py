from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.ingestion.parser import ParsedBlock, ParsedDocument
from app.schemas import DocumentInput, Visibility


@dataclass
class ChunkRecord:
    chunk_id: str
    doc_id: str
    tenant_id: str
    index_version: str
    source: str
    title: str
    section_path: str
    text: str
    raw_text: str
    page: int | None
    line_start: int
    line_end: int
    char_start: int
    char_end: int
    visibility: Visibility
    owner_user_id: int
    granted_user_ids: list[int] = field(default_factory=list)
    priority: float = 1.0
    effective_from: str | None = None
    effective_to: str | None = None
    updated_at: str = ""
    content_hash: str = ""

    def to_payload(self) -> dict:
        return {
            "chunk_id": self.chunk_id,
            "doc_id": self.doc_id,
            "tenant_id": self.tenant_id,
            "index_version": self.index_version,
            "source": self.source,
            "title": self.title,
            "section_path": self.section_path,
            "text": self.text,
            "raw_text": self.raw_text,
            "page": self.page,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "visibility": self.visibility.value,
            "owner_user_id": self.owner_user_id,
            "granted_user_ids": list(self.granted_user_ids),
            "priority": self.priority,
            "effective_from": self.effective_from,
            "effective_to": self.effective_to,
            "updated_at": self.updated_at,
            "content_hash": self.content_hash,
        }

    @classmethod
    def from_payload(cls, payload: dict) -> ChunkRecord:
        return cls(
            chunk_id=payload["chunk_id"],
            doc_id=payload["doc_id"],
            tenant_id=payload["tenant_id"],
            index_version=payload["index_version"],
            source=payload["source"],
            title=payload["title"],
            section_path=payload["section_path"],
            text=payload["text"],
            raw_text=payload.get("raw_text", payload["text"]),
            page=payload.get("page"),
            line_start=int(payload.get("line_start", 1)),
            line_end=int(payload.get("line_end", 1)),
            char_start=int(payload.get("char_start", 0)),
            char_end=int(payload.get("char_end", 0)),
            visibility=Visibility(payload.get("visibility", Visibility.TENANT_PUBLIC.value)),
            owner_user_id=int(payload.get("owner_user_id", 0)),
            granted_user_ids=[int(u) for u in payload.get("granted_user_ids", [])],
            priority=float(payload.get("priority", 1.0)),
            effective_from=payload.get("effective_from"),
            effective_to=payload.get("effective_to"),
            updated_at=payload.get("updated_at", ""),
            content_hash=payload.get("content_hash", ""),
        )


def _split_large_table(
    block: ParsedBlock,
    max_chars: int,
) -> list[tuple[str, int, int, int, int]]:
    """
    Split a large Markdown table across row boundaries while REPEATING
    the header + separator lines on every continuation chunk.
    """
    lines = block.text.split("\n")
    if len(lines) <= 2 or not block.table_header:
        return [(block.text, block.line_start, block.line_end, block.char_start, block.char_end)]

    header_block = "\n".join(block.table_header)
    data_rows = lines[len(block.table_header) :]
    if not data_rows:
        return [(block.text, block.line_start, block.line_end, block.char_start, block.char_end)]

    segments: list[tuple[str, int, int, int, int]] = []
    cur_rows: list[str] = []
    cur_start_row_idx = 0

    for idx, row in enumerate(data_rows):
        candidate = header_block + "\n" + "\n".join(cur_rows + [row])
        if cur_rows and len(candidate) > max_chars:
            seg_text = header_block + "\n" + "\n".join(cur_rows)
            seg_line_start = (
                block.line_start
                if cur_start_row_idx == 0
                else block.line_start + len(block.table_header) + cur_start_row_idx
            )
            seg_line_end = block.line_start + len(block.table_header) + idx - 1
            segments.append(
                (seg_text, seg_line_start, seg_line_end, block.char_start, block.char_end)
            )
            cur_rows = [row]
            cur_start_row_idx = idx
        else:
            cur_rows.append(row)

    if cur_rows:
        seg_text = header_block + "\n" + "\n".join(cur_rows)
        seg_line_start = (
            block.line_start
            if cur_start_row_idx == 0
            else block.line_start + len(block.table_header) + cur_start_row_idx
        )
        seg_line_end = block.line_end
        segments.append(
            (seg_text, seg_line_start, seg_line_end, block.char_start, block.char_end)
        )
    return segments


def _split_long_paragraph(
    block: ParsedBlock,
    max_chars: int,
    overlap: int,
) -> list[tuple[str, int, int, int, int]]:
    """Split an oversized paragraph using sentence/newline boundaries with overlap."""
    text = block.text
    if len(text) <= max_chars:
        return [(text, block.line_start, block.line_end, block.char_start, block.char_end)]

    segments: list[tuple[str, int, int, int, int]] = []
    total_len = len(text)
    total_lines = max(1, block.line_end - block.line_start + 1)
    start = 0
    step_guard = 0

    while start < total_len and step_guard < 500:
        step_guard += 1
        end = min(total_len, start + max_chars)
        if end < total_len:
            # Prefer natural Chinese/English sentence or line boundaries
            best_break = -1
            for delim in ("\n", "。", "！", "？", "；", ". ", "; "):
                pos = text.rfind(delim, start + max_chars // 3, end)
                if pos > best_break:
                    best_break = pos + len(delim)
            if best_break > start:
                end = best_break

        piece = text[start:end].strip()
        if piece:
            l_start = block.line_start + int((start / max(1, total_len)) * (total_lines - 1))
            l_end = block.line_start + int((max(start, end - 1) / max(1, total_len)) * (total_lines - 1))
            segments.append(
                (
                    piece,
                    l_start,
                    max(l_start, l_end),
                    block.char_start + start,
                    block.char_start + end,
                )
            )
        if end >= total_len:
            break
        start = max(start + 1, end - overlap)
    return segments


def chunk_document(
    parsed: ParsedDocument,
    doc_input: DocumentInput,
    tenant_id: str,
    index_version: str,
    *,
    chunk_size: int = 480,
    chunk_overlap: int = 80,
) -> list[ChunkRecord]:
    """
    Semantic overlap chunker preserving heading breadcrumbs (`section_path`),
    table header continuity on splits, page numbers, and exact line/char coordinates.
    """
    now_iso = doc_input.updated_at or datetime.now(timezone.utc).isoformat()
    effective_title = doc_input.title or parsed.title

    chunks: list[ChunkRecord] = []
    buf_texts: list[str] = []
    buf_section: str = ""
    buf_page: int | None = None
    buf_line_start: int = 1
    buf_line_end: int = 1
    buf_char_start: int = 0
    buf_char_end: int = 0

    def _flush() -> None:
        nonlocal buf_texts, buf_section, buf_page
        if not buf_texts:
            return
        raw_body = "\n\n".join(buf_texts).strip()
        if not raw_body:
            buf_texts = []
            return
        sec = buf_section or effective_title
        enriched = f"[文档: {effective_title} | 章节: {sec}]\n{raw_body}"
        chunk_idx = len(chunks)
        chunks.append(
            ChunkRecord(
                chunk_id=f"{doc_input.doc_id}:c{chunk_idx}",
                doc_id=doc_input.doc_id,
                tenant_id=tenant_id,
                index_version=index_version,
                source=doc_input.source_path or doc_input.file_name or parsed.source,
                title=effective_title,
                section_path=sec,
                text=enriched,
                raw_text=raw_body,
                page=buf_page,
                line_start=buf_line_start,
                line_end=buf_line_end,
                char_start=buf_char_start,
                char_end=buf_char_end,
                visibility=doc_input.visibility,
                owner_user_id=doc_input.owner_user_id,
                granted_user_ids=list(doc_input.granted_user_ids),
                priority=doc_input.priority,
                effective_from=doc_input.effective_from,
                effective_to=doc_input.effective_to,
                updated_at=now_iso,
                content_hash=doc_input.content_hash or parsed.content_hash,
            )
        )
        buf_texts = []

    for block in parsed.blocks:
        if block.kind == "heading":
            # Headings start a fresh semantic section; flush prior section buffer
            _flush()
            buf_section = block.section_path
            buf_page = block.page
            continue

        if block.kind == "table":
            # Flush paragraph buffer before table if combined size would exceed chunk_size
            if buf_texts and (
                buf_section != block.section_path
                or len("\n\n".join(buf_texts)) + len(block.text) + 2 > chunk_size
            ):
                _flush()

            if len(block.text) > chunk_size:
                _flush()
                for seg_text, ls, le, cs, ce in _split_large_table(block, chunk_size):
                    buf_texts = [seg_text]
                    buf_section = block.section_path
                    buf_page = block.page
                    buf_line_start, buf_line_end = ls, le
                    buf_char_start, buf_char_end = cs, ce
                    _flush()
                continue

            if not buf_texts:
                buf_section = block.section_path
                buf_page = block.page
                buf_line_start = block.line_start
                buf_char_start = block.char_start
            buf_texts.append(block.text)
            buf_line_end = block.line_end
            buf_char_end = block.char_end
            continue

        # Paragraph or code block
        segments = _split_long_paragraph(block, chunk_size, chunk_overlap)
        for seg_text, ls, le, cs, ce in segments:
            same_section = (not buf_texts) or (buf_section == block.section_path)
            projected_len = len("\n\n".join(buf_texts)) + len(seg_text) + 2 if buf_texts else len(seg_text)

            if buf_texts and (not same_section or projected_len > chunk_size):
                tail_overlap = ""
                if same_section and chunk_overlap > 0:
                    joined_prev = "\n\n".join(buf_texts)
                    if len(joined_prev) > chunk_overlap:
                        tail_overlap = joined_prev[-chunk_overlap:].strip()
                _flush()
                buf_section = block.section_path
                buf_page = block.page
                buf_line_start = ls
                buf_char_start = cs
                if tail_overlap and len(tail_overlap) + len(seg_text) + 2 <= chunk_size + chunk_overlap:
                    buf_texts = [tail_overlap, seg_text]
                else:
                    buf_texts = [seg_text]
                buf_line_end = le
                buf_char_end = ce
            else:
                if not buf_texts:
                    buf_section = block.section_path
                    buf_page = block.page
                    buf_line_start = ls
                    buf_char_start = cs
                buf_texts.append(seg_text)
                buf_line_end = le
                buf_char_end = ce

    _flush()

    # Fallback: if a document only had headings or short text with no body blocks
    if not chunks and parsed.normalized_text.strip():
        raw_body = parsed.normalized_text.strip()[:chunk_size]
        chunks.append(
            ChunkRecord(
                chunk_id=f"{doc_input.doc_id}:c0",
                doc_id=doc_input.doc_id,
                tenant_id=tenant_id,
                index_version=index_version,
                source=doc_input.source_path or doc_input.file_name or parsed.source,
                title=effective_title,
                section_path=effective_title,
                text=f"[文档: {effective_title} | 章节: {effective_title}]\n{raw_body}",
                raw_text=raw_body,
                page=1 if parsed.blocks and parsed.blocks[0].page else None,
                line_start=1,
                line_end=max(1, parsed.total_lines),
                char_start=0,
                char_end=len(raw_body),
                visibility=doc_input.visibility,
                owner_user_id=doc_input.owner_user_id,
                granted_user_ids=list(doc_input.granted_user_ids),
                priority=doc_input.priority,
                effective_from=doc_input.effective_from,
                effective_to=doc_input.effective_to,
                updated_at=now_iso,
                content_hash=doc_input.content_hash or parsed.content_hash,
            )
        )
    return chunks
