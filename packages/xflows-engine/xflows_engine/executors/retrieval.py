"""Executors for retrieval-flavored nodes: WebSearch, KnowledgeBase, VectorStore.

The engine stays stdlib-only. WebSearch queries a SearXNG instance through its
JSON API, or DuckDuckGo Lite when no instance is configured, through the
``context.http_request`` seam. KnowledgeBase ranks the project's uploaded
documents through the ``context.knowledge_search`` seam (XP-6). VectorStore is
a pass-through that echoes its configuration in metadata.
"""

from __future__ import annotations

import html
import json
import re
from typing import Any
from urllib.parse import parse_qs, quote_plus, urlencode, urlsplit

from ..base import BaseNodeExecutor
from ..context import NodeExecutionContext
from ..errors import HttpStatusError, NodeError
from ..knowledge import format_passages
from ..params import coerce_int
from ..result import NodeExecutionResult
from ..templating import TemplateScope, render_text

_DUCKDUCKGO_LITE_URL = "https://lite.duckduckgo.com/lite/?q="
_DEFAULT_TOP_K = 5
_MAX_TOP_K = 50

_LINK_RE = re.compile(r"<a[^>]+href=\"([^\"]+)\"[^>]*>(.*?)</a>", re.DOTALL | re.IGNORECASE)
_SNIPPET_RE = re.compile(
    r"<td[^>]+class=\"result-snippet\"[^>]*>(.*?)</td>", re.DOTALL | re.IGNORECASE
)
_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")


def _strip_tags(fragment: str) -> str:
    """Remove HTML tags, unescape entities, and collapse whitespace."""
    text = html.unescape(_TAG_RE.sub("", fragment))
    return _WHITESPACE_RE.sub(" ", text).strip()


def _resolve_result_url(href: str) -> str | None:
    """Resolve a DuckDuckGo Lite result href to the target URL.

    Lite wraps results in redirects of the form
    ``//duckduckgo.com/l/?uddg=<urlencoded target>&rut=...``. Direct
    duckduckgo.com links (pagination, home page, ...) are skipped.
    """
    cleaned = href.strip()
    if not cleaned:
        return None
    split = urlsplit(cleaned)
    host = (split.netloc or "").lower()
    if "duckduckgo.com" in host or cleaned.startswith("//duckduckgo.com"):
        query = parse_qs(split.query)
        target = query.get("uddg", [""])[0]
        return target or None
    # Plain http(s) links pass through; scheme-relative links get https.
    if not split.scheme and cleaned.startswith("//"):
        return "https:" + cleaned
    if split.scheme in ("http", "https"):
        return cleaned
    return None


def _coerce_top_k(raw: Any, default: int = 3) -> int:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _parse_duckduckgo(response_text: str, top_k: int) -> list[dict[str, str]]:
    """Extract result links and snippets from DuckDuckGo Lite HTML."""
    links: list[tuple[str, str]] = []
    seen: set[str] = set()
    for href, label in _LINK_RE.findall(response_text):
        title = _strip_tags(label)
        url = _resolve_result_url(href)
        if not url or not title or url in seen:
            continue
        seen.add(url)
        links.append((title, url))
        if len(links) >= top_k:
            break
    snippets = [_strip_tags(snippet) for snippet in _SNIPPET_RE.findall(response_text)]
    results: list[dict[str, str]] = []
    for index, (title, url) in enumerate(links):
        entry = {"title": title, "url": url}
        if index < len(snippets) and snippets[index]:
            entry["snippet"] = snippets[index]
        results.append(entry)
    return results


def _searxng_url(base_url: str, query: str, params: dict[str, Any], scope: TemplateScope) -> str:
    """The instance's JSON search URL; options left empty use the instance's defaults."""
    arguments: dict[str, Any] = {"q": query, "format": "json"}
    for name, argument in (
        ("categories", "categories"),
        ("engines", "engines"),
        ("language", "language"),
        ("timeRange", "time_range"),
    ):
        value = render_text(str(params.get(name) or ""), scope).strip()
        if value:
            arguments[argument] = value
    safe_search = str(params.get("safeSearch", "") or "").strip()
    if safe_search:
        arguments["safesearch"] = safe_search
    page = coerce_int(params.get("page"), 1)
    if page > 1:
        arguments["pageno"] = page
    return f"{base_url.rstrip('/').removesuffix('/search')}/search?{urlencode(arguments)}"


