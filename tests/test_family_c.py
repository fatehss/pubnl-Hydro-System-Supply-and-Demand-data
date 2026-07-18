import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from pubnl_extract.parsers.common import SpatialRow
from pubnl_extract.parsers.family_c import (
    C_FORECAST_COLUMNS,
    _extraction_warnings,
    _forecast_number,
    _forecast_rows,
    _layout_rows,
    _section_peak_row,
    _section_peaks,
    parse_family_c,
)
from pubnl_extract.models import DemandScope, PeakValue, RawNumber
from pubnl_extract.pdf_layout import WordBox, read_pdf_layout


ROOT = Path(__file__).resolve().parents[1]
EXPECTED = json.loads(
    (ROOT / "tests/fixtures/golden/expected_reports.json").read_text()
)
MANIFEST = json.loads((ROOT / "tests/fixtures/golden/manifest.json").read_text())
C_GOLDEN_ENTRIES = tuple(
    entry
    for entry in MANIFEST
    if entry["expected_family"] == "island_seven_day_v1"
)
C_GOLDEN_FILENAMES = tuple(entry["source_file"] for entry in C_GOLDEN_ENTRIES)


class FamilyCTests(unittest.TestCase):
    def parse(self, filename):
        return parse_family_c(
            read_pdf_layout(ROOT / "data/pdfs" / filename), "fixture", filename
        )

    def test_breakdown_and_seven_day_forecast(self):
        filename = "2016_06__2016-06-21.pdf"
        expected = EXPECTED[filename]
        report = parse_family_c(
            read_pdf_layout(ROOT / "data/pdfs" / filename), "fixture", filename
        )

        self.assertEqual(report.template_family.value, "island_seven_day_v1")
        self.assertEqual(report.demand_scope.value, "island_interconnected")
        self.assertEqual(report.document_sha256, "fixture")
        self.assertEqual(report.source_filename, filename)
        self.assertEqual(
            report.dates,
            {
                "performance_date": expected["performance_date"],
                "filed_date": expected["filed_date"],
                "outlook_date": expected["outlook_date"],
            },
        )
        self.assertEqual(
            (report.actual_peak.demand_mw, report.actual_peak.time_local),
            (expected["actual_peak_mw"], expected["actual_peak_time"]),
        )
        self.assertEqual(report.actual_peak.scope.value, "island_interconnected")

        expected_outlook = {
            "available_supply_mw": ("1 ,345", 1345),
            "generation_mw": ("1 ,030", 1030),
            "purchases_mw": ("1 40", 140),
            "other_generation_mw": ("1 75", 175),
            "peak_forecast_mw": ("7 85", 785),
        }
        for field, wanted in expected_outlook.items():
            with self.subTest(field=field):
                value = report.outlook[field]
                self.assertEqual((value.raw, value.value, value.unit), (*wanted, "MW"))
        self.assertIsNone(report.outlook["net_imports_mw"])

        expected_rows = [
            ("2016-06-22", "17", "17", "785"),
            ("2016-06-23", "16", "15", "775"),
            ("2016-06-24", "13", "13", "775"),
            ("2016-06-25", "14", "16", "750"),
            ("2016-06-26", "15", "16", "745"),
            ("2016-06-27", "15", "17", "775"),
            ("2016-06-28", "18", "18", "775"),
        ]
        actual_rows = [
            (
                row.forecast_date,
                row.morning_temp_c.raw,
                row.evening_temp_c.raw,
                row.daily_forecast_mw.raw,
            )
            for row in report.forecast_rows
        ]
        self.assertEqual(actual_rows, expected_rows)
        self.assertEqual(
            [row.horizon_day for row in report.forecast_rows], list(range(1, 8))
        )
        self.assertTrue(
            all(row.morning_demand_mw is None for row in report.forecast_rows)
        )
        self.assertTrue(
            all(row.evening_demand_mw is None for row in report.forecast_rows)
        )
        self.assertTrue(all(row.adjusted_mw is None for row in report.forecast_rows))

        self.assertEqual(
            report.additional_peaks,
            [
                {
                    "kind": "actual_island",
                    "demand_mw": 783,
                    "time_local": "11:55",
                    "scope": "island_interconnected",
                    "source": "printed",
                },
                {
                    "kind": "forecast_island",
                    "demand_mw": 785,
                    "time_local": None,
                    "scope": "island_interconnected",
                    "source": "printed",
                },
            ],
        )
        self.assertEqual(
            report.chart["series_available"], ["island_supply", "island_demand"]
        )
        self.assertEqual(len(report.chart["series_available"]), expected["chart_series"])
        self.assertNotIn("fallback_column_centers", report.extraction.get("warnings", []))
        self.assertEqual(
            report.revision,
            {
                "filename_revision": 0,
                "internal_revision_date": None,
                "is_latest_version": False,
            },
        )
        self.assertEqual(
            report.peak_exports,
            {"exports_at_peak_mw": None, "lil_net_imports_mwh": None},
        )

    def test_rejects_a_non_family_c_layout(self):
        filename = "2014_02__2014-02-08.pdf"
        with self.assertRaisesRegex(
            ValueError, "expected Family C layout, found early_pre_section"
        ):
            parse_family_c(
                read_pdf_layout(ROOT / "data/pdfs" / filename),
                "fixture",
                filename,
            )

    def test_all_seven_family_c_golden_pdfs_parse_seven_rows(self):
        self.assertEqual(len(C_GOLDEN_FILENAMES), 7)
        for filename in C_GOLDEN_FILENAMES:
            with self.subTest(filename=filename):
                report = self.parse(filename)
                self.assertEqual(len(report.forecast_rows), 7)
                self.assertEqual(
                    [row.horizon_day for row in report.forecast_rows],
                    list(range(1, 8)),
                )

    def test_2014_tagged_and_untagged_reports_preserve_combined_nlh(self):
        expected = {
            "2014_12__2014-12-01.pdf": {
                "combined": ("1 ,450", 1450),
                "other": 210,
                "first": ("2014-12-02", "1,325", "1,250"),
            },
            "2014_12__2014-12-09.pdf": {
                "combined": ("1 ,670", 1670),
                "other": 200,
                "first": ("2014-12-10", "1,350", "1,274"),
            },
        }
        tagged = {
            entry["source_file"]: entry["expected_tagged"]
            for entry in C_GOLDEN_ENTRIES
            if entry["source_file"] in expected
        }
        self.assertEqual(
            tagged,
            {
                "2014_12__2014-12-01.pdf": True,
                "2014_12__2014-12-09.pdf": False,
            },
        )
        for filename, wanted in expected.items():
            with self.subTest(filename=filename):
                report = self.parse(filename)
                combined = report.outlook["nlh_generation_and_purchases_mw"]
                self.assertEqual((combined.raw, combined.value), wanted["combined"])
                self.assertIsNone(report.outlook["generation_mw"])
                self.assertIsNone(report.outlook["purchases_mw"])
                self.assertEqual(
                    report.outlook["other_generation_mw"].value, wanted["other"]
                )
                first = report.forecast_rows[0]
                self.assertEqual(
                    (
                        first.forecast_date,
                        first.daily_forecast_mw.raw,
                        first.adjusted_mw.raw,
                    ),
                    wanted["first"],
                )
                self.assertIn(
                    "combined_nlh_generation_and_purchases",
                    report.extraction["warnings"],
                )

    def test_2015_adjusted_column_does_not_merge_with_forecast(self):
        report = self.parse("2015_03__2015-03-13.pdf")
        self.assertIsNone(report.outlook["nlh_generation_and_purchases_mw"])
        self.assertEqual(
            [row.daily_forecast_mw.raw for row in report.forecast_rows],
            ["1,610", "1,515", "1,515", "1,355", "1,460", "1,495", "1,440"],
        )
        self.assertEqual(
            [row.adjusted_mw.raw for row in report.forecast_rows],
            ["1,510", "1,415", "1,415", "1,260", "1,365", "1,400", "1,345"],
        )

    def test_unicode_hyphen_headers_preserve_absent_and_present_adjusted_columns(self):
        without_adjusted = self.parse("2015_06__2015-06-16.pdf")
        self.assertEqual(
            [row.daily_forecast_mw.value for row in without_adjusted.forecast_rows],
            [835, 809, 764, 692, 692, 739, 818],
        )
        self.assertTrue(
            all(row.adjusted_mw is None for row in without_adjusted.forecast_rows)
        )
        self.assertNotIn(
            "fallback_column_centers", without_adjusted.extraction["warnings"]
        )

        with_adjusted = self.parse("2016_01__2016-01-10.pdf")
        self.assertEqual(
            [row.daily_forecast_mw.value for row in with_adjusted.forecast_rows],
            [1455, 1460, 1520, 1505, 1465, 1420, 1480],
        )
        self.assertEqual(
            [row.adjusted_mw.value for row in with_adjusted.forecast_rows],
            [1358, 1363, 1422, 1407, 1368, 1323, 1383],
        )
        self.assertEqual(with_adjusted.forecast_rows[0].morning_temp_c.raw, "‐3")
        self.assertEqual(with_adjusted.forecast_rows[0].morning_temp_c.value, -3)
        self.assertNotIn(
            "fallback_column_centers", with_adjusted.extraction["warnings"]
        )

    def test_audited_annotated_na_forecast_is_null_with_full_raw_text(self):
        report = self.parse(
            "2017_07__Island Supply and Demand Report - 2017 07 09.pdf"
        )
        annotated = report.forecast_rows[5].daily_forecast_mw
        self.assertEqual(annotated.raw, "n/a - see * note below")
        self.assertIsNone(annotated.value)
        self.assertEqual(annotated.unit, "MW")
        self.assertEqual(
            report.forecast_rows[6].daily_forecast_mw.raw,
            "n/a - see * note below",
        )

    def test_audited_annotated_na_is_rejoined_when_column_assignment_splits_it(self):
        for filename, first_null_horizon in (
            ("2016_06__2016-06-25.pdf", 4),
            ("2016_06__2016-06-26.pdf", 3),
        ):
            with self.subTest(filename=filename):
                report = self.parse(filename)
                nullable = report.forecast_rows[first_null_horizon - 1 :]
                self.assertTrue(nullable)
                for row in nullable:
                    self.assertEqual(
                        (
                            row.daily_forecast_mw.raw,
                            row.daily_forecast_mw.value,
                            row.daily_forecast_mw.unit,
                        ),
                        ("n/a - see * note below", None, "MW"),
                    )
                    self.assertIsNotNone(row.evening_temp_c.value)

    def test_forecast_number_rejects_unaudited_na_prose(self):
        for raw in (
            "n/a - consult operator",
            "n/a - see note below",
            "n/a - see * note above",
        ):
            with self.subTest(raw=raw):
                with self.assertRaisesRegex(ValueError, "ambiguous Family C"):
                    _forecast_number(raw, "MW", f"Friday ... {raw}")

    def test_annotated_na_cannot_overwrite_a_numeric_daily_forecast(self):
        rows = _layout_rows(
            read_pdf_layout(
                ROOT
                / "data/pdfs"
                / "2017_07__Island Supply and Demand Report - 2017 07 09.pdf"
            )
        )
        target = next(
            row
            for row in rows
            if "Friday, July 14, 2017" in row.text
        )
        injected = WordBox(
            "810",
            740,
            target.top,
            750,
            target.top + 10,
            0.74,
            target.top / 1000,
            0.75,
            (target.top + 10) / 1000,
        )
        rows[rows.index(target)] = SpatialRow(
            target.top,
            target.words + (injected,),
        )

        with self.assertRaisesRegex(
            ValueError, "numeric forecast and annotated N/A"
        ):
            _forecast_rows(rows)

    def test_section_three_footer_artifact_does_not_hide_printed_peaks(self):
        report = self.parse("2016_09__2016-09-29Rev1.pdf")
        self.assertEqual(
            [
                (peak["kind"], peak["demand_mw"], peak["time_local"])
                for peak in report.additional_peaks
            ],
            [
                ("actual_island", 962, "16:50"),
                ("forecast_island", 945, None),
            ],
        )

    def test_section_three_accepts_only_tightly_joined_split_peak_numbers(self):
        report = self.parse("2015_03__2015-03-09.pdf")
        self.assertEqual(
            [
                (peak["kind"], peak["demand_mw"], peak["time_local"])
                for peak in report.additional_peaks
            ],
            [
                ("actual_island", 1493, "08:00"),
                ("forecast_island", 1625, None),
            ],
        )

    def test_section_three_accepts_bounded_space_split_hundreds_before_mw(self):
        expected = {
            "2015_08__2015-08-11.pdf": (756, "11:55", 775),
            "2016_09__2016-09-23.pdf": (790, "19:25", 810),
            "2016_09__2016-09-30Rev1.pdf": (954, "07:50", 805),
        }
        for filename, wanted in expected.items():
            with self.subTest(filename=filename):
                report = self.parse(filename)
                actual, forecast = report.additional_peaks
                self.assertEqual(
                    (actual["demand_mw"], actual["time_local"]),
                    wanted[:2],
                )
                self.assertEqual(forecast["demand_mw"], wanted[2])

    def test_section_three_rejects_ambiguous_or_implausible_split_fragments(self):
        def row(text):
            word = WordBox(text, 0, 10, 100, 20, 0, 0.1, 1, 0.2)
            return SpatialRow(10, (word,))

        for raw in ("10 100", "1 25", "10 ,100"):
            with self.subTest(raw=raw):
                with self.assertRaisesRegex(ValueError, "peak row not found"):
                    _section_peak_row(
                        [row(f"Forecast Island Peak Demand {raw} MW")],
                        "Forecast Island Peak Demand",
                        actual=False,
                    )

    def test_space_split_section_three_forecast_matches_day_one_without_warning(self):
        report = self.parse("2016_10__2016-10-04.pdf")
        forecast = next(
            peak
            for peak in report.additional_peaks
            if peak["kind"] == "forecast_island"
        )
        self.assertEqual(forecast["demand_mw"], 925)
        self.assertEqual(report.forecast_rows[0].daily_forecast_mw.value, 925)
        self.assertNotIn(
            "section3_forecast_peak_disagrees_with_day_one",
            report.extraction["warnings"],
        )

    def test_section_three_forecast_disagreement_retains_both_source_facts(self):
        def row(text, top):
            word = WordBox(
                text,
                0,
                top,
                100,
                top + 10,
                0,
                top / 100,
                1,
                (top + 10) / 100,
            )
            return SpatialRow(top, (word,))

        rows = [
            row("Section 3", 10),
            row("Actual Island Peak Demand 8 08:00 900 MW", 20),
            row("Forecast Island Peak Demand 930 MW", 30),
            row("Notes:", 40),
        ]
        peaks, actual_disagrees, forecast_disagrees = _section_peaks(
            rows,
            PeakValue(
                900,
                "08:00",
                DemandScope.ISLAND_INTERCONNECTED,
                "printed",
            ),
            RawNumber("925", 925, "MW"),
        )
        self.assertFalse(actual_disagrees)
        self.assertTrue(forecast_disagrees)
        self.assertEqual(peaks[1]["demand_mw"], 930)
        self.assertEqual(peaks[1]["source"], "printed_section_3")

    def test_section_three_disagreement_is_preserved_with_explicit_provenance(self):
        filenames = (
            "2017_05__Island Supply and Demand Report - 2017 05 18.pdf",
            "2017_05__Island Supply and Demand Report - 2017 05 18 Rev1.pdf",
        )
        for filename in filenames:
            with self.subTest(filename=filename):
                report = self.parse(filename)
                self.assertEqual(
                    (report.actual_peak.demand_mw, report.actual_peak.time_local),
                    (944, "08:00"),
                )
                section_three = next(
                    peak
                    for peak in report.additional_peaks
                    if peak["kind"] == "actual_island"
                )
                self.assertEqual(
                    (
                        section_three["demand_mw"],
                        section_three["time_local"],
                        section_three["source"],
                    ),
                    (994, "08:00", "printed_section_3"),
                )
                self.assertIn(
                    "section3_actual_peak_disagrees_with_chart",
                    report.extraction["warnings"],
                )

    def test_2017_base_and_revision_compare_section_peak_to_day_one(self):
        expected = {
            "2017_06__Island Supply and Demand Report - 2017 06 01.pdf": (
                0,
                None,
                1360,
            ),
            "2017_06__Island Supply and Demand Report - 2017 06 01 Rev1.pdf": (
                1,
                "2017-06-02",
                1385,
            ),
        }
        for filename, revision in expected.items():
            with self.subTest(filename=filename):
                report = self.parse(filename)
                self.assertEqual(
                    (
                        report.revision["filename_revision"],
                        report.revision["internal_revision_date"],
                        report.outlook["available_supply_mw"].value,
                    ),
                    revision,
                )
                self.assertEqual(report.outlook["peak_forecast_mw"].value, 1010)
                self.assertEqual(report.forecast_rows[0].daily_forecast_mw.value, 935)
                section_forecast = next(
                    peak
                    for peak in report.additional_peaks
                    if peak["kind"] == "forecast_island"
                )
                self.assertEqual(section_forecast["demand_mw"], 935)

    def test_2018_transition_keeps_headline_day_one_and_adjusted_distinct(self):
        report = self.parse(
            "2018_01__Island Supply and Demand Report - 2018 01 14.pdf"
        )
        self.assertEqual(report.outlook["peak_forecast_mw"].value, 1590)
        first = report.forecast_rows[0]
        self.assertEqual(first.daily_forecast_mw.raw, "1,310")
        self.assertEqual(first.adjusted_mw.raw, "1,204")
        section_forecast = next(
            peak
            for peak in report.additional_peaks
            if peak["kind"] == "forecast_island"
        )
        self.assertEqual(section_forecast["demand_mw"], 1310)

    def test_incomplete_headers_use_exact_fallback_centers_and_signal_warning(self):
        def word(text, center, top, width=0.02):
            nx0 = center - width / 2
            nx1 = center + width / 2
            return WordBox(
                text,
                nx0 * 1000,
                top,
                nx1 * 1000,
                top + 10,
                nx0,
                top / 1000,
                nx1,
                (top + 10) / 1000,
            )

        rows = [
            SpatialRow(
                10,
                (word("Seven-Day", 0.50, 10), word("Forecast", 0.55, 10)),
            ),
            SpatialRow(
                20,
                (word("Morning", 0.77, 20), word("Forecast", 0.94, 20)),
            ),
        ]
        dates = [
            ("Wednesday,", "June", "22,", "2016"),
            ("Thursday,", "June", "23,", "2016"),
            ("Friday,", "June", "24,", "2016"),
            ("Saturday,", "June", "25,", "2016"),
            ("Sunday,", "June", "26,", "2016"),
            ("Monday,", "June", "27,", "2016"),
            ("Tuesday,", "June", "28,", "2016"),
        ]
        for horizon, date_parts in enumerate(dates, 1):
            top = 20 + horizon * 10
            rows.append(
                SpatialRow(
                    top,
                    tuple(
                        [
                            word(date_parts[0], 0.50, top, 0.06),
                            word(date_parts[1], 0.54, top, 0.03),
                            word(date_parts[2], 0.57, top, 0.02),
                            word(date_parts[3], 0.60, top, 0.03),
                            word(str(10 + horizon), 0.77, top),
                            word(str(11 + horizon), 0.82, top),
                            word(str(700 + horizon), 0.94, top),
                        ]
                    ),
                )
            )
        rows.append(SpatialRow(100, (word("Supply Notes For", 0.2, 100),)))

        forecasts, fallback_used = _forecast_rows(rows)

        self.assertTrue(fallback_used)
        self.assertEqual(
            C_FORECAST_COLUMNS,
            {
                "date": 0.57,
                "morning_temp_c": 0.77,
                "evening_temp_c": 0.82,
                "daily_forecast_mw": 0.94,
            },
        )
        self.assertEqual(len(forecasts), 7)
        warnings = _extraction_warnings(fallback_used, combined_nlh=False)
        self.assertIn("fallback_column_centers", warnings)


if __name__ == "__main__":
    unittest.main()
