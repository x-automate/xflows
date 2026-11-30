"""VP-7: the Delegations Map node (TC-VP7-01 .. TC-VP7-11).

The page is built against the bundled borders and country table: pins land on
real countries, shading follows the passed scores, and every text the rows
carried reaches the page only through the JSON payload block.
"""

from __future__ import annotations

import json
import unittest

from xflows_engine import create_default_registry
from xflows_engine.context import NodeExecutionContext
from xflows_engine.delegations_map import (
    DelegationsMapError,
    build_map,
    pin_point,
    view_box,
)
from xflows_engine.executors.map import DelegationsMapExecutor

INFORM_CLASSES = [
    [2.0, "منخفض جداً", "0 - 2.0", "#FDE2C8"],
    [4.0, "منخفض", "2.1 - 4.0", "#FCC79A"],
    [6.0, "متوسط", "4.1 - 6.0", "#F9A85C"],
    [8.0, "مرتفع", "6.1 - 8.0", "#F7921E"],
    [10.0, "مرتفع جداً", "8.1 - 10.0", "#D97B1C"],
]


def build(**overrides: object) -> dict:
    request = {
        "data": [
            {"iso3": "ARE", "label": "1", "colour": "#00B050", "detail": ["الاسم", "الإمارات"]},
            {"iso3": "DEU", "label": "2", "colour": "#FFFFFF", "detail": ["الاسم", "ألمانيا"]},
        ],
        "shade": {"ARE": 1.5, "DEU": 6.4},
        "classes": INFORM_CLASSES,
    }
    request.update(overrides)
    return build_map(request)


class PinTests(unittest.TestCase):
    # TC-VP7-02
    def test_pins_land_on_the_bundled_countries(self) -> None:
        result = build()
        self.assertEqual(result["pins"], 2)
        self.assertEqual(result["placed"], ["ARE", "DEU"])
        self.assertIn('data-iso="ARE"', result["html"])
        x, y = pin_point("ARE")
        self.assertIn(f"{round(x, 1):g}", result["html"])

    def test_labels_collapse_into_ranges(self) -> None:
        result = build(
            data=[
                {"iso3": "DEU", "label": str(number), "colour": "#FFFFFF", "detail": []}
                for number in (1, 2, 3, 5, 9)
            ]
        )
        # Pins are drawn client-side from the payload, so the label lives there.
        self.assertIn('"label": "1-3,5,9"', result["html"])
        self.assertEqual(result["pins"], 1)

    def test_more_than_three_segments_stop_with_an_ellipsis(self) -> None:
        result = build(
            data=[
                {"iso3": "DEU", "label": str(number), "colour": "#FFFFFF", "detail": []}
                for number in (1, 3, 5, 7, 9)
            ]
        )
        self.assertIn('"label": "1,3,5…"', result["html"])

    def test_a_small_state_is_pinned_from_its_pin_point(self) -> None:
        x, y = pin_point("BHR")  # not drawn at 1:110m
        view_x, view_y, _w, _h = view_box()
        self.assertGreater(y, view_y)  # inside the frame
        self.assertLess(x, view_x + 1000)

    def test_an_unknown_code_is_listed_never_drawn(self) -> None:
        result = build(data=[{"iso3": "XYZ", "label": "", "colour": "", "detail": []}])
        self.assertEqual(result["pins"], 0)
        self.assertIn("XYZ", result["unplaced"])
        self.assertNotIn('data-iso="XYZ"', result["html"])
        self.assertIn("the map has no position for XYZ", result["html"])

    def test_a_pin_with_two_colours_takes_the_mixed_colour(self) -> None:
        result = build(
            data=[
                {"iso3": "DEU", "label": "1", "colour": "#00B050", "detail": []},
                {"iso3": "DEU", "label": "2", "colour": "#FF0000", "detail": []},
            ]
        )
        self.assertIn("#334155", result["html"])

    # TC-VP7-03
    def test_shading_follows_the_passed_scores(self) -> None:
        html = build()["html"]
        # ARE 1.5 → the first class; DEU 6.4 → the fourth (6.1 - 8.0).
        self.assertIn('data-iso="ARE" fill="#FDE2C8"', html)
        self.assertIn('data-iso="DEU" fill="#F7921E"', html)
        # A country with no score gets the no-data fill.
        self.assertIn('data-iso="FRA" fill="#E6E6E6"', html)

    # TC-VP7-04
    def test_without_scores_the_map_is_built_unshaded(self) -> None:
        html = build(shade=None)["html"]
        self.assertIn('data-iso="ARE" fill="#EFE6DC"', html)
        self.assertIn("تعذّر الحصول على درجات المخاطر", html)
        self.assertNotIn('class="band"', html)  # no legend

    def test_custom_classes(self) -> None:
        html = build(
            shade={"ARE": 1.0},
            classes=[[1.0, "low", "0-1", "#00FF00"], [10.0, "high", "1-10", "#FF0000"]],
        )["html"]
        self.assertIn('data-iso="ARE" fill="#00FF00"', html)
        # A pinned country with no score is still no-data, not the top class.
        self.assertIn('data-iso="DEU" fill="#E6E6E6"', html)

    # TC-VP7-01
    def test_the_page_is_self_contained(self) -> None:
        html = build()["html"]
        # No resource is fetched at open: no external scripts, styles or images.
        self.assertNotIn("<script src", html)
        self.assertNotIn("<link ", html)
        self.assertNotIn('src="http', html)
        self.assertNotIn('href="http', html)
        self.assertNotIn("url(http", html)
        self.assertNotIn("@import", html)
        self.assertTrue(html.startswith("<!doctype html>"))

    # TC-VP7-06
    def test_untrusted_text_stays_in_the_payload_block(self) -> None:
        html = build(
            data=[
                {
                    "iso3": "DEU",
                    "label": "1",
                    "colour": "#FFFFFF",
                    "detail": ["</script><img src=x onerror=alert(1)>", "اصطدام خلفي"],
                }
            ]
        )["html"]
        start = html.index('id="map-data"')
        end = html.index("</script>", start)
        payload, outside = html[start:end], html[:start] + html[end:]
        self.assertIn("<\\/script>", payload)  # the closing sequence is escaped
        self.assertNotIn("<img", outside)  # never outside the payload, never markup
        self.assertIn("اصطدام خلفي", payload)  # the real text travels intact

    # TC-VP7-07
    def test_arabic_rtl_labels(self) -> None:
        html = build()["html"]
        self.assertIn('dir="rtl"', html)
        self.assertIn('lang="ar"', html)

    def test_unplaced_entries_are_listed_on_the_page(self) -> None:
        html = build(unplaced=[{"name": "UNODC", "note": "an organisation"}])["html"]
        self.assertIn("UNODC", html)
        self.assertIn("an organisation", html)

    def test_bad_requests_fail_naming_the_field(self) -> None:
        cases = [
            {"data": None},
            {"data": []},
            {"data": "not json"},
            {"data": [{"iso3": "ARE"}]},  # wait: label/colour/detail optional; iso3 alone is fine
        ]
        for case in cases[:-1]:
            with self.subTest(case=case), self.assertRaises(DelegationsMapError):
                build(**case)
        with self.assertRaisesRegex(DelegationsMapError, 'data\\.0\\.iso3 must be a three-letter code'):
            build(data=[{"iso3": "Germany", "label": "1", "colour": "", "detail": []}])
        with self.assertRaisesRegex(DelegationsMapError, 'shade\\["ARE"\\] must be a number'):
            build(shade={"ARE": "high"})
        with self.assertRaisesRegex(DelegationsMapError, "at least two"):
            build(classes=[[10.0, "one", "0-10", "#fff"]])


