from __future__ import annotations

import re
from typing import Any

from .models import TemplateFamily, ValidationRecord
from .visual_qa import layout_fingerprint


MAX_PEAK_ERROR_MW = 15
MAX_PEAK_TIME_ERROR_MINUTES = 10

ISSUE_ORDER = (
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
)
REQUIRED_ISSUES = set(ISSUE_ORDER)

TABLE_ISSUES = {
    "missing_performance_date",
    "missing_outlook_date",
    "missing_printed_peak",
    "missing_available_supply",
    "forecast_row_count",
}
ERROR_ISSUES = TABLE_ISSUES | {
    "chart_series_count",
    "peak_mw_error",
    "peak_time_error",
}

DEFAULT_COUNTS = {
    TemplateFamily.EARLY_PRE_SECTION: (5, 2),
    TemplateFamily.NLH_FIVE_DAY_SECTIONED: (5, 2),
    TemplateFamily.ISLAND_SEVEN_DAY_V1: (7, 2),
    TemplateFamily.EXPORTS_AWARE_V2: (7, 4),
    TemplateFamily.MODERN_EXPORTS_V3: (7, 4),
}

DEMAND_SERIES = {
    TemplateFamily.EARLY_PRE_SECTION: "nlh_system_demand",
    TemplateFamily.NLH_FIVE_DAY_SECTIONED: "nlh_system_demand",
    TemplateFamily.ISLAND_SEVEN_DAY_V1: "island_demand",
    TemplateFamily.EXPORTS_AWARE_V2: "demand_plus_lil_ml_exports",
    TemplateFamily.MODERN_EXPORTS_V3: "island_demand",
}

FILENAME_DATE_RE = re.compile(
    r"(?<!\d)(?P<year>20\d{2})[- _](?P<month>\d{2})[- _](?P<day>\d{2})(?!\d)"
)


def _field(record: Any, name: str, default: Any = None) -> Any:
    if isinstance(record, dict):
        return record.get(name, default)
    return getattr(record, name, default)


def _enum_family(value: Any) -> TemplateFamily | None:
    if isinstance(value, TemplateFamily):
        return value
    try:
        return TemplateFamily(value)
    except (TypeError, ValueError):
        return None


def _raw_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, dict) and "value" in value:
        return value["value"]
    return getattr(value, "value", value)


def _minute_of_day(time_local: str) -> int:
    match = re.fullmatch(r"(?P<hour>\d{1,2}):?(?P<minute>\d{2})", time_local)
    if match is None:
        raise ValueError(f"invalid local time: {time_local}")
    hours = int(match.group("hour"))
    minutes = int(match.group("minute"))
    if hours > 24 or minutes > 59 or (hours == 24 and minutes != 0):
        raise ValueError(f"invalid local time: {time_local}")
    return hours * 60 + minutes


def validate_peak(
    printed_mw: float,
    printed_time: str,
    reconstructed_mw: float,
    reconstructed_time: str,
) -> list[str]:
    issues = []
    if abs(printed_mw - reconstructed_mw) > MAX_PEAK_ERROR_MW:
        issues.append("peak_mw_error")
    if (
        abs(
            _minute_of_day(printed_time)
            - _minute_of_day(reconstructed_time)
        )
        > MAX_PEAK_TIME_ERROR_MINUTES
    ):
        issues.append("peak_time_error")
    return issues


def _expected_count(
    expectation: Any, name: str, default: int | None
) -> int | None:
    sentinel = object()
    expected = _field(expectation, name, sentinel)
    return default if expected is sentinel else expected


def _peak_from_chart(
    chart: Any, demand_code: str | None
) -> tuple[float | None, str | None]:
    if chart is None or demand_code is None:
        return None, None
    candidates = []
    for point in _field(chart, "points", ()) or ():
        values = _field(point, "values_mw", {}) or {}
        value = values.get(demand_code)
        if value is not None:
            candidates.append((float(value), _field(point, "time_local")))
    if not candidates:
        return None, None
    return max(candidates, key=lambda item: item[0])


def _filename_date(source_filename: str) -> str | None:
    matches = list(FILENAME_DATE_RE.finditer(source_filename))
    if not matches:
        return None
    match = matches[-1]
    return "-".join(
        (match.group("year"), match.group("month"), match.group("day"))
    )


def _known_fingerprints(expectation: Any) -> set[str]:
    for name in (
        "known_layout_fingerprints",
        "expected_layout_fingerprints",
        "expected_layout_fingerprint",
        "layout_fingerprint",
    ):
        value = _field(expectation, name)
        if value is None:
            continue
        if isinstance(value, str):
            return {value}
        return {str(item) for item in value}
    return set()


