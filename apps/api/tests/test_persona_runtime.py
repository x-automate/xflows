"""Persona runtime: JSON run output (XP-1), HTTP seam (XP-4), ?wait= (XP-7), publish (XP-8)."""

from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from fastapi.testclient import TestClient
from tests.test_auth import _FakeGateway, _make_app

OWNER = {"Authorization": "Bearer tok-owner"}
WORKER = {"x-internal-token": "tok-worker"}

STRUCTURED_GRAPH = {
    "nodes": [
        {"id": "inp", "componentId": "Input", "params": {}},
        {
            "id": "shape",
            "componentId": "JsonTransform",
            "params": {"template": '{"status": "ok", "unit": "°C", "label": "Dubai · high", "echo": {input}, "stale": false}'},
        },
        {"id": "out", "componentId": "Output", "params": {}},
    ],
    "edges": [
        {"id": "e1", "source": "inp", "target": "shape", "kind": "data"},
        {"id": "e2", "source": "shape", "target": "out", "kind": "data"},
    ],
}
TEXT_GRAPH = {
    "nodes": [
        {"id": "inp", "componentId": "Input", "params": {}},
        {"id": "out", "componentId": "Output", "params": {}},
    ],
    "edges": [{"id": "e1", "source": "inp", "target": "out", "kind": "data"}],
}


class _ApiCase(unittest.TestCase):
    connected = False  # local engine path unless a test needs the worker path

    def setUp(self) -> None:
        self.main = _make_app()
        self.main.temporal_gateway = _FakeGateway(connected=self.connected)
        self._client_cm = TestClient(self.main.app)
        self.client = self._client_cm.__enter__()
        self.client.post("/projects", json={"id": "p1", "name": "Traffic persona"}, headers=OWNER)

    def tearDown(self) -> None:
        self._client_cm.__exit__(None, None, None)

    def register(self, workflow_id: str, graph: dict, project_id: str | None = "p1") -> None:
        metadata = {"projectId": project_id} if project_id else {}
        response = self.client.post(
            "/workflows", json={"id": workflow_id, "name": workflow_id, **graph, "metadata": metadata}, headers=OWNER
        )
        assert response.status_code == 200, response.text

    def run_and_wait(self, workflow_id: str, run_input: str, wait: float = 10) -> dict:
        response = self.client.post(
            f"/workflows/{workflow_id}/runs", params={"wait": wait}, json={"input": run_input}, headers=OWNER
        )
        assert response.status_code == 200, response.text
        return response.json()


class RunOutputTests(_ApiCase):
    # TC-XP1-01, TC-XP1-04
    def test_local_dict_output_is_json(self) -> None:
        self.register("wf_struct", STRUCTURED_GRAPH)
        run = self.run_and_wait("wf_struct", "hi")
        self.assertEqual(run["status"], "succeeded", run)
        self.assertEqual(
            json.loads(run["output"]),
            {"status": "ok", "unit": "°C", "label": "Dubai · high", "echo": "hi", "stale": False},
        )
        self.assertIn("°C", run["output"])  # not ASCII-escaped
        self.assertEqual(run["metadata"]["outputFormat"], "json")
        history = self.client.get(f"/runs/{run['id']}/events/history", headers=OWNER).json()
        succeeded = [event for event in history if event["type"] == "run_succeeded"]
        self.assertEqual(succeeded[0]["payload"]["output"], run["output"])

    # TC-XP1-02
    def test_local_text_output_unchanged(self) -> None:
        self.register("wf_text", TEXT_GRAPH)
        run = self.run_and_wait("wf_text", "plain answer")
        self.assertEqual(run["output"], "plain answer")
        self.assertEqual(run["metadata"]["outputFormat"], "text")


class WorkerRunOutputTests(_ApiCase):
    connected = True

    # TC-XP1-03
    def test_worker_dict_output_is_json(self) -> None:
        self.register("wf_struct", STRUCTURED_GRAPH)
        run = self.client.post("/workflows/wf_struct/runs", json={"input": "x"}, headers=OWNER).json()
        event = self.client.post(
            f"/internal/runs/{run['id']}/events",
            json={"type": "run_succeeded", "payload": {"output": {"status": "ok", "value": 31.1, "error": None}}},
            headers=WORKER,
        )
        self.assertEqual(event.status_code, 200, event.text)
        self.assertEqual(json.loads(event.json()["payload"]["output"]), {"status": "ok", "value": 31.1, "error": None})
        stored = self.client.get(f"/runs/{run['id']}", headers=OWNER).json()
        self.assertEqual(stored["output"], '{"status": "ok", "value": 31.1, "error": null}')
        self.assertEqual(stored["metadata"]["outputFormat"], "json")


