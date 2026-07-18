import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from pubnl_extract.families import detect_family
from pubnl_extract.models import TemplateFamily
from pubnl_extract.notes import extract_footnotes, extract_supply_notes, parse_event_fields
from pubnl_extract.parsers.family_ab import parse_family_ab
from pubnl_extract.parsers.family_c import parse_family_c
from pubnl_extract.parsers.family_de import parse_family_de
from pubnl_extract.pdf_layout import read_pdf_layout


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = json.loads((ROOT / "tests/fixtures/golden/manifest.json").read_text())
DAILY_FAMILIES = {
    TemplateFamily.EARLY_PRE_SECTION,
    TemplateFamily.NLH_FIVE_DAY_SECTIONED,
    TemplateFamily.ISLAND_SEVEN_DAY_V1,
    TemplateFamily.EXPORTS_AWARE_V2,
    TemplateFamily.MODERN_EXPORTS_V3,
}
PARSERS = {
    TemplateFamily.EARLY_PRE_SECTION: parse_family_ab,
    TemplateFamily.NLH_FIVE_DAY_SECTIONED: parse_family_ab,
    TemplateFamily.ISLAND_SEVEN_DAY_V1: parse_family_c,
    TemplateFamily.EXPORTS_AWARE_V2: parse_family_de,
    TemplateFamily.MODERN_EXPORTS_V3: parse_family_de,
}


