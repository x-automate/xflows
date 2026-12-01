# Generic Nodes Backend Redesign

This document explains what changed in the backend node architecture, why it changed, and how to add new node types safely.

## What changed

The node execution backend moved from hardcoded `if/elif` chains to a registry-based design with dedicated node modules.

Before:
- Node behavior was embedded in:
  - `apps/workers/app/activities.py`
  - `apps/api/app/main.py` (`execute_local_run`)
- Graph traversal logic was duplicated.
- Model compatibility between API and worker was not aligned.

After:
- Node behavior is now organized under one shared package, `packages/xflows-engine/xflows_engine/`.
- Both execution paths use:
  - `BaseNodeExecutor`
  - `NodeRegistry`
  - `NodeGraphRunner`
  - `normalize_workflow_graph(...)`
- Worker and API fallback both dispatch node execution through registry lookup.
- Worker models were aligned to API payload shape (`parent`, optional `x/y`, edge `kind/slot`).

## New structure

The shared package holds:

- `base.py`: executor contract
- `context.py`: per-run dependencies (LLM chat, HTTP, run ids)
- `result.py`: standardized output wrapper
- `registry.py`: `componentId -> executor` dispatch
- `graph.py`: normalization + topological execution runner
- `executors/`: typed node executors grouped by domain
- `factory.py`: default registry wiring

## Runtime behavior now

1. Workflow nodes/edges are normalized with `normalize_workflow_graph(...)`.
   - nested nodes (`parent`) are excluded from execution
   - only data edges are executed
2. `NodeGraphRunner` computes order and runs nodes.
3. Each node is executed via `NodeRegistry.dispatch(...)`.
4. Existing run/node events are still emitted (`node_started`, `node_succeeded`, `node_failed`).

This keeps behavior consistent across:
- Temporal worker path
- API local fallback path

## Built-in node component IDs

The default registry now includes these node component IDs:

- Input / template / output:
  - `Input`
  - `PromptTemplate`
  - `Output`
- LLM:
  - `LLM`
  - `OpenAIChat`
  - `AnthropicChat`
  - `ReActAgent`
  - `LiteLLM`
- HTTP:
  - `HttpRequest`
  - `ApiCaller` (alias: `ApiCall`)
- Triggers:
  - `Webhook` (alias: `WebhookTrigger`)
- Tracing:
  - `LangfuseTracer`
  - `LangsmithTracer`

### Node-specific config shape

- `LiteLLM`: `model`, `temperature`, `apiBase`
- `Webhook`: `path`, `method`, `secretHeader`
- `ApiCaller`: `url`, `method`
- `LangfuseTracer`: `host`, `publicKey`, `tags`
- `LangsmithTracer`: `endpoint`, `project`, `tags`

For tracer nodes, execution is pass-through (input value is preserved) while trace config is attached as output metadata.

## How to add a new node type

Add the node once, in `packages/xflows-engine`; the worker and the API fallback both use it. An executor stays free of service dependencies: anything that needs a service (a database, stored files, the LLM) is a callable on `NodeExecutionContext`, which the API and the worker each provide. See `xflows_engine/presentations.py` for the pattern when both can share the work.

### Step 1) Create an executor

Create a class in `executors/` that extends `BaseNodeExecutor` and declares `component_ids`.

```python
from __future__ import annotations

from typing import Any

from ..base import BaseNodeExecutor
from ..context import NodeExecutionContext
from ..result import NodeExecutionResult


class ApiTriggerExecutor(BaseNodeExecutor):
    component_ids = ("ApiTrigger",)

    async def execute(
        self,
        node: dict[str, Any],
        input_payload: dict[str, Any],
        context: NodeExecutionContext,
    ) -> NodeExecutionResult:
        params = node.get("params", {}) or {}
        url = str(params.get("url", ""))
        method = str(params.get("method", "POST"))
        if not url:
            raise ValueError("ApiTrigger requires params.url")
        body = str(input_payload.get("value", ""))
        response_text = await context.http_request(method, url)
        return NodeExecutionResult(value=response_text, metadata={"triggerBody": body})
```

### Step 2) Register it in `factory.py`

```python
def create_default_registry() -> NodeRegistry:
    default_executor = PassthroughExecutor()
    registry = NodeRegistry(default_executor=default_executor)
    registry.register(InputExecutor())
    registry.register(PromptTemplateExecutor())
    registry.register(ChatLikeExecutor())
    registry.register(HttpRequestExecutor())
    registry.register(ApiTriggerExecutor())  # new
    registry.register(OutputExecutor())
    return registry
```

### Step 3) Add tests

Add coverage in `packages/xflows-engine/tests/`. Test against the real thing where you can: the
presentation tests render real `.pptx` files, because tests that only faked the seam passed while
the worker returned blank decks.

At minimum test:
- dispatch maps `componentId` to the new executor
- expected success payload
- expected failure when required params are missing

## Example: adding another LiteLLM-based node

If you need a specialized LLM node (for example `LiteLLMModeration`) you can reuse `context.llm_chat(...)`:

```python
class LiteLLMModerationExecutor(BaseNodeExecutor):
    component_ids = ("LiteLLMModeration",)

    async def execute(self, node, input_payload, context):
        params = node.get("params", {}) or {}
        content = await context.llm_chat(
            str(input_payload.get("value", "")),
            params.get("systemPrompt"),
            params.get("model"),
            float(params.get("temperature", 0.0)),
        )
        return NodeExecutionResult(value=content)
```

Then register it in `factory.py` the same way as `ApiTriggerExecutor`.

## Compatibility and safety rules

- Keep `componentId` stable for existing nodes.
- Prefer adding executors instead of editing generic dispatch code.
- Preserve event contracts consumed by run stream clients.

## Quick checklist for any new node

- Add the executor class and register it in `factory.py`
- Add its catalog entry; every declared param must do something, and `visibleWhen` hides params that do not apply
- A failure a retry cannot fix raises `ValueError`; never report success for work that did not happen
- Add tests, and run a real run through the worker before calling it working
- Run tests: `pytest packages/xflows-engine/tests`, and `python -m pytest tests` in `apps/api` and `apps/workers`
