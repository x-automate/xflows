"""Reading and writing PowerPoint files, shared by the API and the worker.

A template is any ``.pptx``/``.potx``. Two ways of marking what to fill coexist:

- **Tags**: ``{{client}}`` anywhere in a text box, table cell or speaker note,
  including when PowerPoint split the tag across several text runs.
- **Fields**: every text box, placeholder and table on a slide is addressable
  as ``slide<n>.<shape name>`` (``slide1.TextBox_3``), so a finished deck can
  be its own template: its sample text is replaced and its font, colour, size
  and text direction are kept. Renaming a shape in PowerPoint's Selection Pane
  renames its field.

``python-pptx`` is imported lazily: the engine package has no required
dependencies, and only the processes that render a deck need it.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import copy
import io
import json
import math
import random
import re
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Iterable, Iterator

from .errors import HttpStatusError, NodeError

MIME_PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
_POTX_MAIN = "application/vnd.openxmlformats-officedocument.presentationml.template.main+xml"
_PPTX_MAIN = "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"

MAX_TEMPLATE_BYTES = 50 * 1024 * 1024
MAX_IMAGE_BYTES = 20 * 1024 * 1024

_TAG_RE = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")
_SAFE_NAME_RE = re.compile(r"[^\w-]+", re.UNICODE)
_DATA_URI_RE = re.compile(r"^data:[\w/+.-]+;base64,", re.IGNORECASE)
_PARAGRAPHS_PER_SLIDE = 6
_EMU_PER_INCH = 914400
_TABLE_BOTTOM_MARGIN = int(0.1 * _EMU_PER_INCH)
_MIN_ROW_HEIGHT = int(0.4 * _EMU_PER_INCH)
_SAMPLE_CHARS = 400

# Applied only to decks generated without a template: a template brings its own look.
_THEMES: dict[str, dict[str, Any]] = {
    "corporate": {"title": (0x1F, 0x3A, 0x5F), "accent": (0x1F, 0x3A, 0x5F), "font": "Calibri"},
    "minimal": {"title": (0x33, 0x33, 0x33), "accent": None, "font": "Arial"},
}


def _pptx() -> Any:
    try:
        import pptx
    except ImportError as error:
        raise NodeError("python-pptx is not installed in this service", retryable=False) from error
    return pptx


def _normalize_package(data: bytes) -> bytes:
    """Check ``data`` is a PowerPoint package; present a ``.potx`` as a ``.pptx``.

    python-pptx refuses the template content type, though the parts are the
    same, and corporate templates are usually ``.potx``.
    """
    buffer = io.BytesIO(data)
    if not zipfile.is_zipfile(buffer):
        raise ValueError("the template is not a PowerPoint file (.pptx or .potx)")
    with zipfile.ZipFile(buffer) as package:
        try:
            types = package.read("[Content_Types].xml").decode("utf-8")
        except KeyError:
            raise ValueError("the template is not a PowerPoint file (no [Content_Types].xml)") from None
        if _POTX_MAIN not in types:
            return data
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as rewritten:
            for item in package.infolist():
                content = types.replace(_POTX_MAIN, _PPTX_MAIN).encode("utf-8") if (
                    item.filename == "[Content_Types].xml"
                ) else package.read(item.filename)
                rewritten.writestr(item, content)
        return output.getvalue()


def _open(data: bytes) -> Any:
    package = _normalize_package(data)
    try:
        return _pptx().Presentation(io.BytesIO(package))
    except NodeError:
        raise
    except Exception as error:
        raise ValueError(f"the template could not be read as a PowerPoint file: {error}") from error


# --- Walking a deck ------------------------------------------------------------------


def _iter_shapes(shapes: Iterable[Any]) -> Iterator[Any]:
    from pptx.shapes.group import GroupShape

    for shape in shapes:
        if isinstance(shape, GroupShape):
            yield from _iter_shapes(shape.shapes)
        else:
            yield shape


def _is_picture(shape: Any) -> bool:
    from pptx.shapes.picture import Picture
    from pptx.shapes.placeholder import PicturePlaceholder

    return isinstance(shape, (Picture, PicturePlaceholder))


def _shape_role(shape: Any) -> str | None:
    """What a shape holds, or None when it is decoration."""
    if _is_picture(shape):
        return "picture"
    if getattr(shape, "has_table", False):
        return "table"
    if getattr(shape, "has_chart", False):
        return "chart"
    if not getattr(shape, "has_text_frame", False):
        return None
    if getattr(shape, "is_placeholder", False):
        from pptx.enum.shapes import PP_PLACEHOLDER as PH

        kind = shape.placeholder_format.type
        if kind in (PH.DATE, PH.FOOTER, PH.SLIDE_NUMBER):
            return None
        if kind in (PH.TITLE, PH.CENTER_TITLE):
            return "title"
        return "subtitle" if kind == PH.SUBTITLE else "body"
    return "text" if shape.text_frame.text.strip() else None


@dataclass(slots=True)
class _Slot:
    key: str
    role: str
    slide_number: int
    slide: Any
    shape: Any


def _slots(prs: Any) -> list[_Slot]:
    """Every addressable shape, keyed so inspection and filling agree."""
    slots: list[_Slot] = []
    for number, slide in enumerate(prs.slides, 1):
        seen: set[str] = set()
        for shape in _iter_shapes(slide.shapes):
            role = _shape_role(shape)
            if role is None:
                continue
            name = _SAFE_NAME_RE.sub("_", shape.name.strip()).strip("_") or f"shape{shape.shape_id}"
            key = f"slide{number}.{name}"
            if key in seen:
                key = f"{key}_{shape.shape_id}"
            seen.add(key)
            slots.append(_Slot(key, role, number, slide, shape))
    return slots


def _text_frames(slide: Any) -> Iterator[Any]:
    for shape in _iter_shapes(slide.shapes):
        if getattr(shape, "has_text_frame", False):
            yield shape.text_frame
        elif getattr(shape, "has_table", False):
            for row in shape.table.rows:
                for cell in row.cells:
                    yield cell.text_frame
    if slide.has_notes_slide:
        notes = slide.notes_slide.notes_text_frame
        if notes is not None:
            yield notes


def _table_rows(shape: Any) -> tuple[list[str], list[list[str]]]:
    table = shape.table
    rows = [[cell.text.strip() for cell in row.cells] for row in table.rows]
    if table.first_row and len(rows) > 1:
        return rows[0], rows[1:]
    return [], rows


def _approx_capacity(shape: Any) -> int | None:
    """Rough characters a text box holds, so a model can write to fit it."""
    size = None
    for paragraph in shape.text_frame.paragraphs:
        for run in paragraph.runs:
            if run.font.size:
                size = run.font.size.pt
                break
        if size:
            break
    if not size or not shape.width or not shape.height:
        return None
    width_pt, height_pt = shape.width / 12700, shape.height / 12700
    return int(max(1, width_pt / (0.55 * size)) * max(1, height_pt / (1.2 * size)))


# --- Inspecting ------------------------------------------------------------------------


def inspect_presentation(data: bytes, *, max_slides: int = 50, field_mode: str = "auto") -> dict[str, Any]:
    """Describe a template so a person or a model can see how to fill it.

    ``field_mode``: ``tags`` lists ``{{tags}}``, ``shapes`` lists text boxes and
    tables, ``all`` lists both, and ``auto`` lists tags when the deck has any
    (its author marked what to fill) and shapes otherwise.
    """
    prs = _open(data)
    slots = _slots(prs)
    tag_slides: dict[str, list[int]] = {}
    tag_context: dict[str, str] = {}
    for number, slide in enumerate(prs.slides, 1):
        for frame in _text_frames(slide):
            for paragraph in frame.paragraphs:
                text = "".join(run.text for run in paragraph.runs)
                for match in _TAG_RE.finditer(text):
                    pages = tag_slides.setdefault(match.group(1), [])
                    if number not in pages:
                        pages.append(number)
                    tag_context.setdefault(match.group(1), text.strip()[:_SAMPLE_CHARS])

    mode = field_mode if field_mode in {"tags", "shapes", "all"} else ("tags" if tag_slides else "shapes")
    fields: list[dict[str, Any]] = []
    if mode in {"tags", "all"}:
        for key, pages in tag_slides.items():
            fields.append(
                {"key": key, "kind": "tag", "token": f"{{{{{key}}}}}", "slides": pages, "context": tag_context[key]}
            )
    described: dict[int, list[dict[str, Any]]] = {}
    for slot in slots:
        entry: dict[str, Any] = {"key": slot.key, "slide": slot.slide_number, "shape": slot.shape.name}
        if slot.role in {"picture", "chart"}:
            entry["kind"] = slot.role
        elif slot.role == "table":
            columns, rows = _table_rows(slot.shape)
            entry.update(
                kind="table",
                columns=columns,
                rows=len(rows),
                sampleRows=rows[:3],
                hasHeader=bool(columns),
                approxMaxRows=_max_rows(slot.shape, prs.slide_height, 1 if columns else 0),
            )
        else:
            text = slot.shape.text_frame.text
            sample = text[:_SAMPLE_CHARS]
            entry.update(kind="text", role=slot.role, sample=sample, lines=len(text.splitlines()) or 1)
            capacity = _approx_capacity(slot.shape)
            if capacity:
                entry["approxMaxChars"] = max(capacity, len(text))
            if _TAG_RE.search(text):
                entry["hasTags"] = True
        described.setdefault(slot.slide_number, []).append(entry)
        fillable = slot.role not in {"picture", "chart"} and not entry.get("hasTags")
        if mode in {"shapes", "all"} and slot.slide_number <= max_slides and (fillable or slot.role == "picture"):
            fields.append(entry)

    notes_fields: list[dict[str, Any]] = []
    for number, slide in enumerate(prs.slides, 1):
        notes = slide.notes_slide.notes_text_frame if slide.has_notes_slide else None
        if notes is not None and notes.text.strip() and not _TAG_RE.search(notes.text):
            notes_fields.append(
                {"key": f"slide{number}.notes", "kind": "notes", "slide": number, "sample": notes.text[:_SAMPLE_CHARS]}
            )
    if mode in {"shapes", "all"}:
        fields.extend(field for field in notes_fields if field["slide"] <= max_slides)

    slides = [
        {
            "index": number,
            "layout": str(slide.slide_layout.name),
            "shapes": described.get(number, []),
        }
        for number, slide in enumerate(prs.slides, 1)
    ][:max_slides]
    return {
        "slideCount": len(prs.slides),
        "layouts": [str(layout.name) for layout in prs.slide_layouts],
        "placeholders": sorted(f"{{{{{key}}}}}" for key in tag_slides),
        "fieldMode": mode,
        "fields": fields,
        "fillSchema": _fill_schema(fields),
        "slides": slides,
        "text": _describe(fields, slides, mode),
        "truncated": len(prs.slides) > max_slides,
    }


def _fill_schema(fields: list[dict[str, Any]]) -> dict[str, Any]:
    """JSON Schema of the ``data`` that fills these fields; pictures are not model-written."""
    properties: dict[str, Any] = {}
    for field in fields:
        if field["kind"] == "picture":
            continue
        if field["kind"] == "table":
            shown = " | ".join(field["columns"]) or f"{len(field['sampleRows'][0]) if field['sampleRows'] else 0} columns"
            properties[field["key"]] = {
                "type": "array",
                "description": (
                    f"Rows below the header, each listing its cells in column order: {shown}. "
                    f"At most about {field['approxMaxRows']} rows fit."
                ),
                "items": {"type": "array", "items": {"type": "string"}},
            }
        else:
            properties[field["key"]] = {"type": "string"}
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def _describe(fields: list[dict[str, Any]], slides: list[dict[str, Any]], mode: str) -> str:
    """The template as a short text for a prompt, listing each field's key and sample."""
    lines: list[str] = []
    if mode in {"tags", "all"}:
        tags = [field for field in fields if field["kind"] == "tag"]
        if tags:
            lines.append("Tags to fill:")
            lines.extend(
                f'- {field["key"]} (slide {", ".join(map(str, field["slides"]))}), used in: "{field["context"]}"'
                for field in tags
            )
    if mode in {"shapes", "all"}:
        by_slide: dict[int, list[dict[str, Any]]] = {}
        for field in fields:
            if field["kind"] != "tag":
                by_slide.setdefault(field["slide"], []).append(field)
        layouts = {slide["index"]: slide["layout"] for slide in slides}
        for number in sorted(by_slide):
            lines.append(f"Slide {number} (layout: {layouts.get(number, '')})")
            for field in by_slide[number]:
                lines.extend(_describe_field(field))
    return "\n".join(lines)


