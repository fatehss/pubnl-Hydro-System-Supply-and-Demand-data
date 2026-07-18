from __future__ import annotations

import re
import unicodedata
from datetime import datetime

from pypdf import PdfReader

from .models import DemandScope, PeakValue, RawNumber, TemplateFamily
from .pdf_layout import PdfLayout, WordBox


HYPHEN_RE = re.compile(r"[\u2010-\u2015\u2212\ufe58\ufe63\uff0d]")
FILED_DATE_RE = re.compile(
    r"Supply and Demand Status Report Filed(?:\s+[A-Z][a-z]+,)?\s+"
    r"([A-Z][a-z]+\s+\d{1,2},\s+\d{4})",
    re.I,
)
PERFORMANCE_DATE_RE = re.compile(
    r"Actual 24 Hour System Performance For(?:\s+[A-Z][a-z]+,)?\s+"
    r"([A-Z][a-z]+\s+\d{1,2},\s+\d{4})",
    re.I,
)
EARLY_TITLE_DATE_RE = re.compile(
    r"NLH System Supply and Demand\s+"
    r"([A-Z][a-z]+\s+\d{1,2},\s+\d{4})",
    re.I,
)
OUTLOOK_DATE_RE = re.compile(
    r"((?:[A-Z][a-z]{2},\s+)?"
    r"[A-Z][a-z]+\s+\d{1,2},\s+\d{4}|"
    r"\d{1,2}-[A-Z][a-z]{2}-\d{4})\s+"
    r"(?:NLH|Island) System Outlook",
    re.I,
)
REVERSE_OUTLOOK_DATE_RE = re.compile(
    r"(?:NLH|Island) System Outlook(?:\s+\d+)?\s+"
    r"((?:[A-Z][a-z]{2},\s+)?[A-Z][a-z]+\s+\d{1,2},\s+\d{4})",
    re.I,
)
ABBREVIATED_OUTLOOK_DATE_RE = re.compile(
    r"\b((?:Mon|Tue|Wed|Thu|Fri|Sat|Sun),\s+"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+"
    r"\d{1,2},\s+\d{4})\b",
    re.I,
)
OUTLOOK_HEADER_MARKER_RE = re.compile(
    r"(?:NLH|Island)\s+System\s+(?:Outlook|Out\s*\.)",
    re.I,
)
NUMERIC_INTERNAL_REVISION_RE = re.compile(
    r"\*?Revised\s+(20\d{2})[-/](\d{2})[-/](\d{2})",
    re.I,
)
TEXTUAL_INTERNAL_REVISION_RE = re.compile(
    r"\(?\*?Revised\s*(?:-\s*)?"
    r"([A-Z][a-z]+\s+\d{1,2},\s+20\d{2})\)?",
    re.I,
)
FILENAME_REVISION_RE = re.compile(r"rev(?:ision)?[.\s_-]*(\d+)", re.I)
ISLAND_CHART_PEAK_RE = re.compile(
    r"^Peak Island System Demand\s*=\s*"
    r"([\d,]+)\s*MW\s*@\s*(\d{1,2}:?\d{2})",
    re.I,
)
CHART_PEAK_VALUE_RE = re.compile(
    r"^(?:(?P<prefix>.+?)\s+)?(?P<demand>[\d,]+)\s*MW\s*@\s*"
    r"(?P<time>\d{1,2}:?\d{2})$",
    re.I,
)
SHORT_CHART_PEAK_LINE_RE = re.compile(
    r"^(?P<label_prefix>.*?)Peak Demand(?P<suffix>.*)$",
    re.I,
)
PEAK_ROW_RE = re.compile(
    r"Actual\s+(?:NLH System Island Interconnected|Island)\s+"
    r"Peak Demand(?:\s*\d+)?\s+(\d{1,2}:?\d{2})\s+([\d,]+)\s*MW",
    re.I,
)


def normalize_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text)
    return HYPHEN_RE.sub("-", normalized).replace("\u00a0", " ")


