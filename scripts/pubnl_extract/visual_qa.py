from __future__ import annotations

import csv
import hashlib
import json
import random
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

from PIL import Image, ImageDraw, ImageFont

from .chart import source_indices_for_canonical_index
from .pdf_layout import read_pdf_layout
from .parsers.common import spatial_rows


REVIEW_COLUMNS = (
    "source_file",
    "document_sha256",
    "family",
    "original_png",
    "overlay_png",
    "structured_check",
    "visual_chart_check",
    "visual_table_check",
    "review_notes",
)

FORECAST_COLUMNS = (
    "forecast_date",
    "horizon_day",
    "morning_temp_c",
    "evening_temp_c",
    "morning_demand_mw",
    "evening_demand_mw",
    "daily_forecast_mw",
    "adjusted_mw",
)

SERIES_COLORS = {
    "nlh_system_supply": "#1565c0",
    "nlh_system_demand": "#d32f2f",
    "island_supply": "#1565c0",
    "island_demand": "#d32f2f",
    "supply_less_lil_ml_imports": "#00897b",
    "demand_plus_lil_ml_exports": "#f57c00",
    "supply_plus_lil_for_ml_exports": "#7b1fa2",
    "demand_plus_ml_exports": "#ef6c00",
}

TABLE_ANCHORS = (
    "Section 1",
    "Section 2",
    "Section 3",
    "Five-Day Forecast",
    "Seven-Day Forecast",
    "Supply Notes",
    "Outlook",
)


def _field(record: Any, name: str, default: Any = None) -> Any:
    if isinstance(record, dict):
        return record.get(name, default)
    return getattr(record, name, default)


def _present(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, dict) and "value" in value:
        return value["value"] is not None
    if hasattr(value, "value"):
        return value.value is not None
    return True


def _extraction(report: Any) -> dict[str, Any]:
    if isinstance(report, dict):
        extraction = report.get("extraction")
        if extraction is None:
            extraction = {}
            report["extraction"] = extraction
        return extraction
    extraction = getattr(report, "extraction", None)
    if extraction is None:
        extraction = {}
        report.extraction = extraction
    return extraction


def layout_fingerprint(report: Any, page_count: int) -> str:
    family = _field(report, "template_family", "")
    family = getattr(family, "value", family)
    chart = _field(report, "chart", {}) or {}
    series_codes = tuple(
        chart.get("series_available", chart.get("series_codes", ())) or ()
    )
    forecast_rows = tuple(_field(report, "forecast_rows", ()) or ())
    column_names = []
    for name in FORECAST_COLUMNS:
        if any(_present(_field(row, name)) for row in forecast_rows):
            column_names.append(name)
    extra_names = sorted(
        {
            name
            for row in forecast_rows
            if isinstance(row, dict)
            for name in row
            if name not in FORECAST_COLUMNS
            and any(_present(_field(item, name)) for item in forecast_rows)
        }
    )
    outlook = _field(report, "outlook", {}) or {}
    payload = {
        "family": str(family),
        "page_count": int(page_count),
        "chart_series": list(series_codes),
        "forecast_columns": column_names + extra_names,
        "outlook_fields": sorted(str(name) for name in outlook),
    }
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")
    fingerprint = f"layout-v1:{hashlib.sha256(encoded).hexdigest()}"
    _extraction(report)["layout_fingerprint"] = fingerprint
    return fingerprint


def render_pdf_page(
    pdf_path: Path, output_png: Path, dpi: int = 150
) -> Path:
    pdf_path = Path(pdf_path)
    output_png = Path(output_png).with_suffix(".png")
    output_png.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "pdftoppm",
            "-f",
            "1",
            "-singlefile",
            "-r",
            str(dpi),
            "-png",
            str(pdf_path),
            str(output_png.with_suffix("")),
        ],
        check=True,
        capture_output=True,
    )
    return output_png


def _scaled_box(
    box: tuple[float, float, float, float], scale: float
) -> tuple[int, int, int, int]:
    return tuple(round(value * scale) for value in box)


def _text_box(
    draw: ImageDraw.ImageDraw,
    position: tuple[int, int],
    text: str,
    font: ImageFont.ImageFont,
) -> tuple[int, int, int, int]:
    left, top, right, bottom = draw.textbbox(position, text, font=font)
    return left - 2, top - 1, right + 2, bottom + 1


