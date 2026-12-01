from __future__ import annotations

from typing import Any

from ..base import BaseNodeExecutor
from ..context import NodeExecutionContext
from ..result import NodeExecutionResult
from ..templating import TemplateScope, render_text


class InputExecutor(BaseNodeExecutor):
    component_ids = ("Input",)

    async def execute(
        self,
        node: dict[str, Any],
        input_payload: dict[str, Any],
        context: NodeExecutionContext,
    ) -> NodeExecutionResult:
        return NodeExecutionResult(value=context.user_input)


class PromptTemplateExecutor(BaseNodeExecutor):
    component_ids = ("PromptTemplate",)

    async def execute(
        self,
        node: dict[str, Any],
        input_payload: dict[str, Any],
        context: NodeExecutionContext,
    ) -> NodeExecutionResult:
        params = node.get("params", {}) or {}
        scope = TemplateScope.from_context(input_payload, context)
        rendered = render_text(str(params.get("template", "{input}")), scope)
        system_prompt = render_text(str(params.get("system", "You are a helpful assistant.")), scope)
        metadata: dict[str, Any] = {"system": system_prompt}
        # The prompt owns the response contract: the next LLM uses this schema
        # unless it sets its own, so a schema can come from upstream data.
        output_schema = render_text(str(params.get("outputSchema") or ""), scope).strip()
        if output_schema:
            metadata["outputSchema"] = output_schema
        return NodeExecutionResult(value=rendered, metadata=metadata)


class OutputExecutor(BaseNodeExecutor):
    component_ids = ("Output",)

    async def execute(
        self,
        node: dict[str, Any],
        input_payload: dict[str, Any],
        context: NodeExecutionContext,
    ) -> NodeExecutionResult:
        return NodeExecutionResult(value=input_payload.get("value", ""))
