from __future__ import annotations

from pathlib import Path

from docx import Document as DocxDocument

from app.ingestion.chunker import chunk_document
from app.ingestion.parser import parse_document, parse_docx_file, parse_pdf_file
from app.schemas import DocumentInput


def _write_minimal_multipage_pdf(path: Path, pages_lines: list[list[str]]) -> None:
    """Create a valid multi-page PDF readable by pypdf without external binaries."""
    objects: list[bytes] = []

    def add_obj(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    font_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    pages_placeholder_id = add_obj(b"")  # filled after pages are added
    page_ids: list[int] = []

    for lines in pages_lines:
        ops = ["BT", "/F1 11 Tf", "50 760 Td", "16 TL"]
        for idx, text in enumerate(lines):
            escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            if idx == 0:
                ops.append(f"({escaped}) Tj")
            else:
                ops.append(f"T* ({escaped}) Tj")
        ops.append("ET")
        stream_data = "\n".join(ops).encode("latin-1")
        content_id = add_obj(
            f"<< /Length {len(stream_data)} >>\nstream\n".encode("ascii")
            + stream_data
            + b"\nendstream"
        )
        page_id = add_obj(
            f"<< /Type /Page /Parent {pages_placeholder_id} 0 R "
            f"/MediaBox [0 0 612 792] /Resources << /Font << /F1 {font_id} 0 R >> >> "
            f"/Contents {content_id} 0 R >>".encode("ascii")
        )
        page_ids.append(page_id)

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[pages_placeholder_id - 1] = (
        f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")
    )
    catalog_id = add_obj(
        f"<< /Type /Catalog /Pages {pages_placeholder_id} 0 R >>".encode("ascii")
    )

    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for idx, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{idx} 0 obj\n".encode("ascii"))
        out.extend(obj)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    path.write_bytes(bytes(out))


def test_docx_exact_body_order_preserves_headings_and_inline_tables(tmp_path: Path) -> None:
    docx_path = tmp_path / "travel_policy.docx"
    doc = DocxDocument()
    doc.add_heading("差旅报销规范", level=1)
    doc.add_heading("住宿标准", level=2)
    doc.add_paragraph("员工因公出差需按城市等级执行住宿上限标准。")

    t1 = doc.add_table(rows=3, cols=3)
    t1.rows[0].cells[0].text = "城市等级"
    t1.rows[0].cells[1].text = "代表城市"
    t1.rows[0].cells[2].text = "每晚限额"
    t1.rows[1].cells[0].text = "一线城市"
    t1.rows[1].cells[1].text = "北京/上海/深圳"
    t1.rows[1].cells[2].text = "650元"
    t1.rows[2].cells[0].text = "二线城市"
    t1.rows[2].cells[1].text = "杭州/成都/南京"
    t1.rows[2].cells[2].text = "480元"

    doc.add_heading("餐补标准", level=2)
    t2 = doc.add_table(rows=2, cols=2)
    t2.rows[0].cells[0].text = "地区"
    t2.rows[0].cells[1].text = "每日补贴"
    t2.rows[1].cells[0].text = "境内"
    t2.rows[1].cells[1].text = "120元"

    doc.save(str(docx_path))

    parsed = parse_docx_file(docx_path)
    table_blocks = [b for b in parsed.blocks if b.kind == "table"]
    assert len(table_blocks) == 2
    # Table 1 MUST stay under 住宿标准, Table 2 MUST stay under 餐补标准
    assert table_blocks[0].section_path == "差旅报销规范 > 住宿标准"
    assert "| 城市等级 | 代表城市 | 每晚限额 |" in table_blocks[0].text
    assert "| 一线城市 | 北京/上海/深圳 | 650元 |" in table_blocks[0].text
    assert table_blocks[1].section_path == "差旅报销规范 > 餐补标准"
    assert "| 境内 | 120元 |" in table_blocks[1].text

    # Verify ordering: Heading(住宿标准) < Table1 < Heading(餐补标准) < Table2
    order_markers = [(b.kind, b.section_path) for b in parsed.blocks]
    idx_h_hotel = order_markers.index(("heading", "差旅报销规范 > 住宿标准"))
    idx_t_hotel = order_markers.index(("table", "差旅报销规范 > 住宿标准"))
    idx_h_meal = order_markers.index(("heading", "差旅报销规范 > 餐补标准"))
    idx_t_meal = order_markers.index(("table", "差旅报销规范 > 餐补标准"))
    assert idx_h_hotel < idx_t_hotel < idx_h_meal < idx_t_meal


def test_pdf_noise_cleaning_and_page_tracking(tmp_path: Path) -> None:
    pdf_path = tmp_path / "sla_guide.pdf"
    _write_minimal_multipage_pdf(
        pdf_path,
        [
            [
                "Enterprise SaaS Header 2026",
                "CONFIDENTIAL",
                "1.1 SLA Availability",
                "Enterprise plan guarantees 99.95 percent uptime.",
                "Page 1 of 3",
            ],
            [
                "Enterprise SaaS Header 2026",
                "WATERMARK",
                "1.2 Response Latency",
                "P1 incidents receive 15 minute response SLA.",
                "Page 2 of 3",
            ],
            [
                "Enterprise SaaS Header 2026",
                "DRAFT",
                "1.3 Credit Policy",
                "Downtime triggers 10 percent monthly credit.",
                "Page 3 of 3",
            ],
        ],
    )

    parsed = parse_pdf_file(pdf_path, title="SLA Guide")
    # Repeated headers, watermarks, and page numbers MUST be stripped
    assert "Enterprise SaaS Header 2026" not in parsed.normalized_text
    assert "CONFIDENTIAL" not in parsed.normalized_text
    assert "WATERMARK" not in parsed.normalized_text
    assert "Page 1 of 3" not in parsed.normalized_text
    # Core content & page coordinates preserved
    assert "99.95 percent uptime" in parsed.normalized_text
    pages = {b.page for b in parsed.blocks if b.page is not None}
    assert pages == {1, 2, 3}


def test_markdown_heading_hierarchy_code_fence_and_table_header_repetition() -> None:
    rows = "\n".join(
        f"| API-{i:02d} | /v1/orders/{i} | {100 + i * 10} QPS | 需签名鉴权与白名单校验说明文本段 |"
        for i in range(1, 18)
    )
    md = f"""# 开放平台指南

## 认证与签名

```python
# This comment inside code fence must NOT become a heading
token = "abc"
```

所有请求均需携带 `X-Signature` 请求头。

## 限流配额表

| 接口编号 | 路径 | 限流阈值 | 备注 |
| --- | --- | --- | --- |
{rows}
"""
    parsed = parse_document(content=md, file_name="api_guide.md")
    # Code fence comment must NOT appear in any section_path
    assert all("This comment" not in b.section_path for b in parsed.blocks)

    doc_in = DocumentInput(doc_id="doc-api", file_name="api_guide.md", content=md)
    chunks = chunk_document(
        parsed, doc_in, tenant_id="acme", index_version="v1", chunk_size=300, chunk_overlap=40
    )
    table_chunks = [c for c in chunks if "限流配额表" in c.section_path]
    # Large table MUST split into multiple chunks, EVERY chunk repeating the Markdown header
    assert len(table_chunks) >= 3
    for tc in table_chunks:
        assert "| 接口编号 | 路径 | 限流阈值 | 备注 |" in tc.raw_text
        assert "| --- | --- | --- | --- |" in tc.raw_text
        assert tc.line_start >= 1
        assert tc.line_end >= tc.line_start
        assert tc.chunk_id.startswith("doc-api:c")
