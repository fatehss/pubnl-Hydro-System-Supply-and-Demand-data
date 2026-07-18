import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from pubnl_extract.parsers.common import SpatialRow, find_row, region_between, spatial_rows
from pubnl_extract.parsers.family_ab import (
    _forecast_rows,
    _section_peak_row,
    parse_family_ab,
)
from pubnl_extract.pdf_layout import WordBox, read_pdf_layout
from pubnl_extract.scalars import parse_raw_number


ROOT = Path(__file__).resolve().parents[1]
EXPECTED = json.loads((ROOT / "tests/fixtures/golden/expected_reports.json").read_text())
MANIFEST = json.loads((ROOT / "tests/fixtures/golden/manifest.json").read_text())
AB_FAMILIES = {"early_pre_section", "nlh_five_day_sectioned"}
AB_GOLDEN_FILENAMES = tuple(
    entry["source_file"] for entry in MANIFEST if entry["expected_family"] in AB_FAMILIES
)
PREVIOUSLY_FAILING = (
    "2014_01__2014-01-20.pdf",
    "2014_06__2014-06-06.pdf",
    "2014_06__2014-06-06-rev1.pdf",
    "2014_06__2014-06-06-rev2.pdf",
)


class FamilyABTests(unittest.TestCase):
    @staticmethod
    def spatial_row(text):
        word = WordBox(text, 0, 0, 1000, 10, 0, 0, 1, 0.01)
        return SpatialRow(0, (word,))

    def assert_anchor(self, filename):
        expected = EXPECTED[filename]
        report = parse_family_ab(
            read_pdf_layout(ROOT / "data/pdfs" / filename),
            document_sha256="fixture",
            source_filename=filename,
        )
        self.assertEqual(report.dates["performance_date"], expected["performance_date"])
        self.assertEqual(report.demand_scope.value, "nlh_system")
        self.assertEqual(report.outlook["available_supply_mw"].value, expected["available_supply_mw"])
        self.assertEqual(report.outlook["peak_forecast_mw"].value, expected["peak_forecast_mw"])
        self.assertEqual(len(report.forecast_rows), 5)

    def test_family_a_anchor(self):
        self.assert_anchor("2014_02__2014-02-08.pdf")

    def test_family_b_anchor_and_total_island_peak(self):
        filename = "2014_07__2014-07-28.pdf"
        self.assert_anchor(filename)
        report = parse_family_ab(read_pdf_layout(ROOT / "data/pdfs" / filename), "fixture", filename)
        island = next(row for row in report.additional_peaks if row["scope"] == "island_interconnected")
        self.assertEqual(island["demand_mw"], 768)
        self.assertEqual(island["time_local"], "12:10")

    def test_family_b_section_three_accepts_spatially_split_peak_numbers(self):
        filename = "2014_09__2014-09-01.pdf"
        report = parse_family_ab(
            read_pdf_layout(ROOT / "data/pdfs" / filename), "fixture", filename
        )
        self.assertEqual(
            (report.actual_peak.demand_mw, report.actual_peak.time_local),
            (586, "20:45"),
        )
        self.assertEqual(
            [
                (peak["kind"], peak["demand_mw"], peak["time_local"])
                for peak in report.additional_peaks
            ],
            [
                ("actual_island", 717, "20:20"),
                ("forecast_island", 725, None),
            ],
        )

    def test_family_b_section_peak_rejects_ambiguous_fragment_sequences(self):
        hostile = (
            "Actual NLH System Island Interconnected Peak Demand 1 20:45 1 200 3 MW",
            "Actual NLH System Island Interconnected Peak Demand 1 20:45 10 100 MW",
            "Actual NLH System Island Interconnected Peak Demand 1 20:45 1 25 MW",
        )
        for text in hostile:
            with self.subTest(text=text):
                with self.assertRaisesRegex(
                    ValueError, "Section 3 peak row not found|implausible"
                ):
                    _section_peak_row(
                        [self.spatial_row(text)],
                        "Actual NLH System Island Interconnected Peak Demand",
                        actual=True,
                    )

    def test_family_b_section_peak_accepts_only_audited_split_shapes(self):
        cases = {
            "Actual NLH System Island Interconnected Peak Demand 1 12:20 1 ,170 MW": 1170,
            "Actual NLH System Island Interconnected Peak Demand 1 20:45 5 86 MW": 586,
            "Actual NLH System Island Interconnected Peak Demand 1 08:30 1,011 MW": 1011,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                value, _ = _section_peak_row(
                    [self.spatial_row(text)],
                    "Actual NLH System Island Interconnected Peak Demand",
                    actual=True,
                )
                self.assertEqual(value, expected)

    def test_family_b_cross_section_forecast_disagreements_are_preserved(self):
        expected = {
            "2014_03__2014-03-20.pdf": (1150, 1350),
            "2014_05__2014-05-02.pdf": (925, 1000),
            "2014_05__2014-05-05.pdf": (1050, 1000),
            "2014_05__2014-05-06.pdf": (1025, 1000),
        }
        for filename, (outlook_value, section_value) in expected.items():
            with self.subTest(filename=filename):
                report = parse_family_ab(
                    read_pdf_layout(ROOT / "data/pdfs" / filename),
                    "fixture",
                    filename,
                )
                self.assertEqual(
                    report.outlook["peak_forecast_mw"].value, outlook_value
                )
                section_peak = next(
                    peak
                    for peak in report.additional_peaks
                    if peak["kind"] == "forecast_nlh_section_3"
                )
                self.assertEqual(section_peak["demand_mw"], section_value)
                self.assertEqual(section_peak["source"], "printed_section_3")
                self.assertIn(
                    "section_3_nlh_forecast_peak_disagrees_with_outlook",
                    report.extraction["warnings"],
                )

    def test_blank_total_island_forecast_is_explicitly_warned_and_absent(self):
        filename = "2014_09__2014-09-16.pdf"
        report = parse_family_ab(
            read_pdf_layout(ROOT / "data/pdfs" / filename), "fixture", filename
        )
        self.assertFalse(
            any(
                peak["kind"] == "forecast_island"
                for peak in report.additional_peaks
            )
        )
        self.assertIn(
            "source_blank_forecast_total_island_peak",
            report.extraction["warnings"],
        )

    def test_null_section_forecasts_preserve_source_null_semantics(self):
        filename = "2014_10__2014-10-05.pdf"
        report = parse_family_ab(
            read_pdf_layout(ROOT / "data/pdfs" / filename), "fixture", filename
        )
        self.assertEqual(
            (report.outlook["peak_forecast_mw"].raw,
             report.outlook["peak_forecast_mw"].value),
            ("-", None),
        )
        self.assertEqual(
            [peak["kind"] for peak in report.additional_peaks],
            ["actual_island"],
        )
        self.assertEqual(len(report.forecast_rows), 5)
        self.assertTrue(
            all(
                row.morning_temp_c is None
                and row.evening_temp_c is None
                and row.morning_demand_mw is None
                and row.evening_demand_mw is None
                for row in report.forecast_rows
            )
        )
        self.assertIn(
            "source_null_forecast_nlh_section_3",
            report.extraction["warnings"],
        )
        self.assertIn(
            "source_blank_forecast_total_island_peak",
            report.extraction["warnings"],
        )
        self.assertIn(
            "source_blank_five_day_forecast_values",
            report.extraction["warnings"],
        )

    def test_overprinted_trailing_dash_forecast_cell_preserves_raw_and_value(self):
        filename = "2014_06__2014-06-12.pdf"
        report = parse_family_ab(
            read_pdf_layout(ROOT / "data/pdfs" / filename), "fixture", filename
        )
        affected = report.forecast_rows[-1].morning_demand_mw
        self.assertEqual((affected.raw, affected.value, affected.unit), ("700 -", 700, "MW"))
        self.assertEqual(report.forecast_rows[-1].evening_demand_mw.value, 675)
        self.assertIn(
            "source_overprinted_trailing_dash_forecast_cell",
            report.extraction["warnings"],
        )

    def test_trailing_dash_recovery_rejects_unspaced_or_repeated_dashes(self):
        for raw in ("700-", "700 --", "700 - -", "700 - 675"):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    parse_raw_number(raw, "MW")

    def test_all_twelve_ab_golden_manifest_pdfs_have_five_rows(self):
        self.assertEqual(len(AB_GOLDEN_FILENAMES), 12)
        for filename in AB_GOLDEN_FILENAMES:
            with self.subTest(filename=filename):
                report = parse_family_ab(
                    read_pdf_layout(ROOT / "data/pdfs" / filename),
                    "fixture",
                    filename,
                )
                self.assertEqual(len(report.forecast_rows), 5)

    def test_four_previously_failing_ab_pdfs_are_pinned(self):
        expected = {
            "2014_01__2014-01-20.pdf": {
                "actual": (1175, "17:20"),
                "forecast_raw": "1,350",
                "forecast_value": 1350,
                "revision": (0, None),
            },
            "2014_06__2014-06-06.pdf": {
                "actual": (623, "11:45"),
                "forecast_raw": "6 50",
                "forecast_value": 650,
                "revision": (0, None),
            },
            "2014_06__2014-06-06-rev1.pdf": {
                "actual": (623, "11:45"),
                "forecast_raw": "6 50",
                "forecast_value": 650,
                "revision": (1, "2014-06-09"),
            },
            "2014_06__2014-06-06-rev2.pdf": {
                "actual": (623, "11:45"),
                "forecast_raw": "6 50",
                "forecast_value": 650,
                "revision": (2, "2014-06-16"),
            },
        }
        self.assertEqual(tuple(expected), PREVIOUSLY_FAILING)
        for filename, wanted in expected.items():
            with self.subTest(filename=filename):
                report = parse_family_ab(
                    read_pdf_layout(ROOT / "data/pdfs" / filename),
                    "fixture",
                    filename,
                )
                self.assertEqual(
                    (report.actual_peak.demand_mw, report.actual_peak.time_local),
                    wanted["actual"],
                )
                self.assertEqual(
                    report.outlook["peak_forecast_mw"].raw,
                    wanted["forecast_raw"],
                )
                self.assertEqual(
                    report.outlook["peak_forecast_mw"].value,
                    wanted["forecast_value"],
                )
                self.assertEqual(
                    (
                        report.revision["filename_revision"],
                        report.revision["internal_revision_date"],
                    ),
                    wanted["revision"],
                )

    def test_spatial_label_and_region_matching_normalize_unicode_hyphens(self):
        def row(text, top):
            word = WordBox(text, 0, top, 100, top + 10, 0, top / 100, 1, (top + 10) / 100)
            return SpatialRow(top, (word,))

        rows = [
            row("Five‐Day Forecast", 10),
            row("table row", 20),
            row("Supply‐Notes", 30),
        ]
        self.assertEqual(find_row(rows, "Five-Day Forecast"), 0)
        self.assertEqual(
            region_between(rows, "Five-Day Forecast", "Supply-Notes"),
            [rows[1]],
        )

    def test_forecast_scan_stops_at_notes_boundary(self):
        layout = read_pdf_layout(ROOT / "data/pdfs/2014_02__2014-02-08.pdf")
        rows = spatial_rows(layout.pages[0])
        heading = find_row(rows, "Five-Day Forecast")
        notes = find_row(rows[heading + 1 :], "Notes:") + heading + 1
        forecast_indices = [
            index
            for index, row in enumerate(rows[heading + 1 : notes], heading + 1)
            if any(word.text.rstrip(",").lower() in {
                "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"
            } for word in row.words)
        ]
        self.assertEqual(len(forecast_indices), 5)
        late_row = rows.pop(forecast_indices[-1])
        notes = find_row(rows[heading + 1 :], "Notes:") + heading + 1
        rows.insert(notes + 1, late_row)
        with self.assertRaisesRegex(ValueError, "found 4"):
            _forecast_rows(rows)

    def test_forecast_rows_preserve_dates_columns_and_raw_values(self):
        expected_rows = {
            "2014_02__2014-02-08.pdf": [
                ("2014-02-09", "-9", "-11", "1,325", "1,450"),
                ("2014-02-10", "-16", "-12", "1,525", "1,425"),
                ("2014-02-11", "-13", "-11", "1,525", "1,475"),
                ("2014-02-12", "-15", "-10", "1,525", "1,425"),
                ("2014-02-13", "-10", "-4", "1,350", "1,300"),
            ],
            "2014_07__2014-07-28.pdf": [
                ("2014-07-29", "15", "21", "625", "650"),
                ("2014-07-30", "21", "27", "625", "650"),
                ("2014-07-31", "19", "26", "625", "625"),
                ("2014-08-01", "20", "23", "625", "575"),
                ("2014-08-02", "17", "23", "600", "575"),
            ],
        }
        for filename, expected in expected_rows.items():
            with self.subTest(filename=filename):
                report = parse_family_ab(
                    read_pdf_layout(ROOT / "data/pdfs" / filename),
                    "fixture",
                    filename,
                )
                actual = [
                    (
                        row.forecast_date,
                        row.morning_temp_c.raw,
                        row.evening_temp_c.raw,
                        row.morning_demand_mw.raw,
                        row.evening_demand_mw.raw,
                    )
                    for row in report.forecast_rows
                ]
                self.assertEqual(actual, expected)
                self.assertEqual([row.horizon_day for row in report.forecast_rows], list(range(1, 6)))
                self.assertTrue(all(row.daily_forecast_mw is None for row in report.forecast_rows))
                self.assertTrue(all(row.adjusted_mw is None for row in report.forecast_rows))

    def test_nlh_actual_and_island_additional_peaks_remain_distinct(self):
        expected_island = {
            "2014_02__2014-02-08.pdf": [("actual_island", 1515, "18:05"), ("forecast_island", 1700, None)],
            "2014_07__2014-07-28.pdf": [("actual_island", 768, "12:10"), ("forecast_island", 750, None)],
        }
        for filename, expected in expected_island.items():
            with self.subTest(filename=filename):
                report = parse_family_ab(
                    read_pdf_layout(ROOT / "data/pdfs" / filename),
                    "fixture",
                    filename,
                )
                self.assertEqual(report.actual_peak.scope.value, "nlh_system")
                actual = [
                    (peak["kind"], peak["demand_mw"], peak["time_local"])
                    for peak in report.additional_peaks
                    if peak["scope"] == "island_interconnected"
                ]
                self.assertEqual(actual, expected)

    def test_revision_metadata_and_unavailable_fields_are_explicit(self):
        filename = "2014_02__2014-02-08.pdf"
        report = parse_family_ab(
            read_pdf_layout(ROOT / "data/pdfs" / filename),
            "fixture",
            "2014_02__2014-02-08-rev2.pdf",
        )
        self.assertEqual(
            report.revision,
            {
                "filename_revision": 2,
                "internal_revision_date": None,
                "is_latest_version": False,
            },
        )
        for field in ("generation_mw", "purchases_mw", "other_generation_mw", "net_imports_mw"):
            with self.subTest(field=field):
                self.assertIsNone(report.outlook[field])
        self.assertEqual(
            report.peak_exports,
            {"exports_at_peak_mw": None, "lil_net_imports_mwh": None},
        )


if __name__ == "__main__":
    unittest.main()