class SyncRunTests(_ApiCase):
    # TC-XP7-01
    def test_wait_returns_finished_run(self) -> None:
        self.register("wf_text", TEXT_GRAPH)
        run = self.run_and_wait("wf_text", "hello", wait=10)
        self.assertEqual(run["status"], "succeeded")
        self.assertEqual(run["output"], "hello")

    # TC-XP7-02
    def test_no_wait_returns_immediately(self) -> None:
        self.register("wf_text", TEXT_GRAPH)
        response = self.client.post("/workflows/wf_text/runs", json={"input": "hello"}, headers=OWNER)
        self.assertIn(response.json()["status"], ("queued", "running"))

    # TC-XP7-03
    def test_wait_limit(self) -> None:
        self.register("wf_text", TEXT_GRAPH)
        response = self.client.post("/workflows/wf_text/runs", params={"wait": 121}, json={"input": "x"}, headers=OWNER)
        self.assertEqual(response.status_code, 422)

    def test_wait_returns_running_run_when_time_is_up(self) -> None:
        graph = {
            "nodes": [
                {"id": "inp", "componentId": "Input", "params": {}},
                {"id": "pause", "componentId": "Wait", "params": {"seconds": 3}},
                {"id": "out", "componentId": "Output", "params": {}},
            ],
            "edges": [
                {"id": "e1", "source": "inp", "target": "pause"},
                {"id": "e2", "source": "pause", "target": "out"},
            ],
        }
        self.register("wf_slow", graph)
        run = self.run_and_wait("wf_slow", "x", wait=0.5)
        self.assertEqual(run["status"], "running")


class PublishTests(_ApiCase):
    def save_graph(self, graph: dict) -> None:
        response = self.client.patch("/projects/p1", json={"graph": graph}, headers=OWNER)
        assert response.status_code == 200, response.text

    # TC-XP8-01
    def test_publish_creates_published_workflow(self) -> None:
        self.save_graph(TEXT_GRAPH)
        response = self.client.post("/projects/p1/publish", headers=OWNER)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["workflow"]["id"], "wf_p1_published")
        self.assertEqual(body["workflow"]["status"], "published")
        self.assertEqual(body["workflow"]["version"], 1)
        self.assertEqual(body["workflow"]["metadata"]["projectId"], "p1")
        self.assertEqual(body["invokePath"], "/workflows/wf_p1_published/runs")
        run = self.run_and_wait("wf_p1_published", "via the published id")
        self.assertEqual(run["output"], "via the published id")
        self.assertEqual(run["projectId"], "p1")
        self.assertEqual(
            self.client.get("/workflows/wf_p1_published", headers=OWNER).json()["status"], "published"
        )

    # TC-XP8-02
    def test_republish_bumps_only_on_change(self) -> None:
        self.save_graph(TEXT_GRAPH)
        self.client.post("/projects/p1/publish", headers=OWNER)
        again = self.client.post("/projects/p1/publish", headers=OWNER).json()
        self.assertEqual(again["workflow"]["version"], 1)
        self.save_graph(STRUCTURED_GRAPH)
        changed = self.client.post("/projects/p1/publish", headers=OWNER).json()
        self.assertEqual(changed["workflow"]["version"], 2)
        self.assertEqual(len(changed["workflow"]["nodes"]), 3)

    # TC-XP8-03
    def test_test_run_leaves_published_alone(self) -> None:
        self.save_graph(TEXT_GRAPH)
        self.client.post("/projects/p1/publish", headers=OWNER)
        test_run = self.client.post(
            "/projects/p1/runs",
            json={"input": "draft", "workflow": {"name": "draft", **STRUCTURED_GRAPH}},
            headers=OWNER,
        )
        self.assertEqual(test_run.status_code, 200, test_run.text)
        published = self.client.get("/workflows/wf_p1_published", headers=OWNER).json()
        self.assertEqual(published["version"], 1)
        self.assertEqual([node["id"] for node in published["nodes"]], ["inp", "out"])
        self.assertEqual(len(self.client.get("/workflows/wf_p1", headers=OWNER).json()["nodes"]), 3)

    # TC-XP8-04
    def test_publish_refuses_unrunnable_graph(self) -> None:
        empty = self.client.post("/projects/p1/publish", headers=OWNER)
        self.assertEqual(empty.status_code, 422)
        self.assertIn("no saved graph", empty.json()["detail"])
        self.save_graph({"nodes": [{"id": "inp", "componentId": "Input", "params": {}}], "edges": []})
        no_output = self.client.post("/projects/p1/publish", headers=OWNER)
        self.assertEqual(no_output.status_code, 422)
        self.assertIn("Output", no_output.json()["detail"])
        self.assertEqual(
            self.client.post("/projects/p1/publish", headers={"Authorization": "Bearer tok-op"}).status_code, 403
        )
        self.assertEqual(self.client.post("/projects/nope/publish", headers=OWNER).status_code, 404)


