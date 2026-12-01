"""Project files and the PowerPoint workflows through the real API, on the local engine path."""

from __future__ import annotations

import base64
import io
import json
import os
import unittest
import uuid
from pathlib import Path
from typing import Any
from unittest import mock

from fastapi.testclient import TestClient
from pptx import Presentation
from pptx.util import Inches
from tests.test_auth import _FakeGateway, _make_app

OWNER = {"Authorization": "Bearer tok-owner"}
WORKER = {"x-internal-token": "tok-worker"}
EXAMPLES = Path(__file__).resolve().parents[3] / "packages" / "workflow-spec" / "examples" / "personas"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


def template_bytes() -> bytes:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1))
    box.name = "Guest"
    box.text_frame.text = "Sergio Mattarella"
    table = slide.shapes.add_table(2, 2, Inches(1), Inches(3), Inches(4), Inches(1))
    table.name = "Programme"
    table.table.cell(0, 0).text = "Item"
    table.table.cell(0, 1).text = "Time"
    table.table.cell(1, 0).text = "Visit"
    table.table.cell(1, 1).text = "10:00"
    buffer = io.BytesIO()
    prs.save(buffer)
    return buffer.getvalue()


def load_example(name: str) -> dict[str, Any]:
    return json.loads((EXAMPLES / f"{name}.workflow.json").read_text(encoding="utf-8"))


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self.main = _make_app()
        self.main.temporal_gateway = _FakeGateway(connected=False)
        self._client_cm = TestClient(self.main.app)
        self.client = self._client_cm.__enter__()
        self.client.post("/projects", json={"id": "p1", "name": "Reports"}, headers=OWNER)

    def tearDown(self) -> None:
        self._client_cm.__exit__(None, None, None)

    def upload(self, content: bytes | None = None, name: str = "brief.pptx", kind: str = "template") -> dict[str, Any]:
        response = self.client.post(
            "/projects/p1/files",
            params={"name": name, "kind": kind},
            content=template_bytes() if content is None else content,
            headers={**OWNER, "Content-Type": PPTX},
        )
        assert response.status_code == 200, response.text
        return response.json()

    def run_graph(self, graph: dict[str, Any], run_input: str = "hello") -> dict[str, Any]:
        response = self.client.post(
            "/workflows",
            json={"id": "wf_test", "name": "t", **graph, "metadata": {"projectId": "p1"}},
            headers=OWNER,
        )
        assert response.status_code == 200, response.text
        response = self.client.post(
            "/workflows/wf_test/runs", params={"wait": 20}, json={"input": run_input}, headers=OWNER
        )
        assert response.status_code == 200, response.text
        return response.json()


class FileApiTests(_Case):
    def test_upload_list_download_delete(self) -> None:
        record = self.upload()
        self.assertTrue(record["id"].startswith("file_"))
        self.assertEqual(record["kind"], "template")
        self.assertEqual(record["url"], f"/projects/p1/files/{record['id']}/content")
        self.assertEqual(record["sizeBytes"], len(template_bytes()))

        listed = self.client.get("/projects/p1/files", headers=OWNER).json()
        self.assertEqual([item["id"] for item in listed], [record["id"]])
        self.assertEqual(self.client.get("/projects/p1/files", params={"kind": "output"}, headers=OWNER).json(), [])

        download = self.client.get(record["url"], headers=OWNER)
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download.content, template_bytes())
        self.assertEqual(download.headers["content-type"], PPTX)
        self.assertIn("brief.pptx", download.headers["content-disposition"])

        self.assertTrue(self.client.delete(f"/projects/p1/files/{record['id']}", headers=OWNER).json()["deleted"])
        self.assertEqual(self.client.get(record["url"], headers=OWNER).status_code, 404)

    def test_a_file_from_another_project_is_not_visible(self) -> None:
        record = self.upload()
        self.client.post("/projects", json={"id": "p2", "name": "Other"}, headers=OWNER)
        response = self.client.get(f"/projects/p2/files/{record['id']}/content", headers=OWNER)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.delete(f"/projects/p2/files/{record['id']}", headers=OWNER).status_code, 404)

    def test_a_non_ascii_name_downloads(self) -> None:
        record = self.upload(name="قالب.pptx")
        self.assertEqual(record["name"], "قالب.pptx")
        self.assertEqual(self.client.get(record["url"], headers=OWNER).status_code, 200)

    def test_path_characters_in_a_name_are_removed(self) -> None:
        record = self.upload(name="../../secret\\a.pptx")
        self.assertNotIn("/", record["name"])
        self.assertNotIn("\\", record["name"])

    def test_empty_upload_is_refused(self) -> None:
        response = self.client.post(
            "/projects/p1/files", params={"name": "x.pptx"}, content=b"", headers=OWNER
        )
        self.assertEqual(response.status_code, 422)

    def test_oversized_upload_is_refused(self) -> None:
        with mock.patch.object(self.main, "FILE_MAX_BYTES", 10):
            response = self.client.post(
                "/projects/p1/files", params={"name": "x.pptx"}, content=b"x" * 11, headers=OWNER
            )
        self.assertEqual(response.status_code, 413)

    def test_unknown_project_is_404(self) -> None:
        response = self.client.post("/projects/nope/files", params={"name": "x"}, content=b"x", headers=OWNER)
        self.assertEqual(response.status_code, 404)

    def test_a_viewer_cannot_upload_or_delete(self) -> None:
        record = self.upload()
        viewer = {"Authorization": "Bearer tok-viewer"}
        response = self.client.post("/projects/p1/files", params={"name": "x"}, content=b"x", headers=viewer)
        self.assertIn(response.status_code, (401, 403))
        self.assertIn(self.client.delete(f"/projects/p1/files/{record['id']}", headers=viewer).status_code, (401, 403))


