from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from .json_export import iter_jsonl


# The final hourly workbook contains about 1.31 million populated cells and the
# artifact-tool XLSX serializer is in-memory. Bound V8 to 75% of the 16 GiB
# production host so the dense-layout export has explicit, finite headroom.
NODE_MAX_OLD_SPACE_MB = 12288

EXPECTED_WORKBOOKS: dict[str, tuple[str, ...]] = {
    "demand_hourly.xlsx": (
        "hourly_demand",
        "daily_peaks",
        "data_dictionary",
    ),
    "report_values.xlsx": (
        "report_summary",
        "outlook_values",
        "actual_and_forecast_peaks",
        "source_versions",
        "data_dictionary",
    ),
    "forecasts.xlsx": ("forecasts", "data_dictionary"),
    "supply_notes.xlsx": ("supply_notes", "data_dictionary"),
    "extraction_quality.xlsx": (
        "document_status",
        "field_failures",
        "chart_validation",
        "visual_review_log",
        "coverage_summary",
    ),
}

DENSE_LAYOUT_CELL_THRESHOLD = 1_000_000

_PROVENANCE = (
    ("document_sha256", "text", "SHA-256 identity of the distinct source PDF."),
    ("filename_revision", "integer", "Revision number parsed from the source filename."),
    ("is_latest_version", "boolean", "True for the selected latest revision of the logical report."),
)


def _columns(*items: tuple[str, str, str]) -> list[dict[str, str]]:
    return [
        {"name": name, "type": data_type, "description": description}
        for name, data_type, description in items
    ]


