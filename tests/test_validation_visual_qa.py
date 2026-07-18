import tempfile
import sys
import unittest
import csv
import subprocess
from dataclasses import replace
from pathlib import Path

from PIL import Image, ImageChops

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from pubnl_extract.chart import ChartExtraction, extract_chart
from pubnl_extract.families import detect_family
from pubnl_extract.models import (
    ChartPoint,
    DemandScope,
    ForecastRow,
    PeakValue,
    RawNumber,
    ReportRecord,
    TemplateFamily,
)
from pubnl_extract.validation import (
    REQUIRED_ISSUES,
    validate_peak,
    validate_report,
)
from pubnl_extract.parsers.family_ab import parse_family_ab
from pubnl_extract.parsers.family_c import parse_family_c
from pubnl_extract.parsers.family_de import parse_family_de
from pubnl_extract.pdf_layout import read_pdf_layout
from pubnl_extract.visual_qa import (
    layout_fingerprint,
    render_overlay,
    render_pdf_page,
    select_audit_sources,
    write_review_log,
)
from generate_pubnl_audit import _write_complete_review_log


ROOT = Path(__file__).resolve().parents[1]

PARSERS = {
    TemplateFamily.EARLY_PRE_SECTION: parse_family_ab,
    TemplateFamily.NLH_FIVE_DAY_SECTIONED: parse_family_ab,
    TemplateFamily.ISLAND_SEVEN_DAY_V1: parse_family_c,
    TemplateFamily.EXPORTS_AWARE_V2: parse_family_de,
    TemplateFamily.MODERN_EXPORTS_V3: parse_family_de,
}


def _report(
    family=TemplateFamily.MODERN_EXPORTS_V3,
    *,
    source_filename="2025_02__2025-02-27_NLH_Island Supply and Demand Report.pdf",
    forecast_rows=7,
):
    rows = [
        ForecastRow(
            forecast_date=f"2025-03-{index + 1:02d}",
            horizon_day=index + 1,
            daily_forecast_mw=RawNumber("1,200", 1200, "MW"),
            adjusted_mw=RawNumber("1,210", 1210, "MW"),
        )
        for index in range(forecast_rows)
    ]
    return ReportRecord(
        schema_version="1.0",
        document_sha256="sha",
        source_filename=source_filename,
        template_family=family,
        demand_scope=(
            DemandScope.NLH_SYSTEM
            if family
            in {
                TemplateFamily.EARLY_PRE_SECTION,
                TemplateFamily.NLH_FIVE_DAY_SECTIONED,
            }
            else DemandScope.ISLAND_INTERCONNECTED
        ),
        revision={
            "filename_revision": 0,
            "internal_revision_date": None,
            "is_latest_version": False,
        },
        dates={
            "performance_date": "2025-02-26",
            "filed_date": "2025-02-27",
            "outlook_date": "2025-02-27",
        },
        actual_peak=PeakValue(
            1000,
            "18:00",
            DemandScope.ISLAND_INTERCONNECTED,
            "printed",
        ),
        outlook={
            "available_supply_mw": RawNumber("2,000", 2000, "MW"),
            "generation_mw": RawNumber("1,800", 1800, "MW"),
            "optional_mw": None,
        },
        forecast_rows=rows,
        chart={"series_available": _series_codes(family)},
        extraction={"status": "parsed_text", "confidence": 1.0},
    )


def _series_codes(family):
    if family in {
        TemplateFamily.EARLY_PRE_SECTION,
        TemplateFamily.NLH_FIVE_DAY_SECTIONED,
    }:
        return ("nlh_system_supply", "nlh_system_demand")
    if family == TemplateFamily.ISLAND_SEVEN_DAY_V1:
        return ("island_supply", "island_demand")
    if family == TemplateFamily.EXPORTS_AWARE_V2:
        return (
            "supply_less_lil_ml_imports",
            "island_supply",
            "demand_plus_lil_ml_exports",
            "island_demand",
        )
    return (
        "island_supply",
        "island_demand",
        "supply_plus_lil_for_ml_exports",
        "demand_plus_ml_exports",
    )


