from __future__ import annotations

import re
from datetime import datetime

from ..families import detect_family
from ..models import DemandScope, ForecastRow, RawNumber, ReportRecord, TemplateFamily
from ..notes import extract_footnotes, extract_supply_notes
from ..pdf_layout import PdfLayout
from ..scalars import normalize_text, parse_common_scalars, parse_raw_number, parse_revision
from .common import SpatialRow, assign_words_to_columns, find_row, region_between, spatial_rows


C_OUTLOOK_LABELS = {
    "available_supply_mw": ("Available Island System Supply",),
    "generation_mw": ("NLH Generation",),
    "purchases_mw": ("NLH Power Purchases",),
    "other_generation_mw": (
        "Other Island Generation",
        "NP and CBPP Owned Generation",
    ),
    "peak_forecast_mw": ("7-Day Island Peak Demand Forecast",),
}
C_COMBINED_NLH_LABELS = ("NLH",)

C_FORECAST_COLUMNS = {
    "date": 0.57,
    "morning_temp_c": 0.77,
    "evening_temp_c": 0.82,
    "daily_forecast_mw": 0.94,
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
RAW_NUMBER_PATTERN = r"(?:-?[\d,]+(?:\.\d+)?|N/A|-)"
SPLIT_SECTION_PEAK_NUMBER_PATTERN = (
    r"(?:\d{1,3}\s+,\d{3}|[5-9]\s+\d{2})"
)
SECTION_PEAK_NUMBER_PATTERN = (
    rf"(?:{SPLIT_SECTION_PEAK_NUMBER_PATTERN}|{RAW_NUMBER_PATTERN})"
)
SPLIT_NUMBER_GAP = 0.004
ANNOTATED_NA = "n/a - see * note below"
ANNOTATED_NA_TOKENS = tuple(ANNOTATED_NA.split())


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


def _has_any_label(rows: list[SpatialRow], labels: tuple[str, ...]) -> bool:
    return any(
        _label_start(row, label) is not None for row in rows for label in labels
    )


def _raw_mw_after_label(rows: list[SpatialRow], label: str) -> RawNumber:
    label_parts = [
        normalize_text(part).casefold().rstrip(":") for part in label.split()
    ]
    for row in rows:
        label_start = _label_start(row, label)
        if label_start is None:
            continue
        words = sorted(row.words, key=lambda item: item.x0)
        normalized_words = [
            normalize_text(word.text).casefold().rstrip(":") for word in words
        ]
        label_end = label_start + len(label_parts)
        final_label_word = words[label_end - 1]
        embedded_number = normalize_text(final_label_word.text)[
            len(label_parts[-1]) :
        ].lstrip(":")

        for mw_index in range(label_end, len(words)):
            if (
                normalized_words[mw_index].rstrip(".,)") != "mw"
                or mw_index == label_end
            ):
                continue
            number_index = mw_index - 1
            if (
                re.fullmatch(RAW_NUMBER_PATTERN, words[number_index].text, re.I)
                is None
            ):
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
                and words[number_index].nx0 - final_label_word.nx1
                <= SPLIT_NUMBER_GAP
            ):
                number_words.insert(0, embedded_number)
            return parse_raw_number(" ".join(number_words), "MW")
    raise ValueError(f"MW value not found after label: {label}")


def _raw_mw_after_labels(
    rows: list[SpatialRow], labels: tuple[str, ...]
) -> RawNumber:
    for label in labels:
        if _has_any_label(rows, (label,)):
            return _raw_mw_after_label(rows, label)
    raise ValueError(f"MW value not found after labels: {', '.join(labels)}")


def _word_center(word) -> float:
    return (word.nx0 + word.nx1) / 2


