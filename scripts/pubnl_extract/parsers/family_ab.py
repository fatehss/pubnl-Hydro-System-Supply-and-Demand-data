from __future__ import annotations

import re
from datetime import datetime

from ..families import detect_family
from ..models import (
    DemandScope,
    ForecastRow,
    PeakValue,
    RawNumber,
    ReportRecord,
    TemplateFamily,
)
from ..notes import extract_footnotes, extract_supply_notes
from ..pdf_layout import PdfLayout
from ..scalars import normalize_text, parse_common_scalars, parse_raw_number, parse_revision
from .common import SpatialRow, assign_words_to_columns, find_row, region_between, spatial_rows


AB_FORECAST_COLUMNS = {
    "date": 0.53,
    "morning_temp_c": 0.74,
    "evening_temp_c": 0.80,
    "morning_demand_mw": 0.88,
    "evening_demand_mw": 0.95,
}

AB_FAMILIES = {
    TemplateFamily.EARLY_PRE_SECTION,
    TemplateFamily.NLH_FIVE_DAY_SECTIONED,
}
WEEKDAYS = {
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
}
RAW_NUMBER_PATTERN = r"(?:[\d,]+(?:\.\d+)?|N/A|-)"
SECTION_NUMBER_PATTERN = (
    r"(?:[1-9]\s+,\d{3}|[1-9]\s+\d{2}|"
    r"\d{1,4}(?:\.\d+)?|[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?)"
)
SECTION_PEAK_MIN_MW = 300
SECTION_PEAK_MAX_MW = 3000
SPLIT_NUMBER_GAP = 0.004
OVERPRINTED_TRAILING_DASH_RE = re.compile(
    r"^(?P<number>[\d,]+(?:\.\d+)?)\s+-$"
)


def _layout_rows(layout: PdfLayout) -> list[SpatialRow]:
    return [row for page in layout.pages for row in spatial_rows(page)]


def _raw_mw_after_label(rows: list[SpatialRow], label: str) -> RawNumber:
    label_parts = [part.casefold() for part in label.split()]
    row = next(
        row
        for row in rows
        if normalize_text(label).casefold() in normalize_text(row.text).casefold()
    )
    words = sorted(row.words, key=lambda item: item.x0)
    normalized_words = [
        normalize_text(word.text).casefold().rstrip(":") for word in words
    ]
    label_start = next(
        start
        for start in range(len(words) - len(label_parts) + 1)
        if normalized_words[start : start + len(label_parts) - 1]
        == label_parts[:-1]
        and normalized_words[start + len(label_parts) - 1].startswith(
            label_parts[-1]
        )
    )
    label_end = label_start + len(label_parts)
    final_label_word = words[label_end - 1]
    embedded_number = final_label_word.text[len(label_parts[-1]) :].lstrip(":")
    for mw_index in range(label_end, len(words)):
        if normalized_words[mw_index].rstrip(".,)") != "mw" or mw_index == label_end:
            continue
        number_index = mw_index - 1
        if re.fullmatch(RAW_NUMBER_PATTERN, words[number_index].text, re.I) is None:
            continue
        number_words = [words[number_index].text]
        while number_index - 1 >= label_end:
            previous = words[number_index - 1]
            if re.fullmatch(RAW_NUMBER_PATTERN, previous.text, re.I) is None:
                break
            if words[number_index].nx0 - previous.nx1 > SPLIT_NUMBER_GAP:
                break
            number_words.insert(0, previous.text)
            number_index -= 1
        if (
            re.fullmatch(RAW_NUMBER_PATTERN, embedded_number, re.I)
            and words[number_index].nx0 - final_label_word.nx1 <= SPLIT_NUMBER_GAP
        ):
            number_words.insert(0, embedded_number)
        return parse_raw_number(" ".join(number_words), "MW")
    raise ValueError(f"MW value not found after label: {label}")


