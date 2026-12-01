"""VP-6: the countries helper (TC-VP6-01 .. TC-VP6-06).

The data is the vendored table: the names a conference attendance sheet
writes ("Korea ", "tajikstan", "UK - Bedfordshire Police", UNODC) resolve the
way sharedchat's delegates expect, and every ISO2 in the table has a bundled
flag.
"""

from __future__ import annotations

import unittest

from xflows_engine import countries
from xflows_engine.templating import TemplateScope, render_value


def scope(payload) -> TemplateScope:
    return TemplateScope(input_payload={"value": payload})


class ResolutionTests(unittest.TestCase):
    # TC-VP6-01
    def test_exact_resolution_english_arabic_and_alias(self) -> None:
        for text, iso3 in (
            ("Germany", "DEU"),
            ("Germany ", "DEU"),  # the sheet's trailing spaces
            ("ألمانيا", "DEU"),
            ("المانيا", "DEU"),  # an Arabic alias
            ("kingdom of bahrain", "BHR"),
        ):
            with self.subTest(text=text):
                found = countries.resolve_country(text)
                self.assertEqual(found["iso3"], iso3)
                self.assertEqual(found["method"], "exact")

    def test_case_and_folding_do_not_matter(self) -> None:
        found = countries.resolve_country("AUSTRALIA")
        self.assertEqual(found["iso3"], "AUS")
        # Hamza variants fold to the same name.
        self.assertEqual(countries.resolve_country("ايران")["iso3"], "IRN")

    # TC-VP6-02
    def test_part_of_a_compound_name(self) -> None:
        for text, iso3 in (
            ("UK - Bedfordshire Police", "GBR"),
            ("Iraq (Kurdistan)", "IRQ"),
            ("Australia - AFP", "AUS"),
        ):
            with self.subTest(text=text):
                found = countries.resolve_country(text)
                self.assertEqual(found["iso3"], iso3)
                self.assertEqual(found["method"], "part")

    # TC-VP6-03
    def test_a_typo_of_six_letters_resolves_as_closest(self) -> None:
        found = countries.resolve_country("tajikstan")
        self.assertEqual(found["iso3"], "TJK")
        self.assertEqual(found["method"], "closest")
        self.assertEqual(found["iso2"], "TJ")

    def test_a_short_or_distant_name_does_not_guess(self) -> None:
        # "Niger" is not a typo of "Nigeria": below the length floor.
        self.assertNotEqual(countries.resolve_country("Niger")["iso3"], "NGA")
        self.assertIsNone(countries.resolve_country("xyz"))

    # TC-VP6-04
    def test_organisations_and_unknowns_resolve_to_none(self) -> None:
        for text in ("UNODC", "AIRPOL", "ASEANAPOL", "the Arab Interior Ministers Council", "", None):
            with self.subTest(text=text):
                self.assertIsNone(countries.resolve_country(text))

    def test_the_resolution_carries_the_names(self) -> None:
        found = countries.resolve_country("Germany")
        self.assertEqual(found["name"], "Germany")
        self.assertEqual(found["nameAr"], "ألمانيا")


class FlagTests(unittest.TestCase):
    # TC-VP6-05
    def test_every_iso2_in_the_table_has_a_bundled_flag(self) -> None:
        for iso3, iso2 in countries._load()["iso2"].items():
            if iso3 == "XKX":  # Kosovo has no ISO code; the flag ships as XK anyway
                continue
            with self.subTest(iso3=iso3):
                data = countries.flag_bytes(iso2)
                self.assertTrue(data.startswith(b"\x89PNG"), iso2)

    def test_flag_by_iso3_through_the_helper(self) -> None:
        self.assertEqual(countries.iso2_of("ARE"), "AE")
        self.assertEqual(countries.flag_bytes(countries.iso2_of("DEU")), countries.flag_bytes("DE"))

    # TC-VP6-06
    def test_an_unknown_code_is_a_clear_error(self) -> None:
        with self.assertRaisesRegex(FileNotFoundError, "no bundled flag for 'ZZ'"):
            countries.flag_bytes("ZZ")


class PinPointTests(unittest.TestCase):
    def test_small_states_and_awkward_centroids_are_pinned(self) -> None:
        self.assertEqual(countries.pin_point("BHR"), (50.55, 26.05))
        self.assertEqual(countries.pin_point("SGP"), (103.82, 1.35))
        self.assertEqual(countries.pin_point("JPN"), (138.5, 36.2))
        self.assertIsNone(countries.pin_point("DEU"))  # the borders draw Germany well

    def test_uncoded_borders(self) -> None:
        self.assertEqual(countries.uncoded_feature_name("Somaliland"), "SOM")
        self.assertEqual(countries.uncoded_feature_name("N. Cyprus"), "CYP")
        self.assertIsNone(countries.uncoded_feature_name("Germany"))


class FilterTests(unittest.TestCase):
    """The template filter: {input.country|country}."""

    def test_the_filter_returns_the_resolution(self) -> None:
        found = render_value("{input|country}", scope("Germany"))
        self.assertEqual(
            found,
            {"iso3": "DEU", "iso2": "DE", "name": "Germany", "nameAr": "ألمانيا", "method": "exact"},
        )

    def test_organisations_and_empty_become_null(self) -> None:
        self.assertIsNone(render_value("{input|country}", scope("UNODC")))
        self.assertIsNone(render_value("{input|country}", scope("")))
        self.assertIsNone(render_value("{input|country}", scope(None)))

    def test_the_filter_chains_and_stays_a_literal_in_json(self) -> None:
        import json

        rendered = render_value('{"iso": "{input|country:iso3}", "code": "{input|country:iso2}"}', scope("tajikstan"))
        self.assertEqual(json.loads(rendered), {"iso": "TJK", "code": "TJ"})

    def test_an_unknown_country_field_fails_loudly(self) -> None:
        from xflows_engine.templating import TemplateError

        with self.assertRaisesRegex(TemplateError, r"\|country has no field 'flag'"):
            render_value("{input|country:flag}", scope("Germany"))

    def test_unknown_filter_names_fail_loudly(self) -> None:
        from xflows_engine.templating import TemplateError, render_text

        with self.assertRaisesRegex(TemplateError, "unknown filter 'countryx'"):
            render_text("{input|countryx}", scope("Germany"))


if __name__ == "__main__":
    unittest.main()
