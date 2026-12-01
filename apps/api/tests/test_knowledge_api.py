"""XP-6: knowledge base API, store and node (TC-XP6-04 .. TC-XP6-07)."""

from __future__ import annotations

import os
import unittest
import uuid

from fastapi.testclient import TestClient
from tests.test_auth import _FakeGateway, _make_app

OWNER = {"Authorization": "Bearer tok-owner"}
OPERATOR = {"Authorization": "Bearer tok-op"}
WORKER = {"x-internal-token": "tok-worker"}

INCIDENTS = (
    "# Q3 incidents\n\nQ3 2026 recorded 1,240 incidents on monitored corridors.\n\n"
    "Sheikh Zayed Road (E11) accounted for 31% of incidents during peak hours."
)
CONGESTION = "# Congestion index\n\nCongestion index: E11 72, E311 58, Al Khail Rd 64."


class _KnowledgeCase(unittest.TestCase):
    connected = False

    def setUp(self) -> None:
        self.main = _make_app()
        self.main.temporal_gateway = _FakeGateway(connected=self.connected)
        self._client_cm = TestClient(self.main.app)
        self.client = self._client_cm.__enter__()
        for project_id in ("p1", "p2"):
            self.client.post("/projects", json={"id": project_id, "name": project_id}, headers=OWNER)

    def tearDown(self) -> None:
        self._client_cm.__exit__(None, None, None)

    def upload(self, name: str, content: str, *, project: str = "p1", collection: str = "traffic", **extra):
        headers = extra.pop("headers", OWNER)
        return self.client.post(
            f"/projects/{project}/knowledge",
            json={"name": name, "collection": collection, "content": content, **extra},
            headers=headers,
        )


class KnowledgeApiTests(_KnowledgeCase):
    # TC-XP6-04
    def test_document_lifecycle(self) -> None:
        first = self.upload("incidents.md", INCIDENTS, contentType="text/markdown")
        self.assertEqual(first.status_code, 200, first.text)
        doc = first.json()
        self.assertTrue(doc["id"].startswith("kd_"))
        self.assertEqual(doc["collection"], "traffic")
        self.assertEqual(doc["contentType"], "text/markdown")
        self.assertEqual(doc["chunkCount"], 1)
        self.assertEqual(doc["sizeBytes"], len(INCIDENTS.encode("utf-8")))
        self.assertNotIn("content", doc)
        self.upload("congestion.md", CONGESTION)
        self.upload("other.txt", "unrelated incidents note", collection="other")

        everything = self.client.get("/projects/p1/knowledge", headers=OWNER).json()
        self.assertEqual([item["name"] for item in everything], ["other.txt", "congestion.md", "incidents.md"])
        traffic = self.client.get("/projects/p1/knowledge", params={"collection": "traffic"}, headers=OWNER).json()
        self.assertEqual({item["name"] for item in traffic}, {"incidents.md", "congestion.md"})

        search = self.client.post(
            "/projects/p1/knowledge/search",
            json={"query": "Which corridor had the most incidents?", "collection": "traffic", "topK": 1},
            headers=OPERATOR,
        )
        self.assertEqual(search.status_code, 200, search.text)
        results = search.json()
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["docName"], "incidents.md")
        self.assertIn("E11", results[0]["text"])

        deleted = self.client.delete(f"/projects/p1/knowledge/{doc['id']}", headers=OWNER)
        self.assertEqual(deleted.json(), {"deleted": True})
        self.assertEqual(self.client.delete(f"/projects/p1/knowledge/{doc['id']}", headers=OWNER).status_code, 404)
        self.assertEqual(self.client.delete(f"/projects/p2/knowledge/{doc['id']}", headers=OWNER).status_code, 404)
        remaining = self.client.get("/projects/p1/knowledge", params={"collection": "traffic"}, headers=OWNER).json()
        self.assertEqual([item["name"] for item in remaining], ["congestion.md"])

    # TC-XP6-05
    def test_rejects_large_and_binary(self) -> None:
        too_big = self.upload("big.txt", "x" * (2 * 1024 * 1024 + 1))
        self.assertEqual(too_big.status_code, 413)
        pdf = self.upload("report.pdf", "%PDF-1.7 ...", contentType="application/pdf")
        self.assertEqual(pdf.status_code, 415)
        self.assertIn("raw request body", pdf.json()["detail"])  # see test_knowledge_documents.py
        self.assertEqual(self.upload("notes.txt", "a\x00b").status_code, 415)
        self.assertEqual(self.upload("empty.md", "  \n\n ").status_code, 422)
        self.assertEqual(self.upload("bad.md", "text", collection="no spaces!").status_code, 422)
        self.assertEqual(self.upload("x.md", "text", project="missing").status_code, 404)
        self.assertEqual(self.upload("x.md", "text", headers=OPERATOR).status_code, 403)
        self.assertEqual(self.upload("data.json", '{"a": 1}', contentType="application/json").status_code, 200)

    def test_deleting_a_project_deletes_its_documents(self) -> None:
        self.upload("incidents.md", INCIDENTS)
        self.assertEqual(self.client.delete("/projects/p1", headers=OWNER).status_code, 200)
        self.assertEqual(self.client.get("/projects/p1/knowledge", headers=OWNER).json(), [])

    # TC-XP6-06
    def test_knowledge_node_in_local_run(self) -> None:
        self.upload("incidents.md", INCIDENTS)
        self.upload("congestion.md", CONGESTION)
        graph = {
            "nodes": [
                {"id": "inp", "componentId": "Input", "params": {}},
                {"id": "kb", "componentId": "KnowledgeBase", "params": {"collection": "traffic", "topK": 1}},
                {"id": "out", "componentId": "Output", "params": {}},
            ],
            "edges": [
                {"id": "e1", "source": "inp", "target": "kb"},
                {"id": "e2", "source": "kb", "target": "out"},
            ],
        }
        self.client.post("/workflows", json={"id": "wf_kb", "name": "kb", **graph, "metadata": {"projectId": "p1"}}, headers=OWNER)
        run = self.client.post(
            "/workflows/wf_kb/runs", params={"wait": 10}, json={"input": "congestion index E311"}, headers=OWNER
        ).json()
        self.assertEqual(run["status"], "succeeded", run)
        self.assertTrue(run["output"].startswith("[1] congestion.md (passage 1)"), run["output"])

        self.client.post("/workflows", json={"id": "wf_kb_orphan", "name": "kb", **graph}, headers=OWNER)
        orphan = self.client.post(
            "/workflows/wf_kb_orphan/runs", params={"wait": 10}, json={"input": "x"}, headers=OWNER
        ).json()
        self.assertEqual(orphan["status"], "failed")
        self.assertIn("belongs to a project", orphan["error"])


