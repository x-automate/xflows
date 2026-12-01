"""An LLM's response contract: strict mode, schemas from a prompt, and the provider merge."""

from __future__ import annotations

import json
import unittest
from typing import Any

from xflows_engine import normalize_workflow_graph
from xflows_engine.context import NodeExecutionContext
from xflows_engine.executors.io import PromptTemplateExecutor
from xflows_engine.executors.llm import ChatLikeExecutor, LiteLlmExecutor, _is_strict_compatible


def context(llm: Any) -> NodeExecutionContext:
    async def http(*args: Any, **kwargs: Any) -> str:
        return ""

    return NodeExecutionContext(
        run_id="run_1", trace_id=None, user_input="", llm_chat=llm, http_request=http, runtime_config={}
    )


def recording_llm(*contents: str, finish_reason: str | None = None):
    calls: list[dict[str, Any]] = []
    remaining = list(contents)

    async def llm(prompt: str, system: str | None, model: str | None, temperature: float, **options: Any):
        calls.append({"prompt": prompt, "system": system, **options})
        response = {"content": remaining.pop(0) if len(remaining) > 1 else remaining[0], "usage": {}}
        if finish_reason:
            response["finishReason"] = finish_reason
        return response

    return llm, calls


STRICT = {
    "type": "object",
    "properties": {"a": {"type": "string"}},
    "required": ["a"],
    "additionalProperties": False,
}


class StrictCompatibilityTests(unittest.TestCase):
    def test_a_fully_closed_schema_is_compatible(self) -> None:
        self.assertTrue(_is_strict_compatible(STRICT))

    def test_what_openai_strict_mode_rejects_is_detected(self) -> None:
        """Both shipped examples used to send these with strict true, which is an HTTP 400."""
        rejected = [
            {"type": "object", "additionalProperties": {"type": "string"}},
            {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]},
            {
                "type": "object",
                "properties": {"a": {"type": "string"}, "b": {"type": "string"}},
                "required": ["a"],
                "additionalProperties": False,
            },
            {
                "type": "object",
                "properties": {"a": {"type": "array"}},
                "required": ["a"],
                "additionalProperties": False,
            },
            {
                "type": "object",
                "properties": {"a": {"type": "object", "properties": {}}},
                "required": ["a"],
                "additionalProperties": False,
            },
        ]
        for schema in rejected:
            self.assertFalse(_is_strict_compatible(schema), schema)


class ResponseFormatTests(unittest.IsolatedAsyncioTestCase):
    async def call(self, schema: Any) -> dict[str, Any]:
        llm, calls = recording_llm('{"a": "x"}')
        node = {"id": "llm", "params": {"outputSchema": json.dumps(schema)}}
        await ChatLikeExecutor().execute(node, {"value": "p"}, context(llm))
        return calls[0]["response_format"]["json_schema"]

    async def test_strict_is_only_claimed_when_the_provider_will_accept_it(self) -> None:
        self.assertTrue((await self.call(STRICT))["strict"])
        lax = {"type": "object", "properties": {"a": {"type": "string"}}}
        self.assertFalse((await self.call(lax))["strict"])

    async def test_cut_off_output_names_max_tokens(self) -> None:
        llm, _ = recording_llm('{"a": "unterminated', finish_reason="length")
        node = {"id": "llm", "params": {"outputSchema": json.dumps(STRICT), "maxRepairAttempts": 0}}
        with self.assertRaisesRegex(ValueError, "raise max_tokens"):
            await ChatLikeExecutor().execute(node, {"value": "p"}, context(llm))


class PromptSchemaTests(unittest.IsolatedAsyncioTestCase):
    async def test_prompt_renders_a_schema_from_upstream_data(self) -> None:
        node = {"id": "prm", "params": {"template": "Fill.", "outputSchema": "{nodes.inspect.fillSchema}"}}
        payload = {"value": {"fillSchema": STRICT}, "sourceNodeId": "inspect", "upstreamIds": ["inspect"]}
        result = await PromptTemplateExecutor().execute(node, payload, context(None))
        self.assertEqual(json.loads(result.metadata["outputSchema"]), STRICT)

    async def test_prompt_without_a_schema_adds_nothing(self) -> None:
        node = {"id": "prm", "params": {"template": "Fill."}}
        result = await PromptTemplateExecutor().execute(node, {"value": ""}, context(None))
        self.assertNotIn("outputSchema", result.metadata)

    async def test_llm_uses_the_prompts_schema(self) -> None:
        llm, calls = recording_llm('{"a": "x"}')
        result = await ChatLikeExecutor().execute(
            {"id": "llm", "params": {}}, {"value": "p", "outputSchema": json.dumps(STRICT)}, context(llm)
        )
        self.assertEqual(result.value, {"a": "x"})
        self.assertEqual(calls[0]["response_format"]["json_schema"]["schema"], STRICT)

    async def test_litellm_uses_the_prompts_schema(self) -> None:
        llm, calls = recording_llm('{"a": "x"}')
        result = await LiteLlmExecutor().execute(
            {"id": "llm", "params": {"outputSchema": ""}}, {"value": "p", "outputSchema": STRICT}, context(llm)
        )
        self.assertEqual(result.value, {"a": "x"})
        self.assertIn("response_format", calls[0])

    async def test_a_schema_on_the_llm_wins(self) -> None:
        own = {**STRICT, "properties": {"b": {"type": "string"}}, "required": ["b"]}
        llm, calls = recording_llm('{"b": "x"}')
        await ChatLikeExecutor().execute(
            {"id": "llm", "params": {"outputSchema": json.dumps(own)}},
            {"value": "p", "outputSchema": json.dumps(STRICT)},
            context(llm),
        )
        self.assertEqual(calls[0]["response_format"]["json_schema"]["schema"], own)


class ProviderMergeTests(unittest.TestCase):
    def merged(self, container: dict[str, Any], provider: dict[str, Any]) -> dict[str, Any]:
        nodes = [
            {"id": "llm", "componentId": "LLM", "params": container},
            {"id": "child", "componentId": "LiteLLM", "parent": "llm", "params": provider},
        ]
        return normalize_workflow_graph(nodes, [])[0][0]["params"]

    def test_an_empty_provider_param_does_not_erase_the_containers(self) -> None:
        """The editor writes outputSchema: "" on the provider, which erased the LLM's schema."""
        params = self.merged({"outputSchema": "{...}", "max_tokens": 900}, {"outputSchema": "", "model": "m"})
        self.assertEqual(params["outputSchema"], "{...}")
        self.assertEqual(params["model"], "m")

    def test_a_set_provider_param_still_wins(self) -> None:
        params = self.merged({"max_tokens": 900, "temperature": 0.2}, {"max_tokens": 512, "temperature": 0})
        self.assertEqual(params, {"max_tokens": 512, "temperature": 0})

    def test_an_empty_provider_param_with_no_container_value_is_kept(self) -> None:
        self.assertEqual(self.merged({}, {"apiBase": ""}), {"apiBase": ""})


if __name__ == "__main__":
    unittest.main()
