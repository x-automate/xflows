"""XP-6: knowledge base chunking, ranking and node (TC-XP6-01 .. TC-XP6-03)."""

from __future__ import annotations

import unittest

from xflows_engine import create_default_registry
from xflows_engine.context import NodeExecutionContext
from xflows_engine.executors.retrieval import KnowledgeBaseExecutor
from xflows_engine.knowledge import chunk_text, format_passages, rank_chunks, tokenize

INCIDENTS = (
    "# Q3 incidents\n\n"
    "Q3 2026 recorded 1,240 incidents on monitored corridors.\n\n"
    "Sheikh Zayed Road (E11) accounted for 31% of incidents during peak hours."
)
CONGESTION = "# Congestion index\n\nCongestion index: E11 72, E311 58, Al Khail Rd 64."
ARABIC = "مؤشر الازدحام على شارع الشيخ زايد مرتفع في ساعات الذروة"


def chunks() -> list[dict]:
    out = []
    for doc_id, name, text in (("kd_1", "incidents.md", INCIDENTS), ("kd_2", "congestion.md", CONGESTION), ("kd_3", "ar.md", ARABIC)):
        for index, chunk in enumerate(chunk_text(text, max_chars=90)):
            out.append({"docId": doc_id, "docName": name, "chunkIndex": index, "text": chunk})
    return out


def context(search=None) -> NodeExecutionContext:
    async def llm_chat(*args, **kwargs):
        return {"content": ""}

    async def http(method: str, url: str) -> str:
        return ""

    return NodeExecutionContext(
        run_id="run_1", trace_id=None, user_input="", llm_chat=llm_chat, http_request=http,
        runtime_config={}, knowledge_search=search,
    )


class ChunkingTests(unittest.TestCase):
    # TC-XP6-01
    def test_chunking(self) -> None:
        text = "Para one.\n\nPara two.\r\n\r\nPara three."
        self.assertEqual(chunk_text(text), ["Para one.\n\nPara two.\n\nPara three."])
        self.assertEqual(chunk_text(text, max_chars=20), ["Para one.\n\nPara two.", "Para three."])
        long_paragraph = " ".join(f"Sentence number {i} is here." for i in range(40))
        pieces = chunk_text(long_paragraph, max_chars=120)
        self.assertGreater(len(pieces), 5)
        self.assertTrue(all(len(piece) <= 120 for piece in pieces))
        self.assertEqual(" ".join(pieces), long_paragraph)
        self.assertEqual(chunk_text("   \n\n  "), [])


    def test_headings_stay_with_their_text(self) -> None:
        doc = (
            "# Handbook\n\nIntro paragraph.\n\n## 1. Planning\n\n" + "Plan the route carefully. " * 12
            + "\n\n## 2. Venue advance\n\nThe advance team arrives 3 hours early.\n\n"
            + "The checklist covers exits. " * 24
        )
        passages = chunk_text(doc, max_chars=400)
        for passage in passages:
            self.assertFalse(passage.splitlines()[-1].startswith("#"), passage)  # never ends on a heading
        venue = next(p for p in passages if "advance team" in p)
        self.assertTrue(venue.startswith("## 2. Venue advance"), venue)
        continued = next(p for p in passages if "checklist covers" in p and "advance team" not in p)
        self.assertTrue(continued.startswith("## 2. Venue advance\n\n"), continued)  # section context


class RankingTests(unittest.TestCase):
    # TC-XP6-02
    def test_bm25_ranking(self) -> None:
        self.assertEqual(tokenize("The incidents on Corridors"), ["incident", "corridor"])
        top = rank_chunks(chunks(), "Which corridor had the most incidents in Q3?", top_k=2)
        self.assertEqual(top[0]["docName"], "incidents.md")
        self.assertIn("1,240 incidents", top[0]["text"])
        self.assertGreater(top[0]["score"], 0)
        congestion = rank_chunks(chunks(), "congestion index for E311", top_k=1)
        self.assertEqual(congestion[0]["docName"], "congestion.md")
        arabic = rank_chunks(chunks(), "الازدحام زايد", top_k=1)
        self.assertEqual(arabic[0]["docName"], "ar.md")
        self.assertEqual(rank_chunks(chunks(), "the and of"), [])
        # Arabic: definite article, alef forms and diacritics do not block a match.
        self.assertEqual(tokenize("الإجهاد الحراري"), tokenize("إجهاد حراري"))
        self.assertEqual(tokenize("تُقلَّص مدة التوقف"), tokenize("تقلص مده توقف"))
        self.assertEqual(tokenize("في المركبات"), ["مركبات"])
        self.assertEqual(rank_chunks([], "incidents"), [])
        self.assertEqual(rank_chunks(chunks(), "incidents", min_score=99), [])


