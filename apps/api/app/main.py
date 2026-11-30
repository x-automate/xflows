from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
from secrets import token_hex
from typing import Any, AsyncGenerator
from urllib.parse import quote
from uuid import uuid4

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import ValidationError
from sse_starlette.sse import EventSourceResponse

from xflows_engine import NodeGraphRunner, create_default_registry, normalize_workflow_graph
from xflows_engine.context import (
    SECRET_KEY_PATTERN,
    LoadFileCallable,
    NodeExecutionContext,
    SaveFileCallable,
    scoped_runtime_config,
)
from xflows_engine.errors import is_retryable, run_failure_message
from xflows_engine.knowledge import chunk_text, rank_chunks
from xflows_engine.presentations import MIME_PPTX, PresentationService

from .auth import Caller, caller_dependency, require_project_access, require_role
from .config import settings
from .datasources import run_database_request, run_vector_search
from .document_text import DocumentTextError, extract_binary_text, is_binary_document, unsupported_message
from .models import (
    KNOWLEDGE_COLLECTION_PATTERN,
    ApprovalDecisionRequest,
    InternalRunEventRequest,
    KnowledgeDocumentCreateRequest,
    KnowledgeDocumentRecord,
    KnowledgeSearchRequest,
    KnowledgeSearchResult,
    ProjectCreateRequest,
    ProjectFileRecord,
    ProjectPublishResponse,
    ProjectRecord,
    ProjectRunRequest,
    ProjectSecretPutRequest,
    ProjectSecretRecord,
    ProjectUpdateRequest,
    RunEvent,
    RunRecord,
    RunRequest,
    TriggerCreateRequest,
    TriggerRecord,
    TriggerUpdateRequest,
    UserCreateRequest,
    UserRecord,
    WorkflowCreateRequest,
    WorkflowRecord,
)
from .persistence import create_store
from .store import BaseStore, InMemoryStore, utc_now
from .temporal_client import TemporalGateway
from .triggers import trigger_scheduler_loop, webhook_signature
from .xws_sigv4 import parse_auth_header, verify_request

app = FastAPI(title=settings.app_name)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
logger = logging.getLogger(__name__)
store: BaseStore = InMemoryStore()
temporal_gateway = TemporalGateway()
RUNS_CREATED = Counter("xflows_runs_created_total", "Total runs created")
RUNS_COMPLETED = Counter("xflows_runs_completed_total", "Total runs completed", ["status"])
RUN_CREATE_LATENCY = Histogram("xflows_run_create_latency_seconds", "Latency for run create API")
FALLBACK_ACTIVATIONS = Counter(
    "xflows_local_fallback_activations_total", "Legacy local-run fallback activations"
)
node_registry = create_default_registry()


@app.on_event("startup")
async def startup() -> None:
    global store
    store = await create_store(settings)
    logger.info("Persistence store initialized: %s", settings.persistence_mode)

    async def create_run_for_trigger(workflow_id: str, idempotency_key: str, input_value: str):
        try:
            return await _create_run_impl(workflow_id, RunRequest(input=input_value, idempotencyKey=idempotency_key))
        except HTTPException:
            return None

    if settings.trigger_scheduler_interval_s > 0:
        app.state.trigger_task = asyncio.create_task(
            trigger_scheduler_loop(
                store,
                create_run_for_trigger,
                interval_s=settings.trigger_scheduler_interval_s,
            )
        )
        logger.info(
            "Trigger scheduler started (interval=%ss)", settings.trigger_scheduler_interval_s
        )


@app.on_event("shutdown")
async def shutdown() -> None:
    task = getattr(app.state, "trigger_task", None)
    if task is not None:
        task.cancel()
    await store.close()


async def emit_event(
    run_id: str,
    event_type: str,
    node_id: str | None = None,
    payload: dict | None = None,
    trace_id: str | None = None,
    event_key: str | None = None,
) -> RunEvent:
    event = RunEvent(
        runId=run_id,
        type=event_type,
        nodeId=node_id,
        payload=payload or {},
        timestamp=utc_now(),
        traceId=trace_id,
        eventKey=event_key,
    )
    return await store.append_event(event)


def require_internal_token(x_internal_token: str | None) -> None:
    configured = settings.internal_token_set
    if configured and x_internal_token not in configured:
        raise HTTPException(status_code=401, detail="Invalid internal token")


MAX_RUN_WAIT_S = 120
RUN_WAIT_POLL_S = 0.2
RUN_SETTLED_STATUSES = frozenset(
    {"succeeded", "failed", "cancelled", "rejected", "escalated", "awaiting_review"}
)

PRICE_PER_1M_TOKENS: dict[str, tuple[float, float]] = {
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "gpt-4-turbo": (10.00, 30.00),
}


def _estimate_cost(model: str, usage: dict[str, Any]) -> float | None:
    key = str(model).removeprefix("xws/").split("/", 1)[-1].lower()
    prices = PRICE_PER_1M_TOKENS.get(key)
    if prices is None:
        return None
    try:
        input_value = float(usage.get("input") or 0)
        output_value = float(usage.get("output") or 0)
    except (TypeError, ValueError):
        return None
    return round(input_value / 1_000_000 * prices[0] + output_value / 1_000_000 * prices[1], 6)


def _normalize_usage(raw_usage: dict[str, Any], model: str) -> dict[str, Any]:
    prompt_tokens = raw_usage.get("prompt_tokens", raw_usage.get("input_tokens"))
    completion_tokens = raw_usage.get("completion_tokens", raw_usage.get("output_tokens"))
    total_tokens = raw_usage.get("total_tokens")
    if total_tokens is None and prompt_tokens is not None and completion_tokens is not None:
        try:
            total_tokens = int(prompt_tokens) + int(completion_tokens)
        except (TypeError, ValueError):
            total_tokens = None
    normalized: dict[str, Any] = {
        "input": prompt_tokens,
        "output": completion_tokens,
        "total": total_tokens,
    }
    cost = _estimate_cost(model, normalized)
    if cost is not None:
        normalized["costUsd"] = cost
    return normalized


def _aggregate_usage(outputs: dict[str, Any]) -> dict[str, Any]:
    totals = {"inputTokens": 0, "outputTokens": 0, "totalTokens": 0, "costEstimateUsd": 0.0, "nodes": 0}
    for result in outputs.values():
        usage = result.get("usage") if isinstance(result, dict) and isinstance(result.get("usage"), dict) else None
        if not usage:
            continue
        totals["nodes"] += 1
        try:
            totals["inputTokens"] += int(usage.get("input") or 0)
            totals["outputTokens"] += int(usage.get("output") or 0)
            totals["totalTokens"] += int(usage.get("total") or 0)
            totals["costEstimateUsd"] = round(totals["costEstimateUsd"] + float(usage.get("costUsd") or 0.0), 6)
        except (TypeError, ValueError):
            continue
    return totals


async def run_litellm_chat(
    prompt: str,
    system_prompt: str | None = None,
    model_hint: str | None = None,
    temperature: float = 0.2,
    runtime_config: dict[str, Any] | None = None,
    max_tokens: int | None = None,
    stop: list[str] | None = None,
    response_format: dict[str, Any] | None = None,
    tools: list[dict[str, Any]] | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
) -> dict[str, Any]:
    runtime_config = runtime_config or {}
    model = model_hint or str(runtime_config.get("litellmModel") or settings.litellm_model_alias)
    headers = {"Content-Type": "application/json"}
    auth_key = (
        api_key
        or runtime_config.get("litellmApiKey")
        or settings.litellm_api_key
        or settings.litellm_master_key
    )
    if auth_key:
        headers["Authorization"] = f"Bearer {auth_key}"

    base_url = str(base_url or runtime_config.get("litellmBaseUrl") or settings.litellm_base_url).strip().rstrip("/")
    base_url = base_url.removesuffix("/v1")
    candidate_models = [model]

    last_error = "LiteLLM request failed"
    async with httpx.AsyncClient(base_url=base_url, timeout=60.0) as client:
        for candidate_model in dict.fromkeys(candidate_models):
            payload = {
                "model": candidate_model,
                "messages": (
                    [{"role": "system", "content": system_prompt}] if system_prompt else []
                )
                + [{"role": "user", "content": prompt}],
                "temperature": temperature,
            }
            if max_tokens is not None:
                payload["max_tokens"] = max_tokens
            if stop:
                payload["stop"] = list(stop)
            if response_format is not None:
                payload["response_format"] = response_format
            if tools:
                payload["tools"] = tools
            response = await client.post("/v1/chat/completions", headers=headers, json=payload)
            if response.status_code < 400:
                data = response.json()
                return {
                    "content": data["choices"][0]["message"]["content"],
                    "provider": "litellm",
                    "model": candidate_model,
                    "usage": _normalize_usage(data.get("usage", {}), candidate_model),
                    "finishReason": data["choices"][0].get("finish_reason"),
                }
            body = response.text.strip()
            last_error = (
                f"LiteLLM chat failed (status={response.status_code}, model={candidate_model}, "
                f"url={base_url}/v1/chat/completions): "
                f"{body or response.reason_phrase}"
            )
            break
    raise RuntimeError(last_error)


