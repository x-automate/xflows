# Node Execution Engine

How a workflow graph becomes executed node-by-node. One engine,
`packages/xflows-engine/xflows_engine`, powers both execution paths: the Temporal worker and the
API's local fallback (see [design rationale](../architecture/generic-nodes-backend.md)).

## Pipeline

```
raw graph (workflow record: nodes[] + edges[])
  └─ normalize_workflow_graph(nodes, edges)
  └─ topo_sort(nodes, edges)                    # Kahn's algorithm; cycle ⇒ ValueError
  └─ NodeGraphRunner(nodes, edges, user_input)
       └─ run(execute) → (outputs, order)       # sequential, topological
  └─ resolve_output_node_id(order)              # run output selection
```

### Graph normalization

`normalize_workflow_graph` (`nodes/graph.py`):

- Groups nodes by `parent`; for each top-level node, merges its **first child** (provider child)
  into it:
  - merged `componentId` = child's `componentId`
  - merged `params` = `{**parent.params, **child.params}` (child wins, except that an empty child
    value does not erase a parent's: the editor writes every catalog param of a provider)
  - merged node gains `providerComponentId = child.componentId`
- Nodes with a `parent` are removed from the executable graph (containers run their children by
  promotion, not as separate steps).
- Edges are filtered to `kind` `"data"` or `"error"` (missing kind defaults to `"data"`);
  `config` edges are designer metadata only. Edges referencing removed/unknown node ids are dropped.

Example (tested): `LLM` container with nested `LiteLLM` child → single node with
`componentId="LiteLLM"`, merged `model` param, `providerComponentId="LiteLLM"`.

### Topological execution

- Kahn's algorithm over data and error edges; a cycle raises
  `ValueError("Workflow graph contains a cycle")` → run fails.
- Nodes run level by level (`execution_batches`); nodes in the same level run concurrently.
- Input per node: one delivery passes through as-is plus `sourceNodeId`; several are merged into
  `{value: <first edge's value>, branches: {edgeKey: payload}, branchSources: {edgeKey: sourceId},
  items: [...]}`. Every payload carries `upstreamIds` (all wired sources). Templates use these to
  resolve `{nodes.<id>}` ([template variables](../features/node-catalog.md#template-variables)).
- Root nodes (no incoming edge) receive `{"value": user_input}` — the run's input text.
- A node with incoming edges but no delivery (untaken `when` branch) is `skipped`.
- **Failure propagation (XP-12).** A node that fails and has an error edge is `failed_routed`;
  its error edges deliver `{value: "", error: {message, nodeId, componentId}}`. Every node that
  takes *data* from it — and from those, transitively — is `skipped`, so a fan-in never runs on
  its surviving half. A node fed by the error branch (directly or downstream of it) still runs, so a
  recovery path can rejoin the Output. Without an error edge the run fails, unless the node has
  `onError: "continue"` (passes its input on as `failed_continued`). The run's `error` names the
  node: `Node api_forecast (ApiCaller) failed: HTTP 404 Not Found from GET …` (XP-14).
- **Retries (XP-15).** A node's `retry` policy (default 3 attempts) applies only to failures a
  retry can fix — network errors, timeouts, HTTP 408/425/429/5xx and anything unclassified.
  Configuration and data errors (`ValueError` family: missing params, template, schema and JSON
  errors) and other HTTP 4xx fail on the first attempt (`xflows_engine/errors.py::is_retryable`;
  executors can raise `NodeError(retryable=…)`). The worker raises `ApplicationError(non_retryable=True)`
  for those, so Temporal stops; the API's local path breaks its retry loop.
- **Worker error messages (XP-14).** Temporal wraps a failed activity as "Activity task failed";
  the workflow re-raises the cause's message, so error branches and `run.error` carry the real
  reason.

### Output selection

`resolve_output_node_id(order)`: the first node with `componentId == "Output"`, else the last
node in topo order. The run's `output` is that node's `value`.

## Core Building Blocks

| Module | What it provides |
|---|---|
| `base.py` | `BaseNodeExecutor` — declares `component_ids: tuple[str, ...]`; `async execute(node, input_payload, context) -> NodeExecutionResult` |
| `result.py` | `NodeExecutionResult(value, metadata)`; `to_payload()` → `{"value": value, **metadata}` |
| `context.py` | `NodeExecutionContext(run_id, trace_id, user_input, llm_chat, http_request, runtime_config, xws_client?, await_approval?, start_child_workflow?, knowledge_search?, database_query?, vector_search?, generate_presentation?, inspect_presentation?)` — injected dependencies; identical signatures in both services (worker's `llm_chat` returns a dict `{model, provider, content, usage}`). `http_request(method, url, *, headers=None, body=None)` — executors pass headers/body only when set, so `(method, url)` fakes still work. `knowledge_search({collection, query, topK, minScore})` → ranked passages: the API searches its store, the worker calls `POST /internal/runs/{runId}/knowledge/search` |
| `templating.py` | Template variables and filters (`render_text`, `render_json`), used by Prompt, API Caller/HTTP, Knowledge Base and JSON Transform (XP-2) |
| `knowledge.py` | Stdlib chunking (`chunk_text`) and BM25 ranking (`rank_chunks`) for the knowledge base (XP-6) |
| `presentations.py` | PowerPoint inspection and rendering, and `PresentationService`, which implements both presentation seams given how a process reaches stored files. Imports `python-pptx` lazily |
| `params.py` | Coercing params that arrive as typed JSON or as editor text (`coerce_bool`, `coerce_int`, `coerce_float`) |
| `registry.py` | `NodeRegistry(default_executor)` — maps each `component_id` → executor; `dispatch(node, input_payload, context)` falls back to the default (passthrough) executor for unknown `componentId`s |
| `graph.py` | `normalize_workflow_graph`, `topo_sort`, `NodeGraphRunner` |
| `factory.py` | `create_default_registry()` — wires the built-in executors |

## Built-in Executors

| Executor class | componentId(s) | Behavior |
|---|---|---|
| `InputExecutor` | `Input` | value = the run's user input |
| `PromptTemplateExecutor` | `PromptTemplate` | renders `params.template` with `{input}` replaced by the upstream value; metadata `{"system": params.system \| default}` consumed by chat nodes |
| `ChatLikeExecutor` | `LLM`, `OpenAIChat`, `AnthropicChat`, `ReActAgent` | calls `context.llm_chat(prompt, system (if str), model_hint, temperature)`; metadata `{provider, model, usage}` (worker) / `{model}` (API fallback) |
| `LiteLlmExecutor` | `LiteLLM` | same chat call; metadata adds `provider: "litellm"`, `apiBase` (`params.apiBase` \| `runtimeConfig.litellmBaseUrl`); `params.skipSslVerify` sends `verify_ssl=False` to the router (metadata `sslVerify: false`) |
| `HttpRequestExecutor` | `HttpRequest` | `params.method` (default GET), `params.url` required — `ValueError("HttpRequest requires a URL")`; returns response text |
| `ApiCallerExecutor` | `ApiCaller`, `ApiCall` | same; method upper-cased; metadata `{"status": "ok", "method", "url"}` |
| `WebhookTriggerExecutor` | `Webhook`, `WebhookTrigger` | declarative passthrough; metadata `{"trigger": "webhook", "webhook": {path, method, secretHeader}}` |
| `LangfuseTracerExecutor` | `LangfuseTracer` | passthrough; metadata `{"traceProvider": "langfuse", "traceConfig": {host, publicKey, tags}}` |
| `LangsmithTracerExecutor` | `LangsmithTracer` | passthrough; metadata `{"traceProvider": "langsmith", "traceConfig": {endpoint, project, tags}}` |
| `OutputExecutor` | `Output` | passthrough — marks the terminal output |
| `WebSearchExecutor` | `WebSearch` | SearXNG JSON API or DuckDuckGo Lite through `http_request`; a failure fails the node |
| `DatabaseQueryExecutor` | `DatabaseQuery` | query, schema and table listing via the `database_query` seam, implemented by `apps/api/app/datasources.py`; the worker calls it through `POST /internal/runs/{id}/database/query` |
| `VectorSearchExecutor` | `VectorSearch` | pgvector similarity search via the `vector_search` seam, in the same module; a higher score is closer |
| `PowerPointReportExecutor` | `PowerPointReport` | generates or fills a `.pptx` via `generate_presentation`. Rendering happens in the process running the node; stored files travel through the file endpoints, not workflow payloads |
| `PowerPointTemplateExecutor` | `PowerPointTemplate` | selects a template and hands its reference to the nodes below |
| `PowerPointTemplateInspectExecutor` | `PowerPointTemplateInspect` | lists a template's fields, and the schema that fills them, via `inspect_presentation` |
| `PassthroughExecutor` | (default) | unknown componentIds pass the value through |

Note: tracer and webhook nodes do not perform external calls at this layer — they annotate run
metadata. Actual Langfuse spans are opened by the worker's `LangfuseTracer`
(`apps/workers/app/tracing.py`) around every activity when `LANGFUSE_*` env keys are set.

## Model Resolution

For chat-family executors (`ChatLikeExecutor`, `LiteLlmExecutor`):

1. **model**: `params.model` → `runtimeConfig["litellmModel"]` → server default
   (`LITELLM_MODEL_ALIAS`, default `gpt-4o-mini`).
2. **temperature**: `params.temperature` → `runtimeConfig["temperature"]` → `0.2`.
3. **system prompt**: upstream `PromptTemplate` metadata `system` if present (string).
   **Response schema**: the LLM's `outputSchema`, else one rendered by the upstream `PromptTemplate`.
   `strict` is sent only for a schema strict mode accepts (every object closed with all its properties
   required, every array with `items`), since OpenAI and Azure answer HTTP 400 otherwise. The output is
   validated here either way.
4. **API key / base URL**: `runtimeConfig["litellmApiKey"]` → settings
   (`LITELLM_API_KEY` → `LITELLM_MASTER_KEY`); base URL: LiteLLM node `params.apiBase` (when
   non-empty) → `runtimeConfig["litellmBaseUrl"]` → `LITELLM_BASE_URL`. A trailing `/v1` is
   stripped, and an explicit node `apiBase` bypasses `xwsGatewayBaseUrl` routing. A LiteLLM node
   still holding the old auto-persisted catalog defaults (`apiBase: http://litellm:4000`,
   `model: openai/gpt-4o-mini`) defers to the project's `litellmBaseUrl` / `litellmModel`.

`runtimeConfig` is resolved by the API at run creation: the project's stored configs, overlaid by
the caller's inline `metadata.runtimeConfig`, plus a `<key>Ref` for every stored project secret
not supplied inline (resolved by the worker at execution time). Trigger-fired runs get the same
project config. Inline secret values are redacted (`***`) in the persisted run record.

## Model Routing (Fallback Chain)

`LiteLLMRouter` (`apps/workers/app/provider_router.py`) — used only on the worker path (the API
fallback calls LiteLLM directly with a single candidate model):

- POSTs `{model, messages, temperature}` to `{base}/v1/chat/completions` (httpx, 60 s timeout).
- Candidate chain: the node's model hint, then `runtimeConfig["litellmModel"]`, then the
  default fallback chain (minus duplicates):
  1. `openai/gpt-4o`
  2. `vllm/meta-llama/Llama-3.1-8B-Instruct`
  3. `ollama/llama3.1:8b`
- Each candidate is tried in order on any failure (HTTP ≥400 or exception); the first success
  returns `{model, provider, content, usage}` (provider looked up from a static
  `CAPABILITY_REGISTRY`). All failing ⇒ `RuntimeError("LiteLLM routing failed: …")`.
- Model names are sent **verbatim** — no prefix trimming (see root README).

`CAPABILITY_REGISTRY` (static capability map):

| Model | Provider | Tools | Context |
|---|---|---|---|
| `openai/gpt-4o` | OpenAI | yes | 128k |
| `openai/gpt-4o-mini` | OpenAI | yes | 128k |
| `ollama/llama3.1:8b` | Ollama | no | 8192 |
| `vllm/meta-llama/Llama-3.1-8B-Instruct` | vLLM | yes | 8192 |

## Temporal Execution Model

`apps/workers/app/workflows.py` — `XFlowsWorkflow` (`@workflow.defn(name="XFlowsWorkflow.run")`):

1. Validate the definition payload into `WorkflowDefinition` (Pydantic).
2. Normalize + topo-sort exactly as above.
3. For each node, call activity **`xflows.execute_node`** with
   `[node, input_payload, run_id, trace_id, runtime_config]`:
   - `schedule_to_close_timeout = 120 s`
   - `RetryPolicy`: initial 1 s, max interval 20 s, max attempts 3
4. Call activity **`xflows.complete_run`** with `[run_id, trace_id, "succeeded"|"failed", payload]`
   (30 s schedule-to-close); on failure the error is re-raised after emitting `run_failed`.
5. Returns `{runId, traceId, status, output}`.

`xflows.execute_node` (`apps/workers/app/activities.py`) additionally:

- wraps execution in the `xflows_node_execution_seconds` histogram and
  `xflows_node_executions_total{component,status}` counter,
- opens a Langfuse span (`node:{componentId}`) around execution with the input payload,
- emits `node_started` / `node_succeeded` / `node_failed` to the API.

Replay determinism: the workflow imports `WorkflowDefinition` and the node engine under
`workflow.unsafe.imports_passed_through()`.

## Local Fallback Path

`execute_local_run` (`apps/api/app/main.py`): background task that sets the run `running`,
normalizes the graph, wires `llm_chat` → direct LiteLLM HTTP call (single candidate model,
60 s timeout) and `http_request` → httpx (30 s), then runs the same registry dispatch, emitting
the same events. Differences vs worker path: single-candidate model resolution (no fallback
chain) and no Langfuse spans — otherwise identical semantics.

## Adding a Node Type

Step-by-step guide with code: [Generic nodes backend](../architecture/generic-nodes-backend.md#how-to-add-a-new-node-type)
— summary: create the executor in `packages/xflows-engine`, register it in `factory.py`, add tests,
and add the catalog entry (see [node catalog](../features/node-catalog.md#extending-the-catalog)).
