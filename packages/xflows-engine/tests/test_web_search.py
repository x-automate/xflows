"""The Web Search node: SearXNG, DuckDuckGo, and failures that are not hidden."""

from __future__ import annotations

import json
import unittest
from typing import Any
from urllib.parse import parse_qs, urlsplit

from xflows_engine import create_default_registry
from xflows_engine.context import NodeExecutionContext
from xflows_engine.errors import HttpStatusError, NodeError, is_retryable
from xflows_engine.executors.retrieval import WebSearchExecutor

SEARXNG_RESPONSE = {
    "query": "mattarella",
    "number_of_results": 2,
    "results": [
        {
            "title": "Sergio Mattarella",
            "url": "https://example.test/a",
            "content": "President of <b>Italy</b> &amp; judge.",
            "engine": "wikipedia",
            "score": 1.5,
            "publishedDate": "2026-01-01",
        },
        {"title": "No URL here"},
        {"title": "Portrait", "url": "https://example.test/b", "img_src": "https://example.test/b.jpg"},
    ],
    "answers": ["He is the President of Italy."],
    "suggestions": ["mattarella biography"],
    "unresponsive_engines": [["bing", "timeout"]],
}

DUCKDUCKGO_HTML = """
<a rel="nofollow" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.test%2Fddg&rut=x" class='result-link'>Result <b>One</b></a>
<td class="result-snippet">A <b>snippet</b> here.</td>
<a href="https://duckduckgo.com/about">About</a>
"""


class _StatusError(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"status {status}")
        self.response = type("R", (), {"status_code": status, "reason_phrase": ""})()


def context(http: Any = None, runtime_config: dict[str, Any] | None = None) -> NodeExecutionContext:
    async def llm_chat(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"content": ""}

    return NodeExecutionContext(
        run_id="run_1", trace_id=None, user_input="fallback input", llm_chat=llm_chat,
        http_request=http, runtime_config=runtime_config if runtime_config is not None else {},
    )


