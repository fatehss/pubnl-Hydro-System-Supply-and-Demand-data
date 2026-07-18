from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from pubnl_extract.inventory import load_occurrences
from pubnl_extract.json_export import iter_jsonl, write_jsonl
from pubnl_extract.pipeline import (
    CACHE_VERSION,
    PipelineConfig,
    extract_document,
    run_pipeline,
)
from pubnl_extract.parsers.family_ab import parse_family_ab as real_parse_family_ab
from pubnl_extract.pdf_layout import read_pdf_layout as real_read_pdf_layout


ROOT = Path(__file__).resolve().parents[1]
PDF_ROOT = ROOT / "data/pdfs"
INVENTORY = ROOT / "data/pdf_structure_inventory.csv"


def config(
    temporary: str,
    selected: set[str],
    *,
    output_name: str = "json",
    workers: int = 2,
    generate_qa: bool = False,
) -> PipelineConfig:
    root = Path(temporary)
    return PipelineConfig(
        source_dir=PDF_ROOT,
        inventory_csv=INVENTORY,
        output_dir=root / output_name,
        work_dir=root / "work",
        selected_filenames=selected,
        workers=workers,
        generate_qa=generate_qa,
    )


def cache_integrity(payload: dict) -> str:
    unsigned = {
        key: value
        for key, value in payload.items()
        if key != "integrity_sha256"
    }
    encoded = json.dumps(
        unsigned,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class JsonExportTests(unittest.TestCase):
    def test_atomic_plain_and_gzip_jsonl_are_reopenable(self):
        rows = [{"row": 1, "label": "St. John's"}, {"row": 2}]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for filename in ("rows.jsonl", "rows.jsonl.gz"):
                path = root / filename
                write_jsonl(path, rows)
                self.assertEqual(list(iter_jsonl(path)), rows)
            self.assertFalse(any(root.rglob("*.tmp")))


class PipelineJsonTests(unittest.TestCase):
    def test_parser_cache_version_eight_rebuilds_but_fresh_nine_reuses(self):
        self.assertEqual(CACHE_VERSION, 9)
        selected = {"2014_02__2014-02-08.pdf"}
        with tempfile.TemporaryDirectory() as temporary:
            initial = run_pipeline(
                config(temporary, selected, output_name="cache-v8-initial")
            )
            cache_path = next((Path(temporary) / "work").glob("*/result.json"))
            fresh = json.loads(cache_path.read_text())
            self.assertEqual(fresh["cache_version"], 9)

            with patch(
                "pubnl_extract.pipeline.read_pdf_layout",
                side_effect=AssertionError("fresh version-nine cache missed"),
            ):
                reused = run_pipeline(
                    config(temporary, selected, output_name="cache-v8-reused")
                )
            self.assertEqual(initial, reused)

            stale = json.loads(cache_path.read_text())
            stale["cache_version"] = 8
            stale["integrity_sha256"] = cache_integrity(stale)
            cache_path.write_text(json.dumps(stale))
            with patch(
                "pubnl_extract.pipeline.read_pdf_layout",
                wraps=real_read_pdf_layout,
            ) as reader:
                rebuilt = run_pipeline(
                    config(temporary, selected, output_name="cache-v8-rebuilt")
                )
            self.assertEqual(reader.call_count, 1)
            self.assertEqual(rebuilt.report_count, 1)
            self.assertEqual(
                json.loads(cache_path.read_text())["cache_version"], 9
            )

    def test_daylight_saving_fall_back_cache_roundtrip_is_reusable(self):
        selected = {
            "2018_11__Island Supply and Demand Report - 2018 11 05.pdf"
        }
        with tempfile.TemporaryDirectory() as temporary:
            first = run_pipeline(
                config(temporary, selected, output_name="fallback-initial")
            )
            cache_path = next((Path(temporary) / "work").glob("*/result.json"))
            payload = json.loads(cache_path.read_text())
            overlap = payload["chart"]["points"][12:24]
            tail = payload["chart"]["points"][277:]

            self.assertEqual(first.report_count, 1)
            self.assertTrue(
                all(
                    point["method"] == "pdf_vector_dst_overlap_average"
                    for point in overlap
                )
            )
            self.assertTrue(
                all(
                    point["method"] == "pdf_vector_dst_tail_hold"
                    and point["confidence"] == 0.0
                    for point in tail
                )
            )

            with patch(
                "pubnl_extract.pipeline.read_pdf_layout",
                side_effect=AssertionError("DST fall-back cache miss"),
            ):
                second = run_pipeline(
                    config(
                        temporary,
                        selected,
                        output_name="fallback-resumed",
                    )
                )
            self.assertEqual(first, second)

            stale = json.loads(cache_path.read_text())
            stale["cache_version"] = 8
            stale["integrity_sha256"] = cache_integrity(stale)
            cache_path.write_text(json.dumps(stale))
            with patch(
                "pubnl_extract.pipeline.read_pdf_layout",
                wraps=real_read_pdf_layout,
            ) as reader:
                rebuilt = run_pipeline(
                    config(
                        temporary,
                        selected,
                        output_name="fallback-v8-rebuilt",
                    )
                )
            self.assertEqual(reader.call_count, 1)
            self.assertEqual(rebuilt.report_count, 1)
            self.assertEqual(
                json.loads(cache_path.read_text())["cache_version"], 9
            )

    def test_anchor_pipeline_writes_reopenable_canonical_jsonl(self):
        anchors = set(
            json.loads(
                (ROOT / "tests/fixtures/golden/expected_reports.json").read_text()
            )
        )
        with tempfile.TemporaryDirectory() as temporary:
            summary = run_pipeline(config(temporary, anchors))
            output = Path(temporary) / "json"
            reports = list(iter_jsonl(output / "reports.jsonl"))
            hourly = list(iter_jsonl(output / "hourly_demand.jsonl"))
            chart = list(iter_jsonl(output / "chart_points_5min.jsonl.gz"))
            validations = list(
                iter_jsonl(output / "extraction_validation.jsonl")
            )

            self.assertEqual(summary.occurrence_count, 5)
            self.assertEqual(summary.document_count, 5)
            self.assertEqual(summary.report_count, 5)
            self.assertEqual(summary.chart_success_count, 5)
            self.assertEqual(len(reports), 5)
            self.assertEqual(len(hourly), 5 * 24)
            self.assertEqual(len(chart), 5 * 289)
            self.assertEqual(len(validations), 5)
            self.assertTrue(all(row["revision"]["is_latest_version"] for row in reports))
            self.assertFalse(any(Path(temporary).rglob("*.tmp")))

    def test_duplicate_sha_occurrences_are_preserved_and_processed_once(self):
        selected = {
            "2023_10__2023-10-01_NLH_Island Supply and Demand Report.pdf",
            "2023_11__2023-10-01_NLH_Island Supply and Demand Report.pdf",
            "2023_12__2023-10-01_NLH_Island Supply and Demand Report.pdf",
        }
        with tempfile.TemporaryDirectory() as temporary:
            summary = run_pipeline(config(temporary, selected, workers=3))
            output = Path(temporary) / "json"
            occurrences = list(iter_jsonl(output / "source_occurrences.jsonl"))

            self.assertEqual(summary.occurrence_count, 3)
            self.assertEqual(summary.document_count, 1)
            self.assertEqual(summary.report_count, 1)
            self.assertEqual(len(occurrences), 3)
            self.assertEqual(len({row["document_sha256"] for row in occurrences}), 1)

    def test_completed_document_cache_is_reused_and_merge_order_is_stable(self):
        selected = {
            "2014_02__2014-02-08.pdf",
            "2025_02__2025-02-27_NLH_Island Supply and Demand Report.pdf",
        }
        with tempfile.TemporaryDirectory() as temporary:
            first = run_pipeline(config(temporary, selected))
            first_rows = list(
                iter_jsonl(Path(temporary) / "json" / "reports.jsonl")
            )
            cache_files = sorted((Path(temporary) / "work").glob("*/result.json"))
            mtimes = {path: path.stat().st_mtime_ns for path in cache_files}

            with patch(
                "pubnl_extract.pipeline.read_pdf_layout",
                side_effect=AssertionError("cache miss"),
            ):
                second = run_pipeline(
                    config(temporary, selected, output_name="json-resumed")
                )
            second_rows = list(
                iter_jsonl(Path(temporary) / "json-resumed" / "reports.jsonl")
            )

            self.assertEqual(first, second)
            self.assertEqual(first_rows, second_rows)
            self.assertEqual(
                [row["document_sha256"] for row in second_rows],
                sorted(row["document_sha256"] for row in second_rows),
            )
            self.assertEqual(
                mtimes,
                {path: path.stat().st_mtime_ns for path in cache_files},
            )

    def test_family_c_peak_disagreement_cache_roundtrip_is_reusable(self):
        selected = {
            "2017_05__Island Supply and Demand Report - 2017 05 18.pdf"
        }
        with tempfile.TemporaryDirectory() as temporary:
            first = run_pipeline(
                config(temporary, selected, output_name="disagreement-initial")
            )
            report = next(
                iter_jsonl(
                    Path(temporary)
                    / "disagreement-initial"
                    / "reports.jsonl"
                )
            )
            section_peak = next(
                peak
                for peak in report["additional_peaks"]
                if peak["kind"] == "actual_island"
            )

            self.assertEqual(first.report_count, 1)
            self.assertEqual(set(section_peak), {
                "kind", "demand_mw", "time_local", "scope", "source"
            })
            self.assertEqual(section_peak["source"], "printed_section_3")
            self.assertIn(
                "section3_actual_peak_disagrees_with_chart",
                report["extraction"]["warnings"],
            )

            with patch(
                "pubnl_extract.pipeline.read_pdf_layout",
                side_effect=AssertionError("Family C disagreement cache miss"),
            ):
                second = run_pipeline(
                    config(
                        temporary,
                        selected,
                        output_name="disagreement-resumed",
                    )
                )
            self.assertEqual(first, second)

    def test_daylight_saving_gap_cache_roundtrip_is_reusable(self):
        selected = {"2014_03__2014-03-09.pdf"}
        with tempfile.TemporaryDirectory() as temporary:
            first = run_pipeline(
                config(temporary, selected, output_name="dst-initial")
            )
            cache_path = next((Path(temporary) / "work").glob("*/result.json"))
            payload = json.loads(cache_path.read_text())
            gap_points = [
                point
                for point in payload["chart"]["points"]
                if 120 <= point["minute_of_day"] <= 175
            ]

            self.assertEqual(first.report_count, 1)
            self.assertEqual(len(gap_points), 12)
            self.assertIn(
                "daylight_saving_time_gap_interpolated:02:00-02:55",
                payload["chart"]["warnings"],
            )
            self.assertTrue(
                all(
                    point["method"] == "pdf_vector_gap_interpolation"
                    and point["confidence"] == 0.0
                    for point in gap_points
                )
            )
            self.assertEqual(payload["hourly"][2]["confidence"], 0.0)

            with patch(
                "pubnl_extract.pipeline.read_pdf_layout",
                side_effect=AssertionError("DST cache miss"),
            ):
                second = run_pipeline(
                    config(temporary, selected, output_name="dst-resumed")
                )
            self.assertEqual(first, second)

            payload = json.loads(cache_path.read_text())
            generic_warning = (
                "chart_geometry_gap_interpolated:02:00-02:55"
            )
            payload["chart"]["warnings"] = [generic_warning]
            payload["report"]["chart"]["warnings"] = [generic_warning]
            payload["integrity_sha256"] = cache_integrity(payload)
            cache_path.write_text(json.dumps(payload))
            with patch(
                "pubnl_extract.pipeline.read_pdf_layout",
                side_effect=AssertionError("generic gap cache miss"),
            ):
                generic = run_pipeline(
                    config(temporary, selected, output_name="generic-resumed")
                )
            self.assertEqual(generic.report_count, 1)
            self.assertEqual(generic.chart_success_count, 1)

            payload = json.loads(cache_path.read_text())
            payload["chart"]["warnings"].append("flat_peak_time_ambiguous")
            payload["report"]["chart"]["warnings"].append(
                "flat_peak_time_ambiguous"
            )
            payload["integrity_sha256"] = cache_integrity(payload)
            cache_path.write_text(json.dumps(payload))
            with patch(
                "pubnl_extract.pipeline.read_pdf_layout",
                side_effect=AssertionError("non-gap warning cache miss"),
            ):
                non_gap_warning = run_pipeline(
                    config(
                        temporary,
                        selected,
                        output_name="non-gap-warning-resumed",
                    )
                )
            self.assertEqual(non_gap_warning.report_count, 1)
            self.assertEqual(non_gap_warning.chart_success_count, 1)

    def test_rehashed_gap_point_cache_tampering_rebuilds(self):
        selected = {"2014_03__2014-03-09.pdf"}

        def replace_gap_warnings(payload, warnings):
            payload["chart"]["warnings"] = warnings
            payload["report"]["chart"]["warnings"] = warnings

        mutations = {
            "spoofed-gap-method": lambda payload: payload["chart"]["points"][
                24
            ].__setitem__("method", "spoofed_gap_interpolation"),
            "missing-gap-warning": lambda payload: replace_gap_warnings(
                payload, []
            ),
            "malformed-gap-warning": lambda payload: replace_gap_warnings(
                payload,
                ["daylight_saving_time_gap_interpolated:02:00-02:xx"],
            ),
            "mismatched-gap-warning": lambda payload: replace_gap_warnings(
                payload,
                ["daylight_saving_time_gap_interpolated:03:00-03:55"],
            ),
            "stale-extra-gap-warning": lambda payload: replace_gap_warnings(
                payload,
                [
                    "daylight_saving_time_gap_interpolated:02:00-02:55",
                    "chart_geometry_gap_interpolated:03:00-03:55",
                ],
            ),
            "overwide-gap-warning": lambda payload: replace_gap_warnings(
                payload,
                ["daylight_saving_time_gap_interpolated:01:55-02:55"],
            ),
            "gap-warning-hole": lambda payload: replace_gap_warnings(
                payload,
                ["daylight_saving_time_gap_interpolated:02:00-02:50"],
            ),
            "duplicate-gap-range": lambda payload: replace_gap_warnings(
                payload,
                [
                    "daylight_saving_time_gap_interpolated:02:00-02:55",
                    "chart_geometry_gap_interpolated:02:00-02:55",
                ],
            ),
            "nonzero-gap-confidence": lambda payload: payload["chart"][
                "points"
            ][24].__setitem__("confidence", 0.1),
            "ordinary-confidence-mismatch": lambda payload: payload["chart"][
                "points"
            ][0].__setitem__("confidence", 0.1),
            "ordinary-method-mismatch": lambda payload: payload["chart"][
                "points"
            ][0].__setitem__("method", "pdf_vector_ocr"),
            "warning-does-not-cover-spoofed-gap": lambda payload: (
                payload["chart"]["points"][0].__setitem__(
                    "method", "pdf_vector_gap_interpolation"
                ),
                payload["chart"]["points"][0].__setitem__("confidence", 0.0),
            ),
        }

        with tempfile.TemporaryDirectory() as temporary:
            run_pipeline(config(temporary, selected, output_name="gap-initial"))
            cache_path = next((Path(temporary) / "work").glob("*/result.json"))

            for index, (name, mutate) in enumerate(mutations.items()):
                with self.subTest(mutation=name):
                    payload = json.loads(cache_path.read_text())
                    mutate(payload)
                    payload["integrity_sha256"] = cache_integrity(payload)
                    cache_path.write_text(json.dumps(payload))

                    with patch(
                        "pubnl_extract.pipeline.read_pdf_layout",
                        wraps=real_read_pdf_layout,
                    ) as reader:
                        summary = run_pipeline(
                            config(
                                temporary,
                                selected,
                                output_name=f"gap-rebuilt-{index}",
                            )
                        )
                    self.assertEqual(reader.call_count, 1)
                    self.assertEqual(summary.report_count, 1)
                    self.assertEqual(summary.chart_success_count, 1)

    def test_rehashed_dst_hourly_confidence_tampering_rebuilds(self):
        selected = {"2014_03__2014-03-09.pdf"}
        with tempfile.TemporaryDirectory() as temporary:
            run_pipeline(
                config(temporary, selected, output_name="hourly-initial")
            )
            cache_path = next((Path(temporary) / "work").glob("*/result.json"))
            payload = json.loads(cache_path.read_text())
            self.assertEqual(payload["hourly"][2]["confidence"], 0.0)
            payload["hourly"][2]["confidence"] = 0.5
            payload["integrity_sha256"] = cache_integrity(payload)
            cache_path.write_text(json.dumps(payload))

            with patch(
                "pubnl_extract.pipeline.read_pdf_layout",
                wraps=real_read_pdf_layout,
            ) as reader:
                summary = run_pipeline(
                    config(temporary, selected, output_name="hourly-rebuilt")
                )

            self.assertEqual(reader.call_count, 1)
            self.assertEqual(summary.report_count, 1)
            self.assertEqual(summary.chart_success_count, 1)

    def test_cache_rebuilds_when_subset_expansion_changes_preferred_filename(self):
        december_only = {
            "2023_12__2023-10-01_NLH_Island Supply and Demand Report.pdf"
        }
        expanded = {
            "2023_10__2023-10-01_NLH_Island Supply and Demand Report.pdf",
            "2023_11__2023-10-01_NLH_Island Supply and Demand Report.pdf",
            "2023_12__2023-10-01_NLH_Island Supply and Demand Report.pdf",
        }
        with tempfile.TemporaryDirectory() as temporary:
            run_pipeline(config(temporary, december_only, output_name="december"))
            first_report = next(
                iter_jsonl(Path(temporary) / "december" / "reports.jsonl")
            )
            self.assertEqual(
                first_report["source_filename"],
                next(iter(december_only)),
            )

            run_pipeline(config(temporary, expanded, output_name="expanded"))
            expanded_report = next(
                iter_jsonl(Path(temporary) / "expanded" / "reports.jsonl")
            )
            self.assertEqual(
                expanded_report["source_filename"],
                "2023_10__2023-10-01_NLH_Island Supply and Demand Report.pdf",
            )

            fresh_config = config(
                temporary,
                expanded,
                output_name="fresh",
            )
            fresh_config = PipelineConfig(
                source_dir=fresh_config.source_dir,
                inventory_csv=fresh_config.inventory_csv,
                output_dir=fresh_config.output_dir,
                work_dir=Path(temporary) / "fresh-work",
                selected_filenames=fresh_config.selected_filenames,
                workers=fresh_config.workers,
                generate_qa=fresh_config.generate_qa,
            )
            run_pipeline(fresh_config)
            fresh_report = next(
                iter_jsonl(Path(temporary) / "fresh" / "reports.jsonl")
            )
            self.assertEqual(expanded_report, fresh_report)

            with patch(
                "pubnl_extract.pipeline.read_pdf_layout",
                side_effect=AssertionError("stable preferred name missed cache"),
            ):
                run_pipeline(
                    config(temporary, expanded, output_name="expanded-resumed")
                )

    def test_cache_tamper_and_rehashed_malformed_payload_rebuild(self):
        selected = {"2014_02__2014-02-08.pdf"}
        with tempfile.TemporaryDirectory() as temporary:
            run_pipeline(config(temporary, selected, output_name="initial"))
            cache_path = next((Path(temporary) / "work").glob("*/result.json"))

            integrity_tamper = json.loads(cache_path.read_text())
            integrity_tamper["report"]["extraction"]["confidence"] = -123
            cache_path.write_text(json.dumps(integrity_tamper))
            with patch(
                "pubnl_extract.pipeline.read_pdf_layout",
                wraps=real_read_pdf_layout,
            ) as reader:
                integrity_summary = run_pipeline(
                    config(temporary, selected, output_name="integrity-rebuilt")
                )
            self.assertEqual(reader.call_count, 1)
            self.assertEqual(integrity_summary.report_count, 1)

            malformed = json.loads(cache_path.read_text())
            malformed.pop("report")
            malformed["validation"] = {}
            if "integrity_sha256" in malformed:
                malformed["integrity_sha256"] = cache_integrity(malformed)
            cache_path.write_text(json.dumps(malformed))
            with patch(
                "pubnl_extract.pipeline.read_pdf_layout",
                wraps=real_read_pdf_layout,
            ) as reader:
                malformed_summary = run_pipeline(
                    config(temporary, selected, output_name="structure-rebuilt")
                )
            validation = next(
                iter_jsonl(
                    Path(temporary)
                    / "structure-rebuilt"
                    / "extraction_validation.jsonl"
                )
            )

            self.assertEqual(reader.call_count, 1)
            self.assertEqual(malformed_summary.report_count, 1)
            self.assertEqual(validation["document_sha256"], cache_path.parent.name)
            self.assertIn(validation["status"], {"pass", "warning", "error"})

            incoherent = json.loads(cache_path.read_text())
            incoherent["chart"] = None
            incoherent["hourly"] = []
            incoherent["validation"]["status"] = "pass"
            incoherent["integrity_sha256"] = cache_integrity(incoherent)
            cache_path.write_text(json.dumps(incoherent))
            with patch(
                "pubnl_extract.pipeline.read_pdf_layout",
                wraps=real_read_pdf_layout,
            ) as reader:
                coherent_summary = run_pipeline(
                    config(temporary, selected, output_name="coherence-rebuilt")
                )

            self.assertEqual(reader.call_count, 1)
            self.assertEqual(coherent_summary.chart_success_count, 1)

    def test_rehashed_nested_record_mutations_rebuild(self):
        selected = {"2014_02__2014-02-08.pdf"}
        mutations = {
            "missing-actual-peak": lambda payload: payload["report"].pop(
                "actual_peak"
            ),
            "missing-values-mw": lambda payload: payload["chart"]["points"][
                0
            ].pop("values_mw"),
            "short-hourly": lambda payload: payload.__setitem__(
                "hourly", payload["hourly"][:1]
            ),
            "string-expected-count": lambda payload: payload[
                "validation"
            ].__setitem__("expected_forecast_rows", "5"),
            "mismatched-performance-date": lambda payload: payload["chart"][
                "points"
            ][0].__setitem__("performance_date", "1999-01-01"),
            "unhashable-series-code": lambda payload: payload["report"][
                "chart"
            ]["series_available"].__setitem__(0, []),
            "wrong-reconstructed-peak-mw": lambda payload: payload[
                "validation"
            ].__setitem__(
                "reconstructed_peak_mw",
                payload["validation"]["reconstructed_peak_mw"] + 1,
            ),
            "wrong-reconstructed-peak-time": lambda payload: payload[
                "validation"
            ].__setitem__("reconstructed_peak_time", "00:00"),
            "wrong-peak-error": lambda payload: payload[
                "validation"
            ].__setitem__(
                "peak_error_mw", payload["validation"]["peak_error_mw"] + 1
            ),
            "wrong-printed-peak-mw": lambda payload: payload[
                "validation"
            ].__setitem__(
                "printed_peak_mw",
                payload["validation"]["printed_peak_mw"] + 1,
            ),
            "wrong-printed-peak-time": lambda payload: payload[
                "validation"
            ].__setitem__("printed_peak_time", "00:00"),
            "wrong-extracted-forecast-count": lambda payload: payload[
                "validation"
            ].__setitem__("extracted_forecast_rows", 4),
            "wrong-extracted-chart-count": lambda payload: payload[
                "validation"
            ].__setitem__("extracted_chart_series", 1),
        }
        with tempfile.TemporaryDirectory() as temporary:
            run_pipeline(config(temporary, selected, output_name="nested-initial"))
            cache_path = next((Path(temporary) / "work").glob("*/result.json"))

            for index, (name, mutate) in enumerate(mutations.items()):
                with self.subTest(mutation=name):
                    payload = json.loads(cache_path.read_text())
                    mutate(payload)
                    payload["integrity_sha256"] = cache_integrity(payload)
                    cache_path.write_text(json.dumps(payload))
                    with patch(
                        "pubnl_extract.pipeline.read_pdf_layout",
                        wraps=real_read_pdf_layout,
                    ) as reader:
                        summary = run_pipeline(
                            config(
                                temporary,
                                selected,
                                output_name=f"nested-rebuilt-{index}",
                            )
                        )
                    self.assertEqual(reader.call_count, 1)
                    self.assertEqual(summary.report_count, 1)
                    self.assertEqual(summary.chart_success_count, 1)

    def test_structured_error_reports_are_cacheable_and_reusable(self):
        selected = {"2014_02__2014-02-08.pdf"}

        def remove_peak(report):
            report.actual_peak = None

        def shorten_forecast(report):
            report.forecast_rows = report.forecast_rows[:4]

        for name, mutate in (
            ("missing-peak", remove_peak),
            ("short-forecast", shorten_forecast),
        ):
            with self.subTest(state=name), tempfile.TemporaryDirectory() as temporary:
                def structured_parser(*args, **kwargs):
                    report = real_parse_family_ab(*args, **kwargs)
                    mutate(report)
                    return report

                with patch(
                    "pubnl_extract.pipeline.parse_family_ab",
                    side_effect=structured_parser,
                ):
                    first = run_pipeline(
                        config(temporary, selected, output_name=name)
                    )
                report = next(
                    iter_jsonl(Path(temporary) / name / "reports.jsonl")
                )
                validation = next(
                    iter_jsonl(
                        Path(temporary) / name / "extraction_validation.jsonl"
                    )
                )

                self.assertEqual(first.report_count, 1)
                self.assertEqual(validation["status"], "error")
                self.assertEqual(validation["expected_forecast_rows"], 5)
                self.assertEqual(
                    validation["extracted_forecast_rows"],
                    len(report["forecast_rows"]),
                )
                if name == "missing-peak":
                    self.assertIsNone(report["actual_peak"])
                    self.assertIsNone(validation["printed_peak_mw"])
                    self.assertIsNone(validation["printed_peak_time"])
                    self.assertIsNone(validation["peak_error_mw"])
                    self.assertIsNotNone(validation["reconstructed_peak_mw"])
                    self.assertIn("missing_printed_peak", validation["issues"])
                else:
                    self.assertEqual(len(report["forecast_rows"]), 4)
                    self.assertIn("forecast_row_count", validation["issues"])

                with patch(
                    "pubnl_extract.pipeline.read_pdf_layout",
                    side_effect=AssertionError("structured-error cache miss"),
                ):
                    resumed = run_pipeline(
                        config(
                            temporary,
                            selected,
                            output_name=f"{name}-resumed",
                        )
                    )
                self.assertEqual(first, resumed)

    def test_non_daily_and_unreadable_documents_have_explicit_validation(self):
        selected = {
            "2014_12__Daily-Supply-and-Demand-Reports-Changes-effective-December-2014.pdf",
            "2022_01__2022-01-07_NLH_Island Supply and Demand Report.pdf",
        }
        with tempfile.TemporaryDirectory() as temporary:
            summary = run_pipeline(config(temporary, selected))
            output = Path(temporary) / "json"
            validations = list(
                iter_jsonl(output / "extraction_validation.jsonl")
            )

            self.assertEqual(summary.occurrence_count, 2)
            self.assertEqual(summary.document_count, 2)
            self.assertEqual(summary.report_count, 0)
            self.assertEqual(
                {row["status"] for row in validations},
                {"non_daily", "unreadable"},
            )
            self.assertTrue(all(row["issues"] for row in validations))
            with patch(
                "pubnl_extract.pipeline.read_pdf_layout",
                side_effect=AssertionError("terminal-state cache miss"),
            ):
                resumed = run_pipeline(
                    config(temporary, selected, output_name="terminal-resumed")
                )
            self.assertEqual(resumed.document_count, 2)
            self.assertEqual(resumed.report_count, 0)

    def test_source_truth_three_series_override_is_sha_specific(self):
        selected = {
            "2018_01__Island Supply and Demand Report - 2018 01 15.pdf",
            "2018_01__Island Supply and Demand Report - 2018 01 30.pdf",
        }
        with tempfile.TemporaryDirectory() as temporary:
            summary = run_pipeline(config(temporary, selected))
            output = Path(temporary) / "json"
            chart = list(iter_jsonl(output / "chart_points_5min.jsonl.gz"))
            hourly = list(iter_jsonl(output / "hourly_demand.jsonl"))
            validations = {
                row["document_sha256"]: row
                for row in iter_jsonl(output / "extraction_validation.jsonl")
            }
            occurrences = {
                row["local_filename"]: row["document_sha256"]
                for row in iter_jsonl(output / "source_occurrences.jsonl")
            }
            transition = validations[
                occurrences[
                    "2018_01__Island Supply and Demand Report - 2018 01 15.pdf"
                ]
            ]
            regular = validations[
                occurrences[
                    "2018_01__Island Supply and Demand Report - 2018 01 30.pdf"
                ]
            ]

            self.assertEqual(summary.report_count, 2)
            self.assertEqual(len(chart), 2 * 289)
            self.assertEqual(len(hourly), 24)
            self.assertEqual(transition["expected_chart_series"], 3)
            self.assertEqual(transition["extracted_chart_series"], 3)
            self.assertNotIn("chart_series_count", transition["issues"])
            self.assertEqual(regular["expected_chart_series"], 4)
            self.assertEqual(regular["extracted_chart_series"], 4)
            with patch(
                "pubnl_extract.pipeline.read_pdf_layout",
                side_effect=AssertionError("source-truth cache miss"),
            ):
                resumed = run_pipeline(
                    config(
                        temporary,
                        selected,
                        output_name="source-truth-resumed",
                    )
                )
            self.assertEqual(resumed.report_count, 2)
            self.assertEqual(resumed.chart_success_count, 2)

    def test_chart_exception_retains_structured_text_report(self):
        filename = "2014_02__2014-02-08.pdf"
        occurrences = [
            row
            for row in load_occurrences(PDF_ROOT, INVENTORY)
            if row.local_filename == filename
        ]

        with patch(
            "pubnl_extract.pipeline.extract_chart",
            side_effect=RuntimeError("injected chart failure"),
        ):
            result = extract_document(PDF_ROOT / filename, occurrences)

        self.assertIsNotNone(result.report)
        self.assertIsNone(result.chart)
        self.assertEqual(result.hourly, ())
        self.assertIn(
            "chart_extract_error:RuntimeError",
            result.validation.issues,
        )

    def test_chart_error_result_is_a_reusable_cache_state(self):
        selected = {"2014_02__2014-02-08.pdf"}
        with tempfile.TemporaryDirectory() as temporary:
            with patch(
                "pubnl_extract.pipeline.extract_chart",
                side_effect=RuntimeError("injected chart failure"),
            ):
                first = run_pipeline(
                    config(temporary, selected, output_name="chart-error")
                )
            self.assertEqual(first.report_count, 1)
            self.assertEqual(first.chart_success_count, 0)

            with patch(
                "pubnl_extract.pipeline.read_pdf_layout",
                side_effect=AssertionError("chart-error cache miss"),
            ):
                resumed = run_pipeline(
                    config(
                        temporary,
                        selected,
                        output_name="chart-error-resumed",
                    )
                )
            self.assertEqual(first, resumed)

    def test_qa_artifacts_are_written_beside_the_json_directory(self):
        selected = {"2014_02__2014-02-08.pdf"}

        def fake_overlay(_source, _report, _chart, output):
            output.parent.mkdir(parents=True, exist_ok=True)
            output.touch()
            output.with_name("original.png").touch()
            return output

        with tempfile.TemporaryDirectory() as temporary:
            with patch(
                "pubnl_extract.pipeline.render_overlay",
                side_effect=fake_overlay,
            ):
                run_pipeline(
                    config(
                        temporary,
                        selected,
                        output_name="golden/json",
                        generate_qa=True,
                    )
                )
            audit_root = Path(temporary) / "golden"
            review = audit_root / "review.csv"

            self.assertTrue(review.is_file())
            self.assertEqual(
                len(list(audit_root.glob("*/overlay.png"))),
                1,
            )
            self.assertFalse((audit_root / "qa").exists())


if __name__ == "__main__":
    unittest.main()