class KnowledgeBaseExecutorTests(unittest.IsolatedAsyncioTestCase):
    # TC-XP6-03
    async def test_executor_formats_cited_passages(self) -> None:
        requests = []

        async def search(request: dict) -> list[dict]:
            requests.append(request)
            return rank_chunks(chunks(), request["query"], top_k=request["topK"])

        node = {"id": "kb", "componentId": "KnowledgeBase",
                "params": {"collection": "traffic", "query": "{input.question}", "topK": 2}}
        result = await KnowledgeBaseExecutor().execute(
            node, {"value": '{"question": "corridor incidents Q3"}'}, context(search)
        )
        self.assertEqual(requests, [{"collection": "traffic", "query": "corridor incidents Q3", "topK": 2, "minScore": 0.0}])
        self.assertTrue(result.value.startswith("[1] incidents.md (passage "))
        self.assertEqual(result.metadata["knowledge"]["results"][0]["docName"], "incidents.md")
        self.assertNotIn("text", result.metadata["knowledge"]["results"][0])
        self.assertEqual(format_passages([]), "")

    async def test_executor_on_empty_and_missing_seam(self) -> None:
        async def nothing(request: dict) -> list[dict]:
            return []

        node = {"id": "kb", "componentId": "KnowledgeBase", "params": {"onEmpty": "fail"}}
        with self.assertRaisesRegex(ValueError, "no passages in collection 'default'"):
            await KnowledgeBaseExecutor().execute(node, {"value": "anything"}, context(nothing))
        passing = await KnowledgeBaseExecutor().execute(
            {"id": "kb", "componentId": "KnowledgeBase", "params": {}}, {"value": "anything"}, context(nothing)
        )
        self.assertEqual(passing.value, "")
        with self.assertRaisesRegex(RuntimeError, "knowledge_search seam"):
            await create_default_registry().dispatch(node=node, input_payload={"value": "q"}, context=context())


class KnowledgeSearchOutputTests(unittest.IsolatedAsyncioTestCase):
    """XP-17: structured search results and caller-controlled topK."""

    async def test_json_output_and_templated_top_k(self) -> None:
        requests = []

        async def search(request: dict) -> list[dict]:
            requests.append(request)
            return rank_chunks(chunks(), request["query"], top_k=request["topK"])

        node = {"id": "kb", "componentId": "KnowledgeBase", "params": {
            "collection": "{input.collection}", "query": "{input.query}", "topK": "{input.topK}", "output": "json"}}
        result = await KnowledgeBaseExecutor().execute(
            node, {"value": '{"query": "corridor incidents", "collection": "traffic", "topK": 2}'}, context(search)
        )
        self.assertEqual(requests[0]["topK"], 2)
        value = result.value
        self.assertEqual((value["query"], value["collection"], value["count"]), ("corridor incidents", "traffic", 2))
        first = value["results"][0]
        self.assertEqual(set(first), {"docId", "docName", "chunkIndex", "passage", "score", "text"})
        self.assertEqual(first["passage"], first["chunkIndex"] + 1)
        self.assertIn("incidents", first["text"])

    async def test_top_k_is_clamped_and_validated(self) -> None:
        seen = []

        async def search(request: dict) -> list[dict]:
            seen.append(request["topK"])
            return []

        for raw, expected in (("50", 20), ("0", 1), ("", 4), (7, 7), ("{input.missing}", 4)):
            node = {"id": "kb", "componentId": "KnowledgeBase", "params": {"topK": raw}}
            await KnowledgeBaseExecutor().execute(node, {"value": "q"}, context(search))
        self.assertEqual(seen, [20, 1, 4, 7, 4])
        with self.assertRaisesRegex(ValueError, "topK must be a number, got 'many'"):
            await KnowledgeBaseExecutor().execute(
                {"id": "kb", "componentId": "KnowledgeBase", "params": {"topK": "many"}}, {"value": "q"}, context(search)
            )

    async def test_json_output_with_no_matches(self) -> None:
        async def nothing(request: dict) -> list[dict]:
            return []

        node = {"id": "kb", "componentId": "KnowledgeBase", "params": {"output": "json"}}
        result = await KnowledgeBaseExecutor().execute(node, {"value": "anything"}, context(nothing))
        self.assertEqual(result.value, {"query": "anything", "collection": "default", "count": 0, "results": []})


if __name__ == "__main__":
    unittest.main()
