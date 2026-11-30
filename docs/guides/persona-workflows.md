# Persona Workflows

How to run a chat system's **personas** on XFlows. Each persona has three parts:

| Part | Lives in | Job |
|---|---|---|
| Orchestrator agent | your chat system | owns the persona's identity and reply; decides when to call a workflow |
| Main workflow | XFlows project | the persona's processing, e.g. answering from a knowledge base |
| Gauge workflow | XFlows project | data for the right-hand panel: charts, risk scores, weather |

```mermaid
flowchart LR
  user[User] --> chat[Chat system<br/>orchestrator agent]
  chat -- "POST /workflows/wf_&lt;main&gt;_published/runs?wait=30" --> main[Main workflow<br/>Knowledge Base → Prompt → LLM]
  chat -- "POST /workflows/wf_&lt;gauge&gt;_published/runs?wait=30" --> gauge[Gauge workflow<br/>API → JSON Transform → Schema Validate]
  main -- "run.output (text)" --> chat
  gauge -- "run.output (JSON run object)" --> panel[Right panel gauges]
```

The orchestrator stays in the chat system: XFlows' Agent Loop node only calls XWS tools, not
other workflows. Each workflow is one project, so a persona with a main workflow and one gauge
is two projects. The stories behind this guide are in the
[persona backlog](../backlog/persona-workflows.md).

## 1. Build the main workflow

Reference: [`traffic-report-qa.workflow.json`](../../packages/workflow-spec/examples/personas/traffic-report-qa.workflow.json)

```
Webhook ─┬─→ Knowledge Base (collection "traffic") ─┐
         └──────────────────────────────────────────┴─→ Prompt → LLM[LiteLLM] → Output
Knowledge Base, LLM ⇢error⇢ Error Log (rethrow: the run fails, so the orchestrator can fall back)
```

1. Create a project, open **Knowledge**, set the collection to `traffic` and upload the
   persona's documents (`.pdf .docx .pptx`, ≤ 20 MB, or `.txt .md .csv .json`, ≤ 2 MB each).
   Use **Try a search** to check the passages a question finds. Sample files are in
   [`examples/personas/knowledge/`](../../packages/workflow-spec/examples/personas/knowledge/).
2. Open **Import / Export**, paste the reference workflow and **Replace workflow**. The id in the
   file is replaced by the project's own; that warning is expected.
3. On **Configs**, set the LiteLLM base URL, key and model.
4. Test from the **Flow** tab.

The Prompt combines two upstream nodes by id:

```
Knowledge base passages:
{nodes.kb_traffic|default:No passages matched this inquiry.}

User inquiry (plain text, or JSON with a question field):
{nodes.trg_chat}
```

The Knowledge Base query is `{input.question|default:$input}`, so the orchestrator can send
either plain text or JSON like `{"question": "…", "history": […], "sessionId": "…"}`.

## 2. Build a gauge workflow

Reference: [`traffic-gauge-weather.workflow.json`](../../packages/workflow-spec/examples/personas/traffic-gauge-weather.workflow.json)

```
Input {day, location} ─┬─→ API Caller (geocode) → Schema Validate (location found?) ─┐
                       ├───────────────────────────────────────────────────────────────┴→ API Caller (forecast) ─┐
                       └──────────────────────────────────────────────────────────────────────────────────────────┴→ JSON Transform → Schema Validate → Output
any failure ⇢error⇢ Error Log → JSON Transform ({"status": "error", …}) → Output
```

There is no LLM in it: **JSON Transform** maps the API response to the gauge's `run` object
deterministically, so the numbers cannot be mistyped. The workflow's input is the gauge's
`arguments`; its output is the gauge's `run`:

