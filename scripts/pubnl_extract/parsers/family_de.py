from __future__ import annotations

import re
from datetime import datetime

from ..families import detect_family
from ..models import DemandScope, ForecastRow, RawNumber, ReportRecord, TemplateFamily
from ..notes import extract_footnotes, extract_supply_notes
from ..pdf_layout import PdfLayout
from ..scalars import normalize_text, parse_common_scalars, parse_raw_number, parse_revision
from .common import SpatialRow, assign_words_to_columns, find_row, region_between, spatial_rows


DE_FAMILIES = {
    TemplateFamily.EXPORTS_AWARE_V2,
    TemplateFamily.MODERN_EXPORTS_V3,
}

DE_OUTLOOK_LABELS = {
    "available_supply_mw": (
        "Available Island System Supply",
        "Island System Supply",
    ),
    "generation_mw": (
        "NLH Island Generation",
        "NLH Generation",
    ),
    "purchases_mw": (
        "NLH Island Power Purchases",
        "NLH Power Purchases",
    ),
    "other_generation_mw": (
        "Other Island Generation",
        "NP and CBPP Owned Generation",
    ),
    "net_imports_mw": (
        "ML/LIL Imports",
        "Maritime Link/LIL Imports",
        "LIL/ML Net Imports to Island",
        "LIL Net Imports to Island",
        "Maritime Link Imports",
    ),
    "peak_forecast_mw": ("7-Day Island Peak Demand Forecast",),
}

D_FORECAST_COLUMNS = {
    "date": 0.63,
    "morning_temp_c": 0.80,
    "evening_temp_c": 0.84,
    "daily_forecast_mw": 0.91,
    "adjusted_mw": 0.97,
}

E_FORECAST_COLUMNS = {
    "date": 0.67,
    "daily_forecast_mw": 0.90,
    "adjusted_mw": 0.97,
}

D_CHART_SERIES = [
    "supply_less_lil_ml_imports",
    "island_supply",
    "demand_plus_lil_ml_exports",
    "island_demand",
]

E_CHART_SERIES = [
    "island_supply",
    "island_demand",
    "supply_plus_lil_for_ml_exports",
    "demand_plus_ml_exports",
]

WEEKDAYS = {
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
}
RAW_NUMBER_PATTERN = r"(?:-?[\d,]+(?:\.\d+)?|N/A|-)"
SECTION_NUMBER_PATTERN = (
    r"(?:[1-9]\s+,\d{3}|[1-9]\s+\d{2}|"
    r"\d{1,4}(?:\.\d+)?|[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?)"
)
SECTION_PEAK_MIN_MW = 300
SECTION_PEAK_MAX_MW = 3000
NUMBER_FRAGMENT_RE = re.compile(r"(?:\(?|[\d,]+\)?|N/A|-)", re.I)
SPLIT_NUMBER_GAP = 0.006
SOURCE_FILENAME_DATE_RE = re.compile(r"__(20\d{2}-\d{2}-\d{2})(?:\D|$)")


def _layout_rows(layout: PdfLayout) -> list[SpatialRow]:
    return [row for page in layout.pages for row in spatial_rows(page)]


def _label_start(row: SpatialRow, label: str) -> int | None:
    label_parts = [
        normalize_text(part).casefold().rstrip(":") for part in label.split()
    ]
    words = sorted(row.words, key=lambda item: item.x0)
    normalized_words = [
        normalize_text(word.text).casefold().rstrip(":") for word in words
    ]
    return next(
        (
            start
            for start in range(len(words) - len(label_parts) + 1)
            if normalized_words[start : start + len(label_parts) - 1]
            == label_parts[:-1]
            and normalized_words[start + len(label_parts) - 1].startswith(
                label_parts[-1]
            )
        ),
        None,
    )


def _has_label(rows: list[SpatialRow], label: str) -> bool:
    return any(_label_start(row, label) is not None for row in rows)


def _parse_number(raw: str, unit: str) -> RawNumber:
    token = normalize_text(raw).strip()
    accounting = re.fullmatch(r"\(\s*([\d,\s]+)\s*\)", token)
    if accounting is not None:
        value = float(re.sub(r"[\s,]", "", accounting.group(1)))
        return RawNumber(raw=token, value=-value, unit=unit)
    return parse_raw_number(token, unit)