SHEET_COLUMNS: dict[str, list[dict[str, str]]] = {
    "hourly_demand": _columns(
        _PROVENANCE[0],
        ("performance_date", "date", "Date represented by the reconstructed chart."),
        ("demand_scope", "text", "Demand definition: NLH system or Island interconnected."),
        ("hour_start", "text", "Local hour start in HH:MM."),
        ("point_on_hour_mw", "number", "Estimated demand at the exact hour."),
        ("hourly_average_mw", "number", "Mean of the twelve reconstructed five-minute points."),
        ("hourly_min_mw", "number", "Minimum reconstructed demand in the hour."),
        ("hourly_max_mw", "number", "Maximum reconstructed demand in the hour."),
        ("samples_used", "integer", "Number of five-minute samples aggregated."),
        ("confidence", "confidence", "Chart digitization confidence from zero to one."),
        _PROVENANCE[1],
        _PROVENANCE[2],
    ),
    "daily_peaks": _columns(
        _PROVENANCE[0],
        ("performance_date", "date", "Date represented by the printed peak."),
        ("demand_scope", "text", "Demand definition attached to the peak."),
        ("printed_peak_mw", "number", "Peak demand printed on the report chart."),
        ("printed_peak_time", "text", "Local time printed for the peak."),
        _PROVENANCE[1],
        _PROVENANCE[2],
    ),
    "report_summary": _columns(
        _PROVENANCE[0],
        ("source_filename", "text", "Preferred local source filename for this document."),
        ("template_family", "text", "Detected report layout family."),
        ("demand_scope", "text", "Demand definition used throughout the report."),
        ("performance_date", "date", "Date represented by the actual chart."),
        ("filed_date", "date", "Date on which the report says it was filed."),
        ("outlook_date", "date", "Date represented by the outlook table."),
        ("internal_revision_date", "date", "Revision date printed inside the PDF, when present."),
        _PROVENANCE[1],
        _PROVENANCE[2],
        ("extraction_status", "text", "Structured extraction status."),
        ("extraction_confidence", "confidence", "Text/table extraction confidence."),
        ("page_count", "integer", "Number of pages in the source report."),
        ("layout_fingerprint", "text", "Stable semantic layout fingerprint."),
        ("extraction_warnings", "text", "Semicolon-delimited extraction warnings."),
        ("chart_method", "text", "Method used to reconstruct chart series."),
        ("chart_confidence", "confidence", "Chart reconstruction confidence."),
        ("chart_warnings", "text", "Semicolon-delimited chart warnings."),
    ),
    "outlook_values": _columns(
        _PROVENANCE[0],
        ("outlook_date", "date", "Date represented by the outlook table."),
        ("demand_scope", "text", "Demand definition used by the report."),
        ("available_supply_mw", "number", "Available system supply."),
        ("generation_mw", "number", "NLH Island generation."),
        ("purchases_mw", "number", "NLH Island power purchases."),
        ("nlh_generation_and_purchases_mw", "number", "Combined early-template NLH generation and purchases."),
        ("other_generation_mw", "number", "Newfoundland Power and other owned generation."),
        ("net_imports_mw", "number", "Net imports to the Island."),
        ("peak_forecast_mw", "number", "Printed system peak demand forecast."),
        _PROVENANCE[1],
        _PROVENANCE[2],
    ),
    "actual_and_forecast_peaks": _columns(
        _PROVENANCE[0],
        ("performance_date", "date", "Actual performance date for the report."),
        ("outlook_date", "date", "Outlook date for forecast peak rows."),
        ("peak_kind", "text", "Semantic peak type."),
        ("demand_mw", "number", "Printed peak demand."),
        ("time_local", "text", "Printed local peak time, when supplied."),
        ("scope", "text", "Demand definition attached to the peak."),
        ("source", "text", "Peak provenance, normally printed."),
        ("exports_at_peak_mw", "number", "Exports at the actual Island peak, when printed."),
        ("lil_net_imports_mwh", "number", "LIL net energy imports printed in Section 3."),
        _PROVENANCE[1],
        _PROVENANCE[2],
    ),
    "source_versions": _columns(
        ("source_occurrence_id", "text", "Unique occurrence on a PUB NL month page."),
        ("source_month", "text", "Month page from which the link was collected."),
        ("source_page", "text", "Month-page identifier."),
        ("source_url", "text", "Original source URL."),
        ("local_filename", "text", "Downloaded local filename."),
        _PROVENANCE[0],
        ("document_type", "text", "Inventory document classification."),
        ("pdf_parse_status", "text", "Inventory-level PDF readability status."),
        _PROVENANCE[1],
        _PROVENANCE[2],
    ),
    "forecasts": _columns(
        _PROVENANCE[0],
        ("report_date", "date", "Outlook date of the source report."),
        ("demand_scope", "text", "Demand definition used by forecast demand values."),
        ("forecast_date", "date", "Calendar date of the forecast row."),
        ("horizon_day", "integer", "One-based forecast horizon."),
        ("morning_temp_c", "number", "Morning temperature forecast in Celsius."),
        ("evening_temp_c", "number", "Evening temperature forecast in Celsius."),
        ("morning_demand_mw", "number", "Morning demand forecast."),
        ("evening_demand_mw", "number", "Evening demand forecast."),
        ("daily_forecast_mw", "number", "Daily peak demand forecast."),
        ("adjusted_mw", "number", "Adjusted daily peak forecast, when printed."),
        _PROVENANCE[1],
        _PROVENANCE[2],
    ),
    "supply_notes": _columns(
        _PROVENANCE[0],
        ("performance_date", "date", "Performance date associated with the report."),
        ("record_type", "text", "Supply note or report footnote."),
        ("note_id", "text", "Printed note identifier, when present."),
        ("section_date", "date", "Date in the note-section heading."),
        ("event_date", "date", "Parsed equipment-event date."),
        ("event_time", "text", "Parsed equipment-event local time."),
        ("equipment", "text", "Parsed equipment name."),
        ("status", "text", "Parsed availability status."),
        ("available_mw", "number", "Available capacity in MW, when stated."),
        ("rated_mw", "number", "Rated capacity in MW, when stated."),
        ("raw_text", "text", "Verbatim extracted note text."),
        _PROVENANCE[1],
        _PROVENANCE[2],
    ),
    "document_status": _columns(
        _PROVENANCE[0],
        ("source_filename", "text", "Preferred local report filename, when parsed."),
        ("template_family", "text", "Detected report family, when parsed."),
        ("demand_scope", "text", "Demand definition, when parsed."),
        ("status", "text", "Overall validation status."),
        ("table_validation", "text", "Table validation result."),
        ("visual_review", "text", "Manual visual-review state."),
        ("issue_count", "integer", "Number of validation issues."),
        ("issues", "text", "Semicolon-delimited validation issues."),
        _PROVENANCE[1],
        _PROVENANCE[2],
    ),
    "field_failures": _columns(
        _PROVENANCE[0],
        ("issue_code", "text", "One validation issue per row."),
        ("status", "text", "Overall document validation status."),
        _PROVENANCE[1],
        _PROVENANCE[2],
    ),
    "chart_validation": _columns(
        _PROVENANCE[0],
        ("status", "text", "Overall document validation status."),
        ("expected_chart_series", "integer", "Expected number of source-truth chart series."),
        ("extracted_chart_series", "integer", "Number of reconstructed chart series."),
        ("printed_peak_mw", "number", "Peak demand printed on the report."),
        ("reconstructed_peak_mw", "number", "Peak from the reconstructed demand curve."),
        ("peak_error_mw", "number", "Absolute printed-versus-reconstructed peak difference."),
        ("printed_peak_time", "text", "Printed local peak time."),
        ("reconstructed_peak_time", "text", "Local time of the reconstructed peak."),
        _PROVENANCE[1],
        _PROVENANCE[2],
    ),
    "visual_review_log": _columns(
        _PROVENANCE[0],
        ("source_filename", "text", "Preferred local report filename, when parsed."),
        ("template_family", "text", "Detected report family, when parsed."),
        ("visual_review", "text", "Manual visual-review state."),
        ("status", "text", "Overall validation status."),
        ("issues", "text", "Semicolon-delimited issues to consider during review."),
        _PROVENANCE[1],
        _PROVENANCE[2],
    ),
    "coverage_summary": _columns(
        ("metric", "text", "Coverage or quality metric."),
        ("value", "formula", "Formula-derived count from the quality workbook."),
        ("definition", "text", "Interpretation of the metric."),
    ),
    "data_dictionary": _columns(
        ("sheet_name", "text", "Worksheet containing the field."),
        ("field", "text", "Column name."),
        ("data_type", "text", "Stored workbook value type."),
        ("description", "text", "Field definition and provenance."),
    ),
}