def _forecast_column_centers(
    rows: list[SpatialRow], forecast_heading: int
) -> tuple[dict[str, float], bool]:
    heading_words = sorted(rows[forecast_heading].words, key=lambda item: item.x0)
    normalized_heading_words = [
        normalize_text(word.text).casefold() for word in heading_words
    ]
    date_start = next(
        (
            word
            for word, token in zip(heading_words, normalized_heading_words)
            if token == "seven-day"
        ),
        None,
    )
    date_end = next(
        (
            word
            for index, word in enumerate(heading_words)
            if index > 0
            and normalized_heading_words[index] == "forecast"
            and normalized_heading_words[index - 1] == "seven-day"
        ),
        None,
    )

    for row in rows[forecast_heading + 1 : forecast_heading + 4]:
        words = sorted(row.words, key=lambda item: item.x0)
        headers = {}
        for word in words:
            token = normalize_text(word.text).casefold()
            if token in {"morning", "evening", "forecast"}:
                headers[token] = word
            elif token.startswith("adjusted"):
                headers["adjusted"] = word
        if date_start is not None and date_end is not None and all(
            name in headers for name in ("morning", "evening", "forecast")
        ):
            centers = {
                "date": (date_start.nx0 + date_end.nx1) / 2,
                "morning_temp_c": _word_center(headers["morning"]),
                "evening_temp_c": _word_center(headers["evening"]),
                "daily_forecast_mw": _word_center(headers["forecast"]),
            }
            if "adjusted" in headers:
                centers["adjusted_mw"] = _word_center(headers["adjusted"])
            return (
                centers,
                False,
            )
    return dict(C_FORECAST_COLUMNS), True


def _forecast_date(raw: str) -> str:
    try:
        return datetime.strptime(raw, "%A, %B %d, %Y").date().isoformat()
    except ValueError as exc:
        raise ValueError(f"invalid Family C forecast date: {raw}") from exc


def _forecast_number(raw: str, unit: str, row_text: str) -> RawNumber:
    token = raw.strip()
    normalized = normalize_text(token)
    if normalized.casefold() == ANNOTATED_NA:
        return RawNumber(raw=token, value=None, unit=unit)
    if re.fullmatch(RAW_NUMBER_PATTERN, normalized, re.I) is None:
        raise ValueError(f"ambiguous Family C forecast cell in row: {row_text}")
    return parse_raw_number(token, unit)


def _separate_trailing_annotated_na(words) -> tuple[tuple, str | None]:
    if len(words) < len(ANNOTATED_NA_TOKENS):
        return tuple(words), None
    phrase_words = words[-len(ANNOTATED_NA_TOKENS) :]
    phrase_tokens = tuple(
        normalize_text(word.text).casefold() for word in phrase_words
    )
    if phrase_tokens != ANNOTATED_NA_TOKENS:
        return tuple(words), None
    return (
        tuple(words[: -len(ANNOTATED_NA_TOKENS)]),
        " ".join(word.text for word in phrase_words),
    )


