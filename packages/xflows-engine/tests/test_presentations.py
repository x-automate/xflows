"""PowerPoint rendering against real files: what the deck contains, not what a fake returned."""

from __future__ import annotations

import base64
import io
import unittest
from typing import Any

try:
    from PIL import Image
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.dml import MSO_COLOR_TYPE
    from pptx.util import Inches, Pt
except ImportError:  # pragma: no cover - python-pptx is optional for the engine
    Presentation = None  # type: ignore[assignment]

from xflows_engine.executors.llm import _is_strict_compatible
from xflows_engine.presentations import (
    MAX_IMAGE_BYTES,
    PresentationService,
    inspect_presentation,
    render_presentation,
)


def deck_bytes(prs: Any) -> bytes:
    buffer = io.BytesIO()
    prs.save(buffer)
    return buffer.getvalue()


def open_deck(data: bytes) -> Any:
    return Presentation(io.BytesIO(data))


def png(width: int = 40, height: int = 40, color: str = "red") -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, "PNG")
    return buffer.getvalue()


def textbox(slide: Any, text: str, name: str, *, size: int = 18, rtl: bool = False) -> Any:
    shape = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(5), Inches(1))
    shape.name = name
    run = shape.text_frame.paragraphs[0].add_run()
    run.text = text
    run.font.size = Pt(size)
    run.font.name = "Bukra"
    run.font.color.rgb = RGBColor(0x12, 0x34, 0x56)
    if rtl:
        shape.text_frame.paragraphs[0]._p.get_or_add_pPr().set("rtl", "1")
    return shape


def tagged_template() -> bytes:
    """A template marked up with {{tags}}, one split across runs as PowerPoint does."""
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text = "Report for {{client}}"
    box = slide.shapes.add_textbox(Inches(1), Inches(2), Inches(5), Inches(1))
    paragraph = box.text_frame.paragraphs[0]
    paragraph.add_run().text = "Period: {{per"
    paragraph.add_run().text = "iod}} end"
    return deck_bytes(prs)


def sample_template() -> bytes:
    """A finished slide used as a template: sample text boxes and a table, no tags."""
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    textbox(slide, "Sergio Mattarella", "Guest Name", size=24, rtl=True)
    textbox(slide, "28/01/2026\n08:00PM".split("\n")[0], "Arrival")
    frame = slide.shapes.add_table(3, 3, Inches(1), Inches(3), Inches(6), Inches(1.2))
    frame.name = "Programme"
    table = frame.table
    for column, text in enumerate(["Item", "Time", "Date"]):
        table.cell(0, column).text = text
    table.cell(1, 0).text = "Visit"
    table.cell(1, 1).text = "10:00AM"
    table.cell(1, 2).text = "29/01/2026"
    table.cell(2, 0).text = "Meeting"
    table.cell(2, 1).text = "12:00PM"
    # The date is merged across both body rows, as in a real briefing slide.
    table.cell(1, 2).merge(table.cell(2, 2))
    slide.shapes.add_picture(io.BytesIO(png()), Inches(7), Inches(1), Inches(2), Inches(2)).name = "Portrait"
    return deck_bytes(prs)


def slide_texts(prs: Any) -> list[str]:
    texts = []
    for slide in prs.slides:
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False):
                texts.append(shape.text_frame.text)
    return texts


def shape_named(prs: Any, name: str, slide: int = 0) -> Any:
    return next(shape for shape in prs.slides[slide].shapes if shape.name == name)


@unittest.skipIf(Presentation is None, "python-pptx is not installed")
class InspectTests(unittest.TestCase):
    def test_tags_are_listed_when_the_template_has_them(self) -> None:
        info = inspect_presentation(tagged_template())
        self.assertEqual(info["fieldMode"], "tags")
        self.assertEqual(info["placeholders"], ["{{client}}", "{{period}}"])
        self.assertEqual([field["key"] for field in info["fields"]], ["client", "period"])
        self.assertIn("period", info["text"])

    def test_a_finished_deck_lists_its_text_and_tables(self) -> None:
        """The reported failure: a real template has no tags, so this used to be empty."""
        info = inspect_presentation(sample_template())
        self.assertEqual(info["fieldMode"], "shapes")
        self.assertEqual(info["placeholders"], [])
        kinds = {field["key"]: field["kind"] for field in info["fields"]}
        self.assertEqual(
            kinds,
            {
                "slide1.Guest_Name": "text",
                "slide1.Arrival": "text",
                "slide1.Programme": "table",
                "slide1.Portrait": "picture",
            },
        )
        self.assertIn('"Sergio Mattarella"', info["text"])
        self.assertIn("Item | Time | Date", info["text"])

    def test_fill_schema_is_accepted_by_strict_mode(self) -> None:
        for template in (tagged_template(), sample_template()):
            schema = inspect_presentation(template)["fillSchema"]
            self.assertTrue(_is_strict_compatible(schema), schema)
            self.assertEqual(set(schema["required"]), set(schema["properties"]))

    def test_pictures_are_not_for_the_model_to_write(self) -> None:
        schema = inspect_presentation(sample_template())["fillSchema"]
        self.assertNotIn("slide1.Portrait", schema["properties"])

    def test_decoration_and_footers_are_not_fields(self) -> None:
        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        slide.shapes.add_shape(1, Inches(1), Inches(1), Inches(1), Inches(1))  # an empty rectangle
        textbox(slide, "Real text", "Body")
        keys = [field["key"] for field in inspect_presentation(deck_bytes(prs))["fields"]]
        self.assertEqual(keys, ["slide1.Body"])

    def test_same_named_shapes_get_distinct_keys(self) -> None:
        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        textbox(slide, "One", "TextBox")
        textbox(slide, "Two", "TextBox")
        keys = [field["key"] for field in inspect_presentation(deck_bytes(prs))["fields"]]
        self.assertEqual(len(set(keys)), 2)

    def test_shapes_inside_groups_are_found(self) -> None:
        prs = Presentation()
        group = prs.slides.add_slide(prs.slide_layouts[6]).shapes.add_group_shape()
        inner = group.shapes.add_textbox(Inches(1), Inches(1), Inches(3), Inches(1))
        inner.name = "Inner"
        inner.text_frame.text = "In a group"
        keys = [field["key"] for field in inspect_presentation(deck_bytes(prs))["fields"]]
        self.assertEqual(keys, ["slide1.Inner"])

    def test_max_slides_limits_the_description(self) -> None:
        prs = Presentation()
        for index in range(3):
            textbox(prs.slides.add_slide(prs.slide_layouts[6]), f"Slide {index}", "Body")
        info = inspect_presentation(deck_bytes(prs), max_slides=2)
        self.assertTrue(info["truncated"])
        self.assertEqual(info["slideCount"], 3)
        self.assertEqual([field["key"] for field in info["fields"]], ["slide1.Body", "slide2.Body"])

    def test_field_mode_all_lists_tags_and_shapes(self) -> None:
        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        textbox(slide, "Hello {{name}}", "Greeting")
        textbox(slide, "Sample", "Other")
        info = inspect_presentation(deck_bytes(prs), field_mode="all")
        kinds = sorted(field["kind"] for field in info["fields"])
        # The shape holding the tag is filled through its tag, not listed twice.
        self.assertEqual(kinds, ["tag", "text"])

    def test_a_potx_template_is_accepted(self) -> None:
        import zipfile

        original = deck_bytes(Presentation())
        output = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(original)) as source, zipfile.ZipFile(output, "w") as target:
            for item in source.infolist():
                content = source.read(item.filename)
                if item.filename == "[Content_Types].xml":
                    content = content.replace(b"presentation.main+xml", b"template.main+xml")
                target.writestr(item, content)
        self.assertEqual(inspect_presentation(output.getvalue())["slideCount"], 0)

    def test_not_a_powerpoint_file_is_a_clear_error(self) -> None:
        with self.assertRaisesRegex(ValueError, "not a PowerPoint file"):
            inspect_presentation(b"plain text, not a package")


