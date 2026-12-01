"""Vector search executor: semantic retrieval over vector tables.

A vector table has an embedding column and optionally a JSON metadata column.
This node embeds the query text (via the seam) and runs a similarity search,
returning ranked rows with a score where higher is closer. It complements
``DatabaseQuery`` (relational SQL) and ``KnowledgeBase`` (BM25 over uploaded
documents).
"""

from __future__ import annotations

import json
from typing import Any

from ..base import BaseNodeExecutor
from ..context import NodeExecutionContext
from ..params import coerce_float, coerce_int
from ..result import NodeExecutionResult
from ..templating import TemplateScope, render_json, render_text


def _metadata_filter(raw: Any, scope: TemplateScope, node_id: str) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if raw in (None, ""):
        return {}
    rendered = render_json(str(raw), scope).strip()
    if not rendered:
        return {}
    try:
        parsed = json.loads(rendered)
    except ValueError as error:
        raise ValueError(f"VectorSearch node {node_id!r}: filter is not valid JSON ({error})") from error
    if not isinstance(parsed, dict):
        raise ValueError(f"VectorSearch node {node_id!r}: filter must be a JSON object")
    return parsed


class VectorSearchExecutor(BaseNodeExecutor):
    component_ids = ("VectorSearch",)

    async def execute(
        self,
        node: dict[str, Any],
        input_payload: dict[str, Any],
        context: NodeExecutionContext,
    ) -> NodeExecutionResult:
        params = node.get("params", {}) or {}
        node_id = str(node.get("id", ""))
        scope = TemplateScope.from_context(input_payload, context)

        table = render_text(str(params.get("table", "")), scope).strip()
        if not table:
            raise ValueError(f"VectorSearch node {node_id!r}: requires a 'table' param")

        query = render_text(str(params.get("query") or "{input}"), scope).strip()
        if not query:
            raise ValueError(f"VectorSearch node {node_id!r}: could not resolve a query")

        top_k = max(1, min(coerce_int(params.get("topK"), 5), 50))
        metric = str(params.get("metric") or "cosine").strip().lower()
        if metric not in {"cosine", "euclidean", "dot"}:
            raise ValueError(f"VectorSearch node {node_id!r}: metric must be cosine/euclidean/dot")
        min_score = coerce_float(params.get("minScore"), 0.0)

        if context.vector_search is None:
            raise RuntimeError(
                "VectorSearch requires a vector_search seam on the execution context "
                "(provided by the API and the worker for runs that belong to a project)"
            )

        result = await context.vector_search(
            {
                "table": table,
                "query": query,
                "topK": top_k,
                "metric": metric,
                "filter": _metadata_filter(params.get("filter"), scope, node_id),
                "returnColumns": str(params.get("returnColumns") or "id, content, metadata").strip(),
                "embeddingColumn": str(params.get("embeddingColumn") or "embedding").strip(),
                "metadataColumn": str(params.get("metadataColumn") or "metadata").strip(),
                "embeddingModel": str(params.get("embeddingModel") or "").strip(),
                "minScore": min_score,
            }
        )
        if not isinstance(result, dict):
            raise ValueError(f"VectorSearch node {node_id!r}: seam returned a non-dict result")

        results = [
            row
            for row in result.get("results", [])
            if not min_score or coerce_float(row.get("score"), 1.0) >= min_score
        ]
        metadata = {"vectorSearch": {"table": table, "metric": metric, "topK": top_k, "count": len(results)}}

        if str(params.get("output") or "json").lower() == "text":
            lines = []
            for index, row in enumerate(results, start=1):
                text = row.get("content", json.dumps(row, ensure_ascii=False, default=str))
                lines.append(f"[{index}] (score {row.get('score')}) {text}")
            return NodeExecutionResult(value="\n".join(lines), metadata=metadata)

        return NodeExecutionResult(value={**result, "results": results, "count": len(results)}, metadata=metadata)
