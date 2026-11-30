"""Tests for DatabaseQuery, VectorSearch and PowerPointReport nodes."""

from __future__ import annotations

import json
import unittest

from xflows_engine import create_default_registry
from xflows_engine.context import NodeExecutionContext
from xflows_engine.executors.database import DatabaseQueryExecutor
from xflows_engine.executors.document import (
    PowerPointReportExecutor,
    PowerPointTemplateExecutor,
    PowerPointTemplateInspectExecutor,
)
from xflows_engine.executors.vector import VectorSearchExecutor


def make_context(database_query=None, vector_search=None, generate_presentation=None, inspect_presentation=None, runtime_config=None):
    async def llm_chat(*args, **kwargs):
        return {"content": ""}

    async def http(method, url, *a, **k):
        return ""

    return NodeExecutionContext(
        run_id="run_1", trace_id=None, user_input="hello", llm_chat=llm_chat,
        http_request=http, runtime_config=runtime_config or {},
        database_query=database_query, vector_search=vector_search,
        generate_presentation=generate_presentation,
        inspect_presentation=inspect_presentation,
    )


class DatabaseQueryTests(unittest.IsolatedAsyncioTestCase):
    async def test_query_dispatches_and_returns_rows(self):
        calls = []

        async def dq(req):
            calls.append(req)
            return {"columns": ["id", "name"], "rows": [[1, "a"]], "rowCount": 1, "truncated": False}

        node = {"id": "q1", "componentId": "DatabaseQuery",
                "params": {"operation": "query", "sql": "SELECT * FROM t", "readOnly": True}}
        ctx = make_context(database_query=dq)
        res = await DatabaseQueryExecutor().execute(node, {"value": "x"}, ctx)
        self.assertEqual(calls[0]["operation"], "query")
        self.assertEqual(calls[0]["sql"], "SELECT * FROM t")
        self.assertEqual(res.value["rowCount"], 1)
        self.assertEqual(res.metadata["databaseQuery"]["operation"], "query")

    async def test_readonly_rejects_write(self):
        async def dq(req):
            return {}

        node = {"id": "q2", "componentId": "DatabaseQuery",
                "params": {"operation": "query", "sql": "DELETE FROM t", "readOnly": True}}
        ctx = make_context(database_query=dq)
        with self.assertRaisesRegex(ValueError, "readOnly=true"):
            await DatabaseQueryExecutor().execute(node, {"value": "x"}, ctx)

    async def test_missing_seam_raises(self):
        node = {"id": "q3", "componentId": "DatabaseQuery", "params": {"operation": "query", "sql": "SELECT 1"}}
        ctx = make_context()
        with self.assertRaisesRegex(RuntimeError, "database_query seam"):
            await DatabaseQueryExecutor().execute(node, {"value": "x"}, ctx)

    async def test_schema_operation(self):
        async def dq(req):
            return {"tables": [{"name": "t", "tableType": "relational", "columns": [{"name": "id", "type": "int"}]}]}

        node = {"id": "q4", "componentId": "DatabaseQuery", "params": {"operation": "schema"}}
        ctx = make_context(database_query=dq)
        res = await DatabaseQueryExecutor().execute(node, {"value": "x"}, ctx)
        self.assertEqual(res.value["tables"][0]["name"], "t")

    async def test_parameters_are_bound_not_spliced(self):
        calls = []

        async def dq(req):
            calls.append(req)
            return {"columns": [], "rows": [], "rowCount": 0, "truncated": False}

        hostile = "x'; DROP TABLE t; --"
        node = {"id": "q", "componentId": "DatabaseQuery", "params": {
            "sql": "SELECT * FROM t WHERE name = $1 AND n < $2",
            "parameters": '["{input.name}", {input.limit}]',
        }}
        await DatabaseQueryExecutor().execute(
            node, {"value": {"name": hostile, "limit": 5}}, make_context(database_query=dq)
        )
        self.assertEqual(calls[0]["sql"], "SELECT * FROM t WHERE name = $1 AND n < $2")
        self.assertEqual(calls[0]["parameters"], [hostile, 5])

    async def test_parameters_must_be_an_array(self):
        async def dq(req):
            return {}

        node = {"id": "q", "params": {"sql": "SELECT $1", "parameters": '{"a": 1}'}}
        with self.assertRaisesRegex(ValueError, "must be a JSON array"):
            await DatabaseQueryExecutor().execute(node, {"value": ""}, make_context(database_query=dq))

    async def test_read_only_check_sees_through_comments_and_parentheses(self):
        calls = []

        async def dq(req):
            calls.append(req)
            return {"columns": [], "rows": []}

        ctx = make_context(database_query=dq)
        for sql in ("-- a comment\nSELECT 1", "/* c */ (SELECT 1)", "WITH x AS (SELECT 1) SELECT * FROM x"):
            await DatabaseQueryExecutor().execute({"id": "q", "params": {"sql": sql}}, {"value": ""}, ctx)
        self.assertEqual(len(calls), 3)
        for sql in ("-- SELECT\nDELETE FROM t", "/* SELECT */ DROP TABLE t", "UPDATE t SET a = 1"):
            with self.assertRaisesRegex(ValueError, "readOnly=true"):
                await DatabaseQueryExecutor().execute({"id": "q", "params": {"sql": sql}}, {"value": ""}, ctx)

    async def test_read_only_false_as_text_is_honoured(self):
        calls = []

        async def dq(req):
            calls.append(req)
            return {"columns": [], "rows": []}

        node = {"id": "q", "params": {"sql": "INSERT INTO t VALUES (1)", "readOnly": "false"}}
        await DatabaseQueryExecutor().execute(node, {"value": ""}, make_context(database_query=dq))
        self.assertIs(calls[0]["readOnly"], False)

    async def test_result_formats(self):
        async def dq(req):
            return {"columns": ["id", "name"], "rows": [[1, "a"], [2, None]], "rowCount": 2, "truncated": True}

        ctx = make_context(database_query=dq)
        node = {"id": "q", "params": {"sql": "SELECT 1", "resultFormat": "records"}}
        res = await DatabaseQueryExecutor().execute(node, {"value": ""}, ctx)
        self.assertEqual(res.value["records"], [{"id": 1, "name": "a"}, {"id": 2, "name": None}])
        self.assertTrue(res.value["truncated"])
        node["params"]["resultFormat"] = "text"
        res = await DatabaseQueryExecutor().execute(node, {"value": ""}, ctx)
        self.assertEqual(res.value, "id, name\n1, a\n2, ")
        self.assertTrue(res.metadata["databaseQuery"]["truncated"])

    async def test_schema_text_format(self):
        async def dq(req):
            return {"tables": [], "rowCount": 0, "text": "public.t: id int4 PK"}

        node = {"id": "q", "params": {"operation": "schema", "resultFormat": "text", "schemaFilter": "{input}"}}
        calls = []

        async def recording(req):
            calls.append(req)
            return await dq(req)

        res = await DatabaseQueryExecutor().execute(node, {"value": "public.t"}, make_context(database_query=recording))
        self.assertEqual(res.value, "public.t: id int4 PK")
        self.assertEqual(calls[0]["schemaFilter"], "public.t")

    async def test_connection_may_use_a_secret_config(self):
        calls = []

        async def dq(req):
            calls.append(req)
            return {"tables": []}

        node = {"id": "q", "params": {"operation": "list_tables", "connection": "{config.analyticsDsnSecret}"}}
        ctx = make_context(database_query=dq, runtime_config={"analyticsDsnSecret": "postgresql://h/db"})
        await DatabaseQueryExecutor().execute(node, {"value": ""}, ctx)
        self.assertEqual(calls[0]["connection"], "postgresql://h/db")

    async def test_secrets_are_not_sent_in_the_request(self):
        calls = []

        async def dq(req):
            calls.append(req)
            return {"tables": []}

        ctx = make_context(database_query=dq, runtime_config={"databasePassword": "s3cret"})
        await DatabaseQueryExecutor().execute({"id": "q", "params": {"operation": "schema"}}, {"value": ""}, ctx)
        self.assertNotIn("s3cret", json.dumps(calls[0]))

    async def test_template_sql(self):
        async def dq(req):
            return {"columns": [], "rows": [], "rowCount": 0, "truncated": False}

        node = {"id": "q5", "componentId": "DatabaseQuery",
                "params": {"operation": "query", "sql": "SELECT * FROM t WHERE name = '{input}'"}}
        ctx = make_context(database_query=dq, runtime_config={})
        await DatabaseQueryExecutor().execute(node, {"value": "alice"}, ctx)


class VectorSearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_search_dispatches(self):
        calls = []

        async def vs(req):
            calls.append(req)
            return {"table": "docs", "metric": "cosine", "count": 1,
                    "results": [{"id": "1", "score": 0.9, "content": "hi"}]}

        node = {"id": "v1", "componentId": "VectorSearch",
                "params": {"table": "docs", "query": "{input}", "topK": 3, "filter": "{}"}}
        ctx = make_context(vector_search=vs)
        res = await VectorSearchExecutor().execute(node, {"value": "hello"}, ctx)
        self.assertEqual(calls[0]["table"], "docs")
        self.assertEqual(calls[0]["topK"], 3)
        self.assertEqual(res.value["count"], 1)

    async def test_missing_table_raises(self):
        node = {"id": "v2", "componentId": "VectorSearch", "params": {"query": "q"}}
        ctx = make_context(vector_search=lambda r: {})
        with self.assertRaisesRegex(ValueError, "requires a 'table'"):
            await VectorSearchExecutor().execute(node, {"value": "x"}, ctx)

    async def test_min_score_filter(self):
        async def vs(req):
            return {"table": "docs", "metric": "cosine", "count": 2,
                    "results": [{"id": "1", "score": 0.9}, {"id": "2", "score": 0.1}]}

        node = {"id": "v3", "componentId": "VectorSearch",
                "params": {"table": "docs", "query": "q", "minScore": 0.5}}
        ctx = make_context(vector_search=vs)
        res = await VectorSearchExecutor().execute(node, {"value": "q"}, ctx)
        self.assertEqual(res.value["count"], 1)

    async def test_columns_are_configurable_and_filter_is_templated(self):
        calls = []

        async def vs(req):
            calls.append(req)
            return {"table": "docs", "results": []}

        node = {"id": "v", "params": {
            "table": "public.docs", "embeddingColumn": "vec", "metadataColumn": "attrs",
            "filter": '{"lang": "{input.lang}"}', "query": "{input.q}", "embeddingModel": "m",
        }}
        await VectorSearchExecutor().execute(
            node, {"value": {"q": "hello", "lang": "ar"}}, make_context(vector_search=vs)
        )
        self.assertEqual(calls[0]["embeddingColumn"], "vec")
        self.assertEqual(calls[0]["metadataColumn"], "attrs")
        self.assertEqual(calls[0]["filter"], {"lang": "ar"})
        self.assertEqual(calls[0]["query"], "hello")
        self.assertEqual(calls[0]["embeddingModel"], "m")

    async def test_text_output_is_numbered(self):
        async def vs(req):
            return {"results": [{"score": 0.9, "content": "hi"}]}

        node = {"id": "v", "params": {"table": "docs", "query": "q", "output": "text"}}
        res = await VectorSearchExecutor().execute(node, {"value": ""}, make_context(vector_search=vs))
        self.assertEqual(res.value, "[1] (score 0.9) hi")

    async def test_missing_seam_raises(self):
        node = {"id": "v4", "componentId": "VectorSearch", "params": {"table": "docs", "query": "q"}}
        ctx = make_context()
        with self.assertRaisesRegex(RuntimeError, "vector_search seam"):
            await VectorSearchExecutor().execute(node, {"value": "x"}, ctx)