def _chart(
    family=TemplateFamily.MODERN_EXPORTS_V3,
    *,
    series_codes=None,
    peak_mw=1005,
    peak_time="18:05",
    confidence=0.95,
    warnings=(),
):
    codes = tuple(series_codes or _series_codes(family))
    demand_code = (
        "nlh_system_demand"
        if family
        in {
            TemplateFamily.EARLY_PRE_SECTION,
            TemplateFamily.NLH_FIVE_DAY_SECTIONED,
        }
        else (
            "demand_plus_lil_ml_exports"
            if family == TemplateFamily.EXPORTS_AWARE_V2
            else "island_demand"
        )
    )
    peak_minute = sum(
        token * multiplier
        for token, multiplier in zip(
            (int(item) for item in peak_time.split(":")), (60, 1)
        )
    )
    base_values = {code: 900 + index * 10 for index, code in enumerate(codes)}
    peak_values = dict(base_values)
    if demand_code in codes:
        peak_values[demand_code] = peak_mw
    points = (
        ChartPoint(
            "sha",
            "2025-02-26",
            0,
            "00:00",
            base_values,
            "test",
            confidence,
        ),
        ChartPoint(
            "sha",
            "2025-02-26",
            peak_minute,
            peak_time,
            peak_values,
            "test",
            confidence,
        ),
    )
    return ChartExtraction(
        points=points,
        series_codes=codes,
        plot_bbox=(100, 100, 500, 300),
        polylines={
            code: ((100, 200 + index), (500, 180 + index))
            for index, code in enumerate(codes)
        },
        confidence=confidence,
        warnings=tuple(warnings),
    )


