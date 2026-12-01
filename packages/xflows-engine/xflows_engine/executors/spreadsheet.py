"""Spreadsheet Read: an Excel workbook as records, keyed by sheet row (VP-1).

The file is loaded on the process that runs the node — the API reads its own
store, the worker goes through the internal file endpoints — through the same
``load_file`` seam the presentation nodes use. Reading is in ``spreadsheets``,
so both paths behave the same.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
from typing import Any

from ..base import BaseNodeExecutor
from ..context import NodeExecutionContext
from ..result import NodeExecutionResult
from ..spreadsheets import SpreadsheetError, read_spreadsheet
from ..templating import TemplateScope, render_text


def _parse_json_param(raw: Any, node_id: str, name: str) -> Any:
    if raw in (None, ""):
        return None
    if isinstance(raw, (dict, list)):
        return raw
    import json

    try:
        return json.loads(str(raw))
    except ValueError as error:
        raise ValueError(f"SpreadsheetRead node {node_id!r}: {name} is not valid JSON ({error})") from error


def _decode_base64(data: str, node_id: str) -> bytes:
    try:
        return base64.b64decode(data.strip(), validate=False)
    except (binascii.Error, ValueError) as error:
        raise ValueError(f"SpreadsheetRead node {node_id!r}: fileBase64 is not valid base64 ({error})") from error


class SpreadsheetReadExecutor(BaseNodeExecutor):
    component_ids = ("SpreadsheetRead",)

    async def execute(
        self,
        node: dict[str, Any],
        input_payload: dict[str, Any],
        context: NodeExecutionContext,
    ) -> NodeExecutionResult:
        params = node.get("params", {}) or {}
        node_id = str(node.get("id", ""))
        scope = TemplateScope.from_context(input_payload, context)
        source = str(params.get("source") or "project").strip().lower()
        if source not in {"project", "upstream", "base64"}:
            raise ValueError(f"SpreadsheetRead node {node_id!r}: source must be project/upstream/base64")

        if source == "project":
            file_id = render_text(str(params.get("fileId") or ""), scope).strip()
            if not file_id:
                raise ValueError(
                    f"SpreadsheetRead node {node_id!r}: no file selected. Choose the .xlsx file on this node"
                )
            data = await self._load(file_id, context, node_id)
        elif source == "upstream":
            value = input_payload.get("value")
            file_id = value.strip() if isinstance(value, str) else ""
            if not file_id.startswith("file_"):
                raise ValueError(
                    f"SpreadsheetRead node {node_id!r}: the upstream value is not a file reference "
                    "(expected file_<id>); hand the workbook's file id over"
                )
            data = await self._load(file_id, context, node_id)
        else:
            data = _decode_base64(str(params.get("fileBase64") or ""), node_id)

        request = {
            "sheet": render_text(str(params.get("sheet") or ""), scope).strip(),
            "headerRow": str(params.get("headerRow") or "auto").strip(),
            "synonyms": _parse_json_param(params.get("synonyms"), node_id, "synonyms"),
            "columns": _parse_json_param(params.get("columns"), node_id, "columns"),
            "maxRows": params.get("maxRows"),
            "output": str(params.get("output") or "json").strip().lower(),
        }
        result = await asyncio.to_thread(read_spreadsheet, data, request)
        metadata = {
            "spreadsheetRead": {
                "sheet": result.get("sheet"),
                "headerRow": result.get("headerRow"),
                "rowCount": result.get("rowCount"),
            }
        }
        if request["output"] == "text":
            return NodeExecutionResult(value=result.get("text", ""), metadata=metadata)
        return NodeExecutionResult(value=result, metadata=metadata)

    @staticmethod
    async def _load(file_id: str, context: NodeExecutionContext, node_id: str) -> bytes:
        if context.load_file is None:
            raise RuntimeError(
                f"SpreadsheetRead node {node_id!r} needs a load_file seam on the execution context "
                "(provided by the API and the worker)"
            )
        try:
            return await context.load_file(file_id)
        except SpreadsheetError:
            raise
        except ValueError as error:
            raise ValueError(f"SpreadsheetRead node {node_id!r}: {error}") from error
