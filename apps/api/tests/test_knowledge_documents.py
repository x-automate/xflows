"""Knowledge base uploads of PDF, DOCX and PPTX: text is extracted on upload (XP-6).

The samples in tests/fixtures/knowledge are real files (see build_fixtures.py there):
a Word-rendered bilingual PDF, an English PDF, a DOCX with a table and Arabic
paragraphs, a PPTX with notes, a table and an Arabic slide, and a scanned,
picture-only PDF.
"""

from __future__ import annotations

import io
import unittest
from pathlib import Path

from tests.test_knowledge_api import OPERATOR, OWNER, _KnowledgeCase

from app.document_text import DocumentTextError, extract_binary_text

FIXTURES = Path(__file__).parent / "fixtures" / "knowledge"
ARABIC_SENTENCE = "شارع الشيخ زايد استحوذ على أكبر نسبة من الحوادث خلال ساعات الذروة"


def sample(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


class ExtractionTests(unittest.TestCase):
    def test_pdf_text_in_page_order(self) -> None:
        text = extract_binary_text("traffic_report_en.pdf", sample("traffic_report_en.pdf")).text
        self.assertIn("Sheikh Zayed Road (E11) accounted for 31%", text)
        self.assertLess(text.index("Traffic safety review"), text.index("Congestion index"))

    def test_arabic_pdf_words_are_in_reading_order(self) -> None:
        text = extract_binary_text("corridor_report_ar.pdf", sample("corridor_report_ar.pdf")).text
        # Word order is logical (right-to-left), not reversed, and Arabic lines follow the English ones.
        self.assertIn(ARABIC_SENTENCE, text)
        self.assertIn("سجل الربع الثالث من عام 2026", text)
        self.assertLess(text.index("Corridor report"), text.index("شارع"))

    def test_arabic_pdf_with_shaped_visual_order_letters(self) -> None:
        # Presentation-form letters, laid out left to right as many generators write them.
        text = extract_binary_text("v.pdf", sample("corridor_report_visual_ar.pdf")).text
        self.assertIn("تتركز حوادث التصادم الخلفي عند التقاطعات المزدحمة", text)
        self.assertIn(ARABIC_SENTENCE, text)

    def test_docx_keeps_headings_tables_and_arabic(self) -> None:
        text = extract_binary_text("corridor_report.docx", sample("corridor_report.docx")).text
        self.assertTrue(text.startswith("# Corridor incident report"))
        self.assertIn("## Peak hours", text)
        self.assertIn("E11 | 72", text)
        self.assertIn(ARABIC_SENTENCE + ".", text)
        # A table stays between the paragraphs around it.
        self.assertLess(text.index("Peak hours"), text.index("E11 | 72"))
        self.assertLess(text.index("E11 | 72"), text.index("شارع"))

    def test_pptx_slides_titles_tables_and_notes(self) -> None:
        text = extract_binary_text("corridor_briefing.pptx", sample("corridor_briefing.pptx")).text
        self.assertIn("## Slide 1: Corridor safety briefing", text)
        self.assertEqual(text.count("Corridor safety briefing"), 1)  # the title is not repeated in the body
        self.assertIn("Speaker notes: Mention the Q3 review cycle", text)
        self.assertIn("Al Khail Road | 64", text)
        self.assertIn("## Slide 3: ملخص الحوادث", text)
        self.assertIn("تتركز حوادث التصادم الخلفي عند التقاطعات المزدحمة.", text)

    def test_scanned_pdf_has_no_text_layer(self) -> None:
        with self.assertRaises(DocumentTextError) as raised:
            extract_binary_text("scanned_report.pdf", sample("scanned_report.pdf"))
        self.assertEqual(raised.exception.status_code, 422)
        self.assertIn("no text layer", raised.exception.message)
        self.assertIn("OCR", raised.exception.message)

    def test_wrong_or_damaged_files(self) -> None:
        cases = {
            "notes.pdf": (b"just some text", 415),
            "deck.pptx": (b"%PDF-1.7 not a zip", 415),
            "broken.docx": (b"PK\x03\x04" + b"\x00" * 64, 422),
            "truncated.pdf": (sample("traffic_report_en.pdf")[:300], 422),
            "wrong.docx": (sample("corridor_briefing.pptx"), 422),  # a zip, but not a Word document
        }
        for name, (data, status) in cases.items():
            with self.subTest(name), self.assertRaises(DocumentTextError) as raised:
                extract_binary_text(name, data)
            self.assertEqual(raised.exception.status_code, status, raised.exception.message)

    def test_encrypted_pdf_is_refused_with_a_clear_message(self) -> None:
        from pypdf import PdfReader, PdfWriter

        writer = PdfWriter(clone_from=PdfReader(io.BytesIO(sample("traffic_report_en.pdf"))))
        writer.encrypt("secret", algorithm="RC4-128")
        buffer = io.BytesIO()
        writer.write(buffer)
        with self.assertRaises(DocumentTextError) as raised:
            extract_binary_text("locked.pdf", buffer.getvalue())
        self.assertEqual(raised.exception.status_code, 422)
        self.assertIn("password", raised.exception.message)


class DocumentUploadTests(_KnowledgeCase):
    def upload_file(self, name: str, data: bytes, *, collection: str = "traffic", project: str = "p1", headers=OWNER):
        return self.client.post(
            f"/projects/{project}/knowledge",
            params={"name": name, "collection": collection},
            content=data,
            headers={**headers, "Content-Type": "application/octet-stream"},
        )

    def search(self, query: str, collection: str = "traffic", top_k: int = 1) -> list[dict]:
        response = self.client.post(
            "/projects/p1/knowledge/search",
            json={"query": query, "collection": collection, "topK": top_k},
            headers=OPERATOR,
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_each_format_is_searchable(self) -> None:
        cases = [
            ("traffic_report_en.pdf", "application/pdf", "Which corridor had the most incidents during peak hours?", "E11"),
            ("corridor_report.docx", "wordprocessingml", "congestion index of E311", "E311 | 58"),
            ("corridor_briefing.pptx", "presentationml", "when is the ministerial visit review cycle", "ministerial visit"),
        ]
        for name, content_type, query, expected in cases:
            collection = name.split(".")[0]
            with self.subTest(name):
                data = sample(name)
                response = self.upload_file(name, data, collection=collection)
                self.assertEqual(response.status_code, 200, response.text)
                record = response.json()
                self.assertIn(content_type, record["contentType"])
                self.assertEqual(record["sizeBytes"], len(data))  # the file's size, as users see it
                self.assertGreaterEqual(record["chunkCount"], 1)
                self.assertNotIn("content", record)
                hits = self.search(query, collection=collection)
                self.assertEqual(hits[0]["docName"], name)
                self.assertIn(expected, hits[0]["text"])

    def test_arabic_documents_are_found_with_arabic_queries(self) -> None:
        names = ("corridor_report_ar.pdf", "corridor_report.docx", "corridor_briefing.pptx")
        for name in names:
            self.assertEqual(self.upload_file(name, sample(name), collection="ar").status_code, 200)
        # With the definite article and without it; the engine normalises both.
        for query in ("الحوادث خلال ساعات الذروة", "حوادث ساعة الذروة شارع زايد"):
            hits = self.search(query, collection="ar", top_k=3)
            self.assertEqual({hit["docName"] for hit in hits}, set(names))
            self.assertTrue(all("زايد" in hit["text"] for hit in hits))

    def test_scanned_pdf_fails_clearly_and_stores_nothing(self) -> None:
        response = self.upload_file("scanned_report.pdf", sample("scanned_report.pdf"))
        self.assertEqual(response.status_code, 422)
        self.assertIn("scanned PDF", response.json()["detail"])
        self.assertEqual(self.client.get("/projects/p1/knowledge", headers=OWNER).json(), [])

    def test_bad_requests(self) -> None:
        pdf = sample("traffic_report_en.pdf")
        self.assertEqual(self.upload_file("empty.pdf", b"").status_code, 422)
        self.assertEqual(self.upload_file("not-a-pdf.pdf", b"hello").status_code, 415)
        legacy = self.upload_file("old.doc", b"\xd0\xcf\x11\xe0")
        self.assertEqual(legacy.status_code, 415)
        self.assertIn("save it as DOCX", legacy.json()["detail"])
        self.assertEqual(self.upload_file("a.bin", b"abc").status_code, 415)
        self.assertEqual(self.upload_file("ok.pdf", pdf, collection="no spaces").status_code, 422)
        self.assertEqual(self.upload_file("ok.pdf", pdf, project="missing").status_code, 404)
        self.assertEqual(self.upload_file("ok.pdf", pdf, headers=OPERATOR).status_code, 403)
        noname = self.client.post("/projects/p1/knowledge", content=b"x", headers={**OWNER, "Content-Type": "text/plain"})
        self.assertEqual(noname.status_code, 422)

    def test_json_upload_of_a_pdf_points_to_the_raw_upload(self) -> None:
        response = self.upload("report.pdf", "%PDF-1.7", contentType="application/pdf")
        self.assertEqual(response.status_code, 415)
        self.assertIn("raw request body", response.json()["detail"])
        invalid = self.client.post("/projects/p1/knowledge", json={"collection": "x"}, headers=OWNER)
        self.assertEqual(invalid.status_code, 422)

    def test_text_files_can_use_the_raw_upload_too(self) -> None:
        body = "# Notes\n\nE11 is the busiest corridor."
        response = self.upload_file("notes.md", body.encode("utf-8"))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["sizeBytes"], len(body))
        self.assertEqual(self.upload_file("latin.txt", "caf\xe9".encode("latin-1")).status_code, 415)

    def test_size_limits_for_binary_documents(self) -> None:
        from docx import Document

        from app.main import KNOWLEDGE_BINARY_MAX_BYTES

        too_big = self.upload_file("huge.pdf", b"%PDF-" + b"0" * KNOWLEDGE_BINARY_MAX_BYTES)
        self.assertEqual(too_big.status_code, 413)
        self.assertIn("20 MB", too_big.json()["detail"])
        # Over the 2 MB text limit once extracted, even though the file itself is small.
        document = Document()
        document.add_paragraph("lorem ipsum dolor " * 130_000)  # ~2.3 MB of text, a few KB zipped
        buffer = io.BytesIO()
        document.save(buffer)
        self.assertLess(len(buffer.getvalue()), 100_000)
        response = self.upload_file("long.docx", buffer.getvalue())
        self.assertEqual(response.status_code, 413)
        self.assertIn("extracted", response.json()["detail"])


if __name__ == "__main__":
    unittest.main()