def _only_footnote_between_label_and_value(words) -> bool:
    tokens = [normalize_text(word.text) for word in words]
    if not tokens:
        return True
    footnote = re.fullmatch(r"\d+(?:,\d+)*", tokens[0]) is not None
    return footnote and (
        len(tokens) == 1 or (len(tokens) == 2 and tokens[1] == ":")
    )


def _raw_after_label(
    rows: list[SpatialRow], label: str, unit: str
) -> RawNumber:
    normalized_unit = unit.casefold()
    label_length = len(label.split())
    for row in rows:
        label_start = _label_start(row, label)
        if label_start is None:
            continue
        words = sorted(row.words, key=lambda item: item.x0)
        label_end = label_start + label_length
        unit_index = next(
            (
                index
                for index in range(label_end, len(words))
                if normalize_text(words[index].text)
                .casefold()
                .rstrip(".,)")
                == normalized_unit
            ),
            None,
        )
        if unit_index is None or unit_index == label_end:
            continue

        number_index = unit_index - 1
        if NUMBER_FRAGMENT_RE.fullmatch(
            normalize_text(words[number_index].text)
        ) is None:
            continue
        number_words = [normalize_text(words[number_index].text)]
        while number_index - 1 >= label_end:
            previous = words[number_index - 1]
            if NUMBER_FRAGMENT_RE.fullmatch(normalize_text(previous.text)) is None:
                break
            if words[number_index].nx0 - previous.nx1 > SPLIT_NUMBER_GAP:
                break
            number_words.insert(0, normalize_text(previous.text))
            number_index -= 1
        intervening = words[label_end:number_index]
        if not _only_footnote_between_label_and_value(intervening):
            continue
        return _parse_number(" ".join(number_words), unit)
    raise ValueError(f"{unit} value not found after label: {label}")


def _raw_after_labels(
    rows: list[SpatialRow], labels: tuple[str, ...], unit: str = "MW"
) -> RawNumber:
    for label in labels:
        if _has_label(rows, label):
            return _raw_after_label(rows, label, unit)
    raise ValueError(
        f"{unit} value not found after labels: {', '.join(labels)}"
    )


def _word_center(word) -> float:
    return (word.nx0 + word.nx1) / 2


def _forecast_column_centers(
    rows: list[SpatialRow], forecast_heading: int, family: TemplateFamily
) -> tuple[dict[str, float], bool]:
    headers = {}
    for row in rows[forecast_heading + 1 : forecast_heading + 5]:
        for word in sorted(row.words, key=lambda item: item.x0):
            token = normalize_text(word.text).casefold()
            if token.startswith("morning"):
                headers["morning_temp_c"] = word
            elif token.startswith("evening"):
                headers["evening_temp_c"] = word
            elif token.startswith("forecast"):
                headers["daily_forecast_mw"] = word
            elif token.startswith("adjusted"):
                headers["adjusted_mw"] = word

    mandatory = {"daily_forecast_mw", "adjusted_mw"}
    if mandatory.issubset(headers):
        centers = {
            name: _word_center(headers[name])
            for name in ("daily_forecast_mw", "adjusted_mw")
        }
        if (
            family == TemplateFamily.EXPORTS_AWARE_V2
            and "morning_temp_c" in headers
            and "evening_temp_c" in headers
        ):
            centers.update(
                {
                    "morning_temp_c": _word_center(headers["morning_temp_c"]),
                    "evening_temp_c": _word_center(headers["evening_temp_c"]),
                }
            )
        return centers, False

    fallback = (
        D_FORECAST_COLUMNS
        if family == TemplateFamily.EXPORTS_AWARE_V2
        else E_FORECAST_COLUMNS
    )
    centers = {
        "daily_forecast_mw": fallback["daily_forecast_mw"],
        "adjusted_mw": fallback["adjusted_mw"],
    }
    if (
        family == TemplateFamily.EXPORTS_AWARE_V2
        and "morning_temp_c" in headers
        and "evening_temp_c" in headers
    ):
        centers.update(
            {
                "morning_temp_c": fallback["morning_temp_c"],
                "evening_temp_c": fallback["evening_temp_c"],
            }
        )
    return centers, True