class NotesTests(unittest.TestCase):
    def test_event_parser_keeps_raw_and_extracts_available_unit(self):
        raw = "At 1359 hours, February 26, 2025, Holyrood Gas Turbine available (123.5 MW)."
        event = parse_event_fields(raw)
        self.assertEqual(event["event_time"], "13:59")
        self.assertEqual(event["event_date"], "2025-02-26")
        self.assertEqual(event["equipment"], "Holyrood Gas Turbine")
        self.assertEqual(event["status"], "available")
        self.assertEqual(event["rated_mw"], 123.5)
        self.assertEqual(event["raw_text"], raw)

    def test_multi_note_section_preserves_order_and_letters(self):
        layout = read_pdf_layout(ROOT / "data/pdfs/2016_06__2016-06-21.pdf")
        notes = extract_supply_notes(layout, detect_family(layout.text))
        self.assertGreaterEqual(len(notes), 15)
        self.assertEqual(notes[0].note_id, "A")
        self.assertEqual(notes[-1].note_id, "O")
        self.assertIn("Bay d'Espoir Unit 5 available", notes[-1].raw_text)

    def test_generic_footnotes_are_kept_separate_from_events(self):
        path = ROOT / "data/pdfs/2025_02__2025-02-27_NLH_Island Supply and Demand Report.pdf"
        footnotes = extract_footnotes(read_pdf_layout(path))
        self.assertGreaterEqual(len(footnotes), 9)
        self.assertIn("As of 0800 Hours", " ".join(footnotes))

    def test_event_parser_applies_available_and_rated_mw_semantics(self):
        event = parse_event_fields(
            "As of 1400 hours, February 06, 2024, St. Anthony Diesel Plant "
            "available at 8.7 MW due to forced derating (9.7 MW)."
        )
        self.assertEqual(event["available_mw"], 8.7)
        self.assertEqual(event["rated_mw"], 9.7)

        event = parse_event_fields(
            "As of 1800 hours, July 04, 2014, Stephenville Gas Turbine End B "
            "derated to 14 MW (25 MW)."
        )
        self.assertEqual(event["status"], "derated")
        self.assertEqual(event["available_mw"], 14)
        self.assertEqual(event["rated_mw"], 25)

        event = parse_event_fields(
            "As of 1750 hours, Feb. 13, 2014, Holyrood Unit 1 (170 MW) "
            "derated to 140 MW."
        )
        self.assertEqual(event["available_mw"], 140)
        self.assertEqual(event["rated_mw"], 170)

    def test_event_parser_recovers_split_decimal_mw_from_pdf_words(self):
        event = parse_event_fields(
            "As of 2003 hours, May 03, 2017, Bay d'Espoir Unit 3 unavailable "
            "due to planned outage (76. 5 MW)."
        )
        self.assertEqual(event["rated_mw"], 76.5)

    def test_event_parser_keeps_undecomposable_note_with_null_fields(self):
        raw = "Ongoing derating for the Stephenville Gas Turbine (to 25 MW)."
        event = parse_event_fields(raw)
        self.assertEqual(event["raw_text"], raw)
        self.assertTrue(
            all(
                event[field] is None
                for field in (
                    "event_date",
                    "event_time",
                    "equipment",
                    "status",
                    "available_mw",
                    "rated_mw",
                )
            )
        )

    def test_representative_families_keep_note_markers_and_wrapped_footnotes(self):
        cases = (
            ("2014_02__2014-02-08.pdf", None, None, 4),
            ("2014_07__2014-07-28.pdf", None, None, 6),
            ("2016_06__2016-06-21.pdf", "A", "O", 7),
            (
                "2021_02__2021-02-11_NLH_Island Supply and Demand Report.pdf",
                "A",
                "E",
                8,
            ),
            (
                "2025_02__2025-02-27_NLH_Island Supply and Demand Report.pdf",
                "A",
                "C",
                10,
            ),
        )
        for filename, first_id, last_id, footnote_count in cases:
            with self.subTest(filename=filename):
                layout = read_pdf_layout(ROOT / "data/pdfs" / filename)
                notes = extract_supply_notes(layout, detect_family(layout.text))
                footnotes = extract_footnotes(layout)
                self.assertTrue(notes)
                self.assertEqual(notes[0].note_id, first_id)
                self.assertEqual(notes[-1].note_id, last_id)
                self.assertEqual(len(footnotes), footnote_count)
                self.assertTrue(all(note.raw_text.strip() for note in notes))
                self.assertTrue(all(footnote.strip() for footnote in footnotes))

        early_layout = read_pdf_layout(ROOT / "data/pdfs/2014_02__2014-02-08.pdf")
        early_notes = extract_supply_notes(
            early_layout, detect_family(early_layout.text)
        )
        self.assertEqual(
            early_notes[0].raw_text,
            "Ongoing derating for the Stephenville Gas Turbine (to 25 MW).",
        )

        wrapped_layout = read_pdf_layout(
            ROOT / "data/pdfs/2014_12__2014-12-09.pdf"
        )
        wrapped_notes = extract_supply_notes(
            wrapped_layout, detect_family(wrapped_layout.text)
        )
        self.assertIn("excess water utilised", wrapped_notes[0].raw_text)

    def test_untagged_and_two_page_variants_keep_notes(self):
        untagged = "2018_01__Island Supply and Demand Report - 2018 01 30.pdf"
        untagged_layout = read_pdf_layout(ROOT / "data/pdfs" / untagged)
        untagged_notes = extract_supply_notes(
            untagged_layout, detect_family(untagged_layout.text)
        )
        self.assertEqual(len(untagged_layout.pages), 1)
        self.assertTrue(untagged_notes)
        self.assertTrue(any(note.note_id is not None for note in untagged_notes))

        two_page = "2024_03__2024-03-31_NLH_Island Supply and Demand Report.pdf"
        two_page_layout = read_pdf_layout(ROOT / "data/pdfs" / two_page)
        two_page_notes = extract_supply_notes(
            two_page_layout, detect_family(two_page_layout.text)
        )
        two_page_footnotes = extract_footnotes(two_page_layout)
        self.assertEqual(len(two_page_layout.pages), 2)
        self.assertEqual((two_page_notes[0].note_id, two_page_notes[-1].note_id), ("A", "L"))
        self.assertEqual(len(two_page_footnotes), 10)
        self.assertTrue(two_page_footnotes[-1].startswith("10. Island Demand"))

    def test_all_34_readable_daily_goldens_are_stable_and_attach_to_reports(self):
        entries = [
            entry
            for entry in MANIFEST
            if TemplateFamily(entry["expected_family"]) in DAILY_FAMILIES
            and entry["expected_status"] in {"readable", "readable_warning"}
        ]
        self.assertEqual(len(entries), 34)

        for entry in entries:
            filename = entry["source_file"]
            with self.subTest(filename=filename):
                layout = read_pdf_layout(ROOT / "data/pdfs" / filename)
                family = detect_family(layout.text)
                notes = extract_supply_notes(layout, family)
                footnotes = extract_footnotes(layout)
                repeated = extract_supply_notes(layout, family)
                self.assertEqual(
                    [note.raw_text for note in notes],
                    [note.raw_text for note in repeated],
                )
                self.assertTrue(all(note.raw_text.strip() for note in notes))
                self.assertTrue(all(footnote.strip() for footnote in footnotes))

                report = PARSERS[family](layout, "fixture", filename)
                self.assertIsInstance(report.supply_notes, list)
                self.assertIsInstance(report.footnotes, list)
                self.assertEqual(report.supply_notes, notes)
                self.assertEqual(report.footnotes, footnotes)


if __name__ == "__main__":
    unittest.main()