class PowerPointReportTests(unittest.IsolatedAsyncioTestCase):
    async def test_generate_dispatches(self):
        calls = []

        async def gp(req):
            calls.append(req)
            return {"fileName": "r.pptx", "mimeType": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                    "sizeBytes": 100, "url": "http://x/r.pptx"}

        node = {"id": "p1", "componentId": "PowerPointReport",
                "params": {"mode": "generate", "title": "T", "data": "{input}", "output": "url"}}
        ctx = make_context(generate_presentation=gp)
        res = await PowerPointReportExecutor().execute(node, {"value": {"a": 1}}, ctx)
        self.assertEqual(calls[0]["mode"], "generate")
        self.assertEqual(calls[0]["title"], "T")
        self.assertEqual(res.value["fileName"], "r.pptx")

    async def test_fill_template_requires_template_id(self):
        node = {"id": "p2", "componentId": "PowerPointReport",
                "params": {"mode": "fill_template", "templateSource": "project"}}
        ctx = make_context(generate_presentation=lambda r: {})
        with self.assertRaisesRegex(ValueError, "no template selected"):
            await PowerPointReportExecutor().execute(node, {"value": {}}, ctx)

    async def test_default_template_id_comes_from_project_config(self):
        calls = []

        async def gp(req):
            calls.append(req)
            return {"fileName": "r.pptx"}

        node = {"id": "p", "componentId": "PowerPointReport",
                "params": {"mode": "fill_template", "templateSource": "project", "data": {"a": "b"}}}
        ctx = make_context(generate_presentation=gp, runtime_config={"reportTemplateId": "file_default"})
        await PowerPointReportExecutor().execute(node, {"value": {}}, ctx)
        self.assertEqual(calls[0]["template"], {"source": "project", "id": "file_default"})

    async def test_text_data_is_passed_on_not_rejected_as_json(self):
        """The default params used to fail on any plain text input."""
        calls = []

        async def gp(req):
            calls.append(req)
            return {"fileName": "r.pptx"}

        node = {"id": "p", "componentId": "PowerPointReport", "params": {"data": "{input}"}}
        await PowerPointReportExecutor().execute(node, {"value": "Revenue grew."}, make_context(generate_presentation=gp))
        self.assertEqual(calls[0]["data"], "Revenue grew.")

    async def test_llm_text_with_a_code_fence_is_parsed(self):
        calls = []

        async def gp(req):
            calls.append(req)
            return {"fileName": "r.pptx"}

        node = {"id": "p", "componentId": "PowerPointReport", "params": {"data": "{input}"}}
        fenced = '```json\n{"client": "ACME"}\n```'
        await PowerPointReportExecutor().execute(node, {"value": fenced}, make_context(generate_presentation=gp))
        self.assertEqual(calls[0]["data"], {"client": "ACME"})

    async def test_data_placeholder_keeps_the_object(self):
        calls = []

        async def gp(req):
            calls.append(req)
            return {"fileName": "r.pptx"}

        node = {"id": "p", "componentId": "PowerPointReport", "params": {"data": "{nodes.llm}"}}
        payload = {"value": {"client": "ACME"}, "sourceNodeId": "llm", "upstreamIds": ["llm"]}
        await PowerPointReportExecutor().execute(node, payload, make_context(generate_presentation=gp))
        self.assertEqual(calls[0]["data"], {"client": "ACME"})

    async def test_default_data_skips_the_template_on_a_fan_in(self):
        """{input} is the first edge's value, which may be the Template node's reference."""
        calls = []

        async def gp(req):
            calls.append(req)
            return {"fileName": "r.pptx"}

        template = {"template": {"source": "project", "id": "file_1"}, "name": "t", "source": "project"}
        fan_in = {
            "value": template,
            "branches": {"e1": {"value": template}, "e2": {"value": {"client": "ACME"}}},
            "branchSources": {"e1": "tpl", "e2": "llm"},
            "upstreamIds": ["tpl", "llm"],
        }
        node = {"id": "p", "componentId": "PowerPointReport",
                "params": {"mode": "fill_template", "templateSource": "upstream", "data": "{input}"}}
        await PowerPointReportExecutor().execute(node, fan_in, make_context(generate_presentation=gp))
        self.assertEqual(calls[0]["data"], {"client": "ACME"})
        self.assertEqual(calls[0]["template"], {"source": "project", "id": "file_1"})

    async def test_a_wired_template_is_used_even_on_source_none(self):
        calls = []

        async def gp(req):
            calls.append(req)
            return {"fileName": "r.pptx"}

        node = {"id": "p", "componentId": "PowerPointReport", "params": {"mode": "generate", "data": {"a": "b"}}}
        payload = {"value": {"template": {"source": "project", "id": "file_1"}}}
        await PowerPointReportExecutor().execute(node, payload, make_context(generate_presentation=gp))
        self.assertEqual(calls[0]["mode"], "hybrid")
        self.assertEqual(calls[0]["template"]["id"], "file_1")

    async def test_images_render_templates_and_drop_empty_values(self):
        calls = []

        async def gp(req):
            calls.append(req)
            return {"fileName": "r.pptx"}

        node = {"id": "p", "componentId": "PowerPointReport", "params": {
            "data": {"a": "b"},
            "images": '{"slide1.Pic": "{input.photo}", "slide1.Other": "{input.missing}"}',
        }}
        await PowerPointReportExecutor().execute(
            node, {"value": {"photo": "https://x.test/a.png"}}, make_context(generate_presentation=gp)
        )
        self.assertEqual(calls[0]["images"], {"slide1.Pic": "https://x.test/a.png"})

    async def test_a_malformed_images_param_shows_what_it_received(self):
        ctx = make_context(generate_presentation=lambda r: {})
        escaped = '{\\"slide1.Pic\\": \\"{input}\\"}'  # as written inside a workflow file
        for images, hint in ((escaped, "workflow JSON file"), ("{'a': 'b'}", "double quotes")):
            node = {"id": "p", "params": {"data": {}, "images": images}}
            with self.assertRaises(ValueError) as caught:
                await PowerPointReportExecutor().execute(node, {"value": "x"}, ctx)
            message = str(caught.exception)
            self.assertIn("images must be a JSON object, but it rendered as", message)
            self.assertIn(hint, message)

    async def test_on_missing_is_validated_and_defaults_to_fail(self):
        calls = []

        async def gp(req):
            calls.append(req)
            return {"fileName": "r.pptx"}

        ctx = make_context(generate_presentation=gp)
        await PowerPointReportExecutor().execute({"id": "p", "params": {"data": {}}}, {"value": ""}, ctx)
        self.assertEqual(calls[0]["onMissing"], "fail")
        with self.assertRaisesRegex(ValueError, "onMissing must be"):
            await PowerPointReportExecutor().execute({"id": "p", "params": {"onMissing": "x"}}, {"value": ""}, ctx)

    async def test_invalid_mode_raises(self):
        node = {"id": "p3", "componentId": "PowerPointReport", "params": {"mode": "foo"}}
        ctx = make_context(generate_presentation=lambda r: {})
        with self.assertRaisesRegex(ValueError, "mode must be"):
            await PowerPointReportExecutor().execute(node, {"value": {}}, ctx)

    async def test_missing_seam_raises(self):
        node = {"id": "p4", "componentId": "PowerPointReport", "params": {}}
        ctx = make_context()
        with self.assertRaisesRegex(RuntimeError, "generate_presentation seam"):
            await PowerPointReportExecutor().execute(node, {"value": {}}, ctx)


