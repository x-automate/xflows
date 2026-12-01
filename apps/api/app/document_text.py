"""Text extraction for knowledge base uploads (XP-6): PDF, DOCX and PPTX.

Everything here returns plain text shaped for ``xflows_engine.knowledge.chunk_text``:
paragraphs separated by blank lines, and markdown ``#`` headings where the
source has structure (Word headings, slide titles), so passages keep their
section context. Parsers are pure Python (pypdf) or already installed for the
presentation executor (python-pptx, python-docx -> lxml).

Limits worth knowing, also documented in docs/guides/documents-data-search.md:
no OCR (a scanned PDF fails with a clear error), and PDF text comes out in the
order the producer wrote it.
"""

from __future__ import annotations

import io
import unicodedata
import zipfile
from dataclasses import dataclass
from typing import Callable, Iterator

PDF_EXTENSION = ".pdf"
DOCX_EXTENSION = ".docx"
PPTX_EXTENSION = ".pptx"
BINARY_EXTENSIONS = (PDF_EXTENSION, DOCX_EXTENSION, PPTX_EXTENSION)
LEGACY_EXTENSIONS = {".doc": "DOCX", ".ppt": "PPTX", ".rtf": "DOCX"}

BINARY_CONTENT_TYPES = {
    PDF_EXTENSION: "application/pdf",
    DOCX_EXTENSION: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    PPTX_EXTENSION: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}

# An OOXML file is a zip; refuse one that expands far beyond what an office
# document of the permitted upload size could honestly hold (zip bomb).
MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024