@unittest.skipIf(Presentation is None, "python-pptx is not installed")
class FillTests(unittest.TestCase):
    def fill(self, template: bytes, data: Any, **request: Any) -> tuple[Any, dict[str, Any]]:
        content, report = render_presentation({"mode": "fill_template", "data": data, **request}, template)
        return open_deck(content), report

    def test_tags_fill_even_when_split_across_runs(self) -> None:
        prs, report = self.fill(tagged_template(), {"client": "ACME", "period": "Q3"})
        self.assertIn("Report for ACME", slide_texts(prs))
        self.assertIn("Period: Q3 end", slide_texts(prs))
        self.assertEqual(report["unfilled"], [])

    def test_tag_keys_tolerate_braces_and_case(self) -> None:
        """An LLM given "{{client}}" often returns the braces in the key."""
        prs, _ = self.fill(tagged_template(), {"{{client}}": "ACME", "PERIOD": "Q3"})
        self.assertIn("Report for ACME", slide_texts(prs))
        self.assertIn("Period: Q3 end", slide_texts(prs))

    def test_tags_resolve_dotted_paths(self) -> None:
        prs, _ = self.fill(tagged_template(), {"client": "ACME", "period": {"name": "x"}}, onMissing="keep")
        self.assertIn("Report for ACME", slide_texts(prs))
        prs = self.fill_with_path()
        self.assertIn("Hello Ada", slide_texts(prs))

    def fill_with_path(self) -> Any:
        prs = Presentation()
        textbox(prs.slides.add_slide(prs.slide_layouts[6]), "Hello {{person.name}}", "Greeting")
        return self.fill(deck_bytes(prs), {"person": {"name": "Ada"}})[0]

    def test_tags_inside_table_cells_and_notes_fill(self) -> None:
        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        table = slide.shapes.add_table(1, 1, Inches(1), Inches(1), Inches(3), Inches(1)).table
        table.cell(0, 0).text = "Cell {{value}}"
        slide.notes_slide.notes_text_frame.text = "Note {{value}}"
        filled, _ = self.fill(deck_bytes(prs), {"value": "X"})
        filled_slide = filled.slides[0]
        self.assertEqual(next(s for s in filled_slide.shapes if s.has_table).table.cell(0, 0).text, "Cell X")
        self.assertEqual(filled_slide.notes_slide.notes_text_frame.text, "Note X")

    def test_a_tag_alone_in_its_paragraph_becomes_a_list(self) -> None:
        prs = Presentation()
        textbox(prs.slides.add_slide(prs.slide_layouts[6]), "{{points}}", "List")
        filled, _ = self.fill(deck_bytes(prs), {"points": ["one", "two", "three"]})
        self.assertEqual(shape_named(filled, "List").text_frame.text, "one\ntwo\nthree")

    def test_a_tag_within_a_sentence_joins_a_list(self) -> None:
        prs = Presentation()
        textbox(prs.slides.add_slide(prs.slide_layouts[6]), "Items: {{points}}.", "Line")
        filled, _ = self.fill(deck_bytes(prs), {"points": ["one", "two"]})
        self.assertEqual(shape_named(filled, "Line").text_frame.text, "Items: one, two.")

    def test_unfilled_tags_fail_by_default(self) -> None:
        with self.assertRaisesRegex(ValueError, r"unfilled tags: \{\{period\}\}"):
            self.fill(tagged_template(), {"client": "ACME"})

    def test_on_missing_keep_and_blank(self) -> None:
        prs, report = self.fill(tagged_template(), {"client": "ACME"}, onMissing="keep")
        self.assertEqual(report["unfilled"], ["period"])
        self.assertIn("Period: {{period}} end", slide_texts(prs))
        prs, _ = self.fill(tagged_template(), {"client": "ACME"}, onMissing="blank")
        self.assertIn("Period:  end", slide_texts(prs))

    def test_a_fill_that_changes_nothing_fails(self) -> None:
        """The reported failure: the sample deck came back unchanged and the run succeeded."""
        with self.assertRaisesRegex(ValueError, "nothing was filled.*wrong_key.*slide1.Guest_Name"):
            self.fill(sample_template(), {"wrong_key": "x"})
        with self.assertRaisesRegex(ValueError, "nothing was filled"):
            self.fill(sample_template(), {})

    def test_text_data_is_refused_for_a_fill(self) -> None:
        with self.assertRaisesRegex(ValueError, "JSON object of field to value"):
            self.fill(sample_template(), "just text")

    def test_fields_replace_sample_text_and_keep_formatting(self) -> None:
        prs, report = self.fill(sample_template(), {"slide1.Guest_Name": "إيمانويل ماكرون"})
        shape = shape_named(prs, "Guest Name")
        self.assertEqual(shape.text_frame.text, "إيمانويل ماكرون")
        run = shape.text_frame.paragraphs[0].runs[0]
        self.assertEqual(run.font.size, Pt(24))
        self.assertEqual(run.font.name, "Bukra")
        self.assertEqual(run.font.color.rgb, RGBColor(0x12, 0x34, 0x56))
        self.assertEqual(shape.text_frame.paragraphs[0]._p.pPr.get("rtl"), "1")
        self.assertEqual(report["filled"], ["slide1.Guest_Name"])

    def test_field_not_in_data_is_left_alone(self) -> None:
        prs, _ = self.fill(sample_template(), {"slide1.Guest_Name": "New"})
        self.assertEqual(shape_named(prs, "Arrival").text_frame.text, "28/01/2026")

    def test_lines_become_paragraphs_with_the_same_formatting(self) -> None:
        prs, _ = self.fill(sample_template(), {"slide1.Arrival": "10/02/2026\n09:15AM\nGate 3"})
        frame = shape_named(prs, "Arrival").text_frame
        self.assertEqual(frame.text, "10/02/2026\n09:15AM\nGate 3")
        for paragraph in frame.paragraphs:
            self.assertEqual(paragraph.runs[0].font.size, Pt(18))

    def test_empty_string_blanks_a_field(self) -> None:
        prs, _ = self.fill(sample_template(), {"slide1.Arrival": ""})
        self.assertEqual(shape_named(prs, "Arrival").text_frame.text, "")

    def test_multiple_runs_collapse_to_the_first_format(self) -> None:
        prs = Presentation()
        shape = prs.slides.add_slide(prs.slide_layouts[6]).shapes.add_textbox(0, 0, Inches(4), Inches(1))
        shape.name = "Mixed"
        paragraph = shape.text_frame.paragraphs[0]
        first = paragraph.add_run()
        first.text = "Bold part "
        first.font.bold = True
        paragraph.add_run().text = "plain part"
        filled, _ = self.fill(deck_bytes(prs), {"slide1.Mixed": "New text"})
        runs = shape_named(filled, "Mixed").text_frame.paragraphs[0].runs
        self.assertEqual([run.text for run in runs], ["New text"])
        self.assertTrue(runs[0].font.bold)

    def test_control_characters_do_not_corrupt_the_file(self) -> None:
        prs, _ = self.fill(sample_template(), {"slide1.Arrival": "before\x01after"})
        self.assertIn("before", shape_named(prs, "Arrival").text_frame.text)

    def test_table_rows_grow_keep_header_and_clear_merges(self) -> None:
        rows = [[f"Item {i}", f"{i}:00", f"0{i}/01/2026"] for i in range(1, 5)]
        prs, _ = self.fill(sample_template(), {"slide1.Programme": rows})
        table = shape_named(prs, "Programme").table
        self.assertEqual([cell.text for cell in table.rows[0].cells], ["Item", "Time", "Date"])
        self.assertEqual(len(table.rows), 5)
        self.assertEqual([cell.text for cell in table.rows[4].cells], rows[3])
        for tr in table._tbl.tr_lst:
            for tc in tr.tc_lst:
                self.assertIsNone(tc.get("rowSpan"))
                self.assertIsNone(tc.get("vMerge"))

    def test_table_rows_shrink(self) -> None:
        prs, _ = self.fill(sample_template(), {"slide1.Programme": [["Only", "1", "2"]]})
        self.assertEqual(len(shape_named(prs, "Programme").table.rows), 2)

    def test_table_accepts_rows_as_objects(self) -> None:
        prs, _ = self.fill(sample_template(), {"slide1.Programme": [{"Item": "A", "Time": "B", "Date": "C"}]})
        self.assertEqual([c.text for c in shape_named(prs, "Programme").table.rows[1].cells], ["A", "B", "C"])

    def test_table_with_a_scalar_value_is_an_error(self) -> None:
        with self.assertRaisesRegex(ValueError, "must be a list of rows"):
            self.fill(sample_template(), {"slide1.Programme": "not rows"})

    def test_many_rows_shrink_to_stay_on_the_slide(self) -> None:
        rows = [[f"Item {i}", "1", "2"] for i in range(5)]
        prs, _ = self.fill(sample_template(), {"slide1.Programme": rows})
        shape = shape_named(prs, "Programme")
        self.assertLessEqual(shape.top + shape.height, prs.slide_height)

    def test_placeholder_map_fills_without_an_llm(self) -> None:
        data = {"customer": {"name": "ACME"}, "when": "Q3"}
        prs, _ = self.fill(tagged_template(), data, placeholderMap={"{{client}}": "customer.name", "period": "when"})
        self.assertIn("Report for ACME", slide_texts(prs))
        self.assertIn("Period: Q3 end", slide_texts(prs))

    def test_title_param_fills_title_tag_unless_data_does(self) -> None:
        prs = Presentation()
        textbox(prs.slides.add_slide(prs.slide_layouts[6]), "{{title}}", "Heading")
        filled, _ = self.fill(deck_bytes(prs), {}, title="From param")
        self.assertEqual(shape_named(filled, "Heading").text_frame.text, "From param")
        filled, _ = self.fill(deck_bytes(prs), {"title": "From data"}, title="From param")
        self.assertEqual(shape_named(filled, "Heading").text_frame.text, "From data")

    def test_picture_is_replaced_keeping_position_and_size(self) -> None:
        template = sample_template()
        before = shape_named(open_deck(template), "Portrait")
        content, report = render_presentation(
            {"mode": "fill_template", "data": {}}, template, {"slide1.Portrait": png(120, 40, "blue")}
        )
        after = shape_named(open_deck(content), "Portrait")
        self.assertEqual((after.left, after.top, after.width, after.height), (before.left, before.top, before.width, before.height))
        self.assertNotEqual(after.image.sha1, before.image.sha1)
        # A wide picture in a square frame is cropped, not squashed.
        self.assertAlmostEqual(after.crop_left, 1 / 3, places=2)
        self.assertEqual(after.crop_top, 0)
        self.assertEqual(report["picturesKept"], [])

    def test_a_picture_left_out_is_reported(self) -> None:
        _, report = self.fill(sample_template(), {"slide1.Guest_Name": "New"})
        self.assertEqual(report["picturesKept"], ["slide1.Portrait"])

    def test_an_unreadable_image_is_a_clear_error(self) -> None:
        with self.assertRaisesRegex(ValueError, "slide1.Portrait: the supplied image"):
            render_presentation(
                {"mode": "fill_template", "data": {}}, sample_template(), {"slide1.Portrait": b"not an image"}
            )

    def test_fill_needs_a_template(self) -> None:
        with self.assertRaisesRegex(ValueError, "needs a template"):
            render_presentation({"mode": "fill_template", "data": {"a": 1}}, None)

    def test_fill_of_a_template_without_slides_points_at_hybrid(self) -> None:
        with self.assertRaisesRegex(ValueError, "no slides to fill.*hybrid"):
            render_presentation({"mode": "fill_template", "data": {"a": 1}}, deck_bytes(Presentation()))


