"""Real PDF (fpdf2) and Excel (openpyxl) attendance report generators."""
import io
from typing import Optional, Sequence
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from fpdf import FPDF, XPos, YPos


def _safe_text(value: object) -> str:
    text = "" if value is None else str(value)
    return text.encode("latin-1", errors="replace").decode("latin-1")


def generate_excel_report(
    title: str,
    headers: Sequence[str],
    rows: Sequence[Sequence[object]],
    metadata: Optional[dict] = None,
    summary_rows: Optional[list[tuple[str, str]]] = None,
) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Attendance Report"

    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=max(1, len(headers)))
    title_cell = ws.cell(row=1, column=1, value=title)
    title_cell.font = Font(name="Calibri", size=14, bold=True, color="FFFFFF")
    title_cell.fill = PatternFill(start_color="2563EB", end_color="2563EB", fill_type="solid")
    title_cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 28

    cur_row = 2
    if metadata:
        for k, v in metadata.items():
            ws.cell(row=cur_row, column=1, value=str(k)).font = Font(name="Calibri", size=10, bold=True)
            ws.cell(row=cur_row, column=2, value="" if v is None else str(v))
            cur_row += 1

    if summary_rows:
        for k, v in summary_rows:
            c1 = ws.cell(row=cur_row, column=1, value=str(k))
            c1.font = Font(name="Calibri", size=10, bold=True, color="0F172A")
            c2 = ws.cell(row=cur_row, column=2, value=str(v))
            c2.font = Font(name="Calibri", size=10, color="2563EB")
            cur_row += 1
        cur_row += 1

    header_row = cur_row
    header_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    for col_idx, header in enumerate(headers, start=1):
        c = ws.cell(row=header_row, column=col_idx, value=header)
        c.fill = header_fill
        c.font = header_font
        c.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[header_row].height = 22

    for r_idx, row in enumerate(rows, start=header_row + 1):
        for c_idx, val in enumerate(row, start=1):
            ws.cell(row=r_idx, column=c_idx, value="" if val is None else str(val))

    for col_idx, header in enumerate(headers, start=1):
        max_len = len(str(header))
        for row in rows[:200]:
            if col_idx - 1 < len(row) and row[col_idx - 1] is not None:
                max_len = max(max_len, len(str(row[col_idx - 1])))
        ws.column_dimensions[ws.cell(row=header_row, column=col_idx).column_letter].width = min(40, max(14, max_len + 3))

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def generate_pdf_report(
    title: str,
    subtitle: str,
    headers: Sequence[str],
    rows: Sequence[Sequence[object]],
    summary_rows: Optional[list[tuple[str, str]]] = None,
    company_name: Optional[str] = None,
) -> bytes:
    pdf = FPDF(orientation="L", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=12)
    pdf.add_page()

    # Header bar
    pdf.set_fill_color(37, 99, 235)
    pdf.rect(0, 0, 297, 24, "F")
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("Helvetica", "B", 15)
    pdf.set_xy(10, 5)
    head_text = f"{company_name} - {title}" if company_name else title
    pdf.cell(277, 7, _safe_text(head_text), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "", 9)
    pdf.set_x(10)
    pdf.cell(277, 5, _safe_text(subtitle), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.ln(9)
    if summary_rows:
        pdf.set_text_color(15, 23, 42)
        pdf.set_font("Helvetica", "B", 8.5)
        summary_line = "  |  ".join(f"{k}: {v}" for k, v in summary_rows)
        pdf.cell(277, 6, _safe_text(summary_line)[:165], new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(2)
    usable_width = 277.0
    col_w = usable_width / max(1, len(headers))

    pdf.set_fill_color(15, 23, 42)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("Helvetica", "B", 8)
    for h in headers:
        pdf.cell(col_w, 8, _safe_text(h)[:28], border=1, align="C", fill=True)
    pdf.ln()

    pdf.set_text_color(15, 23, 42)
    pdf.set_font("Helvetica", "", 7.5)
    fill = False
    for row in rows:
        if fill:
            pdf.set_fill_color(248, 250, 252)
        else:
            pdf.set_fill_color(255, 255, 255)
        for val in row:
            pdf.cell(col_w, 6.5, _safe_text(val)[:28], border=1, align="C", fill=True)
        pdf.ln()
        fill = not fill

    if not rows:
        pdf.cell(usable_width, 10, "No records found for the selected criteria.", border=1, align="C")

    return bytes(pdf.output())
