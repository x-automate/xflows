# Node Catalog

The catalog is JSON-driven: a single shared file,
`packages/xflows-catalog/node-registry.json`, defines every component's identity,
visual metadata, params, config slots, required project configs, and implementation
status. All editor surfaces (canvas, palette, steps pane, properties panel, param modal)
read from it via `catalog/catalog-meta.js`.

## Catalog File Structure

```jsonc
{
  "version": 1,
  "categoryColors": { "I/O": { "fg": "...", "bg": "...", "dot": "..." }, /* 14 categories */ },
  "components": [
    {
      "id": "LiteLLM",           // componentId — the execution identity
      "name": "LiteLLM",         // display name
      "category": "LLM-Provider",
      "kind": "provider",        // input|output|transform|container|provider|tool|aux|router|llm
      "icon": "litellm",         // key into the inline SVG icon map (XFLOWS_ICONS)
      "desc": "Route model calls via LiteLLM provider gateway.",
      "status": "working",       // working|partial|planned
      "statusNote": "…",         // optional: why partial/planned and which wave fixes it
      "accepts": ["LLM-Provider"],          // containers only: categories it may nest
      "configs": [ { "name": "tracer", "label": "tracer", "accepts": ["Observability"] } ],
      "params": [ { "name": "model", "type": "text", "default": "openai/gpt-4o-mini" } ],
      "projectConfigs": [ { "key": "litellmApiKey", "label": "...", "type": "password",
                            "required": true, "default": "...", "help": "..." } ],
      "backendActivity": "xflows.execute_node"
    }
    // 51 components total
  ]
}
```

Field semantics:

| Field | Meaning |
|---|---|
| `id` | The `componentId` stored on workflow nodes; must match a backend executor (or fall through to passthrough) |
| `kind` | Rendering/behavior hint: `input`, `output`, `transform`, `container`, `provider`, `tool`, `aux`, `router`, `llm` |
| `status` | `working` — executor fully matches declared params; `partial` — runs but does not support all declared params; `planned` — inert placeholder |
| `statusNote` | Optional: why the node is `partial`/`planned` and which upgrade wave fixes it (XU-x) |
| `accepts` | Container only: categories that may be nested inside |
| `configs` | Container config slots (bottom ports) for attaching aux nodes via config edges |
| `params` | Parameter schema rendered by the properties panel/param modal (types: `text`, `textarea`, `number` + `step`, `select` + `options`, `bool`, `file` (uploads to the project and stores the id; `nameParam` holds its name), `hidden`). `visibleWhen: {param: [values]}` shows a param only where it applies |
| `projectConfigs` | Fields surfaced on the project Configs tab when this component is present in the flow |
| `backendActivity` | The Temporal activity that will execute this component (currently `xflows.execute_node` for all); unknown values are reported by `getUnsupportedComponents()` and block runs |

Status enforcement (XU-10):

- `planned` components are **visible but unplaceable** in the component panel (no drag,
  no double-click add) and fail authoring validation if present on the canvas.
- `partial` components are placeable and runnable; their `statusNote` is shown in the
  properties panel so users know the exact gaps.

Adapter modules:

- `catalog/catalog-meta.js` — `XFLOWS_CATALOG`, `CATEGORY_COLORS`, `XFLOWS_ICONS` (inline SVGs),
  `STATUS_META` (status chip styling), `isPlaceable(component)`,
  `getComponentMeta(id)` (O(1) lookup), `getRequiredProjectConfigs(nodes)`.
- `catalog/execution-map.js` — `BACKEND_EXECUTION_MAP` and `getUnsupportedComponents(nodes)`
  (unknown ids **and** `planned` components are unsupported).

## Component Status

| Status | Count | Components |
|---|---|---|
| working | 37 | Input, Output, PromptTemplate, LLM, OpenAIChat, AnthropicChat, LiteLLM, ApiCaller, HttpRequest, IfElse, Switch, Wait, Approval, AgentLoop, SchemaValidate, Codegen, SubWorkflow, JsonTransform, KnowledgeBase, XWSS3, XWSLambdaInvoke, XWSIAMEvaluate, XWSRelayNotify, XWSGatewayLLM, XWSAudit, WebSearch, Webhook, XWSEventTrigger, TraceLog, ErrorLog, DatabaseQuery, SpreadsheetRead, VectorSearch, PowerPointReport, PowerPointTemplate, PowerPointTemplateInspect, DelegationsMap |
| partial | 2 | VectorStore (pass-through placeholder; use KnowledgeBase for retrieval), LangfuseTracer (node params not applied; run-level tracing active) |
| planned | 12 | ReActAgent (XU-3), CodeExec, Summarizer, JsonParser, RegexExtract, Markdown, Tracer, LangsmithTracer (Wave 6), Guardrail, LoopOverItems (Wave 6), XWSDmsIntrospect, XWSApigwRegister |

