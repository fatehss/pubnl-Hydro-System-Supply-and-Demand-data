import json
import math
import sys
import unittest
from collections import Counter
from dataclasses import replace
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from pubnl_extract.chart import extract_chart
from pubnl_extract.families import detect_family
from pubnl_extract.hourly import aggregate_hourly
from pubnl_extract.models import ChartPoint, DemandScope, TemplateFamily
from pubnl_extract.pdf_layout import read_pdf_layout
from pubnl_extract.scalars import parse_common_scalars


TRANSITION_SOURCE = (
    "2018_01__Island Supply and Demand Report - 2018 01 15.pdf"
)
NLH_FAMILIES = {
    TemplateFamily.EARLY_PRE_SECTION,
    TemplateFamily.NLH_FIVE_DAY_SECTIONED,
}
DE_FAMILIES = {
    TemplateFamily.EXPORTS_AWARE_V2,
    TemplateFamily.MODERN_EXPORTS_V3,
}
DAILY_FAMILIES = NLH_FAMILIES | {
    TemplateFamily.ISLAND_SEVEN_DAY_V1,
} | DE_FAMILIES


def _time_local(minute: int) -> str:
    if minute == 1440:
        return "24:00"
    return f"{minute // 60:02d}:{minute % 60:02d}"


def _points(
    *,
    document_sha256: str = "doc",
    performance_date: str = "2025-01-01",
    confidence: float = 0.9,
) -> tuple[ChartPoint, ...]:
    return tuple(
        ChartPoint(
            document_sha256=document_sha256,
            performance_date=performance_date,
            minute_of_day=minute,
            time_local=_time_local(minute),
            values_mw={
                "nlh_system_demand": 500.0 + minute / 5,
                "island_demand": 1000.0 + minute / 5,
            },
            method="pdf_vector_digitization",
            confidence=confidence,
        )
        for minute in range(0, 1441, 5)
    )


