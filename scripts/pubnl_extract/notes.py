from __future__ import annotations

import re
from datetime import date

from .models import SupplyNote, TemplateFamily
from .parsers.common import spatial_rows
from .pdf_layout import PdfLayout
from .scalars import normalize_text


TIME_RE = re.compile(r"\b(?:As of |At )?(\d{4}) hours\b", re.I)
DATE_RE = re.compile(
    r"\b(January|February|March|April|May|June|July|August|September|"
    r"October|November|December)\s+(\d{1,2}),\s+(20\d{2})\b",
    re.I,
)
MW_RE = re.compile(
    r"(?:at\s+)?(\d+(?:\.\d+)?)\s*MW"
    r"(?:\s*\((\d+(?:\.\d+)?)\s*MW\))?",
    re.I,
)
STATUS_RE = re.compile(
    r"\b(unavailable|available|derated|tripped|removed from service|"
    r"returned to service)\b",
    re.I,
)

_ABBREVIATED_DATE_RE = re.compile(
    r"\b(Jan\.?|Feb\.?|Mar\.?|Apr\.?|May|Jun\.?|Jul\.?|Aug\.?|"
    r"Sep(?:t)?\.?|Oct\.?|Nov\.?|Dec\.?)\s+(\d{1,2}),\s+(20\d{2})\b",
    re.I,
)
_MONTHS = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}
_LETTER_RE = re.compile(r"^([A-Z])(?:[.)])?\s+(.*)$")
_ARROW_RE = re.compile(r"^(?:→|➔|➢|►|▶|->)\s*(.*)$")
_FOOTNOTE_RE = re.compile(r"^(10|[1-9])\.\s*(.*)$")


def _clock(raw: str) -> str:
    return f"{raw[:2]}:{raw[2:]}"


def _date_match(raw: str) -> re.Match[str] | None:
    return DATE_RE.search(raw) or _ABBREVIATED_DATE_RE.search(raw)


def _iso_date(match: re.Match[str]) -> str | None:
    month_name = match.group(1).rstrip(".").casefold()
    month = _MONTHS.get(month_name)
    if month is None:
        return None
    try:
        return date(int(match.group(3)), month, int(match.group(2))).isoformat()
    except ValueError:
        return None


def _mw_fields(
    raw_text: str, status_match: re.Match[str]
) -> tuple[float | None, float | None]:
    normalized = re.sub(r"(?<=\d)\.\s+(?=\d+\s*MW\b)", ".", raw_text)
    normalized_status = STATUS_RE.search(normalized)
    if normalized_status is None:
        return None, None
    status_match = normalized_status
    matches = list(MW_RE.finditer(normalized))
    if not matches:
        return None, None

    before = [match for match in matches if match.end() <= status_match.start()]
    after = [match for match in matches if match.start() >= status_match.end()]
    status = status_match.group(1).casefold()
    if before and status in {"unavailable", "removed from service", "tripped"}:
        return None, float(before[-1].group(2) or before[-1].group(1))
    if not after:
        rating = before[-1] if before else matches[0]
        return None, float(rating.group(2) or rating.group(1))

    first = after[0]
    first_value = float(first.group(1))
    paired_rating = float(first.group(2)) if first.group(2) is not None else None
    context = normalized[status_match.end() : first.end()].casefold()
    reduced_output = (
        status == "derated"
        or first.group(0).lstrip().casefold().startswith("at ")
        or re.search(r"\bto\s+\d", context) is not None
    )

    if paired_rating is not None:
        if (
            status in {"unavailable", "removed from service", "tripped"}
            and "previously" in context
        ):
            return None, paired_rating
        return first_value, paired_rating

    if reduced_output:
        later = after[-1]
        if before:
            rated = float(before[-1].group(2) or before[-1].group(1))
        else:
            rated = float(later.group(1)) if later is not first else None
        return first_value, rated

    return None, first_value


def parse_event_fields(raw_text: str) -> dict[str, object]:
    empty: dict[str, object] = {
        "event_date": None,
        "event_time": None,
        "equipment": None,
        "status": None,
        "available_mw": None,
        "rated_mw": None,
        "raw_text": raw_text,
    }
    date_match = _date_match(raw_text)
    status_match = STATUS_RE.search(raw_text)
    if date_match is None or status_match is None or status_match.start() <= date_match.end():
        return empty

    equipment = raw_text[date_match.end() : status_match.start()].strip(" ,.;:-")
    if not equipment:
        return empty

    time_match = TIME_RE.search(raw_text)
    event_time = None
    if time_match is not None:
        raw_time = time_match.group(1)
        if int(raw_time[:2]) < 24 and int(raw_time[2:]) < 60:
            event_time = _clock(raw_time)
    available_mw, rated_mw = _mw_fields(raw_text, status_match)
    return {
        "event_date": _iso_date(date_match),
        "event_time": event_time,
        "equipment": equipment,
        "status": status_match.group(1).casefold(),
        "available_mw": available_mw,
        "rated_mw": rated_mw,
        "raw_text": raw_text,
    }