@unittest.skipIf(Presentation is None, "python-pptx is not installed")
class GenerateTests(unittest.TestCase):
    def generate(self, **request: Any) -> Any:
        content, report = render_presentation({"mode": "generate", **request}, None)
        self.assertEqual(report["slideCount"], len(open_deck(content).slides))
        return open_deck(content)

    def test_generated_deck_is_never_empty(self) -> None:
        """The reported failure: title and data gave a 0-slide deck that "succeeded"."""
        prs = self.generate(title="My report", subtitle="Q3", data={"revenue": 10, "cost": 4})
        texts = slide_texts(prs)
        self.assertEqual(len(prs.slides), 2)
        self.assertIn("My report", texts)
        self.assertIn("Q3", texts)
        self.assertTrue(any("Revenue: 10" in text for text in texts))

    def test_plain_text_becomes_slides(self) -> None:
        prs = self.generate(title="Notes", data="First point.\nSecond point.")
        self.assertTrue(any("First point." in text and "Second point." in text for text in slide_texts(prs)))

    def test_long_text_spreads_over_slides(self) -> None:
        prs = self.generate(title="Notes", data="\n".join(f"Point {i}" for i in range(13)))
        self.assertEqual(len(prs.slides), 4)  # cover + 3 of 6, 6, 1

    def test_a_slide_spec_is_used(self) -> None:
        slides = [
            {"title": "One", "bullets": ["a", {"text": "b", "level": 1}], "notes": "speak"},
            {"title": "Two", "table": {"headers": ["H1", "H2"], "rows": [["x", "y"]]}},
        ]
        prs = self.generate(title="Deck", slides=slides, includeSummarySlide=False)
        self.assertEqual(len(prs.slides), 3)
        one, two = prs.slides[1], prs.slides[2]
        self.assertEqual(one.shapes.title.text, "One")
        self.assertEqual(one.notes_slide.notes_text_frame.text, "speak")
        body = next(s for s in one.placeholders if s.placeholder_format.idx == 1)
        self.assertEqual([p.level for p in body.text_frame.paragraphs], [0, 1])
        table = next(s for s in two.shapes if s.has_table).table
        self.assertEqual(table.cell(1, 1).text, "y")

    def test_slides_inside_data_are_used(self) -> None:
        prs = self.generate(data={"slides": [{"title": "Inside", "bullets": ["x"]}]}, includeSummarySlide=False)
        self.assertIn("Inside", slide_texts(prs))

    def test_records_become_a_table(self) -> None:
        prs = self.generate(title="Rows", data=[{"a": 1, "b": 2}, {"a": 3, "b": 4}])
        table = next(s for s in prs.slides[1].shapes if s.has_table).table
        self.assertEqual([c.text for c in table.rows[2].cells], ["3", "4"])

    def test_summary_slide_follows_the_cover(self) -> None:
        slides = [{"title": "One", "bullets": ["a"]}, {"title": "Two", "bullets": ["b"]}]
        prs = self.generate(title="Deck", slides=slides, includeSummarySlide=True, summaryTitle="Agenda")
        self.assertEqual(len(prs.slides), 4)
        summary = prs.slides[1]
        self.assertEqual(summary.shapes.title.text, "Agenda")
        self.assertIn("One", slide_texts(prs)[2])

    def test_theme_colours_titles(self) -> None:
        prs = self.generate(title="Deck", data="Text.", theme="corporate", includeSummarySlide=False)
        run = prs.slides[0].shapes.title.text_frame.paragraphs[0].runs[0]
        self.assertEqual(run.font.color.rgb, RGBColor(0x1F, 0x3A, 0x5F))

    def test_generated_decks_are_widescreen(self) -> None:
        prs = self.generate(title="Deck", data="Text.")
        self.assertAlmostEqual(prs.slide_width / prs.slide_height, 16 / 9, places=2)

    def test_nothing_to_show_is_an_error_not_an_empty_deck(self) -> None:
        # The cover alone is still a slide; without a template this cannot be empty.
        prs = self.generate(title="Only a title", data=None)
        self.assertEqual(len(prs.slides), 1)

    def test_empty_placeholders_are_removed(self) -> None:
        prs = self.generate(title="Deck", data=None)
        self.assertEqual([p.placeholder_format.type for p in prs.slides[0].placeholders if not p.text_frame.text], [])

    def test_hybrid_fills_and_appends_using_template_layouts(self) -> None:
        content, report = render_presentation(
            {
                "mode": "hybrid",
                "data": {"client": "ACME", "period": "Q3"},
                "slides": [{"title": "Added", "bullets": ["x"], "layout": "Title and Content"}],
                "includeSummarySlide": False,
            },
            tagged_template(),
        )
        prs = open_deck(content)
        self.assertEqual(len(prs.slides), 2)
        self.assertIn("Report for ACME", slide_texts(prs))
        self.assertIn("Added", slide_texts(prs))
        self.assertEqual(prs.slides[1].slide_layout.name, "Title and Content")
        self.assertEqual(report["unfilled"], [])


