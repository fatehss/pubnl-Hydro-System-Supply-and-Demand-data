import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from pubnl_extract.models import TemplateFamily
from pubnl_extract.parsers.common import SpatialRow
from pubnl_extract.parsers.family_de import (
    _raw_after_labels,
    _section_actual_peak,
    parse_family_de,
)
from pubnl_extract.pdf_layout import WordBox, read_pdf_layout


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = json.loads((ROOT / "tests/fixtures/golden/manifest.json").read_text())
DE_FAMILIES = {"exports_aware_v2", "modern_exports_v3"}
DE_GOLDEN_ENTRIES = tuple(
    entry for entry in MANIFEST if entry["expected_family"] in DE_FAMILIES
)
DE_GOLDEN_FILENAMES = tuple(entry["source_file"] for entry in DE_GOLDEN_ENTRIES)


class FamilyDETests(unittest.TestCase):
    @staticmethod
    def spatial_row(text):
        word = WordBox(text, 0, 0, 1000, 10, 0, 0, 1, 0.01)
        return SpatialRow(0, (word,))

    def parse(self, filename, document_sha256="fixture"):
        return parse_family_de(
            read_pdf_layout(ROOT / "data/pdfs" / filename),
            document_sha256,
            filename,
        )

    def test_family_d_keeps_dash_import_raw_and_adjusted_forecast(self):
        filename = (
            "2021_02__2021-02-11_NLH_Island Supply and Demand Report.pdf"
        )
        report = self.parse(filename)

        self.assertIsNone(report.outlook["net_imports_mw"].value)
        self.assertEqual(report.outlook["net_imports_mw"].raw, "-")
        self.assertEqual(report.outlook["net_imports_mw"].unit, "MW")
        self.assertEqual(report.forecast_rows[0].daily_forecast_mw.value, 1480)
        self.assertEqual(report.forecast_rows[0].adjusted_mw.value, 1375)
        self.assertEqual(len(report.forecast_rows), 7)

    def test_early_family_d_maritime_link_lil_imports_preserve_source_values(self):
        expected = {
            "2018_06__Island Supply and Demand Report - 2018 06 02.pdf": (
                "-",
                None,
            ),
            "2018_06__Island Supply and Demand Report - 2018 06 03.pdf": (
                "6 0",
                60,
            ),
            "2018_06__Island Supply and Demand Report - 2018 06 04.pdf": (
                "-",
                None,
            ),
            "2018_06__Island Supply and Demand Report - 2018 06 05.pdf": (
                "-",
                None,
            ),
        }
        for filename, wanted in expected.items():
            with self.subTest(filename=filename):
                report = self.parse(filename)
                imports = report.outlook["net_imports_mw"]
                self.assertEqual(
                    (imports.raw, imports.value, imports.unit),
                    (*wanted, "MW"),
                )
                self.assertNotIn(
                    "source_missing_net_imports_mw",
                    report.extraction["warnings"],
                )

    def test_family_d_separated_import_footnote_colon_preserves_raw_value(self):
        filename = "2018_02__Island Supply and Demand Report - 2018 02 22.pdf"
        report = self.parse(filename)
        imports = report.outlook["net_imports_mw"]
        self.assertEqual(
            (imports.raw, imports.value, imports.unit),
            ("5 0", 50, "MW"),
        )

    def test_import_label_does_not_skip_intervening_prose_to_find_a_number(self):
        tokens = (
            "Maritime",
            "Link/LIL",
            "Imports",
            "Forecast:",
            "60",
            "MW",
        )
        words = tuple(
            WordBox(
                token,
                index * 100,
                0,
                index * 100 + 90,
                10,
                index / 10,
                0,
                index / 10 + 0.09,
                0.01,
            )
            for index, token in enumerate(tokens)
        )
        with self.assertRaisesRegex(
            ValueError, "MW value not found after label"
        ):
            _raw_after_labels(
                [SpatialRow(0, words)],
                ("Maritime Link/LIL Imports",),
            )

    def test_separated_import_footnote_does_not_license_intervening_prose(self):
        tokens = (
            "Maritime",
            "Link",
            "Imports",
            "3",
            ":",
            "Forecast:",
            "50",
            "MW",
        )
        words = tuple(
            WordBox(
                token,
                index * 100,
                0,
                index * 100 + 90,
                10,
                index / 10,
                0,
                index / 10 + 0.09,
                0.01,
            )
            for index, token in enumerate(tokens)
        )
        with self.assertRaisesRegex(
            ValueError, "MW value not found after label"
        ):
            _raw_after_labels(
                [SpatialRow(0, words)],
                ("Maritime Link Imports",),
            )

    def test_family_d_section_three_accepts_spatially_split_actual_peak(self):
        filename = "2018_05__Island Supply and Demand Report - 2018 05 06.pdf"
        report = self.parse(filename)
        actual = next(
            peak
            for peak in report.additional_peaks
            if peak["kind"] == "actual_island"
        )
        self.assertEqual(
            (actual["demand_mw"], actual["time_local"]), (1170, "12:20")
        )

    def test_family_d_section_peak_rejects_ambiguous_fragment_sequences(self):
        hostile = (
            "Actual Island Peak Demand 8 12:20 1 200 3 MW",
            "Actual Island Peak Demand 8 12:20 10 100 MW",
            "Actual Island Peak Demand 8 12:20 1 25 MW",
        )
        for text in hostile:
            with self.subTest(text=text):
                with self.assertRaisesRegex(
                    ValueError,
                    "Section 3 actual Island peak row not found|implausible",
                ):
                    _section_actual_peak([self.spatial_row(text)], None)

    def test_family_d_section_peak_accepts_only_audited_split_shapes(self):
        cases = {
            "Actual Island Peak Demand 8 12:20 1 ,170 MW": 1170,
            "Actual Island Peak Demand 8 20:45 5 86 MW": 586,
            "Actual Island Peak Demand 8 08:30 1,011 MW": 1011,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                value, _ = _section_actual_peak([self.spatial_row(text)], None)
                self.assertEqual(value, expected)

    def test_family_d_cross_section_actual_disagreement_retains_both_facts(self):
        filename = "2022_08__2022-08-10_NLH_Island Supply and Demand Report.pdf"
        report = self.parse(filename)
        self.assertEqual(
            (report.actual_peak.demand_mw, report.actual_peak.time_local),
            (771, "17:50"),
        )
        section_peak = next(
            peak
            for peak in report.additional_peaks
            if peak["kind"] == "actual_island"
        )
        self.assertEqual(
            (section_peak["demand_mw"], section_peak["time_local"]),
            (771, "17:05"),
        )
        self.assertEqual(section_peak["source"], "printed_section_3")
        self.assertIn(
            "section_3_actual_peak_disagrees_with_chart",
            report.extraction["warnings"],
        )

    def test_family_e_extracts_exports_and_has_no_temperature_columns(self):
        filename = (
            "2025_02__2025-02-27_NLH_Island Supply and Demand Report.pdf"
        )
        report = self.parse(filename)

        self.assertEqual(report.outlook["net_imports_mw"].value, 157)
        self.assertEqual(report.peak_exports["exports_at_peak_mw"].value, 381)
        self.assertEqual(report.peak_exports["lil_net_imports_mwh"].value, 2600)
        self.assertIsNone(report.forecast_rows[0].morning_temp_c)
        self.assertEqual(report.forecast_rows[0].daily_forecast_mw.value, 1355)
        self.assertEqual(report.forecast_rows[0].adjusted_mw.value, 1249)

    def test_family_d_anchor_preserves_raw_fields_scope_section_and_provenance(self):
        filename = (
            "2021_02__2021-02-11_NLH_Island Supply and Demand Report.pdf"
        )
        report = self.parse(filename, "family-d-document")

        self.assertEqual(report.template_family, TemplateFamily.EXPORTS_AWARE_V2)
        self.assertEqual(report.document_sha256, "family-d-document")
        self.assertEqual(report.source_filename, filename)
        self.assertEqual(report.demand_scope.value, "island_interconnected")
        self.assertEqual(
            report.dates,
            {
                "performance_date": "2021-02-10",
                "filed_date": "2021-02-11",
                "outlook_date": "2021-02-11",
            },
        )
        self.assertEqual(
            (report.actual_peak.demand_mw, report.actual_peak.time_local),
            (1362, "18:00"),
        )
        expected_outlook = {
            "available_supply_mw": ("2 ,050", 2050, "MW"),
            "generation_mw": ("1 ,690", 1690, "MW"),
            "purchases_mw": ("1 25", 125, "MW"),
            "other_generation_mw": ("2 35", 235, "MW"),
            "net_imports_mw": ("-", None, "MW"),
            "peak_forecast_mw": ("1 ,505", 1505, "MW"),
        }
        for field, expected in expected_outlook.items():
            with self.subTest(field=field):
                value = report.outlook[field]
                self.assertEqual((value.raw, value.value, value.unit), expected)
        self.assertIsNone(report.outlook["nlh_generation_and_purchases_mw"])

        first = report.forecast_rows[0]
        self.assertEqual(first.forecast_date, "2021-02-11")
        self.assertEqual(
            (first.morning_temp_c.raw, first.morning_temp_c.value, first.morning_temp_c.unit),
            ("-8", -8, "C"),
        )
        self.assertEqual(
            (first.evening_temp_c.raw, first.evening_temp_c.value, first.evening_temp_c.unit),
            ("-4", -4, "C"),
        )
        self.assertEqual(
            (
                first.daily_forecast_mw.raw,
                first.daily_forecast_mw.value,
                first.daily_forecast_mw.unit,
            ),
            ("1,480", 1480, "MW"),
        )
        self.assertEqual(
            (first.adjusted_mw.raw, first.adjusted_mw.value, first.adjusted_mw.unit),
            ("1,375", 1375, "MW"),
        )
        self.assertIsNone(first.morning_demand_mw)
        self.assertIsNone(first.evening_demand_mw)
        self.assertEqual(
            report.additional_peaks,
            [
                {
                    "kind": "actual_island",
                    "demand_mw": 1362,
                    "time_local": "18:00",
                    "scope": "island_interconnected",
                    "source": "printed",
                },
                {
                    "kind": "forecast_island",
                    "demand_mw": 1480,
                    "time_local": None,
                    "scope": "island_interconnected",
                    "source": "printed",
                },
            ],
        )
        self.assertEqual(
            report.peak_exports,
            {"exports_at_peak_mw": None, "lil_net_imports_mwh": None},
        )
        self.assertEqual(
            report.chart["series_available"],
            [
                "supply_less_lil_ml_imports",
                "island_supply",
                "demand_plus_lil_ml_exports",
                "island_demand",
            ],
        )
        self.assertEqual(
            report.revision,
            {
                "filename_revision": 0,
                "internal_revision_date": None,
                "is_latest_version": False,
            },
        )

    def test_family_e_anchor_preserves_raw_fields_exports_and_section(self):
        filename = (
            "2025_02__2025-02-27_NLH_Island Supply and Demand Report.pdf"
        )
        report = self.parse(filename, "family-e-document")

        self.assertEqual(report.template_family, TemplateFamily.MODERN_EXPORTS_V3)
        self.assertEqual(report.document_sha256, "family-e-document")
        self.assertEqual(report.source_filename, filename)
        self.assertEqual(report.demand_scope.value, "island_interconnected")
        self.assertEqual(
            report.dates,
            {
                "performance_date": "2025-02-26",
                "filed_date": "2025-02-27",
                "outlook_date": "2025-02-27",
            },
        )
        expected_outlook = {
            "available_supply_mw": ("1 ,997", 1997, "MW"),
            "generation_mw": ("1 ,480", 1480, "MW"),
            "purchases_mw": ("1 50", 150, "MW"),
            "other_generation_mw": ("2 10", 210, "MW"),
            "net_imports_mw": ("1 57", 157, "MW"),
            "peak_forecast_mw": ("1 ,580", 1580, "MW"),
        }
        for field, expected in expected_outlook.items():
            with self.subTest(field=field):
                value = report.outlook[field]
                self.assertEqual((value.raw, value.value, value.unit), expected)
        self.assertIsNone(report.outlook["nlh_generation_and_purchases_mw"])
        self.assertEqual(
            (
                report.peak_exports["exports_at_peak_mw"].raw,
                report.peak_exports["exports_at_peak_mw"].value,
                report.peak_exports["exports_at_peak_mw"].unit,
            ),
            ("381", 381, "MW"),
        )
        self.assertEqual(
            (
                report.peak_exports["lil_net_imports_mwh"].raw,
                report.peak_exports["lil_net_imports_mwh"].value,
                report.peak_exports["lil_net_imports_mwh"].unit,
            ),
            ("2,600", 2600, "MWh"),
        )
        self.assertTrue(
            all(
                row.morning_temp_c is None and row.evening_temp_c is None
                for row in report.forecast_rows
            )
        )
        self.assertEqual(
            report.additional_peaks[1]["demand_mw"],
            report.forecast_rows[0].daily_forecast_mw.value,
        )
        self.assertEqual(
            report.chart["series_available"],
            [
                "island_supply",
                "island_demand",
                "supply_plus_lil_for_ml_exports",
                "demand_plus_ml_exports",
            ],
        )

    def test_all_fifteen_de_golden_pdfs_parse_complete_typed_rows(self):
        self.assertEqual(len(DE_GOLDEN_ENTRIES), 15)
        self.assertEqual(
            sum(
                entry["expected_family"] == "exports_aware_v2"
                for entry in DE_GOLDEN_ENTRIES
            ),
            6,
        )
        self.assertEqual(
            sum(
                entry["expected_family"] == "modern_exports_v3"
                for entry in DE_GOLDEN_ENTRIES
            ),
            9,
        )
        for entry in DE_GOLDEN_ENTRIES:
            filename = entry["source_file"]
            with self.subTest(filename=filename):
                report = self.parse(filename)
                self.assertEqual(report.source_filename, filename)
                self.assertEqual(report.document_sha256, "fixture")
                self.assertEqual(report.demand_scope.value, "island_interconnected")
                self.assertEqual(len(report.forecast_rows), 7)
                self.assertEqual(
                    [row.horizon_day for row in report.forecast_rows],
                    list(range(1, 8)),
                )
                self.assertEqual(len(report.chart["series_available"]), 4)
                for field in (
                    "available_supply_mw",
                    "generation_mw",
                    "purchases_mw",
                    "other_generation_mw",
                    "net_imports_mw",
                    "peak_forecast_mw",
                ):
                    number = report.outlook[field]
                    self.assertIsNotNone(number)
                    self.assertNotEqual(number.raw, "")
                    self.assertEqual(number.unit, "MW")
                self.assertIsNone(
                    report.outlook["nlh_generation_and_purchases_mw"]
                )
                for row in report.forecast_rows:
                    self.assertIsNotNone(row.daily_forecast_mw)
                    self.assertEqual(row.daily_forecast_mw.unit, "MW")
                    self.assertNotEqual(row.daily_forecast_mw.raw, "")
                    self.assertIsNotNone(row.adjusted_mw)
                    self.assertEqual(row.adjusted_mw.unit, "MW")
                    self.assertNotEqual(row.adjusted_mw.raw, "")
                    self.assertIsNone(row.morning_demand_mw)
                    self.assertIsNone(row.evening_demand_mw)
                section_forecast = next(
                    peak
                    for peak in report.additional_peaks
                    if peak["kind"] == "forecast_island"
                )
                self.assertEqual(
                    section_forecast["demand_mw"],
                    report.forecast_rows[0].daily_forecast_mw.value,
                )
                self.assertTrue(
                    all(
                        peak["scope"] == "island_interconnected"
                        for peak in report.additional_peaks
                    )
                )
                expected_warnings = (
                    ["source_filename_date_mismatch"]
                    if entry["expected_status"] == "readable_warning"
                    else []
                )
                self.assertEqual(report.extraction["warnings"], expected_warnings)
                if entry["expected_family"] == "exports_aware_v2":
                    self.assertTrue(
                        all(
                            row.morning_temp_c is not None
                            and row.morning_temp_c.unit == "C"
                            and row.evening_temp_c is not None
                            and row.evening_temp_c.unit == "C"
                            for row in report.forecast_rows
                        )
                    )
                    self.assertEqual(
                        report.peak_exports,
                        {
                            "exports_at_peak_mw": None,
                            "lil_net_imports_mwh": None,
                        },
                    )
                else:
                    self.assertTrue(
                        all(
                            row.morning_temp_c is None
                            and row.evening_temp_c is None
                            for row in report.forecast_rows
                        )
                    )
                    self.assertEqual(
                        report.peak_exports["exports_at_peak_mw"].unit, "MW"
                    )
                    self.assertEqual(
                        report.peak_exports["lil_net_imports_mwh"].unit,
                        "MWh",
                    )

    def test_tagged_and_untagged_early_d_synonyms_keep_dash_imports(self):
        expected = {
            "2018_01__Island Supply and Demand Report - 2018 01 15.pdf": {
                "tagged": True,
                "first": ("-4", "-5", "1,555", "1,446"),
            },
            "2018_01__Island Supply and Demand Report - 2018 01 30.pdf": {
                "tagged": False,
                "first": ("-4", "6", "1,500", "1,372"),
            },
        }
        manifest_tags = {
            entry["source_file"]: entry["expected_tagged"]
            for entry in DE_GOLDEN_ENTRIES
            if entry["source_file"] in expected
        }
        self.assertEqual(
            manifest_tags,
            {filename: values["tagged"] for filename, values in expected.items()},
        )
        for filename, wanted in expected.items():
            with self.subTest(filename=filename):
                report = self.parse(filename)
                self.assertEqual(
                    report.outlook["generation_mw"].value,
                    1610 if wanted["tagged"] else 1430,
                )
                self.assertEqual(
                    report.outlook["purchases_mw"].value,
                    110 if wanted["tagged"] else 135,
                )
                self.assertEqual(report.outlook["net_imports_mw"].raw, "-")
                self.assertIsNone(report.outlook["net_imports_mw"].value)
                first = report.forecast_rows[0]
                self.assertEqual(
                    (
                        first.morning_temp_c.raw,
                        first.evening_temp_c.raw,
                        first.daily_forecast_mw.raw,
                        first.adjusted_mw.raw,
                    ),
                    wanted["first"],
                )

    def test_d_to_e_transition_changes_columns_labels_and_exports(self):
        family_d = self.parse(
            "2024_01__2024-01-25_NLH_Island Supply and Demand Report.pdf"
        )
        family_e = self.parse(
            "2024_01__2024-01-26_NLH_Island Supply and Demand Report.pdf"
        )

        self.assertEqual(family_d.template_family, TemplateFamily.EXPORTS_AWARE_V2)
        self.assertEqual(family_e.template_family, TemplateFamily.MODERN_EXPORTS_V3)
        self.assertEqual(family_d.outlook["net_imports_mw"].value, 427)
        self.assertEqual(family_e.outlook["net_imports_mw"].value, 264)
        self.assertEqual(family_d.forecast_rows[0].morning_temp_c.raw, "-2")
        self.assertIsNone(family_e.forecast_rows[0].morning_temp_c)
        self.assertEqual(
            (
                family_d.forecast_rows[0].daily_forecast_mw.value,
                family_d.forecast_rows[0].adjusted_mw.value,
            ),
            (1710, 1610),
        )
        self.assertEqual(
            (
                family_e.forecast_rows[0].daily_forecast_mw.value,
                family_e.forecast_rows[0].adjusted_mw.value,
            ),
            (1605, 1506),
        )
        self.assertIsNone(family_d.peak_exports["exports_at_peak_mw"])
        self.assertEqual(family_e.peak_exports["exports_at_peak_mw"].value, 162)
        self.assertEqual(family_e.peak_exports["lil_net_imports_mwh"].value, 5819)

    def test_two_page_modern_reports_keep_zero_dash_and_mwh_semantics(self):
        expected = {
            "2024_03__2024-03-31_NLH_Island Supply and Demand Report.pdf": (
                None,
                0,
                224,
                1095,
            ),
            "2024_08__2024-08-28_NLH_Island Supply and Demand Report.pdf": (
                None,
                0,
                0,
                785,
            ),
        }
        page_counts = {
            entry["source_file"]: entry["expected_pages"]
            for entry in DE_GOLDEN_ENTRIES
            if entry["source_file"] in expected
        }
        self.assertEqual(page_counts, {filename: 2 for filename in expected})
        for filename, wanted in expected.items():
            with self.subTest(filename=filename):
                report = self.parse(filename)
                self.assertEqual(report.outlook["net_imports_mw"].raw, "-")
                self.assertEqual(report.outlook["net_imports_mw"].value, wanted[0])
                self.assertEqual(
                    report.peak_exports["exports_at_peak_mw"].value,
                    wanted[1],
                )
                self.assertEqual(
                    report.peak_exports["lil_net_imports_mwh"].value,
                    wanted[2],
                )
                self.assertEqual(
                    report.forecast_rows[0].daily_forecast_mw.value,
                    wanted[3],
                )

    def test_modern_accounting_negative_import_is_numeric(self):
        report = self.parse(
            "2024_04__2024-04-10_NLH_Island Supply and Demand Report.pdf"
        )
        imports = report.outlook["net_imports_mw"]
        self.assertEqual((imports.raw, imports.value, imports.unit), ("( 20)", -20, "MW"))

    def test_base_revision_and_duplicate_provenance_remain_distinct(self):
        base_name = (
            "2025_02__2025-02-23_NLH_Island Supply and Demand Report.pdf"
        )
        revision_name = (
            "2025_02__2025-02-23_NLH_Island Supply and Demand Report_Rev 1.pdf"
        )
        base = self.parse(base_name, "base-document")
        revision = self.parse(revision_name, "revision-document")
        self.assertEqual(
            (
                base.revision["filename_revision"],
                base.revision["internal_revision_date"],
                base.outlook["available_supply_mw"].value,
            ),
            (0, None, 2230),
        )
        self.assertEqual(
            (
                revision.revision["filename_revision"],
                revision.revision["internal_revision_date"],
                revision.outlook["available_supply_mw"].value,
            ),
            (1, "2025-05-08", 2210),
        )
        self.assertEqual(base.document_sha256, "base-document")
        self.assertEqual(revision.document_sha256, "revision-document")
        self.assertEqual(base.source_filename, base_name)
        self.assertEqual(revision.source_filename, revision_name)

        october = self.parse(
            "2023_10__2023-10-01_NLH_Island Supply and Demand Report.pdf",
            "same-document",
        )
        november = self.parse(
            "2023_11__2023-10-01_NLH_Island Supply and Demand Report.pdf",
            "same-document",
        )
        self.assertEqual(october.document_sha256, november.document_sha256)
        self.assertNotEqual(october.source_filename, november.source_filename)
        self.assertEqual(october.dates, november.dates)

    def test_publisher_misnamed_report_uses_content_dates_and_warns(self):
        filename = (
            "2026_01__2025-01-01 - NLH - Island Supply and Demand Report.pdf"
        )
        report = self.parse(filename)

        self.assertEqual(
            report.dates,
            {
                "performance_date": "2025-12-31",
                "filed_date": "2026-01-05",
                "outlook_date": "2026-01-01",
            },
        )
        self.assertIn("source_filename_date_mismatch", report.extraction["warnings"])
        self.assertEqual(report.forecast_rows[0].forecast_date, "2026-01-01")
        self.assertEqual(report.forecast_rows[0].daily_forecast_mw.value, 1240)
        self.assertEqual(report.peak_exports["exports_at_peak_mw"].value, 332)
        self.assertEqual(report.peak_exports["lil_net_imports_mwh"].value, 5393)

    def test_rejects_a_non_de_layout(self):
        filename = "2016_06__2016-06-21.pdf"
        with self.assertRaisesRegex(
            ValueError, "expected Family D/E layout, found island_seven_day_v1"
        ):
            self.parse(filename)


if __name__ == "__main__":
    unittest.main()