def _value(raw_number: Any) -> float | None:
    if raw_number is None:
        return None
    if isinstance(raw_number, Mapping):
        return raw_number.get("value")
    return None


def _joined(items: Any) -> str:
    if not items:
        return ""
    return "; ".join(str(item) for item in items)


def _read_rows(json_dir: Path, name: str) -> list[dict[str, Any]]:
    path = json_dir / name
    if not path.is_file():
        raise FileNotFoundError(path)
    try:
        return list(iter_jsonl(path))
    except ValueError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read canonical JSONL: {path}") from exc


def _load_inputs(json_dir: Path) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    json_dir = Path(json_dir)
    occurrences = _read_rows(json_dir, "source_occurrences.jsonl")
    reports = _read_rows(json_dir, "reports.jsonl")
    hourly = _read_rows(json_dir, "hourly_demand.jsonl")
    validations = _read_rows(json_dir, "extraction_validation.jsonl")
    return occurrences, reports, hourly, validations


def _provenance(report: Mapping[str, Any] | None) -> dict[str, Any]:
    if report is None:
        return {"filename_revision": None, "is_latest_version": None}
    revision = report.get("revision") or {}
    return {
        "filename_revision": revision.get("filename_revision"),
        "is_latest_version": revision.get("is_latest_version"),
    }


def iter_hourly_rows(
    hourly: Iterable[Mapping[str, Any]], reports_by_sha: Mapping[str, Mapping[str, Any]]
) -> Iterator[dict[str, Any]]:
    for source in sorted(
        hourly,
        key=lambda row: (
            str(row.get("performance_date", "")),
            str(row.get("document_sha256", "")),
            str(row.get("hour_start", "")),
        ),
    ):
        report = reports_by_sha.get(str(source.get("document_sha256")))
        yield {**source, **_provenance(report)}


def iter_daily_peak_rows(reports: Iterable[Mapping[str, Any]]) -> Iterator[dict[str, Any]]:
    for report in sorted(reports, key=lambda row: str(row["document_sha256"])):
        peak = report.get("actual_peak") or {}
        yield {
            "document_sha256": report["document_sha256"],
            "performance_date": (report.get("dates") or {}).get("performance_date"),
            "demand_scope": report.get("demand_scope"),
            "printed_peak_mw": peak.get("demand_mw"),
            "printed_peak_time": peak.get("time_local"),
            **_provenance(report),
        }