class ExecutorTests(unittest.IsolatedAsyncioTestCase):
    # TC-VP7-08 / TC-VP7-11
    async def test_registered_and_saved_through_the_seam(self) -> None:
        stored: dict[str, object] = {}

        async def save_file(name: str, content: bytes, content_type: str) -> dict[str, object]:
            stored.update(name=name, content=content, content_type=content_type)
            return {"id": "file_map", "url": "/projects/p/files/file_map/content"}

        async def llm_chat(*args, **kwargs):
            return {"content": ""}

        async def http(method: str, url: str) -> str:
            return ""

        rows = json.dumps(
            [{"iso3": "ARE", "label": "1", "colour": "#00B050", "detail": ["name"]}],
            ensure_ascii=False,
        )
        node = {
            "id": "map",
            "componentId": "DelegationsMap",
            "params": {
                "data": rows,
                "shade": json.dumps({"ARE": 1.5}),
                "title": "خريطة الاختبار",
                "fileName": "delegations",
            },
        }
        result = await create_default_registry().dispatch(
            node=node,
            input_payload={"value": ""},
            context=NodeExecutionContext(
                run_id="run_1", trace_id=None, user_input="", llm_chat=llm_chat, http_request=http,
                runtime_config={}, save_file=save_file,
            ),
        )
        value = result["value"]
        self.assertEqual(value["fileName"], "delegations.html")
        self.assertEqual(value["mimeType"], "text/html")
        self.assertEqual(value["pins"], 1)
        self.assertEqual(value["url"], "/projects/p/files/file_map/content")
        self.assertEqual(stored["name"], "delegations.html")
        self.assertEqual(stored["content_type"], "text/html")
        self.assertIn("خريطة الاختبار", bytes(stored["content"]).decode("utf-8"))

    async def test_the_seam_is_required(self) -> None:
        async def llm_chat(*args, **kwargs):
            return {"content": ""}

        async def http(method: str, url: str) -> str:
            return ""

        with self.assertRaisesRegex(RuntimeError, "needs a save_file seam"):
            await DelegationsMapExecutor().execute(
                node={"id": "map", "componentId": "DelegationsMap", "params": {"data": []}},
                input_payload={"value": ""},
                context=NodeExecutionContext(
                    run_id="run_1", trace_id=None, user_input="", llm_chat=llm_chat, http_request=http,
                    runtime_config={},
                ),
            )

    async def test_base64_output(self) -> None:
        import base64

        async def llm_chat(*args, **kwargs):
            return {"content": ""}

        async def http(method: str, url: str) -> str:
            return ""

        result = await DelegationsMapExecutor().execute(
            node={
                "id": "map",
                "componentId": "DelegationsMap",
                "params": {"data": json.dumps([{"iso3": "ARE", "label": "1", "colour": "", "detail": []}]), "output": "base64"},
            },
            input_payload={"value": ""},
            context=NodeExecutionContext(
                run_id="run_1", trace_id=None, user_input="", llm_chat=llm_chat, http_request=http,
                runtime_config={},
            ),
        )
        decoded = base64.b64decode(result.value["base64"]).decode("utf-8")
        self.assertIn('data-iso="ARE"', decoded)


if __name__ == "__main__":
    unittest.main()
