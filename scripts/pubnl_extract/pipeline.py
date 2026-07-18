from __future__ import annotations

import hashlib
import hmac
import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, is_dataclass
from datetime import date
from math import isfinite
from pathlib import Path
from typing import Any, Iterable

from .chart import (
    POINT_COUNT,
    ChartExtraction,
    _is_dst_fall_back_date,
    extract_chart,
)
from .families import detect_family
from .hourly import aggregate_hourly
from .inventory import (
    group_occurrences_by_document,
    load_occurrences,
    preferred_local_path,
)
from .json_export import write_jsonl
from .models import (
    ReportRecord,
    SourceOccurrence,
    TemplateFamily,
    ValidationRecord,
)
from .parsers.family_ab import parse_family_ab
from .parsers.family_c import parse_family_c
from .parsers.family_de import parse_family_de
from .pdf_layout import PdfLayoutError, read_pdf_layout
from .validation import validate_report
from .versions import mark_latest_versions
from .visual_qa import render_overlay, write_review_log


CACHE_VERSION = 9
CACHE_KEYS = {
    "cache_version",
    "document_sha256",
    "preferred_source_filename",
    "report",
    "chart",
    "hourly",
    "validation",
    "integrity_sha256",
}
VALIDATION_KEYS = {
    "document_sha256",
    "status",
    "table_validation",
    "expected_forecast_rows",
    "extracted_forecast_rows",
    "expected_chart_series",
    "extracted_chart_series",
    "printed_peak_mw",
    "reconstructed_peak_mw",
    "peak_error_mw",
    "printed_peak_time",
    "reconstructed_peak_time",
    "visual_review",
    "issues",
}
VALIDATION_STATUSES = {
    "pass",
    "warning",
    "error",
    "non_daily",
    "unreadable",
}
NON_REPORT_STATUSES = {"error", "non_daily", "unreadable"}
REPORT_KEYS = {
    "schema_version",
    "document_sha256",
    "source_filename",
    "template_family",
    "demand_scope",
    "revision",
    "dates",
    "actual_peak",
    "additional_peaks",
    "outlook",
    "peak_exports",
    "forecast_rows",
    "supply_notes",
    "footnotes",
    "chart",
    "extraction",
}
RAW_NUMBER_KEYS = {"raw", "value", "unit"}
FORECAST_KEYS = {
    "forecast_date",
    "horizon_day",
    "morning_temp_c",
    "evening_temp_c",
    "morning_demand_mw",
    "evening_demand_mw",
    "daily_forecast_mw",
    "adjusted_mw",
}
SUPPLY_NOTE_KEYS = {
    "note_id",
    "section_date",
    "event_date",
    "event_time",
    "equipment",
    "status",
    "available_mw",
    "rated_mw",
    "raw_text",
}
CHART_EXTRACTION_KEYS = {
    "points",
    "series_codes",
    "plot_bbox",
    "polylines",
    "confidence",
    "warnings",
}
CHART_POINT_KEYS = {
    "document_sha256",
    "performance_date",
    "minute_of_day",
    "time_local",
    "values_mw",
    "method",
    "confidence",
}
HOURLY_KEYS = {
    "document_sha256",
    "performance_date",
    "demand_scope",
    "hour_start",
    "point_on_hour_mw",
    "hourly_average_mw",
    "hourly_min_mw",
    "hourly_max_mw",
    "samples_used",
    "confidence",
}
GAP_POINT_METHOD = "pdf_vector_gap_interpolation"
DST_OVERLAP_METHOD = "pdf_vector_dst_overlap_average"
DST_TAIL_METHOD = "pdf_vector_dst_tail_hold"
WARNING_PREFIXES_BY_METHOD = {
    GAP_POINT_METHOD: (
        "daylight_saving_time_gap_interpolated",
        "chart_geometry_gap_interpolated",
    ),
    DST_OVERLAP_METHOD: ("daylight_saving_time_overlap_averaged",),
    DST_TAIL_METHOD: ("daylight_saving_time_tail_imputed",),
}
DAILY_FAMILIES = {
    TemplateFamily.EARLY_PRE_SECTION.value,
    TemplateFamily.NLH_FIVE_DAY_SECTIONED.value,
    TemplateFamily.ISLAND_SEVEN_DAY_V1.value,
    TemplateFamily.EXPORTS_AWARE_V2.value,
    TemplateFamily.MODERN_EXPORTS_V3.value,
}
AUDITED_THREE_SERIES_SHA256 = (
    "2a5d95691160507536a4c0d0381def1db3cb6c11e5edbd2b14d24729833c76ab"
)

AB_FAMILIES = {
    TemplateFamily.EARLY_PRE_SECTION,
    TemplateFamily.NLH_FIVE_DAY_SECTIONED,
}
NON_DAILY_FAMILIES = {
    TemplateFamily.NON_DAILY_CORRESPONDENCE,
    TemplateFamily.NON_DAILY_CHANGES,
}


