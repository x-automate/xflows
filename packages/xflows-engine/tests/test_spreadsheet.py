"""VP-1: Spreadsheet Read (TC-VP1-01 .. TC-VP1-09).

The workbook is built in the test, in openpyxl, the way the attendance sheet
is messy: a summary block above the list, columns moved from the reference
order, a five-person name cell, a shifted row, a free-text date, and "غير
محدد" where a value is not known yet.
"""

from __future__ import annotations

import base64
import io
import unittest
import zipfile
from datetime import datetime, time

from xflows_engine.context import NodeExecutionContext
from xflows_engine.errors import NodeError
from xflows_engine.executors.spreadsheet import SpreadsheetReadExecutor
from xflows_engine.spreadsheets import SpreadsheetError, read_spreadsheet

try:
    from openpyxl import Workbook
except ImportError:  # pragma: no cover - openpyxl is optional for the engine
    Workbook = None  # type: ignore[assignment]


ATTENDANCE_SYNONYMS = {
    "country": ["country", "الدولة"],
    "guestName": ["name", "guest name", "الاسم"],
    "position": ["المنصب", "position"],
    "level": ["rank", "المستوى"],
    "arrivalDate": ["تاريخ الوصول", "arrival date"],
    "arrivalTime": ["التوقيت", "time"],
    "hotel": ["hotel information", "اسم الفندق", "مقر الإقامة"],
    "agency": ["guest responsible party", "الجهة"],
    "status": ["الحالة", "status"],
}


