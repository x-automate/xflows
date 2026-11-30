"""Delegations Map: report rows pinned on a world map, as one HTML file (VP-7).

The page is built by ``delegations_map``; this executor resolves params and
saves the file through the same ``save_file`` seam the presentation nodes
use, so the map lands in the project as a viewable, downloadable artifact on
both the API's local path and the worker.
"""

from __future__ import annotations

import asyncio
from typing import Any

from ..base import BaseNodeExecutor
from ..context import NodeExecutionContext
from ..delegations_map import DelegationsMapError, build_map
from ..result import NodeExecutionResult
from ..templating import TemplateScope, render_text, render_value


def _parsed(raw: Any, scope: TemplateScope) -> Any:
    value = render_value(raw, scope) if isinstance(raw, str) else raw
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return value


def _safe_file_name(name: str) -> str:
    import re

    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", name).strip(" .") or "map"
    return cleaned if cleaned.lower().endswith(".html") else f"{cleaned}.html"


class DelegationsMapExecutor(BaseNodeExecutor):
    component_ids = ("DelegationsMap",)

    async def execute(
        self,
        node: dict[str, Any],
        input_payload: dict[str, Any],
        context: NodeExecutionContext,
    ) -> NodeExecutionResult:
        params = node.get("params", {}) or {}
        node_id = str(node.get("id", ""))
        scope = TemplateScope.from_context(input_payload, context)
        output = str(params.get("output") or "url").strip().lower()
        if output not in {"url", "base64"}:
            raise ValueError(f"DelegationsMap node {node_id!r}: output must be url/base64")
        if output == "url" and context.save_file is None:
            raise RuntimeError(
                f"DelegationsMap node {node_id!r} needs a save_file seam on the execution context "
                "(provided by the API and the worker); use output base64 without one"
            )

        request = {
            "title": render_text(str(params.get("title") or ""), scope).strip(),
            "data": _parsed(params.get("data", "{input}"), scope),
            "shade": _parsed(params.get("shade", ""), scope),
            "classes": _parsed(params.get("classes", ""), scope),
            "unplaced": _parsed(params.get("unplaced", ""), scope),
            "caption": render_text(str(params.get("caption") or ""), scope).strip(),
            "mixedColour": render_text(str(params.get("mixedColour") or ""), scope).strip(),
        }
        try:
            result = await asyncio.to_thread(build_map, request)
        except DelegationsMapError as error:
            raise ValueError(f"DelegationsMap node {node_id!r}: {error}") from error

        file_name = _safe_file_name(render_text(str(params.get("fileName") or "map.html"), scope).strip())
        content = result["html"].encode("utf-8")
        value: dict[str, Any] = {
            "fileName": file_name,
            "mimeType": "text/html",
            "sizeBytes": len(content),
            "pins": result["pins"],
            "placed": result["placed"],
            "unplaced": result["unplaced"],
        }
        if output == "url":
            stored = await context.save_file(file_name, content, "text/html")
            value["fileId"] = stored.get("id")
            value["url"] = stored.get("url")
        else:
            import base64

            value["base64"] = base64.b64encode(content).decode("ascii")
        return NodeExecutionResult(value=value, metadata={"delegationsMap": {"pins": result["pins"], "unplaced": len(result["unplaced"])}})