class SearxngTests(unittest.IsolatedAsyncioTestCase):
    async def run_node(self, params: dict[str, Any], *, body: Any = None, value: Any = "mattarella", config=None, **node: Any):
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

        async def http(method: str, url: str, **options: Any) -> str:
            self.calls.append((method, url, options))
            return json.dumps(SEARXNG_RESPONSE if body is None else body)

        config = {"searxngBaseUrl": "http://searxng:8080"} if config is None else config
        spec = {"id": "web", "componentId": "WebSearch", "params": params, **node}
        return await WebSearchExecutor().execute(spec, {"value": value}, context(http, config))

    def query_of_last_call(self) -> dict[str, list[str]]:
        return parse_qs(urlsplit(self.calls[-1][1]).query)

    async def test_uses_the_configured_instance_and_asks_for_json(self) -> None:
        result = await self.run_node({})
        method, url, _ = self.calls[0]
        self.assertEqual(method, "GET")
        self.assertTrue(url.startswith("http://searxng:8080/search?"))
        self.assertEqual(self.query_of_last_call()["format"], ["json"])
        self.assertEqual(self.query_of_last_call()["q"], ["mattarella"])
        self.assertEqual(result.metadata["provider"], "searxng")

    async def test_query_param_is_a_template(self) -> None:
        """It used to be sent literally: the search was for the text "{input}"."""
        await self.run_node({"query": "{input.guest} biography"}, value={"guest": "Mattarella"})
        self.assertEqual(self.query_of_last_call()["q"], ["Mattarella biography"])

    async def test_options_reach_the_instance_and_empty_ones_do_not(self) -> None:
        await self.run_node(
            {"categories": "news", "engines": "wikipedia,bing", "language": "ar", "timeRange": "month", "safeSearch": "2", "page": 2}
        )
        query = self.query_of_last_call()
        self.assertEqual(query["categories"], ["news"])
        self.assertEqual(query["engines"], ["wikipedia,bing"])
        self.assertEqual(query["language"], ["ar"])
        self.assertEqual(query["time_range"], ["month"])
        self.assertEqual(query["safesearch"], ["2"])
        self.assertEqual(query["pageno"], ["2"])
        await self.run_node({"categories": "", "timeRange": ""})
        self.assertEqual(set(self.query_of_last_call()), {"q", "format"})

    async def test_base_url_on_the_node_wins_and_is_normalised(self) -> None:
        await self.run_node({"baseUrl": "https://search.example.test/search/"})
        self.assertTrue(self.calls[0][1].startswith("https://search.example.test/search?"))

    async def test_text_output_is_a_cited_list_for_a_prompt(self) -> None:
        result = await self.run_node({})
        self.assertIsInstance(result.value, str)
        self.assertIn("Answer: He is the President of Italy.", result.value)
        self.assertIn("1. Sergio Mattarella", result.value)
        self.assertIn("https://example.test/a", result.value)
        self.assertIn("President of Italy & judge.", result.value)

    async def test_json_output_keeps_structure(self) -> None:
        result = await self.run_node({"output": "json"})
        self.assertEqual(result.value["count"], 2)
        first, second = result.value["results"]
        self.assertEqual(first["snippet"], "President of Italy & judge.")
        self.assertEqual(first["engine"], "wikipedia")
        self.assertEqual(first["publishedDate"], "2026-01-01")
        self.assertEqual(second["imageUrl"], "https://example.test/b.jpg")
        self.assertEqual(result.value["suggestions"], ["mattarella biography"])
        self.assertEqual(result.value["unresponsiveEngines"], ["bing (timeout)"])

    async def test_top_k_limits_and_old_param_name_still_works(self) -> None:
        self.assertEqual((await self.run_node({"topK": 1, "output": "json"})).value["count"], 1)
        self.assertEqual((await self.run_node({"top_k": 1, "output": "json"})).value["count"], 1)

    async def test_timeout_comes_from_the_node(self) -> None:
        await self.run_node({}, timeoutS=7)
        self.assertEqual(self.calls[0][2]["timeout"], 7.0)

    async def test_no_results_passes_by_default_and_can_fail(self) -> None:
        result = await self.run_node({"output": "json"}, body={"results": []})
        self.assertEqual(result.value["count"], 0)
        with self.assertRaisesRegex(ValueError, "no results"):
            await self.run_node({"onEmpty": "fail"}, body={"results": []})

    async def test_no_results_because_engines_failed_is_not_reported_as_no_matches(self) -> None:
        """Seen live: every default engine was blocked, and it looked like an empty search."""
        body = {"results": [], "unresponsive_engines": [["brave", "too many requests"], ["duckduckgo", "CAPTCHA"]]}
        with self.assertRaisesRegex(NodeError, r"brave \(too many requests\), duckduckgo \(CAPTCHA\)") as caught:
            await self.run_node({}, body=body)
        self.assertTrue(is_retryable(caught.exception))

    async def test_a_failed_engine_alongside_results_is_only_noted(self) -> None:
        result = await self.run_node({})
        self.assertEqual(result.metadata["unresponsiveEngines"], ["bing (timeout)"])

    async def test_html_instead_of_json_is_a_clear_error(self) -> None:
        async def http(method: str, url: str, **options: Any) -> str:
            return "<html>not json</html>"

        node = {"id": "web", "params": {}}
        with self.assertRaisesRegex(ValueError, "did not return JSON"):
            await WebSearchExecutor().execute(node, {"value": "q"}, context(http, {"searxngBaseUrl": "http://s"}))

    async def test_a_request_failure_fails_the_node(self) -> None:
        """It used to pass the input through, so the prompt got the question as its "results"."""

        async def http(method: str, url: str, **options: Any) -> str:
            raise ConnectionError("refused")

        node = {"id": "web", "params": {}}
        with self.assertRaisesRegex(ConnectionError, "refused"):
            await WebSearchExecutor().execute(node, {"value": "q"}, context(http, {"searxngBaseUrl": "http://s"}))

    async def test_403_says_how_to_enable_json(self) -> None:
        async def http(method: str, url: str, **options: Any) -> str:
            raise _StatusError(403)

        node = {"id": "web", "params": {}}
        with self.assertRaisesRegex(Exception, "search.formats") as caught:
            await WebSearchExecutor().execute(node, {"value": "q"}, context(http, {"searxngBaseUrl": "http://s"}))
        self.assertFalse(is_retryable(caught.exception))

    async def test_5xx_is_retryable_and_429_too(self) -> None:
        for status in (503, 429):
            async def http(method: str, url: str, **options: Any) -> str:
                raise _StatusError(status)

            with self.assertRaises(HttpStatusError) as caught:
                await WebSearchExecutor().execute(
                    {"id": "web", "params": {}}, {"value": "q"}, context(http, {"searxngBaseUrl": "http://s"})
                )
            self.assertTrue(is_retryable(caught.exception))

    async def test_empty_query_is_an_error(self) -> None:
        with self.assertRaisesRegex(ValueError, "query is empty"):
            await self.run_node({}, value="   ")

    async def test_provider_searxng_without_instance_says_what_to_set(self) -> None:
        with self.assertRaisesRegex(ValueError, "searxngBaseUrl"):
            await self.run_node({"provider": "searxng"}, config={})

    async def test_unknown_provider_is_an_error(self) -> None:
        with self.assertRaisesRegex(ValueError, "provider must be"):
            await self.run_node({"provider": "bing"})


class DuckDuckGoTests(unittest.IsolatedAsyncioTestCase):
    async def run_node(self, params: dict[str, Any]) -> Any:
        self.urls: list[str] = []

        async def http(method: str, url: str, **options: Any) -> str:
            self.urls.append(url)
            return DUCKDUCKGO_HTML

        return await WebSearchExecutor().execute({"id": "web", "params": params}, {"value": "a query"}, context(http))

    async def test_auto_falls_back_to_duckduckgo_without_an_instance(self) -> None:
        result = await self.run_node({"output": "json"})
        self.assertIn("lite.duckduckgo.com", self.urls[0])
        self.assertIn("a+query", self.urls[0])
        self.assertEqual(result.value["provider"], "duckduckgo")
        self.assertEqual(
            result.value["results"],
            [{"title": "Result One", "url": "https://example.test/ddg", "snippet": "A snippet here."}],
        )

    async def test_text_output_matches_searxng(self) -> None:
        result = await self.run_node({})
        self.assertIn("1. Result One", result.value)


class RegistryTests(unittest.TestCase):
    def test_web_search_is_registered(self) -> None:
        self.assertIn("WebSearch", create_default_registry()._executors)


if __name__ == "__main__":
    unittest.main()
