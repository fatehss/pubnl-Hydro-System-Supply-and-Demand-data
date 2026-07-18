from __future__ import annotations

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import pubnl_extract.chart as chart_module
from pubnl_extract.chart import extract_chart, peak_from_points
from pubnl_extract.families import detect_family
from pubnl_extract.hourly import aggregate_hourly
from pubnl_extract.models import DemandScope
from pubnl_extract.pdf_layout import read_pdf_layout


SOURCE = (
    ROOT
    / "data/pdfs"
    / "2018_11__Island Supply and Demand Report - 2018 11 05.pdf"
)
FULL_DAY_SOURCES = {
    "2016-11-06": ROOT / "data/pdfs/2016_11__2016-11-06.pdf",
    "2022-11-06": (
        ROOT
        / "data/pdfs/2022_11__2022-11-07_NLH_Island Supply and Demand Report.pdf"
    ),
}
PARTIAL_SERIES_SOURCES = {
    "2019-11-03": (
        ROOT
        / "data/pdfs/2019_11__2019-11-04 - Island Supply and Demand Report.pdf"
    ),
    "2021-11-07": (
        ROOT
        / "data/pdfs/2021_11__2021-11-08_NLH_Island Supply and Demand Report.pdf"
    ),
}


def _minute(clock: str) -> int:
    hour, minute = (int(part) for part in clock.split(":"))
    return hour * 60 + minute


