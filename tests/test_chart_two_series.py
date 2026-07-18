import json
import math
import sys
import unittest
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import pubnl_extract.chart as chart_module
from pubnl_extract.chart import (
    _stroke_centerline,
    calibrate_linear_axis,
    extract_chart,
    peak_from_points,
)
from pubnl_extract.families import detect_family
from pubnl_extract.hourly import aggregate_hourly
from pubnl_extract.models import DemandScope, TemplateFamily
from pubnl_extract.parsers.family_ab import parse_family_ab
from pubnl_extract.pdf_layout import (
    PageLayout,
    VectorPath,
    WordBox,
    read_pdf_layout,
)
from pubnl_extract.scalars import parse_common_scalars
from pubnl_extract.validation import validate_report


TWO_SERIES_CODES = {
    TemplateFamily.EARLY_PRE_SECTION: (
        "nlh_system_supply",
        "nlh_system_demand",
    ),
    TemplateFamily.NLH_FIVE_DAY_SECTIONED: (
        "nlh_system_supply",
        "nlh_system_demand",
    ),
    TemplateFamily.ISLAND_SEVEN_DAY_V1: (
        "island_supply",
        "island_demand",
    ),
}

# Every entry must name a report whose chart has a genuinely non-unique peak.
# Those reports still have to meet the MW tolerance and emit an explicit warning;
# unique-peak reports must also meet the time tolerance.
FLAT_PEAK_AMBIGUITY = {
    "2014_11__2014-11-30.pdf": (
        "the plotted maximum is level at 17:00 and 17:05"
    ),
    "2017_06__Island Supply and Demand Report - 2017 06 01.pdf": (
        "the plotted maximum is a horizontal plateau"
    ),
    "2017_06__Island Supply and Demand Report - 2017 06 01 Rev1.pdf": (
        "the plotted maximum is a horizontal plateau"
    ),
}


def _minute(time_local: str) -> int:
    hours, minutes = (int(token) for token in time_local.split(":"))
    return hours * 60 + minutes


def _stroked_categories(indices: range) -> VectorPath:
    points = tuple((index + 0.5, float(index)) for index in indices)
    return VectorPath(points=points, stroke=(0.0, 0.2, 0.8), linewidth=1.0)


def _stroked_segment(start: int, end: int) -> VectorPath:
    return VectorPath(
        points=((start + 0.5, float(start)), (end + 0.5, float(end))),
        stroke=(0.0, 0.2, 0.8),
        linewidth=1.0,
    )


def _fill_band(start: int, end: int) -> VectorPath:
    left = start + 0.5
    right = end + 0.5
    return VectorPath(
        points=(
            (left, 10.0),
            (right, 10.0),
            (right, 20.0),
            (left, 20.0),
            (left, 10.0),
        ),
        stroke=None,
        linewidth=0.0,
        fill=(0.0, 0.2, 0.8),
        paints_stroke=False,
        paints_fill=True,
    )


def _page_with_words(*texts: str) -> PageLayout:
    words = tuple(
        WordBox(
            text=text,
            x0=float(index * 20),
            top=10.0,
            x1=float(index * 20 + 15),
            bottom=20.0,
            nx0=0.0,
            ntop=0.0,
            nx1=0.0,
            nbottom=0.0,
        )
        for index, text in enumerate(texts)
    )
    return PageLayout(1, 1000.0, 1000.0, words, ())


class TwoSeriesChartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        manifest = json.loads(
            (ROOT / "tests/fixtures/golden/manifest.json").read_text()
        )
        cls.two_series_reports = [
            row for row in manifest if row["expected_chart_series"] == 2
        ]

    def test_linear_axis_uses_multiple_ticks(self):
        slope, intercept = calibrate_linear_axis(
            [(100.0, 2000.0), (200.0, 1800.0), (300.0, 1600.0)]
        )
        self.assertAlmostEqual(slope, -2.0)
        self.assertAlmostEqual(intercept, 2200.0)

    def test_linear_axis_rejects_large_residual(self):
        with self.assertRaisesRegex(ValueError, "axis residual"):
            calibrate_linear_axis(
                [(100.0, 2000.0), (200.0, 1800.0), (300.0, 1610.0)]
            )

    def test_stroked_centerline_rejects_missing_boundary_geometry(self):
        plot_bbox = (0.0, 0.0, 289.0, 300.0)
        for missing, indices in (
            ("leading", range(1, 289)),
            ("trailing", range(0, 288)),
        ):
            with self.subTest(missing=missing):
                with self.assertRaisesRegex(ValueError, "boundary categories"):
                    _stroke_centerline(
                        (_stroked_categories(indices),),
                        plot_bbox,
                    )

    def test_stroked_centerline_reports_categories_filled_across_a_gap(self):
        plot_bbox = (0.0, 0.0, 289.0, 300.0)
        paths = (
            _stroked_categories(range(0, 24)),
            _stroked_categories(range(36, 289)),
        )

        result = chart_module._stroke_centerline_with_gaps(paths, plot_bbox)

        self.assertEqual(len(result.values), 289)
        self.assertEqual(result.interpolated_indices, tuple(range(24, 36)))
        self.assertEqual(result.values, _stroke_centerline(paths, plot_bbox))

    def test_connected_stroked_segment_is_measured_not_gap_interpolated(self):
        plot_bbox = (0.0, 0.0, 289.0, 300.0)

        result = chart_module._stroke_centerline_with_gaps(
            (_stroked_segment(0, 288),),
            plot_bbox,
        )

        self.assertEqual(len(result.values), 289)
        self.assertEqual(result.interpolated_indices, ())
        self.assertAlmostEqual(result.values[144], 144.0)

    def test_disconnected_one_category_gap_is_reported_for_one_series(self):
        plot_bbox = (0.0, 0.0, 289.0, 300.0)
        result = chart_module._stroke_centerline_with_gaps(
            (_stroked_segment(0, 23), _stroked_segment(25, 288)),
            plot_bbox,
        )

        self.assertEqual(result.interpolated_indices, (24,))
        self.assertEqual(
            chart_module._gap_warnings(
                _page_with_words(),
                {"supply": result.interpolated_indices, "demand": ()},
            ),
            ("chart_geometry_gap_interpolated:02:00-02:00",),
        )

    def test_rounded_bucket_endpoint_outside_tolerance_remains_a_gap(self):
        plot_bbox = (0.0, 0.0, 289.0, 300.0)
        left = VectorPath(
            points=((0.5, 0.0), (24.01, 23.0)),
            stroke=(0.0, 0.2, 0.8),
            linewidth=1.0,
        )
        right = _stroked_segment(25, 288)

        result = chart_module._stroke_centerline_with_gaps(
            (left, right),
            plot_bbox,
        )

        self.assertEqual(result.interpolated_indices, (24,))

    def test_gap_warnings_cover_multiple_disjoint_series_specific_ranges(self):
        warnings = chart_module._gap_warnings(
            _page_with_words(),
            {
                "supply": (10, 11, 100),
                "demand": (50, 51),
            },
        )

        self.assertEqual(
            warnings,
            (
                "chart_geometry_gap_interpolated:00:50-00:55",
                "chart_geometry_gap_interpolated:04:10-04:15",
                "chart_geometry_gap_interpolated:08:20-08:20",
            ),
        )

    def test_singular_daylight_saving_marker_labels_non_hardcoded_gap(self):
        warnings = chart_module._gap_warnings(
            _page_with_words("Daylight", "Saving", "Time", "Change"),
            {"supply": tuple(range(25, 35))},
        )

        self.assertEqual(
            warnings,
            ("daylight_saving_time_gap_interpolated:02:05-02:50",),
        )

    def test_daylight_marker_only_labels_gap_overlapping_missing_hour(self):
        warnings = chart_module._gap_warnings(
            _page_with_words("Daylight", "Savings", "Time", "Change"),
            {
                "supply": tuple(range(24, 36)),
                "demand": (100, 101),
            },
        )

        self.assertEqual(
            warnings,
            (
                "daylight_saving_time_gap_interpolated:02:00-02:55",
                "chart_geometry_gap_interpolated:08:20-08:25",
            ),
        )

    def test_fill_only_centerline_reports_disconnected_geometry_gap(self):
        plot_bbox = (0.0, 0.0, 289.0, 300.0)
        sample_xs = tuple(index + 0.5 for index in range(289))

        result = chart_module._series_centerline_with_gaps(
            (_fill_band(0, 23), _fill_band(36, 288)),
            plot_bbox,
            sample_xs,
        )

        self.assertEqual(len(result.values), 289)
        self.assertEqual(result.interpolated_indices, tuple(range(24, 36)))

    def test_2015_chart_recovers_two_series_and_printed_peak(self):
        path = ROOT / "data/pdfs/2015_03__2015-03-13.pdf"
        layout = read_pdf_layout(path)
        chart = extract_chart(
            layout,
            detect_family(layout.text),
            "fixture",
            "2015-03-13",
        )
        self.assertEqual(
            chart.series_codes,
            ("island_supply", "island_demand"),
        )
        self.assertEqual(len(chart.points), 289)
        peak_mw, peak_time = peak_from_points(chart.points, "island_demand")
        self.assertLessEqual(abs(peak_mw - 1683), 15)
        self.assertLessEqual(abs(_minute(peak_time) - 515), 10)

    def test_early_nlh_chart_keeps_nlh_series_names(self):
        path = ROOT / "data/pdfs/2014_02__2014-02-08.pdf"
        layout = read_pdf_layout(path)
        chart = extract_chart(
            layout,
            detect_family(layout.text),
            "fixture",
            "2014-02-08",
        )
        self.assertEqual(
            chart.series_codes,
            ("nlh_system_supply", "nlh_system_demand"),
        )

    def test_untagged_fill_only_chart_uses_active_fill_color(self):
        path = ROOT / "data/pdfs/2014_01__2014-01-20.pdf"
        layout = read_pdf_layout(path)
        chart = extract_chart(
            layout,
            detect_family(layout.text),
            "fixture",
            "2014-01-20",
        )

        self.assertEqual(len(chart.points), 289)
        self.assertEqual(
            chart.series_codes,
            ("nlh_system_supply", "nlh_system_demand"),
        )
        fill_only_series = [
            vector
            for vector in layout.pages[0].paths
            if len(vector.points) > 250
            and vector.paints_fill
            and not vector.paints_stroke
        ]
        self.assertEqual(len(fill_only_series), 4)
        self.assertEqual(
            {vector.stroke for vector in fill_only_series},
            {(0.0, 0.0, 0.0)},
        )
        self.assertEqual(
            {vector.rendered_color for vector in fill_only_series},
            {
                (0.199951, 0.399902, 0.0),
                (0.0, 0.199951, 0.800781),
            },
        )

    def test_daylight_saving_gap_is_retained_but_explicitly_unmeasured(self):
        path = ROOT / "data/pdfs/2014_03__2014-03-09.pdf"
        layout = read_pdf_layout(path)
        chart = extract_chart(
            layout,
            detect_family(layout.text),
            "fixture",
            "2014-03-09",
        )

        self.assertEqual(len(chart.polylines["nlh_system_demand"]), 289)
        self.assertEqual(len(chart.polylines["nlh_system_supply"]), 289)
        self.assertEqual(len(chart.points), 289)
        self.assertIn(
            "daylight_saving_time_gap_interpolated:02:00-02:55",
            chart.warnings,
        )
        for point in chart.points:
            if 120 <= point.minute_of_day <= 175:
                self.assertEqual(point.method, "pdf_vector_gap_interpolation")
                self.assertEqual(point.confidence, 0.0)
            else:
                self.assertEqual(point.method, "pdf_vector_digitization")
                self.assertGreater(point.confidence, 0.0)

        hourly = aggregate_hourly(chart.points, DemandScope.NLH_SYSTEM)
        self.assertEqual(len(hourly), 24)
        self.assertEqual(hourly[2].hour_start, "02:00")
        self.assertEqual(hourly[2].samples_used, 12)
        self.assertEqual(hourly[2].confidence, 0.0)

        report = parse_family_ab(layout, "fixture", path.name)
        validation = validate_report(
            report,
            chart,
            {"expected_pages": len(layout.pages)},
        )
        self.assertEqual(validation.status, "warning")
        self.assertEqual(validation.table_validation, "pass")
        self.assertEqual(validation.issues, [])

    def test_june_base_and_revision_variants_recover_printed_peaks(self):
        for source_file in (
            "2014_06__2014-06-06.pdf",
            "2014_06__2014-06-06-rev1.pdf",
            "2014_06__2014-06-06-rev2.pdf",
        ):
            with self.subTest(source_file=source_file):
                layout = read_pdf_layout(ROOT / "data/pdfs" / source_file)
                family = detect_family(layout.text)
                chart = extract_chart(
                    layout,
                    family,
                    "fixture",
                    "2014-06-06",
                )
                printed = parse_common_scalars(layout, family)["actual_peak"]
                peak_mw, peak_time = peak_from_points(
                    chart.points,
                    "nlh_system_demand",
                )
                self.assertLessEqual(abs(peak_mw - printed.demand_mw), 15)
                self.assertLessEqual(
                    abs(_minute(peak_time) - _minute(printed.time_local)),
                    10,
                )

    def test_flat_peak_warns_and_selects_earliest_maximum(self):
        path = (
            ROOT
            / "data/pdfs/2017_06__Island Supply and Demand Report - 2017 06 01.pdf"
        )
        layout = read_pdf_layout(path)
        chart = extract_chart(
            layout,
            detect_family(layout.text),
            "fixture",
            "2017-06-01",
        )

        self.assertIn("flat_peak_time_ambiguous", chart.warnings)
        _, peak_time = peak_from_points(chart.points, "island_demand")
        self.assertEqual(peak_time, "08:10")

    def test_all_19_golden_a_b_c_charts_pass_bounded_gate(self):
        self.assertEqual(len(self.two_series_reports), 19)
        family_counts = Counter()
        tagging_modes = set()
        names = set()

        for expected in self.two_series_reports:
            source_file = expected["source_file"]
            names.add(source_file)
            tagging_modes.add(expected["expected_tagged"])
            with self.subTest(source_file=source_file):
                path = ROOT / "data/pdfs" / source_file
                layout = read_pdf_layout(path)
                family = detect_family(layout.text)
                family_counts[family] += 1
                scalars = parse_common_scalars(layout, family)
                performance_date = scalars["dates"]["performance_date"]
                self.assertIsNotNone(performance_date)

                chart = extract_chart(
                    layout,
                    family,
                    "fixture",
                    performance_date,
                )
                expected_codes = TWO_SERIES_CODES[family]
                demand_code = expected_codes[1]

                self.assertEqual(chart.series_codes, expected_codes)
                self.assertEqual(len(chart.points), 289)
                self.assertEqual(set(chart.polylines), set(expected_codes))
                self.assertGreaterEqual(chart.confidence, 0.7)
                self.assertEqual(chart.points[0].minute_of_day, 0)
                self.assertEqual(chart.points[0].time_local, "00:00")
                self.assertEqual(chart.points[-1].minute_of_day, 1440)
                self.assertEqual(chart.points[-1].time_local, "24:00")

                expected_gap_minutes = (
                    set(range(120, 180, 5))
                    if source_file == "2014_03__2014-03-09.pdf"
                    else set()
                )
                for point in chart.points:
                    self.assertEqual(set(point.values_mw), set(expected_codes))
                    self.assertEqual(
                        point.method,
                        (
                            "pdf_vector_gap_interpolation"
                            if point.minute_of_day in expected_gap_minutes
                            else "pdf_vector_digitization"
                        ),
                    )
                    for value in point.values_mw.values():
                        self.assertTrue(math.isfinite(value))
                        self.assertGreaterEqual(value, 0.0)
                        self.assertLessEqual(value, 4000.0)

                printed_peak = scalars["actual_peak"]
                reconstructed_mw, reconstructed_time = peak_from_points(
                    chart.points,
                    demand_code,
                )
                self.assertLessEqual(
                    abs(reconstructed_mw - printed_peak.demand_mw),
                    15,
                )
                ambiguity_warning = "flat_peak_time_ambiguous"
                if source_file in FLAT_PEAK_AMBIGUITY:
                    self.assertIn(ambiguity_warning, chart.warnings)
                else:
                    self.assertNotIn(ambiguity_warning, chart.warnings)
                    self.assertLessEqual(
                        abs(
                            _minute(reconstructed_time)
                            - _minute(printed_peak.time_local)
                        ),
                        10,
                    )

        self.assertEqual(
            family_counts,
            Counter(
                {
                    TemplateFamily.EARLY_PRE_SECTION: 5,
                    TemplateFamily.NLH_FIVE_DAY_SECTIONED: 7,
                    TemplateFamily.ISLAND_SEVEN_DAY_V1: 7,
                }
            ),
        )
        self.assertEqual(tagging_modes, {True, False})
        self.assertTrue(any("rev1" in name.casefold() for name in names))
        self.assertTrue(any("rev2" in name.casefold() for name in names))


if __name__ == "__main__":
    unittest.main()