def _forecast_rows(rows: list[SpatialRow]) -> tuple[list[ForecastRow], bool]:
    forecast_heading = find_row(rows, "Seven-Day Forecast")
    centers, fallback_used = _forecast_column_centers(rows, forecast_heading)
    notes_heading = find_row(rows[forecast_heading + 1 :], "Supply Notes For")
    table_rows = rows[forecast_heading + 1 : forecast_heading + 1 + notes_heading]
    parsed: list[ForecastRow] = []

    for row in table_rows:
        ordered_words = sorted(row.words, key=lambda item: item.x0)
        date_start = next(
            (
                index
                for index, word in enumerate(ordered_words)
                if word.text.rstrip(",").casefold() in WEEKDAYS
            ),
            None,
        )
        if date_start is None:
            continue
        date_end = date_start + 4
        if len(ordered_words) < date_end:
            raise ValueError(f"incomplete Family C forecast date: {row.text}")
        raw_date = " ".join(word.text for word in ordered_words[date_start:date_end])
        numeric_centers = {
            name: center for name, center in centers.items() if name != "date"
        }
        numeric_words, annotated_na = _separate_trailing_annotated_na(
            ordered_words[date_end:]
        )
        table_row = SpatialRow(row.top, numeric_words)
        assigned = assign_words_to_columns(table_row, numeric_centers)
        if annotated_na is not None:
            assigned_daily = normalize_text(
                assigned["daily_forecast_mw"]
            ).strip().casefold()
            if assigned_daily not in {"", "-", "n/a"}:
                raise ValueError(
                    "ambiguous Family C numeric forecast and annotated N/A "
                    f"in row: {row.text}"
                )
            assigned["daily_forecast_mw"] = annotated_na
        numeric_fields = [
            ("morning_temp_c", "C"),
            ("evening_temp_c", "C"),
            ("daily_forecast_mw", "MW"),
        ]
        if "adjusted_mw" in numeric_centers:
            numeric_fields.append(("adjusted_mw", "MW"))
        if any(not assigned[name] for name, _ in numeric_fields):
            raise ValueError(f"incomplete Family C forecast row: {row.text}")
        values = {
            name: _forecast_number(assigned[name], unit, row.text)
            for name, unit in numeric_fields
        }
        parsed.append(
            ForecastRow(
                forecast_date=_forecast_date(raw_date),
                horizon_day=len(parsed) + 1,
                morning_temp_c=values["morning_temp_c"],
                evening_temp_c=values["evening_temp_c"],
                morning_demand_mw=None,
                evening_demand_mw=None,
                daily_forecast_mw=values["daily_forecast_mw"],
                adjusted_mw=values.get("adjusted_mw"),
            )
        )
        if len(parsed) == 7:
            break

    if len(parsed) != 7:
        raise ValueError(f"expected seven Family C forecast rows, found {len(parsed)}")
    return parsed, fallback_used


def _number(raw: str) -> float:
    value = parse_raw_number(raw, "MW").value
    if value is None:
        raise ValueError("Island peak demand cannot be null")
    return value


def _normalize_time(raw: str) -> str:
    compact = raw.replace(":", "").zfill(4)
    hours = int(compact[:-2])
    minutes = int(compact[-2:])
    if hours > 23 or minutes > 59:
        raise ValueError(f"invalid peak time: {raw}")
    return f"{hours:02d}:{minutes:02d}"


def _section_peak_row(
    rows: list[SpatialRow], label: str, actual: bool
) -> tuple[float, str | None]:
    row = next(row for row in rows if label.casefold() in row.text.casefold())
    suffix = row.text[row.text.casefold().index(label.casefold()) + len(label) :]
    if actual:
        match = re.search(
            rf"^\s*(?:\d+\s+)?(?P<time>\d{{1,2}}:?\d{{2}})\s+"
            rf"(?P<demand>{SECTION_PEAK_NUMBER_PATTERN})\s+MW\b\s*$",
            suffix,
            re.I,
        )
    else:
        match = re.search(
            rf"^\s*(?P<demand>{SECTION_PEAK_NUMBER_PATTERN})\s+MW\b\s*$",
            suffix,
            re.I,
        )
    if match is None:
        raise ValueError(f"Section 3 peak row not found: {label}")
    raw_demand = match.group("demand")
    demand = _number(raw_demand)
    if re.search(r"\s", raw_demand) and not 400 <= demand <= 3000:
        raise ValueError(f"Section 3 peak row not found: {label}")
    time_local = _normalize_time(match.group("time")) if actual else None
    return demand, time_local


def _section_three_rows(rows: list[SpatialRow]) -> list[SpatialRow]:
    start = find_row(rows, "Section 3") + 1
    tail = rows[start:]
    end = next(
        (
            index
            for index, row in enumerate(tail)
            if re.match(
                r"^note(?:s|\w*s\.)\s*:",
                normalize_text(row.text).strip(),
                re.I,
            )
        ),
        len(tail),
    )
    return tail[:end]


