"""Reading an Excel workbook into records (VP-1: Spreadsheet Read).

A workbook is read the way a person reads it: the header row is found by its
**labels**, never by position, so the organisers of a conference can move
columns between spreadsheets without breaking the workflows that read them.
Every cell is normalised to what a workflow prints — dates to ISO-8601, times
to ``HH:MM``, "غير محدد" and friends to ``null`` — and every record keeps the
sheet's own row number, which is the stable key a report's ``include`` and
``overrides`` address.

Nothing is ever filled in: a value that is not in the sheet stays ``null``,
and a sheet whose header cannot be found fails with a message that says what
was looked for. openpyxl is imported lazily, like python-pptx: the engine
package has no required dependencies.
"""

from __future__ import annotations

import io
import re
import zipfile
from datetime import date, datetime, time
from typing import Any

#: A sheet longer than this is not an attendance list; raise maxRows or narrow the sheet.
DEFAULT_MAX_ROWS = 300
#: Hard ceiling, so a workflow cannot be tricked into reading a whole ledger.
ABSOLUTE_MAX_ROWS = 5000

#: How far down the header row may sit. A reference sheet keeps a summary block above it.
HEADER_SCAN_ROWS = 40

#: Values that mean "not known yet". They read as null, so a report prints its own
#: "غير محدد" and the gap is counted as one.
UNKNOWN_MARKERS = frozenset({
    "غير محدد", "غيرمحدد", "-", "—", "–", "n/a", "na", "tbd", "tba", "#n/a", "null", "none",
})

MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024

_EXCEL_MAIN = "spreadsheetml"


class SpreadsheetError(ValueError):
    """A workbook that cannot be read, phrased for the person who supplied it."""


def _openpyxl() -> Any:
    try:
        import openpyxl
    except ImportError as error:
        from .errors import NodeError

        raise NodeError("openpyxl is not installed in this service", retryable=False) from error
    return openpyxl


def _label(value: Any) -> str:
    """A cell as a header label: casefolded, NBSP → space, whitespace collapsed."""
    if value is None:
        return ""
    return " ".join(str(value).replace("\xa0", " ").split()).casefold()