def _forecast_date(raw: str) -> str:
    try:
        return datetime.strptime(raw, "%A, %B %d, %Y").date().isoformat()
    except ValueError as exc:
        raise ValueError(f"invalid Family D/E forecast date: {raw}") from exc


def _forecast_number(raw: str, unit: str, row_text: str) -> RawNumber:
    normalized = normalize_text(raw).strip()
    if re.fullmatch(RAW_NUMBER_PATTERN, normalized, re.I) is None:
        raise ValueError(f"ambiguous Family D/E forecast cell in row: {row_text}")
    return parse_raw_number(normalized, unit)


def _forecast_rows(
    rows: list[SpatialRow], family: TemplateFamily
) -> tuple[list[ForecastRow], bool]:
    forecast_heading = find_row(rows, "Seven-Day Forecast")
    centers, fallback_used = _forecast_column_centers(
        rows, forecast_heading, family
    )
    notes_heading = find_row(rows[forecast_heading + 1 :], "Supply Notes For")
    table_rows = rows[forecast_heading + 1 : forecast_heading + 1 + notes_heading]
    parsed: list[ForecastRow] = []

    for row in table_rows:
        ordered_words = sorted(row.words, key=lambda item: item.x0)
        date_start = next(
            (
                index
                for index, word in enumerate(ordered_words)
                if normalize_text(word.text).rstrip(",").casefold() in WEEKDAYS
            ),
            None,
        )
        if date_start is None:
            continue
        date_end = date_start + 4
        if len(ordered_words) < date_end:
            raise ValueError(f"incomplete Family D/E forecast date: {row.text}")
        raw_date = " ".join(
            normalize_text(word.text) for word in ordered_words[date_start:date_end]
        )
        assigned = assign_words_to_columns(
            SpatialRow(row.top, tuple(ordered_words[date_end:])), centers
        )
        numeric_fields = [
            (name, "C" if name.endswith("temp_c") else "MW")
            for name in centers
        ]
        if any(not assigned[name] for name, _ in numeric_fields):
            raise ValueError(f"incomplete Family D/E forecast row: {row.text}")
        values = {
            name: _forecast_number(assigned[name], unit, row.text)
            for name, unit in numeric_fields
        }
        parsed.append(
            ForecastRow(
                forecast_date=_forecast_date(raw_date),
                horizon_day=len(parsed) + 1,
                morning_temp_c=values.get("morning_temp_c"),
                evening_temp_c=values.get("evening_temp_c"),
                morning_demand_mw=None,
                evening_demand_mw=None,
                daily_forecast_mw=values["daily_forecast_mw"],
                adjusted_mw=values["adjusted_mw"],
            )
        )
        if len(parsed) == 7:
            break

    if len(parsed) != 7:
        raise ValueError(
            f"expected seven Family D/E forecast rows, found {len(parsed)}"
        )
    return parsed, fallback_used


def _normalize_time(raw: str) -> str:
    compact = raw.replace(":", "").zfill(4)
    hours = int(compact[:-2])
    minutes = int(compact[-2:])
    if hours > 23 or minutes > 59:
        raise ValueError(f"invalid peak time: {raw}")
    return f"{hours:02d}:{minutes:02d}"


def _section_actual_peak(
    rows: list[SpatialRow], actual_peak
) -> tuple[float, str]:
    row = next(
        row
        for row in rows
        if "island peak demand" in normalize_text(row.text).casefold()
        and "forecast" not in normalize_text(row.text).casefold()
        and re.search(r"\bMW\b", normalize_text(row.text), re.I)
    )
    match = re.search(
        rf"^\s*(?:\d+\s+)?(?P<time>\d{{1,2}}:?\d{{2}})\s+"
        rf"(?P<demand>{SECTION_NUMBER_PATTERN})\s+MW\b",
        normalize_text(row.text)[
            normalize_text(row.text).casefold().index("island peak demand")
            + len("island peak demand") :
        ],
        re.I,
    )
    if match is None:
        raise ValueError("Section 3 actual Island peak row not found")
    demand = _parse_number(match.group("demand"), "MW").value
    time_local = _normalize_time(match.group("time"))
    if demand is None:
        raise ValueError("Section 3 actual Island peak cannot be null")
    if not SECTION_PEAK_MIN_MW <= demand <= SECTION_PEAK_MAX_MW:
        raise ValueError(
            f"implausible Section 3 actual Island peak demand: {match.group('demand')}"
        )
    return demand, time_local