def _reconstructed_lines(words: tuple[WordBox, ...]) -> list[str]:
    lines: list[tuple[float, list[WordBox]]] = []
    for word in sorted(words, key=lambda item: (item.top, item.x0)):
        if not lines or word.top - lines[-1][0] > 3.0:
            lines.append((word.top, [word]))
        else:
            lines[-1][1].append(word)
    return [
        " ".join(word.text for word in sorted(line_words, key=lambda item: item.x0))
        for _, line_words in lines
    ]


def _annotation_text(layout: PdfLayout) -> list[str]:
    if not layout.path.is_file():
        return []
    annotations_text = []
    try:
        reader = PdfReader(layout.path, strict=False)
        for page in reader.pages:
            annotations = page.get("/Annots")
            for annotation_ref in annotations.get_object() if annotations else ():
                contents = annotation_ref.get_object().get("/Contents")
                if isinstance(contents, str):
                    annotations_text.append(contents)
    except Exception:
        return []
    return annotations_text


def normalized_layout_text(layout: PdfLayout) -> str:
    pages = []
    for page in sorted(layout.pages, key=lambda item: item.page_number):
        pages.append("\n".join(_reconstructed_lines(page.words)))
    pages.extend(_annotation_text(layout))
    return normalize_text("\n\n".join(pages))


def parse_raw_number(raw: str, unit: str | None) -> RawNumber:
    token = raw.strip()
    numeric_token = normalize_text(token)
    if numeric_token in {"", "-", "N/A", "n/a"}:
        return RawNumber(raw=token, value=None, unit=unit)
    value = float(re.sub(r"\s+", "", numeric_token).replace(",", ""))
    return RawNumber(raw=token, value=value, unit=unit)


def _parse_textual_date(raw: str) -> str | None:
    for date_format in (
        "%B %d, %Y",
        "%b %d, %Y",
        "%a, %b %d, %Y",
        "%d-%b-%Y",
    ):
        try:
            return datetime.strptime(raw, date_format).date().isoformat()
        except ValueError:
            continue
    return None


def _date_from_match(match: re.Match[str] | None) -> str | None:
    return _parse_textual_date(match.group(1)) if match else None


def _abbreviated_outlook_header_date(text: str) -> str | None:
    lines = normalize_text(text).splitlines()
    for index, line in enumerate(lines):
        if re.search(r"\bSeven-Day\s+Forecast\b", line, re.I) is None:
            continue
        match = ABBREVIATED_OUTLOOK_DATE_RE.search(line)
        if match is None:
            continue
        context = "\n".join(lines[max(0, index - 1) : index + 1])
        if OUTLOOK_HEADER_MARKER_RE.search(context) is None:
            continue
        raw_date = match.group(1)
        parsed_date = _parse_textual_date(raw_date)
        if parsed_date is None:
            continue
        parsed = datetime.strptime(parsed_date, "%Y-%m-%d")
        raw_weekday = raw_date.split(",", 1)[0].casefold()
        if parsed.strftime("%a").casefold() != raw_weekday:
            continue
        return parsed_date
    return None


def parse_report_dates(
    text: str, family: TemplateFamily
) -> dict[str, str | None]:
    performance_date = _date_from_match(PERFORMANCE_DATE_RE.search(text))
    if performance_date is None and family == TemplateFamily.EARLY_PRE_SECTION:
        performance_date = _date_from_match(EARLY_TITLE_DATE_RE.search(text))
    outlook_date = _date_from_match(OUTLOOK_DATE_RE.search(text))
    if outlook_date is None:
        outlook_date = _date_from_match(REVERSE_OUTLOOK_DATE_RE.search(text))
    if outlook_date is None:
        outlook_date = _abbreviated_outlook_header_date(text)
    return {
        "performance_date": performance_date,
        "filed_date": _date_from_match(FILED_DATE_RE.search(text)),
        "outlook_date": outlook_date,
    }


def _normalize_peak_time(raw: str) -> str:
    compact = raw.replace(":", "")
    compact = compact.zfill(4)
    hours = int(compact[:-2])
    minutes = int(compact[-2:])
    if hours > 23 or minutes > 59:
        raise ValueError(f"invalid peak time: {raw}")
    return f"{hours:02d}:{minutes:02d}"