def _column_letter(index: int) -> str:
    letters = ""
    index += 1
    while index:
        index, remainder = divmod(index - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def _guard_workbook(data: bytes) -> None:
    """The Office-archive guards: a zip, a spreadsheet, and no zip bomb."""
    buffer = io.BytesIO(data)
    if not zipfile.is_zipfile(buffer):
        raise SpreadsheetError("that file is not an Excel workbook (.xlsx); open it and save it as one")
    with zipfile.ZipFile(buffer) as archive:
        try:
            types = archive.read("[Content_Types].xml").decode("utf-8", errors="replace")
        except KeyError as error:
            raise SpreadsheetError("that file is not an Excel workbook (no content types)") from error
        if _EXCEL_MAIN not in types:
            raise SpreadsheetError("that file is not an Excel workbook; check its extension")
        expanded = sum(info.file_size for info in archive.infolist())
    if expanded > MAX_UNCOMPRESSED_BYTES:
        raise SpreadsheetError(
            f"the workbook expands to {expanded // (1024 * 1024)} MB, over the "
            f"{MAX_UNCOMPRESSED_BYTES // (1024 * 1024)} MB limit"
        )


def _clean_text(value: str) -> str:
    """NBSP → space, trailing whitespace dropped, interior lines kept."""
    return value.replace("\xa0", " ").strip()


def _normalise(value: Any) -> Any:
    """One cell as a record field; unknown markers and empties become null."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, time):
        return value.strftime("%H:%M")
    if isinstance(value, (int, float, bool)):
        return value
    if isinstance(value, str):
        text = _clean_text(value)
        if not text or text.casefold() in UNKNOWN_MARKERS:
            return None
        return text
    return _clean_text(str(value)) or None


def _parse_synonyms(raw: Any) -> dict[str, list[str]]:
    """The ``synonyms`` param: ``{field: [labels]}``, labels normalised."""
    if raw in (None, ""):
        return {}
    if isinstance(raw, str):
        import json

        try:
            raw = json.loads(raw)
        except ValueError as error:
            raise SpreadsheetError(f"synonyms is not valid JSON ({error})") from error
    if not isinstance(raw, dict):
        raise SpreadsheetError("synonyms must be a JSON object of field to header labels")
    synonyms: dict[str, list[str]] = {}
    for field, labels in raw.items():
        if isinstance(labels, str):
            labels = [labels]
        if not isinstance(labels, (list, tuple)) or not labels:
            raise SpreadsheetError(f"synonyms.{field} must be a list of header labels")
        cleaned = [_label(label) for label in labels if _label(label)]
        if cleaned:
            synonyms[str(field).strip()] = cleaned
    return synonyms


def _resolve_header(
    rows: list[tuple[Any, ...]], synonyms: dict[str, list[str]]
) -> tuple[int, dict[str, int]] | None:
    """The header row and each field's column, found by label.

    A row is the header when at least two distinct fields from the synonym
    table have their labels in it (one label is not a header, it is a title).
    Without synonyms, the first row with two or more non-empty cells is the
    header, and its labels become the field keys.
    """
    for index, row in enumerate(rows[:HEADER_SCAN_ROWS]):
        labels = [_label(value) for value in row]
        if synonyms:
            columns: dict[str, int] = {}
            for field, candidates in synonyms.items():
                for candidate in candidates:
                    if candidate in labels:
                        columns[field] = labels.index(candidate)
                        break
            if len(columns) >= 2:
                return index, columns
            continue
        filled = [position for position, label in enumerate(labels) if label]
        if len(filled) >= 2:
            return index, {labels[position]: position for position in filled}
    return None


def _visible_sheets(workbook: Any) -> list[Any]:
    return [sheet for sheet in workbook.worksheets if getattr(sheet, "sheet_state", "visible") == "visible"]


def _pick_sheet(workbook: Any, requested: str) -> Any:
    sheets = _visible_sheets(workbook)
    if not sheets:
        raise SpreadsheetError("the workbook has no visible sheet")
    if not requested:
        return sheets[0]
    if re.fullmatch(r"\d+", requested):
        index = int(requested)
        if not 1 <= index <= len(sheets):
            raise SpreadsheetError(
                f"sheet {index} does not exist; the workbook has {len(sheets)} visible sheet(s)"
            )
        return sheets[index - 1]
    for sheet in sheets:
        if sheet.title.strip().casefold() == requested.strip().casefold():
            return sheet
    names = ", ".join(sheet.title for sheet in sheets[:8])
    raise SpreadsheetError(f"no sheet named {requested!r}; the workbook has: {names}")


def _resolve_columns_param(
    columns: Any,
    synonyms: dict[str, list[str]],
    resolved: dict[str, int],
    header_labels: list[str],
) -> dict[str, int]:
    """Restrict the output to the requested keys, when the param asks for it.

    ``columns`` names **field keys** (synonym names, or header labels when no
    synonyms are given). A requested key that resolved to nothing is an error,
    not a silent drop: the workflow asked to read it.
    """
    if columns in (None, ""):
        return resolved
    if isinstance(columns, str):
        import json

        try:
            columns = json.loads(columns)
        except ValueError as error:
            raise SpreadsheetError(f"columns is not valid JSON ({error})") from error
    if not isinstance(columns, (list, tuple)):
        raise SpreadsheetError("columns must be a JSON array of field keys")
    keys = [str(key).strip() for key in columns if str(key).strip()]
    if not keys:
        return resolved
    folded = {field.casefold(): field for field in resolved}
    chosen: dict[str, int] = {}
    for key in keys:
        field = folded.get(key.casefold())
        if field is None:
            if synonyms:
                raise SpreadsheetError(f"column {key!r} is not a field of synonyms")
            known = ", ".join(sorted(header_labels)[:8]) or "none"
            raise SpreadsheetError(f"column {key!r} is not a header of this sheet (headers: {known})")
        chosen[field] = resolved[field]
    return chosen


def coerce_max_rows(raw: Any) -> int:
    """The row ceiling: a positive integer, at most ``ABSOLUTE_MAX_ROWS``."""
    try:
        value = int(raw if raw not in (None, "") else DEFAULT_MAX_ROWS)
    except (TypeError, ValueError) as error:
        raise SpreadsheetError(f"maxRows must be an integer, got {raw!r}") from error
    if value < 1:
        raise SpreadsheetError(f"maxRows must be at least 1, got {value}")
    if value > ABSOLUTE_MAX_ROWS:
        raise SpreadsheetError(f"maxRows is at most {ABSOLUTE_MAX_ROWS}, got {value}")
    return value


def read_spreadsheet(data: bytes, request: dict[str, Any]) -> dict[str, Any]:
    """Find the header in a workbook and return one normalised record per row."""
    _guard_workbook(data)
    openpyxl = _openpyxl()
    try:
        workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except SpreadsheetError:
        raise
    except Exception as error:  # openpyxl raises many exception types on damaged files
        raise SpreadsheetError(f"that file could not be opened as an Excel workbook ({error})") from error
    try:
        sheet = _pick_sheet(workbook, str(request.get("sheet") or ""))
        rows = [tuple(row) for row in sheet.iter_rows(values_only=True)]
    finally:
        workbook.close()

    header_param = str(request.get("headerRow") or "auto").strip().lower()
    synonyms = _parse_synonyms(request.get("synonyms"))
    if header_param == "none":
        header_index = -1
        columns = {(_column_letter(position)): position for position in range(len(rows[0]) if rows else 0)}
    elif re.fullmatch(r"\d+", header_param):
        header_index = int(header_param) - 1
        if not 0 <= header_index < len(rows):
            raise SpreadsheetError(f"headerRow {header_param} is not a row of this sheet")
        columns = {(_label(value) or _column_letter(position)): position for position, value in enumerate(rows[header_index]) if _label(value)}
    else:
        found = _resolve_header(rows, synonyms)
        if found is None:
            wanted = ", ".join(sorted({label for labels in synonyms.values() for label in labels})) or "two filled cells"
            raise SpreadsheetError(f"no header row was found in the first {HEADER_SCAN_ROWS} rows (looked for: {wanted})")
        header_index, columns = found

    columns = _resolve_columns_param(
        request.get("columns"), synonyms, columns, [_label(value) for value in rows[header_index]] if header_index >= 0 else []
    )
    if not columns:
        raise SpreadsheetError("no columns to read; give synonyms or check the sheet")

    max_rows = coerce_max_rows(request.get("maxRows"))

    records: list[dict[str, Any]] = []
    start = header_index + 1
    for offset, row in enumerate(rows[start:]):
        values = {}
        for field, position in columns.items():
            cell = row[position] if position < len(row) else None
            values[field] = _normalise(cell)
        if all(value is None for value in values.values()):
            # The list runs to the first row with no value in any mapped
            # column: blank separators and the summary/total rows under it
            # are not records.
            break
        if len(records) >= max_rows:
            raise SpreadsheetError(
                f"the sheet lists more than {max_rows} rows; raise maxRows (at most "
                f"{ABSOLUTE_MAX_ROWS}) or narrow the sheet"
            )
        record: dict[str, Any] = {"row": start + offset + 1}
        record.update(values)
        records.append(record)

    result: dict[str, Any] = {
        "sheet": sheet.title,
        "headerRow": header_index + 1 if header_index >= 0 else None,
        "columns": [{"key": key, "letter": _column_letter(position)} for key, position in sorted(columns.items(), key=lambda item: item[1])],
        "records": records,
        "rowCount": len(records),
    }
    if str(request.get("output") or "json").strip().lower() == "text":
        keys = [column["key"] for column in result["columns"]]
        lines = [" | ".join(keys)]
        for record in records:
            lines.append(" | ".join("" if record.get(key) is None else str(record.get(key)) for key in keys))
        result["text"] = "\n".join(lines)
    return result
