"""Worker seams for documents and data: real rendering, API calls stubbed at the HTTP layer."""

from __future__ import annotations

import base64
import io
import json
import unittest
from typing import Any
from unittest import mock

import httpx
from pptx import Presentation
from pptx.util import Inches

from app import activities
from app.provider_router import LiteLLMRouter
from xflows_engine.errors import is_retryable


def template_bytes() -> bytes:
    prs = Presentation()
    box = prs.slides.add_slide(prs.slide_layouts[6]).shapes.add_textbox(0, 0, Inches(3), Inches(1))
    box.name = "Guest"
    box.text_frame.text = "Sample"
    buffer = io.BytesIO()
    prs.save(buffer)
    return buffer.getvalue()


class _FakeApi:
    """Answers the internal file and data endpoints."""

    def __init__(self) -> None:
        self.stored: list[tuple[str, bytes, str]] = []
        self.posted: list[dict[str, Any]] = []
        self.file_status = 200
        self.store_status = 200
        self.data_response = httpx.Response(200, json={"rows": []})

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/files") and request.method == "POST":
            if self.store_status != 200:
                return httpx.Response(self.store_status, json={"detail": "refused"})
            self.stored.append(
                (request.url.params["name"], request.content, request.headers["content-type"])
            )
            return httpx.Response(200, json={"id": "file_out", "url": "/projects/p/files/file_out/content"})
        if "/files/" in path:
            if self.file_status != 200:
                return httpx.Response(self.file_status, json={"detail": "no"})
            return httpx.Response(200, content=template_bytes())
        self.posted.append({"path": path, "body": json.loads(request.content)})
        return self.data_response

    def patch(self) -> Any:
        transport = httpx.MockTransport(self)
        real_client = httpx.AsyncClient

        def client(**kwargs: Any) -> httpx.AsyncClient:
            return real_client(transport=transport, **kwargs)

        return mock.patch.object(activities.httpx, "AsyncClient", client)


class PresentationSeamTests(unittest.IsolatedAsyncioTestCase):
    async def test_fill_uses_the_template_and_stores_the_deck(self) -> None:
        """This path used to return a blank deck: its internal endpoint never existed."""
        api = _FakeApi()
        with api.patch():
            result = await activities._presentation_service("run_1").generate(
                {
                    "mode": "fill_template",
                    "template": {"source": "project", "id": "file_t"},
                    "data": {"slide1.Guest": "Real"},
                    "fileName": "brief.pptx",
                    "output": "url",
                }
            )
        self.assertEqual(result["url"], "/projects/p/files/file_out/content")
        self.assertEqual(result["filled"], ["slide1.Guest"])
        name, content, content_type = api.stored[0]
        self.assertEqual(name, "brief.pptx")
        self.assertIn("presentation", content_type)
        prs = Presentation(io.BytesIO(content))
        self.assertEqual(prs.slides[0].shapes[0].text_frame.text, "Real")

    async def test_inspect_reads_the_template_through_the_api(self) -> None:
        api = _FakeApi()
        with api.patch():
            info = await activities._presentation_service("run_1").inspect(
                {"template": {"source": "project", "id": "file_t"}}
            )
        self.assertEqual([field["key"] for field in info["fields"]], ["slide1.Guest"])

    async def test_a_missing_file_is_not_retried(self) -> None:
        api = _FakeApi()
        api.file_status = 404
        with api.patch(), self.assertRaisesRegex(ValueError, "select the file again") as caught:
            await activities._presentation_service("run_1").inspect({"template": {"source": "project", "id": "x"}})
        self.assertFalse(is_retryable(caught.exception))

    async def test_an_api_outage_is_retried(self) -> None:
        api = _FakeApi()
        api.file_status = 503
        with api.patch(), self.assertRaises(RuntimeError) as caught:
            await activities._presentation_service("run_1").inspect({"template": {"source": "project", "id": "x"}})
        self.assertTrue(is_retryable(caught.exception))

    async def test_a_store_failure_fails_the_node_instead_of_a_blank_success(self) -> None:
        api = _FakeApi()
        api.store_status = 503
        with api.patch(), self.assertRaises(RuntimeError):
            await activities._presentation_service("run_1").generate(
                {"mode": "generate", "title": "T", "data": "x", "output": "url"}
            )

    async def test_a_run_without_a_project_is_told_to_use_base64(self) -> None:
        api = _FakeApi()
        api.store_status = 409
        with api.patch(), self.assertRaisesRegex(ValueError, "use output base64"):
            await activities._presentation_service("run_1").generate(
                {"mode": "generate", "title": "T", "data": "x", "output": "url"}
            )

    async def test_inline_output_within_the_limit_is_returned(self) -> None:
        api = _FakeApi()
        with api.patch():
            result = await activities._presentation_service("run_1").generate(
                {"mode": "generate", "title": "T", "data": "x", "output": "base64"}
            )
        self.assertGreater(len(Presentation(io.BytesIO(base64.b64decode(result["base64"]))).slides), 0)

    async def test_inline_output_over_the_temporal_limit_fails_clearly(self) -> None:
        api = _FakeApi()
        with api.patch(), mock.patch.object(activities, "_INLINE_OUTPUT_LIMIT_BYTES", 100):
            with self.assertRaisesRegex(ValueError, "output to url"):
                await activities._presentation_service("run_1").generate(
                    {"mode": "generate", "title": "T", "data": "x", "output": "base64"}
                )