class ValidationVisualTests(unittest.TestCase):
    def test_validation_issue_vocabulary_is_exact(self):
        self.assertEqual(
            REQUIRED_ISSUES,
            {
                "missing_performance_date",
                "missing_outlook_date",
                "missing_printed_peak",
                "missing_available_supply",
                "forecast_row_count",
                "chart_series_count",
                "peak_mw_error",
                "peak_time_error",
                "filename_internal_date_conflict",
                "unknown_layout_fingerprint",
            },
        )

    def test_peak_tolerance_is_15_mw_and_10_minutes(self):
        self.assertEqual(validate_peak(1583, "20:35", 1590, "20:40"), [])
        self.assertIn(
            "peak_mw_error", validate_peak(1583, "20:35", 1600, "20:35")
        )
        self.assertIn(
            "peak_time_error", validate_peak(1583, "20:35", 1583, "20:50")
        )

    def test_validation_uses_source_truth_three_series_expectation(self):
        family = TemplateFamily.EXPORTS_AWARE_V2
        report = _report(
            family,
            source_filename=(
                "2018_01__Island Supply and Demand Report - 2018 01 15.pdf"
            ),
        )
        report.dates["outlook_date"] = "2018-01-15"
        report.dates["performance_date"] = "2018-01-14"
        report.actual_peak = replace(report.actual_peak, demand_mw=1000)
        chart = _chart(
            family,
            series_codes=_series_codes(family)[:-1],
            warnings=("missing_series:island_demand",),
        )

        validation = validate_report(
            report,
            chart,
            {
                "expected_forecast_rows": 7,
                "expected_chart_series": 3,
                "expected_pages": 1,
            },
        )

        self.assertEqual(validation.expected_chart_series, 3)
        self.assertEqual(validation.extracted_chart_series, 3)
        self.assertNotIn("chart_series_count", validation.issues)
        self.assertNotIn("peak_mw_error", validation.issues)
        self.assertNotIn("peak_time_error", validation.issues)
        self.assertEqual(validation.table_validation, "pass")
        self.assertEqual(validation.status, "warning")

    def test_peak_ambiguity_waives_only_time_and_keeps_table_pass(self):
        report = _report()
        ambiguous = _chart(
            peak_mw=1005,
            peak_time="17:00",
            warnings=("near_flat_peak_time_ambiguous",),
        )

        validation = validate_report(report, ambiguous, {})

        self.assertNotIn("peak_time_error", validation.issues)
        self.assertNotIn("peak_mw_error", validation.issues)
        self.assertEqual(validation.table_validation, "pass")
        self.assertEqual(validation.status, "warning")

        bad_mw = validate_report(
            report,
            _chart(
                peak_mw=1020,
                peak_time="17:00",
                warnings=("near_flat_peak_time_ambiguous",),
            ),
            {},
        )
        self.assertIn("peak_mw_error", bad_mw.issues)
        self.assertNotIn("peak_time_error", bad_mw.issues)
        self.assertEqual(bad_mw.table_validation, "pass")
        self.assertEqual(bad_mw.status, "error")

    def test_low_confidence_chart_does_not_erase_table_success(self):
        validation = validate_report(
            _report(), _chart(confidence=0.5), {}
        )

        self.assertEqual(validation.table_validation, "pass")
        self.assertEqual(validation.status, "warning")
        self.assertEqual(validation.issues, [])

    def test_missing_fields_and_counts_are_table_errors(self):
        report = _report(forecast_rows=0)
        report.dates["performance_date"] = None
        report.dates["outlook_date"] = None
        report.actual_peak = None
        report.outlook["available_supply_mw"] = None

        validation = validate_report(
            report,
            _chart(series_codes=("island_supply",)),
            {"expected_forecast_rows": 7, "expected_chart_series": 4},
        )

        self.assertEqual(validation.table_validation, "error")
        self.assertEqual(validation.status, "error")
        self.assertEqual(
            set(validation.issues),
            {
                "missing_performance_date",
                "missing_outlook_date",
                "missing_printed_peak",
                "missing_available_supply",
                "forecast_row_count",
                "chart_series_count",
            },
        )

    def test_filename_body_conflict_is_warning_not_table_failure(self):
        report = _report(
            source_filename=(
                "2026_01__2025-01-01 - NLH - Island Supply and Demand Report.pdf"
            )
        )
        report.dates["outlook_date"] = "2026-01-01"

        validation = validate_report(report, _chart(), {})

        self.assertIn("filename_internal_date_conflict", validation.issues)
        self.assertEqual(validation.table_validation, "pass")
        self.assertEqual(validation.status, "warning")

    def test_filename_matching_performance_date_is_not_a_conflict(self):
        report = _report(
            TemplateFamily.NLH_FIVE_DAY_SECTIONED,
            source_filename="2014_06__2014-06-06.pdf",
            forecast_rows=5,
        )
        report.dates = {
            "performance_date": "2014-06-06",
            "filed_date": None,
            "outlook_date": "2014-06-07",
        }

        validation = validate_report(
            report,
            _chart(TemplateFamily.NLH_FIVE_DAY_SECTIONED),
            {},
        )

        self.assertNotIn("filename_internal_date_conflict", validation.issues)
        self.assertEqual(validation.status, "pass")

    def test_layout_fingerprint_is_deterministic_and_stored(self):
        first = _report()
        second = _report()
        second.outlook = dict(reversed(tuple(second.outlook.items())))

        first_fingerprint = layout_fingerprint(first, 2)
        second_fingerprint = layout_fingerprint(second, 2)

        self.assertEqual(first_fingerprint, second_fingerprint)
        self.assertEqual(
            first.extraction["layout_fingerprint"], first_fingerprint
        )
        self.assertEqual(
            second.extraction["layout_fingerprint"], second_fingerprint
        )

        without_adjusted = _report()
        without_adjusted.forecast_rows = [
            replace(row, adjusted_mw=None)
            for row in without_adjusted.forecast_rows
        ]
        self.assertNotEqual(
            layout_fingerprint(without_adjusted, 2), first_fingerprint
        )

    def test_unknown_fingerprint_is_a_warning(self):
        report = _report()
        actual = layout_fingerprint(report, 1)

        validation = validate_report(
            report,
            _chart(),
            {
                "expected_pages": 1,
                "known_layout_fingerprints": ["layout-v1:other"],
            },
        )

        self.assertNotEqual(actual, "layout-v1:other")
        self.assertIn("unknown_layout_fingerprint", validation.issues)
        self.assertEqual(validation.table_validation, "pass")
        self.assertEqual(validation.status, "warning")

    def test_pdf_render_and_review_log_are_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            png = render_pdf_page(
                ROOT / "data/pdfs/2015_03__2015-03-13.pdf",
                Path(tmp) / "page.png",
                dpi=100,
            )
            with Image.open(png) as image:
                self.assertGreater(image.width, 1000)
            review = write_review_log(
                [{"source_file": "a.pdf", "expected_status": "readable"}],
                Path(tmp) / "review.csv",
            )
            self.assertIn("pending", review.read_text())
            with review.open(newline="") as stream:
                reader = csv.DictReader(stream)
                rows = list(reader)
            self.assertEqual(
                reader.fieldnames,
                [
                    "source_file",
                    "document_sha256",
                    "family",
                    "original_png",
                    "overlay_png",
                    "structured_check",
                    "visual_chart_check",
                    "visual_table_check",
                    "review_notes",
                ],
            )
            self.assertEqual(
                (
                    rows[0]["structured_check"],
                    rows[0]["visual_chart_check"],
                    rows[0]["visual_table_check"],
                ),
                ("pending", "pending", "pending"),
            )

    def test_overlay_scales_source_geometry_and_changes_nontrivial_pixels(self):
        source = ROOT / "data/pdfs/2015_03__2015-03-13.pdf"
        layout = read_pdf_layout(source)
        family = detect_family(layout.text)
        report = PARSERS[family](layout, "fixture", source.name)
        chart = extract_chart(
            layout,
            family,
            "fixture",
            report.dates["performance_date"],
        )
        with tempfile.TemporaryDirectory() as tmp:
            overlay_path = render_overlay(
                source, report, chart, Path(tmp) / "overlay.png", dpi=100
            )
            original_path = overlay_path.with_name("original.png")

            self.assertTrue(original_path.is_file())
            self.assertTrue(overlay_path.is_file())
            with Image.open(original_path).convert("RGB") as original:
                with Image.open(overlay_path).convert("RGB") as overlay:
                    self.assertEqual(original.size, overlay.size)
                    self.assertAlmostEqual(
                        overlay.width,
                        layout.pages[0].width * (100 / 72),
                        delta=2,
                    )
                    self.assertAlmostEqual(
                        overlay.height,
                        layout.pages[0].height * (100 / 72),
                        delta=2,
                    )
                    difference = ImageChops.difference(original, overlay)
                    self.assertIsNotNone(difference.getbbox())
                    changed_pixels = sum(
                        1
                        for pixel in difference.get_flattened_data()
                        if pixel != (0, 0, 0)
                    )
                    self.assertGreater(changed_pixels, 1000)
                    scale = 100 / 72
                    plot_corner = (
                        round(chart.plot_bbox[0] * scale),
                        round(chart.plot_bbox[1] * scale),
                    )
                    self.assertNotEqual(
                        original.getpixel(plot_corner),
                        overlay.getpixel(plot_corner),
                    )

    def test_audit_selection_is_stratified_and_includes_failures(self):
        reports = [
            {
                "source_filename": f"a{i}.pdf",
                "template_family": "early_pre_section",
                "document_sha256": f"a{i}",
            }
            for i in range(12)
        ] + [
            {
                "source_filename": f"e{i}.pdf",
                "template_family": "modern_exports_v3",
                "document_sha256": f"e{i}",
            }
            for i in range(12)
        ]
        validations = [{"document_sha256": "a11", "status": "error"}]
        selected = select_audit_sources(
            reports, validations, per_family=10, seed=20260716
        )
        self.assertEqual(len([name for name in selected if name.startswith("a")]), 11)
        self.assertEqual(len([name for name in selected if name.startswith("e")]), 10)

    def test_audit_selection_includes_sorted_fingerprint_representatives(self):
        reports = [
            {
                "source_filename": "z.pdf",
                "template_family": "early_pre_section",
                "document_sha256": "z",
                "extraction": {"layout_fingerprint": "layout-z"},
            },
            {
                "source_filename": "b.pdf",
                "template_family": "early_pre_section",
                "document_sha256": "b",
                "extraction": {"layout_fingerprint": "layout-b"},
            },
            {
                "source_filename": "a.pdf",
                "template_family": "early_pre_section",
                "document_sha256": "a",
                "extraction": {"layout_fingerprint": "layout-b"},
            },
        ]

        selected = select_audit_sources(
            reports, [], per_family=0, seed=20260716
        )

        self.assertEqual(selected, ["a.pdf", "z.pdf"])

    def test_capped_audit_keeps_errors_controls_and_stratified_warnings(self):
        families = ["early_pre_section", "modern_exports_v3"]
        reports = []
        validations = []
        error_files = set()
        pass_files_by_family = {family: set() for family in families}
        warning_files = set()
        for family_index, family in enumerate(families):
            for status, count in (("error", 1), ("pass", 12), ("warning", 20)):
                for index in range(count):
                    filename = f"{family_index}-{status}-{index:02d}.pdf"
                    sha256 = f"{family_index}-{status}-{index:02d}"
                    reports.append(
                        {
                            "source_filename": filename,
                            "template_family": family,
                            "document_sha256": sha256,
                            "dates": {"performance_date": f"20{14 + index % 6}-01-01"},
                            "extraction": {
                                "layout_fingerprint": f"layout-{index % 3}"
                            },
                        }
                    )
                    validations.append(
                        {
                            "document_sha256": sha256,
                            "status": status,
                            "issues": ([f"issue-{index % 2}"] if status == "warning" else []),
                        }
                    )
                    if status == "error":
                        error_files.add(filename)
                    elif status == "pass":
                        pass_files_by_family[family].add(filename)
                    else:
                        warning_files.add(filename)

        selected = select_audit_sources(
            reports,
            validations,
            per_family=10,
            seed=20260716,
            max_sources=30,
        )
        repeated = select_audit_sources(
            reports,
            validations,
            per_family=10,
            seed=20260716,
            max_sources=30,
        )

        self.assertEqual(selected, repeated)
        self.assertEqual(len(selected), 30)
        self.assertTrue(error_files.issubset(selected))
        for family in families:
            self.assertEqual(
                len(pass_files_by_family[family].intersection(selected)), 10
            )
        selected_warnings = warning_files.intersection(selected)
        self.assertEqual(len(selected_warnings), 8)
        self.assertEqual(
            {name.split("-", 1)[0] for name in selected_warnings}, {"0", "1"}
        )

    def test_capped_audit_rejects_limit_below_errors_and_family_controls(self):
        reports = []
        validations = []
        for family in ("early_pre_section", "modern_exports_v3"):
            for index, status in enumerate(["error"] + ["pass"] * 10):
                sha256 = f"{family}-{index}"
                reports.append(
                    {
                        "source_filename": f"{sha256}.pdf",
                        "template_family": family,
                        "document_sha256": sha256,
                    }
                )
                validations.append(
                    {"document_sha256": sha256, "status": status, "issues": []}
                )

        with self.assertRaisesRegex(ValueError, "required 22"):
            select_audit_sources(
                reports,
                validations,
                per_family=10,
                seed=20260716,
                max_sources=21,
            )

    def test_audit_cli_exposes_optional_max_sources(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts/generate_pubnl_audit.py"), "--help"],
            check=True,
            capture_output=True,
            text=True,
        )

        self.assertIn("--max-sources", result.stdout)

    def test_complete_audit_log_keeps_original_only_chart_errors(self):
        reports = [
            {
                "source_filename": "rendered.pdf",
                "document_sha256": "rendered-sha",
                "template_family": "modern_exports_v3",
            },
            {
                "source_filename": "chart-error.pdf",
                "document_sha256": "error-sha",
                "template_family": "exports_aware_v2",
            },
        ]
        validations = {
            "rendered-sha": {"status": "pass", "issues": []},
            "error-sha": {
                "status": "error",
                "issues": ["chart_extract_error:ValueError"],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            output = root / "audit"
            source.mkdir()
            for report in reports:
                (source / report["source_filename"]).touch()
                report_dir = output / report["document_sha256"]
                report_dir.mkdir(parents=True)
                (report_dir / "original.png").touch()
            (output / "rendered-sha" / "overlay.png").touch()

            _write_complete_review_log(
                reports,
                {report["source_filename"] for report in reports},
                validations,
                source,
                output,
            )

            with (output / "review.csv").open(newline="", encoding="utf-8") as stream:
                rows = {row["document_sha256"]: row for row in csv.DictReader(stream)}
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows["rendered-sha"]["visual_chart_check"], "pending")
        self.assertEqual(rows["error-sha"]["overlay_png"], "")
        self.assertEqual(rows["error-sha"]["visual_chart_check"], "not_applicable")
        self.assertIn("chart extraction unavailable", rows["error-sha"]["review_notes"])


if __name__ == "__main__":
    unittest.main()
