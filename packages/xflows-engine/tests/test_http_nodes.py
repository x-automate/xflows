"""XP-4: API Caller and HTTP send templated URLs, headers and bodies (TC-XP4-01 .. 07)."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from xflows_engine import create_default_registry
from xflows_engine.context import NodeExecutionContext
from xflows_engine.errors import HttpStatusError, is_retryable
from xflows_engine.executors.http import HttpRequestExecutor
from xflows_engine.executors.integrations import ApiCallerExecutor
from xflows_engine.templating import TemplateError


class RecordingHttp:
    def __init__(self, response: str = '{"ok": true}') -> None:
        self.calls: list[dict] = []
        self.response = response

    async def __call__(self, method: str, url: str, **options) -> str:
        self.calls.append({"method": method, "url": url, **options})
        return self.response


def context(http, runtime_config: dict | None = None) -> NodeExecutionContext:
    async def llm_chat(*args, **kwargs):
        return {"content": ""}

    return NodeExecutionContext(
        run_id="run_1",
        trace_id="trace_1",
        user_input="",
        llm_chat=llm_chat,
        http_request=http,
        runtime_config=runtime_config or {},
    )


def node(component: str = "ApiCaller", **params) -> dict:
    return {"id": "api", "componentId": component, "params": {"method": "GET", **params}}


GEO_FAN_IN = {
    "value": '{"results": [{"latitude": 25.07, "longitude": 55.3}]}',
    "branches": {
        "e1": {"value": '{"results": [{"latitude": 25.07, "longitude": 55.3}]}'},
        "e2": {"value": '{"day": 2, "location": "Abu Dhabi"}'},
    },
    "branchSources": {"e1": "api_geo", "e2": "inp_args"},
    "upstreamIds": ["api_geo", "inp_args"],
}


class HttpNodeTests(unittest.IsolatedAsyncioTestCase):
    # TC-XP4-01
    async def test_api_caller_renders_url(self) -> None:
        http = RecordingHttp()
        url = (
            "https://api.example/forecast?lat={nodes.api_geo.results.0.latitude}"
            "&lon={input.results.0.longitude}&days={nodes.inp_args.day|add:1}"
            "&name={nodes.inp_args.location|url}"
        )
        result = await ApiCallerExecutor().execute(node(url=url), GEO_FAN_IN, context(http))
        self.assertEqual(
            http.calls[0]["url"],
            "https://api.example/forecast?lat=25.07&lon=55.3&days=3&name=Abu%20Dhabi",
        )
        self.assertNotIn("headers", http.calls[0])
        self.assertEqual(result.metadata["url"], http.calls[0]["url"])

    # TC-XP4-02
    async def test_api_caller_sends_headers_with_secret(self) -> None:
        http = RecordingHttp()
        params = {
            "url": "https://risk.example/v1/score",
            "headers": json.dumps({"Authorization": "Bearer {config.riskApiKey}", "X-Run": "{run.id}"}),
        }
        result = await ApiCallerExecutor().execute(
            node(**params), {"value": ""}, context(http, {"riskApiKey": "sk-secret"})
        )
        self.assertEqual(http.calls[0]["headers"], {"Authorization": "Bearer sk-secret", "X-Run": "run_1"})
        self.assertEqual(result.metadata["headerNames"], ["Authorization", "X-Run"])
        self.assertNotIn("sk-secret", json.dumps(result.to_payload()))

    # TC-XP4-03 / TC-XP16-03: never in the URL template (it is reported in
    # metadata and errors); allowed in the body, which is never echoed.
    async def test_secret_in_url_is_refused(self) -> None:
        http = RecordingHttp()
        with self.assertRaisesRegex(TemplateError, "is a secret"):
            await ApiCallerExecutor().execute(
                node(url="https://x.example/?key={config.riskApiKey}"),
                {"value": ""},
                context(http, {"riskApiKey": "sk-secret"}),
            )
        self.assertEqual(http.calls, [])
        result = await ApiCallerExecutor().execute(
            node(method="POST", url="https://x.example/token", body='{"client_secret": "{config.clientSecret}"}'),
            {"value": ""},
            context(http, {"clientSecret": "cs-123"}),
        )
        self.assertEqual(json.loads(http.calls[0]["body"]), {"client_secret": "cs-123"})
        self.assertNotIn("cs-123", json.dumps(result.to_payload()))

    # TC-XP4-04
    async def test_api_caller_sends_body(self) -> None:
        http = RecordingHttp()
        body = '{"query": "{input}", "day": {nodes.inp_args.day}}'
        payload = {**GEO_FAN_IN, "value": 'say "hi"\nplease'}
        await ApiCallerExecutor().execute(node(method="POST", url="https://x.example/", body=body), payload, context(http))
        call = http.calls[0]
        self.assertEqual(json.loads(call["body"]), {"query": 'say "hi"\nplease', "day": 2})
        self.assertEqual(call["headers"]["Content-Type"], "application/json")
        await ApiCallerExecutor().execute(
            node(method="PUT", url="https://x.example/", body="plain {nodes.inp_args.location}"),
            GEO_FAN_IN,
            context(http),
        )
        self.assertEqual(http.calls[1]["body"], "plain Abu Dhabi")
        self.assertTrue(http.calls[1]["headers"]["Content-Type"].startswith("text/plain"))
        with self.assertRaisesRegex(ValueError, "not sent with GET"):
            await ApiCallerExecutor().execute(node(url="https://x.example/", body="x"), {"value": ""}, context(http))

    # TC-XP4-05
    async def test_response_type_json(self) -> None:
        result = await ApiCallerExecutor().execute(
            node(url="https://x.example/", responseType="json"), {"value": ""}, context(RecordingHttp('{"a": [1]}'))
        )
        self.assertEqual(result.value, {"a": [1]})
        text = await ApiCallerExecutor().execute(
            node(url="https://x.example/"), {"value": ""}, context(RecordingHttp('{"a": [1]}'))
        )
        self.assertEqual(text.value, '{"a": [1]}')
        with self.assertRaisesRegex(ValueError, "response is not JSON"):
            await ApiCallerExecutor().execute(
                node(url="https://x.example/", responseType="json"), {"value": ""}, context(RecordingHttp("<html>"))
            )

    # TC-XP4-06
    async def test_http_request_body_uses_input(self) -> None:
        http = RecordingHttp()
        await HttpRequestExecutor().execute(
            node("HttpRequest", method="POST", url="https://x.example/", body_uses_input=True),
            {"value": {"question": "q"}},
            context(http),
        )
        self.assertEqual(json.loads(http.calls[0]["body"]), {"question": "q"})
        await HttpRequestExecutor().execute(
            node("HttpRequest", method="GET", url="https://x.example/", body_uses_input=True),
            {"value": "ignored on GET"},
            context(http),
        )
        self.assertNotIn("body", http.calls[1])

    # TC-XP4-07
    async def test_legacy_two_argument_seam(self) -> None:
        calls = []

        async def legacy(method: str, url: str) -> str:
            calls.append((method, url))
            return "pong"

        registry = create_default_registry()
        result = await registry.dispatch(
            node=node(url="https://x.example/ping"), input_payload={"value": ""}, context=context(legacy)
        )
        self.assertEqual(result["value"], "pong")
        self.assertEqual(calls, [("GET", "https://x.example/ping")])


class GenericApiCallerTests(unittest.IsolatedAsyncioTestCase):
    """XP-16: one API Caller, configured — not customised — per API."""

    # TC-XP16-01
    async def test_query_object_is_encoded_and_merged(self) -> None:
        http = RecordingHttp()
        query = json.dumps({"q": "{nodes.inp_args.location}", "ids": ["1", "2"], "limit": 5, "skip": None, "t": "12:00"})
        await ApiCallerExecutor().execute(
            node(url="https://api.example/v1/search?lang=en", query=query), GEO_FAN_IN, context(http)
        )
        self.assertEqual(
            http.calls[0]["url"], "https://api.example/v1/search?lang=en&q=Abu%20Dhabi&ids=1&ids=2&limit=5&t=12:00"
        )

    # TC-XP16-02
    async def test_secret_query_values_are_redacted(self) -> None:
        http = RecordingHttp()
        query = json.dumps({"city": "Dubai", "appid": "{config.weatherApiKey}"})
        result = await ApiCallerExecutor().execute(
            node(url="https://api.weather.example/data", query=query), {"value": ""}, context(http, {"weatherApiKey": "k-1"})
        )
        self.assertEqual(http.calls[0]["url"], "https://api.weather.example/data?city=Dubai&appid=k-1")
        self.assertEqual(result.metadata["url"], "https://api.weather.example/data?city=Dubai&appid=%2A%2A%2A")
        self.assertNotIn("k-1", json.dumps(result.to_payload()))

    # TC-XP16-04
    async def test_form_body(self) -> None:
        http = RecordingHttp('{"access_token": "t"}')
        await ApiCallerExecutor().execute(
            node(
                method="POST",
                url="https://auth.example/oauth/token",
                headers=json.dumps({"Content-Type": "application/x-www-form-urlencoded"}),
                body='{"grant_type": "client_credentials", "client_id": "{config.clientId}", '
                     '"client_secret": "{config.clientSecret}", "scope": "read write"}',
                responseType="json",
            ),
            {"value": ""},
            context(http, {"clientId": "id-1", "clientSecret": "cs-1"}),
        )
        call = http.calls[0]
        self.assertEqual(call["body"], "grant_type=client_credentials&client_id=id-1&client_secret=cs-1&scope=read+write")
        self.assertEqual(call["headers"]["Content-Type"], "application/x-www-form-urlencoded")

    # TC-XP16-05
    async def test_full_response_mode(self) -> None:
        http = RecordingHttp({"status": 404, "headers": {"content-type": "application/json"}, "text": '{"error": "not found"}'})
        result = await ApiCallerExecutor().execute(
            node(url="https://api.example/v1/items/9", responseType="full"), {"value": ""}, context(http)
        )
        self.assertTrue(http.calls[0]["full"])
        self.assertEqual(
            result.value,
            {"status": 404, "ok": False, "headers": {"content-type": "application/json"}, "body": {"error": "not found"}},
        )
        self.assertEqual(result.metadata["httpStatus"], 404)
        with self.assertRaisesRegex(RuntimeError, "does not support responseType 'full'"):
            await ApiCallerExecutor().execute(
                node(url="https://api.example/", responseType="full"), {"value": ""}, context(RecordingHttp("text"))
            )

    # TC-XP16-06
    async def test_http_status_errors_are_classified_and_redacted(self) -> None:
        def failing(status: int, reason: str):
            async def http(method: str, url: str, **options) -> str:
                error = RuntimeError(f"Client error '{status}' for url '{url}'")
                error.response = SimpleNamespace(status_code=status, reason_phrase=reason)
                raise error

            return http

        query = json.dumps({"appid": "{config.weatherApiKey}"})
        with self.assertRaises(HttpStatusError) as caught:
            await ApiCallerExecutor().execute(
                node(url="https://api.example/v1", query=query), {"value": ""},
                context(failing(404, "Not Found"), {"weatherApiKey": "k-1"}),
            )
        self.assertEqual(caught.exception.status, 404)
        self.assertFalse(is_retryable(caught.exception))
        self.assertEqual(str(caught.exception), "HTTP 404 Not Found from GET https://api.example/v1?appid=%2A%2A%2A")
        with self.assertRaises(HttpStatusError) as unavailable:
            await ApiCallerExecutor().execute(
                node(url="https://api.example/v1"), {"value": ""}, context(failing(503, "Service Unavailable"))
            )
        self.assertTrue(is_retryable(unavailable.exception))

    # TC-XP16-07
    async def test_node_timeout_is_the_request_timeout(self) -> None:
        http = RecordingHttp()
        await ApiCallerExecutor().execute({**node(url="https://api.example/slow"), "timeoutS": 45}, {"value": ""}, context(http))
        await ApiCallerExecutor().execute(node(url="https://api.example/fast"), {"value": ""}, context(http))
        self.assertEqual(http.calls[0]["timeout"], 45.0)
        self.assertNotIn("timeout", http.calls[1])


if __name__ == "__main__":
    unittest.main()