class InternalKnowledgeSearchTests(_KnowledgeCase):
    connected = True  # runs are handed to the (fake) worker, not executed locally

    # TC-XP6-07
    def test_internal_search_scoped_to_run(self) -> None:
        self.upload("incidents.md", INCIDENTS, project="p1")
        self.upload("p2-incidents.md", "p2 corridor incidents only", project="p2")
        graph = {"nodes": [{"id": "inp", "componentId": "Input", "params": {}}], "edges": []}
        self.client.post("/workflows", json={"id": "wf_p1", "name": "w", **graph, "metadata": {"projectId": "p1"}}, headers=OWNER)
        run = self.client.post("/workflows/wf_p1/runs", json={"input": "x"}, headers=OWNER).json()

        body = {"query": "corridor incidents", "collection": "traffic", "topK": 5}
        results = self.client.post(f"/internal/runs/{run['id']}/knowledge/search", json=body, headers=WORKER)
        self.assertEqual(results.status_code, 200, results.text)
        self.assertEqual({item["docName"] for item in results.json()}, {"incidents.md"})

        unauthorised = self.client.post(f"/internal/runs/{run['id']}/knowledge/search", json=body)
        self.assertEqual(unauthorised.status_code, 401)
        self.assertEqual(
            self.client.post("/internal/runs/run_missing/knowledge/search", json=body, headers=WORKER).status_code, 404
        )
        self.client.post("/workflows", json={"id": "wf_none", "name": "w", **graph}, headers=OWNER)
        orphan = self.client.post("/workflows/wf_none/runs", json={"input": "x"}, headers=OWNER).json()
        self.assertEqual(
            self.client.post(f"/internal/runs/{orphan['id']}/knowledge/search", json=body, headers=WORKER).status_code,
            409,
        )


class PostgresKnowledgeStoreTests(unittest.IsolatedAsyncioTestCase):
    """Runs against a real database when XFLOW_TEST_DATABASE_URL is set."""

    async def test_postgres_store_round_trip(self) -> None:
        database_url = os.environ.get("XFLOW_TEST_DATABASE_URL")
        if not database_url:
            self.skipTest("XFLOW_TEST_DATABASE_URL not set")
        import asyncpg

        from app.models import KnowledgeDocumentRecord, ProjectCreateRequest
        from app.persistence import SCHEMA_SQL
        from app.store import PostgresStore, utc_now

        pool = await asyncpg.create_pool(database_url, min_size=1, max_size=2)
        store = PostgresStore(pool, None)
        try:
            await pool.execute(SCHEMA_SQL)
            project_id = f"p_{uuid.uuid4().hex[:8]}"
            await store.create_project(ProjectCreateRequest(id=project_id, name="kb"))
            record = KnowledgeDocumentRecord(
                id=f"kd_{uuid.uuid4().hex[:12]}", projectId=project_id, collection="traffic", name="incidents.md",
                contentType="text/markdown", sizeBytes=10, chunkCount=2, createdAt=utc_now(),
            )
            await store.add_knowledge_document(record, INCIDENTS, ["chunk one", "chunk two"])
            listed = await store.list_knowledge_documents(project_id, "traffic")
            self.assertEqual([item.id for item in listed], [record.id])
            self.assertEqual(await store.list_knowledge_documents(project_id, "other"), [])
            chunks = await store.list_knowledge_chunks(project_id, "traffic")
            self.assertEqual([chunk["text"] for chunk in chunks], ["chunk one", "chunk two"])
            self.assertEqual(chunks[1]["chunkIndex"], 1)
            self.assertTrue(await store.delete_knowledge_document(project_id, record.id))
            self.assertFalse(await store.delete_knowledge_document(project_id, record.id))
            await store.add_knowledge_document(record, INCIDENTS, ["again"])
            await store.delete_project(project_id)
            self.assertEqual(await store.list_knowledge_documents(project_id), [])
        finally:
            await pool.close()


if __name__ == "__main__":
    unittest.main()