def _forecast_column_centers(
    rows: list[SpatialRow], forecast_heading: int
) -> dict[str, float]:
    centers = dict(AB_FORECAST_COLUMNS)
    column_names = (
        "morning_temp_c",
        "evening_temp_c",
        "morning_demand_mw",
        "evening_demand_mw",
    )
    for row in rows[forecast_heading + 1 : forecast_heading + 4]:
        header_words = [
            word
            for word in sorted(row.words, key=lambda item: item.x0)
            if word.text.lower() in {"morning", "evening"}
        ]
        if len(header_words) >= len(column_names):
            for name, word in zip(column_names, header_words[:4]):
                centers[name] = (word.nx0 + word.nx1) / 2
            break
    return centers


def _forecast_date(raw: str) -> str:
    try:
        return datetime.strptime(raw, "%A, %B %d, %Y").date().isoformat()
    except ValueError as exc:
        raise ValueError(f"invalid A/B forecast date: {raw}") from exc


def _forecast_rows(rows: list[SpatialRow]) -> list[ForecastRow]:
    forecast_heading = find_row(rows, "Five-Day Forecast")
    centers = _forecast_column_centers(rows, forecast_heading)
    boundaries = []
    for label in ("Supply Notes", "Notes:"):
        try:
            boundary = find_row(rows[forecast_heading + 1 :], label)
        except StopIteration:
            continue
        boundaries.append(boundary + forecast_heading + 1)
    if not boundaries:
        raise ValueError("A/B forecast table boundary not found")
    table_rows = rows[forecast_heading + 1 : min(boundaries)]
    parsed: list[ForecastRow] = []
    numeric_fields = (
        ("morning_temp_c", "C"),
        ("evening_temp_c", "C"),
        ("morning_demand_mw", "MW"),
        ("evening_demand_mw", "MW"),
    )

    for row in table_rows:
        ordered_words = sorted(row.words, key=lambda item: item.x0)
        date_start = next(
            (
                index
                for index, word in enumerate(ordered_words)
                if word.text.rstrip(",").lower() in WEEKDAYS
            ),
            None,
        )
        if date_start is None:
            continue
        table_row = SpatialRow(row.top, tuple(ordered_words[date_start:]))
        assigned = assign_words_to_columns(table_row, centers)
        blank_values = all(not assigned[name] for name, _ in numeric_fields)
        if not blank_values and any(
            not assigned[name] for name, _ in numeric_fields
        ):
            raise ValueError(f"incomplete A/B forecast row: {row.text}")
        values = (
            {name: None for name, _ in numeric_fields}
            if blank_values
            else {
                name: _forecast_number(assigned[name], unit)
                for name, unit in numeric_fields
            }
        )
        parsed.append(
            ForecastRow(
                forecast_date=_forecast_date(assigned["date"]),
                horizon_day=len(parsed) + 1,
                morning_temp_c=values["morning_temp_c"],
                evening_temp_c=values["evening_temp_c"],
                morning_demand_mw=values["morning_demand_mw"],
                evening_demand_mw=values["evening_demand_mw"],
                daily_forecast_mw=None,
                adjusted_mw=None,
            )
        )
        if len(parsed) == 5:
            break

    if len(parsed) != 5:
        raise ValueError(f"expected five A/B forecast rows, found {len(parsed)}")
    return parsed


def _forecast_number(raw: str, unit: str) -> RawNumber:
    token = raw.strip()
    overprint = OVERPRINTED_TRAILING_DASH_RE.fullmatch(token)
    if unit == "MW" and overprint is not None:
        parsed = parse_raw_number(overprint.group("number"), unit)
        return RawNumber(raw=token, value=parsed.value, unit=unit)
    return parse_raw_number(token, unit)


def _has_overprinted_forecast_dash(rows: list[ForecastRow]) -> bool:
    return any(
        number is not None
        and OVERPRINTED_TRAILING_DASH_RE.fullmatch(number.raw) is not None
        for row in rows
        for number in (row.morning_demand_mw, row.evening_demand_mw)
    )