class DocumentTextError(Exception):
    """A document that cannot be turned into text; ``status_code`` is the HTTP answer."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


@dataclass(frozen=True)
class ExtractedText:
    text: str
    contentType: str


def extension_of(name: str) -> str:
    dot = name.rfind(".")
    return name[dot:].lower() if dot >= 0 else ""


def is_binary_document(name: str) -> bool:
    return extension_of(name) in BINARY_EXTENSIONS


def extract_binary_text(name: str, data: bytes) -> ExtractedText:
    """Text of a PDF, DOCX or PPTX chosen by the file extension.

    Raises DocumentTextError for a file that is not what its extension says,
    cannot be opened, is protected, or holds no text.
    """
    extension = extension_of(name)
    extractors: dict[str, Callable[[bytes], str]] = {
        PDF_EXTENSION: _pdf_text,
        DOCX_EXTENSION: _docx_text,
        PPTX_EXTENSION: _pptx_text,
    }
    label = extension[1:].upper()
    if extension not in extractors:
        raise DocumentTextError(415, unsupported_message(name))
    if extension == PDF_EXTENSION:
        if b"%PDF-" not in data[:1024]:
            raise DocumentTextError(415, f"{name} is not a PDF file (no PDF header); check the file and its extension")
    elif not data.startswith(b"PK\x03\x04"):
        raise DocumentTextError(415, f"{name} is not a {label} file; check the file and its extension")
    else:
        _check_zip(name, data)
    try:
        text = extractors[extension](data)
    except DocumentTextError:
        raise
    except Exception as error:  # parsers raise their own, many, exception types on bad input
        raise DocumentTextError(
            422, f"{name} could not be read as a {label} file ({type(error).__name__}); is it damaged?"
        ) from error
    text = text.replace("\x00", "").strip()
    if not text:
        raise DocumentTextError(422, _empty_message(name, extension))
    return ExtractedText(text=text, contentType=BINARY_CONTENT_TYPES[extension])


def unsupported_message(name: str) -> str:
    extension = extension_of(name)
    if extension in LEGACY_EXTENSIONS:
        return (
            f"{name}: the old {extension} format is not supported; "
            f"save it as {LEGACY_EXTENSIONS[extension]} (.{LEGACY_EXTENSIONS[extension].lower()}) and upload that"
        )
    return (
        "Supported documents are .pdf, .docx, .pptx and text files "
        "(.txt, .md, .markdown, .csv, .tsv, .json, .log)"
    )


def _empty_message(name: str, extension: str) -> str:
    if extension == PDF_EXTENSION:
        return (
            f"{name} has no text layer: it looks like a scanned PDF (pages are pictures). "
            "OCR is not supported; run OCR first, or export a PDF that keeps selectable text"
        )
    return f"{name} has no text to read (it may contain only pictures)"


def _check_zip(name: str, data: bytes) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            expanded = sum(info.file_size for info in archive.infolist())
    except zipfile.BadZipFile as error:
        raise DocumentTextError(422, f"{name} could not be read; is it damaged?") from error
    if expanded > MAX_UNCOMPRESSED_BYTES:
        raise DocumentTextError(
            413, f"{name} expands to {expanded // (1024 * 1024)} MB, over the {MAX_UNCOMPRESSED_BYTES // (1024 * 1024)} MB limit"
        )


# --- PDF ---------------------------------------------------------------------


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        try:
            unlocked = reader.decrypt("")
        except Exception:  # missing crypto backend, or a malformed encryption dictionary
            unlocked = 0
        if not unlocked:
            raise DocumentTextError(422, "The PDF is password-protected; remove the password and upload it again")
    pages: list[str] = []
    for page in reader.pages:
        try:
            raw = page.extract_text() or ""
        except Exception:
            continue  # one unreadable page should not lose the rest of the document
        # NFKC turns Arabic presentation forms (U+FB50-FEFF, what shaped PDF
        # fonts map to) and ligatures back into plain letters, so search tokens match.
        text = unicodedata.normalize("NFKC", raw)
        lines = [line.strip() for line in text.splitlines()]
        page_text = "\n".join(line for line in lines if line)
        if page_text:
            pages.append(page_text)
    return "\n\n".join(pages)


# --- DOCX --------------------------------------------------------------------


def _docx_text(data: bytes) -> str:
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = Document(io.BytesIO(data))
    blocks: list[str] = []
    # Walk the body in order so tables stay between the paragraphs they sit between.
    for child in document.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            paragraph = Paragraph(child, document)
            text = paragraph.text.strip()
            if not text:
                continue
            level = _heading_level(paragraph.style.name if paragraph.style is not None else "")
            blocks.append(f"{'#' * level} {text}" if level else text)
        elif tag == "tbl":
            table = _table_text(Table(child, document))
            if table:
                blocks.append(table)
    return "\n\n".join(blocks)


def _heading_level(style_name: str) -> int:
    name = (style_name or "").strip().lower()
    if name == "title":
        return 1
    if name.startswith("heading "):
        digits = name[len("heading "):]
        if digits.isdigit():
            return min(max(int(digits), 1), 6)
    return 0


def _table_text(table) -> str:
    rows: list[str] = []
    for row in table.rows:
        cells: list[str] = []
        previous = None
        for cell in row.cells:
            if cell._tc is previous:  # a merged cell repeats once per column it spans
                continue
            previous = cell._tc
            text = " ".join(cell.text.split())
            if text:
                cells.append(text)
        if cells:
            rows.append(" | ".join(cells))
    return "\n".join(rows)


# --- PPTX --------------------------------------------------------------------


def _pptx_text(data: bytes) -> str:
    from pptx import Presentation

    deck = Presentation(io.BytesIO(data))
    sections: list[str] = []
    for number, slide in enumerate(deck.slides, start=1):
        title_shape = slide.shapes.title
        title = " ".join(title_shape.text_frame.text.split()) if title_shape is not None and title_shape.has_text_frame else ""
        body = [text for shape in _walk_shapes(slide.shapes) if title_shape is None or shape.shape_id != title_shape.shape_id for text in _shape_text(shape)]
        notes = ""
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text.strip() if slide.notes_slide.notes_text_frame else ""
        if not (title or body or notes):
            continue
        heading = f"## Slide {number}: {title}" if title else f"## Slide {number}"
        parts = [heading, *body]
        if notes:
            parts.append(f"Speaker notes: {notes}")
        sections.append("\n\n".join(parts))
    return "\n\n".join(sections)


def _walk_shapes(shapes) -> Iterator:
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from _walk_shapes(shape.shapes)
        else:
            yield shape


def _shape_text(shape) -> Iterator[str]:
    if getattr(shape, "has_table", False) and shape.has_table:
        text = _table_text(shape.table)
        if text:
            yield text
    elif getattr(shape, "has_text_frame", False) and shape.has_text_frame:
        lines = [paragraph.text.strip() for paragraph in shape.text_frame.paragraphs]
        text = "\n".join(line for line in lines if line)
        if text:
            yield text