def iter_report_summary_rows(reports: Iterable[Mapping[str, Any]]) -> Iterator[dict[str, Any]]:
    for report in sorted(reports, key=lambda row: str(row["document_sha256"])):
        dates = report.get("dates") or {}
        revision = report.get("revision") or {}
        extraction = report.get("extraction") or {}
        chart = report.get("chart") or {}
        yield {
            "document_sha256": report["document_sha256"],
            "source_filename": report.get("source_filename"),
            "template_family": report.get("template_family"),
            "demand_scope": report.get("demand_scope"),
            "performance_date": dates.get("performance_date"),
            "filed_date": dates.get("filed_date"),
            "outlook_date": dates.get("outlook_date"),
            "internal_revision_date": revision.get("internal_revision_date"),
            **_provenance(report),
            "extraction_status": extraction.get("status"),
            "extraction_confidence": extraction.get("confidence"),
            "page_count": extraction.get("page_count"),
            "layout_fingerprint": extraction.get("layout_fingerprint"),
            "extraction_warnings": _joined(extraction.get("warnings")),
            "chart_method": chart.get("method"),
            "chart_confidence": chart.get("confidence"),
            "chart_warnings": _joined(chart.get("warnings")),
        }


OUTLOOK_FIELDS = (
    "available_supply_mw",
    "generation_mw",
    "purchases_mw",
    "nlh_generation_and_purchases_mw",
    "other_generation_mw",
    "net_imports_mw",
    "peak_forecast_mw",
)


def iter_outlook_rows(reports: Iterable[Mapping[str, Any]]) -> Iterator[dict[str, Any]]:
    for report in sorted(reports, key=lambda row: str(row["document_sha256"])):
        outlook = report.get("outlook") or {}
        row = {
            "document_sha256": report["document_sha256"],
            "outlook_date": (report.get("dates") or {}).get("outlook_date"),
            "demand_scope": report.get("demand_scope"),
            **{name: _value(outlook.get(name)) for name in OUTLOOK_FIELDS},
            **_provenance(report),
        }
        yield row


def iter_peak_rows(reports: Iterable[Mapping[str, Any]]) -> Iterator[dict[str, Any]]:
    for report in sorted(reports, key=lambda row: str(row["document_sha256"])):
        dates = report.get("dates") or {}
        exports = report.get("peak_exports") or {}
        base = {
            "document_sha256": report["document_sha256"],
            "performance_date": dates.get("performance_date"),
            "outlook_date": dates.get("outlook_date"),
            **_provenance(report),
        }
        actual = report.get("actual_peak") or {}
        yield {
            **base,
            "peak_kind": "actual_graph",
            "demand_mw": actual.get("demand_mw"),
            "time_local": actual.get("time_local"),
            "scope": actual.get("scope", report.get("demand_scope")),
            "source": actual.get("source"),
            "exports_at_peak_mw": _value(exports.get("exports_at_peak_mw")),
            "lil_net_imports_mwh": _value(exports.get("lil_net_imports_mwh")),
        }
        for peak in report.get("additional_peaks") or []:
            yield {
                **base,
                "peak_kind": peak.get("kind"),
                "demand_mw": peak.get("demand_mw"),
                "time_local": peak.get("time_local"),
                "scope": peak.get("scope"),
                "source": peak.get("source"),
                "exports_at_peak_mw": None,
                "lil_net_imports_mwh": None,
            }


def iter_source_version_rows(
    occurrences: Iterable[Mapping[str, Any]],
    reports_by_sha: Mapping[str, Mapping[str, Any]],
) -> Iterator[dict[str, Any]]:
    for occurrence in sorted(
        occurrences, key=lambda row: str(row.get("source_occurrence_id", ""))
    ):
        report = reports_by_sha.get(str(occurrence.get("document_sha256")))
        yield {**occurrence, **_provenance(report)}