def _section_peaks(
    rows: list[SpatialRow], actual_peak, day_one_forecast: RawNumber
) -> tuple[list[dict[str, object]], bool, bool]:
    section_rows = _section_three_rows(rows)
    actual = _section_peak_row(section_rows, "Actual Island Peak Demand", actual=True)
    forecast = _section_peak_row(
        section_rows, "Forecast Island Peak Demand", actual=False
    )
    actual_disagrees = actual != (
        actual_peak.demand_mw,
        actual_peak.time_local,
    )
    forecast_disagrees = forecast[0] != day_one_forecast.value
    actual_fact = {
        "kind": "actual_island",
        "demand_mw": actual[0],
        "time_local": actual[1],
        "scope": DemandScope.ISLAND_INTERCONNECTED.value,
        "source": (
            "printed_section_3" if actual_disagrees else "printed"
        ),
    }
    forecast_fact = {
        "kind": "forecast_island",
        "demand_mw": forecast[0],
        "time_local": None,
        "scope": DemandScope.ISLAND_INTERCONNECTED.value,
        "source": (
            "printed_section_3" if forecast_disagrees else "printed"
        ),
    }
    return [
        actual_fact,
        forecast_fact,
    ], actual_disagrees, forecast_disagrees


def _extraction_warnings(
    fallback_used: bool, combined_nlh: bool
) -> list[str]:
    warnings = ["fallback_column_centers"] if fallback_used else []
    if combined_nlh:
        warnings.append("combined_nlh_generation_and_purchases")
    return warnings


def parse_family_c(
    layout: PdfLayout, document_sha256: str, source_filename: str
) -> ReportRecord:
    family = detect_family(layout.text)
    if family != TemplateFamily.ISLAND_SEVEN_DAY_V1:
        raise ValueError(f"expected Family C layout, found {family.value}")

    common = parse_common_scalars(layout, family)
    rows = _layout_rows(layout)
    section_two_rows = region_between(rows, "Section 2", "Supply Notes For")
    outlook = {
        "available_supply_mw": _raw_mw_after_labels(
            section_two_rows, C_OUTLOOK_LABELS["available_supply_mw"]
        ),
        "other_generation_mw": _raw_mw_after_labels(
            section_two_rows, C_OUTLOOK_LABELS["other_generation_mw"]
        ),
        "net_imports_mw": None,
        "peak_forecast_mw": _raw_mw_after_labels(
            section_two_rows, C_OUTLOOK_LABELS["peak_forecast_mw"]
        ),
    }
    combined_nlh = not _has_any_label(
        section_two_rows, C_OUTLOOK_LABELS["generation_mw"]
    )
    if combined_nlh:
        outlook["generation_mw"] = None
        outlook["purchases_mw"] = None
        outlook["nlh_generation_and_purchases_mw"] = _raw_mw_after_labels(
            section_two_rows, C_COMBINED_NLH_LABELS
        )
    else:
        outlook["generation_mw"] = _raw_mw_after_labels(
            section_two_rows, C_OUTLOOK_LABELS["generation_mw"]
        )
        outlook["purchases_mw"] = _raw_mw_after_labels(
            section_two_rows, C_OUTLOOK_LABELS["purchases_mw"]
        )
        outlook["nlh_generation_and_purchases_mw"] = None
    forecast_rows, fallback_used = _forecast_rows(rows)
    warnings = _extraction_warnings(fallback_used, combined_nlh)
    (
        additional_peaks,
        section_actual_disagrees,
        section_forecast_disagrees,
    ) = _section_peaks(
        rows, common["actual_peak"], forecast_rows[0].daily_forecast_mw
    )
    if section_actual_disagrees:
        warnings.append("section3_actual_peak_disagrees_with_chart")
    if section_forecast_disagrees:
        warnings.append("section3_forecast_peak_disagrees_with_day_one")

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
        chart={"series_available": ["island_supply", "island_demand"]},
        extraction={
            "status": "parsed_text",
            "parser_version": "1.0",
            "confidence": 1.0,
            "warnings": warnings,
        },
    )