class HourlyTests(unittest.TestCase):
    def test_24_hour_bins_use_twelve_samples_and_exclude_2400(self):
        points = list(_points())
        points[-1] = replace(
            points[-1],
            values_mw={
                "nlh_system_demand": 9999.0,
                "island_demand": 9999.0,
            },
        )

        rows = aggregate_hourly(tuple(points), DemandScope.ISLAND_INTERCONNECTED)

        self.assertEqual(len(rows), 24)
        self.assertTrue(all(row.samples_used == 12 for row in rows))
        self.assertEqual(rows[0].point_on_hour_mw, 1000.0)
        self.assertEqual(rows[0].hourly_min_mw, 1000.0)
        self.assertEqual(rows[0].hourly_max_mw, 1011.0)
        self.assertAlmostEqual(rows[0].hourly_average_mw, 1005.5)
        self.assertEqual(rows[-1].hourly_max_mw, 1287.0)

    def test_nlh_scope_selects_nlh_series_and_preserves_provenance(self):
        points = list(
            _points(
                document_sha256="source-sha",
                performance_date="2014-01-01",
            )
        )
        points[1] = replace(points[1], confidence=0.73)

        rows = aggregate_hourly(tuple(points), DemandScope.NLH_SYSTEM)

        first = rows[0]
        self.assertEqual(first.document_sha256, "source-sha")
        self.assertEqual(first.performance_date, "2014-01-01")
        self.assertEqual(first.demand_scope, DemandScope.NLH_SYSTEM)
        self.assertEqual(first.hour_start, "00:00")
        self.assertEqual(first.point_on_hour_mw, 500.0)
        self.assertEqual(first.hourly_min_mw, 500.0)
        self.assertEqual(first.hourly_max_mw, 511.0)
        self.assertAlmostEqual(first.hourly_average_mw, 505.5)
        self.assertEqual(first.confidence, 0.73)

    def test_points_are_sorted_by_canonical_minute_before_aggregation(self):
        points = tuple(reversed(_points()))

        rows = aggregate_hourly(points, DemandScope.ISLAND_INTERCONNECTED)

        self.assertEqual(rows[0].point_on_hour_mw, 1000.0)
        self.assertEqual(rows[1].point_on_hour_mw, 1012.0)
        self.assertEqual(rows[-1].point_on_hour_mw, 1276.0)

    def test_duplicate_minute_is_rejected(self):
        points = list(_points())
        points[2] = replace(points[2], minute_of_day=5, time_local="00:05")

        with self.assertRaisesRegex(ValueError, "duplicate.*00:05"):
            aggregate_hourly(tuple(points), DemandScope.ISLAND_INTERCONNECTED)

    def test_missing_sample_is_rejected(self):
        points = tuple(point for point in _points() if point.minute_of_day != 65)

        with self.assertRaisesRegex(ValueError, "missing.*01:05"):
            aggregate_hourly(points, DemandScope.ISLAND_INTERCONNECTED)

    def test_absent_hour_zero_sample_is_rejected_explicitly(self):
        points = tuple(point for point in _points() if point.minute_of_day != 0)

        with self.assertRaisesRegex(ValueError, "hour-zero.*00:00"):
            aggregate_hourly(points, DemandScope.ISLAND_INTERCONNECTED)

    def test_noncanonical_minute_is_rejected(self):
        points = list(_points())
        points[1] = replace(points[1], minute_of_day=7, time_local="00:07")

        with self.assertRaisesRegex(ValueError, "non-canonical.*00:07"):
            aggregate_hourly(tuple(points), DemandScope.ISLAND_INTERCONNECTED)

    def test_mixed_documents_and_dates_are_rejected(self):
        points = list(_points())
        for field, value, message in (
            ("document_sha256", "other-doc", "mixed documents"),
            ("performance_date", "2025-01-02", "mixed performance dates"),
        ):
            with self.subTest(field=field):
                changed = list(points)
                changed[10] = replace(changed[10], **{field: value})
                with self.assertRaisesRegex(ValueError, message):
                    aggregate_hourly(
                        tuple(changed),
                        DemandScope.ISLAND_INTERCONNECTED,
                    )

    def test_requested_demand_series_must_be_available_on_every_point(self):
        points = tuple(
            replace(
                point,
                values_mw={
                    "demand_plus_lil_ml_exports": point.values_mw[
                        "island_demand"
                    ]
                },
            )
            for point in _points()
        )

        with self.assertRaisesRegex(
            ValueError,
            "island_demand.*unavailable",
        ):
            aggregate_hourly(points, DemandScope.ISLAND_INTERCONNECTED)

    def test_nonfinite_demand_value_is_rejected(self):
        for value in (math.nan, math.inf, -math.inf):
            with self.subTest(value=value):
                points = list(_points())
                values = dict(points[8].values_mw)
                values["island_demand"] = value
                points[8] = replace(points[8], values_mw=values)

                with self.assertRaisesRegex(ValueError, "non-finite"):
                    aggregate_hourly(
                        tuple(points),
                        DemandScope.ISLAND_INTERCONNECTED,
                    )

    def test_nonfinite_confidence_is_rejected(self):
        points = list(_points())
        points[8] = replace(points[8], confidence=math.nan)

        with self.assertRaisesRegex(ValueError, "non-finite confidence"):
            aggregate_hourly(tuple(points), DemandScope.ISLAND_INTERCONNECTED)

    def test_confidence_below_zero_is_rejected(self):
        points = list(_points())
        points[8] = replace(points[8], confidence=-0.01)

        with self.assertRaisesRegex(ValueError, r"confidence.*\[0, 1\]"):
            aggregate_hourly(tuple(points), DemandScope.ISLAND_INTERCONNECTED)

    def test_confidence_above_one_is_rejected(self):
        points = list(_points())
        points[8] = replace(points[8], confidence=1.01)

        with self.assertRaisesRegex(ValueError, r"confidence.*\[0, 1\]"):
            aggregate_hourly(tuple(points), DemandScope.ISLAND_INTERCONNECTED)

    def test_all_34_readable_daily_goldens_obey_hourly_scope_gate(self):
        manifest = json.loads(
            (ROOT / "tests/fixtures/golden/manifest.json").read_text()
        )
        daily_reports = [
            row
            for row in manifest
            if TemplateFamily(row["expected_family"]) in DAILY_FAMILIES
        ]
        self.assertEqual(len(daily_reports), 34)

        successful = Counter()
        unavailable = []
        for expected in daily_reports:
            source_file = expected["source_file"]
            with self.subTest(source_file=source_file):
                layout = read_pdf_layout(ROOT / "data/pdfs" / source_file)
                family = detect_family(layout.text)
                scalars = parse_common_scalars(layout, family)
                performance_date = scalars["dates"]["performance_date"]
                self.assertIsNotNone(performance_date)
                chart = extract_chart(
                    layout,
                    family,
                    f"fixture:{source_file}",
                    performance_date,
                )
                scope = (
                    DemandScope.NLH_SYSTEM
                    if family in NLH_FAMILIES
                    else DemandScope.ISLAND_INTERCONNECTED
                )

                if source_file == TRANSITION_SOURCE:
                    self.assertNotIn("island_demand", chart.series_codes)
                    self.assertIn(
                        "demand_plus_lil_ml_exports",
                        chart.series_codes,
                    )
                    with self.assertRaisesRegex(
                        ValueError,
                        "island_demand.*unavailable",
                    ):
                        aggregate_hourly(chart.points, scope)
                    unavailable.append(source_file)
                    continue

                rows = aggregate_hourly(chart.points, scope)
                self.assertEqual(len(rows), 24)
                self.assertTrue(all(row.samples_used == 12 for row in rows))
                self.assertTrue(all(row.demand_scope == scope for row in rows))
                group = "de" if family in DE_FAMILIES else "abc"
                successful[group] += 1

        self.assertEqual(successful, Counter({"abc": 19, "de": 14}))
        self.assertEqual(unavailable, [TRANSITION_SOURCE])


if __name__ == "__main__":
    unittest.main()