The seven working XWS tools execute via the SigV4-signed XWS transport with
per-run AssumeRole credentials; the two remaining planned XWS tools are inert placeholders
pending XWS-side capabilities (DMS introspection, API GW registration). `Webhook` and
`XWSEventTrigger` (Trigger category) route a delivery's body to a specific entry node via
`NodeGraphRunner.entry_node_id`, activated per-project through `POST /projects/{id}/triggers`
(type `webhook` or `event`) — see the Trigger section below.
Wave 4 added the working `Approval` HITL gate (XU-5) — see the Control section below.
Wave 5 added the working `SchemaValidate`, `Codegen`, and `SubWorkflow` pipeline nodes
(XU-3/XU-6) and flipped `XWSGatewayLLM` to working (structured LLM outputs via the gateway).

Wave 1 control-flow semantics (XU-6):

- Edges may carry `when` predicates — a safe expression grammar (`==`, `!=`, `>`, `>=`,
  `<`, `<=`, `&&`, `||`, `!`, parentheses, string/number literals, dotted paths,
  `contains()`, `startsWith()`, `endsWith()`) evaluated against the upstream node's output
  payload. An edge only delivers when its predicate passes.
- Outgoing `error` edges catch node failures (after activity retries): the target receives
  `{value: "", error: {message, nodeId, componentId}}`. A node without an error edge fails
  the run; `onError: "continue"` passes the upstream payload downstream instead.