async def _resolve_runtime_config(
    project_id: str | None, inline: dict[str, Any] | None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build a run's effective runtimeConfig and its redacted, persistable copy.

    Project configs are the base (so trigger-fired runs and runs started from
    another browser still get the project's LiteLLM URL/model), overlaid by the
    caller's inline runtimeConfig. Secret-shaped project configs are stored in
    ``project_secrets`` (fix XF-01) — for each one the caller did not supply
    inline, a ``<key>Ref`` is added so the worker resolves it at execution time.
    """
    config: dict[str, Any] = {}
    if settings.searxng_base_url:
        config["searxngBaseUrl"] = settings.searxng_base_url
    if project_id:
        project = await store.get_project(project_id)
        if project and isinstance(project.configs, dict):
            config.update(project.configs)
        for row in await store.list_project_secret_names(project_id):
            name = str(row.get("name", ""))
            if SECRET_KEY_PATTERN.search(name) and f"{name}Ref" not in (inline or {}):
                config[f"{name}Ref"] = name
    config.update(inline or {})
    for key in [k for k in config if k.endswith("Ref") and k[:-3] in config]:
        config.pop(key)
    redacted = {
        key: ("***" if SECRET_KEY_PATTERN.search(key) and not key.endswith("Ref") and value else value)
        for key, value in config.items()
    }
    return config, redacted


async def _resolve_local_secret_refs(config: dict[str, Any], project_id: str | None) -> dict[str, Any]:
    """Local-fallback twin of the worker's ``_resolve_secret_refs``."""
    resolved = dict(config)
    for ref_key in [k for k, v in config.items() if k.endswith("Ref") and isinstance(v, str)]:
        value = await store.get_project_secret(project_id, config[ref_key]) if project_id else None
        if value is not None:
            resolved[ref_key[:-3]] = value
            resolved.pop(ref_key)
    return resolved


async def execute_local_run(
    run: RunRecord, workflow: WorkflowRecord, runtime_config: dict[str, Any] | None = None
) -> None:
    run.status = "running"
    run.startedAt = run.startedAt or utc_now()
    await store.update_run(run)
    run_timeout_seconds = 900.0

    try:
        raw_nodes = [node.model_dump(mode="json") for node in workflow.nodes]
        raw_edges = [edge.model_dump(mode="json") for edge in workflow.edges]
        nodes, edges = normalize_workflow_graph(raw_nodes, raw_edges)
        entry_node_id = run.metadata.get("entryNodeId") if isinstance(run.metadata, dict) else None
        runner = NodeGraphRunner(
            nodes=nodes, edges=edges, user_input=run.input, entry_node_id=entry_node_id
        )
        if runtime_config is None:
            runtime_config = (
                run.metadata.get("runtimeConfig", {})
                if isinstance(run.metadata.get("runtimeConfig"), dict)
                else {}
            )
        runtime_config = await _resolve_local_secret_refs(runtime_config, run.projectId)

        presentations = _presentation_service(run.projectId, run.id)

        async def llm_chat(prompt: str, system_prompt: str | None, model_hint: str | None, temperature: float, **options: Any) -> dict[str, Any]:
            return await run_litellm_chat(
                prompt,
                system_prompt,
                model_hint,
                temperature,
                runtime_config=runtime_config,
                **options,
            )

        async def make_context(node: dict[str, Any]) -> NodeExecutionContext:
            # fix XF-06: nodes receive only their class's config — secret-shaped
            # keys are stripped unless the component genuinely needs them.
            component_id = str(node.get("componentId") or "")
            node_config = scoped_runtime_config(component_id, runtime_config)
            return NodeExecutionContext(
                run_id=run.id,
                trace_id=run.traceId,
                user_input=run.input,
                llm_chat=llm_chat,
                http_request=_http_request,
                runtime_config=node_config,
                knowledge_search=_knowledge_search_for(run.projectId),
                database_query=lambda request: run_database_request(request, runtime_config),
                vector_search=lambda request: run_vector_search(request, runtime_config),
                generate_presentation=presentations.generate,
                inspect_presentation=presentations.inspect,
                load_file=_project_file_loader(run.projectId),
                save_file=_run_output_saver(run.projectId, run.id),
            )

        async def execute(node: dict[str, Any], input_payload: dict[str, Any]) -> dict[str, Any]:
            node_id = node.get("id", "unknown")
            component_id = str(node.get("componentId") or "")
            context = await make_context(node)
            if component_id == "Wait":
                params = node.get("params", {}) or {}
                try:
                    seconds = float(params.get("seconds", 1))
                except (TypeError, ValueError):
                    seconds = 1.0
                seconds = max(0.0, min(seconds, 3600.0))
                await asyncio.sleep(seconds)
                return {"value": input_payload.get("value", ""), "waitedSeconds": seconds}
            await emit_event(run.id, "node_started", node_id=node_id, trace_id=run.traceId)
            retry = node.get("retry") if isinstance(node.get("retry"), dict) else {}
            try:
                attempts = max(1, int(retry.get("attempts", 3)))
                backoff_ms = max(0.0, float(retry.get("backoffMs", 1000)))
            except (TypeError, ValueError):
                attempts, backoff_ms = 3, 1000.0
            last_error: Exception | None = None
            for attempt in range(1, attempts + 1):
                try:
                    result = await node_registry.dispatch(node=node, input_payload=input_payload, context=context)
                    await emit_event(
                        run.id,
                        "node_succeeded",
                        node_id=node_id,
                        payload={
                            "output": result.get("value"),
                            "metadata": {k: v for k, v in result.items() if k != "value"},
                            "attempt": attempt,
                        },
                        trace_id=run.traceId,
                    )
                    return result
                except Exception as exc:
                    last_error = exc
                    # XP-15: a missing param, schema violation or 404 fails the
                    # same way every time; only transient failures are retried.
                    if not is_retryable(exc):
                        break
                    if attempt < attempts and backoff_ms > 0:
                        await asyncio.sleep(backoff_ms / 1000.0)
            raise last_error if last_error else RuntimeError(f"Node {node_id} failed")

        try:
            configured_timeout = float(runtime_config.get("executionTimeoutS", 900))
            run_timeout_seconds = max(1.0, min(configured_timeout, 86400.0))
        except (TypeError, ValueError):
            pass

        outputs, order, statuses = await asyncio.wait_for(
            runner.run(execute),
            timeout=run_timeout_seconds,
        )

        final_node_id = runner.resolve_output_node_id(order)
        run.status = "succeeded"
        run.output, output_format = serialize_run_output(outputs.get(final_node_id, {}).get("value", ""))
        run.metadata = {**(run.metadata or {}), "outputFormat": output_format}
        run.finishedAt = utc_now()
        usage_totals = _aggregate_usage(outputs)
        if usage_totals.get("nodes"):
            run.metadata = {**(run.metadata or {}), "usage": usage_totals}
        await store.update_run(run)
        RUNS_COMPLETED.labels(status="succeeded").inc()
        for node_id, status in statuses.items():
            if status == "skipped":
                await emit_event(run.id, "node_skipped", node_id=node_id, payload={"status": status}, trace_id=run.traceId)
            elif status == "failed_routed":
                await emit_event(run.id, "node_routed_to_error", node_id=node_id, payload={"status": status}, trace_id=run.traceId)
        await emit_event(
            run.id,
            "run_succeeded",
            payload={"output": run.output},
            trace_id=run.traceId,
        )
    except asyncio.TimeoutError:
        run.status = "failed"
        run.error = f"Workflow execution timed out after {run_timeout_seconds:.0f}s"
        run.finishedAt = utc_now()
        await store.update_run(run)
        RUNS_COMPLETED.labels(status="failed").inc()
        await emit_event(
            run.id,
            "run_failed",
            payload={"error": run.error},
            trace_id=run.traceId,
        )
    except Exception as exc:
        run.status = "failed"
        run.error = run_failure_message(exc)
        run.finishedAt = utc_now()
        await store.update_run(run)
        RUNS_COMPLETED.labels(status="failed").inc()
        await emit_event(
            run.id,
            "run_failed",
            payload={"error": run.error or "Workflow failed"},
            trace_id=run.traceId,
        )


KNOWLEDGE_MAX_BYTES = 2 * 1024 * 1024  # stored text: a text upload, or the text extracted from a PDF/DOCX/PPTX
KNOWLEDGE_BINARY_MAX_BYTES = 20 * 1024 * 1024  # a PDF, DOCX or PPTX as uploaded (office decks carry pictures)
KNOWLEDGE_EXTENSIONS = (".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".log")


async def search_project_knowledge(project_id: str | None, request: dict[str, Any]) -> list[dict[str, Any]]:
    """Rank a project's knowledge chunks for a query (XP-6)."""
    if not project_id:
        raise ValueError(
            "KnowledgeBase needs a run that belongs to a project; start it from a project "
            "or set metadata.projectId on the workflow"
        )
    collection = str(request.get("collection") or "default")
    chunks = await store.list_knowledge_chunks(project_id, collection)
    return rank_chunks(
        chunks,
        str(request.get("query") or ""),
        top_k=int(request.get("topK") or 4),
        min_score=float(request.get("minScore") or 0),
    )


def _knowledge_search_for(project_id: str | None):
    async def knowledge_search(request: dict[str, Any]) -> list[dict[str, Any]]:
        return await search_project_knowledge(project_id, request)

    return knowledge_search


FILE_MAX_BYTES = 50 * 1024 * 1024
FILE_NAME_MAX_CHARS = 200
_INLINE_TEMPLATE_PARAM = "templateBase64"


def _file_name(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", str(name)).strip(" .")
    return cleaned[:FILE_NAME_MAX_CHARS] or "file"


async def store_project_file(
    project_id: str,
    name: str,
    kind: str,
    content: bytes,
    content_type: str,
    run_id: str | None = None,
) -> ProjectFileRecord:
    if len(content) > FILE_MAX_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"File is {len(content)} bytes; the limit is {FILE_MAX_BYTES} ({FILE_MAX_BYTES // 1048576} MB)",
        )
    file_id = f"file_{uuid4().hex[:16]}"
    record = ProjectFileRecord(
        id=file_id,
        projectId=project_id,
        runId=run_id,
        kind=kind,
        name=_file_name(name),
        contentType=content_type or "application/octet-stream",
        sizeBytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        createdAt=utc_now(),
        url=f"/projects/{project_id}/files/{file_id}/content",
    )
    return await store.add_project_file(record, content)


def _project_file_loader(project_id: str | None) -> LoadFileCallable:
    """Read a project file's bytes; shared by the presentation and spreadsheet nodes."""

    async def load_file(file_id: str) -> bytes:
        if not project_id:
            raise ValueError("A project file needs a run that belongs to a project")
        content = await store.get_project_file_content(project_id, file_id)
        if content is None:
            raise ValueError(f"File {file_id} is not in this project; select the file again")
        return content

    return load_file


def _run_output_saver(project_id: str | None, run_id: str | None) -> SaveFileCallable:
    """Store a file a run produced; shared by the presentation and map nodes."""

    async def save_file(name: str, content: bytes, content_type: str) -> dict[str, Any]:
        if not project_id:
            raise ValueError("output url stores the file in the project, and this run has none; use output base64")
        record = await store_project_file(project_id, name, "output", content, content_type, run_id)
        return record.model_dump(mode="json")

    return save_file


def _presentation_service(project_id: str | None, run_id: str | None = None) -> PresentationService:
    """The presentation seams for the local path, reading this API's store directly."""
    return PresentationService(load_file=_project_file_loader(project_id), save_file=_run_output_saver(project_id, run_id))


async def _externalize_inline_templates(workflow: WorkflowRecord, project_id: str | None) -> WorkflowRecord:
    """Keep template bytes out of workflow payloads.

    Temporal rejects payloads over 2 MB and a template easily exceeds that, so
    an inline template becomes a project file referenced by id. Inline bytes on
    a node that does not read them (source upstream) are dropped.
    """
    nodes = workflow.nodes
    if not any(str(node.params.get(_INLINE_TEMPLATE_PARAM) or "") for node in nodes):
        return workflow
    existing: dict[str, str] = {}
    if project_id:
        existing = {record.sha256: record.id for record in await store.list_project_files(project_id, "template")}
    rewritten = []
    for node in nodes:
        data = str(node.params.get(_INLINE_TEMPLATE_PARAM) or "")
        if not data:
            rewritten.append(node)
            continue
        params = {key: value for key, value in node.params.items() if key != _INLINE_TEMPLATE_PARAM}
        if str(node.params.get("templateSource") or "") == "base64":
            if not project_id:
                rewritten.append(node)
                continue
            try:
                content = base64.b64decode(data.split(",", 1)[-1])
            except (ValueError, TypeError):
                rewritten.append(node)
                continue
            digest = hashlib.sha256(content).hexdigest()
            if digest not in existing:
                name = str(params.get("templateName") or params.get("name") or "template") + ".pptx"
                record = await store_project_file(project_id, name, "template", content, MIME_PPTX)
                existing[digest] = record.id
            params.update(templateSource="project", templateId=existing[digest])
        rewritten.append(node.model_copy(update={"params": params}))
    return workflow.model_copy(update={"nodes": rewritten})


def serialize_run_output(value: Any) -> tuple[str, str]:
    """Return ``(output_text, output_format)`` for a run's Output value (XP-1).

    ``RunRecord.output`` is text. A string is stored as-is ("text"); anything
    structured — dicts, lists, numbers, booleans, null — is stored as JSON
    ("json") so callers can parse it, instead of the Python ``repr`` that
    ``str()`` used to produce.
    """
    if isinstance(value, str):
        return value, "text"
    return json.dumps(value, ensure_ascii=False, default=str), "json"


async def _http_request(
    method: str,
    url: str,
    headers: dict[str, str] | None = None,
    body: str | None = None,
    timeout: float | None = None,
    full: bool = False,
) -> str | dict[str, Any]:
    """The engine's HTTP seam. ``full`` returns status, headers and text and
    does not raise on 4xx/5xx (API Caller ``responseType: full``)."""
    async with httpx.AsyncClient(timeout=timeout or 30.0) as client:
        response = await client.request(
            method,
            url,
            headers=headers,
            content=body.encode("utf-8") if body is not None else None,
        )
        if full:
            return {"status": response.status_code, "headers": dict(response.headers), "text": response.text}
        response.raise_for_status()
        return response.text


@app.get("/health")
async def healthcheck() -> dict[str, str]:
    status = await temporal_gateway.connect()
    return {
        "status": "ok",
        "temporal": "connected" if status.connected else f"disconnected: {status.reason}",
    }


@app.post("/users", response_model=UserRecord)
async def create_user(payload: UserCreateRequest, caller: Caller = Depends(caller_dependency)) -> UserRecord:
    require_role(caller, "owner")
    return await store.create_user(payload)


@app.get("/users", response_model=list[UserRecord])
async def list_users(caller: Caller = Depends(caller_dependency)) -> list[UserRecord]:
    return await store.list_users()


@app.get("/users/{user_id}", response_model=UserRecord)
async def get_user(user_id: str, caller: Caller = Depends(caller_dependency)) -> UserRecord:
    user = await store.get_user(user_id)
    if not user:
        raise HTTPException(status_code=404, detail=f"User {user_id} not found")
    return user


@app.post("/projects", response_model=ProjectRecord)
async def create_project(payload: ProjectCreateRequest, caller: Caller = Depends(caller_dependency)) -> ProjectRecord:
    require_role(caller, "owner")
    return await store.create_project(payload)


@app.get("/projects", response_model=list[ProjectRecord])
async def list_projects(caller: Caller = Depends(caller_dependency)) -> list[ProjectRecord]:
    return await store.list_projects()


@app.get("/projects/{project_id}", response_model=ProjectRecord)
async def get_project(project_id: str, caller: Caller = Depends(caller_dependency)) -> ProjectRecord:
    require_project_access(caller, project_id)
    project = await store.get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail=f"Project {project_id} not found")
    return project


@app.patch("/projects/{project_id}", response_model=ProjectRecord)
async def update_project(
    project_id: str, payload: ProjectUpdateRequest, caller: Caller = Depends(caller_dependency)
) -> ProjectRecord:
    require_role(caller, "owner")
    require_project_access(caller, project_id)
    project = await store.update_project(project_id, payload)
    if not project:
        raise HTTPException(status_code=404, detail=f"Project {project_id} not found")
    return project


@app.delete("/projects/{project_id}")
async def delete_project(project_id: str, caller: Caller = Depends(caller_dependency)) -> dict[str, bool]:
    require_role(caller, "owner")
    require_project_access(caller, project_id)
    deleted = await store.delete_project(project_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Project {project_id} not found")
    return {"deleted": True}


@app.put("/projects/{project_id}/secrets", response_model=list[ProjectSecretRecord])
async def put_project_secret(
    project_id: str, payload: ProjectSecretPutRequest, caller: Caller = Depends(caller_dependency)
) -> list[ProjectSecretRecord]:
    require_role(caller, "owner")
    require_project_access(caller, project_id)
    if not await store.get_project(project_id):
        raise HTTPException(status_code=404, detail=f"Project {project_id} not found")
    # fix XF-01: secret values live in the dedicated secrets store, never in
    # project configs JSONB; they are never returned through the API.
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Secret name required")
    await store.set_project_secret(project_id, name, payload.value)
    return await list_project_secrets(project_id, caller)


@app.get("/projects/{project_id}/secrets", response_model=list[ProjectSecretRecord])
async def list_project_secrets(project_id: str, caller: Caller = Depends(caller_dependency)) -> list[ProjectSecretRecord]:
    require_role(caller, "owner")
    require_project_access(caller, project_id)
    if not await store.get_project(project_id):
        raise HTTPException(status_code=404, detail=f"Project {project_id} not found")
    rows = await store.list_project_secret_names(project_id)
    return [ProjectSecretRecord.model_validate(row) for row in rows]


@app.get("/projects/{project_id}/triggers", response_model=list[TriggerRecord])
async def list_project_triggers(
    project_id: str, caller: Caller = Depends(caller_dependency)
) -> list[TriggerRecord]:
    require_project_access(caller, project_id)
    if not await store.get_project(project_id):
        raise HTTPException(status_code=404, detail=f"Project {project_id} not found")
    return await store.list_triggers(project_id)


@app.post("/projects/{project_id}/triggers", response_model=TriggerRecord)
async def create_project_trigger(
    project_id: str, payload: TriggerCreateRequest, caller: Caller = Depends(caller_dependency)
) -> TriggerRecord:
    require_role(caller, "operator")
    require_project_access(caller, project_id)
    if not await store.get_project(project_id):
        raise HTTPException(status_code=404, detail=f"Project {project_id} not found")
    config = payload.config
    _entry_node_components = {
        "webhook": ("Webhook", "WebhookTrigger"),
        "event": ("XWSEventTrigger",),
    }
    if payload.type in _entry_node_components and config.get("nodeId"):
        # Soft validation: a nodeId that's present must be real; a nodeId
        # that's absent is fine (degrades to broadcast-to-all-entry-nodes).
        target_workflow = await store.get_workflow(str(config.get("workflowId", "")))
        if target_workflow:
            matching = next(
                (n for n in target_workflow.nodes if n.id == config["nodeId"]), None
            )
            if not matching or matching.componentId not in _entry_node_components[payload.type]:
                raise HTTPException(
                    status_code=400,
                    detail=f"config.nodeId does not reference a {payload.type} trigger node on this workflow",
                )
    if payload.type == "webhook":
        # XU-8: registration secret generated at creation; used for HMAC
        # verification of deliveries on POST /webhooks/{trigger_id}.
        config = {**config, "signatureSecret": config.get("signatureSecret") or token_hex(16)}
    elif payload.type == "event":
        # SigV4 key pair for XWS-originated deliveries on POST /events/{trigger_id}.
        # Handed to the calling XWS service (e.g. a lambda-svc FunctionTrigger),
        # which signs with its own existing xws_common signing code.
        config = {
            **config,
            "accessKeyId": config.get("accessKeyId") or f"evt_{token_hex(8)}",
            "secretAccessKey": config.get("secretAccessKey") or token_hex(32),
        }
    return await store.create_trigger(project_id, TriggerCreateRequest(
        type=payload.type,
        enabled=payload.enabled,
        config=config,
    ))


@app.patch("/projects/{project_id}/triggers/{trigger_id}", response_model=TriggerRecord)
async def update_project_trigger(
    project_id: str,
    trigger_id: str,
    payload: TriggerUpdateRequest,
    caller: Caller = Depends(caller_dependency),
) -> TriggerRecord:
    require_role(caller, "operator")
    require_project_access(caller, project_id)
    if not await store.get_project(project_id):
        raise HTTPException(status_code=404, detail=f"Project {project_id} not found")
    updated = await store.update_trigger(project_id, trigger_id, payload)
    if not updated:
        raise HTTPException(status_code=404, detail=f"Trigger {trigger_id} not found")
    return updated


@app.delete("/projects/{project_id}/triggers/{trigger_id}")
async def delete_project_trigger(
    project_id: str, trigger_id: str, caller: Caller = Depends(caller_dependency)
) -> dict[str, bool]:
    require_role(caller, "operator")
    require_project_access(caller, project_id)
    deleted = await store.delete_trigger(project_id, trigger_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Trigger {trigger_id} not found")
    return {"deleted": True}


@app.post("/workflows", response_model=WorkflowRecord)
async def create_workflow(payload: WorkflowCreateRequest, caller: Caller = Depends(caller_dependency)) -> WorkflowRecord:
    require_role(caller, "owner")
    require_project_access(caller, payload.metadata.get("projectId"))
    if await store.get_workflow(payload.id):
        raise HTTPException(status_code=409, detail=f"Workflow {payload.id} already exists")
    return await store.create_workflow(payload)


@app.get("/workflows", response_model=list[WorkflowRecord])
async def list_workflows(caller: Caller = Depends(caller_dependency)) -> list[WorkflowRecord]:
    return await store.list_workflows()


@app.post("/workflows/{workflow_id}/publish", response_model=WorkflowRecord)
async def publish_workflow(workflow_id: str, caller: Caller = Depends(caller_dependency)) -> WorkflowRecord:
    require_role(caller, "operator")
    updated = await store.set_workflow_status(workflow_id, "published")
    if not updated:
        raise HTTPException(status_code=404, detail=f"Workflow {workflow_id} not found")
    return updated


@app.post("/workflows/{workflow_id}/archive", response_model=WorkflowRecord)
async def archive_workflow(workflow_id: str, caller: Caller = Depends(caller_dependency)) -> WorkflowRecord:
    require_role(caller, "operator")
    updated = await store.set_workflow_status(workflow_id, "archived")
    if not updated:
        raise HTTPException(status_code=404, detail=f"Workflow {workflow_id} not found")
    return updated


@app.delete("/workflows/{workflow_id}")
async def delete_workflow(workflow_id: str, caller: Caller = Depends(caller_dependency)) -> dict[str, bool]:
    require_role(caller, "owner")
    if not await store.get_workflow(workflow_id):
        raise HTTPException(status_code=404, detail=f"Workflow {workflow_id} not found")
    # fix XF-05: run history is retained — refuse deletion when runs exist.
    if await store.workflow_run_count(workflow_id):
        raise HTTPException(
            status_code=409,
            detail=f"Workflow {workflow_id} has runs; archive it instead of deleting",
        )
    deleted = await store.delete_workflow(workflow_id)
    return {"deleted": deleted}


@app.post("/workflows/{workflow_id}/runs", response_model=RunRecord)
async def create_run(
    workflow_id: str,
    payload: RunRequest,
    caller: Caller = Depends(caller_dependency),
    wait: float = Query(default=0, ge=0, le=MAX_RUN_WAIT_S, description="Seconds to wait for the run to settle"),
) -> RunRecord:
    require_role(caller, "operator")
    workflow = await store.get_workflow(workflow_id)
    if not workflow:
        raise HTTPException(status_code=404, detail=f"Workflow {workflow_id} not found")
    require_project_access(caller, workflow.metadata.get("projectId"))
    with RUN_CREATE_LATENCY.time():
        run = await _create_run_impl(workflow_id, payload)
    return await wait_for_run(run, wait)


async def wait_for_run(run: RunRecord, wait_s: float) -> RunRecord:
    """Return the run once it settles, or as it stands after ``wait_s`` (XP-7).

    Lets an orchestrator call a workflow as a single tool call. A run still in
    progress when the wait elapses is returned as-is; keep polling GET /runs/{id}.
    """
    if wait_s <= 0 or run.status in RUN_SETTLED_STATUSES:
        return run
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait_s
    while loop.time() < deadline:
        await asyncio.sleep(min(RUN_WAIT_POLL_S, max(0.0, deadline - loop.time())))
        latest = await store.get_run(run.id)
        if latest is not None and latest.status in RUN_SETTLED_STATUSES:
            return latest
    return await store.get_run(run.id) or run


@app.get("/workflows/{workflow_id}", response_model=WorkflowRecord)
async def get_workflow(workflow_id: str, caller: Caller = Depends(caller_dependency)) -> WorkflowRecord:
    workflow = await store.get_workflow(workflow_id)
    if not workflow:
        raise HTTPException(status_code=404, detail=f"Workflow {workflow_id} not found")
    require_project_access(caller, workflow.metadata.get("projectId"))
    return workflow


def published_workflow_id(project_id: str) -> str:
    return f"wf_{project_id}_published"


@app.post("/projects/{project_id}/publish", response_model=ProjectPublishResponse)
async def publish_project(project_id: str, caller: Caller = Depends(caller_dependency)) -> ProjectPublishResponse:
    """Freeze the project's saved graph as the workflow external callers run (XP-8).

    Test runs keep using ``wf_<projectId>``; only this endpoint changes
    ``wf_<projectId>_published``, and its version moves only when the
    definition changed.
    """
    require_role(caller, "owner")
    require_project_access(caller, project_id)
    project = await store.get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail=f"Project {project_id} not found")
    graph = project.graph if isinstance(project.graph, dict) else {}
    nodes = graph.get("nodes") or []
    edges = graph.get("edges") or []
    if not nodes:
        raise HTTPException(status_code=422, detail="Project has no saved graph to publish")
    if not any(isinstance(node, dict) and node.get("componentId") == "Output" for node in nodes):
        raise HTTPException(status_code=422, detail="Add an Output node before publishing")
    workflow_metadata = (project.metadata or {}).get("workflowMetadata")
    try:
        payload = WorkflowCreateRequest(
            id=published_workflow_id(project_id),
            name=project.name,
            description=project.description,
            nodes=nodes,
            edges=edges,
            metadata={
                **(workflow_metadata if isinstance(workflow_metadata, dict) else {}),
                "projectId": project_id,
                "source": "project_publish",
            },
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=f"Saved graph is not a valid workflow: {error}") from error
    workflow = await store.upsert_workflow(payload)
    workflow = await store.set_workflow_status(workflow.id, "published") or workflow
    return ProjectPublishResponse(workflow=workflow, invokePath=f"/workflows/{workflow.id}/runs")


@app.post("/projects/{project_id}/runs", response_model=RunRecord)
async def create_project_run(
    project_id: str, payload: ProjectRunRequest, caller: Caller = Depends(caller_dependency)
) -> RunRecord:
    require_role(caller, "operator")
    require_project_access(caller, project_id)
    await store.ensure_project(project_id)

    workflow_payload = WorkflowCreateRequest(
        id=f"wf_{project_id}",
        name=payload.workflow.name,
        description=payload.workflow.description,
        nodes=payload.workflow.nodes,
        edges=payload.workflow.edges,
        metadata={
            **payload.workflow.metadata,
            "projectId": project_id,
            "source": "project_run",
        },
    )
    workflow = await store.upsert_workflow(workflow_payload)
    run_request = RunRequest(
        input=payload.input,
        idempotencyKey=payload.idempotencyKey,
        metadata={**payload.metadata, "projectId": project_id},
    )
    with RUN_CREATE_LATENCY.time():
        return await _create_run_impl(workflow.id, run_request, project_id=project_id)


@app.get("/projects/{project_id}/runs", response_model=list[RunRecord])
async def list_project_runs(project_id: str, caller: Caller = Depends(caller_dependency)) -> list[RunRecord]:
    require_project_access(caller, project_id)
    if not await store.get_project(project_id):
        raise HTTPException(status_code=404, detail=f"Project {project_id} not found")
    return await store.list_runs(project_id)


_APIGEN_RUN_WORKFLOWS = {
    "apigen.generate": "ApiGenGenerateWorkflow.run",
    "apigen.validate": "ApiGenValidateWorkflow.run",
    "apigen.deploy": "ApiGenDeployWorkflow.run",
}


async def _create_run_impl(
    workflow_id: str, payload: RunRequest, project_id: str | None = None
) -> RunRecord:
    workflow = await store.get_workflow(workflow_id)
    if not workflow:
        raise HTTPException(status_code=404, detail=f"Workflow {workflow_id} not found")
    if workflow.status == "archived":
        raise HTTPException(status_code=409, detail=f"Workflow {workflow_id} is archived")

    if payload.idempotencyKey:
        # A duplicate delivery must return the original run without starting it
        # again: re-starting would hit Temporal's duplicate workflow id, which
        # used to fall through to the local fallback and execute a second time.
        existing = await store.find_run_by_idempotency_key(workflow_id, payload.idempotencyKey)
        if existing is not None:
            return existing

    project_id = project_id or (
        str(workflow.metadata.get("projectId") or "") if isinstance(workflow.metadata, dict) else ""
    ) or None
    metadata = dict(payload.metadata or {})
    inline_config = metadata.get("runtimeConfig") if isinstance(metadata.get("runtimeConfig"), dict) else {}
    runtime_config, redacted_config = await _resolve_runtime_config(project_id, inline_config)
    if redacted_config:
        metadata["runtimeConfig"] = redacted_config
    if payload.entryNodeId:
        metadata["entryNodeId"] = payload.entryNodeId

    workflow = await _externalize_inline_templates(workflow, project_id)

    trace_id = f"trace_{uuid4().hex[:16]}"
    run = await store.create_run(
        workflow_id,
        workflow.version,
        payload.input,
        trace_id=trace_id,
        project_id=project_id,
        metadata=metadata,
        idempotency_key=payload.idempotencyKey,
    )
    RUNS_CREATED.inc()
    await emit_event(run.id, "run_started", trace_id=trace_id)
    apigen_kind = str(workflow.metadata.get("apigen", "")) if isinstance(workflow.metadata, dict) else ""
    if apigen_kind in _APIGEN_RUN_WORKFLOWS:
        temporal_status = await temporal_gateway.start_workflow(
            workflow_name=_APIGEN_RUN_WORKFLOWS[apigen_kind],
            workflow_id=f"{workflow_id}:{run.id}",
            args=[run.input, run.id, trace_id, runtime_config],
        )
    else:
        temporal_status = await temporal_gateway.start_workflow(
            workflow_name="XFlowsWorkflow.run",
            workflow_id=f"{workflow_id}:{run.id}",
            args=[
                workflow.model_dump(mode="json"),
                run.input,
                run.id,
                trace_id,
                runtime_config,
                payload.entryNodeId,
            ],
        )

    if temporal_status.connected:
        run.status = "running"
        run.startedAt = utc_now()
        await store.update_run(run)
    elif workflow.durable:
        # fix XF-03: no fire-and-forget fallback for durable (pipeline) runs.
        run.status = "failed"
        run.error = "Temporal unavailable; durable workflows refuse local fallback"
        run.finishedAt = utc_now()
        await store.update_run(run)
        await emit_event(run.id, "run_failed", payload={"error": run.error}, trace_id=trace_id)
        RUNS_COMPLETED.labels(status="failed").inc()
        raise HTTPException(status_code=503, detail=run.error)
    else:
        # Legacy local fallback for non-durable workflows so the test panel
        # keeps working without Temporal; alert metric tracks usage.
        FALLBACK_ACTIVATIONS.inc()
        asyncio.create_task(execute_local_run(run, workflow, runtime_config))

    return run


@app.get("/runs/{run_id}", response_model=RunRecord)
async def get_run(run_id: str, caller: Caller = Depends(caller_dependency)) -> RunRecord:
    run = await store.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    require_project_access(caller, run.projectId)
    return run


@app.get("/runs/{run_id}/events")
async def stream_run_events(
    run_id: str,
    caller: Caller = Depends(caller_dependency),
    after_id: int | None = Query(default=None),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> EventSourceResponse:
    run = await store.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    require_project_access(caller, run.projectId)

    async def event_stream() -> AsyncGenerator[dict[str, str], None]:
        cursor = after_id
        if last_event_id and last_event_id.isdigit():
            cursor = int(last_event_id)
        idle_ticks = 0

        while idle_ticks < 300:
            events = await store.get_events(run_id, after_id=cursor, limit=200)
            if events:
                for event in events:
                    yield {
                        "id": str(event.id or ""),
                        "event": event.type,
                        "data": event.model_dump_json(),
                    }
                cursor = events[-1].id or cursor
                idle_ticks = 0
            else:
                idle_ticks += 1
            await asyncio.sleep(0.2)

    return EventSourceResponse(event_stream())


@app.get("/runs/{run_id}/events/history", response_model=list[RunEvent])
async def list_run_events(
    run_id: str,
    caller: Caller = Depends(caller_dependency),
    after_id: int | None = Query(default=None),
) -> list[RunEvent]:
    run = await store.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    require_project_access(caller, run.projectId)
    return await store.get_events(run_id, after_id=after_id, limit=2000)


@app.post("/internal/runs/{run_id}/events", response_model=RunEvent)
async def append_internal_event(
    run_id: str,
    payload: InternalRunEventRequest,
    x_internal_token: str | None = Header(default=None),
) -> RunEvent:
    require_internal_token(x_internal_token)
    run = await store.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    output_format = "text"
    if payload.type == "run_succeeded":
        # XP-1: the worker sends the Output node's raw value; store and emit
        # the same JSON text the local path produces.
        output_text, output_format = serialize_run_output(payload.payload.get("output"))
        payload.payload = {**payload.payload, "output": output_text}
    event = await emit_event(
        run_id=run_id,
        event_type=payload.type,
        node_id=payload.nodeId,
        payload=payload.payload,
        trace_id=payload.traceId or run.traceId,
        event_key=payload.eventKey,
    )
    if payload.type == "run_succeeded":
        run.status = "succeeded"
        run.output = payload.payload.get("output")
        run.metadata = {**(run.metadata or {}), "outputFormat": output_format}
        run.finishedAt = utc_now()
        usage = payload.payload.get("usage")
        if isinstance(usage, dict) and usage.get("nodes"):
            run.metadata = {**(run.metadata or {}), "usage": usage}
        await store.update_run(run)
        RUNS_COMPLETED.labels(status="succeeded").inc()
    elif payload.type == "run_failed":
        run.status = "failed"
        run.error = payload.payload.get("error", "Workflow failed")
        run.finishedAt = utc_now()
        await store.update_run(run)
        RUNS_COMPLETED.labels(status="failed").inc()
    elif payload.type == "run_started":
        run.status = "running"
        if not run.startedAt:
            run.startedAt = utc_now()
        await store.update_run(run)
    elif payload.type == "run_awaiting_review":
        run.status = "awaiting_review"
        if not run.startedAt:
            run.startedAt = utc_now()
        await store.update_run(run)
    elif payload.type == "signal_received":
        signal = str(payload.payload.get("signal", ""))
        if signal == "approved":
            run.status = "running"
        elif signal == "rejected":
            run.status = "rejected"
            run.finishedAt = utc_now()
        elif signal == "timeout":
            run.status = "escalated"
            run.finishedAt = utc_now()
        await store.update_run(run)
        RUNS_COMPLETED.labels(status=run.status).inc()
    return event


async def _read_body_capped(request: Request, limit: int, what: str) -> bytes:
    """The request body, refusing early (413) once it passes ``limit`` bytes."""

    def too_large(size: int | None) -> HTTPException:
        shown = f"{size} bytes" if size is not None else "larger"
        return HTTPException(
            status_code=413, detail=f"{what} is {shown}; the limit is {limit} ({limit // 1048576} MB)"
        )

    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise too_large(int(declared))
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > limit:
            raise too_large(None)
    return bytes(body)


def _text_document(name: str, content_type: str, text: str) -> tuple[str, str]:
    """Validate an uploaded text document; returns (text, content type)."""
    content_type = content_type.split(";")[0].strip().lower() or "text/plain"
    is_text_type = content_type.startswith("text/") or content_type == "application/json"
    if "\x00" in text or not (is_text_type or name.lower().endswith(KNOWLEDGE_EXTENSIONS)):
        if is_binary_document(name):
            raise HTTPException(
                status_code=415,
                detail=(
                    f"{name}: send PDF, DOCX and PPTX as the raw request body "
                    "(POST /projects/{id}/knowledge?name=<file>&collection=<name>), not as JSON text"
                ),
            )
        raise HTTPException(status_code=415, detail=unsupported_message(name))
    return text, content_type


@app.post(
    "/projects/{project_id}/knowledge",
    response_model=KnowledgeDocumentRecord,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {"schema": KnowledgeDocumentCreateRequest.model_json_schema()},
                "application/octet-stream": {
                    "schema": {"type": "string", "format": "binary"},
                    "description": "A .pdf, .docx, .pptx or text file as the raw body; name and collection go in the query.",
                },
            },
        }
    },
)
async def add_knowledge_document(
    project_id: str,
    request: Request,
    name: str | None = Query(default=None, min_length=1, max_length=200),
    collection: str = Query(default="default", pattern=KNOWLEDGE_COLLECTION_PATTERN),
    caller: Caller = Depends(caller_dependency),
) -> KnowledgeDocumentRecord:
    """Add a document to a project's knowledge base.

    Two request shapes: a JSON body ``{name, collection, content, contentType}`` for text
    documents, or the file itself as the raw body (``?name=report.pdf&collection=...``)
    for text, PDF, DOCX and PPTX files. Text is extracted at upload; the file is not kept.
    """
    require_role(caller, "owner")
    require_project_access(caller, project_id)
    if not await store.get_project(project_id):
        raise HTTPException(status_code=404, detail=f"Project {project_id} not found")

    is_json = request.headers.get("content-type", "").split(";")[0].strip().lower() == "application/json"
    upload_size: int | None = None  # set for a binary document: the size users see is the file's
    if is_json:
        # A JSON string escapes some characters (up to 6 bytes each), so its cap is looser.
        body = await _read_body_capped(request, KNOWLEDGE_MAX_BYTES * 3, "Request")
        try:
            payload = KnowledgeDocumentCreateRequest.model_validate_json(body)
        except ValidationError as error:
            raise HTTPException(
                status_code=422, detail=json.loads(error.json(include_url=False, include_context=False))
            )
        doc_name, doc_collection = payload.name, payload.collection
        text, content_type = _text_document(doc_name, payload.contentType, payload.content)
    else:
        if not name:
            raise HTTPException(status_code=422, detail="Send the file's name as the 'name' query parameter")
        doc_name, doc_collection = name, collection
        if is_binary_document(doc_name):
            body = await _read_body_capped(request, KNOWLEDGE_BINARY_MAX_BYTES, "File")
            if not body:
                raise HTTPException(status_code=422, detail="The file is empty")
            upload_size = len(body)
            try:
                extracted = await run_in_threadpool(extract_binary_text, doc_name, body)
            except DocumentTextError as error:
                raise HTTPException(status_code=error.status_code, detail=error.message)
            text, content_type = extracted.text, extracted.contentType
        else:
            _text_document(doc_name, request.headers.get("content-type", "text/plain"), "")  # refuse the type early
            body = await _read_body_capped(request, KNOWLEDGE_MAX_BYTES, "Document")
            try:
                decoded = body.decode("utf-8-sig")
            except UnicodeDecodeError:
                raise HTTPException(status_code=415, detail=f"{doc_name} is not UTF-8 text")
            text, content_type = _text_document(
                doc_name, request.headers.get("content-type", "text/plain"), decoded
            )
    text_size = len(text.encode("utf-8"))
    if text_size > KNOWLEDGE_MAX_BYTES:
        origin = "Document" if upload_size is None else "The text extracted from the file"
        raise HTTPException(
            status_code=413,
            detail=f"{origin} is {text_size} bytes; the limit is {KNOWLEDGE_MAX_BYTES} (2 MB) of text",
        )
    chunks = chunk_text(text)
    if not chunks:
        raise HTTPException(status_code=422, detail="Document has no text")
    record = KnowledgeDocumentRecord(
        id=f"kd_{uuid4().hex[:12]}",
        projectId=project_id,
        collection=doc_collection,
        name=doc_name,
        contentType=content_type,
        sizeBytes=upload_size if upload_size is not None else text_size,
        chunkCount=len(chunks),
        createdAt=utc_now(),
    )
    return await store.add_knowledge_document(record, text, chunks)


@app.get("/projects/{project_id}/knowledge", response_model=list[KnowledgeDocumentRecord])
async def list_knowledge_documents(
    project_id: str,
    caller: Caller = Depends(caller_dependency),
    collection: str | None = Query(default=None),
) -> list[KnowledgeDocumentRecord]:
    require_project_access(caller, project_id)
    return await store.list_knowledge_documents(project_id, collection)


@app.delete("/projects/{project_id}/knowledge/{doc_id}")
async def delete_knowledge_document(
    project_id: str, doc_id: str, caller: Caller = Depends(caller_dependency)
) -> dict[str, bool]:
    require_role(caller, "owner")
    require_project_access(caller, project_id)
    if not await store.delete_knowledge_document(project_id, doc_id):
        raise HTTPException(status_code=404, detail=f"Document {doc_id} not found")
    return {"deleted": True}


@app.post("/projects/{project_id}/files", response_model=ProjectFileRecord)
async def upload_project_file(
    project_id: str,
    request: Request,
    name: str = Query(min_length=1, max_length=FILE_NAME_MAX_CHARS),
    kind: str = Query(default="template", pattern="^[a-z]{1,32}$"),
    caller: Caller = Depends(caller_dependency),
) -> ProjectFileRecord:
    """Upload a file such as a .pptx template; the request body is the file."""
    require_role(caller, "owner")
    require_project_access(caller, project_id)
    if not await store.get_project(project_id):
        raise HTTPException(status_code=404, detail=f"Project {project_id} not found")
    content = await request.body()
    if not content:
        raise HTTPException(status_code=422, detail="The file is empty")
    content_type = request.headers.get("content-type", "application/octet-stream").split(";")[0].strip()
    return await store_project_file(project_id, name, kind, content, content_type)


@app.get("/projects/{project_id}/files", response_model=list[ProjectFileRecord])
async def list_project_files(
    project_id: str,
    caller: Caller = Depends(caller_dependency),
    kind: str | None = Query(default=None),
) -> list[ProjectFileRecord]:
    require_project_access(caller, project_id)
    return await store.list_project_files(project_id, kind)


@app.get("/projects/{project_id}/files/{file_id}/content")
async def download_project_file(
    project_id: str, file_id: str, caller: Caller = Depends(caller_dependency)
) -> Response:
    require_project_access(caller, project_id)
    record = await store.get_project_file(project_id, file_id)
    content = await store.get_project_file_content(project_id, file_id) if record else None
    if record is None or content is None:
        raise HTTPException(status_code=404, detail=f"File {file_id} not found")
    disposition = f"attachment; filename*=UTF-8''{quote(record.name)}"
    return Response(
        content=content,
        media_type=record.contentType,
        headers={"Content-Disposition": disposition},
    )


@app.delete("/projects/{project_id}/files/{file_id}")
async def delete_project_file(
    project_id: str, file_id: str, caller: Caller = Depends(caller_dependency)
) -> dict[str, bool]:
    require_role(caller, "owner")
    require_project_access(caller, project_id)
    if not await store.delete_project_file(project_id, file_id):
        raise HTTPException(status_code=404, detail=f"File {file_id} not found")
    return {"deleted": True}


@app.post("/projects/{project_id}/knowledge/search", response_model=list[KnowledgeSearchResult])
async def search_knowledge(
    project_id: str, payload: KnowledgeSearchRequest, caller: Caller = Depends(caller_dependency)
) -> list[KnowledgeSearchResult]:
    require_role(caller, "operator")
    require_project_access(caller, project_id)
    results = await search_project_knowledge(project_id, payload.model_dump())
    return [KnowledgeSearchResult(**result) for result in results]


@app.post("/internal/runs/{run_id}/knowledge/search", response_model=list[KnowledgeSearchResult])
async def internal_knowledge_search(
    run_id: str,
    payload: KnowledgeSearchRequest,
    x_internal_token: str | None = Header(default=None),
) -> list[KnowledgeSearchResult]:
    """Knowledge search for a worker mid-run, scoped to the run's project (XP-6)."""
    require_internal_token(x_internal_token)
    run = await store.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    if not run.projectId:
        raise HTTPException(status_code=409, detail=f"Run {run_id} has no project scope")
    results = await search_project_knowledge(run.projectId, payload.model_dump())
    return [KnowledgeSearchResult(**result) for result in results]


async def _run_project(run_id: str) -> RunRecord:
    run = await store.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    if not run.projectId:
        raise HTTPException(status_code=409, detail=f"Run {run_id} has no project scope")
    return run


async def _internal_runtime_config(run: RunRecord, payload: dict[str, Any]) -> dict[str, Any]:
    """The worker sends the node's config with secrets resolved; else use the run's."""
    sent = payload.pop("runtimeConfig", None)
    if isinstance(sent, dict):
        return sent
    stored = run.metadata.get("runtimeConfig", {}) if isinstance(run.metadata, dict) else {}
    return await _resolve_local_secret_refs(stored, run.projectId)


def _datasource_error(error: Exception) -> HTTPException:
    """422 is deterministic (bad SQL, bad config); the worker does not retry it."""
    if isinstance(error, HTTPException):
        return error
    if isinstance(error, ValueError):
        return HTTPException(status_code=422, detail=str(error))
    logger.warning("Data source request failed: %s", error)
    return HTTPException(status_code=502, detail=str(error) or type(error).__name__)


@app.post("/internal/runs/{run_id}/database/query")
async def internal_database_query(
    run_id: str,
    payload: dict[str, Any],
    x_internal_token: str | None = Header(default=None),
) -> dict[str, Any]:
    require_internal_token(x_internal_token)
    run = await _run_project(run_id)
    try:
        return await run_database_request(payload, await _internal_runtime_config(run, payload))
    except Exception as error:
        raise _datasource_error(error) from error


@app.post("/internal/runs/{run_id}/vector/search")
async def internal_vector_search(
    run_id: str,
    payload: dict[str, Any],
    x_internal_token: str | None = Header(default=None),
) -> dict[str, Any]:
    require_internal_token(x_internal_token)
    run = await _run_project(run_id)
    try:
        return await run_vector_search(payload, await _internal_runtime_config(run, payload))
    except Exception as error:
        raise _datasource_error(error) from error


@app.get("/internal/runs/{run_id}/files/{file_id}")
async def internal_get_file(
    run_id: str,
    file_id: str,
    x_internal_token: str | None = Header(default=None),
) -> Response:
    """A project file for a worker mid-run, scoped to the run's project."""
    require_internal_token(x_internal_token)
    run = await _run_project(run_id)
    content = await store.get_project_file_content(run.projectId or "", file_id)
    if content is None:
        raise HTTPException(status_code=404, detail=f"File {file_id} is not in this project")
    return Response(content=content, media_type="application/octet-stream")


@app.post("/internal/runs/{run_id}/files", response_model=ProjectFileRecord)
async def internal_store_file(
    run_id: str,
    request: Request,
    name: str = Query(min_length=1),
    x_internal_token: str | None = Header(default=None),
) -> ProjectFileRecord:
    """Store a document a worker generated; the node's output links to it."""
    require_internal_token(x_internal_token)
    run = await _run_project(run_id)
    return await store_project_file(
        run.projectId or "",
        name,
        "output",
        await request.body(),
        request.headers.get("content-type", "application/octet-stream"),
        run_id,
    )


@app.get("/internal/runs/{run_id}/secrets/{secret_name}")
async def resolve_internal_secret(
    run_id: str,
    secret_name: str,
    x_internal_token: str | None = Header(default=None),
) -> dict[str, str]:
    """Resolve a project secret by name for a worker mid-run (fix XF-01).

    Guarded by the internal token set; values are served only to holders of a
    valid internal identity and never persisted by the caller.
    """
    require_internal_token(x_internal_token)
    run = await store.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    project_id = run.projectId
    if not project_id:
        raise HTTPException(status_code=409, detail=f"Run {run_id} has no project scope")
    value = await store.get_project_secret(project_id, secret_name)
    if value is None:
        raise HTTPException(status_code=404, detail=f"Secret {secret_name} not found")
    return {"name": secret_name, "value": value}


@app.get("/internal/workflows/{workflow_id}")
async def get_internal_workflow(
    workflow_id: str,
    x_internal_token: str | None = Header(default=None),
) -> dict[str, Any]:
    """Serve a stored workflow definition to workers (docs 06 XU-3).

    The xflows.load_workflow activity fetches the definition at run time for
    SubWorkflow nodes that reference another workflow by id. Guarded by the
    internal token set.
    """
    require_internal_token(x_internal_token)
    workflow = await store.get_workflow(workflow_id)
    if not workflow:
        raise HTTPException(status_code=404, detail=f"Workflow {workflow_id} not found")
    if workflow.status == "archived":
        raise HTTPException(status_code=409, detail=f"Workflow {workflow_id} is archived")
    return {"id": workflow.id, "definition": workflow.model_dump(mode="json")}


# --- HITL approval endpoints (docs 06 XU-5, 04 §5) ---
async def _record_approval_signal(
    run_id: str,
    signal_name: str,
    payload: ApprovalDecisionRequest,
    caller: Caller,
) -> dict[str, Any]:
    run = await store.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    if run.status != "awaiting_review":
        raise HTTPException(
            status_code=409,
            detail=f"Run {run_id} is not awaiting review (status: {run.status})",
        )
    node_id = str(payload.evidence.get("nodeId", "") or "")
    signal_payload = {
        "nodeId": node_id,
        "reviewer": payload.reviewer or caller.name,
        "comment": payload.comment or "",
        "evidence": payload.evidence,
    }
    result = await temporal_gateway.signal_workflow(
        f"{run.workflowId}:{run_id}", signal_name, signal_payload
    )
    if not result.connected:
        raise HTTPException(
            status_code=503, detail=f"Temporal unavailable: {result.reason}"
        )
    event = await emit_event(
        run_id,
        "signal_received",
        node_id=node_id or None,
        payload={
            "signal": signal_name,
            "reviewer": signal_payload["reviewer"],
            "comment": signal_payload["comment"],
            "evidence": payload.evidence,
        },
        trace_id=run.traceId,
        event_key=f"approval:{run_id}:{signal_name}",
    )
    return {"eventId": event.id, "signal": signal_name}


@app.post("/runs/{run_id}/approve")
async def approve_run(
    run_id: str, payload: ApprovalDecisionRequest, caller: Caller = Depends(caller_dependency)
) -> dict[str, Any]:
    require_role(caller, "reviewer")
    run = await store.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    require_project_access(caller, run.projectId)
    result = await _record_approval_signal(run_id, "approve", payload, caller)
    return {"status": "signal_sent", **result}


@app.post("/runs/{run_id}/reject")
async def reject_run(
    run_id: str, payload: ApprovalDecisionRequest, caller: Caller = Depends(caller_dependency)
) -> dict[str, Any]:
    require_role(caller, "reviewer")
    run = await store.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    require_project_access(caller, run.projectId)
    if not payload.comment:
        raise HTTPException(status_code=422, detail="A comment is mandatory when rejecting")
    result = await _record_approval_signal(run_id, "reject", payload, caller)
    return {"status": "signal_sent", **result}


@app.post("/runs/{run_id}/request-changes")
async def request_changes_run(
    run_id: str, payload: ApprovalDecisionRequest, caller: Caller = Depends(caller_dependency)
) -> dict[str, Any]:
    require_role(caller, "reviewer")
    run = await store.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    require_project_access(caller, run.projectId)
    result = await _record_approval_signal(run_id, "request_changes", payload, caller)
    return {"status": "signal_sent", **result}


# --- Webhook trigger receiver (docs 06 XU-8) ---
@app.post("/webhooks/{trigger_id}")
async def webhook_receiver(trigger_id: str, request: Request) -> dict[str, Any]:
    trigger = await store.get_trigger(trigger_id)
    if not trigger or trigger.type != "webhook" or not trigger.enabled:
        raise HTTPException(status_code=404, detail=f"Webhook trigger {trigger_id} not found")
    body = await request.body()
    secret = str(trigger.config.get("signatureSecret", ""))
    if secret:
        provided = str(
            request.headers.get("x-webhook-signature", "")
        ).removeprefix("sha256=")
        if not hmac.compare_digest(webhook_signature(secret, body), provided):
            raise HTTPException(status_code=403, detail="Invalid webhook signature")
    delivery_id = (
        request.headers.get("x-delivery-id")
        or hashlib.sha256(body).hexdigest()
    )
    workflow_id = str(trigger.config.get("workflowId", ""))
    if not workflow_id:
        raise HTTPException(status_code=409, detail="Webhook trigger has no workflowId configured")
    idempotency_key = f"webhook:{trigger_id}:{delivery_id}"
    run = await _create_run_impl(
        workflow_id,
        RunRequest(
            input=str(trigger.config.get("input", body.decode("utf-8", errors="replace"))),
            idempotencyKey=idempotency_key,
            entryNodeId=trigger.config.get("nodeId"),
            metadata={"triggerId": trigger_id, "deliveryId": delivery_id},
        ),
        project_id=trigger.projectId,
    )
    return {"runId": run.id, "status": run.status}


# --- XWS event trigger receiver: SigV4-signed deliveries from XWS services ---
@app.post("/events/{trigger_id}")
async def event_receiver(trigger_id: str, request: Request) -> dict[str, Any]:
    trigger = await store.get_trigger(trigger_id)
    if not trigger or trigger.type != "event" or not trigger.enabled:
        raise HTTPException(status_code=404, detail=f"Event trigger {trigger_id} not found")
    body = await request.body()
    auth_header = request.headers.get("authorization", "")
    try:
        access_key_id = parse_auth_header(auth_header)["access_key"] if auth_header else ""
    except ValueError:
        raise HTTPException(status_code=403, detail="Invalid Authorization header")
    if not access_key_id or access_key_id != trigger.config.get("accessKeyId"):
        raise HTTPException(status_code=403, detail="Unknown access key")
    try:
        await verify_request(request, str(trigger.config.get("secretAccessKey", "")), body)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    delivery_id = (
        request.headers.get("x-delivery-id")
        or hashlib.sha256(body).hexdigest()
    )
    workflow_id = str(trigger.config.get("workflowId", ""))
    if not workflow_id:
        raise HTTPException(status_code=409, detail="Event trigger has no workflowId configured")
    idempotency_key = f"event:{trigger_id}:{delivery_id}"
    run = await _create_run_impl(
        workflow_id,
        RunRequest(
            input=body.decode("utf-8", errors="replace"),
            idempotencyKey=idempotency_key,
            entryNodeId=trigger.config.get("nodeId"),
            metadata={"triggerId": trigger_id, "deliveryId": delivery_id, "source": "xws-event"},
        ),
        project_id=trigger.projectId,
    )
    return {"runId": run.id, "status": run.status}


@app.get("/metrics")
async def metrics() -> PlainTextResponse:
    return PlainTextResponse(generate_latest().decode("utf-8"), media_type=CONTENT_TYPE_LATEST)