def biography_template() -> bytes:
    """A brief-shaped template: a biography panel with the department's own
    emphasis (a brand-green run inside dark text) and a facts box."""
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    biography = slide.shapes.add_textbox(Inches(6), Inches(1), Inches(4), Inches(3))
    biography.name = "Biography"
    paragraph = biography.text_frame.paragraphs[0]
    for text, colour in (
        ("The director has served ", RGBColor(0x22, 0x22, 0x22)),
        ("for ten years", RGBColor(0x02, 0x85, 0x56)),
        (" in the post.", RGBColor(0x22, 0x22, 0x22)),
    ):
        run = paragraph.add_run()
        run.text = text
        run.font.size = Pt(12)
        run.font.name = "Bukra"
        run.font.color.rgb = colour
    textbox(slide, "16 / 11 / 2026", "Arrival")
    return deck_bytes(prs)


def run_colours(runs: Any) -> list[str]:
    colours = []
    for run in runs:
        colour = run.font.color
        colours.append(str(colour.rgb) if colour.type is not None and colour.type == MSO_COLOR_TYPE.RGB else "")
    return colours


@unittest.skipIf(Presentation is None, "python-pptx is not installed")
class RequiredAndEmphasisTests(unittest.TestCase):
    def fill(self, data: Any, **request: Any) -> tuple[Any, dict[str, Any]]:
        content, report = render_presentation(
            {"mode": "fill_template", "data": data, **request}, biography_template()
        )
        return open_deck(content), report

    # TC-VP4-01
    def test_a_required_field_with_no_value_refuses_the_build(self) -> None:
        with self.assertRaisesRegex(ValueError, r"required field\(s\) have no value: slide1.Arrival"):
            render_presentation(
                {
                    "mode": "fill_template",
                    "data": {"slide1.Biography": "A director."},
                    "required": ["slide1.Arrival", "slide1.Biography"],
                },
                biography_template(),
            )
        # A field filled through its emphasis wrapper counts as filled.
        _prs, report = self.fill(
            {"slide1.Biography": {"value": "A director."}, "slide1.Arrival": "16 / 11 / 2026"},
            required=["slide1.Arrival", "slide1.Biography"],
        )
        self.assertEqual(report["warnings"], [])

    def test_required_names_an_unknown_field_loudly(self) -> None:
        with self.assertRaisesRegex(ValueError, r"slide1.Nope \(fields: slide1.Arrival"):
            self.fill({"slide1.Biography": "A."}, required=["slide1.Nope"])

    def test_without_required_the_old_behaviour_stands(self) -> None:
        prs, _report = self.fill({"slide1.Biography": "A director."})
        self.assertIn("A director.", slide_texts(prs))  # Arrival left as sample, no error

    # TC-VP4-02
    def test_emphasis_takes_the_templates_own_colour(self) -> None:
        prs, report = self.fill(
            {
                "slide1.Biography": {
                    "value": "The director has served for ten years in the post.",
                    "emphasis": ["ten years"],
                }
            }
        )
        runs = shape_named(prs, "Biography").text_frame.paragraphs[0].runs
        self.assertEqual(
            [run.text for run in runs if str(run.font.color.rgb) == "028556"], ["ten years"]
        )
        self.assertTrue(any(run.text == "The director has served for " for run in runs))
        self.assertEqual(report["warnings"], [])

    # TC-VP4-03
    def test_an_explicit_colour_overrides_the_templates(self) -> None:
        prs, _report = self.fill(
            {
                "slide1.Biography": {
                    "value": "The director has served for ten years in the post.",
                    "emphasis": ["ten years"],
                    "colour": "FF0000",
                }
            }
        )
        runs = shape_named(prs, "Biography").text_frame.paragraphs[0].runs
        self.assertEqual([run.text for run in runs if str(run.font.color.rgb) == "FF0000"], ["ten years"])

    def test_a_bad_colour_is_a_clear_error(self) -> None:
        with self.assertRaisesRegex(ValueError, "not a hex colour"):
            self.fill(
                {"slide1.Biography": {"value": "A.", "emphasis": ["A."], "colour": "green"}}
            )

    # TC-VP4-04
    def test_a_phrase_that_does_not_occur_is_reported_unapplied(self) -> None:
        prs, report = self.fill(
            {
                "slide1.Biography": {
                    "value": "The director has served for ten years in the post.",
                    "emphasis": ["a decade"],
                }
            }
        )
        self.assertIn("Biography: the emphasis phrase 'a decade' does not occur", " ".join(report["warnings"]))
        self.assertIn("for ten years", slide_texts(prs)[0])

    def test_no_template_colour_and_no_param_says_so(self) -> None:
        prs0 = Presentation()
        slide = prs0.slides.add_slide(prs0.slide_layouts[6])
        textbox(slide, "Sample biography", "Bio")
        _prs, report = render_presentation(
            {"mode": "fill_template", "data": {"slide1.Bio": {"value": "A biography.", "emphasis": ["ten years"]}}},
            deck_bytes(prs0),
        )
        self.assertTrue(any("no emphasis colour" in warning for warning in report["warnings"]))
        self.assertTrue(any("ten years" in warning for warning in report["warnings"]))

    # TC-VP4-05
    def test_split_runs_keep_the_templates_formatting(self) -> None:
        prs, _report = self.fill(
            {
                "slide1.Biography": {
                    "value": 'The director has "served" for ten years, in the post.',
                    "emphasis": ["served", "ten years"],
                }
            }
        )
        runs = shape_named(prs, "Biography").text_frame.paragraphs[0].runs
        coloured = [run for run in runs if str(run.font.color.rgb) == "028556"]
        self.assertEqual([run.text for run in coloured], ["served", "ten years"])
        for run in coloured:
            self.assertEqual(run.font.name, "Bukra")
            self.assertEqual(run.font.size, Pt(12))
        self.assertEqual(run_colours(runs)[0], "222222")  # the lead keeps its colour

    def test_a_phrase_is_applied_at_its_first_occurrence(self) -> None:
        prs, report = self.fill(
            {
                "slide1.Biography": {
                    "value": "Ten years passed, then ten more. The first ten years counted.",
                    "emphasis": ["ten years"],
                }
            }
        )
        runs = shape_named(prs, "Biography").text_frame.paragraphs[0].runs
        self.assertEqual(
            [run.text for run in runs if str(run.font.color.rgb) == "028556"], ["ten years"]
        )
        self.assertEqual(report["warnings"], [])


