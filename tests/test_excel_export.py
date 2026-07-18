from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import pubnl_extract.excel_export as excel_export  # noqa: E402
from pubnl_extract.excel_export import (  # noqa: E402
    EXPECTED_WORKBOOKS,
    _payload,
    _run_builder,
    _runtime_paths,
    export_excel,
    inspect_workbooks,
)
from pubnl_extract.json_export import write_jsonl  # noqa: E402


def _raw(value: float | None, unit: str) -> dict:
    return {"raw": "-" if value is None else str(value), "value": value, "unit": unit}


def _artifact_temp_files(root: Path) -> list[Path]:
    return sorted(
        path
        for path in root.rglob("*")
        if path.is_file()
        and (
            ".tmp.xlsx" in path.name
            or path.name.endswith(".inspect.ndjson")
        )
    )


def _report(
    sha256: str,
    *,
    source_filename: str,
    demand_scope: str,
    revision: int,
    latest: bool,
) -> dict:
    return {
        "schema_version": "1.0",
        "document_sha256": sha256,
        "source_filename": source_filename,
        "template_family": "modern_exports_v3",
        "demand_scope": demand_scope,
        "revision": {
            "filename_revision": revision,
            "internal_revision_date": "2025-01-04" if revision else None,
            "is_latest_version": latest,
        },
        "dates": {
            "performance_date": "2025-01-01",
            "filed_date": "2025-01-02",
            "outlook_date": "2025-01-02",
        },
        "actual_peak": {
            "demand_mw": 1000.5 + revision,
            "time_local": "18:00",
            "scope": demand_scope,
            "source": "printed",
        },
        "additional_peaks": [
            {
                "kind": "forecast_island",
                "demand_mw": 1010.0,
                "time_local": None,
                "scope": demand_scope,
                "source": "printed",
            }
        ],
        "outlook": {
            "available_supply_mw": _raw(1284.0, "MW"),
            "generation_mw": _raw(925.0, "MW"),
            "purchases_mw": _raw(75.0, "MW"),
            "other_generation_mw": _raw(200.0, "MW"),
            "net_imports_mw": _raw(84.0, "MW"),
            "peak_forecast_mw": _raw(790.0, "MW"),
            "nlh_generation_and_purchases_mw": None,
        },
        "peak_exports": {
            "exports_at_peak_mw": _raw(194.0, "MW"),
            "lil_net_imports_mwh": _raw(1793.0, "MWh"),
        },
        "forecast_rows": [
            {
                "forecast_date": "2025-01-02",
                "horizon_day": 1,
                "morning_temp_c": _raw(-4.0, "C"),
                "evening_temp_c": _raw(-1.0, "C"),
                "morning_demand_mw": None,
                "evening_demand_mw": None,
                "daily_forecast_mw": _raw(760.0, "MW"),
                "adjusted_mw": _raw(725.0, "MW"),
            }
        ],
        "supply_notes": [
            {
                "note_id": "A",
                "section_date": "2025-01-01",
                "event_date": "2025-01-01",
                "event_time": "08:30",
                "equipment": "Unit 1",
                "status": "unavailable",
                "available_mw": 0.0,
                "rated_mw": 67.0,
                "raw_text": "Unit 1 unavailable due to forced outage (67 MW).",
            }
        ],
        "footnotes": ["Gross output includes station service."],
        "chart": {
            "series_available": ["island_supply", "island_demand"],
            "points_file": "chart_points_5min.jsonl.gz",
            "method": "pdf_vector_digitization",
            "confidence": 0.91,
            "warnings": [],
        },
        "extraction": {
            "status": "validated",
            "parser_version": "1.0",
            "confidence": 0.98,
            "page_count": 1,
            "layout_fingerprint": "layout-v1:test",
            "warnings": [],
        },
    }


