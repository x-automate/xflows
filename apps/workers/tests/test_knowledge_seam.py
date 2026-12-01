"""XP-6 (TC-XP6-08): the worker searches knowledge through the internal API."""

from __future__ import annotations

import unittest
from typing import Any
from unittest import mock

from app import activities
from xflows_engine import create_default_registry
from xflows_engine.context import NodeExecutionContext

PASSAGES = [{"docId": "kd_1", "docName": "incidents.md", "chunkIndex": 0, "score": 2.5, "text": "E11: 31%"}]


class FakeResponse:
    def __init__(self, status_code: int, payload: Any) -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = str(payload)

    def json(self) -> Any:
        return self._payload


class KnowledgeSeamTests(unittest.IsolatedAsyncioTestCase):
    def install(self, status_code: int, payload: Any) -> list[dict[str, Any]]:
        requests: list[dict[str, Any]] = []
        response = FakeResponse(status_code, payload)

        class FakeAsyncClient:
            def __init__(self, timeout: Any = None, **kwargs: Any) -> None:
                pass

            async def __aenter__(self) -> FakeAsyncClient:
                return self

            async def __aexit__(self, *exc: Any) -> bool:
                return False

            async def post(self, url: str, headers: dict | None = None, json: Any = None) -> FakeResponse:
                requests.append({"url": url, "headers": headers, "json": json})
                return response

        for target, value in (
            (activities.httpx, ("AsyncClient", FakeAsyncClient)),
            (activities.settings, ("internal_api_token", "tok")),
            (activities.settings, ("api_base_url", "http://api:10101")),
        ):
            patcher = mock.patch.object(target, value[0], value[1])
            patcher.start()
            self.addCleanup(patcher.stop)
        return requests

    async def test_search_posts_to_internal_endpoint_scoped_by_run(self) -> None:
        requests = self.install(200, PASSAGES)
        search = activities._knowledge_search_for("run_42")
        results = await search({"collection": "traffic", "query": "E11", "topK": 2, "minScore": 0})
        self.assertEqual(results, PASSAGES)
        self.assertEqual(requests[0]["url"], "http://api:10101/internal/runs/run_42/knowledge/search")
        self.assertEqual(requests[0]["headers"]["x-internal-token"], "tok")
        self.assertEqual(requests[0]["json"]["collection"], "traffic")

    async def test_knowledge_node_uses_the_worker_seam(self) -> None:
        self.install(200, PASSAGES)

        async def llm_chat(*args: Any, **kwargs: Any) -> dict:
            return {"content": ""}

        async def http(method: str, url: str) -> str:
            return ""

        context = NodeExecutionContext(
            run_id="run_42", trace_id=None, user_input="", llm_chat=llm_chat, http_request=http,
            runtime_config={}, knowledge_search=activities._knowledge_search_for("run_42"),
        )
        node = {"id": "kb", "componentId": "KnowledgeBase", "params": {"collection": "traffic"}}
        result = await create_default_registry().dispatch(node=node, input_payload={"value": "E11"}, context=context)
        self.assertEqual(result["value"], "[1] incidents.md (passage 1)\nE11: 31%")

    async def test_api_error_fails_the_node(self) -> None:
        self.install(409, {"detail": "Run run_42 has no project scope"})
        with self.assertRaisesRegex(RuntimeError, "HTTP 409"):
            await activities._knowledge_search_for("run_42")({"query": "x"})


if __name__ == "__main__":
    unittest.main()