def _describe_field(field: dict[str, Any]) -> list[str]:
    kind = field["kind"]
    if kind == "picture":
        return [f"- {field['key']} (picture, not written by text)"]
    if kind == "table":
        lines = [
            f"- {field['key']} (table, at most about {field['approxMaxRows']} rows; "
            f"columns: {' | '.join(field['columns']) or 'no header row'})"
        ]
        lines.extend(f"    sample row: {' | '.join(row)}" for row in field["sampleRows"])
        return lines
    limits = [f"{field['lines']} lines"] if field.get("lines", 1) > 1 else []
    if field.get("approxMaxChars"):
        limits.append(f"at most about {field['approxMaxChars']} characters")
    note = f" ({', '.join([field.get('role', kind), *limits])})"
    return [f"- {field['key']}{note}: {json.dumps(field.get('sample', ''), ensure_ascii=False)}"]


# --- Writing text, keeping formatting --------------------------------------------------


def _scalar_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(value, ensure_ascii=False, default=str)


_TEXT_WRAPPER_KEYS = {"value", "emphasis", "colour"}


def _text_wrapper(value: Any) -> dict[str, Any] | None:
    """A text value that carries more than text: ``{"value", "emphasis", "colour"}``.

    Anything else — a plain string, a list of lines, any other dict — is the
    value itself. A wrapper with keys outside the set is left alone, so a
    table's ``{"rows", "paginate"}`` (VP-2) can grow without colliding.
    """
    if isinstance(value, dict) and "value" in value and set(value) <= _TEXT_WRAPPER_KEYS:
        return value
    return None


def _hex_colour(colour: Any, what: str) -> str | None:
    """A six-digit RGB hex colour, or None for an empty one."""
    if colour in (None, ""):
        return None
    text = str(colour).strip().lstrip("#").upper()
    if not re.fullmatch(r"[0-9A-F]{6}", text):
        raise ValueError(f"{what} is not a hex colour like 028556, got {colour!r}")
    return text


def _run_fill_colour(run: Any) -> str | None:
    """The run's own solid colour, as the template wrote it (inherited → None)."""
    from pptx.oxml.ns import qn

    properties = run.find(qn("a:rPr"))
    if properties is None:
        return None
    fill = properties.find(qn("a:solidFill"))
    if fill is None:
        return None
    colour = fill.find(qn("a:srgbClr"))
    return colour.get("val") if colour is not None else None


def _emphasis_colour_from_shape(shape: Any) -> str | None:
    """The template's own emphasised run: one whose colour differs from the base.

    The department's biography panel alternates plain and brand-green runs, so
    the emphasis colour is a property of the template, not of the caller. Two
    distinct colours say which run is the emphasis; one colour (or none) says
    the shape does not carry the treatment.
    """
    from pptx.oxml.ns import qn

    colours: list[str] = []
    for paragraph in shape.text_frame._txBody.findall(qn("a:p")):
        for run in paragraph.findall(qn("a:r")):
            colour = _run_fill_colour(run)
            if colour:
                colours.append(colour.upper())
    distinct = list(dict.fromkeys(colours))
    return distinct[1] if len(distinct) > 1 else None


def _paint_run(run: Any, colour: str) -> None:
    """Set a run's solid colour, keeping the element order DrawingML requires."""
    from pptx.oxml.ns import qn

    properties = run.get_or_add_rPr()
    for fill in properties.findall(qn("a:solidFill")):
        properties.remove(fill)
    fill = properties.makeelement(qn("a:solidFill"), {})
    fill.append(properties.makeelement(qn("a:srgbClr"), {"val": colour}))
    line = properties.find(qn("a:ln"))
    if line is not None:
        line.addnext(fill)
    else:
        properties.insert(0, fill)


def _set_run_text(run: Any, text: str) -> None:
    from pptx.oxml.ns import qn

    holder = run.find(qn("a:t"))
    if holder is None:
        holder = run.makeelement(qn("a:t"), {})
        run.append(holder)
    holder.text = text


def _colour_span(paragraph: Any, start: int, end: int, colour: str) -> None:
    """Colour the characters ``[start, end)`` of a paragraph's joined run text.

    A run that straddles a boundary is split into three, each clone keeping the
    original run's formatting; only the middle piece is painted.
    """
    from pptx.oxml.ns import qn

    runs = list(paragraph.findall(qn("a:r")))
    position = 0
    for run in runs:
        text = "".join(holder.text or "" for holder in run.findall(qn("a:t")))
        run_start, run_end = position, position + len(text)
        position = run_end
        if run_end <= start or run_start >= end:
            continue
        low = max(start - run_start, 0)
        high = min(end - run_start, len(text))
        if low:
            head = copy.deepcopy(run)
            _set_run_text(head, text[:low])
            run.addprevious(head)
        if high < len(text):
            tail = copy.deepcopy(run)
            _set_run_text(tail, text[high:])
            run.addnext(tail)
        _set_run_text(run, text[low:high])
        _paint_run(run, colour)