- Fan-in to one node from multiple upstream nodes merges deterministically: single input
  passes through untouched; multiple inputs produce `{value: <first edge>, branches: {edgeId: payload}, items: [...]}`.
  Every payload also names its sources (`sourceNodeId`, `branchSources`, `upstreamIds`) so
  templates can address each upstream as `{nodes.<id>}` — see [Template variables](#template-variables).
- A node that fails into its error branch skips every node that takes **data** from it,
  transitively, so a fan-in never runs on its surviving half (XP-12). Nodes fed by the error
  branch still run, so a recovery path can rejoin the Output; a merge after an untaken router
  branch is unaffected.
- Nodes execute level-by-level: independent nodes in the same level run concurrently.
- `Wait` pauses via a durable Temporal timer (`workflow.sleep`), not a blocked worker.
- `Approval` parks via durable Temporal signals (`approve`/`reject`/`request_changes`) with a
  timeout timer (`signalTimeoutS`, default 72h); the node value is the decision payload, so
  downstream `when` predicates route on `value.decision` (e.g. `value.decision == 'approved'`).
  Signals arrive via `POST /runs/{id}/approve|reject|request-changes`.

## Template variables

`PromptTemplate` (`template`, `system`, `outputSchema`), `ApiCaller` / `HttpRequest` (`url`, `headers`,
`body`), `KnowledgeBase` (`collection`, `query`), `WebSearch` (`query`, `baseUrl`, `categories`,
`engines`, `language`), `DatabaseQuery` (`sql`, `parameters`, `connection`, `schemaFilter`),
`VectorSearch` (`table`, `query`, `filter`), the PowerPoint nodes (`templateUrl`, `title`, `subtitle`,
`data`, `images`, `slides`, `fileName`) and `JsonTransform` (`template`) render placeholders
(XP-2, `xflows_engine/templating.py`):

| Placeholder | Resolves to |
|---|---|
| `{input}` / `{input.a.0.b}` | this node's input value; paths walk keys and list indexes (`-1` = last) and parse JSON text on the way |
| `{nodes.<id>}` / `{nodes.<id>.path}` | the value of a node wired **directly** into this one; a typo fails the node, naming the wired ids |
| `{error}` / `{error.message\|nodeId\|componentId}` | the failure delivered on an error edge (first one on a fan-in of error edges) |
| `{now}` | current time, UTC, ISO-8601 with microseconds |
| `{run.id}` / `{run.traceId}` | the run |
| `{config.<key>}` | the node's runtime config; **secret-shaped keys only in API Caller / HTTP `headers`, `query` and `body`** — never in a URL template, and never echoed in events or metadata |

Filters chain with `|`: `json` (JSON literal), `round[:n]`, `add:n`, `default:value` (a literal
number, `true`, `false` or `null` keeps its type, so `{input.day|default:0}` is a number in JSON),
`lookup:table` (JSON Transform), `upper`, `lower`, `url` (percent-encode), `base64`, `tz:zone`
(`UTC`, `+04:00`, seconds such as `14400`, or an IANA name). An argument starting with `$` is
a path: `{now|tz:$nodes.api_forecast.utc_offset_seconds}`. Structured values render as JSON,
missing ones as empty text (`null` under `|json`); unknown filters fail the node. Text that is not
a placeholder with one of these roots (`{name}`, JSON braces) is left as written, so existing
`{input}` templates render as before.

Aggregation filters (VP-5) read a list: `count`, `countby:<path>`, `groupby:<path>`, `sum[:path]`,
`uniq`. The argument is a dotted path **into each item** (`{nodes.sheet.records|countby:status}`),
never a `$` path; counting is exact-match, so fold synonyms through `lookups` first.
`countby`/`groupby` fail naming the item when the path is missing; `sum` lets a missing value add
nothing; `count` also counts an object's keys.

`{value|country[:field]}` (VP-6) resolves a country name from the bundled table — English or
Arabic, an alias, part of a compound (`UK - Bedfordshire Police`), or a typo of six letters or
more (`tajikstan`) — to `{iso3, iso2, name, nameAr, method}` or `null`; with a `field`, just that
field (`{input.country|country:iso2}` → `DE`). `method` is `exact`, `part` or `closest`. A name
that resolves to nothing (UNODC) stays `null`: the workflow decides, the template never guesses.
`flag://<iso2>` is a URL scheme the PowerPoint Report's `images` accepts: the bundled flag PNG,
no network.

## Categories (15)

| Category | Color dot | Components |
|---|---|---|
| I/O | slate | Input, Output |
| Prompt | violet | PromptTemplate |
| LLM | teal | LLM (container) |
| LLM-Provider | teal | OpenAIChat, AnthropicChat, LiteLLM |
| Tool | orange | HttpRequest, ApiCaller, WebSearch, CodeExec |
| Memory | blue | VectorStore, Summarizer |
| Knowledge | green | KnowledgeBase |
| Router | yellow | IfElse, Switch |
| Control | indigo | Wait, Approval, LoopOverItems |
| Parser | cyan | JsonParser, RegexExtract, JsonTransform |
| Agent | rose | ReActAgent, AgentLoop |
| Format | slate | Markdown |
| Observability | orange | Tracer, LangfuseTracer, LangsmithTracer, Guardrail, TraceLog, ErrorLog |
| Trigger | blue | Webhook, XWSEventTrigger |
| XWS | purple | XWSS3, XWSLambdaInvoke, XWSIAMEvaluate, XWSRelayNotify, XWSGatewayLLM, XWSDmsIntrospect, XWSApigwRegister, XWSAudit |
| Database | blue | DatabaseQuery, SpreadsheetRead, VectorSearch |
| Document | slate | PowerPointReport, PowerPointTemplate, PowerPointTemplateInspect, DelegationsMap |

## Component Reference

The tables below document every component exactly as declared in `node-registry.json`.
"Executed by" refers to the backend executor (see
[node execution reference](../reference/node-execution.md#built-in-executors)).

### I/O

| id | Params | Executed by | Notes |
|---|---|---|---|
| `Input` | — | `InputExecutor` | Entry point; executor returns the run's user input. No data input, but it carries an error output like every other executing node |
| `Output` | — | `OutputExecutor` | Marks the final output node; run output = its value. Terminal on success, so it has an error output but no data output |

### Prompt

| id | Params | Executed by |
|---|---|---|
| `PromptTemplate` | `template` (textarea, default `Answer concisely:\n\n{input}`), `system` (textarea, default `You are a helpful assistant.`), `outputSchema` (textarea, default empty) | `PromptTemplateExecutor` — renders [template variables](#template-variables) in all three; passes `system` and `outputSchema` downstream as metadata, so a schema can come from upstream data, e.g. `{nodes.inspect.fillSchema}` |

### LLM & Providers

`LLM` is the only container. It exposes three config slots: `tracer` (accepts Observability),
`memory` (accepts Memory), `tools` (accepts Tool), and accepts exactly one `LLM-Provider` child.

| id | Params | Notes |
|---|---|---|
| `OpenAIChat` | `model` (select: gpt-4o-mini / gpt-4o / gpt-4-turbo, default gpt-4o-mini), `temperature` (number, 0.7, step 0.1), `max_tokens` (number, 512) | Executed by `ChatLikeExecutor` |
| `AnthropicChat` | `model` (select: claude-haiku-4-5 / claude-sonnet-4-5 / claude-opus-4), `temperature` (0.7), `max_tokens` (1024) | Executed by `ChatLikeExecutor` |
| `LiteLLM` | `model` (text, default `openai/gpt-4o-mini`), `temperature` (0.2), `apiBase` (text, default empty = use the project's `litellmBaseUrl`), `skipSslVerify` (bool, default off — skip TLS certificate checks for an internal endpoint with a private CA) | Executed by `LiteLlmExecutor`; carries 3 required `projectConfigs` (below) |

`LLM` container itself: no params; at run time it is replaced by its promoted provider child.

Model resolution for chat executors: `params.model` → `runtimeConfig.litellmModel` → server
default; temperature: `params.temperature` → `runtimeConfig.temperature` → `0.2`.

Structured outputs (XU-4, Wave 2): every LLM provider accepts `outputSchema` (JSON Schema; else the
upstream Prompt's), `strictSchema` (default true) and `maxRepairAttempts` (default 1). When a schema is
set, the request carries OpenAI-compatible `response_format.json_schema`, with `strict` true only for
a schema strict mode accepts; the response is parsed
(code fences and prose tolerated) and validated (full validator when `jsonschema` is installed
in the worker, else a builtin type/required/enum/items subset). Invalid output triggers a repair
retry whose prompt embeds the schema, the raw output and the validation errors; a still-invalid
output fails the node loudly in strict mode, or is returned unvalidated with
`schemaValidated: false` + `schemaErrors` when strict is off. `max_tokens` is sent as
`max_tokens` in the request payload (XF-11).

LLM routing (Wave 2): the fallback chain is configurable via worker setting
`LITELLM_FALLBACK_MODELS` (comma-separated, default `openai/gpt-4o,vllm/…,ollama/…`) and per-run
`runtimeConfig.litellmFallbackModels`. When `runtimeConfig.xwsGatewayBaseUrl` is set, calls route
to the XWS Model Gateway `POST /v1/gateway/complete` instead (provider `xws-gateway`, optional
`gatewayStage` in the payload, `xwsGatewayApiKey` for auth; Wave 3 adds SigV4-signed transport
with per-run credentials — see [XWS tools](#xws) below).
Per-node usage is normalized to `{input, output, total, costUsd?}` and aggregated at the run
level into `metadata.usage = {inputTokens, outputTokens, totalTokens, costEstimateUsd, nodes}`
(XF-11; costs are estimates from a built-in price table, unknown models have no cost).

### Tool

| id | Params | Executed by |
|---|---|---|
| `HttpRequest` | `method` (GET/POST/PUT/PATCH/DELETE, default GET), `url`, `body_uses_input` (bool, true), `headers`, `body`, `responseType` (`text`/`json`) | `HttpRequestExecutor` — as ApiCaller; with no `body`, `body_uses_input` sends the upstream value (JSON when structured) on non-GET methods |
| `ApiCaller` | `method` (GET/POST/PUT/PATCH/DELETE), `url`, `query` (JSON object), `headers` (JSON object), `body`, `responseType` (`text`/`json`/`full`); node policy `timeoutS` (request timeout, default 30 s) and `retry` | `ApiCallerExecutor` (alias `ApiCall`) — **generic: calls any HTTP API, nothing API-specific.** `query` is URL-encoded and merged into the URL (lists repeat the key); secrets resolve in `headers`, `query`, `body`, and secret query values show as `***` in metadata and errors; a JSON body is sent as a form when `Content-Type` is `application/x-www-form-urlencoded`; `full` returns `{status, ok, headers, body}` without failing on 4xx/5xx. Otherwise non-2xx raises `HttpStatusError` (retried only for 408/425/429/5xx). See the [guide's recipes](../guides/persona-workflows.md#calling-any-api-with-the-api-caller) (XP-4, XP-16) |
| `WebSearch` | `query` (template), `topK` (1–50, default 5; `top_k` also read), `provider` (auto/searxng/duckduckgo), `baseUrl`, `categories`, `engines`, `language`, `timeRange`, `safeSearch`, `onEmpty` (pass/fail), `output` (text/json) | `WebSearchExecutor` — SearXNG through its JSON API when an instance is configured (`baseUrl`, else the project's `searxngBaseUrl`, else the stack's `SEARXNG_BASE_URL`), otherwise DuckDuckGo Lite. `text` is a numbered list citing URLs; `json` is `{query, provider, count, results: [{title, url, snippet, engine, score, publishedDate, imageUrl}], answers, suggestions, unresponsiveEngines}`. A failed request, or no results because every engine failed, fails the node. See the [guide](../guides/documents-data-search.md#web-search-with-searxng) |
| `CodeExec` | `code` (textarea, default `return input.toUpperCase();`) | Passthrough today (sandbox pending) |

### XWS

XWS (X Workload Service) tool nodes call the APIGen backbone over **SigV4-signed HTTPS**
(docs 05 §4/§7, 06 XU-2, 08 A8/A11/G-5). All four working executors share one transport:

- **Signing** — AWS SigV4 with service `xws`; canonical URI/query are built from the decoded
  path (single-encoding, idempotent) and query sorted by key with blank values kept;
  headers `x-amz-date`, `x-amz-content-sha256`, `x-xws-project` (project id) and
  `x-amz-security-token` (when session creds are present) are signed.
- **Per-run credentials** — the worker's embedded `CredentialVendor` vends STS
  credentials lazily per `(run_id, toolClass)` via iam-svc (backbone fixes A11/G-5: no
  static service keys on tool requests); the least-privilege role per toolClass comes
  from the `xws_role_arns` map (`XWS_ROLE_ARNS`, `toolClass=arn,...`), and credentials
  are cached per run + toolClass and refreshed 120s before expiry.
- **Retries** — retryable requests use exponential backoff (5 attempts, 0.2s base delay,
  per docs 05 §4); the client bounds each attempt with a 30s HTTP timeout.
- **Errors** — typed `XWSError` hierarchy: `XWSSignatureError`, `XWSCredentialError`,
  `XWSAllowlistError`, `XWSRequestError` (with `status_code`/`body`).

The engine executors dispatch through the `context.xws_client` seam (`packages/xflows-engine/
xflows_engine/executors/xws_tools.py`); the real client is built per run in the worker
(`apps/workers/app/activities.py`). No-op / simulated mode is used when XWS env settings are
absent. `AgentLoop` reuses the same route surface for model-initiated tool calls.

| id | Params | Route | Executed by |
|---|---|---|---|
| `XWSS3` | `operation` (select put/get/list_versions, default put), `key` (text), `bucket` (text, `apigen-artifacts`), `toolClass` (text, `s3`) | `PUT/GET /s3/{bucket}/{key}` (`list_versions` sends `?versions=true`) | `XWSS3Executor` |
| `XWSLambdaInvoke` | `functionName` (text), `bundleHash` (text), `toolClass` (text, `lambda`) | `POST /lambda/invoke/{functionName}` with `{payload, bundleHash}` + `Idempotency-Key: bundle-{bundleHash}` | `XWSLambdaInvokeExecutor` — functionName+bundleHash required |
| `XWSIAMEvaluate` | `principal` (text), `action` (text), `resource` (text), `toolClass` (text, `iam`) | `POST /iam/evaluate` with `{principal, action, resource, context}` | `XWSIAMEvaluateExecutor` — all three args required |
| `XWSRelayNotify` | `message` (textarea), `deepLink` (text), `channel` (text, default `console`), `toolClass` (text, `relay`) | `POST /relay/notify` with `{message, deepLink, channel, card}` | `XWSRelayNotifyExecutor` — message required |
| `XWSGatewayLLM` | `prompt` (textarea), `system` (textarea), `model` (text), `temperature` (number, 0.7), `maxTokens` (number, 1024), `outputSchema` (text), `toolClass` (text, `llm`) | `POST /v1/gateway/complete` with `{prompt, system, model, temperature, maxTokens, response_format}` | `XWSGatewayLLMExecutor` — working (Wave 5): strict json_schema response format when `outputSchema` is set, re-validated locally |
| `XWSDmsIntrospect` | `toolClass` (text, `dms-ro`), `readOnly` (bool, true) | — | Planned: DMS schema introspection (read-only) |
| `XWSApigwRegister` | `toolClass` (text, `apigw`) | — | Planned: API Gateway stage registration |
| `XWSAudit` | `action` (text), `resource` (text), `result` (select success/denied/error, default success), `category` (select control/data, default control), `toolClass` (text, `audit`) | `POST /events/append` with `{action, resource, result, category, params, requestId}` | `XWSAuditExecutor` — defaults `action` to `xflows:AuditEvent` and `resource` to `arn:xws:xflows:::run/{runId}` when omitted; requires the audit-svc `POST /events/append` route (IAM/SigV4-gated, alongside the existing `POST /events/verify`) |

The two remaining planned XWS nodes are inert placeholders pending XWS-side capabilities
(DMS introspection, API GW registration); they carry `toolClass` params so
per-role credential wiring is already declared.

### Trigger

Both Trigger nodes are graph entry points (`kind: input`): the node itself is a declarative
passthrough that echoes trigger metadata, while the actual HTTP delivery is routed to it via a
`TriggerRecord` (created with `POST /projects/{id}/triggers`) whose `config.nodeId` names this
node's id. `NodeGraphRunner.entry_node_id` (threaded from the trigger receiver through
`RunRequest.entryNodeId` and the Temporal workflow's `entry_node_id` arg) then delivers the
request body only to that node — every other zero-incoming-edge node in the graph gets `""`
instead of the run's `user_input`, so multiple entry points on one graph do not collide.

| id | Params | Executed by |
|---|---|---|
| `Webhook` | `path` (text, `/webhook`), `method` (select POST/PUT, default POST), `secretHeader` (text, `x-webhook-secret`) | `WebhookTriggerExecutor` — declarative passthrough; attaches trigger metadata. Activate with a `TriggerRecord` of type `webhook` (`config: {workflowId, nodeId, ...}`); deliveries land on `POST /webhooks/{trigger_id}`, HMAC-SHA256 verified against the trigger's auto-generated `signatureSecret` |
| `XWSEventTrigger` | `sourceService` (text), `eventType` (text) | `XWSEventTriggerExecutor` — declarative passthrough; attaches trigger metadata. Activate with a `TriggerRecord` of type `event`; deliveries land on `POST /events/{trigger_id}`, SigV4-verified (`app/xws_sigv4.py`, a stdlib port of `xws_common.sigv4`'s verification side) against the trigger's auto-generated `accessKeyId`/`secretAccessKey` key pair — hand that pair to the calling XWS service (e.g. a `lambda-svc` `FunctionTrigger`), which signs with its own existing `xws_common` signing code |

### Memory

| id | Params | Notes |
|---|---|---|
| `VectorStore` | `collection` (text, `docs`), `top_k` (number, 3), `query` (text, "") | **partial** — aux placeholder for the LLM `memory` slot; config edges are dropped at run time, so it has no effect. Use `KnowledgeBase` |
| `Summarizer` | `max_chars` (number, 200) | Transform (passthrough semantics today) |

### Knowledge

| id | Params | Executed by |
|---|---|---|
| `KnowledgeBase` | `collection` (default `default`), `query` (template, default `{input}`), `topK` (1–20, default 4; number or template), `minScore` (default 0; number or template), `onEmpty` (`pass`/`fail`), `output` (`text`/`json`) | `KnowledgeBaseExecutor` — BM25-ranks the project's documents in `collection` (uploaded on the Knowledge tab). `text` outputs cited passages: `[1] <doc> (passage n)\n<text>`; `json` outputs `{query, collection, count, results: [{docId, docName, chunkIndex, passage, score, text}]}` (XP-17). `metadata.knowledge.results` lists doc, passage and score. Needs a run that belongs to a project. Its own category, so it cannot be wired to the LLM memory slot, where it would be inert (XP-6) |

### Control

| id | Params | Executed by |
|---|---|---|
| `Wait` | `seconds` (number, 1) | Durable Temporal timer in the workflow (`workflow.sleep`), not the generic activity |
| `Approval` | `summary` (textarea), `signalTimeoutS` (number, 259200), `notifyChannel` (text, `console`), `notifyDeepLink` (text) | `ApprovalExecutor` + Temporal signal parking (XU-5) — see below |
| `SchemaValidate` | `schema` (textarea: JSON Schema as JSON text, or an object in imported JSON), `outputSchema` (text, named schema) | `SchemaValidateExecutor` — deterministic, no LLM; raises on any violation; schema text that is not valid JSON fails with its line and column (XP-3) |
| `Codegen` | `template` (text, `fastapi-arc1@1.4.0`) | `CodegenExecutor` — deterministic FastAPI stub generation; returns `{codeBundleRef, files, hash, template}` |
| `SubWorkflow` | `workflowId` (text) / `workflow` (text), `runtimeConfig` (textarea, JSON object) | Workers layer `SubWorkflowExecutor` seam — child Temporal workflow; see below |
| `LoopOverItems` | `batchSize` (number, 1) | Planned (Wave 6 items work) |

`Approval` semantics (Wave 4, XU-5): the engine executor builds an approval request
(`{runId, nodeId, summary, evidence, notify, signalTimeoutS}`) and resolves it through the
`context.await_approval` seam — implemented in the workers layer as a Temporal signal wait
(`approve`/`reject`/`request_changes` handlers) with a timeout timer that yields the
fail-closed `timeout` decision (04 §5). Before parking, the `xflows.prepare_approval`
activity persists `run_awaiting_review` to `run_events` and notifies reviewers via
`XWSRelayNotify` (card + deep link). The decision is recorded as `signal_received` by
`xflows.record_approval`; the node value is the decision payload
(`{"decision": "approved|rejected|request_changes|timeout", "reviewer", "comment", "evidence"}`)
so downstream `when` predicates route on `value.decision`
(the node payload is `{value: decision, approval: {...}}` — e.g. `value.decision == 'approved'`).
Decision aliases
(`approve`→`approved`, `reject`→`rejected`, `escalate`→`timeout`) normalize in both the
engine and the workers gate; unknown decisions fail closed to `timeout`.

`SubWorkflow` semantics (Wave 5, XU-3/XU-6): the workers layer dispatches child Temporal
workflows with per-node unique ids (`{runId}:{nodeId}`, or `{runId}:validate-N` per repair
round). Three dispatch shapes, resolved in order:

1. **Inline definition** — `params.workflowDefinition` (dict) starts `XFlowsWorkflow.run`
   with the embedded graph; non-string child input is JSON-encoded.
2. **APIGen registry** — `workflowId` of `apigen.generate` / `apigen.validate` /
   `apigen.deploy` starts the dedicated `ApiGen{Generate,Validate,Deploy}Workflow.run`
   child directly (dict input passed as-is; otherwise wrapped as `{"value": ...}`).
3. **Stored workflow** — any other id fetches the definition at run time via the
   `xflows.load_workflow` activity (API `GET /internal/workflows/{id}`, internal-token
   guarded) and starts `XFlowsWorkflow.run`; `params.runtimeConfig` is merged over the
   parent runtime config. A child that does not succeed fails the node.

### APIGen pipeline (Wave 5, docs 04 §2)

The pipeline ships as three durable Temporal workflows in `apps/workers/app/workflows.py`
rather than a stored graph; the API dispatches to them when a stored workflow's metadata
carries `{"apigen": "generate|validate|deploy"}` (same ids as the SubWorkflow registry):

- `ApiGenGenerateWorkflow.run` — classify (AgentLoop, schema-validated) → clarify loop
  (≤5 rounds, agent) → spec loop (≤5 rounds of AgentLoop + SchemaValidate + lint; invalid
  rounds retry with lint feedback) → Codegen → validate child workflow with ≤3 repair
  rounds (deterministic re-codegen on validation failure) → `review` Approval gate →
  IAM policy check → deploy child workflow → manifest. Terminals: `succeeded`,
  `rejected` (classification, review, or policy), `needs_input` (clarify exhausted),
  `failed` (spec lint exhausted, repair exhausted, deploy failure).
- `ApiGenValidateWorkflow.run` — invokes the `apigen-bundle-validator` Lambda; requires
  `bundleHash` (or `bundle.hash`).
- `ApiGenDeployWorkflow.run` — invokes the `apigen-deployer` Lambda with secret bindings
  (`*Ref` runtime entries map to `secretBindings`); builds the deploy manifest
  (`specHash`, `sandbox:/live:` aliases or Lambda-provided overrides, `deployedAt`).


### Router

| id | Params | Notes |
|---|---|---|
| `IfElse` | `contains` (text), `mode` (select warn/fail, default warn) | Contains-check router |

### Parser

| id | Params |
|---|---|
| `JsonParser` | `extract_path` (text, "") |
| `RegexExtract` | `pattern` (text, `\d+`), `flags` (text, `i`) |
| `JsonTransform` | `template` (JSON with placeholders), `lookups` (JSON object of tables) — **working**, `JsonTransformExecutor`: outside a JSON string a placeholder becomes a JSON literal, inside one it is escaped; the value is the parsed object. Invalid output fails with the position and an excerpt (XP-5) |

### Agent

| id | Params | Notes |
|---|---|---|
| `ReActAgent` | `max_steps` (number, 3), `tools` (text, `search,calculator`) | Planned (XU-3); superseded functionally by `AgentLoop` |
| `AgentLoop` | `maxIterations` (number, 5), `tokenCap` (number, 20000), `timeoutS` (number, 60), `allowlist` (text, `s3,lambda,iam,relay`) | Executed by `AgentLoopExecutor` — bounded tool-calling loop over XWS tools |

`AgentLoop` semantics (Wave 3, XU-3): the node drives a bounded reasoning/action loop against
the connected LLM container. Each turn sends the accumulated message history (JSON-encoded
prompt string) to `llm_chat`; the model must answer with a JSON envelope — either
`{"action": "tool", "tool": "<XWSS3|XWSLambdaInvoke|XWSIAMEvaluate|XWSRelayNotify>", "toolClass": "<class>", "args": {...}}`
(args are filtered to the tool's known arg keys) or `{"action": "final", "output": "<answer>"}`.
Tool calls are dispatched through the engine's `context.xws_client` seam (allowlist is
comma-separated **toolClasses**; a call to a class outside the allowlist or an unknown tool
yields an `{"error": ...}` observation appended to the transcript, not a node failure). The
loop ends with `stopReason` `final`, `timeout` (after `timeoutS`), `token_cap` (cumulative
usage tokens ≥ `tokenCap`), `invalid_envelope`, `invalid_action`, or `max_iterations`
(`maxIterations` tool turns consumed without a final answer) —
in every non-final case the node returns the error + transcript JSON as its value. The full
transcript, iterations, tokensUsed and stopReason are always attached to result metadata as
`agentLoop`, so the workers layer can persist them to `run_events`.

### Format

| id | Params |
|---|---|
| `Markdown` | `wrap` (select as-is/codeblock/quote/bullets, default as-is) |

### Observability

`Tracer`, `LangfuseTracer`, `LangsmithTracer` and `Guardrail` are `kind: "aux"` — they have no
data ports and attach through a config edge to the LLM container's `tracer` slot. `TraceLog` and
`ErrorLog` share the category but are `kind: "transform"`: ordinary inline nodes with a data
input, a data output and an error output.

| id | Params | projectConfigs | Executed by |
|---|---|---|---|
| `Tracer` | `level` (select info/debug/verbose), `destination` (select console/trace-panel/both) | — | Passthrough |
| `LangfuseTracer` | `host` (default https://cloud.langfuse.com), `publicKey`, `tags` (default `prod,web`) | `langfuseHost`, `langfusePublicKey`, `langfuseSecretKey` — all required | `LangfuseTracerExecutor` — passthrough + trace metadata |
| `LangsmithTracer` | `endpoint` (default https://api.smith.langchain.com), `project` (default `xflows`), `tags` (`prod,web`) | `langsmithEndpoint`, `langsmithProject`, `langsmithApiKey` — all required | `LangsmithTracerExecutor` — passthrough + trace metadata |
| `Guardrail` | `forbidden` (text, `password,secret`) | — | Passthrough |
| `TraceLog` | `message` (textarea), `level` (select debug/info/warn/error, default info), `fields` (JSON text, `{}`) | — | `TraceLogExecutor` — standalone (not LLM-specific); passes input through unchanged and attaches `metadata.trace = {level, message, fields, nodeId}`. Invalid `level` normalizes to `info`; invalid `fields` JSON falls back to `{"raw": <string>}` |
| `ErrorLog` | `level` (select debug/info/warn/error, default **error**), `message` (text prefix), `fields` (JSON text, `{}`), `includeInput` (bool, false), `rethrow` (bool, false) | — | `ErrorLogExecutor` — the terminus for a red **error edge**. Reads the `{value: "", error: {message, nodeId, componentId}}` envelope the engine delivers, attaches `metadata.errorLog` (and `metadata.trace`), and **returns the formatted message as its value** so the rest of the branch is not handed an empty string. On a plain data edge there is no envelope, so it logs the incoming value and passes it through. `rethrow: true` logs and then re-raises, so the run still fails — for branches that report rather than recover |

Note: actual Langfuse span creation happens in the worker (`apps/workers/app/tracing.py`) when
the `LANGFUSE_*` environment keys are configured; the node contributes config metadata to the
run (see [Observability](../observability.md#tracing-langfuse)).

### Database

| id | Params | Executed by | Notes |
|---|---|---|---|
| `DatabaseQuery` | `operation` (query/schema/list_tables), `sql` (template), `parameters` (JSON array bound to `$1`, `$2`, ...), `readOnly` (bool, default true), `maxRows` (default 1000), `timeoutS` (default 30), `resultFormat` (json/records/text), `schemaFilter` (`users`, `public.*`, `user%`), `connection` (DSN or `{config.<name>}` for another database) | `DatabaseQueryExecutor` | PostgreSQL, from the project's `databaseUrl`; a project without one gets an error. Reads run in a read-only transaction. Schema output reports column kinds (scalar/vector/json), primary and foreign keys. See the [guide](../guides/documents-data-search.md#reading-a-database) |
| `SpreadsheetRead` | `source` (project/upstream/base64), `fileId` (file, `.xlsx`), `sheet` (name or index), `headerRow` (auto/none), `synonyms` (JSON: field → header labels, Arabic or English), `columns` (JSON array of field keys), `maxRows` (default 300), `output` (json/text) | `SpreadsheetReadExecutor` | An Excel workbook as records keyed by their **sheet row number** (`{sheet, headerRow, columns, records: [{row, …fields}], rowCount}`). The header is found **by label** — two or more `synonyms` fields in one row — never by position, so columns can move between versions of the sheet. Dates become ISO-8601, times `HH:MM`, "غير محدد"/`tbd`/`-` become null; the list stops at the first row with no value. More rows than `maxRows` fails (never truncated). Through the `load_file` seam on both paths |
| `VectorSearch` | `table`, `query` (template), `topK`, `metric` (cosine/euclidean/dot), `filter` (JSON, matched against `metadataColumn`), `returnColumns`, `embeddingColumn`, `metadataColumn`, `minScore`, `output` (json/text) | `VectorSearchExecutor` | Similarity search over a pgvector table. A higher score is closer, whatever the metric; `minScore` 0 means no filter. Identifiers are validated and quoted |

### Document

| id | Params | Executed by | Notes |
|---|---|---|---|
| `PowerPointReport` | `mode` (generate/fill_template/hybrid), `templateSource` (none/upstream/project/url/base64), `templateId` (file), `templateUrl`, `templateBase64`, `data`, `images`, `placeholderMap`, `onMissing` (fail/keep/blank), `title`, `subtitle`, `slides`, `theme`, `includeSummarySlide`, `summaryTitle`, `fileName`, `output` (url/base64/metadata) | `PowerPointReportExecutor` | Generates a deck or fills a template, keeping its look. `url` stores the deck in the project and returns a download link. Returns `filled`, `unfilled`, `unusedKeys`, `warnings`; a fill that changed nothing fails. See the [guide](../guides/documents-data-search.md#filling-a-powerpoint-template) |
| `PowerPointTemplate` | `templateSource` (project/url/base64), `templateId` (file), `templateUrl`, `templateBase64` | `PowerPointTemplateExecutor` | Selects a template once; Inspect and Report read it from here |
| `PowerPointTemplateInspect` | `templateSource` (upstream/project/url/base64), `templateId`, `templateUrl`, `templateBase64`, `fields` (auto/tags/shapes/all), `maxSlides`, `output` (json/text) | `PowerPointTemplateInspectExecutor` | Lists every `{{tag}}`, text box and table with sample text (`fields`, `text`), and `fillSchema`, the JSON Schema of the data that fills them |
| `DelegationsMap` | `title` (template), `data` (template → `[{iso3, label, colour, detail[]}]`), `shade` (template → `{iso3: score}`), `classes` (JSON `[upper, label, range, fill]`), `unplaced` (template → `[{name, note}]`), `caption` (template), `mixedColour`, `fileName`, `output` (url/base64) | `DelegationsMapExecutor` | Report rows pinned on a **self-contained web page**: bundled Natural Earth 1:110m borders projected to Web Mercator SVG, one pin per country carrying the rows' labels (ranges collapse: `4-6,9`), a click opens each row's detail, pan/zoom/keyboard/PageUp-Down, Arabic RTL. Shaded by `shade` in `classes` (INFORM's five by default); no `shade` builds unshaded with the reason in the caption. A row the map cannot place is listed off the map, never guessed. Everything the rows carry is untrusted text: JSON payload block, `</` escaped, `textContent` only. Returns the file `url` (view/download on the Run page) plus `placed`/`unplaced`/`pins` |

## Extending the Catalog

Adding a new end-to-end node touches three places:

1. **Catalog entry** in `packages/xflows-catalog/node-registry.json` (category, params,
   optional `projectConfigs`, optional `status`/`statusNote`,
   `backendActivity: "xflows.execute_node"`).
2. **Backend executor** class in `packages/xflows-engine/xflows_engine/executors/` and
   registration in `xflows_engine/factory.py` (`create_default_registry`).
3. **Tests** in `packages/xflows-engine/tests/`, against real files or a real service where you
   can. A node is `working` only after a real run through the worker: its seam there is separate code
   from the fake a unit test injects.

Full walkthrough with code: [Generic nodes backend](../architecture/generic-nodes-backend.md#how-to-add-a-new-node-type).
