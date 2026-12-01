# Workflow Spec Package

Shared workflow contracts used by web, API, and workers.

## Scope

- Node and edge schema
- Workflow versioning and lifecycle metadata
- Run request and run event contracts
- Example workflow fixtures for tests and demos

## Files

- `workflow.schema.json` — the workflow document (what the editor exports, the Import/Export
  tab edits and `POST /workflows` accepts); pinned to the API models by
  `apps/api/tests/test_workflow_spec_contract.py`
- `run-events.schema.json` — run event contract
- `src/types.ts` — TypeScript types for both
- `examples/basic-workflow.json` — minimal Input → Prompt → LLM → Output
- `examples/personas/` — chat persona reference workflows (main Q&A over a knowledge base; the
  VIP Protection weather card, a port of sharedchat's `weather_forecast`; an any-location weather
  gauge; a knowledge base files search returning passages as JSON) plus sample knowledge files; see
  `docs/guides/persona-workflows.md`
