# REST API Reference

Base URL: `http://localhost:10101` (service `api`; all field names are camelCase, JSON bodies).
All routes are defined in `apps/api/app/main.py`; Pydantic models in `apps/api/app/models.py`.

- No user-facing auth today. The only protected route is the internal worker callback
  (`x-internal-token` header checked against `INTERNAL_API_TOKEN`; unset = check disabled).
- CORS: configurable origins (`CORS_ORIGINS`, default `http://localhost:10100`,
  `http://127.0.0.1:10100`), credentials enabled, all methods/headers.
- Errors use `HTTPException` with a `detail` string: 404 missing resource, 409 duplicate
  workflow id, 401 invalid internal token.

## Health

### `GET /health`

```json
{ "status": "ok", "temporal": "connected" }
```

`temporal` is `"connected"` or `"disconnected: <reason>"`. Probes Temporal connectivity
(lazily connects and caches the client).

## Users

| Method | Path | Body | Notes |
|---|---|---|---|
| POST | `/users` | `{email, name, authProvider?}` (`authProvider` defaults `"local"`) | Creates a user (id: uuid4) |
| GET | `/users` | — | List, newest first |
| GET | `/users/{user_id}` | — | 404 if missing |

## Projects

| Method | Path | Body | Notes |
|---|---|---|---|
| POST | `/projects` | `{id?, name, description?}` | Server defaults: `graph={"nodes":[],"edges":[]}`, `configs` defaults |
| GET | `/projects` | — | List, ordered by `updatedAt` desc |
| GET | `/projects/{project_id}` | — | 404 if missing |
| PATCH | `/projects/{project_id}` | any of `{name, description, graph, configs, metadata, lastRun}` | Partial update via `exclude_unset` merge |
| POST | `/projects/{project_id}/publish` | — | Owner. Copies the saved `graph` into `wf_<projectId>_published` with status `published`; version bumps only when the definition changed. 422 for an empty graph or no Output node. Returns `{workflow, invokePath}` (XP-8) |

`ProjectRecord`:

```json
{
  "id": "…", "ownerUserId": null, "name": "…", "description": null,
  "graph": { "nodes": [], "edges": [] },
  "configs": { "hasOpenAIKey": false, "model": "gpt-4o-mini",
               "temperature": 0.7, "maxTokens": 512 },
  "metadata": {}, "lastRun": null,
  "createdAt": "…", "updatedAt": "…"
}
```

Default `configs` come from `DEFAULT_CONFIGS` in `apps/api/app/store.py`.

## Triggers

| Method | Path | Body | Notes |
|---|---|---|---|
| GET | `/projects/{project_id}/triggers` | — | 404 if project missing |
| POST | `/projects/{project_id}/triggers` | `{type, enabled?, config?}` | `type`: `"time" \| "webhook" \| "event"`; id `trg_<10 hex>` |
| PATCH | `/projects/{project_id}/triggers/{trigger_id}` | `{enabled?, config?}` | 404 if trigger missing |

Example create body:

```json
{ "type": "time", "enabled": true,
  "config": { "queue": "support", "time": "09:00", "timezone": "Local" } }
```

## Knowledge base (XP-6)

Documents a `KnowledgeBase` node retrieves from: PDF, DOCX, PPTX and text files. The text is
extracted at upload (the file itself is not kept), chunked (≈800-char paragraph packs) and ranked
with BM25 at search time.