def validate_report(
    report: Any, chart: Any, expectation: Any
) -> ValidationRecord:
    family = _enum_family(_field(report, "template_family"))
    default_forecast_rows, default_chart_series = DEFAULT_COUNTS.get(
        family, (None, None)
    )
    expected_forecast_rows = _expected_count(
        expectation, "expected_forecast_rows", default_forecast_rows
    )
    expected_chart_series = _expected_count(
        expectation, "expected_chart_series", default_chart_series
    )

    forecast_rows = _field(report, "forecast_rows")
    extracted_forecast_rows = (
        len(forecast_rows) if forecast_rows is not None else None
    )
    series_codes = (
        _field(chart, "series_codes") if chart is not None else None
    )
    extracted_chart_series = (
        len(series_codes) if series_codes is not None else None
    )

    issues: set[str] = set()
    dates = _field(report, "dates", {}) or {}
    if not dates.get("performance_date"):
        issues.add("missing_performance_date")
    if not dates.get("outlook_date"):
        issues.add("missing_outlook_date")

    actual_peak = _field(report, "actual_peak")
    printed_peak_mw = _field(actual_peak, "demand_mw")
    printed_peak_time = _field(actual_peak, "time_local")
    if printed_peak_mw is None or not printed_peak_time:
        issues.add("missing_printed_peak")

    outlook = _field(report, "outlook", {}) or {}
    if _raw_value(outlook.get("available_supply_mw")) is None:
        issues.add("missing_available_supply")
    if (
        expected_forecast_rows is not None
        and extracted_forecast_rows != expected_forecast_rows
    ):
        issues.add("forecast_row_count")
    if (
        expected_chart_series is not None
        and extracted_chart_series != expected_chart_series
    ):
        issues.add("chart_series_count")

    reconstructed_peak_mw, reconstructed_peak_time = _peak_from_chart(
        chart, DEMAND_SERIES.get(family)
    )
    if (
        printed_peak_mw is not None
        and printed_peak_time
        and reconstructed_peak_mw is not None
        and reconstructed_peak_time
    ):
        issues.update(
            validate_peak(
                printed_peak_mw,
                printed_peak_time,
                reconstructed_peak_mw,
                reconstructed_peak_time,
            )
        )

    chart_warnings = tuple(_field(chart, "warnings", ()) or ())
    ambiguous_peak_time = any(
        str(warning).endswith("peak_time_ambiguous")
        for warning in chart_warnings
    )
    if ambiguous_peak_time:
        issues.discard("peak_time_error")

    filename_date = _filename_date(_field(report, "source_filename", ""))
    extraction = _field(report, "extraction", {}) or {}
    extraction_warnings = tuple(extraction.get("warnings", ()) or ())
    revision = _field(report, "revision", {}) or {}
    body_dates = {
        value
        for value in (*dates.values(), revision.get("internal_revision_date"))
        if value is not None
    }
    filename_conflict = (
        filename_date not in body_dates
        if filename_date is not None
        else "source_filename_date_mismatch" in extraction_warnings
    )
    if filename_conflict:
        issues.add("filename_internal_date_conflict")

    page_count = _field(expectation, "expected_pages")
    if page_count is None:
        page_count = extraction.get("page_count", 1)
    fingerprint = layout_fingerprint(report, page_count)
    known_fingerprints = _known_fingerprints(expectation)
    if known_fingerprints and fingerprint not in known_fingerprints:
        issues.add("unknown_layout_fingerprint")

    ordered_issues = [name for name in ISSUE_ORDER if name in issues]
    table_validation = (
        "error" if any(name in TABLE_ISSUES for name in issues) else "pass"
    )
    low_chart_confidence = (
        chart is not None
        and _field(chart, "confidence") is not None
        and float(_field(chart, "confidence")) < 0.7
    )
    if any(name in ERROR_ISSUES for name in issues):
        status = "error"
    elif issues or chart_warnings or low_chart_confidence:
        status = "warning"
    else:
        status = "pass"

    peak_error_mw = (
        abs(float(printed_peak_mw) - reconstructed_peak_mw)
        if printed_peak_mw is not None and reconstructed_peak_mw is not None
        else None
    )
    return ValidationRecord(
        document_sha256=_field(report, "document_sha256"),
        status=status,
        table_validation=table_validation,
        expected_forecast_rows=expected_forecast_rows,
        extracted_forecast_rows=extracted_forecast_rows,
        expected_chart_series=expected_chart_series,
        extracted_chart_series=extracted_chart_series,
        printed_peak_mw=printed_peak_mw,
        reconstructed_peak_mw=reconstructed_peak_mw,
        peak_error_mw=peak_error_mw,
        printed_peak_time=printed_peak_time,
        reconstructed_peak_time=reconstructed_peak_time,
        visual_review="pending",
        issues=ordered_issues,
    )
