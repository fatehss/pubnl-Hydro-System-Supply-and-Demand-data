import json
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from pubnl_extract.families import detect_family
from pubnl_extract.models import DemandScope, TemplateFamily
from pubnl_extract.pdf_layout import read_pdf_layout
from pubnl_extract.scalars import (
    _abbreviated_outlook_header_date,
    normalized_layout_text,
    parse_common_scalars,
    parse_internal_revision_date,
    parse_printed_peak,
    parse_raw_number,
    parse_report_dates,
)


ROOT = Path(__file__).resolve().parents[1]
EXPECTED = json.loads((ROOT / "tests/fixtures/golden/expected_reports.json").read_text())


class ScalarTests(unittest.TestCase):
    def test_dash_and_na_are_null_but_raw(self):
        self.assertIsNone(parse_raw_number("-", "MW").value)
        self.assertEqual(parse_raw_number("N/A", "C").raw, "N/A")
        self.assertEqual(parse_raw_number("1,253", "MW").value, 1253)

    def test_spatially_split_number_keeps_raw_text_and_reassembles_value(self):
        parsed = parse_raw_number("6 50", "MW")
        self.assertEqual(parsed.raw, "6 50")
        self.assertEqual(parsed.value, 650)
        self.assertEqual(parsed.unit, "MW")

    def test_anchor_headers_and_peaks(self):
        family_map = {
            "A": TemplateFamily.EARLY_PRE_SECTION,
            "B": TemplateFamily.NLH_FIVE_DAY_SECTIONED,
            "C": TemplateFamily.ISLAND_SEVEN_DAY_V1,
            "D": TemplateFamily.EXPORTS_AWARE_V2,
            "E": TemplateFamily.MODERN_EXPORTS_V3,
        }
        for filename, expected in EXPECTED.items():
            with self.subTest(filename=filename):
                layout = read_pdf_layout(ROOT / "data/pdfs" / filename)
                family = detect_family(layout.text)
                self.assertEqual(family, family_map[expected["family"]])
                parsed = parse_common_scalars(layout, family)
                self.assertEqual(parsed["dates"]["performance_date"], expected["performance_date"])
                self.assertEqual(parsed["dates"]["filed_date"], expected["filed_date"])
                self.assertEqual(parsed["dates"]["outlook_date"], expected["outlook_date"])
                self.assertEqual(parsed["actual_peak"].demand_mw, expected["actual_peak_mw"])
                self.assertEqual(parsed["actual_peak"].time_local, expected["actual_peak_time"])
                self.assertEqual(parsed["demand_scope"].value, expected["demand_scope"])

    def test_reverse_order_outlook_header_has_date(self):
        layout = read_pdf_layout(
            ROOT
            / "data/pdfs/2024_04__2024-04-10_NLH_Island Supply and Demand Report.pdf"
        )
        parsed = parse_common_scalars(layout, detect_family(layout.text))
        self.assertEqual(parsed["dates"]["outlook_date"], "2024-04-10")

    def test_abbreviated_outlook_date_recovers_split_and_garbled_headers(self):
        cases = {
            (
                "Island System Outlook 3 (oC)\n"
                "Mon, Apr 26, 2021 Seven-Day Forecast Peak Demand (MW)"
            ): "2021-04-26",
            (
                "Thu, May 26, 2016 Island System Out . "
                "Seven-Day Forecast (oC) Peak Demand (MW)"
            ): "2016-05-26",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                dates = parse_report_dates(
                    text, TemplateFamily.EXPORTS_AWARE_V2
                )
                self.assertEqual(dates["outlook_date"], expected)

    def test_abbreviated_outlook_fallback_rejects_invalid_or_unscoped_dates(self):
        hostile = (
            "Island System Outlook\nMon, Feb 30, 2021 Seven-Day Forecast",
            "Island System Outlook\nTue, Apr 26, 2021 Seven-Day Forecast",
            "Mon, Apr 26, 2021 Seven-Day Forecast",
            "Island System Outlook\nMon, Apr 26, 2021 Five-Day Forecast",
        )
        for text in hostile:
            with self.subTest(text=text):
                self.assertIsNone(_abbreviated_outlook_header_date(text))

    def test_real_split_outlook_header_recovers_2021_04_26(self):
        filename = (
            "2021_04__2021-04-26_NLH_Island Supply and Demand Report.pdf"
        )
        layout = read_pdf_layout(ROOT / "data/pdfs" / filename)
        parsed = parse_common_scalars(layout, detect_family(layout.text))
        self.assertEqual(parsed["dates"]["outlook_date"], "2021-04-26")

    def test_internal_revision_date_is_separate_from_filename_revision(self):
        layout = read_pdf_layout(ROOT / "data/pdfs/2014_01__2014-01-10.pdf")
        parsed = parse_common_scalars(layout, detect_family(layout.text))
        self.assertEqual(parsed["internal_revision_date"], "2014-01-16")

    def test_internal_revision_date_is_calendar_validated(self):
        self.assertEqual(
            parse_internal_revision_date("*Revised 2024/02/29"),
            "2024-02-29",
        )
        for text in (
            "Revised 2023-02-29",
            "Revised 2024-04-31",
            "Revised 2024-99-99",
        ):
            with self.subTest(text=text):
                self.assertIsNone(parse_internal_revision_date(text))

    def test_textual_internal_revision_dates_accept_unicode_hyphens(self):
        cases = {
            "(Revised - June 09, 2014)": "2014-06-09",
            "(Revised ‐ June 16, 2014)": "2014-06-16",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_internal_revision_date(text), expected)

    def test_annotation_failures_do_not_abort_positioned_word_scalars(self):
        class PageTreeFailure:
            @property
            def pages(self):
                raise RuntimeError("page tree failure")

        class AnnotationFailurePage:
            def get(self, _name):
                raise RuntimeError("annotation failure")

        class AnnotationFailureReader:
            pages = (AnnotationFailurePage(),)

        def reader_failure(*_args, **_kwargs):
            raise RuntimeError("reader failure")

        layout = read_pdf_layout(ROOT / "data/pdfs/2014_02__2014-02-08.pdf")
        layout = replace(layout, path=Path(__file__))
        factories = {
            "reader": reader_failure,
            "page_tree": lambda *_args, **_kwargs: PageTreeFailure(),
            "annotation": lambda *_args, **_kwargs: AnnotationFailureReader(),
        }
        for failure, factory in factories.items():
            with self.subTest(failure=failure):
                with patch("pubnl_extract.scalars.PdfReader", side_effect=factory):
                    parsed = parse_common_scalars(layout, detect_family(layout.text))
                self.assertEqual(parsed["dates"]["performance_date"], "2014-02-08")
                self.assertEqual(parsed["actual_peak"].demand_mw, 1362)
                self.assertIsNone(parsed["internal_revision_date"])

    def test_printed_peak_rejects_forecast_and_previous_day_labels(self):
        competing_labels = (
            "Forecast Peak Demand = 1,500 MW @ 18:00",
            "Previous Day's Island Peak Demand: 1,578 MW @ 8:05",
            "Previous-Day Peak Demand\n1,578 MW @ 8:05",
        )
        for text in competing_labels:
            with self.subTest(text=text):
                with self.assertRaisesRegex(ValueError, "printed peak demand not found"):
                    parse_printed_peak(text)

    def test_printed_peak_accepts_semantic_label_then_adjacent_value_line(self):
        self.assertEqual(
            parse_printed_peak("dnameD Peak Demand\n1,175 MW @ 17:20"),
            (1175, "17:20"),
        )

    def test_printed_peak_recovers_one_isolated_glyph_before_complete_value(self):
        cases = {
            "Peak Demand\nx 1,195 MW @ 08:20": (1195, "08:20"),
            "Peak Demand\n1,400\na 1,498 MW @ 08:15": (1498, "08:15"),
            "Peak Demand\n1,200\n990 MW @ 08:35": (990, "08:35"),
            "Peak Demand\n1,800\nMW\n1,655 MW @ 17:25": (1655, "17:25"),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_printed_peak(text), expected)

    def test_printed_peak_rejects_junk_or_incomplete_value_lines(self):
        hostile = (
            "Peak Demand\nxy 1,195 MW @ 08:20",
            "Peak Demand\nx y 1,195 MW @ 08:20",
            "Peak Demand\nx 1,195 @ 08:20",
            "Peak Demand\nx 1,195 MW",
            "Peak Demand\nx 1,195 MW @ 08:20 trailing",
            "Peak Demand\nx 1,195 MW @ 25:20",
        )
        for text in hostile:
            with self.subTest(text=text):
                with self.assertRaisesRegex(
                    ValueError, "printed peak demand not found|invalid peak time"
                ):
                    parse_printed_peak(text)

    def test_four_real_reports_recover_junk_glyph_chart_peaks(self):
        expected = {
            "2019_05__2019-05-24 - Island Supply and Demand Report.pdf": (1195, "08:20"),
            "2019_03__2019-03-12 Island Supply and Demand Report.pdf": (1498, "08:15"),
            "2021_05__2021-05-20_NLH_Island Supply and Demand Report.pdf": (990, "08:35"),
            "2023_01__2023-01-30_NLH_Island Supply and Demand Report.pdf": (1655, "17:25"),
        }
        for filename, wanted in expected.items():
            with self.subTest(filename=filename):
                layout = read_pdf_layout(ROOT / "data/pdfs" / filename)
                self.assertEqual(
                    parse_printed_peak(normalized_layout_text(layout)),
                    wanted,
                )

    def test_residual_chart_axis_artifacts_recover_complete_peak_values(self):
        expected = {
            "2014_02__2014-02-13.pdf": (1423, "07:35"),
            "2014_02__2014-02-27.pdf": (1347, "07:35"),
            "2014_12__2014-12-19.pdf": (1287, "17:20"),
            "2014_12__2014-12-23.pdf": (1435, "16:50"),
            "2015_01__2015-01-12.pdf": (1606, "07:45"),
            "2015_03__2015-03-08.pdf": (1385, "09:15"),
            "2019_03__2019-03-11 Island Supply and Demand Report.pdf": (1360, "10:05"),
            "2021_05__2021-05-23_NLH_Island Supply and Demand Report.pdf": (804, "11:35"),
            "2021_06__2021-06-06_NLH_Island Supply and Demand Report.pdf": (738, "10:25"),
            "2021_06__2021-06-26_NLH_Island Supply and Demand Report.pdf": (725, "09:55"),
            "2021_06__2021-06-29_NLH_Island Supply and Demand Report.pdf": (822, "17:00"),
            "2021_07__2021-07-17_NLH_Island Supply and Demand Report.pdf": (732, "12:05"),
            "2021_07__2021-07-18_NLH_Island Supply and Demand Report.pdf": (747, "16:55"),
            "2021_07__2021-07-19_NLH_Island Supply and Demand Report.pdf": (761, "12:00"),
            "2021_07__2021-07-20_NLH_Island Supply and Demand Report.pdf": (739, "12:05"),
            "2021_08__2021-08-01_NLH_Island Supply and Demand Report.pdf": (709, "12:05"),
        }
        for filename, wanted in expected.items():
            with self.subTest(filename=filename):
                layout = read_pdf_layout(ROOT / "data/pdfs" / filename)
                self.assertEqual(
                    parse_printed_peak(normalized_layout_text(layout)), wanted
                )

    def test_chart_axis_artifact_recovery_stays_bounded(self):
        hostile = (
            "a b c Peak Demand\nu 738 MW @ 10:25",
            "l p q Peak Demand\nu 738 MW @ 10:25",
            "Peak Demand\nx y 738 MW @ 10:25",
            "Peak Demand\ngarbage 738 MW @ 10:25",
            "Peak Demand\n1234 738 MW @ 10:25",
            "Daylight Forecast Peak Demand\nd Time Change 738 MW @ 10:25",
        )
        for text in hostile:
            with self.subTest(text=text):
                with self.assertRaisesRegex(
                    ValueError, "printed peak demand not found"
                ):
                    parse_printed_peak(text)

    def test_chart_peak_label_accepts_only_observed_structural_artifacts(self):
        accepted = (
            "Peak Demand\n738 MW @ 10:25",
            "d Peak Demand\n738 MW @ 10:25",
            "W Peak Demand\n738 MW @ 10:25",
            "dnameD Peak Demand\n738 MW @ 10:25",
            "l p Peak Demand\nu 738 MW @ 10:25",
            "Daylight Savings Peak Demand\nd Time Change 738 MW @ 10:25",
            "( Peak Demand\n738 MW @ 10:25",
            "1600 Peak Demand\n738 MW @ 10:25",
            ")WM( Peak Demand\n738 MW @ 10:25",
        )
        for text in accepted:
            with self.subTest(text=text):
                self.assertEqual(parse_printed_peak(text), (738, "10:25"))

        rejected = (
            "Garbage Peak Demand\n738 MW @ 10:25",
            "Forecasted Peak Demand\n738 MW @ 10:25",
            "Maximum Peak Demand\n738 MW @ 10:25",
            "Customer Peak Demand\n738 MW @ 10:25",
            "1234 Peak Demand\n738 MW @ 10:25",
            "WM Peak Demand\n738 MW @ 10:25",
        )
        for text in rejected:
            with self.subTest(text=text):
                with self.assertRaisesRegex(
                    ValueError, "printed peak demand not found"
                ):
                    parse_printed_peak(text)

    def test_five_residual_axis_prefix_labels_recover_printed_peaks(self):
        expected = {
            "2014_12__2014-12-20.pdf": (1373, "17:40"),
            "2014_12__2014-12-21.pdf": (1391, "17:20"),
            "2014_12__2014-12-24.pdf": (1383, "16:55"),
            "2014_12__2014-12-29.pdf": (1413, "17:20"),
            "2015_01__2015-01-02.pdf": (1389, "17:00"),
        }
        for filename, wanted in expected.items():
            with self.subTest(filename=filename):
                layout = read_pdf_layout(ROOT / "data/pdfs" / filename)
                self.assertEqual(
                    parse_printed_peak(normalized_layout_text(layout)), wanted
                )

    def test_printed_peak_uses_section_3_actual_row_as_fallback(self):
        self.assertEqual(
            parse_printed_peak("Actual Island Peak Demand 8 11:55 783 MW"),
            (783, "11:55"),
        )


if __name__ == "__main__":
    unittest.main()