def _chart_peak(chart: Any, demand_code: str | None) -> tuple[Any, int] | None:
    if demand_code is None:
        return None
    candidates = []
    for index, point in enumerate(_field(chart, "points", ()) or ()):
        value = (_field(point, "values_mw", {}) or {}).get(demand_code)
        if value is not None:
            candidates.append((float(value), index, point))
    if not candidates:
        return None
    _, index, point = max(candidates, key=lambda item: item[0])
    return point, index


def _demand_code(report: Any, chart: Any) -> str | None:
    family = _field(report, "template_family", "")
    family = getattr(family, "value", family)
    codes = tuple(_field(chart, "series_codes", ()) or ())
    if family in {"early_pre_section", "nlh_five_day_sectioned"}:
        return "nlh_system_demand" if "nlh_system_demand" in codes else None
    if family == "exports_aware_v2":
        code = "demand_plus_lil_ml_exports"
        return code if code in codes else None
    return "island_demand" if "island_demand" in codes else None


def _draw_table_anchors(
    draw: ImageDraw.ImageDraw, pdf_path: Path, scale: float
) -> None:
    layout = read_pdf_layout(pdf_path)
    if not layout.pages:
        return
    rows = spatial_rows(layout.pages[0])
    font = ImageFont.load_default()
    for label in TABLE_ANCHORS:
        row = next(
            (item for item in rows if label.casefold() in item.text.casefold()),
            None,
        )
        if row is None:
            continue
        box = _scaled_box(
            (
                min(word.x0 for word in row.words),
                min(word.top for word in row.words),
                max(word.x1 for word in row.words),
                max(word.bottom for word in row.words),
            ),
            scale,
        )
        draw.rectangle(box, outline="#c2185b", width=max(2, round(scale * 1.5)))
        text_position = (box[0], max(0, box[1] - 12))
        text = f"table:{label}"
        draw.rectangle(
            _text_box(draw, text_position, text, font), fill="#c2185b"
        )
        draw.text(text_position, text, fill="white", font=font)


def render_overlay(
    pdf_path: Path,
    report: Any,
    chart: Any,
    output_png: Path,
    dpi: int = 150,
) -> Path:
    pdf_path = Path(pdf_path)
    output_png = Path(output_png).with_suffix(".png")
    output_png.parent.mkdir(parents=True, exist_ok=True)
    original_png = output_png.with_name("original.png")
    render_pdf_page(pdf_path, original_png, dpi=dpi)
    scale = dpi / 72

    with Image.open(original_png) as source_image:
        image = source_image.convert("RGB")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default()

    plot_bbox = _field(chart, "plot_bbox")
    if plot_bbox is not None:
        draw.rectangle(
            _scaled_box(tuple(plot_bbox), scale),
            outline="#ffca28",
            width=max(3, round(scale * 2)),
        )

    polylines = _field(chart, "polylines", {}) or {}
    for index, (code, polyline) in enumerate(polylines.items()):
        scaled = [
            (round(x * scale), round(y * scale)) for x, y in polyline
        ]
        if not scaled:
            continue
        color = SERIES_COLORS.get(code, "#212121")
        if len(scaled) > 1:
            draw.line(scaled, fill=color, width=max(2, round(scale * 1.5)))
        radius = max(3, round(scale * 2))
        for x, y in scaled[::12]:
            draw.ellipse(
                (x - radius, y - radius, x + radius, y + radius),
                fill="white",
                outline=color,
                width=max(1, round(scale)),
            )
        label_position = (scaled[0][0] + 4, scaled[0][1] + index * 11)
        draw.rectangle(
            _text_box(draw, label_position, code, font), fill=color
        )
        draw.text(label_position, code, fill="white", font=font)

    _draw_table_anchors(draw, pdf_path, scale)

    demand_code = _demand_code(report, chart)
    reconstructed = _chart_peak(chart, demand_code)
    actual_peak = _field(report, "actual_peak")
    printed_mw = _field(actual_peak, "demand_mw")
    printed_time = _field(actual_peak, "time_local")
    if plot_bbox is not None:
        plot = _scaled_box(tuple(plot_bbox), scale)
        label_x = plot[0]
        label_y = max(2, plot[1] - 28)
        peak_labels = []
        if printed_mw is not None and printed_time:
            peak_labels.append(f"printed peak: {printed_mw:g} MW @ {printed_time}")
        if reconstructed is not None:
            point, point_index = reconstructed
            reconstructed_mw = (_field(point, "values_mw", {}) or {})[
                demand_code
            ]
            reconstructed_time = _field(point, "time_local")
            peak_labels.append(
                f"reconstructed peak: {reconstructed_mw:.1f} MW @ {reconstructed_time}"
            )
            demand_polyline = polylines.get(demand_code, ())
            performance_date = _field(point, "performance_date", "")
            source_indices = source_indices_for_canonical_index(
                point_index, performance_date, len(demand_polyline)
            )
            source_coordinates = [
                demand_polyline[index]
                for index in source_indices
                if index < len(demand_polyline)
            ]
            if source_coordinates:
                peak_x = sum(x for x, _ in source_coordinates) / len(
                    source_coordinates
                )
                peak_y = sum(y for _, y in source_coordinates) / len(
                    source_coordinates
                )
                peak_xy = (round(peak_x * scale), round(peak_y * scale))
                marker = max(5, round(scale * 4))
                draw.line(
                    (
                        peak_xy[0] - marker,
                        peak_xy[1],
                        peak_xy[0] + marker,
                        peak_xy[1],
                    ),
                    fill="#000000",
                    width=max(2, round(scale)),
                )
                draw.line(
                    (
                        peak_xy[0],
                        peak_xy[1] - marker,
                        peak_xy[0],
                        peak_xy[1] + marker,
                    ),
                    fill="#000000",
                    width=max(2, round(scale)),
                )
        for offset, label in enumerate(peak_labels):
            position = (label_x, label_y + offset * 12)
            draw.rectangle(_text_box(draw, position, label, font), fill="#000000")
            draw.text(position, label, fill="white", font=font)

    image.save(output_png, format="PNG")
    return output_png


