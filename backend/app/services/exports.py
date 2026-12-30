"""Export generators: formula-safe streaming CSV, XLSX workbook, and XML-safe executive PDF report."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

import openpyxl
import polars as pl
import pyarrow.parquet as pq
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.core.security import sanitize_csv_cell


def _pdf_text(value: Any) -> str:
    """Escape dynamic strings for safe ReportLab XML Paragraph rendering (SEC-07)."""
    return xml_escape(str(value if value is not None else ""))


def iter_parquet_csv_chunks(
    parquet_path: Path,
    blocked_columns: set[str] | None = None,
    max_rows: int = 100_000,
    batch_size: int = 5_000,
) -> Iterator[bytes]:
    """Stream CSV chunks from Parquet without loading the full dataset into memory (SEC-08)."""
    pf = pq.ParquetFile(parquet_path)
    all_cols = pf.schema.names
    keep_cols = [c for c in all_cols if not blocked_columns or c not in blocked_columns]
    if not keep_cols:
        return

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([sanitize_csv_cell(c) for c in keep_cols])
    yield ("\ufeff" + buf.getvalue()).encode("utf-8")

    emitted = 0
    for batch in pf.iter_batches(batch_size=batch_size, columns=keep_cols):
        if emitted >= max_rows:
            break
        py_dict = batch.to_pydict()
        n = batch.num_rows
        take = min(n, max_rows - emitted)
        buf = io.StringIO()
        writer = csv.writer(buf)
        for i in range(take):
            writer.writerow([
                sanitize_csv_cell(py_dict[c][i]) if py_dict[c][i] is not None else ""
                for c in keep_cols
            ])
        emitted += take
        yield buf.getvalue().encode("utf-8")


def export_parquet_to_csv_bytes(parquet_path: Path, blocked_columns: set[str] | None = None, max_rows: int = 100_000) -> bytes:
    return b"".join(iter_parquet_csv_chunks(parquet_path, blocked_columns=blocked_columns, max_rows=max_rows))


def export_parquet_to_xlsx_bytes(parquet_path: Path, sheet_name: str = "Data", blocked_columns: set[str] | None = None, max_rows: int = 50_000) -> bytes:
    df = pl.read_parquet(parquet_path).head(max_rows)
    if blocked_columns:
        keep = [c for c in df.columns if c not in blocked_columns]
        df = df.select(keep)
    wb = openpyxl.Workbook(write_only=True)
    ws = wb.create_sheet(title=(sheet_name or "Data")[:31])
    ws.append([sanitize_csv_cell(c) for c in df.columns])
    for row in df.iter_rows():
        ws.append([sanitize_csv_cell(v) if not isinstance(v, (list, dict)) else str(v) for v in row])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def export_dashboard_to_pdf_bytes(
    *,
    dashboard_title: str,
    dashboard_category: str,
    dashboard_description: str | None,
    dataset_name: str,
    row_count: int,
    quality_score: float | None,
    kpis: list[dict[str, Any]],
    insights: list[dict[str, Any]],
    widget_summaries: list[dict[str, Any]],
) -> bytes:
    """Render an XML-safe executive PDF report for a DataVision AI dashboard."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=letter,
        rightMargin=0.6 * inch,
        leftMargin=0.6 * inch,
        topMargin=0.6 * inch,
        bottomMargin=0.6 * inch,
        title=str(dashboard_title)[:200],
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("DVTitle", parent=styles["Heading1"], fontSize=18, textColor=colors.HexColor("#0f172a"), spaceAfter=4)
    sub_style = ParagraphStyle("DVSub", parent=styles["Normal"], fontSize=9.5, textColor=colors.HexColor("#475569"), spaceAfter=12)
    h2_style = ParagraphStyle("DVH2", parent=styles["Heading2"], fontSize=12.5, textColor=colors.HexColor("#0f172a"), spaceBefore=14, spaceAfter=6)
    body_style = ParagraphStyle("DVBody", parent=styles["Normal"], fontSize=9, textColor=colors.HexColor("#334155"), leading=13)

    story: list[Any] = []
    story.append(Paragraph("DataVision AI — Executive Report", ParagraphStyle("Brand", parent=styles["Normal"], fontSize=8.5, textColor=colors.HexColor("#0284c7"), spaceAfter=2)))
    story.append(Paragraph(_pdf_text(dashboard_title), title_style))
    meta_line = (
        f"Category: {_pdf_text(dashboard_category)}  |  Dataset: {_pdf_text(dataset_name)} ({row_count:,} rows)  |  "
        f"Quality: {_pdf_text(quality_score if quality_score is not None else 'N/A')}/100  |  "
        f"Generated: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"
    )
    story.append(Paragraph(meta_line, sub_style))
    if dashboard_description:
        story.append(Paragraph(_pdf_text(dashboard_description), body_style))
        story.append(Spacer(1, 8))

    if kpis:
        story.append(Paragraph("Key Performance Indicators", h2_style))
        kpi_rows = [["Metric", "Calculated Value", "Period Delta"]]
        for k in kpis:
            val = k.get("value")
            val_str = f"{val:,.2f}" if isinstance(val, (int, float)) else str(val)
            delta = k.get("delta_pct")
            delta_str = f"{delta:+.1f}%" if isinstance(delta, (int, float)) else "—"
            kpi_rows.append([str(k.get("title", "")), val_str, delta_str])
        t = Table(kpi_rows, colWidths=[3.5 * inch, 2.2 * inch, 1.5 * inch])
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.HexColor("#f8fafc"), colors.white]),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
            ("PADDING", (0, 0), (-1, -1), 6),
        ]))
        story.append(t)

    if insights:
        story.append(Paragraph("Grounded Business Insights", h2_style))
        for ins in insights[:8]:
            sev = _pdf_text(str(ins.get("severity", "info")).upper())
            story.append(Paragraph(f"<b>[{sev}] {_pdf_text(ins.get('title', ''))}</b>", body_style))
            story.append(Paragraph(_pdf_text(ins.get("explanation", "")), body_style))
            story.append(Spacer(1, 5))

    if widget_summaries:
        story.append(Paragraph("Top Chart Summaries", h2_style))
        for ws in widget_summaries[:5]:
            labels = ws.get("labels") or []
            values = ws.get("values") or []
            if not labels:
                continue
            story.append(Paragraph(f"<b>{_pdf_text(ws.get('title', 'Chart'))}</b>", body_style))
            rows = [["Label", "Value"]]
            for lbl, val in list(zip(labels, values))[:8]:
                v_str = f"{val:,.2f}" if isinstance(val, (int, float)) else str(val)
                rows.append([str(lbl)[:48], v_str])
            tbl = Table(rows, colWidths=[4.7 * inch, 2.5 * inch])
            tbl.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e2e8f0")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
                ("PADDING", (0, 0), (-1, -1), 4),
            ]))
            story.append(tbl)
            story.append(Spacer(1, 8))

    doc.build(story)
    return buf.getvalue()