@dataclass(frozen=True)
class PipelineConfig:
    source_dir: Path
    inventory_csv: Path
    output_dir: Path
    work_dir: Path
    selected_filenames: set[str] | None
    workers: int
    generate_qa: bool


@dataclass(frozen=True)
class PipelineSummary:
    occurrence_count: int
    document_count: int
    report_count: int
    chart_success_count: int
    validation_error_count: int


@dataclass(frozen=True)
class DocumentResult:
    document_sha256: str
    report: ReportRecord | dict[str, Any] | None
    chart: ChartExtraction | dict[str, Any] | None
    hourly: tuple[Any, ...]
    validation: ValidationRecord | dict[str, Any]


def _jsonable(value: Any) -> Any:
    if is_dataclass(value):
        return _jsonable(asdict(value))
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _field(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def _validation_outcome(
    document_sha256: str,
    status: str,
    issue: str,
) -> ValidationRecord:
    return ValidationRecord(
        document_sha256=document_sha256,
        status=status,
        table_validation="not_applicable",
        expected_forecast_rows=None,
        extracted_forecast_rows=None,
        expected_chart_series=None,
        extracted_chart_series=None,
        printed_peak_mw=None,
        reconstructed_peak_mw=None,
        peak_error_mw=None,
        printed_peak_time=None,
        reconstructed_peak_time=None,
        visual_review="not_applicable",
        issues=[issue],
    )


def _empty_result(
    document_sha256: str,
    status: str,
    issue: str,
) -> DocumentResult:
    return DocumentResult(
        document_sha256=document_sha256,
        report=None,
        chart=None,
        hourly=(),
        validation=_validation_outcome(document_sha256, status, issue),
    )


def _parser_for(family: TemplateFamily):
    if family in AB_FAMILIES:
        return parse_family_ab
    if family == TemplateFamily.ISLAND_SEVEN_DAY_V1:
        return parse_family_c
    if family in {
        TemplateFamily.EXPORTS_AWARE_V2,
        TemplateFamily.MODERN_EXPORTS_V3,
    }:
        return parse_family_de
    return None


def _append_issue(
    validation: ValidationRecord,
    issue: str,
    *,
    status: str | None = None,
) -> None:
    if issue not in validation.issues:
        validation.issues.append(issue)
    if status is not None:
        validation.status = status


def _chart_metadata(chart: ChartExtraction) -> dict[str, Any]:
    first_point = chart.points[0] if chart.points else None
    return {
        "series_available": list(chart.series_codes),
        "points_file": "chart_points_5min.jsonl.gz",
        "method": _field(first_point, "method"),
        "confidence": chart.confidence,
        "warnings": list(chart.warnings),
    }


def _expectation(
    document_sha256: str,
    page_count: int,
) -> dict[str, Any]:
    expectation: dict[str, Any] = {"expected_pages": page_count}
    # Audited source truth: this one transition PDF physically has three
    # legend curves. The override is document-identity-specific by design.
    if document_sha256 == AUDITED_THREE_SERIES_SHA256:
        expectation["expected_chart_series"] = 3
    return expectation


def extract_document(
    path: Path,
    occurrence_group: Iterable[SourceOccurrence],
) -> DocumentResult:
    occurrences = tuple(occurrence_group)
    if not occurrences:
        raise ValueError("occurrence_group must not be empty")
    document_sha256 = occurrences[0].document_sha256
    if any(row.document_sha256 != document_sha256 for row in occurrences):
        raise ValueError("occurrence_group contains multiple SHA-256 values")

    try:
        layout = read_pdf_layout(Path(path))
    except PdfLayoutError:
        return _empty_result(
            document_sha256,
            "unreadable",
            "unreadable:PdfLayoutError",
        )

    if any(row.pdf_parse_status != "ok" for row in occurrences):
        return _empty_result(
            document_sha256,
            "unreadable",
            "unreadable:inventory",
        )

    family = detect_family(layout.text)
    if family in NON_DAILY_FAMILIES:
        return _empty_result(
            document_sha256,
            "non_daily",
            f"non_daily:{family.value}",
        )

    parser = _parser_for(family)
    if parser is None:
        return _empty_result(
            document_sha256,
            "error",
            f"unsupported_family:{family.value}",
        )

    source_filename = Path(path).name
    try:
        # Each family parser also attaches the audited supply notes and
        # footnotes, so dispatching exactly once retains all text sections.
        report = parser(layout, document_sha256, source_filename)
    except Exception as exc:
        return _empty_result(
            document_sha256,
            "error",
            f"parse_error:{type(exc).__name__}:{exc}",
        )

    report.extraction["page_count"] = len(layout.pages)
    chart: ChartExtraction | None = None
    chart_error: Exception | None = None
    performance_date = report.dates.get("performance_date")
    if performance_date is None:
        chart_error = ValueError("missing performance date")
    else:
        try:
            chart = extract_chart(
                layout,
                family,
                document_sha256,
                performance_date,
            )
            report.chart = _chart_metadata(chart)
        except Exception as exc:
            chart_error = exc
            report.chart = {
                "series_available": [],
                "points_file": "chart_points_5min.jsonl.gz",
                "status": "unavailable",
                "error": str(exc),
            }

    hourly: tuple[Any, ...] = ()
    hourly_error: Exception | None = None
    if chart is not None and len(chart.points) == POINT_COUNT:
        try:
            hourly = tuple(aggregate_hourly(chart.points, report.demand_scope))
        except Exception as exc:
            hourly_error = exc

    validation = validate_report(
        report,
        chart,
        _expectation(document_sha256, len(layout.pages)),
    )
    if chart_error is not None:
        issue = f"chart_extract_error:{type(chart_error).__name__}"
        _append_issue(validation, issue, status="error")
        report.extraction["chart_error"] = str(chart_error)
    elif chart is not None and len(chart.points) != POINT_COUNT:
        _append_issue(
            validation,
            f"chart_point_count:{len(chart.points)}",
            status="error",
        )
    if hourly_error is not None:
        if document_sha256 == AUDITED_THREE_SERIES_SHA256:
            _append_issue(
                validation,
                "hourly_unavailable:source_truth_missing_island_demand",
            )
        else:
            _append_issue(
                validation,
                f"hourly_aggregate_error:{type(hourly_error).__name__}",
                status="error",
            )
        report.extraction["hourly_error"] = str(hourly_error)

    report.extraction["status"] = (
        "validated" if validation.status == "pass" else validation.status
    )
    return DocumentResult(
        document_sha256=document_sha256,
        report=report,
        chart=chart,
        hourly=hourly,
        validation=validation,
    )


def _cache_path(work_dir: Path, document_sha256: str) -> Path:
    return Path(work_dir) / document_sha256 / "result.json"


def _cache_payload(
    result: DocumentResult,
    preferred_source_filename: str,
) -> dict[str, Any]:
    payload = {
        "cache_version": CACHE_VERSION,
        "document_sha256": result.document_sha256,
        "preferred_source_filename": preferred_source_filename,
        "report": _jsonable(result.report),
        "chart": _jsonable(result.chart),
        "hourly": _jsonable(result.hourly),
        "validation": _jsonable(result.validation),
    }
    payload["integrity_sha256"] = _cache_integrity(payload)
    return payload


def _cache_integrity(payload: dict[str, Any]) -> str:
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


def _is_sha256(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _finite_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and isfinite(value)
    )


def _optional_finite_number(value: Any) -> bool:
    return value is None or _finite_number(value)


def _optional_string(value: Any) -> bool:
    return value is None or isinstance(value, str)


def _iso_date(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 10:
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _optional_iso_date(value: Any) -> bool:
    return value is None or _iso_date(value)


def _clock(value: Any, *, allow_2400: bool = False) -> bool:
    if not isinstance(value, str) or len(value) != 5 or value[2] != ":":
        return False
    try:
        hour = int(value[:2])
        minute = int(value[3:])
    except ValueError:
        return False
    if allow_2400 and (hour, minute) == (24, 0):
        return True
    return 0 <= hour <= 23 and 0 <= minute <= 59


def _optional_clock(value: Any, *, allow_2400: bool = False) -> bool:
    return value is None or _clock(value, allow_2400=allow_2400)


def _valid_raw_number(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and set(value) == RAW_NUMBER_KEYS
        and isinstance(value.get("raw"), str)
        and _optional_finite_number(value.get("value"))
        and _optional_string(value.get("unit"))
    )


def _valid_peak(peak: Any, demand_scope: str) -> bool:
    return (
        isinstance(peak, dict)
        and set(peak) == {"demand_mw", "time_local", "scope", "source"}
        and _finite_number(peak.get("demand_mw"))
        and _clock(peak.get("time_local"))
        and peak.get("scope") == demand_scope
        and isinstance(peak.get("source"), str)
        and bool(peak["source"])
    )


def _valid_additional_peak(peak: Any) -> bool:
    return (
        isinstance(peak, dict)
        and set(peak)
        == {"kind", "demand_mw", "time_local", "scope", "source"}
        and isinstance(peak.get("kind"), str)
        and bool(peak["kind"])
        and _finite_number(peak.get("demand_mw"))
        and _optional_clock(peak.get("time_local"))
        and peak.get("scope")
        in {"nlh_system", "island_interconnected"}
        and isinstance(peak.get("source"), str)
        and bool(peak["source"])
    )


def _valid_raw_number_map(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and all(isinstance(name, str) and bool(name) for name in value)
        and all(item is None or _valid_raw_number(item) for item in value.values())
    )


def _valid_forecast_row(row: Any, horizon_day: int) -> bool:
    if not isinstance(row, dict) or set(row) != FORECAST_KEYS:
        return False
    raw_fields = FORECAST_KEYS - {"forecast_date", "horizon_day"}
    return (
        _iso_date(row.get("forecast_date"))
        and _is_int(row.get("horizon_day"))
        and row.get("horizon_day") == horizon_day
        and all(
            row.get(name) is None or _valid_raw_number(row[name])
            for name in raw_fields
        )
    )


def _valid_supply_note(note: Any) -> bool:
    if not isinstance(note, dict) or set(note) != SUPPLY_NOTE_KEYS:
        return False
    return (
        _optional_string(note.get("note_id"))
        and _optional_iso_date(note.get("section_date"))
        and _optional_iso_date(note.get("event_date"))
        and _optional_clock(note.get("event_time"))
        and _optional_string(note.get("equipment"))
        and _optional_string(note.get("status"))
        and _optional_finite_number(note.get("available_mw"))
        and _optional_finite_number(note.get("rated_mw"))
        and isinstance(note.get("raw_text"), str)
        and bool(note["raw_text"])
    )


def _valid_chart_metadata(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    if set(value) == {
        "series_available",
        "points_file",
        "method",
        "confidence",
        "warnings",
    }:
        series = value["series_available"]
        warnings = value["warnings"]
        return (
            isinstance(series, list)
            and bool(series)
            and len(series) == len(set(series))
            and all(isinstance(code, str) and bool(code) for code in series)
            and value["points_file"] == "chart_points_5min.jsonl.gz"
            and isinstance(value["method"], str)
            and bool(value["method"])
            and _finite_number(value["confidence"])
            and 0 <= value["confidence"] <= 1
            and isinstance(warnings, list)
            and all(isinstance(warning, str) for warning in warnings)
        )
    if set(value) == {
        "series_available",
        "points_file",
        "status",
        "error",
    }:
        return (
            value["series_available"] == []
            and value["points_file"] == "chart_points_5min.jsonl.gz"
            and value["status"] == "unavailable"
            and isinstance(value["error"], str)
            and bool(value["error"])
        )
    return False


def _valid_extraction_metadata(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    required = {
        "status",
        "parser_version",
        "confidence",
        "page_count",
        "layout_fingerprint",
    }
    allowed = required | {"warnings", "chart_error", "hourly_error"}
    if not required <= set(value) <= allowed:
        return False
    return (
        isinstance(value["status"], str)
        and bool(value["status"])
        and isinstance(value["parser_version"], str)
        and bool(value["parser_version"])
        and _finite_number(value["confidence"])
        and 0 <= value["confidence"] <= 1
        and _is_int(value["page_count"])
        and value["page_count"] > 0
        and isinstance(value["layout_fingerprint"], str)
        and value["layout_fingerprint"].startswith("layout-v1:")
        and (
            "warnings" not in value
            or (
                isinstance(value["warnings"], list)
                and all(isinstance(item, str) for item in value["warnings"])
            )
        )
        and all(
            name not in value or isinstance(value[name], str)
            for name in ("chart_error", "hourly_error")
        )
    )


def _valid_validation(
    validation: Any,
    document_sha256: str,
) -> bool:
    if not isinstance(validation, dict) or set(validation) != VALIDATION_KEYS:
        return False
    count_fields = (
        "expected_forecast_rows",
        "extracted_forecast_rows",
        "expected_chart_series",
        "extracted_chart_series",
    )
    number_fields = (
        "printed_peak_mw",
        "reconstructed_peak_mw",
        "peak_error_mw",
    )
    return (
        validation.get("document_sha256") == document_sha256
        and validation.get("status") in VALIDATION_STATUSES
        and validation.get("table_validation")
        in {"pass", "error", "not_applicable"}
        and all(
            validation[name] is None or _is_int(validation[name])
            for name in count_fields
        )
        and all(_optional_finite_number(validation[name]) for name in number_fields)
        and _optional_clock(
            validation.get("printed_peak_time"), allow_2400=True
        )
        and _optional_clock(
            validation.get("reconstructed_peak_time"), allow_2400=True
        )
        and isinstance(validation.get("visual_review"), str)
        and bool(validation["visual_review"])
        and isinstance(validation.get("issues"), list)
        and all(isinstance(issue, str) for issue in validation["issues"])
    )


def _valid_report(
    report: Any,
    document_sha256: str,
    preferred_source_filename: str,
) -> bool:
    if not isinstance(report, dict) or set(report) != REPORT_KEYS:
        return False
    family = report.get("template_family")
    demand_scope = report.get("demand_scope")
    expected_scope = (
        "nlh_system"
        if family
        in {
            TemplateFamily.EARLY_PRE_SECTION.value,
            TemplateFamily.NLH_FIVE_DAY_SECTIONED.value,
        }
        else "island_interconnected"
    )
    revision = report.get("revision")
    dates = report.get("dates")
    forecast_rows = report.get("forecast_rows")
    supply_notes = report.get("supply_notes")
    additional_peaks = report.get("additional_peaks")
    return (
        report.get("document_sha256") == document_sha256
        and report.get("source_filename") == preferred_source_filename
        and report.get("schema_version") == "1.0"
        and family in DAILY_FAMILIES
        and demand_scope == expected_scope
        and isinstance(revision, dict)
        and set(revision)
        == {"filename_revision", "internal_revision_date", "is_latest_version"}
        and _is_int(revision.get("filename_revision"))
        and revision["filename_revision"] >= 0
        and _optional_iso_date(revision.get("internal_revision_date"))
        and isinstance(revision.get("is_latest_version"), bool)
        and isinstance(dates, dict)
        and set(dates) == {"performance_date", "filed_date", "outlook_date"}
        and all(_optional_iso_date(value) for value in dates.values())
        and (
            report.get("actual_peak") is None
            or _valid_peak(report["actual_peak"], demand_scope)
        )
        and isinstance(additional_peaks, list)
        and all(_valid_additional_peak(item) for item in additional_peaks)
        and _valid_raw_number_map(report.get("outlook"))
        and _valid_raw_number_map(report.get("peak_exports"))
        and isinstance(forecast_rows, list)
        and all(
            _valid_forecast_row(row, index)
            for index, row in enumerate(forecast_rows, 1)
        )
        and isinstance(supply_notes, list)
        and all(_valid_supply_note(note) for note in supply_notes)
        and isinstance(report.get("footnotes"), list)
        and all(isinstance(item, str) for item in report["footnotes"])
        and _valid_chart_metadata(report.get("chart"))
        and _valid_extraction_metadata(report.get("extraction"))
    )


def _expected_chart_time(minute: int) -> str:
    if minute == 1440:
        return "24:00"
    return f"{minute // 60:02d}:{minute % 60:02d}"


def _valid_chart_point(
    point: Any,
    document_sha256: str,
    performance_date: str,
    series_codes: list[str],
) -> bool:
    if not isinstance(point, dict) or set(point) != CHART_POINT_KEYS:
        return False
    minute = point.get("minute_of_day")
    values = point.get("values_mw")
    return (
        point.get("document_sha256") == document_sha256
        and point.get("performance_date") == performance_date
        and _is_int(minute)
        and 0 <= minute <= 1440
        and minute % 5 == 0
        and point.get("time_local") == _expected_chart_time(minute)
        and isinstance(values, dict)
        and set(values) == set(series_codes)
        and all(_finite_number(value) for value in values.values())
        and isinstance(point.get("method"), str)
        and bool(point["method"])
        and _finite_number(point.get("confidence"))
        and 0 <= point["confidence"] <= 1
    )


def _clock_minute(value: str) -> int | None:
    if not _clock(value, allow_2400=True):
        return None
    hour, minute = (int(part) for part in value.split(":"))
    return hour * 60 + minute


def _warning_minutes_by_method(
    warnings: list[str],
) -> dict[str, set[int]] | None:
    minutes_by_method = {
        method: set() for method in WARNING_PREFIXES_BY_METHOD
    }
    seen_ranges: set[tuple[str, int, int]] = set()
    for warning in warnings:
        match = next(
            (
                (method, prefix)
                for method, prefixes in WARNING_PREFIXES_BY_METHOD.items()
                for prefix in prefixes
                if warning.startswith(prefix)
            ),
            None,
        )
        if match is None:
            continue
        method, matching_prefix = match
        marker = f"{matching_prefix}:"
        if not warning.startswith(marker):
            return None
        time_range = warning[len(marker) :]
        if len(time_range) != 11 or time_range[5] != "-":
            return None
        start = _clock_minute(time_range[:5])
        end = _clock_minute(time_range[6:])
        if (
            start is None
            or end is None
            or start > end
            or start % 5
            or end % 5
        ):
            return None
        warning_range = (method, start, end)
        if warning_range in seen_ranges:
            return None
        seen_ranges.add(warning_range)
        minutes_by_method[method].update(range(start, end + 1, 5))
    return minutes_by_method


def _valid_chart(chart: Any, report: dict[str, Any]) -> bool:
    if not isinstance(chart, dict) or set(chart) != CHART_EXTRACTION_KEYS:
        return False
    series_codes = chart.get("series_codes")
    points = chart.get("points")
    polylines = chart.get("polylines")
    performance_date = report["dates"]["performance_date"]
    if (
        not isinstance(series_codes, list)
        or not series_codes
        or len(series_codes) != len(set(series_codes))
        or not all(isinstance(code, str) and code for code in series_codes)
        or not isinstance(points, list)
        or not points
        or len(points) > POINT_COUNT
        or not _iso_date(performance_date)
        or not isinstance(chart.get("plot_bbox"), list)
        or len(chart["plot_bbox"]) != 4
        or not all(_finite_number(value) for value in chart["plot_bbox"])
        or not isinstance(polylines, dict)
        or set(polylines) != set(series_codes)
        or not _finite_number(chart.get("confidence"))
        or not 0 <= chart["confidence"] <= 1
        or not isinstance(chart.get("warnings"), list)
        or not all(isinstance(item, str) for item in chart["warnings"])
    ):
        return False
    if not all(
        _valid_chart_point(
            point,
            report["document_sha256"],
            performance_date,
            series_codes,
        )
        for point in points
    ):
        return False
    chart_method = report["chart"]["method"]
    warning_minutes = _warning_minutes_by_method(chart["warnings"])
    if chart_method in WARNING_PREFIXES_BY_METHOD or warning_minutes is None:
        return False
    for method, warned_minutes in warning_minutes.items():
        point_minutes = {
            point["minute_of_day"]
            for point in points
            if point["method"] == method
        }
        if warned_minutes != point_minutes:
            return False
    for point in points:
        method = point["method"]
        if method in {GAP_POINT_METHOD, DST_TAIL_METHOD}:
            if point["confidence"] != 0.0:
                return False
        elif method == DST_OVERLAP_METHOD:
            if point["confidence"] != chart["confidence"]:
                return False
        elif (
            method != chart_method
            or point["confidence"] != chart["confidence"]
        ):
            return False
    minutes = [point["minute_of_day"] for point in points]
    if len(minutes) != len(set(minutes)) or minutes != sorted(minutes):
        return False
    if len(points) == POINT_COUNT and minutes != list(range(0, 1441, 5)):
        return False
    if not all(isinstance(code, str) for code in chart["series_codes"]):
        return False
    valid_polyline_lengths = {len(points)}
    if _is_dst_fall_back_date(performance_date):
        valid_polyline_lengths.add(301)
    return all(
        isinstance(polyline, list)
        and len(polyline) in valid_polyline_lengths
        and all(
            isinstance(coordinate, list)
            and len(coordinate) == 2
            and all(_finite_number(value) for value in coordinate)
            for coordinate in polyline
        )
        for polyline in polylines.values()
    )


def _valid_hourly_row(
    row: Any,
    report: dict[str, Any],
    expected_hour: int,
) -> bool:
    if not isinstance(row, dict) or set(row) != HOURLY_KEYS:
        return False
    metrics = (
        "point_on_hour_mw",
        "hourly_average_mw",
        "hourly_min_mw",
        "hourly_max_mw",
    )
    if not all(_finite_number(row.get(name)) for name in metrics):
        return False
    minimum = row["hourly_min_mw"]
    maximum = row["hourly_max_mw"]
    return (
        row.get("document_sha256") == report["document_sha256"]
        and row.get("performance_date") == report["dates"]["performance_date"]
        and row.get("demand_scope") == report["demand_scope"]
        and row.get("hour_start") == f"{expected_hour:02d}:00"
        and minimum <= row["hourly_average_mw"] <= maximum
        and minimum <= row["point_on_hour_mw"] <= maximum
        and row.get("samples_used") == 12
        and _finite_number(row.get("confidence"))
        and 0 <= row["confidence"] <= 1
    )


def _valid_hourly(
    hourly: Any,
    report: dict[str, Any],
    chart: dict[str, Any] | None,
) -> bool:
    if not isinstance(hourly, list):
        return False
    if chart is None or len(chart["points"]) != POINT_COUNT:
        return hourly == []
    demand_code = (
        "nlh_system_demand"
        if report["demand_scope"] == "nlh_system"
        else "island_demand"
    )
    expected_rows = 24 if demand_code in chart["series_codes"] else 0
    if len(hourly) != expected_rows:
        return False
    return all(
        _valid_hourly_row(row, report, hour)
        and row["confidence"]
        == min(
            point["confidence"]
            for point in chart["points"][hour * 12 : (hour + 1) * 12]
        )
        for hour, row in enumerate(hourly)
    )


def _coherent_report_validation(
    report: dict[str, Any],
    chart: dict[str, Any] | None,
    validation: dict[str, Any],
) -> bool:
    actual_peak = report["actual_peak"]
    family = report["template_family"]
    expected_forecast_rows = (
        5
        if family
        in {
            TemplateFamily.EARLY_PRE_SECTION.value,
            TemplateFamily.NLH_FIVE_DAY_SECTIONED.value,
        }
        else 7
    )
    if family in {
        TemplateFamily.EARLY_PRE_SECTION.value,
        TemplateFamily.NLH_FIVE_DAY_SECTIONED.value,
        TemplateFamily.ISLAND_SEVEN_DAY_V1.value,
    }:
        expected_chart_series = 2
    elif report["document_sha256"] == AUDITED_THREE_SERIES_SHA256:
        expected_chart_series = 3
    else:
        expected_chart_series = 4
    if (
        validation["printed_peak_mw"]
        != (actual_peak["demand_mw"] if actual_peak is not None else None)
        or validation["printed_peak_time"]
        != (actual_peak["time_local"] if actual_peak is not None else None)
        or validation["expected_forecast_rows"] != expected_forecast_rows
        or validation["extracted_forecast_rows"]
        != len(report["forecast_rows"])
        or validation["expected_chart_series"] != expected_chart_series
    ):
        return False
    extraction_status = (
        "validated"
        if validation["status"] == "pass"
        else validation["status"]
    )
    if report["extraction"]["status"] != extraction_status:
        return False
    if chart is None:
        return (
            validation["status"] == "error"
            and validation["extracted_chart_series"] is None
            and validation["reconstructed_peak_mw"] is None
            and validation["reconstructed_peak_time"] is None
            and validation["peak_error_mw"] is None
            and report["chart"].get("status") == "unavailable"
        )
    if family in {
        TemplateFamily.EARLY_PRE_SECTION.value,
        TemplateFamily.NLH_FIVE_DAY_SECTIONED.value,
    }:
        demand_code = "nlh_system_demand"
    elif family == TemplateFamily.EXPORTS_AWARE_V2.value:
        demand_code = "demand_plus_lil_ml_exports"
    else:
        demand_code = "island_demand"
    if demand_code not in chart["series_codes"]:
        return False
    reconstructed = max(
        chart["points"],
        key=lambda point: point["values_mw"][demand_code],
    )
    reconstructed_mw = reconstructed["values_mw"][demand_code]
    reconstructed_time = reconstructed["time_local"]
    peak_error_mw = (
        abs(actual_peak["demand_mw"] - reconstructed_mw)
        if actual_peak is not None
        else None
    )
    return (
        validation["extracted_chart_series"] == len(chart["series_codes"])
        and validation["reconstructed_peak_mw"] == reconstructed_mw
        and validation["reconstructed_peak_time"] == reconstructed_time
        and validation["peak_error_mw"] == peak_error_mw
        and report["chart"].get("series_available") == chart["series_codes"]
        and report["chart"].get("confidence") == chart["confidence"]
        and report["chart"].get("warnings") == chart["warnings"]
    )


def _valid_cache_payload_unchecked(
    payload: Any,
    document_sha256: str,
    preferred_source_filename: str | None,
) -> bool:
    if not isinstance(payload, dict) or set(payload) != CACHE_KEYS:
        return False
    stored_sha256 = payload.get("document_sha256")
    stored_filename = payload.get("preferred_source_filename")
    integrity = payload.get("integrity_sha256")
    try:
        expected_integrity = _cache_integrity(payload)
    except (TypeError, ValueError):
        return False
    if (
        payload.get("cache_version") != CACHE_VERSION
        or not _is_sha256(stored_sha256)
        or stored_sha256 != document_sha256
        or not isinstance(stored_filename, str)
        or not stored_filename
        or (
            preferred_source_filename is not None
            and stored_filename != preferred_source_filename
        )
        or not _is_sha256(integrity)
        or not hmac.compare_digest(integrity, expected_integrity)
        or not _valid_validation(payload.get("validation"), document_sha256)
    ):
        return False

    report = payload["report"]
    chart = payload["chart"]
    hourly = payload["hourly"]
    status = payload["validation"]["status"]
    if report is None:
        validation = payload["validation"]
        nullable_fields = (
            "expected_forecast_rows",
            "extracted_forecast_rows",
            "expected_chart_series",
            "extracted_chart_series",
            "printed_peak_mw",
            "reconstructed_peak_mw",
            "peak_error_mw",
            "printed_peak_time",
            "reconstructed_peak_time",
        )
        return (
            chart is None
            and hourly == []
            and status in NON_REPORT_STATUSES
            and validation["table_validation"] == "not_applicable"
            and validation["visual_review"] == "not_applicable"
            and all(validation[name] is None for name in nullable_fields)
        )
    if not _valid_report(report, document_sha256, stored_filename):
        return False
    if status not in {"pass", "warning", "error"}:
        return False
    if not _coherent_report_validation(report, chart, payload["validation"]):
        return False
    if chart is None:
        return _valid_hourly(hourly, report, None)
    if not _valid_chart(chart, report):
        return False
    if len(chart["points"]) != POINT_COUNT:
        return status == "error" and _valid_hourly(hourly, report, chart)
    return _valid_hourly(hourly, report, chart)


def _valid_cache_payload(
    payload: Any,
    document_sha256: str,
    preferred_source_filename: str | None,
) -> bool:
    try:
        return _valid_cache_payload_unchecked(
            payload,
            document_sha256,
            preferred_source_filename,
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def _write_cache(
    path: Path,
    result: DocumentResult,
    preferred_source_filename: str,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        payload = _cache_payload(result, preferred_source_filename)
        if not _valid_cache_payload(
            payload,
            result.document_sha256,
            preferred_source_filename,
        ):
            raise ValueError(
                f"refusing invalid cache result: {result.document_sha256}"
            )
        temporary.write_text(
            json.dumps(
                payload,
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _load_cache(
    path: Path,
    document_sha256: str,
    preferred_source_filename: str | None = None,
) -> DocumentResult | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not _valid_cache_payload(
        payload,
        document_sha256,
        preferred_source_filename,
    ):
        return None
    return DocumentResult(
        document_sha256=document_sha256,
        report=payload.get("report"),
        chart=payload.get("chart"),
        hourly=tuple(payload.get("hourly") or ()),
        validation=payload["validation"],
    )


def _ensure_cached(
    document_sha256: str,
    occurrences: list[SourceOccurrence],
    config: PipelineConfig,
) -> str:
    cache_path = _cache_path(config.work_dir, document_sha256)
    path = preferred_local_path(occurrences, config.source_dir)
    preferred_source_filename = path.name
    if (
        _load_cache(
            cache_path,
            document_sha256,
            preferred_source_filename,
        )
        is not None
    ):
        return document_sha256
    result = extract_document(path, occurrences)
    _write_cache(cache_path, result, preferred_source_filename)
    return document_sha256


def _chart_points(result: DocumentResult) -> tuple[Any, ...]:
    chart = result.chart
    return tuple(_field(chart, "points", ()) or ())


def _validation_status(validation: Any) -> str:
    return str(_field(validation, "status", "error"))


def _render_qa(
    config: PipelineConfig,
    document_sha256s: list[str],
    groups: dict[str, list[SourceOccurrence]],
) -> None:
    qa_root = config.output_dir.parent
    manifest = []
    for document_sha256 in document_sha256s:
        result = _load_cache(
            _cache_path(config.work_dir, document_sha256), document_sha256
        )
        if result is None or result.report is None or result.chart is None:
            continue
        source = preferred_local_path(groups[document_sha256], config.source_dir)
        overlay = qa_root / document_sha256 / "overlay.png"
        render_overlay(source, result.report, result.chart, overlay)
        manifest.append(
            {
                "source_file": source.name,
                "document_sha256": document_sha256,
                "family": _field(result.report, "template_family", ""),
                "original_png": str(overlay.with_name("original.png")),
                "overlay_png": str(overlay),
            }
        )
    write_review_log(manifest, qa_root / "review.csv")


def run_pipeline(config: PipelineConfig) -> PipelineSummary:
    config = PipelineConfig(
        source_dir=Path(config.source_dir),
        inventory_csv=Path(config.inventory_csv),
        output_dir=Path(config.output_dir),
        work_dir=Path(config.work_dir),
        selected_filenames=(
            set(config.selected_filenames)
            if config.selected_filenames is not None
            else None
        ),
        workers=config.workers,
        generate_qa=config.generate_qa,
    )
    if config.workers < 1:
        raise ValueError("workers must be at least one")

    all_occurrences = load_occurrences(config.source_dir, config.inventory_csv)
    if config.selected_filenames is None:
        occurrences = all_occurrences
    else:
        known = {row.local_filename for row in all_occurrences}
        missing = sorted(config.selected_filenames - known)
        if missing:
            raise ValueError(f"selected source files not found: {missing}")
        occurrences = [
            row
            for row in all_occurrences
            if row.local_filename in config.selected_filenames
        ]
    occurrences = sorted(
        occurrences,
        key=lambda row: (row.source_occurrence_id, row.document_sha256),
    )
    groups = group_occurrences_by_document(occurrences)
    document_sha256s = sorted(groups)

    with ThreadPoolExecutor(max_workers=config.workers) as executor:
        futures = {
            executor.submit(
                _ensure_cached,
                document_sha256,
                groups[document_sha256],
                config,
            ): document_sha256
            for document_sha256 in document_sha256s
        }
        for future in as_completed(futures):
            completed_sha256 = future.result()
            if completed_sha256 != futures[future]:
                raise RuntimeError("worker returned a mismatched SHA-256")

    reports: list[dict[str, Any]] = []
    validations: list[dict[str, Any]] = []
    chart_success_count = 0
    for document_sha256 in document_sha256s:
        result = _load_cache(
            _cache_path(config.work_dir, document_sha256), document_sha256
        )
        if result is None:
            raise RuntimeError(f"completed cache is unreadable: {document_sha256}")
        if result.report is not None:
            reports.append(_jsonable(result.report))
        validations.append(_jsonable(result.validation))
        if len(_chart_points(result)) == POINT_COUNT:
            chart_success_count += 1

    mark_latest_versions(reports)
    write_jsonl(
        config.output_dir / "source_occurrences.jsonl",
        (_jsonable(row) for row in occurrences),
    )
    write_jsonl(config.output_dir / "reports.jsonl", reports)

    def chart_rows():
        for document_sha256 in document_sha256s:
            result = _load_cache(
                _cache_path(config.work_dir, document_sha256), document_sha256
            )
            if result is None:
                raise RuntimeError(
                    f"completed cache is unreadable: {document_sha256}"
                )
            yield from (_jsonable(row) for row in _chart_points(result))

    def hourly_rows():
        for document_sha256 in document_sha256s:
            result = _load_cache(
                _cache_path(config.work_dir, document_sha256), document_sha256
            )
            if result is None:
                raise RuntimeError(
                    f"completed cache is unreadable: {document_sha256}"
                )
            yield from (_jsonable(row) for row in result.hourly)

    write_jsonl(
        config.output_dir / "chart_points_5min.jsonl.gz", chart_rows()
    )
    write_jsonl(config.output_dir / "hourly_demand.jsonl", hourly_rows())
    write_jsonl(
        config.output_dir / "extraction_validation.jsonl", validations
    )

    if config.generate_qa:
        _render_qa(config, document_sha256s, groups)

    return PipelineSummary(
        occurrence_count=len(occurrences),
        document_count=len(document_sha256s),
        report_count=len(reports),
        chart_success_count=chart_success_count,
        validation_error_count=sum(
            _validation_status(row) in {"error", "unreadable"}
            for row in validations
        ),
    )
