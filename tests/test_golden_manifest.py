import json
import unittest
from collections import Counter
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PdfReadError


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "tests/fixtures/golden/manifest.json"
EXPECTED = ROOT / "tests/fixtures/golden/expected_reports.json"
CORRUPT_SOURCE = "2022_01__2022-01-07_NLH_Island Supply and Demand Report.pdf"
SOURCE_CHECKABLE_STATUSES = {"readable", "readable_warning", "non_daily"}
EXPECTED_ANCHORS = {
    "2014_02__2014-02-08.pdf": {
        "family": "A",
        "performance_date": "2014-02-08",
        "filed_date": None,
        "outlook_date": "2014-02-09",
        "demand_scope": "nlh_system",
        "actual_peak_mw": 1362,
        "actual_peak_time": "17:55",
        "available_supply_mw": 1670,
        "peak_forecast_mw": 1450,
        "forecast_rows": 5,
        "chart_series": 2,
    },
    "2014_07__2014-07-28.pdf": {
        "family": "B",
        "performance_date": "2014-07-28",
        "filed_date": "2014-07-29",
        "outlook_date": "2014-07-29",
        "demand_scope": "nlh_system",
        "actual_peak_mw": 634,
        "actual_peak_time": "11:50",
        "available_supply_mw": 915,
        "peak_forecast_mw": 650,
        "total_island_peak_mw": 768,
        "total_island_peak_time": "12:10",
        "forecast_rows": 5,
        "chart_series": 2,
    },
    "2016_06__2016-06-21.pdf": {
        "family": "C",
        "performance_date": "2016-06-21",
        "filed_date": "2016-06-22",
        "outlook_date": "2016-06-22",
        "demand_scope": "island_interconnected",
        "actual_peak_mw": 783,
        "actual_peak_time": "11:55",
        "available_supply_mw": 1345,
        "generation_mw": 1030,
        "purchases_mw": 140,
        "other_generation_mw": 175,
        "peak_forecast_mw": 785,
        "forecast_rows": 7,
        "chart_series": 2,
    },
    "2021_02__2021-02-11_NLH_Island Supply and Demand Report.pdf": {
        "family": "D",
        "performance_date": "2021-02-10",
        "filed_date": "2021-02-11",
        "outlook_date": "2021-02-11",
        "demand_scope": "island_interconnected",
        "actual_peak_mw": 1362,
        "actual_peak_time": "18:00",
        "available_supply_mw": 2050,
        "generation_mw": 1690,
        "purchases_mw": 125,
        "other_generation_mw": 235,
        "net_imports_mw": None,
        "peak_forecast_mw": 1505,
        "forecast_rows": 7,
        "chart_series": 4,
    },
    "2025_02__2025-02-27_NLH_Island Supply and Demand Report.pdf": {
        "family": "E",
        "performance_date": "2025-02-26",
        "filed_date": "2025-02-27",
        "outlook_date": "2025-02-27",
        "demand_scope": "island_interconnected",
        "actual_peak_mw": 1253,
        "actual_peak_time": "16:55",
        "available_supply_mw": 1997,
        "generation_mw": 1480,
        "purchases_mw": 150,
        "other_generation_mw": 210,
        "net_imports_mw": 157,
        "peak_forecast_mw": 1580,
        "exports_at_peak_mw": 381,
        "lil_net_imports_mwh": 2600,
        "forecast_rows": 7,
        "chart_series": 4,
    },
}


class GoldenManifestTests(unittest.TestCase):
    def test_manifest_has_exactly_37_existing_unique_sources(self):
        rows = json.loads(MANIFEST.read_text())
        names = [row["source_file"] for row in rows]
        self.assertEqual(len(rows), 37)
        self.assertEqual(len(names), len(set(names)))
        self.assertTrue(all((ROOT / "data/pdfs" / name).is_file() for name in names))

    def test_manifest_covers_families_and_expected_failures(self):
        rows = json.loads(MANIFEST.read_text())
        families = Counter(row["expected_family"] for row in rows)
        for family in (
            "early_pre_section",
            "nlh_five_day_sectioned",
            "island_seven_day_v1",
            "exports_aware_v2",
            "modern_exports_v3",
        ):
            self.assertGreaterEqual(families[family], 5)
        self.assertEqual(sum(row["expected_status"] == "unreadable" for row in rows), 1)
        self.assertEqual(sum(row["expected_status"] == "non_daily" for row in rows), 2)

    def test_manifest_page_and_tag_metadata_matches_sources(self):
        rows = json.loads(MANIFEST.read_text())
        unreadable_sources = []

        for row in rows:
            source = ROOT / "data/pdfs" / row["source_file"]
            with self.subTest(source_file=row["source_file"]):
                if row["expected_status"] == "unreadable":
                    unreadable_sources.append(row["source_file"])
                    self.assertIsNone(row["expected_pages"])
                    self.assertFalse(row["expected_tagged"])
                    with self.assertLogs("pypdf", level="WARNING"), self.assertRaises(PdfReadError):
                        PdfReader(source, strict=False)
                    continue

                self.assertIn(row["expected_status"], SOURCE_CHECKABLE_STATUSES)
                reader = PdfReader(source, strict=False)
                self.assertEqual(len(reader.pages), row["expected_pages"])
                self.assertEqual(
                    "/StructTreeRoot" in reader.trailer["/Root"],
                    row["expected_tagged"],
                )

        self.assertEqual(unreadable_sources, [CORRUPT_SOURCE])

    def test_five_anchor_reports_have_exact_truth(self):
        self.assertEqual(json.loads(EXPECTED.read_text()), EXPECTED_ANCHORS)


if __name__ == "__main__":
    unittest.main()