def _has_blank_forecast_values(rows: list[ForecastRow]) -> bool:
    return any(
        row.morning_temp_c is None
        and row.evening_temp_c is None
        and row.morning_demand_mw is None
        and row.evening_demand_mw is None
        for row in rows
    )


def _number(raw: str) -> float:
    value = parse_raw_number(raw, "MW").value
    if value is None:
        raise ValueError("peak demand cannot be null")
    return value


def _section_peak_number(raw: str) -> float:
    value = _number(raw)
    if not SECTION_PEAK_MIN_MW <= value <= SECTION_PEAK_MAX_MW:
        raise ValueError(f"implausible Section 3 peak demand: {raw}")
    return value


def _normalize_time(raw: str) -> str:
    compact = raw.replace(":", "").zfill(4)
    hours = int(compact[:-2])
    minutes = int(compact[-2:])
    if hours > 23 or minutes > 59:
        raise ValueError(f"invalid peak time: {raw}")
    return f"{hours:02d}:{minutes:02d}"


def _island_peak(
    kind: str, demand_mw: float, time_local: str | None
) -> dict[str, object]:
    return {
        "kind": kind,
        "demand_mw": demand_mw,
        "time_local": time_local,
        "scope": DemandScope.ISLAND_INTERCONNECTED.value,
        "source": "printed",
    }


def _family_a_additional_peaks(rows: list[SpatialRow]) -> list[dict[str, object]]:
    row = next(row for row in rows if "island peak demand forecast" in row.text.lower())
    match = re.search(
        rf"Island Peak Demand Forecast:\s*(?P<forecast>{RAW_NUMBER_PATTERN})\s+MW"
        rf".*?Previous Day's Island Peak Demand:\s*(?P<actual>{RAW_NUMBER_PATTERN})\s+MW"
        r"\s*@\s*(?P<time>\d{1,2}:?\d{2})",
        row.text,
        re.I,
    )
    if match is None:
        raise ValueError("Family A Island peak box not found")
    return [
        _island_peak(
            "actual_island",
            _number(match.group("actual")),
            _normalize_time(match.group("time")),
        ),
        _island_peak("forecast_island", _number(match.group("forecast")), None),
    ]


def _section_peak_row(
    rows: list[SpatialRow], label: str, actual: bool
) -> tuple[float | None, str | None]:
    row = next(row for row in rows if label.lower() in row.text.lower())
    suffix = row.text[row.text.lower().index(label.lower()) + len(label) :]
    if actual:
        match = re.search(
            rf"^\s*(?:\d+\s+)?(?P<time>\d{{1,2}}:?\d{{2}})\s+"
            rf"(?P<demand>{SECTION_NUMBER_PATTERN})\s+MW\b",
            suffix,
            re.I,
        )
    else:
        match = re.search(
            rf"^\s*(?P<demand>{SECTION_NUMBER_PATTERN})\s+MW\b",
            suffix,
            re.I,
        )
    if match is None:
        if not actual and re.fullmatch(r"\s*(?:-\s+)?MW\s*", suffix, re.I):
            return None, None
        raise ValueError(f"Section 3 peak row not found: {label}")
    time_local = _normalize_time(match.group("time")) if actual else None
    return _section_peak_number(match.group("demand")), time_local