class ExcelExportTests(unittest.TestCase):
    maxDiff = None

    def test_runtime_defaults_do_not_embed_a_machine_specific_home_path(self):
        source = Path(excel_export.__file__).read_text(encoding="utf-8")

        self.assertNotIn("/Users/", source)

    def test_runtime_uses_path_and_node_path_when_overrides_are_absent(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            node_runtime = root / "bin" / "node"
            node_runtime.parent.mkdir()
            node_runtime.touch()
            node_modules = root / "lib" / "node_modules"
            (node_modules / "@oai" / "artifact-tool").mkdir(parents=True)
            environment = {
                "NODE_PATH": str(node_modules),
                "PUBNL_NODE_RUNTIME": "",
                "PUBNL_NODE_MODULES": "",
            }

            with (
                patch.dict(os.environ, environment, clear=False),
                patch(
                    "pubnl_extract.excel_export.shutil.which",
                    return_value=str(node_runtime),
                ),
            ):
                resolved_runtime, resolved_modules = _runtime_paths()

            self.assertEqual(resolved_runtime, node_runtime)
            self.assertEqual(resolved_modules, node_modules)

    def test_runtime_explicit_overrides_take_precedence(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            node_runtime = root / "custom-node"
            node_runtime.touch()
            node_modules = root / "custom-modules"
            (node_modules / "@oai" / "artifact-tool").mkdir(parents=True)
            environment = {
                "NODE_PATH": str(root / "ignored-modules"),
                "PUBNL_NODE_RUNTIME": str(node_runtime),
                "PUBNL_NODE_MODULES": str(node_modules),
            }

            with (
                patch.dict(os.environ, environment, clear=False),
                patch(
                    "pubnl_extract.excel_export.shutil.which",
                    return_value=str(root / "ignored-node"),
                ) as which,
            ):
                resolved_runtime, resolved_modules = _runtime_paths()

            self.assertEqual(resolved_runtime, node_runtime)
            self.assertEqual(resolved_modules, node_modules)
            which.assert_not_called()

    def _write_fixture(self, json_dir: Path) -> None:
        sha_old = "a" * 64
        sha_latest = "b" * 64
        reports = [
            _report(
                sha_old,
                source_filename="2025-01-02.pdf",
                demand_scope="island_interconnected",
                revision=0,
                latest=False,
            ),
            _report(
                sha_latest,
                source_filename="2025-01-02-rev1.pdf",
                demand_scope="island_interconnected",
                revision=1,
                latest=True,
            ),
        ]
        occurrences = [
            {
                "source_occurrence_id": "source-1",
                "source_month": "2025-01",
                "source_page": "2025Jan.html",
                "source_url": "https://example.invalid/2025-01-02.pdf",
                "local_filename": "2025-01-02.pdf",
                "document_sha256": sha_old,
                "document_type": "daily_report",
                "pdf_parse_status": "ok",
            },
            {
                "source_occurrence_id": "source-2",
                "source_month": "2025-01",
                "source_page": "2025Jan.html",
                "source_url": "https://example.invalid/2025-01-02-rev1.pdf",
                "local_filename": "2025-01-02-rev1.pdf",
                "document_sha256": sha_latest,
                "document_type": "daily_report",
                "pdf_parse_status": "ok",
            },
        ]
        hourly = [
            {
                "document_sha256": sha_latest,
                "performance_date": "2025-01-01",
                "demand_scope": "island_interconnected",
                "hour_start": "00:00",
                "point_on_hour_mw": 900.5,
                "hourly_average_mw": 905.25,
                "hourly_min_mw": 895.0,
                "hourly_max_mw": 915.75,
                "samples_used": 12,
                "confidence": 0.9,
            }
        ]
        validations = [
            {
                "document_sha256": sha_old,
                "status": "warning",
                "table_validation": "pass",
                "expected_forecast_rows": 7,
                "extracted_forecast_rows": 7,
                "expected_chart_series": 4,
                "extracted_chart_series": 4,
                "printed_peak_mw": 1000.5,
                "reconstructed_peak_mw": 1008.0,
                "peak_error_mw": 7.5,
                "printed_peak_time": "18:00",
                "reconstructed_peak_time": "18:05",
                "visual_review": "pending",
                "issues": ["filename_internal_date_conflict"],
            },
            {
                "document_sha256": sha_latest,
                "status": "pass",
                "table_validation": "pass",
                "expected_forecast_rows": 7,
                "extracted_forecast_rows": 7,
                "expected_chart_series": 4,
                "extracted_chart_series": 4,
                "printed_peak_mw": 1001.5,
                "reconstructed_peak_mw": 1001.0,
                "peak_error_mw": 0.5,
                "printed_peak_time": "18:00",
                "reconstructed_peak_time": "18:00",
                "visual_review": "approved",
                "issues": [],
            },
            {
                "document_sha256": "c" * 64,
                "status": "non_daily",
                "table_validation": "not_applicable",
                "expected_forecast_rows": None,
                "extracted_forecast_rows": None,
                "expected_chart_series": None,
                "extracted_chart_series": None,
                "printed_peak_mw": None,
                "reconstructed_peak_mw": None,
                "peak_error_mw": None,
                "printed_peak_time": None,
                "reconstructed_peak_time": None,
                "visual_review": "not_applicable",
                "issues": ["non_daily:correspondence"],
            },
        ]
        write_jsonl(json_dir / "source_occurrences.jsonl", occurrences)
        write_jsonl(json_dir / "reports.jsonl", reports)
        write_jsonl(json_dir / "hourly_demand.jsonl", hourly)
        write_jsonl(json_dir / "extraction_validation.jsonl", validations)
        write_jsonl(json_dir / "chart_points_5min.jsonl.gz", [])

    def test_five_workbooks_are_json_only_typed_styled_and_reopenable(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            json_dir = root / "json"
            self._write_fixture(json_dir)
            real_open = Path.open

            def no_pdf_open(path: Path, *args, **kwargs):
                if path.suffix.casefold() == ".pdf":
                    raise AssertionError(f"PDF access is forbidden: {path}")
                return real_open(path, *args, **kwargs)

            with patch.object(Path, "open", no_pdf_open):
                paths = export_excel(json_dir, root / "excel")

            self.assertEqual([path.name for path in paths], list(EXPECTED_WORKBOOKS))
            verification = inspect_workbooks(paths)
            self.assertEqual(
                {name: item["sheet_names"] for name, item in verification.items()},
                {name: list(sheets) for name, sheets in EXPECTED_WORKBOOKS.items()},
            )
            self.assertTrue(all(item["formula_error_count"] == 0 for item in verification.values()))
            self.assertTrue(all(item["all_sheets_reopenable"] for item in verification.values()))

            demand = verification["demand_hourly.xlsx"]
            row = demand["sample_rows"]["hourly_demand"]
            self.assertEqual(row["demand_scope"], "island_interconnected")
            self.assertIsInstance(row["point_on_hour_mw"], (int, float))
            self.assertIsInstance(row["is_latest_version"], bool)
            self.assertEqual(row["filename_revision"], 1)
            self.assertEqual(row["performance_date"], "2025-01-01")
            self.assertEqual(demand["sheets"]["hourly_demand"]["row_count"], 1)
            self.assertEqual(demand["sheets"]["daily_peaks"]["row_count"], 2)

            report_values = verification["report_values.xlsx"]
            outlook = report_values["sample_rows"]["outlook_values"]
            peak = report_values["sample_rows"]["actual_and_forecast_peaks"]
            self.assertEqual(outlook["available_supply_mw"], 1284)
            self.assertEqual(outlook["demand_scope"], "island_interconnected")
            self.assertEqual(peak["exports_at_peak_mw"], 194)
            self.assertEqual(peak["lil_net_imports_mwh"], 1793)
            self.assertEqual(report_values["sheets"]["source_versions"]["row_count"], 2)

            forecast = verification["forecasts.xlsx"]["sample_rows"]["forecasts"]
            self.assertEqual(forecast["forecast_date"], "2025-01-02")
            self.assertEqual(forecast["morning_temp_c"], -4)
            self.assertEqual(forecast["demand_scope"], "island_interconnected")

            note_book = verification["supply_notes.xlsx"]
            note = note_book["sample_rows"]["supply_notes"]
            self.assertEqual(note["record_type"], "supply_note")
            self.assertEqual(note["rated_mw"], 67)
            self.assertEqual(note_book["sheets"]["supply_notes"]["row_count"], 4)

            quality = verification["extraction_quality.xlsx"]
            self.assertEqual(quality["sheets"]["document_status"]["row_count"], 3)
            self.assertEqual(quality["sheets"]["field_failures"]["row_count"], 2)
            self.assertEqual(
                quality["sample_rows"]["field_failures"]["issue_code"],
                "filename_internal_date_conflict",
            )

            for workbook in verification.values():
                for sheet in workbook["sheets"].values():
                    self.assertTrue(sheet["freeze_row_1"])
                    self.assertFalse(sheet["show_grid_lines"])
                    self.assertTrue(sheet["has_filter_table"])
                    self.assertTrue(sheet["has_inside_vertical_borders"])
                    self.assertEqual(sheet["header_fill"].upper(), "#17365D")
                    self.assertEqual(sheet["header_font_color"].upper(), "#FFFFFF")
                    self.assertEqual(sheet["data_row_height"], 36)
                    if sheet["document_sha256_width"] is not None:
                        self.assertEqual(sheet["document_sha256_width"], 42)

            coverage = quality["sample_rows"]["coverage_summary"]
            self.assertTrue(str(coverage["value"]).startswith("="))
            self.assertEqual(coverage["metric"], "total_documents")
            expected_coverage = {
                "total_documents": 3,
                "status_pass": 1,
                "status_warning": 1,
                "status_error": 0,
                "status_non_daily": 1,
                "status_unreadable": 0,
                "latest_report_versions": 1,
                "field_failure_rows": 2,
                "visual_reviews_pending": 1,
            }
            formula_cells = quality["sheets"]["coverage_summary"]["formula_cells"]
            self.assertTrue(
                all(cell["formula"].startswith("=") for cell in formula_cells)
            )
            self.assertEqual(
                {
                    cell["row_key"]: cell["calculated_value"]
                    for cell in formula_cells
                },
                expected_coverage,
            )

            previews = sorted((root / "qa" / "excel").rglob("*.png"))
            self.assertEqual(len(previews), 17)
            self.assertTrue(all(path.stat().st_size > 0 for path in previews))
            build_verification = json.loads(
                (root / "qa" / "excel" / "verification.json").read_text(
                    encoding="utf-8"
                )
            )
            for workbook in build_verification.values():
                for sheet_name, sheet in workbook["sheets"].items():
                    self.assertEqual(
                        workbook["preview_column_counts"][sheet_name],
                        sheet["column_count"],
                    )
            self.assertEqual(_artifact_temp_files(root), [])
            self.assertFalse(any(root.rglob("node_modules")))
            self.assertFalse(any(root.glob("pubnl-excel-builder-*")))

    def test_flattening_retains_scope_versions_exports_notes_and_footnotes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            json_dir = root / "json"
            self._write_fixture(json_dir)
            payload = _payload(json_dir, root / "excel")
            sheets = {
                sheet["name"]: sheet
                for workbook in payload["workbooks"]
                for sheet in workbook["sheets"]
            }
            report_sha256 = {"a" * 64, "b" * 64}
            for sheet in sheets.values():
                for row in sheet["rows"]:
                    if row.get("document_sha256") not in report_sha256:
                        continue
                    self.assertIn("filename_revision", row)
                    self.assertIn("is_latest_version", row)
            self.assertEqual(
                {row["demand_scope"] for row in sheets["hourly_demand"]["rows"]},
                {"island_interconnected"},
            )
            self.assertNotIn(
                "island_demand",
                {column["name"] for column in sheets["hourly_demand"]["columns"]},
            )
            self.assertEqual(
                sheets["actual_and_forecast_peaks"]["rows"][0]["exports_at_peak_mw"],
                194,
            )
            self.assertEqual(
                {row["record_type"] for row in sheets["supply_notes"]["rows"]},
                {"supply_note", "footnote"},
            )

    def test_dense_value_boundaries_have_strong_separators(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            json_dir = root / "json"
            self._write_fixture(json_dir)
            verification = inspect_workbooks(export_excel(json_dir, root / "excel"))
            self.assertIn(
                "peak_error_mw",
                verification["extraction_quality.xlsx"]["sheets"][
                    "chart_validation"
                ]["strong_boundary_after"],
            )
            self.assertIn(
                "rated_mw",
                verification["supply_notes.xlsx"]["sheets"]["supply_notes"][
                    "strong_boundary_after"
                ],
            )
            self.assertIn(
                "value",
                verification["extraction_quality.xlsx"]["sheets"][
                    "coverage_summary"
                ]["strong_boundary_after"],
            )

    def test_dense_sheet_omits_redundant_full_grid_formatting(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            json_dir = root / "json"
            self._write_fixture(json_dir)
            payload = _payload(json_dir, root / "excel")
            hourly = payload["workbooks"][0]["sheets"][0]
            hourly["dense_layout"] = True

            result = _run_builder("build", payload, root)

            metadata = result["workbooks"]["demand_hourly.xlsx"]["sheets"][
                "hourly_demand"
            ]
            self.assertFalse(metadata["has_inside_vertical_borders"])
            self.assertIsNone(metadata["data_row_height"])

    def test_logical_export_is_deterministic_and_atomic(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            json_dir = root / "json"
            self._write_fixture(json_dir)
            first_paths = export_excel(json_dir, root / "first")
            second_paths = export_excel(json_dir, root / "second")
            first = inspect_workbooks(first_paths)
            second = inspect_workbooks(second_paths)
            self.assertEqual(
                {name: item["logical_sha256"] for name, item in first.items()},
                {name: item["logical_sha256"] for name, item in second.items()},
            )
            self.assertFalse(any(root.rglob("*.tmp.xlsx")))
            self.assertFalse(any(root.rglob("*.tmp.json")))

    def test_invalid_json_does_not_replace_existing_workbooks(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            json_dir = root / "json"
            self._write_fixture(json_dir)
            output_dir = root / "excel"
            paths = export_excel(json_dir, output_dir)
            before = {path.name: path.read_bytes() for path in paths}
            (json_dir / "reports.jsonl").write_text("{not-json}\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                export_excel(json_dir, output_dir)
            self.assertEqual(
                before,
                {path.name: path.read_bytes() for path in paths},
            )
            self.assertEqual(_artifact_temp_files(root), [])

    def test_artifact_builder_failure_cleans_temp_xlsx_and_sidecars(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            json_dir = root / "json"
            self._write_fixture(json_dir)
            payload = _payload(json_dir, root / "excel")
            coverage = payload["workbooks"][-1]["sheets"][-1]
            coverage["rows"][0]["value"] = {"formula": "=#REF!"}
            with self.assertRaises(RuntimeError):
                _run_builder("build", payload, root)
            self.assertEqual(_artifact_temp_files(root), [])
            self.assertFalse(any(root.rglob("node_modules")))

    def test_builder_uses_production_safe_node_heap_limit(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)

            def complete_builder(command, **kwargs):
                Path(command[-1]).write_text('{"status":"ok"}\n', encoding="utf-8")
                return subprocess.CompletedProcess(command, 0, "", "")

            with patch(
                "pubnl_extract.excel_export.subprocess.run",
                side_effect=complete_builder,
            ) as run:
                _run_builder("smoke", {}, root)

            command = run.call_args.args[0]
            self.assertEqual(command[1], "--max-old-space-size=12288")


if __name__ == "__main__":
    unittest.main()