def participants_template() -> bytes:
    """A list slide (header + 13 body rows) and a summary slide, as the department's has."""
    prs = Presentation()
    list_slide = prs.slides.add_slide(prs.slide_layouts[6])
    frame = list_slide.shapes.add_table(14, 3, Inches(0.5), Inches(1), Inches(9), Inches(5))
    frame.name = "Delegations"
    table = frame.table
    for column, text in enumerate(["م", "الدولة", "الحالة"]):
        table.cell(0, column).text = text
    for row in range(1, 14):
        table.cell(row, 0).text = str(row)
        for run in table.cell(row, 1).text_frame.paragraphs[0].runs or [table.cell(row, 1).text_frame.paragraphs[0].add_run()]:
            run.font.size = Pt(8)
            run.font.name = "Bukra"
    summary_slide = prs.slides.add_slide(prs.slide_layouts[6])
    summary = summary_slide.shapes.add_table(2, 2, Inches(1), Inches(1), Inches(4), Inches(1))
    summary.name = "Summary"
    summary.table.cell(0, 0).text = "لم يصل"
    summary.table.cell(0, 1).text = "عدد"
    return deck_bytes(prs)


def rows(count: int, *, long_position: bool = False) -> list[list[str]]:
    result = []
    for index in range(count):
        country = f"Country {index + 1}"
        if long_position and index == 0:
            country = (
                "A country whose delegation head carries an unusually long compound title that "
                "certainly cannot fit on a single line of this table at the template's own size"
            )
        result.append([None, country, "لم يصل"])  # None: startNumber writes the م column
    return result


