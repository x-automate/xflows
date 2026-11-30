"""Reading a database: queries and schema introspection.

One node for querying relational tables and introspecting their schema, so
text-to-SQL workflows can run against a real database. Vector tables are
handled by the ``VectorSearch`` node; schema output here still reports vector
columns so an LLM can emit pgvector operators when needed.

The first-keyword check gives a clear message early. What enforces ``readOnly``
is the seam, which runs the statement in a read-only transaction.
"""

from __future__ import annotations

import re
from typing import Any

from ..base import BaseNodeExecutor
from ..context import NodeExecutionContext
from ..params import coerce_bool, coerce_int
from ..result import NodeExecutionResult
from ..schema_validation import parse_json_output
from ..templating import TemplateScope, render_json, render_text

_ALLOWED_OPS = {"query", "schema", "list_tables"}
_READ_STATEMENTS = {"select", "with", "show", "describe", "explain", "values", "table"}
_COMMENT_RE = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)


def _is_read_statement(sql: str) -> bool:
    stripped = _COMMENT_RE.sub(" ", sql).strip().lstrip("(").strip().lower()
    first = re.split(r"\s+", stripped, maxsplit=1)[0] if stripped else ""
    return first.rstrip(";") in _READ_STATEMENTS


def _parameters(raw: Any, scope: TemplateScope, node_id: str) -> list[Any]:
    """The values bound to $1, $2, ...: the safe way to put input into SQL."""
    if isinstance(raw, list):
        return raw
    if raw in (None, ""):
        return []
    rendered = render_json(str(raw), scope).strip()
    if not rendered:
        return []
    parsed, error = parse_json_output(rendered)
    if error is not None or not isinstance(parsed, list):
        raise ValueError(
            f"DatabaseQuery node {node_id!r}: parameters must be a JSON array, for example [\"{{input}}\", 10]"
        )
    return parsed


def _rows_as_text(result: dict[str, Any]) -> str:
    columns = result.get("columns", [])
    lines = [", ".join(str(column) for column in columns)]
    for row in result.get("rows", []):
        cells = row if not isinstance(row, dict) else [row.get(column) for column in columns]
        lines.append(", ".join("" if cell is None else str(cell) for cell in cells))
    return "\n".join(lines)


class DatabaseQueryExecutor(BaseNodeExecutor):
    component_ids = ("DatabaseQuery",)

    async def execute(
        self,
        node: dict[str, Any],
        input_payload: dict[str, Any],
        context: NodeExecutionContext,
    ) -> NodeExecutionResult:
        params = node.get("params", {}) or {}
        node_id = str(node.get("id", ""))
        scope = TemplateScope.from_context(input_payload, context)

        operation = str(params.get("operation") or "query").strip().lower()
        if operation not in _ALLOWED_OPS:
            raise ValueError(f"DatabaseQuery node {node_id!r}: unknown operation {operation!r}")

        # A DSN override may hold a password, so it may reference a secret config.
        secret_scope = TemplateScope.from_context(input_payload, context, allow_secrets=True)
        connection = render_text(str(params.get("connection") or ""), secret_scope).strip()
        read_only = coerce_bool(params.get("readOnly"), True)
        max_rows = max(1, min(coerce_int(params.get("maxRows"), 1000), 10000))
        timeout_s = coerce_int(params.get("timeoutS"), 30)
        timeout_s = timeout_s if timeout_s >= 1 else 30

        if context.database_query is None:
            raise RuntimeError(
                "DatabaseQuery requires a database_query seam on the execution "
                "context (provided by the API and the worker for runs that belong "
                "to a project)"
            )

        request: dict[str, Any] = {
            "operation": operation,
            "connection": connection,
            "readOnly": read_only,
            "maxRows": max_rows,
            "timeoutS": timeout_s,
        }
        if operation == "query":
            sql = render_text(str(params.get("sql", "{input}")), scope).strip()
            if not sql:
                raise ValueError(f"DatabaseQuery node {node_id!r}: requires a 'sql' param")
            if read_only and not _is_read_statement(sql):
                raise ValueError(
                    f"DatabaseQuery node {node_id!r}: readOnly=true allows only "
                    "SELECT/WITH/SHOW/DESCRIBE/EXPLAIN/VALUES statements"
                )
            request["sql"] = sql
            request["parameters"] = _parameters(params.get("parameters"), scope, node_id)
        else:
            request["schemaFilter"] = render_text(str(params.get("schemaFilter") or ""), scope).strip()

        result = await context.database_query(request)
        if not isinstance(result, dict):
            raise ValueError(f"DatabaseQuery node {node_id!r}: seam returned a non-dict result")

        result_format = str(params.get("resultFormat") or "json").strip().lower()
        metadata = {
            "databaseQuery": {
                "operation": operation,
                "readOnly": read_only,
                "rowCount": result.get("rowCount"),
                "truncated": result.get("truncated", False),
            }
        }
        if result_format == "text":
            text = _rows_as_text(result) if operation == "query" else str(result.get("text", ""))
            return NodeExecutionResult(value=text, metadata=metadata)
        if operation == "query" and result_format == "records":
            columns = result.get("columns", [])
            records = [dict(zip(columns, row)) for row in result.get("rows", [])]
            return NodeExecutionResult(
                value={
                    "columns": columns,
                    "records": records,
                    "rowCount": result.get("rowCount"),
                    "truncated": result.get("truncated", False),
                },
                metadata=metadata,
            )
        return NodeExecutionResult(value=result, metadata=metadata)