def _is_chart_peak_label(line: str) -> bool:
    normalized_line = " ".join(normalize_text(line).casefold().split())
    if normalized_line == ")wm( peak demand":
        return True
    parts = re.findall(r"[a-z0-9]+", normalized_line)
    if len(parts) < 2 or parts[-2:] != ["peak", "demand"]:
        return False
    prefix = parts[:-2]
    if not prefix:
        return True
    if prefix in (
        ["dnamed"],
        ["l", "p"],
        ["daylight", "savings"],
    ):
        return True
    if len(prefix) == 1 and _is_chart_axis_tick(prefix[0]):
        return True
    return len(prefix) == 1 and len(prefix[0]) == 1


def _is_chart_axis_tick(raw: str) -> bool:
    if not raw.isdigit():
        return False
    tick = int(raw)
    return 200 <= tick <= 3000 and tick % 200 == 0


def _is_chart_peak_value_prefix(raw: str | None) -> bool:
    if raw is None:
        return True
    prefix = " ".join(normalize_text(raw).casefold().split())
    if len(prefix) == 1 or prefix in {
        "l p",
        ")wm(",
        "dnamed",
        "d time change",
        "a daylight saving",
        "a daylight savings",
    }:
        return True
    return _is_chart_axis_tick(prefix)


def parse_printed_peak(text: str) -> tuple[float, str]:
    normalized = normalize_text(text)
    lines = [line.strip() for line in normalized.splitlines() if line.strip()]
    for index, line in enumerate(lines):
        match = ISLAND_CHART_PEAK_RE.match(line)
        if match:
            raw_demand, raw_time = match.groups()
            return (
                float(raw_demand.replace(",", "")),
                _normalize_peak_time(raw_time),
            )
        short_line = SHORT_CHART_PEAK_LINE_RE.fullmatch(line)
        if short_line is None:
            continue
        label_prefix = short_line.group("label_prefix").strip()
        suffix = short_line.group("suffix")
        label = f"{label_prefix} Peak Demand" if label_prefix else "Peak Demand"
        if not _is_chart_peak_label(label):
            continue
        candidates = ([suffix.strip()] if suffix.strip() else []) + lines[
            index + 1 : index + 5
        ]
        for candidate in candidates:
            match = CHART_PEAK_VALUE_RE.fullmatch(candidate)
            if match and _is_chart_peak_value_prefix(match.group("prefix")):
                raw_demand = match.group("demand")
                raw_time = match.group("time")
                return (
                    float(raw_demand.replace(",", "")),
                    _normalize_peak_time(raw_time),
                )

    match = PEAK_ROW_RE.search(normalized)
    if match is None:
        raise ValueError("printed peak demand not found")
    raw_time, raw_demand = match.groups()
    return float(raw_demand.replace(",", "")), _normalize_peak_time(raw_time)


def parse_internal_revision_date(text: str) -> str | None:
    normalized = normalize_text(text)
    numeric_match = NUMERIC_INTERNAL_REVISION_RE.search(normalized)
    if numeric_match:
        raw = "-".join(numeric_match.groups())
        date_format = "%Y-%m-%d"
    else:
        textual_match = TEXTUAL_INTERNAL_REVISION_RE.search(normalized)
        if textual_match is None:
            return None
        raw = textual_match.group(1)
        date_format = "%B %d, %Y"
    try:
        return datetime.strptime(raw, date_format).date().isoformat()
    except ValueError:
        return None


def parse_revision(filename: str) -> int:
    match = FILENAME_REVISION_RE.search(filename)
    if match:
        return int(match.group(1))
    return 1 if re.search(r"\(revised\)", filename, re.I) else 0


def parse_common_scalars(
    layout: PdfLayout, family: TemplateFamily
) -> dict[str, object]:
    text = normalized_layout_text(layout)
    dates = parse_report_dates(text, family)
    peak_mw, peak_time = parse_printed_peak(text)
    scope = (
        DemandScope.NLH_SYSTEM
        if family
        in {
            TemplateFamily.EARLY_PRE_SECTION,
            TemplateFamily.NLH_FIVE_DAY_SECTIONED,
        }
        else DemandScope.ISLAND_INTERCONNECTED
    )
    return {
        "dates": dates,
        "actual_peak": PeakValue(peak_mw, peak_time, scope, "printed"),
        "demand_scope": scope,
        "internal_revision_date": parse_internal_revision_date(text),
    }