def write_review_log(manifest: Iterable[Any], output_csv: Path) -> Path:
    output_csv = Path(output_csv)
    output_csv.parent.mkdir(parents=True, exist_ok=True)
    with output_csv.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=REVIEW_COLUMNS)
        writer.writeheader()
        for item in manifest:
            writer.writerow(
                {
                    "source_file": _field(item, "source_file", ""),
                    "document_sha256": _field(item, "document_sha256", ""),
                    "family": _field(
                        item,
                        "family",
                        _field(item, "expected_family", ""),
                    ),
                    "original_png": _field(item, "original_png", ""),
                    "overlay_png": _field(item, "overlay_png", ""),
                    "structured_check": _field(
                        item, "structured_check", "pending"
                    ),
                    "visual_chart_check": _field(
                        item, "visual_chart_check", "pending"
                    ),
                    "visual_table_check": _field(
                        item, "visual_table_check", "pending"
                    ),
                    "review_notes": _field(item, "review_notes", ""),
                }
            )
    return output_csv


def select_audit_sources(
    reports: Iterable[Any],
    validations: Iterable[Any],
    per_family: int,
    seed: int,
    max_sources: int | None = None,
) -> list[str]:
    report_rows = list(reports)
    validation_rows = list(validations)
    if max_sources is not None:
        return _select_capped_audit_sources(
            report_rows,
            validation_rows,
            per_family=per_family,
            seed=seed,
            max_sources=max_sources,
        )
    failing_sha256 = {
        _field(item, "document_sha256")
        for item in validation_rows
        if _field(item, "status") in {"error", "warning"}
    }
    mandatory = {
        _field(item, "source_filename")
        for item in report_rows
        if _field(item, "document_sha256") in failing_sha256
    }
    fingerprint_representatives: dict[str, str] = {}
    for item in sorted(
        report_rows, key=lambda row: _field(row, "source_filename", "")
    ):
        extraction = _field(item, "extraction", {}) or {}
        fingerprint = extraction.get("layout_fingerprint")
        if fingerprint:
            fingerprint_representatives.setdefault(
                str(fingerprint), _field(item, "source_filename")
            )
    mandatory.update(fingerprint_representatives.values())

    grouped: dict[str, list[str]] = defaultdict(list)
    for report in report_rows:
        family = _field(report, "template_family")
        family = getattr(family, "value", family)
        grouped[str(family)].append(_field(report, "source_filename"))

    selected = set(mandatory)
    rng = random.Random(seed)
    for family in sorted(grouped):
        candidates = sorted(set(grouped[family]) - mandatory)
        selected.update(rng.sample(candidates, min(per_family, len(candidates))))
    return sorted(selected)