def _section_peaks(
    rows: list[SpatialRow], actual_peak, day_one_forecast: RawNumber
) -> tuple[list[dict[str, object]], list[str]]:
    section_rows = region_between(rows, "Section 3", "Notes:")
    actual = _section_actual_peak(section_rows, actual_peak)
    forecast = _raw_after_labels(
        section_rows, ("Forecast Island Peak Demand",), "MW"
    )
    actual_disagrees = actual != (
        actual_peak.demand_mw,
        actual_peak.time_local,
    )
    warnings = []
    if actual_disagrees:
        warnings.append("section_3_actual_peak_disagrees_with_chart")
    if forecast.value != day_one_forecast.value:
        warnings.append("section_3_forecast_peak_disagrees_with_day_one")
    return [
        {
            "kind": "actual_island",
            "demand_mw": actual[0],
            "time_local": actual[1],
            "scope": DemandScope.ISLAND_INTERCONNECTED.value,
            "source": (
                "printed_section_3" if actual_disagrees else "printed"
            ),
        },
        {
            "kind": "forecast_island",
            "demand_mw": forecast.value,
            "time_local": None,
            "scope": DemandScope.ISLAND_INTERCONNECTED.value,
            "source": "printed",
        },
    ], warnings


def _peak_exports(
    rows: list[SpatialRow], family: TemplateFamily
) -> dict[str, RawNumber | None]:
    if family != TemplateFamily.MODERN_EXPORTS_V3:
        return {"exports_at_peak_mw": None, "lil_net_imports_mwh": None}
    section_rows = region_between(rows, "Section 3", "Notes:")
    return {
        "exports_at_peak_mw": _raw_after_labels(
            section_rows, ("Exports at Peak",), "MW"
        ),
        "lil_net_imports_mwh": _raw_after_labels(
            section_rows, ("LIL Net Imports to Island",), "MWh"
        ),
    }


def _extraction_warnings(
    source_filename: str, outlook_date: str | None, fallback_used: bool
) -> list[str]:
    warnings = ["fallback_column_centers"] if fallback_used else []
    match = SOURCE_FILENAME_DATE_RE.search(source_filename)
    if match is not None and outlook_date is not None and match.group(1) != outlook_date:
        warnings.append("source_filename_date_mismatch")
    return warnings


def parse_family_de(
    layout: PdfLayout, document_sha256: str, source_filename: str
) -> ReportRecord:
    family = detect_family(layout.text)
    if family not in DE_FAMILIES:
        raise ValueError(f"expected Family D/E layout, found {family.value}")

    common = parse_common_scalars(layout, family)
    rows = _layout_rows(layout)
    section_two_rows = region_between(rows, "Section 2", "Supply Notes For")
    outlook = {
        field: _raw_after_labels(section_two_rows, labels)
        for field, labels in DE_OUTLOOK_LABELS.items()
    }
    outlook["nlh_generation_and_purchases_mw"] = None
    forecast_rows, fallback_used = _forecast_rows(rows, family)
    warnings = _extraction_warnings(
        source_filename, common["dates"]["outlook_date"], fallback_used
    )
    additional_peaks, peak_warnings = _section_peaks(
        rows, common["actual_peak"], forecast_rows[0].daily_forecast_mw
    )
    warnings.extend(peak_warnings)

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
        peak_exports=_peak_exports(rows, family),
        forecast_rows=forecast_rows,
        supply_notes=extract_supply_notes(layout, family),
        footnotes=extract_footnotes(layout),
        chart={
            "series_available": (
                D_CHART_SERIES
                if family == TemplateFamily.EXPORTS_AWARE_V2
                else E_CHART_SERIES
            )
        },
        extraction={
            "status": "parsed_text",
            "parser_version": "1.0",
            "confidence": 1.0,
            "warnings": warnings,
        },
    )
