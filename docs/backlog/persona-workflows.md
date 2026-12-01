# Backlog — Persona Workflows

Epic for running a chat system's **personas** on XFlows. Each persona has:

1. an **orchestrator agent** (lives in the chat system, owns the persona's identity and reply),
2. a **main workflow** the orchestrator triggers (e.g. answer from a knowledge base),
3. a **gauge workflow** that feeds the persona's right-hand panel (charts, scores, weather).

A validation pass ran two reference workflows through the real API and found the gaps each
story below closes. How to use the result: [Persona workflows guide](../guides/persona-workflows.md).

## Definition of Done (every story)

- Acceptance criteria are met and each has at least one automated test.
- Engine, API, worker and web suites pass; `ruff check` and `eslint` are clean; `vite build` succeeds.
- The reference docs listed in the story are updated in the same change.
- The two reference workflows in `packages/workflow-spec/examples/personas/` still run end to end.

## Story map

| ID | Story | Area | Size | Depends on | Status |
|---|---|---|---|---|---|
| [XP-1](#xp-1--run-output-is-json-when-the-workflow-returns-structured-data) | Run output is JSON when the workflow returns structured data | API | S | — | Done |
| [XP-2](#xp-2--template-variables-in-node-params) | Template variables in node params | Engine | M | — | Done |
| [XP-3](#xp-3--schema-validate-accepts-a-schema-typed-in-the-editor) | Schema Validate accepts a schema typed in the editor | Engine, web | XS | — | Done |
| [XP-4](#xp-4--api-caller-and-http-send-templated-urls-headers-and-bodies) | API Caller and HTTP send templated URLs, headers and bodies | Engine, API, worker | M | XP-2 | Done |
| [XP-5](#xp-5--json-transform-node) | JSON Transform node | Engine, catalog | M | XP-2 | Done |
| [XP-6](#xp-6--knowledge-base-from-uploaded-files) | Knowledge base from uploaded files | Engine, API, worker, web | L | XP-2 | Done |
| [XP-7](#xp-7--synchronous-run-mode-for-tool-calls) | Synchronous run mode for tool calls | API | S | XP-1 | Done |
| [XP-8](#xp-8--publish-a-project-workflow-for-external-callers) | Publish a project workflow for external callers | API, web | S | — | Done |
| [XP-9](#xp-9--workflow-schema-matches-what-the-editor-writes) | Workflow schema matches what the editor writes | Spec | S | — | Done |
| [XP-10](#xp-10--importexport-tab) | Import/Export tab | Web | M | XP-8, XP-9 | Done |
| [XP-11](#xp-11--persona-reference-workflows-and-guide) | Persona reference workflows and guide | Docs, examples | S | all | Done |
| [XP-12](#xp-12--a-failed-upstream-skips-the-nodes-that-depend-on-its-data) | A failed upstream skips the nodes that depend on its data | Engine | S | — | Done (found during XP-11) |
| [XP-13](#xp-13--the-run-page-runs-the-latest-saved-graph-and-validates-it) | The Run page runs the latest saved graph and validates it | Web | XS | — | Done (found in use) |
| [XP-14](#xp-14--failures-carry-the-real-reason-on-the-worker-path) | Failures carry the real reason on the worker path | Worker | S | — | Done (found in use) |
| [XP-15](#xp-15--deterministic-failures-are-not-retried) | Deterministic failures are not retried | Engine, API, worker | S | XP-14 | Done (found in use) |
| [XP-16](#xp-16--a-generic-api-caller-for-any-http-api) | A generic API Caller for any HTTP API | Engine, API, worker, catalog | M | XP-4 | Done |
| [XP-17](#xp-17--knowledge-base-files-search-workflow) | Knowledge base files search workflow | Engine, catalog, examples | S | XP-6 | Done |
| [XP-18](#xp-18--fill-any-powerpoint-template) | Fill any PowerPoint template | Engine, API, worker, web, catalog | L | XP-2 | Done (found in use) |
| [XP-19](#xp-19--web-search-through-searxng) | Web search through SearXNG | Engine, catalog, deploy | S | XP-2 | Done |
| [XP-20](#xp-20--read-a-projects-own-database-safely) | Read a project's own database safely | Engine, API, worker, catalog | M | XP-2 | Done (found in use) |

Sizes: XS < ½ day · S ≈ 1 day · M ≈ 2–3 days · L ≈ 1 week.

Test paths below are relative to `packages/xflows-engine/tests/` (engine), `apps/api/tests/`
(API), `apps/workers/tests/` (worker) and `apps/web/src/` (web).

---

## XP-1 — Run output is JSON when the workflow returns structured data

**As** a chat system reading `run.output`,
**I want** structured workflow results serialised as JSON,
**so that** I can parse the gauge `run` object instead of a Python `repr`.

Found: the local engine path stored `str(dict)` (`{'status': 'ok', ... None, False}`); the
worker path assigned the raw dict to a `TEXT` column.

**Acceptance criteria**

1. Given the Output node's value is a dict or list, when the run succeeds, then `run.output` is
   that value encoded with `json.dumps` (UTF-8, not ASCII-escaped) on both the local and the
   worker path.
2. Given the value is a string, then `run.output` is the string unchanged.
3. `run.metadata.outputFormat` is `"json"` for structured values and `"text"` for strings, so a
   caller can tell `"42"` (text) from `42` (JSON).
4. The `run_succeeded` event's `payload.output` carries the same string as `run.output`.

**Test cases** — `test_persona_runtime.py`

| ID | Case | Test |
|---|---|---|
| TC-XP1-01 | Local path, dict output → valid JSON string, `outputFormat=json`, same string in the event | `RunOutputTests.test_local_dict_output_is_json` |
| TC-XP1-02 | Local path, string output unchanged, `outputFormat=text` | `RunOutputTests.test_local_text_output_unchanged` |
| TC-XP1-03 | Worker path (internal `run_succeeded` with a dict) → JSON string | `WorkerRunOutputTests.test_worker_dict_output_is_json` |
| TC-XP1-04 | Non-ASCII (`°C`, `·`) survives unescaped | `RunOutputTests.test_local_dict_output_is_json` |

Docs: `reference/api-reference.md` (runs), `reference/run-events.md`.

---

## XP-2 — Template variables in node params

**As** a workflow author,
**I want** to reference more than one upstream value, fields inside JSON, the error, the clock
and project config in a node's text params,
**so that** a prompt can combine the user's question with retrieved passages, and a gauge can
carry its arguments past an API call.

Found: `PromptTemplate` replaced only `{input}` with the first upstream value.

**Acceptance criteria**

1. Placeholders: `{input}`, `{input.<path>}`, `{nodes.<nodeId>}` / `{nodes.<nodeId>.<path>}`
   (any node wired *directly* into this one), `{error}` / `{error.message|nodeId|componentId}`,
   `{now}`, `{run.id}`, `{run.traceId}`, `{config.<key>}`.
2. Paths walk dict keys and list indexes (negative indexes count from the end) and parse JSON
   text on the way, so `{input.daily.temperature_2m_max.0}` works on an API's raw response.
3. Filters chain with `|`: `json`, `round[:n]`, `add:n`, `default:value` (a literal number,
   `true`, `false` or `null` keeps its type), `lookup:table`,
   `upper`, `lower`, `url`, `tz:zone` (`UTC`, `+04:00`, seconds, or an IANA name). A filter
   argument starting with `$` is read as a path (`{now|tz:$nodes.forecast.utc_offset_seconds}`).
4. Structured values render as JSON, never as a Python `repr`; a missing value renders as an
   empty string (`null` under `|json`).
5. Text that is not a known placeholder — `{name}`, JSON braces — is left untouched, so
   existing templates render exactly as before.
6. Secret-shaped config keys (`*ApiKey*`, `*Secret*`, `*Token*`, …) resolve only where the
   node allows secrets (API Caller / HTTP headers — widened to `query` and `body` in XP-16);
   anywhere else the node fails with an error naming the placeholder, and secrets never appear in
   run events.
7. An unknown filter, a malformed filter argument, or `{nodes.<id>}` naming a node that is not
   wired in fails the node with a message naming the placeholder.
8. `PromptTemplate` renders both `template` and `system`; on a fan-in of error edges `{error}`
   is the first failure.

**Test cases** — `test_templating.py`

| ID | Case | Test |
|---|---|---|
| TC-XP2-01 | `{input}` unchanged for strings; dicts render as JSON | `test_input_string_and_structured_values` |
| TC-XP2-02 | Paths into JSON text, list index, negative index | `test_paths_parse_json_text_and_index_lists` |
| TC-XP2-03 | `{nodes.<id>}` resolves each direct upstream; typo fails | `test_nodes_reference_each_direct_upstream` |
| TC-XP2-04 | `{error}` / `{error.nodeId}`, `{error|json}`, first error of a cascade | `test_error_placeholders` |
| TC-XP2-05 | Filters: json, round, add, default (incl. `$path` and typed literals), lookup, upper, lower, url | `test_filters` |
| TC-XP2-06 | `{now}` is UTC ISO-8601; `tz:+04:00`, `tz:Asia/Dubai`, `tz:14400`, `tz:$path` | `test_now_and_timezones` |
| TC-XP2-07 | Unknown placeholders and JSON braces are left as written; `{run.*}` | `test_unknown_placeholders_are_left_alone` |
| TC-XP2-08 | Secret config refused outside headers, allowed inside | `test_secret_config_is_gated` |
| TC-XP2-09 | Unknown filter / bad argument → error naming the placeholder | `test_unknown_filter_fails_loudly` |
| TC-XP2-10 | Prompt renders `system` too; runner exposes `sourceNodeId` / `branchSources` / `upstreamIds` | `test_prompt_template_renders_system_and_fan_in` |
| TC-XP2-11 | Prompt variables reach the model through the API | `test_persona_runtime.py::LlmPromptTests` |

Docs: `features/node-catalog.md` (template variables), `reference/node-execution.md`.

---

## XP-3 — Schema Validate accepts a schema typed in the editor

**As** a workflow author editing Schema Validate in the properties panel,
**I want** the JSON I type to be used as the schema,
**so that** the node works without hand-editing exported JSON.

Found: the param is a textarea (string) but the executor accepted only a dict, so any edited
node failed with "requires a 'schema' (inline dict)". The panel showed `[object Object]` for an
imported dict.

**Acceptance criteria**

1. A `schema` param given as JSON text is parsed and used.
2. Invalid JSON text fails the node with "schema is not valid JSON" and the line/column.
3. JSON text that is not an object fails with a clear message.
4. The properties panel and the param modal show an object-valued textarea param as formatted
   JSON instead of `[object Object]`.

**Test cases**

| ID | Case | Test |
|---|---|---|
| TC-XP3-01 | Schema as JSON text validates a payload | `test_pipeline.py::test_schema_validate_accepts_schema_text` |
| TC-XP3-02 | Invalid / non-object schema text → clear error | `test_pipeline.py::test_schema_validate_rejects_invalid_schema_text` |
| TC-XP3-03 | Object param rendered as JSON in the editors | `features/workflow/components/textParamValue.test.js` |

Docs: `features/node-catalog.md`.

---

## XP-4 — API Caller and HTTP send templated URLs, headers and bodies

**As** a gauge author calling risk-score and weather APIs,
**I want** the URL, headers and body to take template variables and project secrets,
**so that** gauge arguments reach the request and authenticated APIs are callable.

Found: both nodes sent `method + fixed URL` only (XF-09); `HttpRequest` was `partial`.

**Acceptance criteria**

1. `url` is rendered with XP-2 placeholders (use `|url` to percent-encode a value).
2. `headers` (JSON object; values may use `{config.<secretKey>}`) are sent with the request.
   Header values never appear in run events or node metadata; only header names do. (XP-16 also
   allows secrets in `query`, redacted, and `body`, never echoed.)
3. `body` is sent for POST/PUT/PATCH/DELETE; a body starting with `{` or `[` is a JSON template
   (values escaped), otherwise text. A body with GET fails clearly. HTTP's `body_uses_input`
   sends the upstream value (JSON-encoded when structured) when no `body` is set.
4. `responseType: json` returns the parsed response as a structured value; `text` (default)
   keeps today's behaviour, and paths still work on the text because XP-2 parses JSON text.
5. A non-2xx response fails the node (routable through an error edge), as before.
6. The engine seam stays backward compatible: executors pass `headers`/`body` only when set, so
   existing two-argument `http_request` fakes keep working.
7. `HttpRequest` is promoted to `working`.

**Test cases**

| ID | Case | Test |
|---|---|---|
| TC-XP4-01 | Templated URL from `{nodes.args.location|url}` and `{nodes.args.day|add:1}` | `test_http_nodes.py::test_api_caller_renders_url` |
| TC-XP4-02 | Headers with a secret from config are sent; metadata has names only | `test_http_nodes.py::test_api_caller_sends_headers_with_secret` |
| TC-XP4-03 | Secret in URL or body is refused before any request | `test_http_nodes.py::test_secret_in_url_is_refused` |
| TC-XP4-04 | JSON body template (escaped) and text body; body with GET refused | `test_http_nodes.py::test_api_caller_sends_body` |
| TC-XP4-05 | `responseType: json` returns a dict; bad JSON fails | `test_http_nodes.py::test_response_type_json` |
| TC-XP4-06 | HTTP `body_uses_input` sends the upstream value, not on GET | `test_http_nodes.py::test_http_request_body_uses_input` |
| TC-XP4-07 | Two-argument seam still works | `test_http_nodes.py::test_legacy_two_argument_seam` |
| TC-XP4-08 | API's real seam sends headers/body to a live server, secret from `PUT /projects/{id}/secrets`, not in events | `test_persona_runtime.py::HttpSeamTests` |

Docs: `features/node-catalog.md`, `reference/platform-audit.md` (XF-09 closed).

---

## XP-5 — JSON Transform node

**As** a gauge author,
**I want** a deterministic node that maps an API response into the exact JSON my panel expects,
**so that** gauge values are never re-typed by an LLM.

Found: JSON Parser and Code were `planned` with no executor; the only way to reshape a response
was an LLM with an output schema.

**Acceptance criteria**

1. New component `JsonTransform` (category Parser, kind transform, status working) with params
   `template` (JSON with placeholders) and `lookups` (JSON object of named tables).
2. A placeholder outside a JSON string becomes a JSON literal (`31.1`, `null`, `"text"`,
   objects); inside a string it is JSON-escaped, so quotes and newlines cannot break the output.
3. `lookup:<table>` maps codes to labels from `lookups` (e.g. WMO weather codes).
4. If the rendered template is not valid JSON the node fails with the parse error and an
   excerpt around it.
5. The node's value is the parsed object, so Output returns JSON (XP-1).

**Test cases** — `test_json_transform.py`

| ID | Case | Test |
|---|---|---|
| TC-XP5-01 | Maps a recorded Open-Meteo response to the gauge `run` object exactly | `test_maps_open_meteo_to_gauge_run` |
| TC-XP5-02 | Values with quotes/newlines/backslashes stay valid JSON | `test_values_are_escaped_inside_strings` |
| TC-XP5-03 | Missing values become `null` outside strings | `test_missing_values_become_null` |
| TC-XP5-04 | Lookup tables; invalid lookups JSON | `test_lookup_tables` |
| TC-XP5-05 | Rendered text not JSON → error with position and excerpt | `test_invalid_template_reports_position` |
| TC-XP5-06 | Registered in the engine; placeable in the catalog | `test_registered_in_default_registry`, `features/workflow/catalog/catalog-meta.test.js` › allows the persona nodes |

Docs: `features/node-catalog.md`.

---

## XP-6 — Knowledge base from uploaded files

**As** a persona owner,
**I want** to upload documents to a project and retrieve the passages relevant to a question,
**so that** the main workflow answers from my files instead of a prompt-pasted copy.

Found: Vector DB was a pass-through (returned its input unchanged), could only attach to a
config slot that the engine drops, and there was no file upload anywhere.

**Acceptance criteria**

1. `POST /projects/{id}/knowledge` stores a text document (`name`, `collection`, `content`,
   `contentType`) — `.txt .md .csv .tsv .json .log` or a text content type; max 2 MB (413);
   binary/PDF → 415; empty → 422. The response describes the document without its text.
2. `GET /projects/{id}/knowledge[?collection=]` lists documents; `DELETE
   /projects/{id}/knowledge/{docId}` removes one; `POST /projects/{id}/knowledge/search` returns
   ranked passages for `{query, collection, topK, minScore}`.
3. Documents are chunked on paragraphs (≈800 chars) at upload and ranked with BM25 at search
   time — deterministic, no embedding service. Unicode words (Arabic included) are tokenised.
   *(Refined after testing with a sample handbook:)* a Markdown heading stays with the paragraph
   after it, a passage breaks at a section heading once half full, and a continuation repeats its
   section heading. Arabic is normalised — diacritics removed, alef/yaa/taa-marbuta unified, the
   definite article (ال, وال, بال, …) dropped, common function words ignored — so "الإجهاد الحراري"
   matches "إجهاد حراري".
4. New component `KnowledgeBase` (its own category **Knowledge**, kind transform, status
   working; params `collection`, `query` (template, default `{input}`), `topK`, `minScore`,
   `onEmpty` `pass|fail`). Its value is the passages as cited text; `metadata.knowledge.results`
   holds doc name, chunk index and score. Being in its own category, the editor never offers it
   for the LLM memory slot, where it would be inert.
5. Works on both paths: the API local path searches the store; the worker calls the token-guarded
   `POST /internal/runs/{runId}/knowledge/search`, scoped to the run's project. A run without a
   project fails the node with a clear message.
6. Postgres: `knowledge_documents` table in `db/schema.sql`, the embedded bootstrap SQL and
   Alembic migration `0003`; memory, Postgres and dual stores implement the same methods.
7. Web: a **Knowledge** project tab to upload files (multi-select), see collection, size and
   passages, delete, and try a search.
8. Deleting a project deletes its documents. `VectorStore` is marked `partial` with a note
   pointing to Knowledge Base.

**Test cases**

| ID | Case | Test |
|---|---|---|
| TC-XP6-01 | Chunking packs paragraphs and splits long ones | `test_knowledge.py::test_chunking` |
| TC-XP6-02 | BM25 ranks the relevant passage first; Arabic tokens; stopword-only query | `test_knowledge.py::test_bm25_ranking` |
| TC-XP6-03 | Executor formats cited passages; `onEmpty: fail`; missing seam | `test_knowledge.py::test_executor_formats_cited_passages`, `test_executor_on_empty_and_missing_seam` |
| TC-XP6-04 | Upload → list → search → delete via API | `test_knowledge_api.py::test_document_lifecycle` |
| TC-XP6-05 | Size, type, binary, empty, collection-name and role limits | `test_knowledge_api.py::test_rejects_large_and_binary` |
| TC-XP6-06 | Knowledge Base node inside a local run; run without a project fails | `test_knowledge_api.py::test_knowledge_node_in_local_run` |
| TC-XP6-07 | Internal search scoped to the run's project, token-guarded, 409 without a project | `test_knowledge_api.py::test_internal_search_scoped_to_run` |
| TC-XP6-08 | Worker activity wires the search seam; API errors fail the node | `test_knowledge_seam.py` (worker) |
| TC-XP6-09 | Knowledge tab helpers (file filter, content types, size formatting) | `features/knowledge/knowledgeFiles.test.js` |
| TC-XP6-10 | Postgres store round trip and project cascade (runs when `XFLOW_TEST_DATABASE_URL` is set) | `test_knowledge_api.py::PostgresKnowledgeStoreTests` |
| TC-XP6-11 | Project deletion removes documents | `test_knowledge_api.py::test_deleting_a_project_deletes_its_documents` |
| TC-XP6-12 | Not offered for the LLM memory slot | `features/workflow/catalog/connect-candidates.test.js` › never offers Knowledge Base |

Docs: `features/node-catalog.md`, `features/projects-configs-triggers.md`,
`reference/api-reference.md`, `reference/data-model.md`.

---

## XP-7 — Synchronous run mode for tool calls

**As** an orchestrator agent calling a workflow as a tool,
**I want** to wait for the result in one request,
**so that** I don't have to write a polling loop.

**Acceptance criteria**

1. `POST /workflows/{id}/runs?wait=<seconds>` (0–120) returns once the run reaches a terminal
   state or `awaiting_review`, or when the wait elapses — whichever is first.
2. A run still in progress when the wait elapses is returned as-is (`running`), and the caller
   can keep polling `GET /runs/{id}`.
3. `wait` above 120 is rejected with 422; omitting it keeps today's immediate response.

**Test cases** — `test_persona_runtime.py`

| ID | Case | Test |
|---|---|---|
| TC-XP7-01 | `wait=10` returns `succeeded` with output | `SyncRunTests.test_wait_returns_finished_run` |
| TC-XP7-02 | No `wait` returns `queued`/`running` | `SyncRunTests.test_no_wait_returns_immediately` |
| TC-XP7-03 | `wait=121` → 422 | `SyncRunTests.test_wait_limit` |
| TC-XP7-04 | Wait shorter than the run → `running` | `SyncRunTests.test_wait_returns_running_run_when_time_is_up` |

Docs: `reference/api-reference.md`, guide.

---

## XP-8 — Publish a project workflow for external callers

**As** a persona owner,
**I want** an explicit Publish step that freezes what the chat system runs,
**so that** editor test runs never change the live workflow, and edits don't sit unseen.

Found: saving the canvas never updated the callable workflow; only a Test run upserted
`wf_<projectId>` — so the API ran whatever was last *tested*.

**Acceptance criteria**

1. `POST /projects/{id}/publish` copies the project's saved graph into the workflow
   `wf_<projectId>_published` with status `published`; the version increments only when the
   definition changed. The project's workflow metadata travels with it.
2. The response includes the workflow and its `invokePath`
   (`/workflows/wf_<projectId>_published/runs`); `GET /workflows/{id}` reads it back.
3. A project with an empty graph, or a graph with no Output node, is refused with 422; only
   owners can publish.
4. Test runs keep using `wf_<projectId>` and never modify the published workflow.
5. The Import/Export tab shows the published id/version and a ready-to-copy `curl` example.

**Test cases** — `test_persona_runtime.py`

| ID | Case | Test |
|---|---|---|
| TC-XP8-01 | Publish creates `_published`, status published, version 1; runnable; GET by id | `PublishTests.test_publish_creates_published_workflow` |
| TC-XP8-02 | Republish unchanged → same version; changed → +1 | `PublishTests.test_republish_bumps_only_on_change` |
| TC-XP8-03 | Test run does not touch the published workflow | `PublishTests.test_test_run_leaves_published_alone` |
| TC-XP8-04 | Empty graph / no Output → 422; operator → 403; unknown project → 404 | `PublishTests.test_publish_refuses_unrunnable_graph` |
| TC-XP8-05 | Tab shows the published version and curl | `features/workflow-json/ImportExportPanel.test.jsx` › publishes |

Docs: `reference/api-reference.md`, `features/projects-configs-triggers.md`.

---

## XP-9 — Workflow schema matches what the editor writes

**As** anyone importing or exporting workflow JSON,
**I want** the published JSON Schema to accept what the editor and the API actually use,
**so that** the schema can be trusted by the Import/Export tab and by external tooling.

Found: `workflow.schema.json` rejected `parent`, edge `kind`/`slot`/`when`, `retry`,
`timeoutS`, `onError`, providers without `x`/`y`, and the editor's two-character edge ids — so
the editor's own starter flow failed it.

**Acceptance criteria**

1. Node: `id`, `componentId`, `params` required; `x`, `y`, `parent`, `retry`, `timeoutS`,
   `onError` optional. Edge: `kind` (`data|error|config`), `slot`, `when` optional; edge ids of
   1–64 characters.
2. Workflow: `id`, `name`, `nodes`, `edges` required; `$schema`, `version`, `status`,
   `durable`, `metadata`, timestamps optional (loosening only — every previously valid document
   stays valid).
3. `src/types.ts` matches the schema.
4. A contract test pins the schema's node/edge properties to the API's Pydantic models and
   validates every file in `examples/` plus an editor-shaped graph.
5. The web build image copies the spec package (the tab imports the schema).

**Test cases** — `test_workflow_spec_contract.py`

| ID | Case | Test |
|---|---|---|
| TC-XP9-01 | Schema node/edge/workflow properties == Pydantic fields | `test_schema_fields_match_api_models` |
| TC-XP9-02 | Every example validates (schema + Pydantic) | `test_examples_validate` |
| TC-XP9-03 | Editor-shaped graph (nested provider, error and config edges, `when`) validates | `test_editor_shaped_graph_validates` |
| TC-XP9-04 | Still rejects unknown node fields, bad ids, bad edge kinds, empty nodes | `test_schema_still_rejects_unknown_fields` |

Docs: `reference/workflow-spec.md`, `packages/workflow-spec/README.md`.

---

## XP-10 — Import/Export tab

**As** a persona owner,
**I want** a project tab that shows the whole workflow as JSON that I can copy, edit or replace,
**so that** I can move workflows between projects and paste in generated ones.

**Acceptance criteria**

1. New project tab **Import / Export** (`/project/:id/json`) showing the workflow document:
   `$schema`, `id`, `name`, `description`, `nodes`, `edges`, `metadata` — the format of
   `workflow.schema.json` and `POST /workflows`, with only the fields the schema defines.
2. **Copy** puts the JSON on the clipboard; **Download** saves `<project>.workflow.json`;
   **Upload** loads a file into the editor (not applied until Replace); **Format** re-indents.
3. Editing validates live: JSON syntax errors with line and column, schema errors with a JSON
   path, and the same graph rules as the Flow tab (one Input, one Output, providers in
   containers, no cycles, planned nodes refused).
4. **Replace workflow** is enabled only for a valid, changed document, asks for confirmation,
   then saves the graph (local + API), name, description and workflow metadata. The Flow tab
   shows the new graph. A different `id`, and API-owned fields (`version`, `status`,
   timestamps), are reported as warnings and ignored.
5. **Revert** discards edits. Unsaved edits survive switching tabs (kept as a session draft until
   Replace or Revert), and closing the page with unsaved edits asks first. *(Changed from "ask
   before leaving the tab": the app's router cannot block in-app navigation, and keeping the
   draft loses nothing.)*
6. A collapsible panel shows the JSON Schema itself, with Copy.
7. **Publish** calls XP-8 (after syncing the saved graph) and shows the published id, version
   and a `curl` example; it is disabled while there are unsaved edits.

**Test cases** — `features/workflow-json/`

| ID | Case | Test |
|---|---|---|
| TC-XP10-01 | Document built from a project (extra fields dropped) round-trips | `workflowDocument.test.js` › builds a schema-valid document … round-trips it |
| TC-XP10-02 | Syntax error reports line/column | `workflowDocument.test.js` › reports JSON syntax errors with line and column |
| TC-XP10-03 | Schema errors carry a JSON path | `workflowDocument.test.js` › reports schema errors with a JSON path |
| TC-XP10-04 | Graph rules applied (two Outputs refused) | `workflowDocument.test.js` › applies the editor's graph rules |
| TC-XP10-05 | Foreign id and API-owned fields → warnings, not errors | `workflowDocument.test.js` › warns, without failing … |
| TC-XP10-06 | Schema validator subset (type, required, pattern, enum, $ref, additionalProperties, limits) | `jsonSchema.test.js` |
| TC-XP10-07 | Both persona examples validate in the browser validator | `workflowDocument.test.js` › accepts both persona examples |
| TC-XP10-08 | Tab: valid on load; invalid disables Replace; edit → confirm → Replace; decline; publish; draft restored | `ImportExportPanel.test.jsx` |

Docs: `features/projects-configs-triggers.md`.

---

## XP-11 — Persona reference workflows and guide

**As** a chat-system developer,
**I want** working reference workflows for a persona's main and gauge workflows and a guide,
**so that** I can wire a new persona in an afternoon.

**Acceptance criteria**

1. `examples/personas/traffic-report-qa.workflow.json`: Webhook → Knowledge Base → Prompt
   (question + passages by node id) → LLM → Output, with an error branch that fails the run.
   Sample knowledge files in `examples/personas/knowledge/`.
2. `examples/personas/vip-protection-weather.workflow.json`: a port of sharedchat's
   `weather_forecast` card — UAE presets, at most 7 days ahead, configurable base URL, the card's
   exact `run` shape. `examples/personas/traffic-gauge-weather.workflow.json`, the any-location
   variant: Input → geocode → location check →
   forecast → JSON Transform → Schema Validate → Output, with no LLM, honouring
   `arguments.location` and `arguments.day`, and an error branch that returns a
   `status: "error"` envelope (valid JSON, `stale: true`) for any failure, including an unknown
   location.
3. Both validate against the schema (XP-9) and the editor rules, and run end to end through the
   API (stub LLM for the Q&A; recorded and live Open-Meteo for the gauge).
4. `docs/guides/persona-workflows.md` explains the persona contract, triggers, sync runs,
   publishing, secrets and the gauge output contract.

**Test cases** — `test_persona_examples.py` (plus XP-9 / XP-10 validation)

| ID | Case | Test |
|---|---|---|
| TC-XP11-01 | Examples validate (schema + editor rules) | XP-9 and XP-10 tests |
| TC-XP11-02 | Gauge maps a recorded response exactly, for `day` 0 and 1 | `test_weather_gauge_example` |
| TC-XP11-03 | Gauge returns the error envelope when the API fails (error text with a newline) | `test_weather_gauge_error_envelope` |
| TC-XP11-04 | Gauge reports an unknown location without calling the forecast | `test_weather_gauge_unknown_location` |
| TC-XP11-05 | Q&A retrieves from uploaded files and prompts the LLM with passages and question | `test_traffic_qa_example` |
| TC-XP11-06 | Q&A with no matching passages says so in the prompt | `test_traffic_qa_without_matches_says_so` |
| TC-XP11-07 | VIP weather card: Dubai today matches the card sample exactly (preset coordinates, `forecast_days=1`) | `VipWeatherExampleTests.test_dubai_today_matches_the_card` |
| TC-XP11-08 | VIP weather card: every UAE preset, any letter case, up to day 6 | `VipWeatherExampleTests.test_every_uae_preset_any_case_up_to_seven_days` |
| TC-XP11-09 | VIP weather card: missing arguments default to Dubai, today | `VipWeatherExampleTests.test_defaults_to_dubai_today` |
| TC-XP11-10 | VIP weather card: non-UAE location, day 7 and day -1 rejected without an API call | `VipWeatherExampleTests.test_rejects_non_uae_locations_and_days_beyond_a_week_without_calling` |
| TC-XP11-11 | VIP weather card: base URL from the project config `weatherApiBaseUrl` | `VipWeatherExampleTests.test_base_url_comes_from_project_config` |
| TC-XP11-12 | VIP weather card: API outage → error envelope after 3 attempts | `VipWeatherExampleTests.test_api_failure_returns_the_error_envelope` |

---

## XP-12 — A failed upstream skips the nodes that depend on its data

**As** a workflow author using error branches,
**I want** nodes that need a failed node's data to be skipped,
**so that** a fan-in never runs on its surviving half and reports a wrong success.

Found while testing XP-11: when geocoding failed, the forecast node still ran — it also had the
Input's data — and the gauge could return `status: "ok"` built from a forecast for no location.

**Acceptance criteria**

1. A node that fails into an error branch "poisons" every node that takes **data** from it,
   transitively; those nodes are `skipped`.
2. A node fed by the error branch (directly, or downstream of a node that was) still runs, so a
   recovery path can rejoin the Output.
3. A merge after an untaken router branch (a `when` that did not match) is unaffected.
4. `onError: "continue"` passes data on and does not poison.
5. Error Log reports the first failure when several error edges fire into it.

**Test cases** — `test_failure_propagation.py`, `test_engine.py`

| ID | Case | Test |
|---|---|---|
| TC-XP12-01 | Gauge-shaped fan-in with a failed upstream is skipped | `test_fan_in_with_a_failed_upstream_is_skipped` |
| TC-XP12-02 | The skip is transitive | `test_skip_is_transitive` |
| TC-XP12-03 | The recovery path rejoins the Output | `test_error_branch_rejoins` (+ existing `test_error_branch_through_error_log_reaches_output`) |
| TC-XP12-04 | Router merge still runs | `test_router_merge_still_runs` |
| TC-XP12-05 | `onError: continue` does not skip | `test_on_error_continue_does_not_skip` |
| TC-XP12-06 | Error Log reports the first error of a cascade | `test_engine.py::test_error_log_reports_the_first_error_of_a_cascade` |

Docs: `reference/node-execution.md`, `features/node-catalog.md`.

---

## XP-13 — The Run page runs the latest saved graph and validates it

**As** a persona owner starting a run from the project's Run page,
**I want** it to run the workflow I just saved, and refuse one that cannot run,
**so that** a run never executes an outdated or unwired graph.

Found in use: the Run page took the graph from the project object loaded when the project page
opened, so edits made since on the Flow or Import / Export tab were ignored (a fixed URL still
404'd). It only checked that the graph had nodes, so an unwired sketch with empty params ran and
failed on four nodes.

**Acceptance criteria**

1. The Run page reads the project from the local store (written on every Flow / Import / Export
   change), falling back to the loaded project.
2. It applies the Flow tab's rules (`validateWorkflow`); with any error, Run is disabled and the
   errors are listed.
3. Run configs come from the same latest project.

**Test cases** — `apps/web/src/pages/ProjectRun.test.jsx`

| ID | Case | Test |
|---|---|---|
| TC-XP13-01 | Sends the latest saved graph, not the stale loaded one | › runs the latest saved graph |
| TC-XP13-02 | Invalid graph: errors listed, Run disabled, nothing sent | › refuses a graph the Flow tab would refuse |

---

## XP-14 — Failures carry the real reason on the worker path

**As** someone reading a failed run or a gauge's error envelope,
**I want** the reason the node failed,
**so that** I can act on it without opening the per-node events.

Found in use: on Temporal, `run.error` and the error-branch message were the wrapper text
"Activity task failed"; the real reason (a 404, a missing URL) was only in `node_failed` events.

**Acceptance criteria**

1. When a node activity fails, the workflow re-raises the innermost cause's message, so the
   error-edge payload (`{error.message}`, Error Log) and `run.error` carry e.g.
   `HTTP 404 Not Found from GET https://api.open-meteo.com/v1`.
2. Run-level failures name the failing node: `Node api_forecast (ApiCaller) failed: …`.
3. Event payloads are unchanged.

**Test cases** — `apps/workers/tests/test_failure_messages.py`

| ID | Case | Test |
|---|---|---|
| TC-XP14-01 | ActivityError → ApplicationError → message unwrapped | `test_unwraps_activity_error_to_the_cause` |
| TC-XP14-02 | Real message reaches the error branch and the run error through a real Temporal worker | verification run (see record) |

---

## XP-15 — Deterministic failures are not retried

**As** a workflow author,
**I want** retries spent only on failures that a retry can fix,
**so that** a missing URL or a schema violation fails at once instead of three times.

Found in use: every failure was retried three times, including `ApiCaller requires a URL`,
Schema Validate violations and HTTP 404s.

**Acceptance criteria**

1. Retryable: network errors, timeouts, HTTP 408/425/429 and 5xx, and anything unclassified.
   Not retryable: configuration and data errors (`ValueError` family — missing params, template
   and schema errors, invalid JSON) and other HTTP 4xx.
2. Executors can state it explicitly with `NodeError(retryable=…)`; HTTP failures raise
   `HttpStatusError` carrying the status.
3. Worker: a non-retryable failure raises `ApplicationError(non_retryable=True)` so Temporal
   stops; API local path: the retry loop stops.
4. An LLM node with no model configured fails non-retryably with "set the provider node's model
   or the project's litellmModel" instead of "No providers available".

**Test cases**

| ID | Case | Test |
|---|---|---|
| TC-XP15-01 | Classification of errors and HTTP statuses | `packages/xflows-engine/tests/test_errors.py` |
| TC-XP15-02 | Worker raises a non-retryable ApplicationError for a config error, plain re-raise otherwise | `apps/workers/tests/test_failure_messages.py::test_activity_marks_config_errors_non_retryable` |
| TC-XP15-03 | Local path: one attempt for a 404, three for a 503 | `apps/api/tests/test_persona_runtime.py::RetryPolicyTests` |
| TC-XP15-04 | LLM with no model → clear, non-retryable error | `apps/workers/tests/test_provider_router.py::test_no_model_configured_is_a_config_error` |

---

## XP-16 — A generic API Caller for any HTTP API

**As** a persona owner integrating weather, risk-score and internal APIs,
**I want** one configurable API Caller that can call any HTTP API,
**so that** no API needs a custom node.

**Acceptance criteria**

1. API Caller has no API-specific logic: everything is configuration — `method`, `url`,
   `query`, `headers`, `body`, `responseType`, and the node's `timeoutS` / `retry` policy.
2. `query` (JSON object) is URL-encoded and merged with any query already in `url`; values take
   template variables; a list value repeats the key.
3. Secrets (`{config.<secretKey>}`) resolve in `headers`, `query` and `body`, never in the `url`
   template. They never reach events, metadata or error messages: secret query values show as
   `***` in the reported URL, and HTTP errors use that redacted URL.
4. `body` with `Content-Type: application/x-www-form-urlencoded` and a JSON template is sent as a
   form (OAuth token endpoints).
5. `responseType: full` returns `{status, ok, headers, body}` (body parsed when JSON) and does not
   fail on 4xx/5xx, so a workflow can route on `value.status`.
6. The node's `timeoutS` is the request timeout (default 30 s).
7. A `base64` template filter supports Basic auth (`Basic {config.basicAuthSecret|base64}`).
8. The VIP weather card uses `url` + `query`, showing a weather call as pure configuration.

**Test cases** — `packages/xflows-engine/tests/test_http_nodes.py`, `test_templating.py`

| ID | Case | Test |
|---|---|---|
| TC-XP16-01 | Query object encoded and merged with the URL's own query; list values repeat | `test_query_object_is_encoded_and_merged` |
| TC-XP16-02 | Secret in query is sent but redacted in metadata | `test_secret_query_values_are_redacted` |
| TC-XP16-03 | Secret in body allowed; secret in URL template refused | `test_secret_in_url_is_refused` |
| TC-XP16-04 | Form body for `application/x-www-form-urlencoded` | `test_form_body` |
| TC-XP16-05 | `responseType: full` returns status/headers/body and does not fail on 404 | `test_full_response_mode` |
| TC-XP16-06 | HTTP failures: `HttpStatusError` with status, retryable for 503, redacted URL in the message | `test_http_status_errors_are_classified_and_redacted` |
| TC-XP16-07 | Node `timeoutS` passed as the request timeout | `test_node_timeout_is_the_request_timeout` |
| TC-XP16-08 | `base64` filter | `test_templating.py::test_filters` |
| TC-XP16-09 | API seam: query, form body, full mode and timeout against a live server | `apps/api/tests/test_persona_runtime.py::HttpSeamTests` |

---

## XP-17 — Knowledge base files search workflow

**As** a chat system or persona that needs to look things up in uploaded files,
**I want** a workflow that takes a query and returns the matching passages as data,
**so that** search results can be shown, filtered or passed on without an LLM.

**Acceptance criteria**

1. `KnowledgeBase` gains `output: json`, returning `{query, collection, count, results: [{docId,
   docName, chunkIndex, passage, score, text}]}`; `text` (default) is unchanged.
2. `topK` and `minScore` accept templates (`{input.topK}`); `topK` is clamped to 1–20, and a
   non-number fails the node with a clear message. The catalog shows them as text inputs.
3. `examples/personas/kb-files-search.workflow.json`: Input → normalise (JSON Transform) →
   validate request → Knowledge Base (`output: json`) → shape results → validate results → Output,
   with an error branch returning `{"status": "error", …, "results": [], "error": "<reason>"}`.
4. Input is a plain-text query, or JSON `{query, collection?, topK?}`; `topK` defaults to 5; the
   collection defaults to the project config `knowledgeCollection`, else `default`.
5. No matches is `status: "ok"` with `count: 0`, not an error.

**Test cases**

| ID | Case | Test |
|---|---|---|
| TC-XP17-01 | JSON output shape, templated topK | `test_knowledge.py::KnowledgeSearchOutputTests::test_json_output_and_templated_top_k` |
| TC-XP17-02 | topK clamped, defaulted, validated | `test_knowledge.py::KnowledgeSearchOutputTests::test_top_k_is_clamped_and_validated` |
| TC-XP17-03 | JSON output with no matches | `test_knowledge.py::KnowledgeSearchOutputTests::test_json_output_with_no_matches` |
| TC-XP17-04 | Workflow: JSON request returns ranked passages | `test_persona_examples.py::KbSearchExampleTests::test_json_request_returns_ranked_passages` |
| TC-XP17-05 | Workflow: plain-text query uses the project's default collection | `…::test_plain_text_query_uses_the_project_default_collection` |
| TC-XP17-06 | Workflow: no matches → empty result | `…::test_no_matches_is_an_empty_result_not_an_error` |
| TC-XP17-07 | Workflow: empty query / topK 50 → error envelope | `…::test_invalid_requests_return_the_error_envelope` |
| TC-XP17-08 | Validates in the browser | `workflowDocument.test.js` › accepts the persona examples |

---

## Verification record (2026-10-29)

| Check | Result |
|---|---|
| Engine suite | 218 passed |
| API suite | 118 passed, 2 skipped (the Postgres tests, without `XFLOW_TEST_DATABASE_URL`) |
| API Postgres tests against `postgres:16-alpine` (2026-10-28) | 2 passed (knowledge store, event dedupe) |
| Alembic `upgrade head` / `downgrade 0002` on a fresh database (2026-10-28) | 0003 applies and rolls back |
| Worker suite | 147 passed |
| Web suite (vitest) | 174 passed in 17 files. Node 24.15 on Windows aborts vitest workers (`Assertion failed: new_time >= loop->time`, a Node/libuv issue, not a test failure); verified file by file with retries |
| `ruff check apps packages tools`, `eslint .`, `vite build` | clean |
| Web Docker image from scratch (`node:22-alpine`) | builds in ~30 s and serves the app |
| End to end, API in Postgres mode (2026-10-28) | Q&A and both weather gauges published and called with `?wait=30`; live Open-Meteo |
| **Real Temporal worker** (this branch's API and worker on a separate task queue of the local Temporal) | bare base URL → one attempt, card error `HTTP 404 Not Found from GET https://api.open-meteo.com/v1`; card as shipped (`url` + `query`) → Fujairah day 1 from live Open-Meteo; API Caller without URL → one attempt, `run.error` `Node api (ApiCaller) failed: ApiCaller requires a URL` |
| **Knowledge search through real Temporal** (XP-17) | JSON query with topK 2 → 2 ranked passages; plain-text query → project default collection; empty query → error envelope. The worker reached the documents through `POST /internal/runs/{id}/knowledge/search` |
| Browser (2026-10-28) | Import/Export edit → Replace; Flow tab shows the replaced graph; Knowledge tab lists and searches |

The model's answer quality was not tested: no LLM key was available, so a stub endpoint stood in.

## XP-18 — Fill any PowerPoint template

**As** someone with a finished deck,
**I want** to fill it from my text, improved by an LLM,
**so that** I get the same slide with new content, without marking the template up first.

Found: all 8 runs of a real workflow failed. The file was on the Inspect node, whose source ignored it;
Inspect would have found nothing in a template with no `{{tags}}`; and the worker returned a blank deck
for any fill. The tests passed because they faked the seam.

**Acceptance criteria**

1. Every text box, placeholder, table and picture is a field `slide<n>.<shape name>`, and `{{tags}}` work
   in text, tables, groups and notes, also when split across runs.
2. Filling keeps font, size, colour and text direction. A table's rows follow the value and stay on the slide.
3. Inspect returns `fillSchema`, accepted by strict mode, and the Prompt can pass it to the LLM.
4. A fill that changes nothing, or leaves a tag, fails naming what is missing. A kept picture is a warning.
5. The worker and the API render with one implementation, and template bytes stay out of workflow payloads.
6. Templates and decks are project files: uploaded on the node, downloaded from the run.
7. A node shows only the file controls it reads.

**Tests:** `test_presentations.py` (real `.pptx` files), `test_llm_schema_contract.py`,
`test_project_files.py`, `test_document_seams.py`, `catalog-meta.test.js`, `fileParam.test.js`,
`runOutput.test.js`.

---

## XP-19 — Web search through SearXNG

**Acceptance criteria**

1. Web Search calls SearXNG's JSON API when an instance is configured, otherwise DuckDuckGo.
2. `query`, `categories`, `engines`, `language`, `timeRange`, `safeSearch` and `topK` are honoured; `query` is a template.
3. `text` output cites URLs for a prompt; `json` returns the results as data.
4. A failed request, or no results because every engine failed, fails the node, naming the engines.
5. The compose stack includes a SearXNG with JSON on, and runs default to it.

**Tests:** `test_web_search.py`.

---

## XP-20 — Read a project's own database safely

Found: a run with no database config read the platform's own tables.

**Acceptance criteria**

1. A project with no `databaseUrl` gets an error, never the platform's database.
2. User, password, database name and SSL settings apply on top of `databaseUrl`.
3. `readOnly` is enforced by a read-only transaction, however the SQL is written.
4. `parameters` binds values, typed to the column.
5. `timeoutS` and `maxRows` reach the database; results also stop at 1 MB.
6. Bad SQL is not retried and shows the database's message; a lost connection is retried.
7. Schema output reports keys, views and vector columns, and has a compact text form.
8. Vector scores are higher when closer on every metric, and identifiers are validated.

**Tests:** `test_datasources.py` (with `XFLOW_TEST_DATABASE_URL`, against PostgreSQL with pgvector),
`test_new_nodes.py`, `test_document_seams.py`.

---

## Out of scope (follow-ups)

- PDF/DOCX extraction and embedding-based retrieval for the knowledge base.
- PowerPoint: chart data, duplicating slides, resizing text to fit, and retention for generated files.
- Database Query for engines other than PostgreSQL.
- Per-gauge parameterised schedules (today: one time trigger per gauge input).
- `API_CALLERS` cannot scope one token to several projects: entries and project lists are both
  comma-separated, so `p1,p2` keeps only `p1`.
- Emitting `node_skipped` / `node_routed_to_error` during the run rather than after (audit item).
- Approval UI (audit item).