def _family_b_section_peaks(
    rows: list[SpatialRow], actual_peak: PeakValue, peak_forecast: RawNumber
) -> tuple[list[dict[str, object]], list[str]]:
    section_rows = region_between(rows, "Section 3", "Notes:")
    actual_nlh = _section_peak_row(
        section_rows,
        "Actual NLH System Island Interconnected Peak Demand",
        actual=True,
    )
    forecast_nlh = _section_peak_row(
        section_rows,
        "Forecast NLH System Island Interconnected Peak Demand",
        actual=False,
    )
    actual_island = _section_peak_row(
        section_rows, "Actual Total Island Peak Demand", actual=True
    )
    forecast_island = _section_peak_row(
        section_rows, "Forecast Total Island Peak Demand", actual=False
    )

    if actual_nlh[0] is None or actual_nlh[1] is None:
        raise ValueError("Section 3 NLH actual peak cannot be blank")
    if actual_island[0] is None or actual_island[1] is None:
        raise ValueError("Section 3 actual Total Island peak cannot be blank")

    warnings: list[str] = []
    peaks = [
        _island_peak("actual_island", actual_island[0], actual_island[1]),
    ]
    if forecast_island[0] is None:
        warnings.append("source_blank_forecast_total_island_peak")
    else:
        peaks.append(_island_peak("forecast_island", forecast_island[0], None))

    if forecast_nlh[0] is None:
        warnings.append("source_null_forecast_nlh_section_3")

    if actual_nlh != (actual_peak.demand_mw, actual_peak.time_local):
        warnings.append("section_3_nlh_actual_peak_disagrees_with_chart")
        peaks.append(
            {
                **_island_peak(
                    "actual_nlh_section_3", actual_nlh[0], actual_nlh[1]
                ),
                "scope": DemandScope.NLH_SYSTEM.value,
                "source": "printed_section_3",
            }
        )
    if forecast_nlh[0] != peak_forecast.value:
        warnings.append("section_3_nlh_forecast_peak_disagrees_with_outlook")
        if forecast_nlh[0] is not None:
            peaks.append(
                {
                    **_island_peak(
                        "forecast_nlh_section_3", forecast_nlh[0], None
                    ),
                    "scope": DemandScope.NLH_SYSTEM.value,
                    "source": "printed_section_3",
                }
            )
    return peaks, warnings


def parse_family_ab(
    layout: PdfLayout, document_sha256: str, source_filename: str
) -> ReportRecord:
    family = detect_family(layout.text)
    if family not in AB_FAMILIES:
        raise ValueError(f"expected Family A/B layout, found {family.value}")

    common = parse_common_scalars(layout, family)
    rows = _layout_rows(layout)
    available_supply = _raw_mw_after_label(rows, "Available NLH System Supply")
    peak_forecast = _raw_mw_after_label(rows, "NLH System Peak Demand Forecast")
    forecast_rows = _forecast_rows(rows)
    outlook = {
        "available_supply_mw": available_supply,
        "generation_mw": None,
        "purchases_mw": None,
        "other_generation_mw": None,
        "net_imports_mw": None,
        "peak_forecast_mw": peak_forecast,
    }
    if family == TemplateFamily.EARLY_PRE_SECTION:
        additional_peaks = _family_a_additional_peaks(rows)
        warnings = []
    else:
        additional_peaks, warnings = _family_b_section_peaks(
            rows, common["actual_peak"], peak_forecast
        )
    if _has_overprinted_forecast_dash(forecast_rows):
        warnings.append("source_overprinted_trailing_dash_forecast_cell")
    if _has_blank_forecast_values(forecast_rows):
        warnings.append("source_blank_five_day_forecast_values")

    return ReportRecord(
        schema_version="1.0",
        document_sha256=document_sha256,
        source_filename=source_filename,
        template_family=family,
        demand_scope=common["demand_scope"],
        revision={
            "filename_revision": parse_revision(source_filename),
            "internal_revision_date": common["internal_revision_date"],
            "is_latest_version": False,
        },
        dates=common["dates"],
        actual_peak=common["actual_peak"],
        additional_peaks=additional_peaks,
        outlook=outlook,
        peak_exports={"exports_at_peak_mw": None, "lil_net_imports_mwh": None},
        forecast_rows=forecast_rows,
        supply_notes=extract_supply_notes(layout, family),
        footnotes=extract_footnotes(layout),
        chart={"series_available": ["nlh_system_supply", "nlh_system_demand"]},
        extraction={
            "status": "parsed_text",
            "parser_version": "1.0",
            "confidence": 1.0,
            "warnings": warnings,
        },
    )
