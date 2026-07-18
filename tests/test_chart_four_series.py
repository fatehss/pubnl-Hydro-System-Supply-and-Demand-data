import json
import math
import sys
import unittest
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import pubnl_extract.chart as chart_module
from pubnl_extract.chart import extract_chart, peak_from_points
from pubnl_extract.families import detect_family
from pubnl_extract.models import TemplateFamily
from pubnl_extract.pdf_layout import read_pdf_layout
from pubnl_extract.scalars import parse_common_scalars


D_CODES = (
    "supply_less_lil_ml_imports",
    "island_supply",
    "demand_plus_lil_ml_exports",
    "island_demand",
)
E_CODES = (
    "island_supply",
    "island_demand",
    "supply_plus_lil_for_ml_exports",
    "demand_plus_ml_exports",
)
FAMILY_CODES = {
    TemplateFamily.EXPORTS_AWARE_V2: D_CODES,
    TemplateFamily.MODERN_EXPORTS_V3: E_CODES,
}
DE_FAMILIES = {family.value for family in FAMILY_CODES}
TRANSITION_SOURCE = (
    "2018_01__Island Supply and Demand Report - 2018 01 15.pdf"
)
MISNAMED_WARNING_SOURCE = (
    "2026_01__2025-01-01 - NLH - Island Supply and Demand Report.pdf"
)


def _minute(time_local: str) -> int:
    hours, minutes = (int(token) for token in time_local.split(":"))
    return hours * 60 + minutes


class FourSeriesChartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        manifest = json.loads(
            (ROOT / "tests/fixtures/golden/manifest.json").read_text()
        )
        cls.de_reports = [
            row for row in manifest if row["expected_family"] in DE_FAMILIES
        ]

    def extract(self, filename, document_sha256="fixture"):
        layout = read_pdf_layout(ROOT / "data/pdfs" / filename)
        family = detect_family(layout.text)
        scalars = parse_common_scalars(layout, family)
        performance_date = scalars["dates"]["performance_date"]
        self.assertIsNotNone(performance_date)
        chart = extract_chart(
            layout,
            family,
            document_sha256,
            performance_date,
        )
        return layout, family, scalars, chart

    def test_exports_aware_series_are_not_conflated(self):
        _, _, _, chart = self.extract(
            "2021_02__2021-02-11_NLH_Island Supply and Demand Report.pdf"
        )

        self.assertEqual(chart.series_codes, D_CODES)
        self.assertEqual(len(chart.points), 289)

    def test_modern_screenshot_report_matches_printed_peak(self):
        _, _, scalars, chart = self.extract(
            "2026_03__2026-03-03 - NLH - Island Supply and Demand Report.pdf"
        )

        self.assertEqual(chart.series_codes, E_CODES)
        peak_mw, peak_time = peak_from_points(chart.points, "island_demand")
        printed = scalars["actual_peak"]
        self.assertLessEqual(abs(peak_mw - printed.demand_mw), 15)
        self.assertLessEqual(
            abs(_minute(peak_time) - _minute(printed.time_local)),
            10,
        )

    def test_curve_colors_use_minimum_total_one_to_one_assignment(self):
        legend = (
            ("first", (0.000, 0.0, 0.0)),
            ("second", (0.010, 0.0, 0.0)),
        )
        curve_colors = (
            (0.004, 0.0, 0.0),
            (0.019, 0.0, 0.0),
        )

        assignment = chart_module._minimum_color_assignment(
            legend,
            curve_colors,
        )

        self.assertEqual(
            assignment,
            (
                ("first", curve_colors[0]),
                ("second", curve_colors[1]),
            ),
        )
        self.assertEqual(len({color for _, color in assignment}), 2)

    def test_three_series_transition_warns_without_fabricating_island_demand(self):
        manifest_row = next(
            row
            for row in self.de_reports
            if row["source_file"] == TRANSITION_SOURCE
        )
        _, _, _, chart = self.extract(TRANSITION_SOURCE)

        self.assertEqual(manifest_row["expected_chart_series"], 3)
        self.assertEqual(chart.series_codes, D_CODES[:-1])
        self.assertEqual(
            chart.warnings,
            ("missing_series:island_demand",),
        )
        self.assertNotIn("island_demand", chart.polylines)
        self.assertTrue(
            all("island_demand" not in point.values_mw for point in chart.points)
        )

    def test_misnamed_fill_chart_warns_for_geometry_based_near_flat_peak(self):
        _, family, scalars, chart = self.extract(MISNAMED_WARNING_SOURCE)

        self.assertEqual(family, TemplateFamily.MODERN_EXPORTS_V3)
        self.assertIn("near_flat_peak_time_ambiguous", chart.warnings)
        peak_mw, peak_time = peak_from_points(chart.points, "island_demand")
        printed = scalars["actual_peak"]
        self.assertLessEqual(abs(peak_mw - printed.demand_mw), 15)
        self.assertGreater(
            abs(_minute(peak_time) - _minute(printed.time_local)),
            10,
        )

    def test_all_fifteen_de_charts_pass_bounded_gate(self):
        self.assertEqual(len(self.de_reports), 15)
        self.assertEqual(
            Counter(row["expected_family"] for row in self.de_reports),
            Counter(
                {
                    TemplateFamily.EXPORTS_AWARE_V2.value: 6,
                    TemplateFamily.MODERN_EXPORTS_V3.value: 9,
                }
            ),
        )

        tagging_modes = set()
        page_counts = set()
        source_names = set()
        statuses = set()
        for expected in self.de_reports:
            source_file = expected["source_file"]
            source_names.add(source_file)
            tagging_modes.add(expected["expected_tagged"])
            page_counts.add(expected["expected_pages"])
            statuses.add(expected["expected_status"])
            with self.subTest(source_file=source_file):
                document_sha256 = f"fixture:{source_file}"
                layout, family, scalars, chart = self.extract(
                    source_file,
                    document_sha256,
                )
                expected_codes = FAMILY_CODES[family]
                if source_file == TRANSITION_SOURCE:
                    expected_codes = expected_codes[:-1]

                self.assertEqual(len(layout.pages), expected["expected_pages"])
                self.assertEqual(
                    len(chart.series_codes),
                    expected["expected_chart_series"],
                )
                self.assertEqual(chart.series_codes, expected_codes)
                self.assertEqual(set(chart.polylines), set(expected_codes))
                self.assertEqual(
                    len(
                        {
                            color
                            for _, color in chart_module._detect_legend_colors(
                                layout.pages[0],
                                family,
                                chart.plot_bbox,
                            )
                        }
                    ),
                    len(expected_codes),
                )
                self.assertTrue(
                    all(
                        len(polyline) == 289
                        for polyline in chart.polylines.values()
                    )
                )
                self.assertEqual(len(chart.points), 289)
                self.assertGreaterEqual(chart.confidence, 0.7)
                self.assertEqual(
                    (chart.points[0].minute_of_day, chart.points[0].time_local),
                    (0, "00:00"),
                )
                self.assertEqual(
                    (chart.points[-1].minute_of_day, chart.points[-1].time_local),
                    (1440, "24:00"),
                )

                for point in chart.points:
                    self.assertEqual(point.document_sha256, document_sha256)
                    self.assertEqual(
                        point.performance_date,
                        scalars["dates"]["performance_date"],
                    )
                    self.assertEqual(point.method, "pdf_vector_digitization")
                    self.assertEqual(set(point.values_mw), set(expected_codes))
                    for value in point.values_mw.values():
                        self.assertTrue(math.isfinite(value))
                        self.assertGreaterEqual(value, 0.0)
                        self.assertLessEqual(value, 4000.0)

                if source_file == TRANSITION_SOURCE:
                    self.assertIn(
                        "missing_series:island_demand",
                        chart.warnings,
                    )
                    continue

                peak_code = (
                    "demand_plus_lil_ml_exports"
                    if family == TemplateFamily.EXPORTS_AWARE_V2
                    else "island_demand"
                )
                peak_mw, peak_time = peak_from_points(
                    chart.points,
                    peak_code,
                )
                printed = scalars["actual_peak"]
                self.assertLessEqual(abs(peak_mw - printed.demand_mw), 15)
                if not any(
                    warning.endswith("peak_time_ambiguous")
                    for warning in chart.warnings
                ):
                    self.assertLessEqual(
                        abs(
                            _minute(peak_time)
                            - _minute(printed.time_local)
                        ),
                        10,
                    )

        self.assertEqual(tagging_modes, {True, False})
        self.assertEqual(page_counts, {1, 2})
        self.assertIn("readable_warning", statuses)
        self.assertTrue(any("rev 1" in name.casefold() for name in source_names))
        self.assertIn(TRANSITION_SOURCE, source_names)
        self.assertIn(MISNAMED_WARNING_SOURCE, source_names)


if __name__ == "__main__":
    unittest.main()