FORECAST_FIELDS = (
    "morning_temp_c",
    "evening_temp_c",
    "morning_demand_mw",
    "evening_demand_mw",
    "daily_forecast_mw",
    "adjusted_mw",
)


def iter_forecast_rows(reports: Iterable[Mapping[str, Any]]) -> Iterator[dict[str, Any]]:
    for report in sorted(reports, key=lambda row: str(row["document_sha256"])):
        for forecast in report.get("forecast_rows") or []:
            yield {
                "document_sha256": report["document_sha256"],
                "report_date": (report.get("dates") or {}).get("outlook_date"),
                "demand_scope": report.get("demand_scope"),
                "forecast_date": forecast.get("forecast_date"),
                "horizon_day": forecast.get("horizon_day"),
                **{name: _value(forecast.get(name)) for name in FORECAST_FIELDS},
                **_provenance(report),
            }


def iter_note_rows(reports: Iterable[Mapping[str, Any]]) -> Iterator[dict[str, Any]]:
    for report in sorted(reports, key=lambda row: str(row["document_sha256"])):
        base = {
            "document_sha256": report["document_sha256"],
            "performance_date": (report.get("dates") or {}).get("performance_date"),
            **_provenance(report),
        }
        for note in report.get("supply_notes") or []:
            yield {**base, "record_type": "supply_note", **note}
        for index, footnote in enumerate(report.get("footnotes") or [], 1):
            yield {
                **base,
                "record_type": "footnote",
                "note_id": str(index),
                "section_date": None,
                "event_date": None,
                "event_time": None,
                "equipment": None,
                "status": None,
                "available_mw": None,
                "rated_mw": None,
                "raw_text": footnote,
            }