class PowerPointTemplateInspectTests(unittest.IsolatedAsyncioTestCase):
    async def test_inspect_dispatches(self):
        calls = []

        async def inspect(req):
            calls.append(req)
            return {"slideCount": 2, "slides": [], "placeholders": ["{{client}}", "{{period}}"]}

        node = {"id": "ti", "componentId": "PowerPointTemplateInspect",
                "params": {"templateSource": "base64", "templateBase64": "AAAA", "output": "json"}}
        ctx = make_context(inspect_presentation=inspect)
        res = await PowerPointTemplateInspectExecutor().execute(node, {"value": "x"}, ctx)
        self.assertEqual(calls[0]["template"]["data"], "AAAA")
        self.assertEqual(res.value["slideCount"], 2)

    async def test_inspect_requires_template(self):
        node = {"id": "ti2", "componentId": "PowerPointTemplateInspect", "params": {"templateSource": "base64"}}
        ctx = make_context(inspect_presentation=lambda r: {})
        with self.assertRaisesRegex(ValueError, "templateBase64 is empty"):
            await PowerPointTemplateInspectExecutor().execute(node, {"value": "x"}, ctx)

    async def test_text_output_gives_the_description(self):
        async def inspect(req):
            return {"slideCount": 1, "fields": [], "text": "Slide 1 ..."}

        node = {"id": "ti", "params": {"templateSource": "base64", "templateBase64": "AAAA", "output": "text"}}
        res = await PowerPointTemplateInspectExecutor().execute(
            node, {"value": "x"}, make_context(inspect_presentation=inspect)
        )
        self.assertEqual(res.value, "Slide 1 ...")

    async def test_fields_option_reaches_the_seam_and_is_validated(self):
        calls = []

        async def inspect(req):
            calls.append(req)
            return {"slideCount": 1}

        ctx = make_context(inspect_presentation=inspect)
        node = {"id": "ti", "params": {"templateSource": "base64", "templateBase64": "AAAA", "fields": "all", "maxSlides": "7"}}
        await PowerPointTemplateInspectExecutor().execute(node, {"value": "x"}, ctx)
        self.assertEqual(calls[0]["fields"], "all")
        self.assertEqual(calls[0]["maxSlides"], 7)
        node["params"]["fields"] = "nope"
        with self.assertRaisesRegex(ValueError, "fields must be"):
            await PowerPointTemplateInspectExecutor().execute(node, {"value": "x"}, ctx)