class InternalFileTests(_Case):
    def finished_run(self) -> str:
        graph = {
            "nodes": [{"id": "i", "componentId": "Input", "params": {}}, {"id": "o", "componentId": "Output", "params": {}}],
            "edges": [{"id": "e", "source": "i", "target": "o", "kind": "data"}],
        }
        return self.run_graph(graph)["id"]

    def test_worker_reads_and_stores_files_within_the_runs_project(self) -> None:
        run_id = self.finished_run()
        record = self.upload()
        response = self.client.get(f"/internal/runs/{run_id}/files/{record['id']}", headers=WORKER)
        self.assertEqual(response.content, template_bytes())

        response = self.client.post(
            f"/internal/runs/{run_id}/files",
            params={"name": "out.pptx"},
            content=b"deck",
            headers={**WORKER, "Content-Type": PPTX},
        )
        self.assertEqual(response.status_code, 200)
        stored = response.json()
        self.assertEqual(stored["kind"], "output")
        self.assertEqual(stored["runId"], run_id)
        self.assertEqual(self.client.get(stored["url"], headers=OWNER).content, b"deck")

    def test_internal_routes_need_the_token(self) -> None:
        run_id = self.finished_run()
        self.assertEqual(self.client.get(f"/internal/runs/{run_id}/files/x").status_code, 401)
        self.assertEqual(
            self.client.post(f"/internal/runs/{run_id}/files", params={"name": "x"}, content=b"x").status_code,
            401,
        )

    def test_unknown_file_is_404_for_the_worker(self) -> None:
        run_id = self.finished_run()
        self.assertEqual(self.client.get(f"/internal/runs/{run_id}/files/nope", headers=WORKER).status_code, 404)


def stub_chat(responses: list[str], calls: list[dict[str, Any]]):
    async def chat(prompt: str, system: str | None, model: str | None, temperature: float, **options: Any):
        calls.append({"prompt": prompt, "system": system, **options})
        return {"content": responses.pop(0), "provider": "stub", "model": "stub", "usage": {}}

    return chat


