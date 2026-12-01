"""Rebuild the sample documents in this folder (a developer tool, not run by the tests).

Needs python-docx, python-pptx, reportlab, Pillow, arabic-reshaper, python-bidi and, for the Word-rendered
Arabic PDF, Microsoft Word with `docx2pdf`. The committed files are the output;
re-run only to change a sample:

    python apps/api/tests/fixtures/knowledge/build_fixtures.py
"""

from __future__ import annotations

from pathlib import Path

HERE = Path(__file__).parent

ARABIC_1 = "شارع الشيخ زايد استحوذ على أكبر نسبة من الحوادث خلال ساعات الذروة."
ARABIC_2 = "سجل الربع الثالث من عام 2026 عدد 1240 حادثا على الممرات المرصودة."
ARABIC_3 = "تتركز حوادث التصادم الخلفي عند التقاطعات المزدحمة."


def build_docx() -> None:
    from docx import Document
    from docx.oxml import OxmlElement

    doc = Document()
    doc.add_heading("Corridor incident report", 1)
    doc.add_paragraph("Q3 2026 recorded 1,240 incidents on monitored corridors.")
    doc.add_heading("Peak hours", 2)
    doc.add_paragraph("Sheikh Zayed Road (E11) accounted for 31% of incidents during peak hours.")
    table = doc.add_table(rows=3, cols=2)
    for row, (corridor, index) in zip(table.rows, [("Corridor", "Congestion index"), ("E11", "72"), ("E311", "58")]):
        row.cells[0].text, row.cells[1].text = corridor, index
    for text in (ARABIC_1, ARABIC_2):
        paragraph = doc.add_paragraph()
        paragraph._p.get_or_add_pPr().append(OxmlElement("w:bidi"))
        run = paragraph.add_run(text)
        run._r.get_or_add_rPr().append(OxmlElement("w:rtl"))
        run.font.name = "Arial"
    doc.save(HERE / "corridor_report.docx")


def build_pptx() -> None:
    from pptx import Presentation
    from pptx.util import Inches

    deck = Presentation()
    title_slide = deck.slides.add_slide(deck.slide_layouts[1])
    title_slide.shapes.title.text = "Corridor safety briefing"
    title_slide.placeholders[1].text = "Rear-end collisions cluster at congested junctions\nE11 carries the most incidents"
    title_slide.notes_slide.notes_text_frame.text = "Mention the Q3 review cycle before the ministerial visit."
    table_slide = deck.slides.add_slide(deck.slide_layouts[5])
    table_slide.shapes.title.text = "Congestion by corridor"
    table = table_slide.shapes.add_table(3, 2, Inches(1), Inches(2), Inches(6), Inches(1.5)).table
    for r, (a, b) in enumerate([("Corridor", "Index"), ("E11", "72"), ("Al Khail Road", "64")]):
        table.cell(r, 0).text, table.cell(r, 1).text = a, b
    arabic_slide = deck.slides.add_slide(deck.slide_layouts[1])
    arabic_slide.shapes.title.text = "ملخص الحوادث"
    arabic_slide.placeholders[1].text = f"{ARABIC_1}\n{ARABIC_3}"
    deck.save(HERE / "corridor_briefing.pptx")


def build_english_pdf() -> None:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    pdf = canvas.Canvas(str(HERE / "traffic_report_en.pdf"), pagesize=A4)
    pages = [
        ["Traffic safety review", "Q3 2026 recorded 1,240 incidents on monitored corridors.",
         "Sheikh Zayed Road (E11) accounted for 31% of incidents during peak hours."],
        ["Congestion", "Congestion index: E11 72, E311 58, Al Khail Road 64.",
         "Rear-end collisions cluster at congested junctions."],
    ]
    for lines in pages:
        y = 780
        for line in lines:
            pdf.drawString(60, y, line)
            y -= 24
        pdf.showPage()
    pdf.save()


def build_scanned_pdf() -> None:
    """A page that is only a picture of text, so it has no text layer."""
    from PIL import Image, ImageDraw
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    image = Image.new("RGB", (800, 300), "white")
    ImageDraw.Draw(image).text((40, 40), "Scanned page with no text layer", fill="black")
    pdf = canvas.Canvas(str(HERE / "scanned_report.pdf"), pagesize=(400, 150))
    pdf.drawImage(ImageReader(image), 0, 0, width=400, height=150)
    pdf.save()


def build_visual_order_arabic_pdf() -> None:
    """Arabic as many generators write it: shaped letter forms laid out left to right.

    Needs arabic-reshaper and python-bidi; they only build the sample.
    """
    import arabic_reshaper
    from bidi.algorithm import get_display
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas

    pdfmetrics.registerFont(TTFont("Arial", "C:/Windows/Fonts/arial.ttf"))
    pdf = canvas.Canvas(str(HERE / "corridor_report_visual_ar.pdf"))
    pdf.setFont("Arial", 14)
    y = 780
    for line in (ARABIC_3, ARABIC_1):
        pdf.drawString(60, y, get_display(arabic_reshaper.reshape(line)))
        y -= 28
    pdf.save()


def build_arabic_pdf() -> None:
    """A bilingual PDF as Word writes it (needs Word): the reading-order sample."""
    import tempfile

    from docx import Document
    from docx.oxml import OxmlElement
    from docx2pdf import convert

    doc = Document()
    doc.add_paragraph("Corridor report")
    doc.add_paragraph("Q3 2026 recorded 1,240 incidents on monitored corridors.")
    for text in (ARABIC_1, ARABIC_2):
        paragraph = doc.add_paragraph()
        paragraph._p.get_or_add_pPr().append(OxmlElement("w:bidi"))
        run = paragraph.add_run(text)
        run._r.get_or_add_rPr().append(OxmlElement("w:rtl"))
        run.font.name = "Arial"
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "corridor_report_ar.docx"
        doc.save(source)
        convert(str(source), str(HERE / "corridor_report_ar.pdf"))


if __name__ == "__main__":
    build_docx()
    build_pptx()
    build_english_pdf()
    build_scanned_pdf()
    build_arabic_pdf()
    build_visual_order_arabic_pdf()
