"""XP-2: template variables in node params (TC-XP2-01 .. TC-XP2-10)."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone

from xflows_engine import NodeGraphRunner
from xflows_engine.context import NodeExecutionContext
from xflows_engine.executors.io import PromptTemplateExecutor
from xflows_engine.templating import TemplateError, TemplateScope, render_text, render_value

FIXED_NOW = datetime(2026, 10, 28, 8, 19, 31, 336096, tzinfo=timezone.utc)

METEO = json.dumps({
    "utc_offset_seconds": 14400,
    "current": {"time": "2026-10-28T12:15", "temperature_2m": 31.1, "weather_code": 0},
    "daily": {"time": ["2026-10-28", "2026-10-29"], "temperature_2m_max": [31.1, 32.4]},
})


def scope(payload: dict, **kwargs) -> TemplateScope:
    kwargs.setdefault("now", FIXED_NOW)
    return TemplateScope(input_payload=payload, run_id="run_1", trace_id="trace_1", **kwargs)


def context(runtime_config: dict | None = None) -> NodeExecutionContext:
    async def llm_chat(*args, **kwargs):
        return {"content": ""}

    async def http(method: str, url: str) -> str:
        return ""

    return NodeExecutionContext(
        run_id="run_1",
        trace_id="trace_1",
        user_input="",
        llm_chat=llm_chat,
        http_request=http,
        runtime_config=runtime_config or {},
    )


class TemplatingTests(unittest.TestCase):
    # TC-XP2-01
    def test_input_string_and_structured_values(self) -> None:
        self.assertEqual(render_text("Q: {input}", scope({"value": "hello"})), "Q: hello")
        rendered = render_text("{input}", scope({"value": {"a": "°C", "b": [1, None, True]}}))
        self.assertEqual(json.loads(rendered), {"a": "°C", "b": [1, None, True]})
        self.assertIn("°C", rendered)  # not ASCII-escaped
        self.assertEqual(render_text("[{input}]", scope({"value": None})), "[]")
        self.assertEqual(render_text("{input}", scope({"value": False})), "false")

    # TC-XP2-02
    def test_paths_parse_json_text_and_index_lists(self) -> None:
        payload = {"value": METEO}
        self.assertEqual(render_text("{input.current.temperature_2m}", scope(payload)), "31.1")
        self.assertEqual(render_text("{input.daily.time.0}", scope(payload)), "2026-10-28")
        self.assertEqual(render_text("{input.daily.temperature_2m_max.-1}", scope(payload)), "32.4")
        self.assertEqual(render_text("[{input.daily.missing.0}]", scope(payload)), "[]")
        self.assertEqual(render_text("[{input.daily.time.9}]", scope(payload)), "[]")
        self.assertEqual(render_text("[{input.a}]", scope({"value": "plain text"})), "[]")

    # TC-XP2-03
    def test_nodes_reference_each_direct_upstream(self) -> None:
        fan_in = {
            "value": "first",
            "branches": {"e1": {"value": "the question"}, "e2": {"value": '{"day": 2}'}},
            "branchSources": {"e1": "trg_chat", "e2": "inp_args"},
            "upstreamIds": ["trg_chat", "inp_args", "skipped_node"],
        }
        self.assertEqual(render_text("{nodes.trg_chat}", scope(fan_in)), "the question")
        self.assertEqual(render_text("{nodes.inp_args.day}", scope(fan_in)), "2")
        self.assertEqual(render_text("[{nodes.skipped_node}]", scope(fan_in)), "[]")
        with self.assertRaisesRegex(TemplateError, r"\{nodes.typo\}: node 'typo' is not wired"):
            render_text("{nodes.typo}", scope(fan_in))
        single = {"value": "v", "sourceNodeId": "kb", "upstreamIds": ["kb"]}
        self.assertEqual(render_text("{nodes.kb}", scope(single)), "v")

    # TC-XP2-04
    def test_error_placeholders(self) -> None:
        payload = {
            "value": "",
            "error": {"message": "boom \"quoted\"\nline 2", "nodeId": "api", "componentId": "ApiCaller"},
        }
        self.assertEqual(render_text("{error}", scope(payload)), 'boom "quoted"\nline 2')
        self.assertEqual(render_text("{error.nodeId}/{error.componentId}", scope(payload)), "api/ApiCaller")
        envelope = render_text('{"error": {error|json}}', scope(payload))
        self.assertEqual(json.loads(envelope)["error"], 'boom "quoted"\nline 2')
        self.assertEqual(render_text("[{error}]", scope({"value": "ok"})), "[]")
        cascade = {"value": "", "items": [{"value": "x"}, {"value": "", "error": {"message": "geo failed"}}]}
        self.assertEqual(render_text("{error}", scope(cascade)), "geo failed")

    # TC-XP2-05
    def test_filters(self) -> None:
        payload = {"value": {"t": 26.2, "w": 14.8, "code": 3, "day": 0, "name": "Abu Dhabi", "s": "Mixed"}}
        s = scope(payload, lookups={"wmo": {"0": "Clear sky", "3": "Overcast"}})
        self.assertEqual(render_text("{input.t|round}", s), "26")
        self.assertEqual(render_text("{input.t|round:1}", s), "26.2")
        self.assertEqual(render_text("{input.day|add:1}", s), "1")
        self.assertEqual(render_text("{input.missing|default:n/a}", s), "n/a")
        self.assertEqual(render_text("{input.missing|default:$input.name}", s), "Abu Dhabi")
        # A literal default keeps its JSON type, so JSON templates get a number.
        self.assertEqual(render_text("{input.missing|default:0|json}", s), "0")
        self.assertEqual(render_text("{input.missing|default:2.5|json}", s), "2.5")
        self.assertEqual(render_text("{input.missing|default:true|json}", s), "true")
        self.assertEqual(render_text("{input.missing|default:null|json}", s), "null")
        self.assertEqual(render_text("{input.missing|default:Dubai|json}", s), '"Dubai"')
        self.assertEqual(render_text("{input.missing|default:0}", s), "0")
        self.assertEqual(render_text("{input.code|lookup:wmo}", s), "Overcast")
        self.assertEqual(render_text("{input.s|upper}-{input.s|lower}", s), "MIXED-mixed")
        self.assertEqual(render_text("q={input.name|url}", s), "q=Abu%20Dhabi")
        # TC-XP16-08: Basic auth from a "user:pass" value.
        self.assertEqual(render_text("Basic {input.creds|base64}", scope({"value": {"creds": "user:pass"}})), "Basic dXNlcjpwYXNz")
        self.assertEqual(render_text("{input.name|json}", s), '"Abu Dhabi"')
        self.assertEqual(render_text("{input.missing|json}", s), "null")
        with self.assertRaisesRegex(TemplateError, "needs a number"):
            render_text("{input.name|round}", s)
        with self.assertRaisesRegex(TemplateError, "unknown lookup table 'nope'"):
            render_text("{input.code|lookup:nope}", s)

    # TC-XP2-06
    def test_now_and_timezones(self) -> None:
        payload = {"value": {"tz": "Asia/Dubai"}}
        self.assertEqual(render_text("{now}", scope(payload)), "2026-10-28T08:19:31.336096+00:00")
        self.assertEqual(
            render_text("{now|tz:+04:00}", scope(payload)), "2026-10-28T12:19:31.336096+04:00"
        )
        self.assertEqual(
            render_text("{now|tz:Asia/Dubai}", scope(payload)), "2026-10-28T12:19:31.336096+04:00"
        )
        self.assertEqual(
            render_text("{now|tz:$input.tz}", scope(payload)), "2026-10-28T12:19:31.336096+04:00"
        )
        self.assertEqual(
            render_text("{now|tz:14400}", scope(payload)), "2026-10-28T12:19:31.336096+04:00"
        )
        live = datetime.fromisoformat(render_text("{now}", TemplateScope(input_payload={})))
        self.assertIsNotNone(live.tzinfo)
        with self.assertRaisesRegex(TemplateError, "unknown time zone"):
            render_text("{now|tz:Mars/Base}", scope(payload))

    # TC-XP2-07
    def test_unknown_placeholders_are_left_alone(self) -> None:
        template = 'Hi {name}, {"status":"ok"} {inputs} {nowhere} {input}'
        self.assertEqual(
            render_text(template, scope({"value": "x"})),
            'Hi {name}, {"status":"ok"} {inputs} {nowhere} x',
        )
        self.assertEqual(render_text("{run.id} {run.traceId}", scope({})), "run_1 trace_1")

    # TC-XP2-08
    def test_secret_config_is_gated(self) -> None:
        config = {"riskApiBase": "https://risk.example", "riskApiKey": "sk-123"}
        self.assertEqual(
            render_text("{config.riskApiBase}/v1", scope({}, runtime_config=config)), "https://risk.example/v1"
        )
        with self.assertRaisesRegex(TemplateError, "is a secret"):
            render_text("{config.riskApiKey}", scope({}, runtime_config=config))
        self.assertEqual(
            render_text("Bearer {config.riskApiKey}", scope({}, runtime_config=config, allow_secrets=True)),
            "Bearer sk-123",
        )

    # TC-XP2-09
    def test_unknown_filter_fails_loudly(self) -> None:
        with self.assertRaisesRegex(TemplateError, r"\{input\|shout\}: unknown filter 'shout'"):
            render_text("{input|shout}", scope({"value": "x"}))
        with self.assertRaisesRegex(TemplateError, "argument must be an integer"):
            render_text("{input|round:two}", scope({"value": 1.5}))

    # TC-VP5-01 .. TC-VP5-07
    def test_aggregation_filters(self) -> None:
        records = [
            {"row": 14, "country": "Germany", "status": "وصل", "category": "وزير", "guests": 2},
            {"row": 15, "country": "Armenia", "status": "غادر", "category": "وزير", "guests": 1},
            {"row": 16, "country": "Korea", "status": "لم يصل", "category": "وزير", "guests": 1},
            {"row": 17, "country": "Australia", "status": "لم يصل", "category": "اخرى", "guests": 5},
        ]
        s = scope({"value": records})
        # TC-VP5-01: countBy counts by exact value, first-appearance order.
        self.assertEqual(render_value("{input|countby:status}", s), {"وصل": 1, "غادر": 1, "لم يصل": 2})
        # TC-VP5-02: groupBy keeps the items, in first-appearance order.
        groups = render_value("{input|groupby:category}", s)
        self.assertEqual(list(groups), ["وزير", "اخرى"])
        self.assertEqual(len(groups["وزير"]), 3)
        # TC-VP5-03: sum of a path; missing values add nothing.
        self.assertEqual(render_value("{input|sum:guests}", s), 9)
        self.assertEqual(render_value("{input|sum}", scope({"value": [1, 2.5, 3]})), 6.5)
        self.assertEqual(render_value("{input|sum:guests}", scope({"value": [{"guests": 2}, {}]})), 2)
        # TC-VP5-04: count and uniq.
        self.assertEqual(render_value("{input|count}", s), 4)
        self.assertEqual(render_value("{input|count}", scope({"value": {"a": 1, "b": 2}})), 2)
        self.assertEqual(
            render_value("{input|uniq}", scope({"value": ["a", "b", "a", {"x": 1}, {"x": 1}, "b"]})),
            ["a", "b", {"x": 1}],
        )
        # TC-VP5-05: exact-match counting — "رئيس شرطة" is not "رئيس"; no folding.
        exact = scope({"value": [{"category": "رئيس"}, {"category": "رئيس شرطة"}, {"category": "رئيس"}]})
        self.assertEqual(render_value("{input|countby:category}", exact), {"رئيس": 2, "رئيس شرطة": 1})
        # TC-VP5-06: the list itself comes from another node; the path addresses its items.
        upstream = TemplateScope(
            input_payload={"value": records, "sourceNodeId": "sheet", "upstreamIds": ["sheet"]}
        )
        self.assertEqual(render_value("{nodes.sheet|countby:status}", upstream)["لم يصل"], 2)
        # TC-VP5-07: missing path / wrong shapes fail, naming the placeholder.
        with self.assertRaisesRegex(TemplateError, r"\{input\|countby:hotel\}.*missing on item 0"):
            render_value("{input|countby:hotel}", s)
        with self.assertRaisesRegex(TemplateError, r"\{input.name\|count\}.*needs a list"):
            render_value("{input.name|count}", scope({"value": {"name": "Abu Dhabi"}}))
        with self.assertRaisesRegex(TemplateError, "does not take a \\$ argument"):
            render_value("{input|sum:$nodes.other.total}", s)
        with self.assertRaisesRegex(TemplateError, r"\|groupby needs a path"):
            render_value("{input|groupby}", s)
        with self.assertRaisesRegex(TemplateError, "needs a number"):
            render_value("{input|sum}", scope({"value": ["a", "b"]}))


class PromptTemplateAndRunnerTests(unittest.IsolatedAsyncioTestCase):
    # TC-XP2-10
    async def test_prompt_template_renders_system_and_fan_in(self) -> None:
        nodes = [
            {"id": "trg_chat", "componentId": "Input", "params": {}},
            {"id": "kb", "componentId": "Echo", "params": {}},
            {
                "id": "prompt",
                "componentId": "PromptTemplate",
                "params": {
                    "system": "Run {run.id}",
                    "template": "Passages:\n{nodes.kb}\n\nQuestion: {nodes.trg_chat}",
                },
            },
        ]
        edges = [
            {"id": "e1", "source": "trg_chat", "target": "kb"},
            {"id": "e2", "source": "trg_chat", "target": "prompt"},
            {"id": "e3", "source": "kb", "target": "prompt"},
        ]
        runner = NodeGraphRunner(nodes=nodes, edges=edges, user_input="Which corridor?")
        ctx = context()
        seen: dict[str, dict] = {}

        async def execute(node: dict, payload: dict) -> dict:
            seen[node["id"]] = payload
            if node["componentId"] == "Echo":
                return {"value": "[1] E11 had 31% of incidents"}
            if node["componentId"] == "PromptTemplate":
                return (await PromptTemplateExecutor().execute(node, payload, ctx)).to_payload()
            return {"value": payload.get("value")}

        outputs, _, _ = await runner.run(execute)
        self.assertEqual(
            outputs["prompt"]["value"],
            "Passages:\n[1] E11 had 31% of incidents\n\nQuestion: Which corridor?",
        )
        self.assertEqual(outputs["prompt"]["system"], "Run run_1")
        self.assertEqual(seen["kb"]["sourceNodeId"], "trg_chat")
        self.assertEqual(seen["prompt"]["upstreamIds"], ["trg_chat", "kb"])
        self.assertEqual(seen["prompt"]["branchSources"], {"e2": "trg_chat", "e3": "kb"})
        self.assertEqual(seen["trg_chat"]["upstreamIds"], [])


if __name__ == "__main__":
    unittest.main()