def _quality_rows(
    validations: Iterable[Mapping[str, Any]],
    reports_by_sha: Mapping[str, Mapping[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    document_status = []
    field_failures = []
    chart_validation = []
    visual_review_log = []
    for validation in sorted(
        validations, key=lambda row: str(row.get("document_sha256", ""))
    ):
        sha256 = str(validation.get("document_sha256"))
        report = reports_by_sha.get(sha256)
        provenance = _provenance(report)
        issues = validation.get("issues") or []
        document_status.append(
            {
                "document_sha256": sha256,
                "source_filename": None if report is None else report.get("source_filename"),
                "template_family": None if report is None else report.get("template_family"),
                "demand_scope": None if report is None else report.get("demand_scope"),
                "status": validation.get("status"),
                "table_validation": validation.get("table_validation"),
                "visual_review": validation.get("visual_review"),
                "issue_count": len(issues),
                "issues": _joined(issues),
                **provenance,
            }
        )
        for issue in issues:
            field_failures.append(
                {
                    "document_sha256": sha256,
                    "issue_code": issue,
                    "status": validation.get("status"),
                    **provenance,
                }
            )
        chart_validation.append(
            {
                "document_sha256": sha256,
                "status": validation.get("status"),
                "expected_chart_series": validation.get("expected_chart_series"),
                "extracted_chart_series": validation.get("extracted_chart_series"),
                "printed_peak_mw": validation.get("printed_peak_mw"),
                "reconstructed_peak_mw": validation.get("reconstructed_peak_mw"),
                "peak_error_mw": validation.get("peak_error_mw"),
                "printed_peak_time": validation.get("printed_peak_time"),
                "reconstructed_peak_time": validation.get("reconstructed_peak_time"),
                **provenance,
            }
        )
        visual_review_log.append(
            {
                "document_sha256": sha256,
                "source_filename": None if report is None else report.get("source_filename"),
                "template_family": None if report is None else report.get("template_family"),
                "visual_review": validation.get("visual_review"),
                "status": validation.get("status"),
                "issues": _joined(issues),
                **provenance,
            }
        )
    return {
        "document_status": document_status,
        "field_failures": field_failures,
        "chart_validation": chart_validation,
        "visual_review_log": visual_review_log,
    }


def _coverage_rows(quality: Mapping[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    status_last = max(2, len(quality["document_status"]) + 1)
    failure_last = max(2, len(quality["field_failures"]) + 1)
    review_last = max(2, len(quality["visual_review_log"]) + 1)
    return [
        {
            "metric": "total_documents",
            "value": {"formula": f"=COUNTA('document_status'!$A$2:$A${status_last})"},
            "definition": "Distinct documents represented by validation records.",
        },
        *(
            {
                "metric": f"status_{status}",
                "value": {"formula": f'=COUNTIF(\'document_status\'!$E$2:$E${status_last},"{status}")'},
                "definition": f"Documents with validation status {status}.",
            }
            for status in ("pass", "warning", "error", "non_daily", "unreadable")
        ),
        {
            "metric": "latest_report_versions",
            "value": {"formula": f"=COUNTIF('document_status'!$K$2:$K${status_last},1)"},
            "definition": "Parsed reports marked as the latest logical revision.",
        },
        {
            "metric": "field_failure_rows",
            "value": {"formula": f"=COUNTA('field_failures'!$B$2:$B${failure_last})"},
            "definition": "Individual validation issue rows.",
        },
        {
            "metric": "visual_reviews_pending",
            "value": {"formula": f'=COUNTIF(\'visual_review_log\'!$D$2:$D${review_last},"pending")'},
            "definition": "Documents still awaiting manual visual review.",
        },
    ]


def _dictionary_rows(sheet_names: Iterable[str]) -> list[dict[str, str]]:
    rows = []
    for sheet_name in sheet_names:
        if sheet_name == "data_dictionary":
            continue
        for column in SHEET_COLUMNS[sheet_name]:
            rows.append(
                {
                    "sheet_name": sheet_name,
                    "field": column["name"],
                    "data_type": column["type"],
                    "description": column["description"],
                }
            )
    return rows


def _sheet(name: str, rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    columns = SHEET_COLUMNS[name]
    names = [column["name"] for column in columns]
    normalized = [
        {column: row.get(column) for column in names}
        for row in rows
    ]
    return {
        "name": name,
        "columns": columns,
        "rows": normalized,
        "dense_layout": len(normalized) * len(columns) > DENSE_LAYOUT_CELL_THRESHOLD,
    }


def _payload(json_dir: Path, output_dir: Path) -> dict[str, Any]:
    occurrences, reports, hourly, validations = _load_inputs(json_dir)
    reports_by_sha = {
        str(report["document_sha256"]): report for report in reports
    }
    quality = _quality_rows(validations, reports_by_sha)
    quality["coverage_summary"] = _coverage_rows(quality)

    workbook_rows: dict[str, dict[str, list[dict[str, Any]]]] = {
        "demand_hourly.xlsx": {
            "hourly_demand": list(iter_hourly_rows(hourly, reports_by_sha)),
            "daily_peaks": list(iter_daily_peak_rows(reports)),
        },
        "report_values.xlsx": {
            "report_summary": list(iter_report_summary_rows(reports)),
            "outlook_values": list(iter_outlook_rows(reports)),
            "actual_and_forecast_peaks": list(iter_peak_rows(reports)),
            "source_versions": list(iter_source_version_rows(occurrences, reports_by_sha)),
        },
        "forecasts.xlsx": {"forecasts": list(iter_forecast_rows(reports))},
        "supply_notes.xlsx": {"supply_notes": list(iter_note_rows(reports))},
        "extraction_quality.xlsx": quality,
    }

    workbooks = []
    for filename, expected_sheets in EXPECTED_WORKBOOKS.items():
        rows_by_sheet = workbook_rows[filename]
        sheets = []
        for name in expected_sheets:
            rows = (
                _dictionary_rows(expected_sheets)
                if name == "data_dictionary"
                else rows_by_sheet[name]
            )
            sheets.append(_sheet(name, rows))
        workbooks.append({"filename": filename, "sheets": sheets})
    return {
        "output_dir": str(output_dir.resolve()),
        "preview_dir": str((output_dir.parent / "qa" / "excel").resolve()),
        "workbooks": workbooks,
    }


def _runtime_paths() -> tuple[Path, Path]:
    configured_runtime = os.environ.get("PUBNL_NODE_RUNTIME")
    if configured_runtime:
        node_runtime = Path(configured_runtime).expanduser()
        if not node_runtime.is_file():
            raise RuntimeError(
                f"PUBNL_NODE_RUNTIME does not name a Node executable: {node_runtime}"
            )
    else:
        discovered_runtime = shutil.which("node")
        if discovered_runtime is None:
            raise RuntimeError(
                "Node.js is unavailable; install node or set PUBNL_NODE_RUNTIME"
            )
        node_runtime = Path(discovered_runtime)

    configured_modules = os.environ.get("PUBNL_NODE_MODULES")
    if configured_modules:
        node_modules = Path(configured_modules).expanduser()
        if not (node_modules / "@oai" / "artifact-tool").exists():
            raise RuntimeError(
                "PUBNL_NODE_MODULES does not contain @oai/artifact-tool: "
                f"{node_modules}"
            )
        return node_runtime, node_modules

    candidates: list[Path] = []
    candidates.extend(
        Path(entry).expanduser()
        for entry in os.environ.get("NODE_PATH", "").split(os.pathsep)
        if entry
    )
    node_prefix = node_runtime.parent.parent
    candidates.extend(
        (node_prefix / "node_modules", node_prefix / "lib" / "node_modules")
    )
    candidates.extend(
        parent / "node_modules" for parent in Path(__file__).resolve().parents
    )
    candidates.extend(
        candidate
        for parent in Path(sys.executable).resolve().parents
        for candidate in (parent / "node_modules", parent / "node" / "node_modules")
    )

    seen: set[Path] = set()
    for node_modules in candidates:
        if node_modules in seen:
            continue
        seen.add(node_modules)
        if (node_modules / "@oai" / "artifact-tool").exists():
            return node_runtime, node_modules

    raise RuntimeError(
        "@oai/artifact-tool is unavailable; set PUBNL_NODE_MODULES or add its "
        "node_modules directory to NODE_PATH"
    )


def _run_builder(mode: str, request: Mapping[str, Any], scratch_parent: Path) -> dict[str, Any]:
    node_runtime, node_modules = _runtime_paths()
    scratch_parent.mkdir(parents=True, exist_ok=True)
    builder_source = Path(__file__).with_name("excel_builder.mjs")
    with tempfile.TemporaryDirectory(
        prefix="pubnl-excel-builder-", dir=scratch_parent
    ) as temporary:
        scratch = Path(temporary)
        builder = scratch / "excel_builder.mjs"
        shutil.copy2(builder_source, builder)
        (scratch / "node_modules").symlink_to(node_modules, target_is_directory=True)
        request_path = scratch / "request.json"
        result_path = scratch / "result.json"
        request_path.write_text(
            json.dumps(request, ensure_ascii=False, allow_nan=False, sort_keys=True),
            encoding="utf-8",
        )
        completed = subprocess.run(
            [
                str(node_runtime),
                f"--max-old-space-size={NODE_MAX_OLD_SPACE_MB}",
                str(builder),
                mode,
                str(request_path),
                str(result_path),
            ],
            cwd=scratch,
            check=False,
            capture_output=True,
            text=True,
        )
        if completed.returncode:
            message = completed.stderr.strip() or completed.stdout.strip()
            raise RuntimeError(f"artifact-tool workbook {mode} failed: {message}")
        try:
            return json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError("artifact-tool workbook result is unreadable") from exc


def export_excel(json_dir: Path, output_dir: Path) -> list[Path]:
    """Generate the five analytical workbooks from canonical JSONL only."""

    json_dir = Path(json_dir)
    output_dir = Path(output_dir)
    payload = _payload(json_dir, output_dir)
    result = _run_builder("build", payload, output_dir.parent)
    expected_names = list(EXPECTED_WORKBOOKS)
    if result.get("workbook_names") != expected_names:
        raise RuntimeError("artifact-tool returned an unexpected workbook set")
    paths = [output_dir / name for name in expected_names]
    if not all(path.is_file() for path in paths):
        raise RuntimeError("artifact-tool did not create every expected workbook")
    return paths


def inspect_workbooks(paths: Iterable[Path]) -> dict[str, Any]:
    """Reopen workbooks through artifact-tool and return compact QA metadata."""

    ordered = [Path(path).resolve() for path in paths]
    if not ordered:
        return {}
    request = {"paths": [str(path) for path in ordered]}
    result = _run_builder("inspect", request, ordered[0].parent.parent)
    return result["workbooks"]
