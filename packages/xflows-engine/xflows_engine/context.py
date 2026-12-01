from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Protocol


class XwsClientCallable(Protocol):
    """Seam for XWS tool calls; injected from the workers layer.

    The engine stays stdlib-only: it only knows this Protocol shape
    (mirroring ``app.xws.client.XWSClient.request``), never the httpx
    implementation itself.
    """

    def request(
        self,
        *,
        method: str,
        path: str,
        tool_class: str,
        run_id: str,
        json_body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
        idempotency_key: str | None = None,
        retry: bool = False,
    ) -> dict[str, Any]: ...


LlmChatCallable = Callable[..., Awaitable[dict[str, Any]]]
# (method, url, *, headers=None, body=None) -> response text. Executors pass
# headers/body only when set, so (method, url) callables remain valid.
HttpRequestCallable = Callable[..., Awaitable[str]]
# HITL seam: receives the approval request payload, resolves with a decision
# dict {"decision": "approved|rejected|request_changes|timeout", ...}. The
# Temporal workflow parks on signals; unit tests inject an immediate answer.
AwaitApprovalCallable = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
# Child-workflow seam (docs 04 §2: apigen pipeline spawns apigen.validate /
# apigen.deploy). Receives {"workflowName", "input", "runtimeConfig"} and
# resolves with {"status": "succeeded|failed", "output": {...}}. Implemented
# by the workers layer via workflow.start_child_workflow; tests inject an
# immediate answer.
ChildWorkflowCallable = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
# Knowledge base seam (XP-6): receives {"collection", "query", "topK",
# "minScore"} and resolves with ranked passages [{"docId", "docName",
# "chunkIndex", "score", "text"}] from the run's project. The API searches its
# store directly; the worker calls the internal search endpoint.
KnowledgeSearchCallable = Callable[[dict[str, Any]], Awaitable[list[dict[str, Any]]]]
# Database query seam: receives {"operation", "sql", "parameters", "connection",
# "readOnly", "maxRows", "timeoutS", "schemaFilter"} and resolves with
# {"columns", "rows", "rowCount", "truncated"} (query) or {"tables": [...]}.
DatabaseQueryCallable = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
# Vector search seam: receives {"table", "query", "topK", "metric", "filter",
# "returnColumns", "embeddingColumn", "metadataColumn", "minScore"} and resolves
# with {"table", "metric", "count", "results": [...]}; a higher score is closer.
VectorSearchCallable = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
# Presentation seams; xflows_engine.presentations.PresentationService implements
# both. Generate receives {"mode", "template", "data", "slides", "images",
# "placeholderMap", "onMissing", "fileName", "output", ...} and resolves with
# {"fileName", "mimeType", "sizeBytes", "slideCount", "filled", "unfilled",
# "unusedKeys", "fileId"?, "url"?, "base64"?}.
PresentationCallable = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
# Inspect receives {"template", "maxSlides", "fields"} and resolves with
# {"slideCount", "fields", "fillSchema", "text", "slides", "placeholders", ...}.
PresentationInspectCallable = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
# Project-file seam (VP-1): a file id ("file_<hex>") resolves to its bytes. The
# API reads its store directly; the worker calls the internal file endpoint.
LoadFileCallable = Callable[[str], Awaitable[bytes]]
# Run-output seam (VP-7): (name, content, contentType) stores a file the run
# produced and resolves with {"id", "url"}. The API writes its store directly;
# the worker posts to the internal file endpoint.
SaveFileCallable = Callable[[str, bytes, str], Awaitable[dict[str, Any]]]

SECRET_KEY_PATTERN = re.compile(r"api_?key|secret|token|password|credential", re.IGNORECASE)

# Components whose execution genuinely needs provider credentials. Every other
# node receives a runtime_config with secret-shaped keys stripped (fix XF-06:
# runtime config — including LLM keys — is no longer passed wholesale).
SECRET_BEARING_COMPONENTS = frozenset({
    "LLM",
    "LiteLLM",
    "ChatOllama",
    "AgentLoop",
    "HttpRequest",
    "ApiCaller",
    "DatabaseQuery",
    "VectorSearch",
})


def scoped_runtime_config(
    component_id: str,
    runtime_config: dict[str, Any] | None,
) -> dict[str, Any]:
    """Return a per-node runtime config with secret-shaped keys stripped.

    Nodes whose component genuinely needs provider credentials (the
    ``SECRET_BEARING_COMPONENTS`` set) receive the config unchanged; every
    other node gets a copy without keys matching ``SECRET_KEY_PATTERN``.
    """
    config = runtime_config or {}
    if not config or component_id in SECRET_BEARING_COMPONENTS:
        return dict(config or {})
    return {
        key: value
        for key, value in config.items()
        if not SECRET_KEY_PATTERN.search(key)
    }


@dataclass(slots=True)
class NodeExecutionContext:
    run_id: str
    trace_id: str | None
    user_input: str
    llm_chat: LlmChatCallable
    http_request: HttpRequestCallable
    runtime_config: dict[str, Any]
    xws_client: XwsClientCallable | None = None
    await_approval: AwaitApprovalCallable | None = None
    start_child_workflow: ChildWorkflowCallable | None = None
    knowledge_search: KnowledgeSearchCallable | None = None
    database_query: DatabaseQueryCallable | None = None
    vector_search: VectorSearchCallable | None = None
    generate_presentation: PresentationCallable | None = None
    inspect_presentation: PresentationInspectCallable | None = None
    load_file: LoadFileCallable | None = None
    save_file: SaveFileCallable | None = None