class RegistryRegistrationTests(unittest.TestCase):
    def test_new_nodes_registered(self):
        reg = create_default_registry()
        for cid in ("DatabaseQuery", "VectorSearch", "PowerPointReport", "PowerPointTemplate", "PowerPointTemplateInspect"):
            self.assertIn(cid, reg._executors)


class PowerPointTemplateFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_template_node_outputs_reference(self):
        node = {"id": "tpl", "componentId": "PowerPointTemplate",
                "params": {"templateSource": "base64", "templateBase64": "AAAA", "name": "q3"}}
        res = await PowerPointTemplateExecutor().execute(node, {"value": "x"}, make_context())
        self.assertEqual(res.value["template"], {"source": "base64", "data": "AAAA"})
        self.assertEqual(res.value["name"], "q3")

    async def test_inspect_reads_upstream_template(self):
        calls = []

        async def inspect(req):
            calls.append(req)
            return {"slideCount": 1, "slides": [], "placeholders": ["{{client}}"]}

        node = {"id": "ti", "componentId": "PowerPointTemplateInspect",
                "params": {"templateSource": "upstream"}}
        ctx = make_context(inspect_presentation=inspect)
        res = await PowerPointTemplateInspectExecutor().execute(
            node, {"value": {"template": {"source": "base64", "data": "BBBB"}}}, ctx
        )
        self.assertEqual(calls[0]["template"], {"source": "base64", "data": "BBBB"})
        self.assertEqual(res.value["slideCount"], 1)

    async def test_report_reads_upstream_template(self):
        calls = []

        async def gp(req):
            calls.append(req)
            return {"fileName": "r.pptx", "sizeBytes": 10}

        node = {"id": "ppt", "componentId": "PowerPointReport",
                "params": {"mode": "fill_template", "templateSource": "upstream",
                           "data": {"client": "ACME"}, "output": "base64"}}
        ctx = make_context(generate_presentation=gp)
        await PowerPointReportExecutor().execute(
            node, {"value": {"template": {"source": "base64", "data": "BBBB"}}}, ctx
        )
        self.assertEqual(calls[0]["template"], {"source": "base64", "data": "BBBB"})
        self.assertEqual(calls[0]["mode"], "fill_template")

    async def test_report_reads_upstream_template_from_any_branch(self):
        calls = []

        async def gp(req):
            calls.append(req)
            return {"fileName": "r.pptx", "sizeBytes": 10}

        node = {"id": "ppt", "componentId": "PowerPointReport",
                "params": {"mode": "fill_template", "templateSource": "upstream",
                           "data": {"client": "ACME"}, "output": "base64"}}
        ctx = make_context(generate_presentation=gp)
        fan_in = {
            "value": {"client": "ACME"},
            "branches": {
                "e_llm_ppt": {"value": {"client": "ACME"}},
                "e_tpl_ppt": {"value": {"template": {"source": "base64", "data": "BBBB"}}},
            },
            "branchSources": {"e_llm_ppt": "llm", "e_tpl_ppt": "tpl"},
            "items": [],
        }
        await PowerPointReportExecutor().execute(node, fan_in, ctx)
        self.assertEqual(calls[0]["template"], {"source": "base64", "data": "BBBB"})

    async def test_upstream_without_template_fails(self):
        node = {"id": "ppt2", "componentId": "PowerPointReport",
                "params": {"mode": "fill_template", "templateSource": "upstream"}}
        ctx = make_context(generate_presentation=lambda r: {})
        with self.assertRaisesRegex(ValueError, "no PowerPoint Template node is wired"):
            await PowerPointReportExecutor().execute(node, {"value": {"nope": 1}}, ctx)

    async def test_project_template_node_requires_a_selection(self):
        node = {"id": "tpl", "params": {"templateSource": "project"}}
        with self.assertRaisesRegex(ValueError, "no template selected"):
            await PowerPointTemplateExecutor().execute(node, {"value": "x"}, make_context())

    async def test_template_node_defaults_to_a_project_file(self):
        node = {"id": "tpl", "params": {"templateId": "file_1", "templateName": "brief.pptx"}}
        res = await PowerPointTemplateExecutor().execute(node, {"value": "x"}, make_context())
        self.assertEqual(res.value["template"], {"source": "project", "id": "file_1"})
        self.assertEqual(res.value["name"], "brief.pptx")


if __name__ == "__main__":
    unittest.main()