def workbook_bytes() -> bytes:
    """An attendance-shaped sheet: summary rows above the header, messy rows below."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Delegations"
    sheet["B2"] = "Summary block"
    sheet["C2"] = "not part of the list"
    sheet["B3"] = "still the preamble"
    # Row 5 is the header — in an order different from the synonyms' first labels.
    headers = ["م", "الدولة", "الاسم", "المنصب", "المستوى", "تاريخ الوصول", "التوقيت", "اسم الفندق", "الجهة", "الحالة"]
    for column, header in enumerate(headers, start=1):
        sheet.cell(row=5, column=column, value=header)
    rows = [
        ["1", "Germany", "Gen. Klaus Wagner, Commander-in-Chief", "وزير الداخلية", "A-speaker", datetime(2026, 11, 16, 13, 0), time(13, 0), "Palace\n1 suite", "Dubai Police", None],
        ["2", "tajikstan", "Emomali Rahmon", "رئيس", "B", "غير محدد", None, "غير محدد", "على نفقة الضيف", None],
        ["3", "Korea", None, "المدير العام لشرطة كوريا", "A", None, None, "Hilton", None, None],
        ["4", None, "Row 4 lists five people:\n• One\n• Two\n• Three\n• Four\n• Five", None, None, None, None, None, None, None],
        ["5", "UNODC", "Ghada Waly", "المديرة التنفيذية", "C", None, None, None, None, None],
        None,  # a blank row: the list ends here
        ["total", "43 delegations", "costs", None, None, None, None, None, None, None],
    ]
    for index, row in enumerate(rows, start=6):
        if row is None:
            continue
        for column, value in enumerate(row, start=1):
            sheet.cell(row=index, column=column, value=value)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def request(**overrides: object) -> dict[str, object]:
    return {"synonyms": ATTENDANCE_SYNONYMS, **overrides}


async def load_file(file_id: str) -> bytes:
    """The seam the executor tests share: any file id reads the workbook."""
    return workbook_bytes()


def context(load_file=None) -> NodeExecutionContext:
    async def llm_chat(*args, **kwargs):
        return {"content": ""}

    async def http(method: str, url: str) -> str:
        return ""

    return NodeExecutionContext(
        run_id="run_1", trace_id=None, user_input="", llm_chat=llm_chat, http_request=http,
        runtime_config={}, load_file=load_file,
    )


def node(**params: object) -> dict:
    return {"id": "sheet", "componentId": "SpreadsheetRead", "params": params}


async def run_node(params: dict, payload: dict, load_file=None):
    return await SpreadsheetReadExecutor().execute(node(**params), payload, context(load_file))


@unittest.skipIf(Workbook is None, "openpyxl is not installed")
class ReadingTests(unittest.TestCase):
    # TC-VP1-01
    def test_header_found_by_label_with_columns_moved(self) -> None:
        result = read_spreadsheet(workbook_bytes(), request())
        self.assertEqual(result["sheet"], "Delegations")
        self.assertEqual(result["headerRow"], 5)
        keys = {column["key"] for column in result["columns"]}
        self.assertEqual(
            keys, {"country", "guestName", "position", "level", "arrivalDate", "arrivalTime", "hotel", "agency", "status"}
        )
        self.assertEqual(result["rowCount"], 5)  # the blank row ends the list; the totals row is not read

    def test_column_letters_reported(self) -> None:
        result = read_spreadsheet(workbook_bytes(), request(columns=["country", "status"]))
        letters = {column["key"]: column["letter"] for column in result["columns"]}
        self.assertEqual(letters, {"country": "B", "status": "J"})

    # TC-VP1-02
    def test_fallback_detection_without_synonyms(self) -> None:
        result = read_spreadsheet(workbook_bytes(), {"synonyms": None})
        self.assertEqual(result["headerRow"], 2)  # the first row with two filled cells
        self.assertIn("summary block", result["records"][0])
        with self.assertRaisesRegex(SpreadsheetError, "not a field of synonyms"):
            read_spreadsheet(workbook_bytes(), request(columns=["nope"]))
    # TC-VP1-03
    def test_cell_normalisation(self) -> None:
        result = read_spreadsheet(workbook_bytes(), request())
        germany, tajikistan, korea, _multi, _unodc = result["records"]
        self.assertEqual(germany["arrivalDate"], "2026-11-16T13:00:00")
        self.assertEqual(germany["arrivalTime"], "13:00")
        self.assertEqual(germany["agency"], "Dubai Police")  # renaming stays a workflow lookup
        self.assertIsNone(germany["status"])
        self.assertIsNone(tajikistan["arrivalDate"])  # "غير محدد" reads as null
        self.assertIsNone(tajikistan["hotel"])
        self.assertEqual(tajikistan["level"], "B")  # "B" stays a letter; trimming is the workflow's job
        self.assertIsNone(korea["guestName"])  # a blank name stays blank

    def test_multiline_cells_keep_their_lines(self) -> None:
        result = read_spreadsheet(workbook_bytes(), request())
        germany = result["records"][0]
        self.assertEqual(germany["hotel"], "Palace\n1 suite")

    # TC-VP1-04
    def test_records_keyed_by_sheet_row(self) -> None:
        result = read_spreadsheet(workbook_bytes(), request())
        self.assertEqual([record["row"] for record in result["records"]], [6, 7, 8, 9, 10])

    # TC-VP1-05
    def test_stops_after_the_list(self) -> None:
        result = read_spreadsheet(workbook_bytes(), request())
        self.assertEqual(result["rowCount"], 5)  # the blank row ends the list; totals after it are not read

    def test_text_output_is_a_table(self) -> None:
        result = read_spreadsheet(workbook_bytes(), request(columns=["country", "level"], output="text"))
        lines = result["text"].splitlines()
        self.assertEqual(lines[0], "country | level")
        self.assertEqual(lines[1], "Germany | A-speaker")

    # TC-VP1-06
    def test_row_limit_refuses(self) -> None:
        with self.assertRaisesRegex(SpreadsheetError, r"more than 2 rows; raise maxRows"):
            read_spreadsheet(workbook_bytes(), request(maxRows=2))

    def test_max_rows_ceiling(self) -> None:
        with self.assertRaisesRegex(SpreadsheetError, "maxRows is at most 5000"):
            read_spreadsheet(workbook_bytes(), request(maxRows=999999))

    # TC-VP1-07
    def test_guards(self) -> None:
        with self.assertRaisesRegex(SpreadsheetError, "not an Excel workbook"):
            read_spreadsheet(b"just text", request())
        with self.assertRaisesRegex(SpreadsheetError, "not an Excel workbook"):
            read_spreadsheet(b"PK\x03\x04" + b"\x00" * 64, request())
        with self.assertRaisesRegex(SpreadsheetError, "no header row was found"):
            workbook = Workbook()
            workbook.active["A1"] = "nothing here"
            buffer = io.BytesIO()
            workbook.save(buffer)
            read_spreadsheet(buffer.getvalue(), request())
        with self.assertRaisesRegex(SpreadsheetError, "no sheet named 'Missing'"):
            read_spreadsheet(workbook_bytes(), request(sheet="Missing"))
        with self.assertRaisesRegex(SpreadsheetError, "synonyms is not valid JSON"):
            read_spreadsheet(workbook_bytes(), request(synonyms="{bad"))
        with self.assertRaisesRegex(SpreadsheetError, "over the 200 MB limit"):
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                archive.writestr("[Content_Types].xml", "spreadsheetml")
                archive.writestr("xl/workbook.xml", b"0" * (200 * 1024 * 1024 + 1))
            read_spreadsheet(buffer.getvalue(), request())

    # TC-VP1-08
    def test_data_only(self) -> None:
        """Cells are read as stored values: a formula reads its cached value, or null."""
        workbook = Workbook()
        sheet = workbook.active
        sheet["A1"] = "value"
        sheet["B1"] = "extra"
        sheet["A2"] = "=1+1"  # a formula with no cached value (Excel caches on save)
        sheet["B2"] = "kept"
        buffer = io.BytesIO()
        workbook.save(buffer)
        result = read_spreadsheet(buffer.getvalue(), request(headerRow="1", synonyms=None))
        self.assertIsNone(result["records"][0]["value"])  # the uncached formula reads as null
        self.assertEqual(result["records"][0]["extra"], "kept")  # the rest of the row still reads

    def test_explicit_header_row(self) -> None:
        result = read_spreadsheet(workbook_bytes(), request(headerRow="5", synonyms=None))
        self.assertEqual(result["headerRow"], 5)
        self.assertIn("الدولة", result["records"][0])


@unittest.skipIf(Workbook is None, "openpyxl is not installed")
class ExecutorTests(unittest.IsolatedAsyncioTestCase):
    async def test_project_source_loads_through_the_seam(self) -> None:
        async def load_file(file_id: str) -> bytes:
            self.assertEqual(file_id, "file_attendance")
            return workbook_bytes()

        result = await run_node(
            {"fileId": "file_attendance", "synonyms": ATTENDANCE_SYNONYMS}, {"value": ""}, load_file
        )
        self.assertEqual(result.value["rowCount"], 5)
        self.assertEqual(result.metadata["spreadsheetRead"], {"sheet": "Delegations", "headerRow": 5, "rowCount": 5})

    async def test_upstream_source_takes_a_file_reference(self) -> None:
        result = await run_node(
            {"source": "upstream", "synonyms": ATTENDANCE_SYNONYMS}, {"value": "file_from_upstream"}, load_file
        )
        self.assertEqual(result.value["rowCount"], 5)

    async def test_upstream_value_that_is_not_a_file_reference_fails(self) -> None:
        with self.assertRaisesRegex(ValueError, "not a file reference"):
            await run_node({"source": "upstream"}, {"value": '{"sheet": 1}'}, load_file)

    async def test_base64_source(self) -> None:
        result = await run_node(
            {"source": "base64", "fileBase64": base64.b64encode(workbook_bytes()).decode("ascii"), "synonyms": ATTENDANCE_SYNONYMS},
            {"value": ""},
        )
        self.assertEqual(result.value["rowCount"], 5)

    async def test_missing_file_and_seam_fail_clearly(self) -> None:
        with self.assertRaisesRegex(ValueError, "no file selected"):
            await run_node({}, {"value": ""}, load_file)
        with self.assertRaisesRegex(RuntimeError, "needs a load_file seam"):
            await run_node({"fileId": "file_x"}, {"value": ""})

    async def test_bad_params_fail(self) -> None:
        with self.assertRaisesRegex(ValueError, "synonyms is not valid JSON"):
            await run_node({"fileId": "file_x", "synonyms": "{bad"}, {"value": ""}, load_file)
        with self.assertRaisesRegex(ValueError, "maxRows must be an integer"):
            await run_node({"fileId": "file_x", "maxRows": "two"}, {"value": ""}, load_file)
        with self.assertRaisesRegex(ValueError, "source must be"):
            await run_node({"source": "url"}, {"value": ""}, load_file)

    # TC-VP1-09
    async def test_registered_in_default_registry(self) -> None:
        from xflows_engine import create_default_registry

        async def load_file(file_id: str) -> bytes:
            return workbook_bytes()

        result = await create_default_registry().dispatch(
            node=node(fileId="file_x", synonyms=ATTENDANCE_SYNONYMS),
            input_payload={"value": ""},
            context=context(load_file),
        )
        self.assertEqual(result["value"]["rowCount"], 5)

    async def test_openpyxl_missing_is_a_node_error(self) -> None:
        """Without the dependency the failure names the service, not a traceback."""
        import sys
        from unittest import mock

        with mock.patch.dict(sys.modules, {"openpyxl": None}):
            with self.assertRaises(NodeError):
                read_spreadsheet(workbook_bytes(), request())


if __name__ == "__main__":
    unittest.main()