class DataSeamTests(unittest.IsolatedAsyncioTestCase):
    def seam(self) -> Any:
        return activities._datasource_seam("run_1", "database/query", "database query", {"databaseUrl": "postgresql://h/x"})

    async def test_the_nodes_config_travels_with_the_request(self) -> None:
        api = _FakeApi()
        with api.patch():
            await self.seam()({"operation": "schema", "timeoutS": 5})
        call = api.posted[0]
        self.assertTrue(call["path"].endswith("/internal/runs/run_1/database/query"))
        self.assertEqual(call["body"]["runtimeConfig"], {"databaseUrl": "postgresql://h/x"})

    async def test_bad_sql_is_not_retried_and_keeps_its_message(self) -> None:
        api = _FakeApi()
        api.data_response = httpx.Response(422, json={"detail": 'Database error: column "x" does not exist.'})
        with api.patch(), self.assertRaisesRegex(ValueError, 'column "x"') as caught:
            await self.seam()({"operation": "query", "sql": "SELECT x"})
        self.assertFalse(is_retryable(caught.exception))

    async def test_an_unreachable_database_is_retried(self) -> None:
        api = _FakeApi()
        api.data_response = httpx.Response(502, json={"detail": "Could not reach the database"})
        with api.patch(), self.assertRaisesRegex(RuntimeError, "Could not reach") as caught:
            await self.seam()({"operation": "query", "sql": "SELECT 1"})
        self.assertTrue(is_retryable(caught.exception))

    async def test_the_http_timeout_follows_the_nodes_timeout(self) -> None:
        seen: list[Any] = []
        real_client = httpx.AsyncClient
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json={}))

        def client(**kwargs: Any) -> httpx.AsyncClient:
            seen.append(kwargs.get("timeout"))
            return real_client(transport=transport, **kwargs)

        with mock.patch.object(activities.httpx, "AsyncClient", client):
            await self.seam()({"operation": "query", "sql": "SELECT 1", "timeoutS": 300})
        self.assertEqual(seen[0], 315.0)


class RouterFinishReasonTests(unittest.IsolatedAsyncioTestCase):
    async def test_finish_reason_is_reported(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, json={"choices": [{"message": {"content": "x"}, "finish_reason": "length"}], "usage": {}}
            )

        router = LiteLLMRouter(transport=httpx.MockTransport(handler))
        result = await router.chat("hi", model_hint="m")
        self.assertEqual(result["finishReason"], "length")


if __name__ == "__main__":
    unittest.main()