| Gauge config (chat system) | XFlows |
|---|---|
| `arguments` `{"day": 0, "location": "Dubai"}` | run `input` (JSON text) |
| `run` `{status, payload, error, fetchedAt, stale}` | run `output` (JSON text, `metadata.outputFormat: "json"`) |
| `refreshSeconds: 1800` | your refresh timer, or a time trigger (below) |
| `id`, `title`, `subtitle`, `kind`, `mapping`, `sortOrder` | stay in the chat system (copied into the workflow's `metadata.gauge` for reference) |

Output for `{"day": 0, "location": "Dubai"}`:

```json
{
  "status": "ok",
  "payload": {
    "max": 50, "kind": "metric", "unit": "°C",
    "delta": {"value": "now 31°C", "direction": "neutral"},
    "label": "Dubai · forecast high",
    "value": 31.1,
    "caption": "Clear sky · low 26°C · wind to 15 km/h · Open-Meteo forecast for 2026-10-28"
  },
  "error": null,
  "fetchedAt": "2026-10-28T12:19:31.336096+04:00",
  "stale": false
}
```

When anything fails (an unknown location, an API outage, a mapping that does not match the
schema), the output is still valid JSON, so the gauge can show an error state:

```json
{"status": "error", "payload": null, "error": "weather gauge failed: SchemaValidate (chk_location) failed: … $.results: required property missing", "fetchedAt": "2026-10-28T12:19:31+04:00", "stale": true}
```

### The VIP Protection weather card (port of `weather_forecast`)

Reference: [`vip-protection-weather.workflow.json`](../../packages/workflow-spec/examples/personas/vip-protection-weather.workflow.json)
reproduces sharedchat's built-in `weather_forecast` widget source, card
`pwg_vip_protection_weather`:

| Step | Node | What it does |
|---|---|---|
| 1 | `inp_args` Input | Card `arguments`, e.g. `{"location": "Dubai", "day": 0}`; missing values default to Dubai, today |
| 2 | `norm_args` JSON Transform | Lower-cases the location and resolves it from the `uae_presets` lookup table: Dubai, Abu Dhabi, Sharjah, Ajman, Umm Al Quwain, Ras Al Khaimah, Fujairah, Al Ain, with coordinates |
| 3 | `chk_args` Schema Validate | Location must be a preset; `day` an integer 0–6 (at most 7 days ahead). Fails before any network call |
| 4 | `api_forecast` API Caller | `GET {weatherApiBaseUrl}/forecast?latitude…&longitude…&daily=temperature_2m_max,temperature_2m_min,weather_code,wind_speed_10m_max&current=temperature_2m,weather_code&timezone=Asia/Dubai&forecast_days=day+1`; 3 attempts, 15 s timeout |
| 5 | `map_run` JSON Transform | The requested day is the last returned: high → `value`, current temperature → `delta`, WMO code → condition, low and peak wind → `caption`; `fetchedAt` in +04:00 |
| 6 | `val_run` Schema Validate | Checks the `run` object before it leaves |
| 7 | `out_run` Output | Returns the `run` object as JSON |
| ✗ | `log_fail` → `map_err` | Any failure: `{"status": "error", "payload": null, "error": "<reason>", "fetchedAt": …, "stale": true}` |

How sharedchat's settings map:

- **`WEATHER_API_BASE_URL`** becomes the project config `weatherApiBaseUrl` (Configs tab or
  `PATCH /projects/{id}` `configs`), defaulting to `https://api.open-meteo.com/v1`. Disabling
  the card stays a chat-system switch (`enabled: false`); a blank value here falls back to the
  default.
- **Resilience module:** retries and timeouts are the API Caller's node policy. Two things it does
  not do: there is no circuit breaker, and there is no last-good cache. Keep the last `status: "ok"`
  payload in the chat system when a refresh returns `status: "error"`.
- **`refreshSeconds: 1800`:** call on the card's refresh, or use a time trigger with
  `intervalSeconds: 1800` (below).
- **Caption:** matches the card sample. To append sharedchat's disclaimer, add
  `. These are model forecasts, not observations` to the end of `caption` in `map_run`.
- **Coordinates** are standard city centres. If `weather_api.py` pins others, edit the
  `uae_presets` lookup in `norm_args`.

### Calling any API with the API Caller

API Caller is one generic node: there is no weather node or risk-score node, only configuration.

| Field | Use |
|---|---|
| `method` | GET, POST, PUT, PATCH, DELETE |
| `url` | The endpoint, with template variables, e.g. `https://api.example.com/v1/items/{input.id|url}`. No secrets here: the URL appears in logs |
| `query` | JSON object of query parameters, encoded for you: `{"q": "{input.city}", "limit": 5, "tags": ["a", "b"]}` |
| `headers` | JSON object: auth, `Accept`, `Content-Type`, … |
| `body` | JSON template (values escaped), form (with a form `Content-Type`), or text |
| `responseType` | `text`, `json` (parsed body), or `full`: `{status, ok, headers, body}` without failing on 4xx/5xx |
| node `timeoutS` / `retry` | Request timeout (default 30 s); retries apply to network errors, 408/425/429 and 5xx only |

Secrets are project secrets (`PUT /projects/{id}/secrets` with a name containing `ApiKey`,
`Secret`, `Token`, `Password` or `Credential`), referenced as `{config.<name>}` in `headers`,
`query` or `body`. They never appear in events, metadata or error messages.

| API style | Configuration |
|---|---|
| Public GET (Open-Meteo) | `url: …/forecast`, `query: {"latitude": "{input.place.latitude}", "forecast_days": "{input.day|add:1}"}` |
| Bearer token | `headers: {"Authorization": "Bearer {config.riskApiKey}"}` |
| API key in a header | `headers: {"X-API-Key": "{config.vendorApiKey}"}` |
| API key in the query | `query: {"appid": "{config.weatherApiKey}"}` (shown as `***` in logs) |
| Basic auth | secret `basicAuthSecret` = `user:pass`; `headers: {"Authorization": "Basic {config.basicAuthSecret|base64}"}` |
| JSON POST | `method: POST`, `body: {"site": "{input.site}", "day": {input.day}}` |
| OAuth client credentials | `method: POST`, `headers: {"Content-Type": "application/x-www-form-urlencoded"}`, `body: {"grant_type": "client_credentials", "client_id": "{config.clientId}", "client_secret": "{config.clientSecret}"}`, `responseType: json`; a second API Caller uses `Bearer {nodes.get_token.access_token}` |
| "Not found" is an answer | `responseType: full`, then route with edge predicates `value.status == 404` / `value.ok == true` |

For a risk-score gauge: store the key, call the API with a Bearer header and `responseType:
json`, then map the response with a JSON Transform, e.g.
`"value": {nodes.api_risk.score|round:1}, "label": "{nodes.api_risk.band|upper}"`.

The full list of placeholders and filters is in
[template variables](../features/node-catalog.md#template-variables).

### Searching the knowledge base

Reference: [`kb-files-search.workflow.json`](../../packages/workflow-spec/examples/personas/kb-files-search.workflow.json)
returns the passages matching a query as data, without an LLM:

| Step | Node | What it does |
|---|---|---|
| 1 | `inp_query` Input | A plain-text query, or JSON `{"query": "…", "collection": "traffic", "topK": 5}` |
| 2 | `norm_query` JSON Transform | Fills defaults: `topK` 5; collection from the project config `knowledgeCollection`, else `default` |
| 3 | `chk_query` Schema Validate | Query 1–2000 characters, collection 1–64, `topK` 1–20 |
| 4 | `kb_search` Knowledge Base | `collection: {input.collection}`, `query: {input.query}`, `topK: {input.topK}`, `output: json` |
| 5 | `map_results` JSON Transform | `{status: "ok", query, collection, count, results, error: null, searchedAt}` |
| 6 | `val_results` Schema Validate | Checks the response before it leaves |
| 7 | `out_results` Output | Returns it as JSON |
| ✗ | `log_fail` → `map_err` | `{"status": "error", "count": 0, "results": [], "error": "<reason>", …}` |

Each result is `{docId, docName, chunkIndex, passage, score, text}`, best first. No match is
`status: "ok"` with `count: 0`. Upload the files on the project's Knowledge tab (in the collection
you will search), then publish and call it like any workflow:

```bash
curl -X POST "http://localhost:10101/workflows/wf_<projectId>_published/runs?wait=30" -H "Content-Type: application/json" -d '{"input": "{\"query\": \"Which corridor had the most incidents?\", \"collection\": \"traffic\", \"topK\": 3}"}'
```

### Documents, databases and web search

A persona's main workflow can also fill a PowerPoint template, read a database or search the web.
See [documents, data and web search](documents-data-search.md).

## 3. Publish and wire the persona config

Test runs use `wf_<projectId>` and are free to change. Your chat system should call the
**published** copy, which changes only when you publish:

1. **Import / Export → Publish saved workflow** (or `POST /projects/{id}/publish`). The tab
   shows `wf_<projectId>_published`, its version and a `curl` example. Republish after edits;
   the version moves only when the definition changed.
2. Put the invoke URL in the persona config:

   ```
   POST {XFLOWS_API}/workflows/wf_<projectId>_published/runs?wait=30
   Authorization: Bearer <token>
   Content-Type: application/json

   {"input": "{\"question\": \"Which corridor had the most incidents in Q3?\"}"}
   ```

3. Read the response (`RunRecord`):
   - `status: "succeeded"` → use `output`; when `metadata.outputFormat` is `"json"`, parse it.
   - `status: "failed"` → `error` says why; fall back in the orchestrator.
   - `status: "running"` → the wait ran out; poll `GET /runs/{id}` (or stream
     `GET /runs/{id}/events`).

**Tokens.** With `AUTH_MODE=token`, give the chat system an operator token in `API_CALLERS`
(`name|token|role|projects`). Today entries are comma-separated, so a token can be scoped to
**one** project or to `*`, and a list such as `p1,p2` keeps only `p1`. Use one entry per
project, e.g. `chat-main|tok-a|operator|<mainProjectId>,chat-gauge|tok-b|operator|<gaugeProjectId>`.

**Scheduled gauges.** Instead of calling on each refresh, a time trigger can run the gauge
every `refreshSeconds`:

```bash
curl -X POST "$XFLOWS/projects/$GAUGE_PROJECT/triggers" -H "Content-Type: application/json" \
  -d '{"type": "time", "enabled": true, "config": {"workflowId": "wf_'$GAUGE_PROJECT'_published", "intervalSeconds": 1800, "input": "{\"day\": 0, \"location\": \"Dubai\"}"}}'
```

The chat system then reads the latest succeeded run from `GET /projects/{id}/runs`. One trigger
carries one input, so a gauge whose arguments vary per user should be called directly instead.

**Runs from the Run page** use the latest saved graph and refuse one the Flow tab would refuse
(XP-13). A failure's reason, such as `HTTP 404 Not Found from GET …`, is shown in `run.error`
and in the gauge's error envelope (XP-14).

## 4. Checklist

- [ ] Main project: documents uploaded to the collection its Knowledge Base node names
- [ ] Main project: LiteLLM configs set; Error Log has `rethrow` on so failures reach the orchestrator
- [ ] Gauge project: output passes its Schema Validate; error branch ends in a JSON Transform envelope
- [ ] Secrets stored with `PUT /projects/{id}/secrets` and used only in headers
- [ ] Both projects published; persona config points at `wf_<projectId>_published` with `?wait=`
- [ ] Chat system parses `output` when `metadata.outputFormat == "json"`

## Limits today

- Knowledge Base: text formats only, lexical (BM25) ranking, no embeddings. Good for tens to a
  few hundred documents per collection.
- The Webhook node's own params (path, method, secret header) are informational; the real
  endpoint is `POST /webhooks/{triggerId}` with an HMAC `X-Webhook-Signature`.
- `node_skipped` / `node_routed_to_error` events arrive after the run, not as it happens (see the
  [platform audit](../reference/platform-audit.md)).