@unittest.skipIf(Presentation is None, "python-pptx is not installed")
class ListSlideTests(unittest.TestCase):
    def fill(self, data: Any, **request: Any) -> tuple[Any, dict[str, Any]]:
        content, report = render_presentation(
            {"mode": "fill_template", "data": data, **request}, participants_template()
        )
        return open_deck(content), report

    # TC-VP2-01
    def test_30_rows_become_three_slides_of_13_13_4(self) -> None:
        prs, report = self.fill(
            {"slide1.Delegations": {"paginate": 13, "rows": rows(30), "startNumber": 1}}
        )
        self.assertEqual(len(prs.slides), 4)  # 3 list pages + the summary
        self.assertEqual(report["pages"], 3)
        tables = [next(s for s in slide.shapes if s.has_table) for slide in list(prs.slides)[:3]]
        counts = [len(t.table.rows) - 1 for t in tables]
        self.assertEqual(counts, [13, 13, 13])  # the last page keeps blank numbered rows
        # The م column continues across pages.
        self.assertEqual(tables[0].table.cell(1, 0).text, "1")
        self.assertEqual(tables[1].table.cell(1, 0).text, "14")
        self.assertEqual(tables[2].table.cell(1, 0).text, "27")
        self.assertEqual(tables[2].table.cell(4, 0).text, "30")
        self.assertEqual(tables[2].table.cell(5, 0).text, "31")  # blank but numbered
        self.assertEqual(tables[2].table.cell(5, 1).text, "")
        self.assertEqual(tables[2].table.cell(13, 0).text, "39")
        # The summary slide moved to the end and kept its own fill.
        self.assertEqual(next(s for s in prs.slides[3].shapes if s.has_table).name, "Summary")

    # TC-VP2-02
    def test_the_last_page_keeps_blank_numbered_rows(self) -> None:
        prs, _report = self.fill(
            {"slide1.Delegations": {"paginate": 13, "rows": rows(14), "startNumber": 1}}
        )
        last = next(s for s in prs.slides[1].shapes if s.has_table).table
        self.assertEqual(len(last.rows) - 1, 13)  # 1 real row + 12 blank, as the template holds
        self.assertEqual(last.cell(1, 0).text, "14")
        self.assertEqual(last.cell(2, 0).text, "15")
        self.assertEqual(last.cell(13, 0).text, "26")
        self.assertEqual(last.cell(2, 1).text, "")  # the blank rows carry no country

    # TC-VP2-03
    def test_a_long_cell_steps_down_so_its_row_keeps_the_template_height(self) -> None:
        prs, _report = self.fill(
            {"slide1.Delegations": {"paginate": 13, "rows": rows(2, long_position=True), "startNumber": 1}}
        )
        table = next(s for s in prs.slides[0].shapes if s.has_table).table
        run = table.cell(1, 1).text_frame.paragraphs[0].runs[0]
        self.assertLess(run.font.size.pt, 8.0)
        self.assertGreaterEqual(run.font.size.pt, 6.0)
        plain = table.cell(2, 1).text_frame.paragraphs[0].runs[0]
        self.assertEqual(plain.font.size.pt, 8.0)  # a short cell keeps the template's size
        heights = [row.height for row in list(table.rows)[1:]]
        self.assertEqual(len(set(heights)), 1)  # every row stayed at the template's height

    # TC-VP2-04
    def test_an_oversized_row_still_gets_a_page(self) -> None:
        very_long = ["x" * 400] * 3
        prs, report = self.fill({"slide1.Delegations": {"paginate": 13, "rows": [very_long], "startNumber": 1}})
        self.assertEqual(report["pages"], 1)
        self.assertEqual(len(prs.slides), 2)  # the row's own page + the summary
        table = next(s for s in prs.slides[0].shapes if s.has_table).table
        # The row was never dropped, and the last page's blanks only fill while they fit.
        self.assertIn("xxxx", table.cell(1, 1).text)
        self.assertEqual(table.cell(1, 0).text, "1")
        self.assertEqual(table.cell(2, 0).text, "2")
        self.assertEqual(table.cell(2, 1).text, "")
        self.assertLessEqual(len(table.rows) - 1, 13)

    # TC-VP2-05
    def test_a_picture_on_the_list_slide_refuses_the_clone(self) -> None:
        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        frame = slide.shapes.add_table(3, 1, Inches(1), Inches(1), Inches(4), Inches(1))
        frame.name = "Delegations"
        slide.shapes.add_picture(io.BytesIO(png()), Inches(6), Inches(1), Inches(1), Inches(1))
        with self.assertRaisesRegex(ValueError, "pictures or links"):
            render_presentation(
                {"mode": "fill_template", "data": {"slide1.Delegations": {"paginate": 1, "rows": [["a"]], "startNumber": 1}}},
                deck_bytes(prs),
            )

    # TC-VP2-06
    def test_bad_specs_fail_naming_the_field(self) -> None:
        cases = [
            {"paginate": 13, "rows": "not a list", "startNumber": 1},
            {"paginate": 0, "rows": rows(2), "startNumber": 1},
            {"paginate": True, "rows": rows(2), "startNumber": 1},
            {"paginate": 14, "rows": rows(2), "startNumber": 1},  # the table holds 13 body rows
            {"rows": rows(2), "startNumber": 1},  # no paginate
            {"paginate": 13, "rows": rows(2), "startNumber": "one"},
            {"paginate": 13, "rows": [], "startNumber": 1},
        ]
        for spec in cases:
            with self.subTest(spec=spec), self.assertRaisesRegex(ValueError, "slide1.Delegations"):
                self.fill({"slide1.Delegations": spec})

    # TC-VP2-07
    def test_filled_cells_keep_the_templates_formatting(self) -> None:
        prs, _report = self.fill(
            {"slide1.Delegations": {"paginate": 13, "rows": rows(1), "startNumber": 1}}
        )
        table = next(s for s in prs.slides[0].shapes if s.has_table).table
        self.assertEqual(table.cell(1, 1).text_frame.paragraphs[0].runs[0].font.name, "Bukra")

    # TC-VP2-08
    def test_without_startnumber_the_rows_fill_as_given(self) -> None:
        prs, report = self.fill(
            {"slide1.Delegations": {"paginate": 13, "rows": [["7", "Country", "وصل"]]}},
        )
        table = next(s for s in prs.slides[0].shapes if s.has_table).table
        self.assertEqual(table.cell(1, 0).text, "7")
        self.assertEqual(report["pages"], 1)  # one page was planned even for a single row


