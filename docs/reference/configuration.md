# Configuration

Every environment variable per service. Pydantic settings with `.env` file support
(`apps/api/app/config.py`, `apps/workers/app/config.py`); the web app uses Vite env vars baked
at build time. Defaults below match the code; deployment defaults are in
`deploy/docker/.env.example`.

## API (`apps/api`)

| Variable | Default | Meaning |
|---|---|---|
| `APP_NAME` | `XFlows API` | FastAPI title |
| `ENVIRONMENT` | `dev` | deployment tag |
| `TEMPORAL_HOST_PORT` | `temporal:7233` | Temporal frontend address |
| `TEMPORAL_TASK_QUEUE` | `xflows-workflows` | task queue the API starts workflows on |
| `TEMPORAL_NAMESPACE` | `default` | |
| `INTERNAL_API_TOKEN` | unset | guards `POST /internal/runs/{runId}/events` (unset = no check) |
| `LITELLM_BASE_URL` | `http://litellm:4000` | fallback LLM base URL |
| `LITELLM_API_KEY` / `LITELLM_MASTER_KEY` | unset | auth for LiteLLM calls (fallback order: runtimeConfig key → `LITELLM_API_KEY` → `LITELLM_MASTER_KEY`) |
| `LITELLM_MODEL_ALIAS` | `gpt-4o-mini` | server default model |
| `SEARXNG_BASE_URL` | unset | default SearXNG for Web Search nodes, added to each run's config; a project's `searxngBaseUrl` overrides it. Compose sets `http://searxng:8080` |
| `CORS_ORIGINS` | `http://localhost:10100,http://127.0.0.1:10100` | comma-separated allowed origins |
| `DATABASE_URL` | `postgresql://postgres:postgres@postgres:5432/xflows` | Postgres DSN |
| `REDIS_URL` | `redis://redis:6379/0` | cache DSN (optional at runtime) |
| `PERSISTENCE_MODE` | `postgres` | `memory` \| `postgres` \| `dual` |
| `PERSISTENCE_READS_FROM_SQL` | `true` | used by `dual` mode |
| `SCHEMA_AUTO_MIGRATE` | `true` | apply embedded schema on startup |
| `DB_CONNECT_MAX_ATTEMPTS` | `5` | connection attempts before startup aborts |
| `DB_CONNECT_BACKOFF_S` | `1.0` | first retry delay; doubles each attempt (≈15 s total at the defaults) |
| `CACHE_TTL_SECONDS` | `30` | Redis cache TTL |
| `IDEMPOTENCY_TTL_SECONDS` | `86400` | idempotency key lifetime (24 h) |

## Worker (`apps/workers`)

| Variable | Default | Meaning |
|---|---|---|
| `TEMPORAL_HOST_PORT` | `temporal:7233` | |
| `TEMPORAL_NAMESPACE` | `default` | |
| `TEMPORAL_TASK_QUEUE` | `xflows-workflows` | queue polled by the worker |
| `LITELLM_BASE_URL` | `http://litellm:4000` | model router endpoint |
| `LITELLM_MODEL_ALIAS` | `gpt-4o-mini` | terminal fallback in model resolution |
| `LITELLM_API_KEY` | `not-used-for-local-proxy` | bearer token for LiteLLM (overridden by `runtimeConfig.litellmApiKey`) |
| `LANGFUSE_HOST` | unset | Langfuse tracing enabled only when host + both keys are set |
| `LANGFUSE_PUBLIC_KEY` | unset | |
| `LANGFUSE_SECRET_KEY` | unset | |
| `API_BASE_URL` | `http://api:10101` | where node/run events are POSTed |
| `INTERNAL_API_TOKEN` | unset | sent as `x-internal-token` on event POSTs |

Worker processes also bind a Prometheus HTTP server on port **10102**.

## Web (`apps/web`)

| Variable | Default | Meaning |
|---|---|---|
| `VITE_API_BASE_URL` | `http://localhost:10101` | API base for REST + SSE; **build-time** (passed as a Docker build arg) |

Dev server: Vite on port 10120 (`npm run dev`); the production image serves `dist/` via `serve`
on port 10100.

## SearXNG (compose)

`SEARXNG_SECRET` signs SearXNG's cookies and image proxy links. Its settings are in
`deploy/docker/searxng/settings.yml`; see
[choosing engines](../guides/documents-data-search.md#web-search-with-searxng).

## Temporal Server (compose)

Set in `deploy/docker/docker-compose.yml`:

- `DB=postgres12`, `DB_PORT=5432`, `POSTGRES_SEEDS=postgres`, `POSTGRES_USER`, `POSTGRES_PWD`
- Image `temporalio/auto-setup:1.25.2`; UI `temporalio/ui:2.31.2` on host port 10106.

## LiteLLM (`deploy/docker/litellm_config.yaml`)

- Default model entry: alias `gpt-4o-mini` → `openai/gpt-4o-mini`,
  `api_key: os.environ/OPENAI_API_KEY`.
- `router_settings.routing_strategy: simple-shuffle`.
- The proxy passes model names through verbatim; to serve Ollama/vLLM add aliases pointing at
  those backends (blueprint in [integrations](../architecture/integrations.md)).
- Auth: `LITELLM_MASTER_KEY` (used by XFlows as the default bearer when no runtime key is set)
  and `OPENAI_API_KEY` (for the OpenAI backend).

## Docker Compose Profiles

| Profile | Services |
|---|---|
| `core` | postgres, redis, temporal, temporal-ui, litellm, searxng, api, worker, web |
| `observability` | clickhouse, langfuse, prometheus, grafana |

Ports at a glance — every host-published port sits in the **10100–10200** range so the stack
can run alongside other systems on the same host (container-internal ports of third-party
services keep their image defaults; they are only reachable inside the compose network):

| Port | Service |
|---|---|
| 10100 | web (10120 = Vite dev) |
| 10101 | api |
| 10102 | worker metrics |
| 10103 | postgres |
| 10104 | redis |
| 10105 | temporal frontend |
| 10106 | temporal-ui |
| 10107 | litellm |
| 10108 | searxng (127.0.0.1 only) |
| 10109 | langfuse (→ container 3000) |
| 10110 | prometheus |
| 10111 | grafana |
| 10112 / 10113 | clickhouse HTTP / native |

Full service table: [deployment](../deployment/docker-compose.md).
