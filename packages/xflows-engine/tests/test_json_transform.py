"""XP-5: JSON Transform node (TC-XP5-01 .. TC-XP5-06)."""

from __future__ import annotations

import json
import unittest

from xflows_engine import create_default_registry
from xflows_engine.context import NodeExecutionContext
from xflows_engine.executors.transform import JsonTransformExecutor
from xflows_engine.templating import TemplateError

# Recorded from api.open-meteo.com for Dubai on 2026-10-28 (timezone=auto).
OPEN_METEO = {
    "latitude": 25.07,
    "longitude": 55.3,
    "utc_offset_seconds": 14400,
    "timezone": "Asia/Dubai",
    "current": {"time": "2026-10-28T12:15", "temperature_2m": 31.1, "weather_code": 0},
    "daily": {
        "time": ["2026-10-28"],
        "temperature_2m_max": [31.1],
        "temperature_2m_min": [26.2],
        "weather_code": [0],
        "wind_speed_10m_max": [14.8],
    },
}

GAUGE_TEMPLATE = """{
  "status": "ok",
  "payload": {
    "max": 50,
    "kind": "metric",
    "unit": "°C",
    "delta": {"value": "now {nodes.api_forecast.current.temperature_2m|round}°C", "direction": "neutral"},
    "label": "{nodes.inp_args.location} · forecast high",
    "value": {nodes.api_forecast.daily.temperature_2m_max.-1},
    "caption": "{nodes.api_forecast.daily.weather_code.-1|lookup:wmo} · low {nodes.api_forecast.daily.temperature_2m_min.-1|round}°C · wind to {nodes.api_forecast.daily.wind_speed_10m_max.-1|round} km/h · Open-Meteo forecast for {nodes.api_forecast.daily.time.-1}"
  },
  "error": null,
  "fetchedAt": {now|tz:$nodes.api_forecast.timezone},
  "stale": false
}"""

WMO = {"0": "Clear sky", "1": "Mainly clear", "2": "Partly cloudy", "3": "Overcast"}


def context() -> NodeExecutionContext:
    async def llm_chat(*args, **kwargs):
        return {"content": ""}

    async def http(method: str, url: str) -> str:
        return ""

    return NodeExecutionContext(
        run_id="run_1", trace_id=None, user_input="", llm_chat=llm_chat, http_request=http, runtime_config={}
    )


def transform(template, lookups=None) -> dict:
    params = {"template": template}
    if lookups is not None:
        params["lookups"] = lookups
    return {"id": "map_run", "componentId": "JsonTransform", "params": params}


def fan_in(forecast, args) -> dict:
    return {
        "value": forecast,
        "branches": {"e1": {"value": forecast}, "e2": {"value": args}},
        "branchSources": {"e1": "api_forecast", "e2": "inp_args"},
        "upstreamIds": ["api_forecast", "inp_args"],
    }


class JsonTransformTests(unittest.IsolatedAsyncioTestCase):
    # TC-XP5-01
    async def test_maps_open_meteo_to_gauge_run(self) -> None:
        payload = fan_in(json.dumps(OPEN_METEO), '{"day": 0, "location": "Dubai"}')
        result = await JsonTransformExecutor().execute(
            transform(GAUGE_TEMPLATE, json.dumps({"wmo": WMO})), payload, context()
        )
        run = result.value
        fetched_at = run.pop("fetchedAt")
        self.assertEqual(
            run,
            {
                "status": "ok",
                "payload": {
                    "max": 50,
                    "kind": "metric",
                    "unit": "°C",
                    "delta": {"value": "now 31°C", "direction": "neutral"},
                    "label": "Dubai · forecast high",
                    "value": 31.1,
                    "caption": "Clear sky · low 26°C · wind to 15 km/h · Open-Meteo forecast for 2026-10-28",
                },
                "error": None,
                "stale": False,
            },
        )
        self.assertTrue(fetched_at.endswith("+04:00"), fetched_at)

    # TC-XP5-02
    async def test_values_are_escaped_inside_strings(self) -> None:
        nasty = 'He said "stop"\nthen \\ left'
        result = await JsonTransformExecutor().execute(
            transform('{"error": "failed: {input}", "raw": {input}}'), {"value": nasty}, context()
        )
        self.assertEqual(result.value, {"error": f"failed: {nasty}", "raw": nasty})

    # TC-XP5-03
    async def test_missing_values_become_null(self) -> None:
        result = await JsonTransformExecutor().execute(
            transform('{"value": {input.nope}, "label": "[{input.nope}]", "obj": {input}}'),
            {"value": {"a": 1}},
            context(),
        )
        self.assertEqual(result.value, {"value": None, "label": "[]", "obj": {"a": 1}})

    # TC-XP5-04
    async def test_lookup_tables(self) -> None:
        result = await JsonTransformExecutor().execute(
            transform('{"sky": {input.code|lookup:wmo}, "unknown": {input.other|lookup:wmo|default:n/a}}', {"wmo": WMO}),
            {"value": {"code": 3, "other": 77}},
            context(),
        )
        self.assertEqual(result.value, {"sky": "Overcast", "unknown": "n/a"})
        with self.assertRaisesRegex(ValueError, "lookups is not valid JSON"):
            await JsonTransformExecutor().execute(transform("{}", "{bad"), {"value": ""}, context())

    # TC-XP5-05
    async def test_invalid_template_reports_position(self) -> None:
        with self.assertRaisesRegex(ValueError, r"not valid JSON \(line 1, column 14: Expecting ':' delimiter\) near"):
            await JsonTransformExecutor().execute(transform('{"a": 1, "b" 2}'), {"value": ""}, context())
        with self.assertRaisesRegex(ValueError, "requires a JSON 'template'"):
            await JsonTransformExecutor().execute(transform(""), {"value": ""}, context())

    # TC-XP5-06
    async def test_registered_in_default_registry(self) -> None:
        result = await create_default_registry().dispatch(
            node=transform('{"echo": {input}}'), input_payload={"value": "hi"}, context=context()
        )
        self.assertEqual(result["value"], {"echo": "hi"})


class AggregationTests(unittest.IsolatedAsyncioTestCase):
    """VP-5: the summary slide's counts are computed from the records."""

    async def test_counts_and_totals_inside_a_template(self) -> None:
        records = [
            {"status": "لم يصل", "category": "وزير", "guests": 2},
            {"status": "وصل", "category": "وزير", "guests": 1},
            {"status": "لم يصل", "category": "اخرى", "guests": 5},
        ]
        template = """{
          "delegations": {input|count},
          "byStatus": {input|countby:status},
          "byCategory": {input|countby:category},
          "guests": {input|sum:guests}
        }"""
        result = await JsonTransformExecutor().execute(transform(template), {"value": records}, context())
        self.assertEqual(
            result.value,
            {
                "delegations": 3,
                "byStatus": {"لم يصل": 2, "وصل": 1},
                "byCategory": {"وزير": 2, "اخرى": 1},
                "guests": 8,
            },
        )

    async def test_a_count_path_that_is_missing_fails_naming_the_item(self) -> None:
        with self.assertRaisesRegex(TemplateError, r"\{input\|countby:status\}.*missing on item 1"):
            await JsonTransformExecutor().execute(
                transform('{"by": {input|countby:status}}'),
                {"value": [{"status": "وصل"}, {"country": "Korea"}]},
                context(),
            )


if __name__ == "__main__":
    unittest.main()