class _EchoHandler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("content-length", 0))).decode("utf-8")
        reply = json.dumps({
            "path": self.path,
            "authorization": self.headers.get("authorization"),
            "contentType": self.headers.get("content-type"),
            "body": json.loads(body),
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)


class HttpSeamTests(_ApiCase):
    # TC-XP4-08: the API's real http seam sends headers and body, with a
    # project secret resolved into the header only.
    def test_api_caller_sends_headers_and_body_with_project_secret(self) -> None:
        server = HTTPServer(("127.0.0.1", 0), _EchoHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        secret = self.client.put(
            "/projects/p1/secrets", json={"name": "riskApiKey", "value": "sk-risk-123"}, headers=OWNER
        )
        self.assertEqual(secret.status_code, 200, secret.text)
        graph = {
            "nodes": [
                {"id": "inp", "componentId": "Input", "params": {}},
                {
                    "id": "risk",
                    "componentId": "ApiCaller",
                    "params": {
                        "method": "POST",
                        "url": f"http://127.0.0.1:{port}/score?site={{input.site|url}}",
                        "headers": '{"Authorization": "Bearer {config.riskApiKey}"}',
                        "body": '{"site": "{input.site}", "day": {input.day}}',
                        "responseType": "json",
                    },
                },
                {"id": "out", "componentId": "Output", "params": {}},
            ],
            "edges": [
                {"id": "e1", "source": "inp", "target": "risk"},
                {"id": "e2", "source": "risk", "target": "out"},
            ],
        }
        self.register("wf_risk", graph)
        run = self.run_and_wait("wf_risk", '{"site": "Gate 4", "day": 1}')
        self.assertEqual(run["status"], "succeeded", run)
        echoed = json.loads(run["output"])
        self.assertEqual(echoed["path"], "/score?site=Gate%204")
        self.assertEqual(echoed["authorization"], "Bearer sk-risk-123")
        self.assertEqual(echoed["contentType"], "application/json")
        self.assertEqual(echoed["body"], {"site": "Gate 4", "day": 1})
        history = self.client.get(f"/runs/{run['id']}/events/history", headers=OWNER).json()
        node_events = [event for event in history if event.get("nodeId") == "risk"]
        self.assertNotIn("sk-risk-123", json.dumps([event["payload"].get("metadata") for event in node_events]))


class LlmPromptTests(_ApiCase):
    def test_prompt_variables_reach_the_model(self) -> None:
        seen: list[tuple[str, str | None]] = []

        async def fake_chat(prompt, system_prompt, model_hint, temperature, **options):
            seen.append((prompt, system_prompt))
            return {"content": "ok", "provider": "test", "model": "m", "usage": {}}

        graph = {
            "nodes": [
                {"id": "inp", "componentId": "Input", "params": {}},
                {"id": "prm", "componentId": "PromptTemplate",
                 "params": {"system": "Persona run {run.id}", "template": "Q: {input.question}"}},
                {"id": "llm", "componentId": "LLM", "params": {}},
                {"id": "prov", "componentId": "LiteLLM", "parent": "llm", "params": {"model": "m"}},
                {"id": "out", "componentId": "Output", "params": {}},
            ],
            "edges": [
                {"id": "e1", "source": "inp", "target": "prm"},
                {"id": "e2", "source": "prm", "target": "llm"},
                {"id": "e3", "source": "llm", "target": "out"},
            ],
        }
        self.register("wf_llm", graph)
        with mock.patch.object(self.main, "run_litellm_chat", fake_chat):
            run = self.run_and_wait("wf_llm", '{"question": "Which corridor?"}')
        self.assertEqual(run["output"], "ok")
        self.assertEqual(seen[0], ("Q: Which corridor?", f"Persona run {run['id']}"))


class _ScriptedServer:
    """A local HTTP server answering every request with one status; records requests."""

    def __init__(self, status: int, body: dict | None = None) -> None:
        requests: list[dict] = []
        reply_status, reply_body = status, json.dumps(body or {"ok": status < 400}).encode("utf-8")

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def _answer(self) -> None:
                length = int(self.headers.get("content-length", 0) or 0)
                requests.append({
                    "method": self.command,
                    "path": self.path,
                    "contentType": self.headers.get("content-type"),
                    "body": self.rfile.read(length).decode("utf-8") if length else "",
                })
                self.send_response(reply_status)
                self.send_header("content-type", "application/json")
                self.send_header("x-request-id", "req-1")
                self.send_header("content-length", str(len(reply_body)))
                self.end_headers()
                self.wfile.write(reply_body)

            do_GET = do_POST = _answer

        self.requests = requests
        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.server.shutdown()


def api_graph(params: dict, *, retry: dict | None = None, timeout_s: float | None = None) -> dict:
    api = {"id": "api", "componentId": "ApiCaller", "params": params}
    if retry:
        api["retry"] = retry
    if timeout_s:
        api["timeoutS"] = timeout_s
    return {
        "nodes": [
            {"id": "inp", "componentId": "Input", "params": {}},
            api,
            {"id": "out", "componentId": "Output", "params": {}},
        ],
        "edges": [
            {"id": "e1", "source": "inp", "target": "api"},
            {"id": "e2", "source": "api", "target": "out"},
        ],
    }


class RetryPolicyTests(_ApiCase):
    """TC-XP15-03: the local path retries transient failures only."""

    def run_against(self, status: int) -> tuple[dict, list[dict]]:
        server = _ScriptedServer(status)
        self.addCleanup(server.close)
        self.register(
            f"wf_status_{status}",
            api_graph({"method": "GET", "url": f"{server.base}/v1"}, retry={"attempts": 3, "backoffMs": 10}),
        )
        return self.run_and_wait(f"wf_status_{status}", "x"), server.requests

    def test_404_is_not_retried_and_the_run_error_names_the_node(self) -> None:
        run, requests = self.run_against(404)
        self.assertEqual(len(requests), 1)
        self.assertEqual(run["status"], "failed")
        self.assertRegex(run["error"], r"^Node api \(ApiCaller\) failed: HTTP 404 Not Found from GET http://127\.0\.0\.1:\d+/v1$")

    def test_503_is_retried(self) -> None:
        run, requests = self.run_against(503)
        self.assertEqual(len(requests), 3)
        self.assertEqual(run["status"], "failed")
        self.assertIn("HTTP 503 Service Unavailable", run["error"])


class GenericApiCallerSeamTests(_ApiCase):
    """TC-XP16-09: query, form body, full responses and timeout through the API's real seam."""

    def test_query_and_form_body_reach_the_server(self) -> None:
        server = _ScriptedServer(200, {"access_token": "t-1"})
        self.addCleanup(server.close)
        self.client.put("/projects/p1/secrets", json={"name": "clientSecret", "value": "cs-9"}, headers=OWNER)
        graph = api_graph(
            {
                "method": "POST",
                "url": f"{server.base}/oauth/token",
                "query": '{"tenant": "{input.tenant}", "scopes": ["read", "write"]}',
                "headers": '{"Content-Type": "application/x-www-form-urlencoded"}',
                "body": '{"grant_type": "client_credentials", "client_secret": "{config.clientSecret}"}',
                "responseType": "json",
            },
            timeout_s=5,
        )
        self.register("wf_oauth", graph)
        run = self.run_and_wait("wf_oauth", '{"tenant": "acme co"}')
        self.assertEqual(run["status"], "succeeded", run)
        self.assertEqual(json.loads(run["output"]), {"access_token": "t-1"})
        request = server.requests[0]
        self.assertEqual(request["path"], "/oauth/token?tenant=acme%20co&scopes=read&scopes=write")
        self.assertEqual(request["contentType"], "application/x-www-form-urlencoded")
        self.assertEqual(request["body"], "grant_type=client_credentials&client_secret=cs-9")
        history = self.client.get(f"/runs/{run['id']}/events/history", headers=OWNER).json()
        self.assertNotIn("cs-9", json.dumps([event.get("payload") for event in history]))

    def test_full_response_does_not_fail_on_404(self) -> None:
        server = _ScriptedServer(404, {"error": "no such item"})
        self.addCleanup(server.close)
        self.register("wf_full", api_graph({"method": "GET", "url": f"{server.base}/items/9", "responseType": "full"}))
        run = self.run_and_wait("wf_full", "x")
        self.assertEqual(run["status"], "succeeded", run)
        value = json.loads(run["output"])
        self.assertEqual((value["status"], value["ok"], value["body"]), (404, False, {"error": "no such item"}))
        self.assertEqual(value["headers"]["x-request-id"], "req-1")


if __name__ == "__main__":
    unittest.main()