def run_colour(run: Any) -> str | None:
    """A run's RGB colour as text, or None when it inherits."""
    colour = run.font.color
    return str(colour.rgb) if colour.type is not None and colour.type == MSO_COLOR_TYPE.RGB else None


def style_template() -> bytes:
    """A list table (right-to-left, as the department's is), a legend, and a programme."""
    prs = Presentation()
    list_slide = prs.slides.add_slide(prs.slide_layouts[6])
    frame = list_slide.shapes.add_table(4, 3, Inches(0.5), Inches(1), Inches(9), Inches(1.6))
    frame.name = "Delegations"
    table = frame.table
    table._tbl.tblPr.set("rtl", "1")
    for column, text in enumerate(["م", "الحالة", "الدولة"]):
        table.cell(0, column).text = text
    programme = list_slide.shapes.add_table(4, 2, Inches(0.5), Inches(4), Inches(6), Inches(1.6))
    programme.name = "Programme"
    for column, text in enumerate(["Date", "Activity"]):
        programme.table.cell(0, column).text = text
    summary_slide = prs.slides.add_slide(prs.slide_layouts[6])
    legend = summary_slide.shapes.add_table(3, 1, Inches(1), Inches(1), Inches(2), Inches(1.2))
    legend.name = "Legend"
    statuses = [("وصل", RGBColor(0x00, 0xB0, 0x50)), ("غادر", RGBColor(0x00, 0x70, 0xC0))]
    for row, (text, colour) in enumerate(statuses, start=1):
        legend.table.cell(row, 0).text = text
        legend.table.cell(row, 0).fill.solid()
        legend.table.cell(row, 0).fill.fore_color.rgb = colour
        run = legend.table.cell(row, 0).text_frame.paragraphs[0].runs[0]
        run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)  # the legend writes white on its colour
    return deck_bytes(prs)