def _is_supply_heading(raw_text: str) -> bool:
    text = normalize_text(raw_text)
    return bool(
        re.search(r"\bPrevious Day's .* Supply Notes", text, re.I)
        or re.search(r"\b(?:Island )?Supply Notes For\b", text, re.I)
    )


def _section_date(raw_text: str) -> str | None:
    match = _date_match(raw_text)
    return _iso_date(match) if match is not None else None


def _note_start(raw_text: str) -> tuple[bool, str | None, str]:
    letter = _LETTER_RE.match(raw_text)
    if letter is not None:
        return True, letter.group(1), letter.group(2).strip()
    arrow = _ARROW_RE.match(raw_text)
    if arrow is not None:
        return True, None, arrow.group(1).strip()
    return False, None, raw_text.strip()


def _supply_boundary(raw_text: str) -> bool:
    text = normalize_text(raw_text).strip()
    return bool(
        re.match(r"^Section\s+[23]\b", text, re.I)
        or re.match(r"^Notes\s*:", text, re.I)
    )


def extract_supply_notes(
    layout: PdfLayout, family: TemplateFamily
) -> list[SupplyNote]:
    del family
    notes: list[SupplyNote] = []

    for page in layout.pages:
        active = False
        section_date: str | None = None
        current_id: str | None = None
        current_parts: list[str] = []
        previous_top: float | None = None

        def finish_note() -> None:
            nonlocal current_id, current_parts, previous_top
            raw_text = " ".join(part for part in current_parts if part).strip()
            if raw_text:
                notes.append(
                    SupplyNote(
                        note_id=current_id,
                        section_date=section_date,
                        **parse_event_fields(raw_text),
                    )
                )
            current_id = None
            current_parts = []
            previous_top = None

        for row in spatial_rows(page):
            raw_text = normalize_text(row.text).strip()
            if _is_supply_heading(raw_text):
                finish_note()
                active = True
                section_date = _section_date(raw_text)
                continue
            if not active:
                continue
            if _supply_boundary(raw_text):
                finish_note()
                active = False
                continue
            if (
                current_parts
                and previous_top is not None
                and row.top - previous_top > 24
            ):
                finish_note()
                active = False
                continue

            starts_note, note_id, text = _note_start(raw_text)
            if starts_note:
                finish_note()
                current_id = note_id
                if text:
                    current_parts.append(text)
                    previous_top = row.top
            elif current_parts:
                current_parts.append(text)
                previous_top = row.top
            elif text:
                current_parts.append(text)
                previous_top = row.top
        finish_note()

    return notes


def _footnote_boundary(raw_text: str) -> bool:
    text = normalize_text(raw_text).strip()
    return bool(
        re.match(r"^Section\s+\d+\b", text, re.I)
        or _is_supply_heading(text)
        or re.match(r"^\d{1,2}-[A-Za-z]{3}-20\d{2}\b", text)
    )


def extract_footnotes(layout: PdfLayout) -> list[str]:
    footnotes: list[str] = []

    for page in layout.pages:
        active = False
        current_parts: list[str] = []

        def finish_footnote() -> None:
            nonlocal current_parts
            raw_text = " ".join(part for part in current_parts if part).strip()
            if raw_text:
                footnotes.append(raw_text)
            current_parts = []

        for row in spatial_rows(page):
            raw_text = normalize_text(row.text).strip()
            anchor = re.match(r"^Notes\s*:\s*(.*)$", raw_text, re.I)
            if anchor is not None:
                finish_footnote()
                active = True
                raw_text = anchor.group(1).strip()
            elif active and _footnote_boundary(raw_text):
                finish_footnote()
                active = False
                continue
            elif not active:
                continue

            numbered = _FOOTNOTE_RE.match(raw_text)
            if numbered is not None:
                finish_footnote()
                current_parts.append(
                    f"{numbered.group(1)}. {numbered.group(2)}".rstrip()
                )
            elif current_parts and raw_text:
                current_parts.append(raw_text)
        finish_footnote()

    return footnotes