def _parse_searxng(body: str, top_k: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    try:
        data = json.loads(body)
    except (TypeError, ValueError):
        raise ValueError(f"SearXNG did not return JSON; starts with {str(body)[:80]!r}") from None
    results: list[dict[str, Any]] = []
    for item in data.get("results") or []:
        if not isinstance(item, dict) or not item.get("url"):
            continue
        entry: dict[str, Any] = {"title": str(item.get("title") or ""), "url": str(item["url"])}
        snippet = _strip_tags(str(item.get("content") or ""))
        if snippet:
            entry["snippet"] = snippet
        for source, target in (
            ("engine", "engine"),
            ("score", "score"),
            ("publishedDate", "publishedDate"),
            ("img_src", "imageUrl"),
        ):
            if item.get(source) not in (None, ""):
                entry[target] = item[source]
        results.append(entry)
        if len(results) >= top_k:
            break
    extras = {
        "answers": [str(answer) for answer in data.get("answers") or []],
        "suggestions": [str(suggestion) for suggestion in data.get("suggestions") or []],
        "unresponsiveEngines": [
            " ".join(f"({part})" if index else str(part) for index, part in enumerate(entry))
            if isinstance(entry, (list, tuple))
            else str(entry)
            for entry in data.get("unresponsive_engines") or []
        ],
    }
    return results, extras


def _format_results(results: list[dict[str, Any]], answers: list[str] | None = None) -> str:
    """Render results as a numbered list for a prompt, citing each URL."""
    lines: list[str] = [f"Answer: {answer}" for answer in answers or []]
    for index, result in enumerate(results, start=1):
        lines.append(f"{index}. {result['title']}")
        lines.append(f"   {result['url']}")
        snippet = result.get("snippet", "")
        if snippet:
            lines.append(f"   {snippet}")
    return "\n".join(lines)


async def _search_get(context: NodeExecutionContext, url: str, shown: str, timeout: float | None) -> str:
    options = {"timeout": timeout} if timeout else {}
    try:
        return await context.http_request("GET", url, **options)
    except Exception as error:
        status = getattr(getattr(error, "response", None), "status_code", None)
        if isinstance(status, int):
            if status == 403 and "/search?" in shown:
                raise NodeError(
                    f"HTTP 403 from {shown}: the SearXNG instance refuses the JSON format. "
                    "Add json to search.formats in its settings.yml",
                    retryable=False,
                ) from error
            raise HttpStatusError(status, f"HTTP {status} from {shown}") from error
        raise


class WebSearchExecutor(BaseNodeExecutor):
    component_ids = ("WebSearch",)

    async def execute(
        self,
        node: dict[str, Any],
        input_payload: dict[str, Any],
        context: NodeExecutionContext,
    ) -> NodeExecutionResult:
        params = node.get("params", {}) or {}
        node_id = str(node.get("id", ""))
        scope = TemplateScope.from_context(input_payload, context)

        top_k = max(1, min(coerce_int(params.get("topK", params.get("top_k")), _DEFAULT_TOP_K), _MAX_TOP_K))
        query = render_text(str(params.get("query") or "{input}"), scope).strip()
        if not query:
            raise ValueError(f"WebSearch node {node_id!r}: the query is empty")

        base_url = render_text(
            str(params.get("baseUrl") or (context.runtime_config or {}).get("searxngBaseUrl") or ""), scope
        ).strip()
        provider = str(params.get("provider") or "auto").strip().lower()
        if provider not in {"auto", "searxng", "duckduckgo"}:
            raise ValueError(f"WebSearch node {node_id!r}: provider must be auto/searxng/duckduckgo")
        if provider == "auto":
            provider = "searxng" if base_url else "duckduckgo"
        if provider == "searxng" and not base_url:
            raise ValueError(
                f"WebSearch node {node_id!r}: no SearXNG instance configured. "
                "Set searxngBaseUrl on the Configs tab or baseUrl on this node"
            )

        try:
            timeout = float(node["timeoutS"])
        except (KeyError, TypeError, ValueError):
            timeout = None

        extras: dict[str, Any] = {}
        if provider == "searxng":
            url = _searxng_url(base_url, query, params, scope)
            body = await _search_get(context, url, url.split("?")[0] + "?q=…", timeout)
            results, extras = _parse_searxng(body, top_k)
        else:
            url = _DUCKDUCKGO_LITE_URL + quote_plus(query)
            body = await _search_get(context, url, url.split("?")[0], timeout)
            results = _parse_duckduckgo(body, top_k)

        failed_engines = extras.get("unresponsiveEngines") or []
        if not results and failed_engines:
            # Not "nothing matched": the search did not happen. Often the engines
            # block the instance's address, which a retry or other engines can fix.
            raise NodeError(
                f"WebSearch node {node_id!r}: no results because these engines failed: "
                f"{', '.join(failed_engines)}. Choose engines this network can reach with the engines param",
                retryable=True,
            )
        if not results and str(params.get("onEmpty") or "pass").lower() == "fail":
            raise ValueError(f"WebSearch node {node_id!r}: no results for {query[:80]!r} from {provider}")

        metadata = {"provider": provider, "query": query, "top_k": top_k, "results": results}
        if failed_engines:
            metadata["unresponsiveEngines"] = failed_engines
        if str(params.get("output") or "text").lower() == "json":
            value: Any = {"query": query, "provider": provider, "count": len(results), "results": results, **extras}
            return NodeExecutionResult(value=value, metadata=metadata)
        return NodeExecutionResult(value=_format_results(results, extras.get("answers")), metadata=metadata)


class VectorStoreExecutor(BaseNodeExecutor):
    component_ids = ("VectorStore",)

    async def execute(
        self,
        node: dict[str, Any],
        input_payload: dict[str, Any],
        context: NodeExecutionContext,
    ) -> NodeExecutionResult:
        params = node.get("params", {}) or {}
        return NodeExecutionResult(
            value=input_payload.get("value", ""),
            metadata={
                "vectorStore": {
                    "collection": str(params.get("collection", "docs") or "docs"),
                    "top_k": _coerce_top_k(params.get("top_k")),
                    "query": params.get("query", ""),
                },
            },
        )


def _number_param(raw: Any, scope: TemplateScope, *, name: str, node_id: str, default: float) -> float:
    """A number param that may also be a template such as ``{input.topK}``."""
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        raise ValueError(f"KnowledgeBase node {node_id!r}: {name} must be a number")
    if isinstance(raw, (int, float)):
        return raw
    text = render_text(str(raw), scope).strip()
    if not text:
        return default
    try:
        return float(text)
    except ValueError:
        raise ValueError(f"KnowledgeBase node {node_id!r}: {name} must be a number, got {text!r}") from None


class KnowledgeBaseExecutor(BaseNodeExecutor):
    component_ids = ("KnowledgeBase",)

    async def execute(
        self,
        node: dict[str, Any],
        input_payload: dict[str, Any],
        context: NodeExecutionContext,
    ) -> NodeExecutionResult:
        params = node.get("params", {}) or {}
        node_id = str(node.get("id", ""))
        if context.knowledge_search is None:
            raise RuntimeError(
                "KnowledgeBase requires a knowledge_search seam on the execution context "
                "(provided by the API and the worker for runs that belong to a project)"
            )
        scope = TemplateScope.from_context(input_payload, context)
        collection = render_text(str(params.get("collection") or "default"), scope).strip() or "default"
        query = render_text(str(params.get("query") or "{input}"), scope).strip()
        top_k_raw = params.get("topK", params.get("top_k"))
        top_k = int(max(1, min(_number_param(top_k_raw, scope, name="topK", node_id=node_id, default=4), 20)))
        min_score = _number_param(params.get("minScore"), scope, name="minScore", node_id=node_id, default=0.0)

        results = (
            await context.knowledge_search(
                {"collection": collection, "query": query, "topK": top_k, "minScore": min_score}
            )
            if query
            else []
        )
        if not results and str(params.get("onEmpty", "pass")).lower() == "fail":
            raise ValueError(
                f"KnowledgeBase node {node_id!r}: no passages in collection {collection!r} "
                f"matched {query[:80]!r}"
            )
        summary = [
            {
                "docId": item.get("docId"),
                "docName": item.get("docName"),
                "chunkIndex": item.get("chunkIndex"),
                "score": item.get("score"),
            }
            for item in results
        ]
        metadata = {"knowledge": {"collection": collection, "query": query, "topK": top_k, "results": summary}}
        # XP-17: "json" gives search workflows the passages as data, not prose.
        if str(params.get("output", "text")).lower() == "json":
            value: Any = {
                "query": query,
                "collection": collection,
                "count": len(results),
                "results": [
                    {**entry, "passage": int(entry["chunkIndex"] or 0) + 1, "text": item.get("text", "")}
                    for entry, item in zip(summary, results)
                ],
            }
            return NodeExecutionResult(value=value, metadata=metadata)
        return NodeExecutionResult(value=format_passages(results), metadata=metadata)