class DstFallBackChartTests(unittest.TestCase):
    def test_fall_back_detection_is_date_aware_and_narrow(self):
        self.assertTrue(chart_module._is_dst_fall_back_date("2018-11-04"))
        self.assertTrue(chart_module._is_dst_fall_back_date("2024-11-03"))
        self.assertTrue(chart_module._is_dst_fall_back_date("2026-11-01"))
        self.assertFalse(chart_module._is_dst_fall_back_date("2018-11-03"))
        self.assertFalse(chart_module._is_dst_fall_back_date("2018-03-11"))
        self.assertFalse(chart_module._is_dst_fall_back_date("not-a-date"))

    def test_25_hour_source_axis_maps_to_289_canonical_wall_clock_points(self):
        source = tuple(float(index) for index in range(289))

        canonical = chart_module._canonicalize_fall_back_values(source)

        self.assertEqual(len(canonical), 289)
        self.assertEqual(canonical[:12], source[:12])
        self.assertEqual(canonical[12], (source[12] + source[24]) / 2)
        self.assertEqual(canonical[23], (source[23] + source[35]) / 2)
        self.assertEqual(canonical[24], source[36])
        self.assertEqual(canonical[276], source[288])
        self.assertEqual(canonical[277:], (source[288],) * 12)

    def test_complete_301_point_axis_maps_without_tail_imputation(self):
        source = tuple(float(index) for index in range(301))

        canonical = chart_module._canonicalize_fall_back_values(source)

        self.assertEqual(len(canonical), 289)
        self.assertEqual(canonical[:12], source[:12])
        self.assertEqual(canonical[12], (source[12] + source[24]) / 2)
        self.assertEqual(canonical[23], (source[23] + source[35]) / 2)
        self.assertEqual(canonical[24:], source[36:])

    def test_source_indices_preserve_elapsed_axis_overlay_geometry(self):
        self.assertEqual(
            chart_module.source_indices_for_canonical_index(0, "2018-11-04"),
            (0,),
        )
        self.assertEqual(
            chart_module.source_indices_for_canonical_index(12, "2018-11-04"),
            (12, 24),
        )
        self.assertEqual(
            chart_module.source_indices_for_canonical_index(24, "2018-11-04"),
            (36,),
        )
        self.assertEqual(
            chart_module.source_indices_for_canonical_index(276, "2018-11-04"),
            (288,),
        )
        self.assertEqual(
            chart_module.source_indices_for_canonical_index(277, "2018-11-04"),
            (),
        )
        self.assertEqual(
            chart_module.source_indices_for_canonical_index(24, "2018-11-03"),
            (24,),
        )

    def test_2018_fall_back_peak_uses_printed_local_time_and_audited_methods(self):
        layout = read_pdf_layout(SOURCE)
        chart = extract_chart(
            layout,
            detect_family(layout.text),
            "fixture",
            "2018-11-04",
        )

        peak_mw, peak_time = peak_from_points(
            chart.points, "demand_plus_lil_ml_exports"
        )
        self.assertAlmostEqual(peak_mw, 1013.0, delta=2.0)
        self.assertEqual(peak_time, "17:10")
        self.assertEqual(len(chart.points), 289)
        self.assertEqual(
            {point.method for point in chart.points[12:24]},
            {"pdf_vector_dst_overlap_average"},
        )
        self.assertEqual(
            {point.method for point in chart.points[277:]},
            {"pdf_vector_dst_tail_hold"},
        )
        self.assertTrue(
            all(point.confidence == 0.0 for point in chart.points[277:])
        )
        self.assertIn(
            "daylight_saving_time_overlap_averaged:01:00-01:55",
            chart.warnings,
        )
        self.assertIn(
            "daylight_saving_time_tail_imputed:23:05-24:00",
            chart.warnings,
        )

        hourly = aggregate_hourly(
            chart.points, DemandScope.ISLAND_INTERCONNECTED
        )
        self.assertEqual(len(hourly), 24)
        self.assertEqual(hourly[1].samples_used, 12)
        self.assertGreater(hourly[1].confidence, 0.0)
        self.assertEqual(hourly[23].confidence, 0.0)

    def test_complete_fall_back_axes_recover_printed_peak_without_tail_hold(self):
        expected = {
            "2016-11-06": (1140.0, "17:45"),
            "2022-11-06": (1134.0, "17:05"),
        }
        for performance_date, source in FULL_DAY_SOURCES.items():
            with self.subTest(performance_date=performance_date):
                layout = read_pdf_layout(source)
                chart = extract_chart(
                    layout,
                    detect_family(layout.text),
                    "fixture",
                    performance_date,
                )
                demand_code = (
                    "island_demand"
                    if performance_date == "2016-11-06"
                    else "demand_plus_lil_ml_exports"
                )
                peak_mw, peak_time = peak_from_points(
                    chart.points, demand_code
                )
                printed_mw, printed_time = expected[performance_date]

                self.assertAlmostEqual(peak_mw, printed_mw, delta=2.0)
                if performance_date == "2016-11-06":
                    printed_point = chart.points[_minute(printed_time) // 5]
                    self.assertAlmostEqual(
                        printed_point.values_mw[demand_code],
                        peak_mw,
                        delta=0.1,
                    )
                    self.assertIn("flat_peak_time_ambiguous", chart.warnings)
                else:
                    self.assertLessEqual(
                        abs(_minute(peak_time) - _minute(printed_time)),
                        10,
                    )
                self.assertNotIn(
                    "daylight_saving_time_tail_imputed:23:05-24:00",
                    chart.warnings,
                )
                self.assertTrue(
                    all(
                        point.method != "pdf_vector_dst_tail_hold"
                        for point in chart.points
                    )
                )
                hourly = aggregate_hourly(
                    chart.points, DemandScope.ISLAND_INTERCONNECTED
                )
                self.assertGreater(hourly[23].confidence, 0.0)

    def test_partial_301_point_series_gets_only_a_bounded_tail_hold(self):
        expected = {
            "2019-11-03": (1007.0, "17:05"),
            "2021-11-07": (985.0, "17:10"),
        }
        for performance_date, source in PARTIAL_SERIES_SOURCES.items():
            with self.subTest(performance_date=performance_date):
                layout = read_pdf_layout(source)
                chart = extract_chart(
                    layout,
                    detect_family(layout.text),
                    "fixture",
                    performance_date,
                )
                peak_mw, peak_time = peak_from_points(
                    chart.points, "demand_plus_lil_ml_exports"
                )
                printed_mw, printed_time = expected[performance_date]

                self.assertAlmostEqual(peak_mw, printed_mw, delta=2.0)
                self.assertLessEqual(
                    abs(_minute(peak_time) - _minute(printed_time)), 10
                )
                self.assertEqual(
                    len(chart.polylines["demand_plus_lil_ml_exports"]),
                    289,
                )
                self.assertEqual(
                    {point.method for point in chart.points[277:]},
                    {"pdf_vector_dst_tail_hold"},
                )
                self.assertTrue(
                    all(
                        point.confidence == 0.0
                        for point in chart.points[277:]
                    )
                )
                self.assertIn(
                    "daylight_saving_time_tail_imputed:23:05-24:00",
                    chart.warnings,
                )


if __name__ == "__main__":
    unittest.main()