| Method | Path | Body | Notes |
|---|---|---|---|
| POST | `/projects/{project_id}/knowledge` | **JSON** `{name, collection?="default", content, contentType?="text/plain"}` for text, or **the file as the raw body** with `?name=<file>&collection=<name>` | Owner. See [Knowledge uploads](#knowledge-uploads). Returns the record without its content |
| GET | `/projects/{project_id}/knowledge[?collection=]` | — | List `KnowledgeDocumentRecord`s: `{id: kd_<12 hex>, projectId, collection, name, contentType, sizeBytes, chunkCount, createdAt}` |
| DELETE | `/projects/{project_id}/knowledge/{doc_id}` | — | Owner. 404 when the document is not in this project |
| POST | `/projects/{project_id}/knowledge/search` | `{query, collection?, topK?=4 (1–20), minScore?=0}` | Operator. `[{docId, docName, chunkIndex, score, text}]`, best first |
| POST | `/internal/runs/{run_id}/knowledge/search` | same as search | Internal token. Scoped to the run's project; 409 when the run has none. Used by the worker |

### Knowledge uploads

`POST /projects/{project_id}/knowledge` takes either body, chosen by `Content-Type`:

- `application/json` — `{name, collection, content, contentType}`; for text only (`.txt .md .markdown
  .csv .tsv .json .log`, or a `text/*` / `application/json` type).
- anything else — the file is the request body, `name` (≤ 200 chars, with its extension) and
  `collection` are query parameters. Accepts `.pdf`, `.docx`, `.pptx` and the text extensions above
  (text must be UTF-8).

```bash
curl -X POST "$API/projects/$PROJECT/knowledge?name=briefing.pdf&collection=traffic" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/pdf" --data-binary @briefing.pdf
```

The type is taken from the extension and checked against the file's header. The record's
`contentType` is `application/pdf` or the OOXML type, `sizeBytes` is the uploaded file's size, and
`chunkCount` counts the passages of the extracted text.

| Limit | Value |
|---|---|
| PDF, DOCX, PPTX as uploaded | 20 MB (413) |
| Text document as uploaded | 2 MB (413) |
| Text stored for any document, after extraction | 2 MB (413); a small file can exceed it |
| An OOXML file unzipped | 200 MB (413, zip-bomb guard) |

| Status | When |
|---|---|
| 413 | over a limit above |
| 415 | not a supported type; `.doc` / `.ppt` (save as DOCX / PPTX); the bytes do not match the extension; a PDF/DOCX/PPTX sent as JSON; a text file that is not UTF-8 |
| 422 | no `name`; empty file; damaged file; password-protected PDF; **a scanned PDF with no text layer**; no text found |

What is extracted: PDF text page by page; DOCX body paragraphs and tables in order, with Word
headings as markdown headings; PPTX one `## Slide N: <title>` section per slide with its text boxes,
tables and speaker notes. Not extracted: images and OCR, headers and footers, footnotes, text boxes
inside Word documents, charts and SmartArt. See [Documents, data and search](../guides/documents-data-search.md#knowledge-base)
for reading order and what to do with scans.

Collection names match `^[A-Za-z0-9_.-]{1,64}$`. Deleting a project deletes its documents.

## Project files

Templates selected on nodes and documents runs produce. The file is the request body, not JSON or
a multipart form. A generated deck's `url` is one of these download paths.

| Method | Path | Body | Notes |
|---|---|---|---|
| POST | `/projects/{project_id}/files?name=&kind=template` | the file; `Content-Type` is stored | Owner. Max 50 MB (413); empty → 422. Returns `ProjectFileRecord`: `{id: file_<16 hex>, projectId, runId, kind, name, contentType, sizeBytes, sha256, createdAt, url}` |
| GET | `/projects/{project_id}/files[?kind=]` | — | List records, newest first, without content |
| GET | `/projects/{project_id}/files/{file_id}/content` | — | Download, with `Content-Disposition: attachment`. 404 when the file is not in this project |
| DELETE | `/projects/{project_id}/files/{file_id}` | — | Owner |
| GET | `/internal/runs/{run_id}/files/{file_id}` | — | Internal token. Scoped to the run's project; 409 when the run has none. The worker's template and image reads |
| POST | `/internal/runs/{run_id}/files?name=` | the file | Internal token. Stores it as kind `output`. The worker's deck writes |

## Data sources (internal)

The worker reaches a project's database through the API.

| Method | Path | Body | Notes |
|---|---|---|---|
| POST | `/internal/runs/{run_id}/database/query` | the `DatabaseQuery` seam request, with `runtimeConfig` | Internal token. 422 is deterministic (bad SQL, bad config) and not retried; 502 is retried |
| POST | `/internal/runs/{run_id}/vector/search` | the `VectorSearch` seam request, with `runtimeConfig` | Same |

## Workflows

| Method | Path | Body | Notes |
|---|---|---|---|
| POST | `/workflows` | see below | 409 if id already exists |
| GET | `/workflows` | — | List, `createdAt` desc |
| GET | `/workflows/{workflow_id}` | — | One `WorkflowRecord`; 404 if missing |

Create body (`WorkflowCreateRequest`):

```json
{
  "id": "wf_support_assistant",
  "name": "Support Assistant",
  "description": "…",
  "nodes": [ { "id": "node_input", "componentId": "Input", "x": 0, "y": 0, "params": {} } ],
  "edges": [ { "id": "edge_1", "source": "node_input", "target": "node_prompt" } ],
  "metadata": { "projectId": "…", "tags": [] }
}
```

- Node: `{id, componentId, x?, y?, parent?, params?, retry?, timeoutS?, onError?}` — `parent`
  marks a nested provider child (promoted into its container at execution; see
  [node execution](node-execution.md#graph-normalization)).
- Edge: `{id, source, target, kind?, slot?, when?}` — `kind: "data"` (default) and `"error"`
  execute; `"config"` edges are designer metadata only.
- The body is the [workflow document](workflow-spec.md) (`workflow.schema.json`); extra fields
  such as `version`, `status` and `$schema` are ignored.
- `WorkflowRecord` adds `version` (starts at 1), `status` (`draft`), `createdAt`, `updatedAt`.
- Project test runs upsert `wf_<projectId>`; `POST /projects/{id}/publish` maintains
  `wf_<projectId>_published` for external callers.

## Runs

### `POST /workflows/{workflow_id}/runs[?wait=<seconds>]`

Body (`RunRequest`):

```json
{ "input": "What is XFlows?",
  "idempotencyKey": "optional-key",
  "metadata": { "runtimeConfig": { "litellmModel": "gpt-4o-mini",
                                   "litellmApiKey": "sk-…",
                                   "litellmBaseUrl": "http://localhost:10107" } } }
```

Response (`RunRecord`, returned immediately):

```json
{ "id": "run_ab12cd34ef56ab12", "projectId": null, "workflowId": "wf_support_assistant",
  "workflowVersion": 1, "status": "queued", "input": "…", "output": null, "error": null,
  "traceId": "trace_ab12cd34ef56ab12", "metadata": {}, "startedAt": null, "finishedAt": null }
```

Behavior:

- Run id `run_<16 hex>`; status `queued`; `RUNS_CREATED` counter increments.
- Idempotency: same `(workflowId, idempotencyKey)` within the TTL (default 24 h) returns the
  original run (Postgres advisory-locked; see [data model](data-model.md#idempotency)).
- Temporal start is fire-and-forget; if Temporal is unreachable the API runs the workflow locally
  in the background.
- `?wait=<seconds>` (0–120, XP-7) holds the request until the run is `succeeded`, `failed`,
  `cancelled`, `rejected`, `escalated` or `awaiting_review`, or the wait elapses, and returns the
  run as it stands — still `running` if time ran out (keep polling `GET /runs/{id}`). Above 120 → 422.
- **Output (XP-1).** `output` is text. When the Output node's value is structured (an object,
  list, number, boolean or null) it is JSON-encoded (UTF-8, not ASCII-escaped) and
  `metadata.outputFormat` is `"json"`; a string value is stored as-is with `"text"`. The
  `run_succeeded` event carries the same string.

### `POST /projects/{project_id}/runs`

Body (`ProjectRunRequest`):

```json
{ "input": "ticket text…",
  "idempotencyKey": "…",
  "metadata": { "runtimeConfig": { } },
  "workflow": { "name": "…", "description": "…", "nodes": [ … ], "edges": [ … ], "metadata": {} } }
```

Behavior:

- `ensure_project` auto-creates the project if absent.
- Upserts the project's implicit workflow with id `wf_{project_id}` (metadata gains
  `projectId` + `source: "project_run"`; version is **not** bumped on overwrite).
- Then starts the run exactly like the workflow endpoint (with `projectId` recorded).

### `GET /projects/{project_id}/runs`

List runs for a project, ordered by `COALESCE(started_at, created_at)` desc. 404 if project
missing.

### `GET /runs/{run_id}`

Single run record. Poll this for terminal status; the web client does so every ~1.2 s during
runs.

### `GET /runs/{run_id}/events/history?after_id=N`

Up to 2000 `RunEvent`s, ascending by event id. `after_id` (query, int) is the cursor. 404 if
run missing. See [run events](run-events.md).

### `GET /runs/{run_id}/events` (SSE)

Server-Sent Events stream. Same semantics as history but live:

- Query `after_id` or the `Last-Event-ID` header set the resume cursor.
- Polls the store every 0.2 s, batching up to 200 events per tick.
- SSE frames: `id:` = event id, `event:` = event type, `data:` = full `RunEvent` JSON.
- Self-terminates after 300 consecutive idle ticks (~60 s of silence); reconnecting clients
  should send `Last-Event-ID` (the browser `EventSource` does this automatically).
- 404 if run missing.

### `POST /internal/runs/{run_id}/events` (internal)

Worker → API event ingestion.

- Header: `x-internal-token: <INTERNAL_API_TOKEN>` (401 if mismatched when configured).
- Body: `{type, nodeId?, payload?, traceId?}` where `type` is one of the six event types.
- Side-effects: `run_started` → run becomes `running` (sets `startedAt` once);
  `run_succeeded` → `succeeded` + `output` from `payload.output`;
  `run_failed` → `failed` + `error` from `payload.error`; both set `finishedAt`.

## Metrics

### `GET /metrics`

Prometheus text exposition. API-registered metrics:

| Metric | Type | Labels |
|---|---|---|
| `xflows_runs_created_total` | Counter | — |
| `xflows_runs_completed_total` | Counter | `status` |
| `xflows_run_create_latency_seconds` | Histogram | — |

Worker metrics (port 10102) are listed in [Observability](../observability.md#metrics).

## Error Semantics

| Status | When |
|---|---|
| 404 | Unknown user/project/trigger/workflow/run (+ detail naming the id) |
| 409 | `POST /workflows` with an existing id |
| 401 | Internal event endpoint with wrong/missing token (when token configured) |
| 422 | Pydantic validation errors (FastAPI default) |

Node-level execution errors (bad URL params, cycles, LiteLLM failures) are **not** HTTP errors —
they surface as `run_failed` events with the error string, keeping the run lifecycle intact.
