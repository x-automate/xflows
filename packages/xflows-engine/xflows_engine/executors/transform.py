"""JSON Transform: deterministic reshaping of upstream data (XP-5).

The ``template`` param is JSON with template placeholders. Outside a JSON
string a placeholder becomes a JSON literal (``31.1``, ``null``, an object);
inside a string it is escaped, so upstream text can never break the output.
``lookups`` holds named tables for the ``lookup`` filter, e.g. weather codes.
"""

from __future__ import annotations

import json
from typing import Any

from ..base import BaseNodeExecutor
from ..context import NodeExecutionContext
from ..result import NodeExecutionResult
from ..templating import TemplateScope, render_json


def _parse_lookups(raw: Any, node_id: str) -> dict[str, Any]:
    if raw in (None, ""):
        return {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as error:
            raise ValueError(f"JsonTransform node {node_id!r}: lookups is not valid JSON ({error.msg})") from error
    if not isinstance(raw, dict):
        raise ValueError(f"JsonTransform node {node_id!r}: lookups must be a JSON object of tables")
    return raw


def _excerpt(text: str, position: int, width: int = 40) -> str:
    start = max(0, position - width)
    return text[start:position + width].replace("\n", "⏎")


class JsonTransformExecutor(BaseNodeExecutor):
    component_ids = ("JsonTransform",)

    async def execute(
        self,
        node: dict[str, Any],
        input_payload: dict[str, Any],
        context: NodeExecutionContext,
    ) -> NodeExecutionResult:
        params = node.get("params", {}) or {}
        node_id = str(node.get("id", ""))
        template = params.get("template")
        if isinstance(template, (dict, list)):
            template = json.dumps(template, ensure_ascii=False)
        if not isinstance(template, str) or not template.strip():
            raise ValueError(f"JsonTransform node {node_id!r}: requires a JSON 'template'")
        scope = TemplateScope.from_context(
            input_payload, context, lookups=_parse_lookups(params.get("lookups"), node_id)
        )
        rendered = render_json(template, scope)
        try:
            value = json.loads(rendered)
        except json.JSONDecodeError as error:
            raise ValueError(
                f"JsonTransform node {node_id!r}: rendered template is not valid JSON "
                f"(line {error.lineno}, column {error.colno}: {error.msg}) near "
                f"{_excerpt(rendered, error.pos)!r}"
            ) from error
        return NodeExecutionResult(value=value, metadata={"jsonTransform": {"bytes": len(rendered)}})