class TemplateFillWorkflowTests(_Case):
    """The reference workflow end to end: real template, real fill, a stub model."""

    def run_example(self, file_id: str, llm_output: dict[str, Any], run_input: str = "notes") -> tuple[dict, list]:
        example = load_example("ppt-template-fill")
        for node in example["nodes"]:
            if node["id"] == "tpl":
                node["params"]["templateId"] = file_id
        calls: list[dict[str, Any]] = []
        chat = stub_chat([json.dumps(llm_output)], calls)
        graph = {"nodes": example["nodes"], "edges": example["edges"]}
        with mock.patch.object(self.main, "run_litellm_chat", chat):
            return self.run_graph(graph, run_input), calls

    def test_the_llm_sees_the_fields_and_is_held_to_their_schema(self) -> None:
        record = self.upload()
        output = {"slide1.Guest": "Emmanuel Macron", "slide1.Programme": [["Dinner", "20:00"], ["Talks", "22:00"]]}
        run, calls = self.run_example(record["id"], output, "Macron arrives at 8pm")
        self.assertEqual(run["status"], "succeeded", run.get("error"))
        prompt = calls[0]["prompt"]
        self.assertIn('"Sergio Mattarella"', prompt)
        self.assertIn("slide1.Guest", prompt)
        self.assertIn("Macron arrives at 8pm", prompt)
        schema = calls[0]["response_format"]["json_schema"]
        self.assertTrue(schema["strict"])
        self.assertEqual(set(schema["schema"]["required"]), {"slide1.Guest", "slide1.Programme"})
        self.assertIn("never add facts", calls[0]["system"])

    def test_the_deck_is_filled_and_downloadable(self) -> None:
        record = self.upload()
        output = {"slide1.Guest": "Emmanuel Macron", "slide1.Programme": [["Dinner", "20:00"], ["Talks", "22:00"]]}
        run, _ = self.run_example(record["id"], output)
        result = json.loads(run["output"])
        self.assertEqual(run["metadata"]["outputFormat"], "json")
        self.assertNotIn("base64", result)
        self.assertEqual(result["filled"], ["slide1.Guest", "slide1.Programme"])
        self.assertTrue(result["fileName"].endswith(".pptx"))

        download = self.client.get(result["url"], headers=OWNER)
        self.assertEqual(download.status_code, 200)
        prs = Presentation(io.BytesIO(download.content))
        guest = next(shape for shape in prs.slides[0].shapes if shape.name == "Guest")
        self.assertEqual(guest.text_frame.text, "Emmanuel Macron")
        table = next(shape for shape in prs.slides[0].shapes if shape.name == "Programme").table
        self.assertEqual([[c.text for c in row.cells] for row in table.rows][1:], output["slide1.Programme"])

        outputs = self.client.get("/projects/p1/files", params={"kind": "output"}, headers=OWNER).json()
        self.assertEqual([item["runId"] for item in outputs], [run["id"]])

    def test_an_unselected_template_says_so(self) -> None:
        run, _ = self.run_example("", {})
        self.assertEqual(run["status"], "failed")
        self.assertIn("no template selected", run["error"])

    def test_output_keys_matching_nothing_fail_the_run(self) -> None:
        record = self.upload()
        # A schema-valid response would not do this; a loose LLM node or JSON Transform could.
        example = load_example("ppt-template-fill")
        for node in example["nodes"]:
            if node["id"] == "tpl":
                node["params"]["templateId"] = record["id"]
            if node["id"] == "prm":
                node["params"]["outputSchema"] = ""
        calls: list[dict[str, Any]] = []
        chat = stub_chat([json.dumps({"something_else": "x"})], calls)
        with mock.patch.object(self.main, "run_litellm_chat", chat):
            run = self.run_graph({"nodes": example["nodes"], "edges": example["edges"]})
        self.assertEqual(run["status"], "failed")
        self.assertIn("nothing was filled", run["error"])


class ReportWorkflowTests(_Case):
    def test_generate_workflow_builds_a_real_deck(self) -> None:
        example = load_example("ppt-report")
        llm_output = {
            "title": "Q3 review",
            "subtitle": "Traffic",
            "slides": [
                {"title": "Incidents", "bullets": ["Down 10%"], "notes": ""},
                {"title": "Next", "bullets": ["Hire"], "notes": "Say more"},
            ],
        }
        calls: list[dict[str, Any]] = []
        with mock.patch.object(self.main, "run_litellm_chat", stub_chat([json.dumps(llm_output)], calls)):
            run = self.run_graph({"nodes": example["nodes"], "edges": example["edges"]}, "notes")
        self.assertEqual(run["status"], "succeeded", run.get("error"))
        self.assertTrue(calls[0]["response_format"]["json_schema"]["strict"])
        result = json.loads(run["output"])
        prs = Presentation(io.BytesIO(self.client.get(result["url"], headers=OWNER).content))
        titles = [slide.shapes.title.text for slide in prs.slides]
        self.assertEqual(titles, ["Q3 review", "Contents", "Incidents", "Next"])


