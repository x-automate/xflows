"""XP-11: the persona reference workflows run end to end (TC-XP11-02 .. 04).

The gauge uses recorded Open-Meteo responses; the Q&A uses a stub model, so
these tests prove the wiring and the deterministic mapping, not answer quality.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest import mock

import httpx
from fastapi.testclient import TestClient
from tests.test_auth import _FakeGateway, _make_app

OWNER = {"Authorization": "Bearer tok-owner"}
EXAMPLES = Path(__file__).resolve().parents[3] / "packages" / "workflow-spec" / "examples" / "personas"

GEOCODE = {"results": [{"name": "Dubai", "latitude": 25.07725, "longitude": 55.30927, "timezone": "Asia/Dubai"}]}
FORECAST = {
    "latitude": 25.07,
    "longitude": 55.3,
    "utc_offset_seconds": 14400,
    "timezone": "Asia/Dubai",
    "current": {"time": "2026-10-28T12:15", "temperature_2m": 31.1, "weather_code": 0},
    "daily": {
        "time": ["2026-10-28", "2026-10-29"],
        "temperature_2m_max": [31.1, 32.6],
        "temperature_2m_min": [26.2, 26.9],
        "weather_code": [0, 2],
        "wind_speed_10m_max": [14.8, 18.2],
    },
}


def load(name: str) -> dict:
    return json.loads((EXAMPLES / f"{name}.workflow.json").read_text(encoding="utf-8"))


class _ExampleCase(unittest.TestCase):
    def setUp(self) -> None:
        self.main = _make_app()
        self.main.temporal_gateway = _FakeGateway(connected=False)
        self._client_cm = TestClient(self.main.app)
        self.client = self._client_cm.__enter__()
        self.client.post("/projects", json={"id": "p_traffic", "name": "Traffic persona"}, headers=OWNER)

    def tearDown(self) -> None:
        self._client_cm.__exit__(None, None, None)

    def register(self, document: dict) -> str:
        body = {**document, "metadata": {**document.get("metadata", {}), "projectId": "p_traffic"}}
        response = self.client.post("/workflows", json=body, headers=OWNER)
        assert response.status_code == 200, response.text
        return document["id"]

    def run_workflow(self, workflow_id: str, run_input: str) -> dict:
        response = self.client.post(
            f"/workflows/{workflow_id}/runs", params={"wait": 15}, json={"input": run_input}, headers=OWNER
        )
        assert response.status_code == 200, response.text
        return response.json()


class WeatherGaugeExampleTests(_ExampleCase):
    def fake_open_meteo(self, calls: list[str], *, fail_geocode: bool = False):
        async def http(method: str, url: str, headers=None, body=None, **options) -> str:
            calls.append(url)
            if "geocoding-api" in url:
                if fail_geocode:
                    request = httpx.Request(method, url)
                    raise httpx.HTTPStatusError(
                        "Server error '503 Service Unavailable' for url '" + url + "'\nFor more information check: …",
                        request=request,
                        response=httpx.Response(503, request=request),
                    )
                if "Atlantis" in url:
                    return json.dumps({"generationtime_ms": 0.1})  # Open-Meteo: 200, no results
                return json.dumps(GEOCODE)
            days = int(url.split("forecast_days=")[1])
            daily = {key: values[:days] for key, values in FORECAST["daily"].items()}
            return json.dumps({**FORECAST, "daily": daily})

        return http

    # TC-XP11-02
    def test_weather_gauge_example(self) -> None:
        workflow_id = self.register(load("traffic-gauge-weather"))
        calls: list[str] = []
        with mock.patch.object(self.main, "_http_request", self.fake_open_meteo(calls)):
            today = self.run_workflow(workflow_id, '{"day": 0, "location": "Dubai"}')
            tomorrow = self.run_workflow(workflow_id, '{"day": 1, "location": "Dubai"}')

        self.assertEqual(today["status"], "succeeded", today)
        self.assertEqual(today["metadata"]["outputFormat"], "json")
        run = json.loads(today["output"])
        fetched_at = run.pop("fetchedAt")
        self.assertTrue(fetched_at.endswith("+04:00"), fetched_at)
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
        self.assertIn("name=Dubai&count=1", calls[0])
        self.assertIn("latitude=25.07725&longitude=55.30927", calls[1])
        self.assertTrue(calls[1].endswith("forecast_days=1"))

        day_one = json.loads(tomorrow["output"])
        self.assertEqual(day_one["payload"]["value"], 32.6)
        self.assertEqual(
            day_one["payload"]["caption"],
            "Partly cloudy · low 27°C · wind to 18 km/h · Open-Meteo forecast for 2026-10-29",
        )
        self.assertTrue(calls[3].endswith("forecast_days=2"))

    # TC-XP11-03
    def test_weather_gauge_error_envelope(self) -> None:
        workflow_id = self.register(load("traffic-gauge-weather"))
        with mock.patch.object(self.main, "_http_request", self.fake_open_meteo([], fail_geocode=True)):
            result = self.run_workflow(workflow_id, '{"day": 0, "location": "Dubai"}')
        self.assertEqual(result["status"], "succeeded", result)
        envelope = json.loads(result["output"])  # valid JSON despite the newline in the error
        self.assertEqual(envelope["status"], "error")
        self.assertIsNone(envelope["payload"])
        self.assertTrue(envelope["stale"])
        self.assertTrue(envelope["fetchedAt"].endswith("+04:00"))
        self.assertTrue(
            envelope["error"].startswith(
                "weather gauge failed: ApiCaller (api_geo) failed: HTTP 503 Service Unavailable from GET "
                "https://geocoding-api.open-meteo.com/v1/search?name=Dubai"
            ),
            envelope["error"],
        )

    def test_weather_gauge_unknown_location(self) -> None:
        workflow_id = self.register(load("traffic-gauge-weather"))
        calls: list[str] = []
        with mock.patch.object(self.main, "_http_request", self.fake_open_meteo(calls)):
            result = self.run_workflow(workflow_id, '{"day": 0, "location": "Atlantis"}')
        envelope = json.loads(result["output"])
        self.assertEqual(envelope["status"], "error")
        self.assertIn("SchemaValidate (chk_location) failed", envelope["error"])
        self.assertIn("$.results: required property missing", envelope["error"])
        self.assertEqual(len(calls), 1)  # the forecast is never called without coordinates


class TrafficQaExampleTests(_ExampleCase):
    # TC-XP11-04
    def test_traffic_qa_example(self) -> None:
        for path in sorted((EXAMPLES / "knowledge").glob("*.md")):
            response = self.client.post(
                "/projects/p_traffic/knowledge",
                json={"name": path.name, "collection": "traffic", "content": path.read_text(encoding="utf-8"),
                      "contentType": "text/markdown"},
                headers=OWNER,
            )
            self.assertEqual(response.status_code, 200, response.text)
        workflow_id = self.register(load("traffic-report-qa"))
        prompts: list[tuple[str, str | None]] = []

        async def fake_chat(prompt, system_prompt, model_hint, temperature, **options):
            prompts.append((prompt, system_prompt))
            return {"content": "E11 had 31% of Q3 incidents [1].", "provider": "stub", "model": "stub", "usage": {}}

        with mock.patch.object(self.main, "run_litellm_chat", fake_chat):
            result = self.run_workflow(workflow_id, '{"question": "Which corridor had the most incidents in Q3?"}')

        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(result["output"], "E11 had 31% of Q3 incidents [1].")
        prompt, system = prompts[0]
        self.assertIn("Traffic Reporting & Analysis assistant", system)
        self.assertIn("[1] traffic_incidents_q3_2026.md", prompt)
        self.assertIn("Sheikh Zayed Road (E11) accounted for 31%", prompt)
        self.assertIn('"question": "Which corridor had the most incidents in Q3?"', prompt)

    def test_traffic_qa_without_matches_says_so(self) -> None:
        workflow_id = self.register(load("traffic-report-qa"))
        prompts: list[str] = []

        async def fake_chat(prompt, system_prompt, model_hint, temperature, **options):
            prompts.append(prompt)
            return {"content": "The knowledge base does not cover that.", "provider": "stub", "model": "stub", "usage": {}}

        with mock.patch.object(self.main, "run_litellm_chat", fake_chat):
            result = self.run_workflow(workflow_id, "What is the weather on Mars?")
        self.assertEqual(result["status"], "succeeded", result)
        self.assertIn("No passages matched this inquiry.", prompts[0])


if __name__ == "__main__":
    unittest.main()


# --- VIP Protection weather card (port of sharedchat's weather_forecast source) ---

WEEK = {
    "time": ["2026-10-28", "2026-10-29", "2026-10-30", "2026-10-31", "2026-11-01", "2026-11-02", "2026-11-03"],
    "temperature_2m_max": [31.1, 32.6, 33.0, 30.4, 29.8, 31.5, 32.2],
    "temperature_2m_min": [26.2, 26.9, 27.4, 25.1, 24.6, 25.8, 26.3],
    "weather_code": [0, 2, 1, 3, 61, 0, 95],
    "wind_speed_10m_max": [14.8, 18.2, 12.1, 22.6, 30.4, 11.0, 27.5],
}


def fake_week_forecast(calls: list[str], *, fail: bool = False):
    """Open-Meteo stand-in: returns forecast_days entries of WEEK, like the real API."""

    async def http(method: str, url: str, headers=None, body=None, **options) -> str:
        calls.append(url)
        if fail:
            request = httpx.Request(method, url)
            raise httpx.ConnectTimeout("timed out connecting to api.open-meteo.com", request=request)
        days = int(url.split("forecast_days=")[1])
        assert 1 <= days <= 7, url
        daily = {key: values[:days] for key, values in WEEK.items()}
        return json.dumps({
            "utc_offset_seconds": 14400,
            "timezone": "Asia/Dubai",
            "current": {"time": "2026-10-28T12:15", "temperature_2m": 31.1, "weather_code": 0},
            "daily": daily,
        })

    return http


class VipWeatherExampleTests(_ExampleCase):
    def setUp(self) -> None:
        super().setUp()
        self.workflow_id = self.register(load("vip-protection-weather"))

    def card_run(self, arguments, http) -> dict:
        with mock.patch.object(self.main, "_http_request", http):
            result = self.run_workflow(self.workflow_id, arguments if isinstance(arguments, str) else json.dumps(arguments))
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(result["metadata"]["outputFormat"], "json")
        return json.loads(result["output"])

    def test_dubai_today_matches_the_card(self) -> None:
        calls: list[str] = []
        run = self.card_run({"day": 0, "location": "Dubai"}, fake_week_forecast(calls))
        fetched_at = run.pop("fetchedAt")
        self.assertRegex(fetched_at, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}\+04:00$")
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
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0].startswith("https://api.open-meteo.com/v1/forecast?latitude=25.2048&longitude=55.2708"))
        self.assertIn("&current=temperature_2m,weather_code&", calls[0])
        self.assertIn("&timezone=Asia/Dubai&forecast_days=1", calls[0])

    def test_every_uae_preset_any_case_up_to_seven_days(self) -> None:
        calls: list[str] = []
        run = self.card_run({"day": 6, "location": "ras al KHAIMAH"}, fake_week_forecast(calls))
        self.assertEqual(run["payload"]["label"], "Ras Al Khaimah · forecast high")
        self.assertEqual(run["payload"]["value"], 32.2)
        self.assertEqual(
            run["payload"]["caption"],
            "Thunderstorm · low 26°C · wind to 28 km/h · Open-Meteo forecast for 2026-11-03",
        )
        self.assertIn("latitude=25.8007&longitude=55.9762", calls[0])
        self.assertTrue(calls[0].endswith("forecast_days=7"))
        for location in ("Abu Dhabi", "Sharjah", "Ajman", "Umm Al Quwain", "Fujairah", "Al Ain"):
            with self.subTest(location=location):
                self.assertEqual(
                    self.card_run({"day": 0, "location": location}, fake_week_forecast([]))["payload"]["label"],
                    f"{location} · forecast high",
                )

    def test_defaults_to_dubai_today(self) -> None:
        calls: list[str] = []
        for arguments in ("{}", ""):
            run = self.card_run(arguments, fake_week_forecast(calls))
            self.assertEqual(run["payload"]["label"], "Dubai · forecast high")
        self.assertTrue(all(url.endswith("forecast_days=1") for url in calls))

    def test_rejects_non_uae_locations_and_days_beyond_a_week_without_calling(self) -> None:
        calls: list[str] = []
        muscat = self.card_run({"day": 0, "location": "Muscat"}, fake_week_forecast(calls))
        self.assertEqual((muscat["status"], muscat["payload"], muscat["stale"]), ("error", None, True))
        self.assertIn("$.location: value 'muscat' not in enum", muscat["error"])
        too_far = self.card_run({"day": 7, "location": "Dubai"}, fake_week_forecast(calls))
        self.assertIn("$.day: value 7 > maximum 6", too_far["error"])
        negative = self.card_run({"day": -1, "location": "Dubai"}, fake_week_forecast(calls))
        self.assertIn("$.day: value -1 < minimum 0", negative["error"])
        self.assertEqual(calls, [])

    def test_base_url_comes_from_project_config(self) -> None:
        response = self.client.patch(
            "/projects/p_traffic", json={"configs": {"weatherApiBaseUrl": "https://meteo.mirror.internal/v1"}}, headers=OWNER
        )
        self.assertEqual(response.status_code, 200, response.text)
        calls: list[str] = []
        self.card_run({"day": 0, "location": "Dubai"}, fake_week_forecast(calls))
        self.assertTrue(calls[0].startswith("https://meteo.mirror.internal/v1/forecast?"), calls[0])

    def test_api_failure_returns_the_error_envelope(self) -> None:
        calls: list[str] = []
        run = self.card_run({"day": 0, "location": "Dubai"}, fake_week_forecast(calls, fail=True))
        self.assertEqual(run["status"], "error")
        self.assertTrue(run["error"].startswith("weather forecast failed: ApiCaller (api_forecast) failed:"), run["error"])
        self.assertTrue(run["fetchedAt"].endswith("+04:00"))
        self.assertEqual(len(calls), 3)  # retried per the node's retry policy


# --- Knowledge base files search (XP-17) ---


class KbSearchExampleTests(_ExampleCase):
    def setUp(self) -> None:
        super().setUp()
        for path in sorted((EXAMPLES / "knowledge").glob("*.md")):
            response = self.client.post(
                "/projects/p_traffic/knowledge",
                json={"name": path.name, "collection": "traffic", "content": path.read_text(encoding="utf-8"),
                      "contentType": "text/markdown"},
                headers=OWNER,
            )
            assert response.status_code == 200, response.text
        self.workflow_id = self.register(load("kb-files-search"))

    def search(self, run_input: str) -> dict:
        result = self.run_workflow(self.workflow_id, run_input)
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(result["metadata"]["outputFormat"], "json")
        return json.loads(result["output"])

    def test_json_request_returns_ranked_passages(self) -> None:
        found = self.search('{"query": "Which corridor had the most incidents in Q3?", "collection": "traffic", "topK": 2}')
        self.assertEqual((found["status"], found["collection"], found["count"], found["error"]), ("ok", "traffic", 2, None))
        top = found["results"][0]
        self.assertEqual(top["docName"], "traffic_incidents_q3_2026.md")
        self.assertEqual(top["passage"], top["chunkIndex"] + 1)
        self.assertIn("Sheikh Zayed Road (E11)", top["text"])
        self.assertGreater(top["score"], found["results"][1]["score"])
        self.assertRegex(found["searchedAt"], r"^\d{4}-\d{2}-\d{2}T.*\+00:00$")

    def test_plain_text_query_uses_the_project_default_collection(self) -> None:
        self.assertEqual(self.search("congestion index E311")["count"], 0)  # "default" collection is empty
        self.client.patch("/projects/p_traffic", json={"configs": {"knowledgeCollection": "traffic"}}, headers=OWNER)
        found = self.search("congestion index E311")
        self.assertEqual(found["collection"], "traffic")
        self.assertEqual(found["results"][0]["docName"], "congestion_index_oct_2026.md")
        self.assertLessEqual(found["count"], 5)  # default topK

    def test_no_matches_is_an_empty_result_not_an_error(self) -> None:
        found = self.search('{"query": "weather on Mars", "collection": "traffic"}')
        self.assertEqual((found["status"], found["count"], found["results"]), ("ok", 0, []))

    def test_invalid_requests_return_the_error_envelope(self) -> None:
        empty = self.search("")
        self.assertEqual((empty["status"], empty["count"], empty["results"]), ("error", 0, []))
        self.assertIn("$.query: length 0 < minLength 1", empty["error"])
        too_many = self.search('{"query": "incidents", "collection": "traffic", "topK": 50}')
        self.assertIn("$.topK: value 50 > maximum 20", too_many["error"])
        self.assertTrue(too_many["error"].startswith("knowledge search failed: SchemaValidate (chk_query) failed"))