def _seeded_order(values: Iterable[str], seed: int, salt: str) -> list[str]:
    return sorted(
        values,
        key=lambda value: hashlib.sha256(
            f"{seed}\0{salt}\0{value}".encode("utf-8")
        ).hexdigest(),
    )


def _date_span(item: Any) -> str:
    dates = _field(item, "dates", {}) or {}
    for name in ("performance_date", "filed_date", "outlook_date"):
        value = dates.get(name)
        if value and len(str(value)) >= 4:
            return str(value)[:4]
    return "unknown-year"


def _layout_fingerprint(item: Any) -> str:
    extraction = _field(item, "extraction", {}) or {}
    return str(extraction.get("layout_fingerprint") or "unknown-layout")


def _round_robin_strata(
    grouped: dict[tuple[str, ...], list[str]],
    limit: int,
    seed: int,
    salt: str,
) -> list[str]:
    if limit <= 0:
        return []
    keys = sorted(grouped, key=lambda key: "\0".join(key))
    keys = sorted(
        keys,
        key=lambda key: hashlib.sha256(
            f"{seed}\0{salt}\0{'|'.join(key)}".encode("utf-8")
        ).hexdigest(),
    )
    queues = {
        key: _seeded_order(grouped[key], seed, f"{salt}:{'|'.join(key)}")
        for key in keys
    }
    selected: list[str] = []
    while len(selected) < limit:
        added = False
        for key in keys:
            queue = queues[key]
            if queue:
                selected.append(queue.pop(0))
                added = True
                if len(selected) == limit:
                    break
        if not added:
            break
    return selected


def _select_capped_audit_sources(
    reports: list[Any],
    validations: list[Any],
    *,
    per_family: int,
    seed: int,
    max_sources: int,
) -> list[str]:
    if max_sources < 1:
        raise ValueError("max_sources must be at least one")
    validation_by_sha256 = {
        str(_field(item, "document_sha256")): item for item in validations
    }

    def status(report: Any) -> str:
        validation = validation_by_sha256.get(
            str(_field(report, "document_sha256")), {}
        )
        return str(_field(validation, "status", "error"))

    errors = {
        str(_field(report, "source_filename"))
        for report in reports
        if status(report) == "error"
    }
    controls: set[str] = set()
    families = sorted(
        {
            str(getattr(_field(report, "template_family"), "value", _field(report, "template_family")))
            for report in reports
        }
    )
    for family in families:
        grouped: dict[tuple[str, ...], list[str]] = defaultdict(list)
        for report in reports:
            report_family = str(
                getattr(
                    _field(report, "template_family"),
                    "value",
                    _field(report, "template_family"),
                )
            )
            if report_family != family or status(report) != "pass":
                continue
            grouped[(_layout_fingerprint(report), _date_span(report))].append(
                str(_field(report, "source_filename"))
            )
        controls.update(
            _round_robin_strata(
                grouped,
                per_family,
                seed,
                f"passing-controls:{family}",
            )
        )

    required = errors | controls
    if max_sources < len(required):
        raise ValueError(
            f"max_sources={max_sources} is below required {len(required)} "
            "error reports and passing family controls"
        )

    warning_strata: dict[tuple[str, ...], list[str]] = defaultdict(list)
    for report in reports:
        if status(report) != "warning":
            continue
        validation = validation_by_sha256.get(
            str(_field(report, "document_sha256")), {}
        )
        issues = tuple(sorted(str(issue) for issue in (_field(validation, "issues", []) or [])))
        signature = ";".join(issues) if issues else "warning-without-issue-code"
        family = str(
            getattr(
                _field(report, "template_family"),
                "value",
                _field(report, "template_family"),
            )
        )
        warning_strata[
            (family, signature, _layout_fingerprint(report), _date_span(report))
        ].append(str(_field(report, "source_filename")))

    warning_slots = max_sources - len(required)
    selected_warnings = _round_robin_strata(
        warning_strata,
        warning_slots,
        seed,
        "stratified-warnings",
    )
    return sorted(required | set(selected_warnings))