class ResearchWorkflowTests(_Case):
    """Web Search, Knowledge Base and a template together, as a briefing workflow does."""

    def run_example(self, http: Any, run_input: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        record = self.upload()
        self.client.post(
            "/projects/p1/knowledge",
            json={"name": "notes.md", "collection": "briefings", "content": "Mattarella served as defence minister."},
            headers=OWNER,
        )
        self.client.patch("/projects/p1", json={"configs": {"searxngBaseUrl": "http://searxng:8080"}}, headers=OWNER)
        example = load_example("ppt-briefing-research")
        for node in example["nodes"]:
            if node["id"] == "tpl":
                node["params"]["templateId"] = record["id"]
            if node["id"] == "ppt":
                node["params"]["images"] = ""
        calls: list[dict[str, Any]] = []
        chat = stub_chat([json.dumps({"slide1.Guest": "Sergio Mattarella", "slide1.Programme": []})], calls)
        with mock.patch.object(self.main, "run_litellm_chat", chat), mock.patch.object(self.main, "_http_request", http):
            run = self.run_graph({"nodes": example["nodes"], "edges": example["edges"]}, run_input)
        return run, calls

    def test_the_prompt_gets_the_notes_the_passages_and_the_results(self) -> None:
        urls: list[str] = []

        async def http(method: str, url: str, **options: Any) -> str:
            urls.append(url)
            return json.dumps({"results": [{"title": "Profile", "url": "https://x.test/a", "content": "Born in Palermo."}]})

        run_input = json.dumps({"subject": "Sergio Mattarella", "notes": "Arrives 28/01 at 8pm"})
        run, calls = self.run_example(http, run_input)
        self.assertEqual(run["status"], "succeeded", run.get("error"))
        self.assertIn("q=Sergio+Mattarella+biography", urls[0])
        prompt = calls[0]["prompt"]
        self.assertIn("Arrives 28/01 at 8pm", prompt)
        self.assertIn("Born in Palermo.", prompt)
        self.assertIn("https://x.test/a", prompt)
        self.assertIn("defence minister", prompt)
        self.assertIn('"Sergio Mattarella"', prompt, "the template's sample")

    def test_a_search_outage_does_not_stop_the_briefing(self) -> None:
        async def http(method: str, url: str, **options: Any) -> str:
            raise ConnectionError("instance down")

        run, calls = self.run_example(http, "Sergio Mattarella")
        self.assertEqual(run["status"], "succeeded", run.get("error"))
        self.assertIn("defence minister", calls[0]["prompt"])


class InlineTemplateTests(_Case):
    def graph(self, **template_params: Any) -> dict[str, Any]:
        return {
            "nodes": [
                {"id": "i", "componentId": "Input", "params": {}},
                {"id": "t", "componentId": "PowerPointTemplate", "params": {"name": "brief", **template_params}},
                {"id": "n", "componentId": "PowerPointTemplateInspect", "params": {"templateSource": "upstream"}},
                {"id": "o", "componentId": "Output", "params": {}},
            ],
            "edges": [
                {"id": "e1", "source": "i", "target": "t", "kind": "data"},
                {"id": "e2", "source": "t", "target": "n", "kind": "data"},
                {"id": "e3", "source": "n", "target": "o", "kind": "data"},
            ],
        }

    def test_an_inline_template_becomes_a_project_file_once(self) -> None:
        encoded = base64.b64encode(template_bytes()).decode()
        graph = self.graph(templateSource="base64", templateBase64=encoded)
        run = self.run_graph(graph)
        self.assertEqual(run["status"], "succeeded", run.get("error"))
        self.assertEqual(json.loads(run["output"])["slideCount"], 1)
        files = self.client.get("/projects/p1/files", params={"kind": "template"}, headers=OWNER).json()
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0]["name"], "brief.pptx")

        response = self.client.post("/workflows/wf_test/runs", params={"wait": 20}, json={"input": "x"}, headers=OWNER)
        self.assertEqual(response.json()["status"], "succeeded")
        files = self.client.get("/projects/p1/files", params={"kind": "template"}, headers=OWNER).json()
        self.assertEqual(len(files), 1, "the same bytes are stored once")

    def test_the_workflow_sent_to_temporal_carries_no_bytes(self) -> None:
        """A 3.4 MB template inline used to exceed Temporal's limit and silently run locally."""
        started: list[Any] = []

        class Recording(_FakeGateway):
            async def start_workflow(self, **kwargs: Any) -> Any:
                started.append(kwargs)
                return await super().start_workflow(**kwargs)

        self.main.temporal_gateway = Recording(connected=True)
        encoded = base64.b64encode(template_bytes()).decode()
        graph = self.graph(templateSource="base64", templateBase64=encoded)
        self.client.post("/workflows", json={"id": "wf_t", "name": "t", **graph, "metadata": {"projectId": "p1"}}, headers=OWNER)
        self.client.post("/workflows/wf_t/runs", json={"input": "x"}, headers=OWNER)
        self.assertNotIn(encoded, json.dumps(started[0]["args"][0]))
        node = next(item for item in started[0]["args"][0]["nodes"] if item["id"] == "t")
        self.assertEqual(node["params"]["templateSource"], "project")
        self.assertTrue(node["params"]["templateId"].startswith("file_"))

    def test_bytes_on_a_node_that_ignores_them_are_dropped(self) -> None:
        """The reported graph: the file sat on Inspect, whose source was upstream."""
        started: list[Any] = []

        class Recording(_FakeGateway):
            async def start_workflow(self, **kwargs: Any) -> Any:
                started.append(kwargs)
                return await super().start_workflow(**kwargs)

        self.main.temporal_gateway = Recording(connected=True)
        graph = self.graph(templateSource="project", templateId="file_x")
        graph["nodes"][2]["params"]["templateBase64"] = "A" * 5000
        self.client.post("/workflows", json={"id": "wf_t", "name": "t", **graph, "metadata": {"projectId": "p1"}}, headers=OWNER)
        self.client.post("/workflows/wf_t/runs", json={"input": "x"}, headers=OWNER)
        node = next(item for item in started[0]["args"][0]["nodes"] if item["id"] == "n")
        self.assertNotIn("templateBase64", node["params"])
        self.assertEqual(self.client.get("/projects/p1/files", headers=OWNER).json(), [])