def _apply_emphasis(frame: Any, phrases: list[str], colour: str) -> list[str]:
    """Paint each phrase at its first occurrence; return the phrases that did not occur."""
    from pptx.oxml.ns import qn

    pending = list(dict.fromkeys(phrases))
    for paragraph in frame._txBody.findall(qn("a:p")):
        if not pending:
            break
        still: list[str] = []
        for phrase in pending:
            joined = "".join(
                holder.text or "" for run in paragraph.findall(qn("a:r")) for holder in run.findall(qn("a:t"))
            )
            at = joined.find(phrase)
            if at < 0:
                still.append(phrase)
                continue
            _colour_span(paragraph, at, at + len(phrase), colour)
        pending = still
    return pending


def _as_lines(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        lines: list[str] = []
        for item in value:
            lines.extend(_scalar_text(item).splitlines() or [""])
        return lines or [""]
    return _scalar_text(value).splitlines() or [""]


def _write_line(paragraph: Any, text: str) -> None:
    """Make ``paragraph`` hold ``text`` in the formatting of its first text run."""
    from pptx.oxml.ns import qn

    runs = paragraph.findall(qn("a:r"))
    keep = next((run for run in runs if (run.text or "").strip()), runs[0] if runs else None)
    for child in list(paragraph):
        if child.tag in (qn("a:r"), qn("a:br"), qn("a:fld")) and child is not keep:
            paragraph.remove(child)
    if keep is None:
        keep = paragraph.add_r()
        end = paragraph.find(qn("a:endParaRPr"))
        if end is not None:
            properties = keep.get_or_add_rPr()
            properties.attrib.update(end.attrib)
            for child in end:
                properties.append(copy.deepcopy(child))
    keep.text = text


def _set_lines(text_frame: Any, lines: list[str]) -> None:
    """Replace a text frame's text, one paragraph per line.

    A line takes the formatting of the paragraph at its position, the last one
    when there are more lines than paragraphs, so per-line styling and bullets
    survive.
    """
    from pptx.oxml.ns import qn

    body = text_frame._txBody
    existing = body.findall(qn("a:p"))
    models = [copy.deepcopy(paragraph) for paragraph in existing]
    if not models:
        models = [text_frame.add_paragraph()._p]
        existing = body.findall(qn("a:p"))
    for paragraph in existing:
        body.remove(paragraph)
    for index, line in enumerate(lines):
        paragraph = copy.deepcopy(models[min(index, len(models) - 1)])
        _write_line(paragraph, line)
        body.append(paragraph)


def _splice_runs(runs: list[Any], start: int, end: int, text: str) -> None:
    """Replace ``[start, end)`` of the runs' joined text, where a tag may span runs."""
    position = 0
    placed = False
    for run in runs:
        current = run.text
        run_start, run_end = position, position + len(current)
        position = run_end
        if run_end <= start or run_start >= end:
            continue
        cut_from, cut_to = max(start - run_start, 0), min(end - run_start, len(current))
        run.text = current[:cut_from] + ("" if placed else text) + current[cut_to:]
        placed = True


def _replace_tags(frame: Any, values: _Values, used: set[str]) -> None:
    for paragraph in list(frame.paragraphs):
        runs = paragraph.runs
        joined = "".join(run.text for run in runs)
        matches = list(_TAG_RE.finditer(joined))
        if not matches:
            continue
        if len(matches) == 1 and matches[0].group(0) == joined.strip():
            # A tag alone in its paragraph can become a bulleted list.
            found, value = values.lookup(matches[0].group(1))
            if found:
                used.add(values.key_for(matches[0].group(1)))
                lines = _as_lines(value)
                element = paragraph._p
                _write_line(element, lines[0])
                previous = element
                for line in lines[1:]:
                    clone = copy.deepcopy(element)
                    _write_line(clone, line)
                    previous.addnext(clone)
                    previous = clone
                continue
        for match in reversed(matches):
            found, value = values.lookup(match.group(1))
            if not found:
                continue
            used.add(values.key_for(match.group(1)))
            text = ", ".join(_as_lines(value)) if isinstance(value, (list, tuple)) else _scalar_text(value)
            _splice_runs(runs, match.start(), match.end(), " ".join(text.splitlines()))


def _unmerge_rows(body: list[Any]) -> None:
    """Remove vertical merges so each row stands alone.

    A row count that changes cannot keep them consistent, and a dangling
    rowSpan makes PowerPoint offer to repair the file. A cell a merge hid has
    stale formatting, so it takes the look of the cell that covered it.
    """
    covering: dict[int, Any] = {}
    for tr in body:
        for column, tc in enumerate(list(tr.tc_lst)):
            if tc.get("vMerge") and column in covering:
                replacement = copy.deepcopy(covering[column])
                replacement.attrib.pop("rowSpan", None)
                tr.replace(tc, replacement)
            else:
                tc.attrib.pop("vMerge", None)
                covering[column] = tc
    for tr in body:
        for tc in tr.tc_lst:
            tc.attrib.pop("rowSpan", None)


def _fit_table(shape: Any, slide_height: int, header_rows: int) -> None:
    """Shrink body rows so the table ends on the slide when it can.

    A row's height is a minimum: PowerPoint still grows a row its text needs.
    """
    rows = list(shape.table.rows)
    available = slide_height - shape.top - _TABLE_BOTTOM_MARGIN
    total = sum(row.height for row in rows)
    if total > available:
        fixed = sum(row.height for row in rows[:header_rows])
        scale = max(available - fixed, 0) / max(total - fixed, 1)
        for row in rows[header_rows:]:
            row.height = max(int(row.height * scale), _MIN_ROW_HEIGHT)
    shape.height = sum(row.height for row in rows)


def _max_rows(shape: Any, slide_height: int, header_rows: int) -> int:
    """About how many body rows of one line fit between the table's top and the slide's end."""
    rows = list(shape.table.rows)
    fixed = sum(row.height for row in rows[:header_rows])
    return max(1, int((slide_height - shape.top - _TABLE_BOTTOM_MARGIN - fixed) / _MIN_ROW_HEIGHT))


def _fill_table(shape: Any, value: Any, key: str, slide_height: int, prs: Any = None) -> None:
    header_rows, _headers, styles = _write_table_rows(shape, value, key)
    if styles and prs is not None:
        _apply_cell_styles(prs, shape.table, styles, key, header_rows, row_offset=0)
    _fit_table(shape, slide_height, header_rows)


def _header_rows(table: Any) -> int:
    return 1 if table.first_row and len(table._tbl.tr_lst) > 1 else 0


def _cell_parts(value: Any, key: str) -> tuple[Any, dict[str, Any] | None]:
    """A table cell's text and its style: ``{"value", "fillFrom", "mergeWith"}``.

    Anything that is not such a dict is the text itself.
    """
    if isinstance(value, dict) and "value" in value and set(value) <= {"value", "fillFrom", "mergeWith"}:
        style = {name: value[name] for name in ("fillFrom", "mergeWith") if value.get(name)}
        if "fillFrom" in style and not isinstance(style["fillFrom"], str):
            raise ValueError(f"{key}: fillFrom must be slide<N>.<table>.<cell text>")
        if "mergeWith" in style and style["mergeWith"] != "next":
            raise ValueError(f"{key}: mergeWith must be \"next\"")
        return value["value"], (style or None)
    return value, None


def _write_table_rows(shape: Any, value: Any, key: str) -> tuple[int, list[str], list[tuple[int, int, dict[str, Any]]]]:
    """Fill a table's body from ``value``: one row per entry, template formatting kept.

    Returns ``(header_rows, headers, styles)``; the row count is adjusted,
    merged cells are unmerged, ``mergeWith`` merges are applied, and nothing is
    fitted — the caller decides the heights. ``fillFrom`` styles are returned
    for the caller to resolve against the whole deck.
    """
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{key} is a table: its value must be a list of rows")
    table = shape.table
    tbl = table._tbl
    header_rows = _header_rows(table)
    headers = [cell.text.strip() for cell in table.rows[0].cells] if header_rows else []
    rows: list[list[Any]] = []
    styles: list[tuple[int, int, dict[str, Any]]] = []
    for row in value:
        if isinstance(row, dict):
            rows.append([row.get(header, "") for header in headers])
        elif isinstance(row, (list, tuple)):
            cells = []
            for cell_value in row:
                text, style = _cell_parts(cell_value, key)
                cells.append(text)
                if style:
                    styles.append((len(rows), len(cells) - 1, style))
            rows.append(cells)
        else:
            rows.append([row])
    body = list(tbl.tr_lst)[header_rows:]
    _unmerge_rows(body)
    target = max(len(rows), 1)
    while len(body) < target:
        clone = copy.deepcopy(body[-1])
        for identifier in clone.iter():
            if isinstance(identifier.tag, str) and identifier.tag.endswith("}rowId"):
                identifier.set("val", str(random.randint(1, 2**31 - 1)))
        body[-1].addnext(clone)
        body.append(clone)
    while len(body) > target:
        tbl.remove(body.pop())
    for row_index in range(target):
        row = rows[row_index] if row_index < len(rows) else []
        for column_index in range(len(table.columns)):
            cell = table.cell(header_rows + row_index, column_index)
            cell_value = row[column_index] if column_index < len(row) else ""
            _set_lines(cell.text_frame, _as_lines(cell_value))
    return header_rows, headers, styles


# --- List slides: one template slide cloned per page of rows (VP-2) ---------------------


_RELATIONSHIP_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_EMU_PER_PT = 12700
#: A wrapped cell fills about this share of its column, and a line is this tall.
_WRAP_EFFICIENCY = 0.9
_LINE_HEIGHT = 1.2
#: How far a long cell may step down from the template's own body size.
_MIN_CELL_POINTS = 6.0
_CELL_INSET_POINTS = 1.0

#: Mean advance widths as a fraction of the point size, by character class.
#: Measuring with the font itself is not available at render time; this picks
#: sizes and paginates, which only has to be close.
_WIDTH_SPACE = 0.28
_WIDTH_UPPER = 0.68
_WIDTH_DIGIT = 0.56
_WIDTH_LATIN = 0.52
_WIDTH_ARABIC = 0.55
_WIDTH_OTHER = 0.6


def _table_spec(value: Any, key: str) -> dict[str, Any] | None:
    """A table value that asks for pages: ``{"paginate": N, "rows": [...], "startNumber": 1}``.

    Anything else (a list of rows, a dict without ``rows``) is an ordinary
    table fill.
    """
    if not isinstance(value, dict) or "rows" not in value:
        return None
    paginate = value.get("paginate")
    if not isinstance(paginate, int) or isinstance(paginate, bool) or paginate < 1:
        raise ValueError(f"{key}: paginate needs a whole \"paginate\" row count, got {paginate!r}")
    if not isinstance(value["rows"], (list, tuple)):
        raise ValueError(f"{key}: paginate.rows must be a list of rows")
    start = value.get("startNumber")
    if start is not None and (not isinstance(start, int) or isinstance(start, bool)):
        raise ValueError(f"{key}: paginate.startNumber must be a whole number, got {start!r}")
    return {"paginate": paginate, "rows": list(value["rows"]), "startNumber": start}


# --- Cell styles: legend fills, merged cells (VP-3) -------------------------------------


def _fold_label(text: Any) -> str:
    """Text as legend cells are matched: casefolded, tatweel out, alef forms unified."""
    folded = str(text).replace("\xa0", " ").replace("ـ", "").casefold()
    for variant in "أإآ":
        folded = folded.replace(variant, "ا")
    folded = folded.replace("ى", "ي")
    return " ".join(folded.split())


def _legend_cell(prs: Any, reference: str, key: str) -> Any:
    """The template cell a style copies from: ``slide2.جدول_15.وصل``.

    Matched on the cell's text, so a recoloured template needs no code change.
    """
    parts = str(reference).split(".")
    if len(parts) < 3 or not re.fullmatch(r"slide\d+", parts[0], re.IGNORECASE):
        raise ValueError(f"{key}: fillFrom must be slide<N>.<table>.<cell text>, got {reference!r}")
    slide_index = int(parts[0][5:]) - 1
    table_name = ".".join(parts[1:-1])
    slides = list(prs.slides)
    if not 0 <= slide_index < len(slides):
        raise ValueError(f"{key}: fillFrom names slide {slide_index + 1}, and the deck has {len(slides)}")
    shape = next(
        (
            candidate
            for candidate in slides[slide_index].shapes
            if candidate.name == table_name and getattr(candidate, "has_table", False)
        ),
        None,
    )
    if shape is None:
        raise ValueError(f"{key}: fillFrom names no table {table_name!r} on slide {slide_index + 1}")
    wanted = _fold_label(parts[-1])
    for row in shape.table.rows:
        for cell in row.cells:
            if _fold_label(cell.text) == wanted:
                return cell
    raise ValueError(f"{key}: fillFrom names no cell reading {parts[-1]!r} in {table_name!r}")


_CELL_FILLS = frozenset({"noFill", "solidFill", "gradFill", "blipFill", "pattFill", "grpFill"})


def _copy_cell_style(source: Any, target: Any) -> None:
    """Give a cell the legend cell's fill and text colour."""
    from pptx.oxml.ns import qn

    fill = next(
        (child for child in source._tc.tcPr if child.tag.rsplit("}", 1)[-1] in _CELL_FILLS),
        None,
    )
    properties = target._tc.get_or_add_tcPr()
    if fill is not None:
        replacement = copy.deepcopy(fill)
        existing = [child for child in properties if child.tag.rsplit("}", 1)[-1] in _CELL_FILLS]
        if existing:
            existing[0].addprevious(replacement)
            for child in existing:
                properties.remove(child)
        else:
            successor = next(
                (child for child in properties if child.tag.rsplit("}", 1)[-1] in ("headers", "extLst")),
                None,
            )
            if successor is None:
                properties.append(replacement)
            else:
                successor.addprevious(replacement)
    colour = None
    for paragraph in source.text_frame._txBody.findall(qn("a:p")):
        for run in paragraph.findall(qn("a:r")):
            colour = _run_fill_colour(run)
            if colour:
                break
        if colour:
            break
    if colour is None:
        return
    for paragraph in target.text_frame._txBody.findall(qn("a:p")):
        for run in paragraph.findall(qn("a:r")):
            _paint_run(run, colour)


def _merge_down(table: Any, row_index: int, column_index: int, header_rows: int, key: str) -> None:
    """Merge a cell with the one below it (the programme's same-day date cells).

    ``merge`` concatenates the spanned cells' text; the value belongs once, so
    it is rewritten after the merge.
    """
    body = list(table.rows)[header_rows:]
    if row_index >= len(body) - 1:
        raise ValueError(f"{key}: mergeWith next has no row below row {header_rows + row_index + 1}")
    origin = table.cell(header_rows + row_index, column_index)
    below = table.cell(header_rows + row_index + 1, column_index)
    text = origin.text
    origin.merge(below)
    _set_lines(origin.text_frame, _as_lines(text))


def _apply_cell_styles(
    prs: Any,
    table: Any,
    styles: list[tuple[int, int, dict[str, Any]]],
    key: str,
    header_rows: int,
    *,
    row_offset: int,
) -> None:
    """Resolve a page's cell styles against the deck.

    ``row_offset`` is 0 for an ordinary fill and the page's first body row for
    a paginated one: a page's styles name rows within the page.
    """
    for page_row, column_index, style in styles:
        row_index = row_offset + page_row
        if "mergeWith" in style:
            _merge_down(table, row_index, column_index, header_rows, key)
        if "fillFrom" in style:
            legend = _legend_cell(prs, style["fillFrom"], key)
            _copy_cell_style(legend, table.cell(header_rows + row_index, column_index))


def _table_is_rtl(table: Any) -> bool:
    properties = table._tbl.tblPr
    return properties is not None and properties.get("rtl") == "1"


def _place_cell_images(prs: Any, cell_images: dict[str, list[Any]], warnings: list[str]) -> None:
    """Lay image bytes over a table's cells, one per body row (the flag column).

    A key is ``slide<N>.<table name>.<column index>`` and its value the image
    for each body row, in order — ``null`` skips a row. A right-to-left table
    counts its columns from the right, as PowerPoint renders it. Leftovers are
    warned about, never silently dropped.
    """
    if not cell_images:
        return
    from PIL import Image
    from pptx.dml.color import RGBColor

    pending = {key: list(value) for key, value in cell_images.items()}
    for slide in prs.slides:
        for shape in slide.shapes:
            if not getattr(shape, "has_table", False):
                continue
            for key in [key for key in pending if _cell_image_table(key) == shape.name]:
                queue = list(pending.get(key) or [])
                parts = key.split(".")
                try:
                    column = int(parts[-1])
                except ValueError as error:
                    raise ValueError(f"{key}: the last segment is the column index") from error
                table = shape.table
                header_rows = _header_rows(table)
                body = list(table.rows)[header_rows:]
                if not body:
                    continue
                widths = [column.width for column in table.columns]
                if not 0 <= column < len(widths):
                    raise ValueError(f"{key}: the table has {len(widths)} columns")
                prototype_height = min(row.height for row in body)
                if _table_is_rtl(table):
                    left = shape.left + sum(widths) - sum(widths[: column + 1])
                else:
                    left = shape.left + sum(widths[:column])
                top = shape.top + sum(row.height for row in list(table.rows)[:header_rows])
                for row_object in body:
                    if not queue:
                        pending.pop(key, None)  # exhausted: later pages have nothing to place
                        break
                    blob = queue.pop(0)
                    if blob in (None, ""):
                        top += row_object.height
                        continue
                    box_width = widths[column] - 2 * _FLAG_PADDING
                    box_height = min(row_object.height, prototype_height) - 2 * _FLAG_PADDING
                    if box_width <= 0 or box_height <= 0:
                        top += row_object.height
                        continue
                    with Image.open(io.BytesIO(blob)) as image:
                        natural_width, natural_height = image.size
                    scale = min(box_width / natural_width, box_height / natural_height)
                    width, height = int(natural_width * scale), int(natural_height * scale)
                    picture = slide.shapes.add_picture(
                        io.BytesIO(blob),
                        left + (widths[column] - width) // 2,
                        top + (row_object.height - height) // 2,
                        width,
                        height,
                    )
                    picture.name = f"{shape.name} image row {body.index(row_object) + 1}"
                    picture.line.color.rgb = RGBColor(0xBF, 0xBF, 0xBF)
                    picture.line.width = 3175  # 0.25 pt
                    top += row_object.height
                if queue:
                    pending[key] = queue  # the next page of this table takes the rest
                else:
                    pending.pop(key, None)
            if not pending:
                return
    for key, queue in pending.items():
        left = sum(1 for item in queue if item not in (None, ""))
        if left:
            warnings.append(f"{key}: {left} image(s) had no row to sit on")


def _cell_image_table(key: str) -> str:
    """The table a cell-image key targets: ``slide1.جدول_19.1`` → ``جدول_19``.

    The slide number names where the table lives in the template; the images
    flow to **every page** of that table, in slide order, so a paginated
    report's flags keep up with their rows.
    """
    parts = key.split(".")
    return ".".join(parts[1:-1])


#: Space kept between a cell image and its cell's edges, in EMU (1 mm).
_FLAG_PADDING = 36000


def _duplicate_slide(prs: Any, source: Any, *, position: int) -> Any:
    """A copy of ``source`` at ``position``, artwork and formatting included.

    python-pptx has no slide copy. The new slide takes the same layout, loses
    the placeholders that layout would add, and receives deep copies of the
    source's shapes. A slide that references pictures or links cannot be
    copied this way and is refused rather than shipped with broken references.
    """
    tree = source.shapes._spTree
    for element in tree.iter():
        if any(str(key).startswith(_RELATIONSHIP_NS) for key in element.attrib):
            raise ValueError(
                "the template's slide carries pictures or links, which a page copy cannot take"
            )
    slide = prs.slides.add_slide(source.slide_layout)
    target = slide.shapes._spTree
    for shape in list(slide.shapes):
        target.remove(shape._element)
    for element in tree:
        if isinstance(element.tag, str) and element.tag.rsplit("}", 1)[-1] in ("nvGrpSpPr", "grpSpPr", "extLst"):
            continue
        target.insert_element_before(copy.deepcopy(element), "p:extLst")
    order = prs.slides._sldIdLst
    added = order[-1]
    order.remove(added)
    order.insert(position, added)
    return slide


def _text_width(text: str) -> float:
    total = 0.0
    for character in text:
        if character.isspace():
            total += _WIDTH_SPACE
        elif "A" <= character <= "Z":
            total += _WIDTH_UPPER
        elif character.isdigit():
            total += _WIDTH_DIGIT
        elif character.isascii():
            total += _WIDTH_LATIN
        elif "؀" <= character <= "ۿ":
            total += _WIDTH_ARABIC
        else:
            total += _WIDTH_OTHER
    return total


def _line_count(lines: list[str], width_points: float, size: float) -> int:
    usable = max(width_points * _WRAP_EFFICIENCY, 1.0)
    return sum(max(1, math.ceil(_text_width(line) * size / usable)) for line in lines)


def _body_size(table: Any, header_rows: int) -> float:
    """The template's own body text size in points; the step-down ladder starts here."""
    for row in list(table.rows)[header_rows:]:
        for cell in row.cells:
            for paragraph in cell.text_frame.paragraphs:
                for run in paragraph.runs:
                    if run.font.size is not None:
                        return run.font.size.pt
    return 12.0


def _size_ladder(body_size: float) -> list[float]:
    top = max(body_size, _MIN_CELL_POINTS)
    sizes = []
    step = top
    while step >= _MIN_CELL_POINTS:
        sizes.append(step)
        step -= 1.0
    return sizes or [max(body_size, 1.0)]


def _plan_rows(table: Any, rows: list[list[Any]], header_rows: int) -> list[dict[str, Any]]:
    """Each row's per-cell sizes and the EMU height it needs once stepped down."""
    widths = [
        max(column.width / _EMU_PER_PT - _CELL_INSET_POINTS, 1.0) for column in table.columns
    ]
    body = list(table.rows)[header_rows:]
    template_height = body[0].height if body else int(0.4 * _EMU_PER_INCH)
    text_height = template_height / _EMU_PER_PT - _CELL_INSET_POINTS
    ladder = _size_ladder(_body_size(table, header_rows))
    plans: list[dict[str, Any]] = []
    for row_values in rows:
        sizes: list[float] = []
        needed_points = 0.0
        for column_index in range(len(table.columns)):
            lines = _as_lines(row_values[column_index] if column_index < len(row_values) else "")
            width = widths[column_index] if column_index < len(widths) else 1.0
            chosen = ladder[-1]
            for candidate in ladder:
                chosen = candidate
                if _line_count(lines, width, candidate) * candidate * _LINE_HEIGHT <= text_height:
                    break
            sizes.append(chosen)
            needed_points = max(
                needed_points, _line_count(lines, width, chosen) * chosen * _LINE_HEIGHT + _CELL_INSET_POINTS
            )
        plans.append({"sizes": sizes, "height": max(template_height, round(needed_points * _EMU_PER_PT))})
    return plans


def _paginate(plans: list[dict[str, Any]], available_emu: int, per_page: int) -> list[list[int]]:
    """Split the rows into pages that fit the template's own table area."""
    pages: list[list[int]] = [[]]
    used = 0
    for index, plan in enumerate(plans):
        page = pages[-1]
        height = plan["height"]
        if page and (len(page) >= per_page or used + height > available_emu):
            pages.append([])
            page = pages[-1]
            used = 0
        page.append(index)
        used += height
    return pages


def _fill_table_paginated(
    slot: Any, spec: dict[str, Any], prs: Any, filled: list[str]
) -> int:
    """Clone the slide per page of rows and fill each page's table; return the page count.

    Rows are normalised to lists first (header mapping, as an ordinary table
    fill does), measured, then paginated: a page holds at most ``paginate``
    rows and fewer when the measured heights would run past the template's
    own table area; a row taller than a whole page gets a page of its own
    rather than being dropped. ``startNumber`` writes a continuing sequence
    into the first column, across real rows and the last page's blank ones.
    """
    table_shape = slot.shape
    table = table_shape.table
    header_rows = _header_rows(table)
    body_rows = len(list(table.rows)) - header_rows
    per_page = spec["paginate"]
    if per_page > body_rows:
        raise ValueError(
            f"{slot.key}: paginate is {per_page}, but the template's table holds {body_rows} body rows"
        )
    if not spec["rows"]:
        raise ValueError(f"{slot.key}: paginate.rows is empty")
    tree = slot.slide.shapes._spTree
    for element in tree.iter():
        if any(str(key).startswith(_RELATIONSHIP_NS) for key in element.attrib):
            raise ValueError(
                "the template's slide carries pictures or links, which a page copy cannot take; "
                "keep the paginated slide to tables and text"
            )

    headers = [cell.text.strip() for cell in table.rows[0].cells] if header_rows else []
    numbered: list[list[Any]] = []
    for row in spec["rows"]:
        if isinstance(row, dict):
            numbered.append([row.get(header, "") for header in headers])
        elif isinstance(row, (list, tuple)):
            numbered.append(list(row))
        else:
            numbered.append([row])

    plans = _plan_rows(table, numbered, header_rows)
    available = sum(row.height for row in list(table.rows)[header_rows:])
    prototype_height = list(table.rows)[header_rows].height if body_rows else int(0.4 * _EMU_PER_INCH)
    prototype_size = _body_size(table, header_rows)
    pages = _paginate(plans, available, per_page)

    slides = [slot.slide]
    source_index = prs.slides.index(slot.slide)
    for page_index in range(1, len(pages)):
        slides.append(_duplicate_slide(prs, slot.slide, position=source_index + page_index))

    start = spec.get("startNumber")
    next_number = start if start is not None else None
    shape_name = slot.shape.name
    for page_index, (slide, page) in enumerate(zip(slides, pages, strict=True)):
        shape = next(
            (candidate for candidate in slide.shapes if candidate.name == shape_name and candidate.has_table),
            None,
        )
        if shape is None:
            raise ValueError(f"the cloned page {page_index + 1} lost the table {shape_name!r}")
        page_rows: list[list[Any]] = []
        for row_index in page:
            row = list(numbered[row_index])
            if next_number is not None:
                row = [str(next_number), *row[1:]]
                next_number += 1
            page_rows.append(row)
        if page_index == len(pages) - 1:
            capacity = min(per_page, body_rows)
            used = sum(plans[row_index]["height"] for row_index in page)
            while len(page_rows) < capacity and used + prototype_height <= available:
                blank = [""] * len(table.columns)
                if next_number is not None:
                    blank[0] = str(next_number)
                    next_number += 1
                page_rows.append(blank)
                used += prototype_height

        _page_header_rows, _page_headers, page_styles = _write_table_rows(shape, page_rows, slot.key)
        page_table = shape.table
        if page_styles:
            _apply_cell_styles(prs, page_table, page_styles, slot.key, _header_rows(page_table), row_offset=0)
        body = list(page_table.rows)[header_rows:]
        for row_object, row_index in zip(body, page, strict=False):
            plan = plans[row_index]
            row_object.height = plan["height"]
            for cell, size in zip(row_object.cells, plan["sizes"], strict=False):
                if size < prototype_size:
                    for paragraph in cell.text_frame.paragraphs:
                        for run in paragraph.runs:
                            run.font.size = size * _EMU_PER_PT
        # Blank rows on the last page keep the template's own row height.
        for row_object in body[len(page):]:
            row_object.height = prototype_height
        shape.height = sum(row.height for row in page_table.rows)
        page_number = prs.slides.index(slide) + 1
        filled.append(f"slide{page_number}.{shape_name}")
    return len(pages)


def _replace_picture(slot: _Slot, blob: bytes) -> None:
    from pptx.oxml.ns import qn
    from pptx.shapes.placeholder import PicturePlaceholder

    stream = io.BytesIO(blob)
    try:
        if isinstance(slot.shape, PicturePlaceholder):
            slot.shape.insert_picture(stream)
            return
        image_part, relationship = slot.slide.part.get_or_add_image_part(stream)
        width, height = image_part.image.size
    except Exception as error:
        raise ValueError(f"{slot.key}: the supplied image could not be read ({error})") from error
    picture = slot.shape
    picture._element.blipFill.find(qn("a:blip")).set(qn("r:embed"), relationship)
    # Fill the frame without distorting the new picture.
    frame_ratio = picture.width / picture.height
    image_ratio = width / height
    crop_x = (1 - frame_ratio / image_ratio) / 2 if image_ratio > frame_ratio else 0
    crop_y = (1 - image_ratio / frame_ratio) / 2 if image_ratio < frame_ratio else 0
    picture.crop_left = picture.crop_right = crop_x
    picture.crop_top = picture.crop_bottom = crop_y


class _Values:
    """Fill values: exact keys, then case-insensitive, then a dotted path into objects."""

    def __init__(self, data: dict[str, Any]) -> None:
        self.data: dict[str, Any] = {}
        for key, value in data.items():
            match = _TAG_RE.fullmatch(str(key).strip())
            self.data[match.group(1) if match else str(key).strip()] = value
        self._folded = {key.casefold(): key for key in self.data}

    def key_for(self, key: str) -> str:
        return key if key in self.data else self._folded.get(key.casefold(), key.split(".", 1)[0])

    def lookup(self, key: str) -> tuple[bool, Any]:
        if key in self.data:
            return True, self.data[key]
        folded = self._folded.get(key.casefold())
        if folded is not None:
            return True, self.data[folded]
        current: Any = self.data
        for part in key.split("."):
            if isinstance(current, dict) and part in current:
                current = current[part]
            elif (
                isinstance(current, list)
                and re.fullmatch(r"-?\d+", part)
                and -len(current) <= int(part) < len(current)
            ):
                current = current[int(part)]
            else:
                return False, None
        return True, current


def _fill(
    prs: Any, request: dict[str, Any], images: dict[str, bytes], cell_images: dict[str, list[Any]] | None = None
) -> dict[str, Any]:
    """Apply data to tags and fields; say what was filled and what was not."""
    data = request.get("data")
    source = data if isinstance(data, dict) else {}
    merged = dict(source)
    source_values = _Values(source)
    for name, path in (request.get("placeholderMap") or {}).items():
        match = _TAG_RE.fullmatch(str(name).strip())
        merged[match.group(1) if match else str(name).strip()] = source_values.lookup(str(path))[1]
    # The node's title and subtitle fill {{title}} and {{subtitle}} unless data does.
    for name in ("title", "subtitle"):
        if request.get(name):
            merged.setdefault(name, request[name])
    values = _Values(merged)

    filled: list[str] = []
    used: set[str] = set()
    warnings: list[str] = []
    slots = _slots(prs)
    for slot in slots:
        if slot.role == "picture":
            if slot.key in images:
                _replace_picture(slot, images[slot.key])
                filled.append(slot.key)
            continue
        if slot.role == "chart":
            continue
        found, value = values.lookup(slot.key)
        if not found:
            continue
        used.add(values.key_for(slot.key))
        if slot.role == "table" and _table_spec(value, slot.key) is not None:
            continue  # a paginated fill runs after every other field is filled
        wrapper = _text_wrapper(value) if slot.role != "table" else None
        phrases: list[str] = []
        if wrapper is not None:
            phrases = [str(phrase) for phrase in (wrapper.get("emphasis") or []) if str(phrase).strip()]
            colour = _hex_colour(wrapper.get("colour"), f"{slot.key}: emphasis colour") if wrapper.get("colour") else None
            value = wrapper["value"]
        template_colour = _emphasis_colour_from_shape(slot.shape) if phrases else None
        if slot.role == "table":
            _fill_table(slot.shape, value, slot.key, prs.slide_height, prs)
        else:
            _set_lines(slot.shape.text_frame, _as_lines(value))
        if phrases:
            applied = colour or template_colour
            if applied:
                missing = _apply_emphasis(slot.shape.text_frame, phrases, applied)
            else:
                missing = phrases
                warnings.append(
                    f"{slot.key}: no emphasis colour — the template carries no emphasised run; pass colour"
                )
            warnings.extend(
                f"{slot.key}: the emphasis phrase {phrase!r} does not occur in the value; it was not applied"
                for phrase in missing
            )
        filled.append(slot.key)

    for number, slide in enumerate(prs.slides, 1):
        notes = slide.notes_slide.notes_text_frame if slide.has_notes_slide else None
        if notes is None:
            continue
        found, value = values.lookup(f"slide{number}.notes")
        if found:
            used.add(values.key_for(f"slide{number}.notes"))
            _set_lines(notes, _as_lines(value))
            filled.append(f"slide{number}.notes")

    used_before_tags = set(used)
    for slide in prs.slides:
        for frame in _text_frames(slide):
            _replace_tags(frame, values, used)
    filled.extend(sorted(used - used_before_tags))

    # Paginated tables last: every other slide is already filled under its
    # original number, and only now does cloning move them.
    pages: int | None = None
    for slot in slots:
        if slot.role != "table":
            continue
        found, value = values.lookup(slot.key)
        if not found:
            continue
        spec = _table_spec(value, slot.key)
        if spec is None:
            continue
        count = _fill_table_paginated(slot, spec, prs, filled)
        pages = (pages or 0) + count

    _place_cell_images(prs, cell_images or {}, warnings)

    unfilled: list[str] = []
    for slide in prs.slides:
        for frame in _text_frames(slide):
            for paragraph in frame.paragraphs:
                for match in _TAG_RE.finditer("".join(run.text for run in paragraph.runs)):
                    if match.group(1) not in unfilled:
                        unfilled.append(match.group(1))

    unused = sorted(key for key in values.data if key not in used and key not in {"title", "subtitle"})
    return {
        "filled": filled,
        "unfilled": unfilled,
        "unusedKeys": unused,
        "warnings": warnings,
        "pages": pages,
        "picturesKept": [slot.key for slot in slots if slot.role == "picture" and slot.key not in images],
        "chartsKept": [slot.key for slot in slots if slot.role == "chart"],
    }


# --- Generating slides -----------------------------------------------------------------


def _blank_deck() -> Any:
    """python-pptx's built-in deck, widened from 4:3 to 16:9."""
    from pptx.oxml.ns import qn

    prs = _pptx().Presentation()
    ratio = (16 / 9) / (prs.slide_width / prs.slide_height)
    prs.slide_width = int(prs.slide_height * 16 / 9)
    for holder in [prs.slide_master, *prs.slide_layouts]:
        for offset in holder._element.iter(qn("a:off")):
            offset.set("x", str(int(int(offset.get("x")) * ratio)))
        for extent in holder._element.iter(qn("a:ext")):
            if extent.get("cx"):
                extent.set("cx", str(int(int(extent.get("cx")) * ratio)))
    return prs


def _find_layout(prs: Any, name: str | None, *, wants: str) -> Any:
    """A layout by name, else the first with the placeholders this slide needs."""
    from pptx.enum.shapes import PP_PLACEHOLDER as PH

    layouts = list(prs.slide_layouts)
    if name:
        for layout in layouts:
            if layout.name.casefold() == name.casefold():
                return layout
    titles = {PH.TITLE, PH.CENTER_TITLE}
    bodies = {PH.BODY, PH.OBJECT}
    for layout in layouts:
        kinds = {shape.placeholder_format.type for shape in layout.placeholders}
        if not kinds & titles:
            continue
        if wants == "title" and PH.SUBTITLE in kinds:
            return layout
        if wants == "content" and kinds & bodies and PH.SUBTITLE not in kinds:
            return layout
        if wants == "title_only" and not kinds & (bodies | {PH.SUBTITLE, PH.PICTURE}):
            return layout
    return layouts[min(1, len(layouts) - 1)] if wants != "title" else layouts[0]


def _body_placeholder(slide: Any) -> Any:
    from pptx.enum.shapes import PP_PLACEHOLDER as PH

    for shape in slide.placeholders:
        if shape.placeholder_format.type in (PH.BODY, PH.OBJECT) and shape.has_text_frame:
            return shape
    return None


def _write_bullets(frame: Any, items: list[Any]) -> None:
    for index, item in enumerate(items):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        if isinstance(item, dict):
            paragraph.text = _scalar_text(item.get("text", ""))
            paragraph.level = max(0, min(int(item.get("level") or 0), 8))
        else:
            paragraph.text = _scalar_text(item)


def _drop_empty_placeholders(slide: Any) -> None:
    for shape in list(slide.placeholders):
        if shape.has_text_frame and not shape.text_frame.text.strip():
            element = shape._element
            element.getparent().remove(element)


def _add_table(slide: Any, prs: Any, headers: list[Any], rows: list[list[Any]]) -> None:
    from pptx.util import Inches

    columns = max([len(headers)] + [len(row) for row in rows] + [1])
    title = slide.shapes.title
    top = (title.top + title.height) if title is not None else Inches(1)
    margin = Inches(0.5)
    count = len(rows) + (1 if headers else 0) or 1
    frame = slide.shapes.add_table(
        count, columns, margin, top, prs.slide_width - 2 * margin, Inches(0.4) * count
    )
    table = frame.table
    table.first_row = bool(headers)
    all_rows = ([headers] if headers else []) + rows
    for row_index, row in enumerate(all_rows):
        for column_index in range(columns):
            cell_value = row[column_index] if column_index < len(row) else ""
            table.cell(row_index, column_index).text = _scalar_text(cell_value)


def _add_content_slide(prs: Any, spec: dict[str, Any]) -> Any:
    table_spec = spec.get("table")
    wants = "title_only" if table_spec and not (spec.get("bullets") or spec.get("body")) else "content"
    slide = prs.slides.add_slide(_find_layout(prs, spec.get("layout"), wants=wants))
    if slide.shapes.title is not None:
        slide.shapes.title.text = _scalar_text(spec.get("title", ""))
    body = _body_placeholder(slide)
    items = spec.get("bullets") or _as_lines(spec.get("body") or spec.get("text") or "")
    if body is not None and any(_scalar_text(item if not isinstance(item, dict) else item.get("text")).strip() for item in items):
        _write_bullets(body.text_frame, items)
    if isinstance(table_spec, dict):
        _add_table(slide, prs, list(table_spec.get("headers") or []), [list(row) for row in table_spec.get("rows") or []])
    elif isinstance(table_spec, list) and table_spec:
        _add_table(slide, prs, list(table_spec[0]), [list(row) for row in table_spec[1:]])
    if spec.get("notes"):
        slide.notes_slide.notes_text_frame.text = _scalar_text(spec["notes"])
    _drop_empty_placeholders(slide)
    return slide


def _paragraph_slides(text: str, title: str) -> list[dict[str, Any]]:
    paragraphs = [line.strip() for line in text.splitlines() if line.strip()]
    return [
        {
            "title": title if index == 0 else f"{title} ({index // _PARAGRAPHS_PER_SLIDE + 1})",
            "bullets": paragraphs[index : index + _PARAGRAPHS_PER_SLIDE],
        }
        for index in range(0, len(paragraphs), _PARAGRAPHS_PER_SLIDE)
    ]


def _table_from_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    headers = list(dict.fromkeys(key for record in records for key in record))
    return {"headers": headers, "rows": [[record.get(header, "") for header in headers] for record in records]}


def _slides_from_data(data: Any, title: str) -> list[dict[str, Any]]:
    """Reasonable slides for data that came without a slide spec."""
    if isinstance(data, str):
        return _paragraph_slides(data, title)
    if isinstance(data, list):
        if data and all(isinstance(item, dict) for item in data):
            return [{"title": title, "table": _table_from_records(data)}]
        return [{"title": title, "bullets": [_scalar_text(item) for item in data]}] if data else []
    if not isinstance(data, dict):
        return [] if data is None else [{"title": title, "bullets": [_scalar_text(data)]}]
    scalars: list[str] = []
    slides: list[dict[str, Any]] = []
    for key, value in data.items():
        heading = str(key).replace("_", " ").strip().capitalize()
        if isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
            slides.append({"title": heading, "table": _table_from_records(value)})
        elif isinstance(value, list):
            slides.append({"title": heading, "bullets": [_scalar_text(item) for item in value]})
        elif isinstance(value, dict):
            slides.append({"title": heading, "bullets": [f"{k}: {_scalar_text(v)}" for k, v in value.items()]})
        else:
            scalars.append(f"{heading}: {_scalar_text(value)}")
    if scalars:
        slides.insert(0, {"title": title, "bullets": scalars})
    return slides


def _move_slide(prs: Any, from_index: int, to_index: int) -> None:
    order = prs.slides._sldIdLst
    item = order[from_index]
    order.remove(item)
    order.insert(to_index, item)


def _style_generated(prs: Any, slides: list[Any], theme: str) -> None:
    from pptx.dml.color import RGBColor

    style = _THEMES.get(theme)
    if not style:
        return
    for slide in slides:
        title = slide.shapes.title
        for shape in slide.shapes:
            if not getattr(shape, "has_text_frame", False):
                continue
            for paragraph in shape.text_frame.paragraphs:
                for run in paragraph.runs:
                    run.font.name = style["font"]
                    if title is not None and shape.shape_id == title.shape_id:
                        run.font.color.rgb = RGBColor(*style["title"])
    if slides and style["accent"]:
        from pptx.enum.shapes import MSO_SHAPE
        from pptx.util import Inches

        band = slides[0].shapes.add_shape(
            MSO_SHAPE.RECTANGLE, 0, prs.slide_height - Inches(0.3), prs.slide_width, Inches(0.3)
        )
        band.fill.solid()
        band.fill.fore_color.rgb = RGBColor(*style["accent"])
        band.line.fill.background()


def _generate(prs: Any, request: dict[str, Any], *, add_title_slide: bool, styled: bool) -> int:
    title = _scalar_text(request.get("title") or "Report")
    subtitle = _scalar_text(request.get("subtitle") or "")
    specs = request.get("slides")
    data = request.get("data")
    if isinstance(specs, dict):
        specs = specs.get("slides") if isinstance(specs.get("slides"), list) else [specs]
    if not specs and isinstance(data, dict) and isinstance(data.get("slides"), list):
        specs = data["slides"]
    if not specs:
        specs = _slides_from_data(data, title)
    specs = [spec if isinstance(spec, dict) else {"title": "", "bullets": [_scalar_text(spec)]} for spec in specs or []]

    created: list[Any] = []
    if add_title_slide:
        cover = prs.slides.add_slide(_find_layout(prs, None, wants="title"))
        if cover.shapes.title is not None:
            cover.shapes.title.text = title
        for shape in cover.placeholders:
            if shape.placeholder_format.idx == 1 and shape.has_text_frame:
                shape.text_frame.text = subtitle
        _drop_empty_placeholders(cover)
        created.append(cover)
    first_content = len(prs.slides)
    for spec in specs:
        created.append(_add_content_slide(prs, spec))
    if request.get("includeSummarySlide") and len(specs) >= 2:
        headings = [_scalar_text(spec.get("title", "")).strip() for spec in specs]
        summary = _add_content_slide(
            prs,
            {
                "title": _scalar_text(request.get("summaryTitle") or "Contents"),
                "bullets": [heading for heading in headings if heading],
            },
        )
        created.append(summary)
        _move_slide(prs, len(prs.slides) - 1, first_content)
    if styled:
        _style_generated(prs, created, str(request.get("theme") or "default"))
    return len(specs)


# --- Rendering -------------------------------------------------------------------------


def _check_required(required: Any, prs: Any, filled: list[str]) -> None:
    """Refuse a fill that left a required field empty, naming the field.

    A hole on a protective brief is a safety problem, not a formatting
    choice: the caller asked for these fields to be filled, and a build
    that ships with the template's sample text still on the slide is worse
    than no build.
    """
    if not required:
        return
    if isinstance(required, str):
        required = [required]
    if not isinstance(required, list) or not all(isinstance(key, str) and key.strip() for key in required):
        raise ValueError("required must be a list of field keys, e.g. [\"slide1.Arrival\"]")
    required = [key.strip() for key in required]
    known = {slot.key for slot in _slots(prs)}
    unknown = [key for key in required if key not in known]
    if unknown:
        shown = ", ".join(sorted(known)[:8]) or "none"
        raise ValueError(
            f"required names field(s) the template does not have: {', '.join(unknown)} (fields: {shown})"
        )
    missing = [key for key in required if key not in filled]
    if missing:
        raise ValueError(
            f"required field(s) have no value: {', '.join(missing)}. "
            "Ask for them before the report is built; never leave the template's sample content on it"
        )


def render_presentation(
    request: dict[str, Any],
    template: bytes | None,
    images: dict[str, Any] | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Build a deck; return its bytes and a report of what happened.

    A fill that changed nothing, or left a ``{{tag}}`` behind, raises unless
    ``onMissing`` allows it, so a deck never leaves with sample content while
    the run reports success.
    """
    mode = str(request.get("mode") or "generate")
    # Resolved images arrive as the ``images`` argument (the service resolves
    # request["images"] first); a direct call may pass them in the request.
    given_images = {**(request.get("images") or {}), **(images or {})}
    # A list value fills a table's cells, one image per body row (VP-3);
    # anything else fills a picture slot.
    slot_images = {key: value for key, value in given_images.items() if not isinstance(value, list)}
    cell_images = {key: value for key, value in given_images.items() if isinstance(value, list)}
    report: dict[str, Any] = {
        "filled": [],
        "unfilled": [],
        "unusedKeys": [],
        "warnings": [],
        "pages": None,
        "picturesKept": [],
        "chartsKept": [],
    }
    if mode == "fill_template" and template is None:
        raise ValueError("mode fill_template needs a template: wire a PowerPoint Template node or select a file")
    prs = _open(template) if template is not None else _blank_deck()

    if template is not None:
        if mode == "fill_template" and not len(prs.slides):
            raise ValueError("the template has no slides to fill; use mode hybrid to add slides from its layouts")
        if len(prs.slides):
            data = request.get("data")
            if mode == "fill_template" and not isinstance(data, dict):
                raise ValueError(
                    "fill_template needs data as a JSON object of field to value, got "
                    f"{type(data).__name__}. Inspect the template and let an LLM with outputSchema produce it"
                )
            report = _fill(prs, request, slot_images, cell_images)
            if mode == "fill_template" and not report["filled"]:
                fields = inspect_presentation(template, field_mode="all")["fields"]
                known = ", ".join(field["key"] for field in fields[:12]) or "none"
                given = ", ".join(report["unusedKeys"][:12]) or "none"
                raise ValueError(
                    f"nothing was filled: the data keys ({given}) match no field of the template ({known})"
                )
            if mode == "fill_template":
                _check_required(request.get("required"), prs, report["filled"])
    if report["unfilled"]:
        on_missing = str(request.get("onMissing") or "fail").lower()
        tags = ", ".join(f"{{{{{tag}}}}}" for tag in report["unfilled"])
        if on_missing == "fail":
            raise ValueError(f"the template still has unfilled tags: {tags}. Give them values or set onMissing to keep")
        if on_missing == "blank":
            blank = {tag: "" for tag in report["unfilled"]}
            for slide in prs.slides:
                for frame in _text_frames(slide):
                    _replace_tags(frame, _Values(blank), set())

    if mode in {"generate", "hybrid"}:
        had_slides = len(prs.slides) > 0
        _generate(prs, request, add_title_slide=not had_slides, styled=template is None)
    if not len(prs.slides):
        raise ValueError("the deck has no slides: give the node slides or data to build them from")

    output = io.BytesIO()
    prs.save(output)
    return output.getvalue(), {**report, "slideCount": len(prs.slides)}


# --- Where the bytes come from and go to -----------------------------------------------

LoadFile = Callable[[str], Awaitable[bytes]]
SaveFile = Callable[[str, bytes, str], Awaitable[dict[str, Any]]]
FetchUrl = Callable[[str, int], Awaitable[bytes]]
_FETCH_TIMEOUT_S = 30


async def _fetch_url(url: str, limit: int) -> bytes:
    """Download a template or image over HTTP(S). Stdlib, as the engine has no HTTP client."""
    if not url.lower().startswith(("http://", "https://")):
        raise ValueError(f"only http and https URLs can be fetched, got {url[:60]!r}")

    def read() -> bytes:
        request = urllib.request.Request(url, headers={"User-Agent": "XFlows/1.0"})
        try:
            with urllib.request.urlopen(request, timeout=_FETCH_TIMEOUT_S) as response:  # noqa: S310
                content = response.read(limit + 1)
        except urllib.error.HTTPError as error:
            raise HttpStatusError(error.code, f"HTTP {error.code} fetching {url[:120]}") from error
        if len(content) > limit:
            raise ValueError(f"{url[:120]} is larger than the {limit // 1048576} MB limit")
        return content

    return await asyncio.to_thread(read)


def _decode_base64(data: str, what: str) -> bytes:
    cleaned = _DATA_URI_RE.sub("", data.strip())
    try:
        return base64.b64decode(cleaned, validate=False)
    except (binascii.Error, ValueError) as error:
        raise ValueError(f"{what} is not valid base64: {error}") from error


def _safe_file_name(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", name).strip(" .") or "report"
    return cleaned if cleaned.lower().endswith(".pptx") else f"{cleaned}.pptx"


class PresentationService:
    """The presentation seams, given how a process reaches stored files.

    The API reads its store directly and the worker goes through the internal
    file endpoints; both render with the same code, so a run behaves the same
    on either path.
    """

    def __init__(
        self,
        *,
        load_file: LoadFile,
        save_file: SaveFile,
        fetch_url: FetchUrl = _fetch_url,
        inline_limit_bytes: int | None = None,
    ) -> None:
        self._load_file = load_file
        self._save_file = save_file
        self._fetch_url = fetch_url
        self._inline_limit = inline_limit_bytes

    async def _template_bytes(self, template: dict[str, Any]) -> bytes:
        source = str(template.get("source") or "")
        if source == "project":
            return await self._load_file(str(template.get("id") or ""))
        if source == "url":
            return await self._fetch_url(str(template.get("url") or ""), MAX_TEMPLATE_BYTES)
        if source == "base64":
            return _decode_base64(str(template.get("data") or ""), "the template")
        raise ValueError(f"unknown template source {source!r}")

    async def _image_bytes(self, reference: str, key: str) -> bytes:
        reference = reference.strip()
        if reference.startswith("flag://"):
            from . import countries

            try:
                return countries.flag_bytes(reference.removeprefix("flag://"))
            except FileNotFoundError as error:
                raise ValueError(f"the image for {key}: {error}") from None
        if reference.startswith(("http://", "https://")):
            return await self._fetch_url(reference, MAX_IMAGE_BYTES)
        if reference.startswith("file_"):
            return await self._load_file(reference)
        return _decode_base64(reference, f"the image for {key}")

    async def inspect(self, request: dict[str, Any]) -> dict[str, Any]:
        template = request.get("template")
        if not isinstance(template, dict):
            raise ValueError("no template to inspect")
        data = await self._template_bytes(template)
        result = await asyncio.to_thread(
            inspect_presentation,
            data,
            max_slides=max(1, int(request.get("maxSlides") or 50)),
            field_mode=str(request.get("fields") or "auto"),
        )
        return {**result, "templateSource": template.get("source")}

    async def generate(self, request: dict[str, Any]) -> dict[str, Any]:
        template = request.get("template")
        data = await self._template_bytes(template) if isinstance(template, dict) else None

        async def resolve(value: Any, key: str) -> Any:
            if isinstance(value, list):
                return [await resolve(item, f"{key}[{index}]") for index, item in enumerate(value)]
            if not value:
                return None
            return await self._image_bytes(str(value), key)

        images = {
            str(key): await resolve(value, str(key))
            for key, value in (request.get("images") or {}).items()
            if value
        }
        content, report = await asyncio.to_thread(render_presentation, request, data, images)

        file_name = _safe_file_name(str(request.get("fileName") or "report.pptx"))
        output = str(request.get("output") or "url")
        result: dict[str, Any] = {
            "fileName": file_name,
            "mimeType": MIME_PPTX,
            "sizeBytes": len(content),
            **report,
        }
        warnings = [
            *report.get("warnings", []),
            *(f"{key} still shows the template's picture; replace it with the images param" for key in report.get("picturesKept", [])),
            *(f"{key} still shows the template's chart data" for key in report.get("chartsKept", [])),
        ]
        if warnings:
            result["warnings"] = warnings
        if output == "url":
            stored = await self._save_file(file_name, content, MIME_PPTX)
            result["fileId"] = stored.get("id")
            result["url"] = stored.get("url")
        elif output == "base64":
            if self._inline_limit is not None and len(content) > self._inline_limit:
                raise ValueError(
                    f"the deck is {len(content) / 1048576:.1f} MB, too large to return inline through a workflow; "
                    "set output to url to store it and return a download link"
                )
            result["base64"] = base64.b64encode(content).decode("ascii")
        return result