@unittest.skipIf(Presentation is None, "python-pptx is not installed")
class CellStyleTests(unittest.TestCase):
    def fill(self, data: Any, **request: Any) -> tuple[Any, dict[str, Any]]:
        content, report = render_presentation(
            {"mode": "fill_template", "data": data, **request}, style_template()
        )
        return open_deck(content), report

    def list_table(self, prs: Any) -> Any:
        return next(s for s in prs.slides[0].shapes if s.has_table and s.name == "Delegations").table

    # TC-VP3-01
    def test_a_status_cell_takes_the_legend_cells_fill_and_text_colour(self) -> None:
        prs, _report = self.fill(
            {
                "slide1.Delegations": [
                    ["1", {"value": "وصل", "fillFrom": "slide2.Legend.وصل"}, "Germany"],
                    ["2", {"value": "غادر", "fillFrom": "slide2.Legend.غادر"}, "Korea"],
                    ["3", "لم يصل", "Oman"],  # no style: the cell keeps its own look
                ]
            }
        )
        table = self.list_table(prs)
        arrived = table.cell(1, 1)
        self.assertEqual(arrived.fill.fore_color.rgb, RGBColor(0x00, 0xB0, 0x50))
        self.assertEqual(run_colour(arrived.text_frame.paragraphs[0].runs[0]), "FFFFFF")
        departed = table.cell(2, 1)
        self.assertEqual(departed.fill.fore_color.rgb, RGBColor(0x00, 0x70, 0xC0))
        self.assertIsNone(run_colour(table.cell(3, 1).text_frame.paragraphs[0].runs[0]))

    def test_a_recoloured_legend_is_picked_up_at_build_time(self) -> None:
        """No code change: the recoloured template's fill travels to the cell."""
        slides = open_deck(style_template())
        legend = next(s for s in slides.slides[1].shapes if s.name == "Legend").table
        legend.cell(1, 0).fill.fore_color.rgb = RGBColor(0x8B, 0x00, 0x00)
        buffer = io.BytesIO()
        slides.save(buffer)
        content, _report = render_presentation(
            {
                "mode": "fill_template",
                "data": {"slide1.Delegations": [["1", {"value": "وصل", "fillFrom": "slide2.Legend.وصل"}, "Germany"]]},
            },
            buffer.getvalue(),
        )
        prs = open_deck(content)
        arrived = next(s for s in prs.slides[0].shapes if s.name == "Delegations").table.cell(1, 1)
        self.assertEqual(arrived.fill.fore_color.rgb, RGBColor(0x8B, 0x00, 0x00))

    # TC-VP3-02
    def test_merge_writes_the_value_once_across_two_rows(self) -> None:
        prs, _report = self.fill(
            {
                "slide1.Programme": [
                    [{"value": "16 / 11 / 2026", "mergeWith": "next"}, "Reception"],
                    [None, "Dinner"],
                    ["17 / 11 / 2026", "Departure"],
                ]
            }
        )
        programme = next(s for s in prs.slides[0].shapes if s.name == "Programme").table
        origin = programme.cell(1, 0)
        self.assertEqual(origin.text, "16 / 11 / 2026")
        self.assertTrue(origin.is_merge_origin)
        self.assertTrue(programme.cell(2, 0).is_spanned)
        self.assertEqual(programme.cell(3, 0).text, "17 / 11 / 2026")  # the next day stands alone

    def test_merging_the_last_row_refuses(self) -> None:
        with self.assertRaisesRegex(ValueError, "no row below"):
            self.fill(
                {
                    "slide1.Programme": [
                        ["16 / 11 / 2026", "Reception"],
                        [{"value": "17 / 11 / 2026", "mergeWith": "next"}, "Dinner"],
                    ]
                }
            )

    # TC-VP3-03
    def test_images_lay_over_their_cells_across_pages(self) -> None:
        from xflows_engine import countries

        prs, report = self.fill(
            {
                "slide1.Delegations": {
                    "paginate": 2,
                    "rows": [["1", "وصل", "UAE"], ["2", "وصل", "Germany"], ["3", None, "Korea"]],
                    "startNumber": 1,
                }
            },
            images={
                "slide1.Delegations.1": [
                    png(color="green"),
                    countries.flag_bytes("DE"),
                    None,  # row 3 carries no picture
                ]
            },
        )
        placed = [shape for slide in list(prs.slides)[:2] for shape in slide.shapes if shape.shape_type == 13]  # PICTURE
        self.assertEqual(len(placed), 2)  # rows 1 and 2; row 3's null skipped
        widths = [column.width for column in self.list_table(prs).columns]
        expected_left = 457200 + sum(widths) - sum(widths[:2])  # rtl: column 1 counts from the right
        self.assertAlmostEqual(placed[0].left, expected_left + (widths[1] - placed[0].width) // 2, delta=20000)
        self.assertEqual(report["warnings"], [])

    def test_leftover_images_are_warned_about(self) -> None:
        prs, report = self.fill(
            {"slide1.Delegations": [["1", "وصل", "UAE"]]},
            images={"slide1.Delegations.1": [png(), png()]},
        )
        self.assertTrue(any("had no row to sit on" in warning for warning in report["warnings"]))

    def test_a_cell_image_key_for_an_unknown_column_refuses(self) -> None:
        with self.assertRaisesRegex(ValueError, "has 3 columns"):
            self.fill(
                {"slide1.Delegations": [["1", "وصل", "UAE"]]},
                images={"slide1.Delegations.9": [png()]},
            )

    # TC-VP3-06
    def test_bad_fillfrom_references_fail_naming_them(self) -> None:
        cases = [
            ("slide9.Legend.وصل", "the deck has 2"),
            ("slide2.Nope.وصل", "names no table 'Nope'"),
            ("slide2.Legend.nope", "names no cell reading 'nope'"),
            ("Legend.وصل", "slide<N>.<table>.<cell text>"),
        ]
        for reference, expected in cases:
            with self.subTest(reference=reference), self.assertRaisesRegex(ValueError, expected):
                self.fill(
                    {"slide1.Delegations": [["1", {"value": "وصل", "fillFrom": reference}, "Germany"]]}
                )


@unittest.skipIf(Presentation is None, "python-pptx is not installed")
class ServiceTests(unittest.IsolatedAsyncioTestCase):
    def service(self, **options: Any) -> tuple[PresentationService, dict[str, Any]]:
        stored: dict[str, Any] = {}

        async def load_file(file_id: str) -> bytes:
            return sample_template()

        async def save_file(name: str, content: bytes, content_type: str) -> dict[str, Any]:
            stored.update(name=name, content=content, content_type=content_type)
            return {"id": "file_1", "url": "/projects/p/files/file_1/content"}

        return PresentationService(load_file=load_file, save_file=save_file, **options), stored

    async def test_output_url_stores_the_deck_and_returns_a_link_not_bytes(self) -> None:
        service, stored = self.service()
        result = await service.generate(
            {
                "mode": "fill_template",
                "template": {"source": "project", "id": "file_t"},
                "data": {"slide1.Guest_Name": "New"},
                "fileName": "brief",
                "output": "url",
            }
        )
        self.assertEqual(result["url"], "/projects/p/files/file_1/content")
        self.assertEqual(result["fileId"], "file_1")
        self.assertEqual(result["fileName"], "brief.pptx")
        self.assertNotIn("base64", result)
        self.assertEqual(stored["name"], "brief.pptx")
        self.assertEqual(shape_named(open_deck(stored["content"]), "Guest Name").text_frame.text, "New")
        self.assertIn("slide1.Portrait", result["warnings"][0])

    async def test_flag_scheme_reads_the_bundled_flags(self) -> None:
        """VP-6: a flag:// reference is the bundled PNG, no network."""
        service, _stored = self.service()
        images = await service._image_bytes("flag://AE", "slide1.Table.flag")
        self.assertTrue(images.startswith(b"\x89PNG"))
        with self.assertRaisesRegex(ValueError, "no bundled flag for 'ZZ'"):
            await service._image_bytes("flag://zz", "slide1.Table.flag")

    async def test_output_base64_returns_the_deck(self) -> None:
        service, stored = self.service()
        result = await service.generate({"mode": "generate", "title": "T", "data": "x", "output": "base64"})
        self.assertGreater(len(open_deck(base64.b64decode(result["base64"])).slides), 0)
        self.assertEqual(stored, {})

    async def test_output_metadata_returns_neither(self) -> None:
        service, stored = self.service()
        result = await service.generate({"mode": "generate", "title": "T", "data": "x", "output": "metadata"})
        self.assertNotIn("base64", result)
        self.assertNotIn("url", result)
        self.assertGreater(result["sizeBytes"], 0)
        self.assertEqual(stored, {})

    async def test_inline_limit_points_at_output_url(self) -> None:
        service, _ = self.service(inline_limit_bytes=10)
        with self.assertRaisesRegex(ValueError, "too large to return inline.*output to url"):
            await service.generate({"mode": "generate", "title": "T", "data": "x", "output": "base64"})

    async def test_base64_template_accepts_a_data_uri(self) -> None:
        service, _ = self.service()
        encoded = base64.b64encode(sample_template()).decode()
        info = await service.inspect({"template": {"source": "base64", "data": f"data:application/x;base64,{encoded}"}})
        self.assertEqual(info["slideCount"], 1)

    async def test_images_resolve_from_files_urls_and_base64(self) -> None:
        fetched: list[str] = []

        async def fetch(url: str, limit: int) -> bytes:
            fetched.append(url)
            self.assertEqual(limit, MAX_IMAGE_BYTES)
            return png()

        service, _ = self.service(fetch_url=fetch)
        encoded = base64.b64encode(png()).decode()
        for reference in ("https://example.test/a.png", encoded):
            await service.generate(
                {
                    "mode": "fill_template",
                    "template": {"source": "project", "id": "t"},
                    "data": {},
                    "images": {"slide1.Portrait": reference},
                    "output": "metadata",
                }
            )
        self.assertEqual(fetched, ["https://example.test/a.png"])

    async def test_template_url_must_be_http(self) -> None:
        service, _ = self.service()
        with self.assertRaisesRegex(ValueError, "only http and https"):
            await service.inspect({"template": {"source": "url", "url": "file:///etc/passwd"}})

    async def test_file_name_cannot_escape(self) -> None:
        service, stored = self.service()
        await service.generate(
            {"mode": "generate", "title": "T", "data": "x", "output": "url", "fileName": "../../etc/pass:wd"}
        )
        self.assertNotIn("/", stored["name"])
        self.assertTrue(stored["name"].endswith(".pptx"))


if __name__ == "__main__":
    unittest.main()