class PostgresFileStoreTests(unittest.IsolatedAsyncioTestCase):
    """Runs against a real database when XFLOW_TEST_DATABASE_URL is set."""

    async def test_postgres_store_round_trip(self) -> None:
        database_url = os.environ.get("XFLOW_TEST_DATABASE_URL")
        if not database_url:
            self.skipTest("XFLOW_TEST_DATABASE_URL not set")
        import asyncpg

        from app.models import ProjectCreateRequest, ProjectFileRecord
        from app.persistence import SCHEMA_SQL
        from app.store import PostgresStore, utc_now

        pool = await asyncpg.create_pool(database_url, min_size=1, max_size=2)
        store = PostgresStore(pool, None)
        try:
            await pool.execute(SCHEMA_SQL)
            project_id = f"p_{uuid.uuid4().hex[:8]}"
            await store.create_project(ProjectCreateRequest(id=project_id, name="files"))
            record = ProjectFileRecord(
                id=f"file_{uuid.uuid4().hex[:16]}", projectId=project_id, kind="template", name="قالب.pptx",
                contentType=PPTX, sizeBytes=4, sha256="abc", createdAt=utc_now(),
            )
            await store.add_project_file(record, b"\x00\x01\xff\xfe")

            self.assertEqual(await store.get_project_file_content(project_id, record.id), b"\x00\x01\xff\xfe")
            self.assertIsNone(await store.get_project_file_content("another-project", record.id))
            fetched = await store.get_project_file(project_id, record.id)
            self.assertEqual(fetched.name, "قالب.pptx")
            self.assertEqual(fetched.url, f"/projects/{project_id}/files/{record.id}/content")
            self.assertEqual([item.id for item in await store.list_project_files(project_id, "template")], [record.id])
            self.assertEqual(await store.list_project_files(project_id, "output"), [])

            self.assertTrue(await store.delete_project_file(project_id, record.id))
            self.assertFalse(await store.delete_project_file(project_id, record.id))
            await store.add_project_file(record, b"again")
            await store.delete_project(project_id)
            self.assertEqual(await store.list_project_files(project_id), [], "files go with their project")
        finally:
            await pool.close()


# Schemas that deliberately go beyond what strict mode can express. The engine
# sends them with strict false (no HTTP 400) and still validates the reply
# against the full schema, with repair.
NON_STRICT_BY_DESIGN = {
    # Cross-field if/then rules (statusKey follows the status, bucket follows
    # the category), and a status the model may leave "" so the run stops
    # rather than guess: strict decoding would force one of the enum values.
    ("vip-participants-report.workflow.json", "prm"),
}


class ExampleDocumentTests(unittest.TestCase):
    def test_every_llm_schema_in_the_examples_is_strict_compatible(self) -> None:
        """A schema strict mode rejects is an HTTP 400 from OpenAI and Azure."""
        from xflows_engine.executors.llm import _is_strict_compatible, _response_format

        seen = set()
        for path in EXAMPLES.glob("*.workflow.json"):
            document = json.loads(path.read_text(encoding="utf-8"))
            for node in document["nodes"]:
                schema = node["params"].get("outputSchema")
                if schema and not str(schema).startswith("{nodes."):
                    key = (path.name, node["id"])
                    parsed = json.loads(schema)
                    if key in NON_STRICT_BY_DESIGN:
                        seen.add(key)
                        self.assertFalse(_is_strict_compatible(parsed), f"{key} is strict now; drop it from the list")
                        self.assertFalse(_response_format(parsed)["json_schema"]["strict"], key)
                    else:
                        self.assertTrue(_is_strict_compatible(parsed), f"{path.name} node {node['id']}")
        self.assertEqual(seen, NON_STRICT_BY_DESIGN, "a listed node no longer exists")


if __name__ == "__main__":
    unittest.main()
