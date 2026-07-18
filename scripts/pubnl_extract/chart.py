from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from itertools import combinations, permutations
from math import dist, isfinite
import re
from zoneinfo import ZoneInfo

from .models import ChartPoint, TemplateFamily
from .pdf_layout import PageLayout, PdfLayout, VectorPath, WordBox


MAX_AXIS_RESIDUAL_MW = 2.0
SERIES_COLOR_DISTANCE = 0.01
POINT_COUNT = 289
NEAR_FLAT_PEAK_MW = 2.0
NEAR_FLAT_PEAK_MINUTES = 10
DST_FALL_BACK_ZONE = ZoneInfo("America/St_Johns")
DST_OVERLAP_METHOD = "pdf_vector_dst_overlap_average"
DST_TAIL_METHOD = "pdf_vector_dst_tail_hold"
DST_OVERLAP_INDICES = range(12, 24)
DST_LAST_OBSERVED_INDEX = 276
DST_TAIL_INDICES = range(DST_LAST_OBSERVED_INDEX + 1, POINT_COUNT)

LEGEND_CODES = {
    TemplateFamily.EARLY_PRE_SECTION: {
        "NLH System Supply": "nlh_system_supply",
        "NLH System Demand": "nlh_system_demand",
    },
    TemplateFamily.NLH_FIVE_DAY_SECTIONED: {
        "NLH System Supply": "nlh_system_supply",
        "NLH System Demand": "nlh_system_demand",
    },
    TemplateFamily.ISLAND_SEVEN_DAY_V1: {
        "Island Interconnected System Supply": "island_supply",
        "Island Interconnected System Demand": "island_demand",
    },
    TemplateFamily.EXPORTS_AWARE_V2: {
        "Island System Supply Less LIL/ML Imports": (
            "supply_less_lil_ml_imports"
        ),
        "Island System Supply": "island_supply",
        "Island System Demand Plus LIL/ML Exports": (
            "demand_plus_lil_ml_exports"
        ),
        "Island System Demand": "island_demand",
    },
    TemplateFamily.MODERN_EXPORTS_V3: {
        "Island System Supply": "island_supply",
        "Island System Demand": "island_demand",
        "Island System Supply Plus LIL for ML Exports": (
            "supply_plus_lil_for_ml_exports"
        ),
        "Island System Demand Plus ML Exports": "demand_plus_ml_exports",
    },
}

LEGEND_ALIASES = {
    "Island System Supply Less LIL/ML Imports": (
        "Island System Supply Less ML Imports (when applicable)",
    ),
    "Island System Demand Plus LIL/ML Exports": (
        "Island System Demand Plus ML Exports",
        "Island System Demand Plus ML Exports (when applicable)",
    ),
    "Island System Supply Plus LIL for ML Exports": (
        "Island System Supply Plus LIL Import for Exports",
    ),
}

NUMERIC_TICK_RE = re.compile(r"\d[\d,]*")


@dataclass(frozen=True)
class ChartExtraction:
    points: tuple[ChartPoint, ...]
    series_codes: tuple[str, ...]
    plot_bbox: tuple[float, float, float, float]
    polylines: dict[str, tuple[tuple[float, float], ...]]
    confidence: float
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class _CenterlineResult:
    values: tuple[float, ...]
    interpolated_indices: tuple[int, ...] = ()
    held_indices: tuple[int, ...] = ()


@dataclass(frozen=True)
class _SampleResult:
    value: float
    interpolated: bool = False


def calibrate_linear_axis(
    ticks: list[tuple[float, float]],
) -> tuple[float, float]:
    if len(ticks) < 3:
        raise ValueError("at least three axis ticks are required")
    mean_y = sum(y for y, _ in ticks) / len(ticks)
    mean_value = sum(value for _, value in ticks) / len(ticks)
    numerator = sum(
        (y - mean_y) * (value - mean_value) for y, value in ticks
    )
    denominator = sum((y - mean_y) ** 2 for y, _ in ticks)
    if denominator == 0:
        raise ValueError("axis tick positions are degenerate")
    slope = numerator / denominator
    intercept = mean_value - slope * mean_y
    max_residual = max(
        abs((slope * y + intercept) - value) for y, value in ticks
    )
    if max_residual > MAX_AXIS_RESIDUAL_MW:
        raise ValueError(
            f"axis residual {max_residual:.3f} MW exceeds "
            f"{MAX_AXIS_RESIDUAL_MW:.1f} MW"
        )
    return slope, intercept


def _time(minute: int) -> str:
    if minute == 1440:
        return "24:00"
    return f"{minute // 60:02d}:{minute % 60:02d}"


def _is_dst_fall_back_date(performance_date: str) -> bool:
    """Return whether St. John's UTC offset decreases during this date."""
    try:
        day = date.fromisoformat(performance_date)
    except (TypeError, ValueError):
        return False
    start = datetime.combine(day, time.min, tzinfo=DST_FALL_BACK_ZONE)
    end = datetime.combine(
        day + timedelta(days=1), time.min, tzinfo=DST_FALL_BACK_ZONE
    )
    return start.utcoffset() > end.utcoffset()


def _canonicalize_fall_back_values(
    source_values: tuple[float, ...],
) -> tuple[float, ...]:
    """Collapse a 25-hour elapsed axis onto the canonical 24-hour grid.

    PUB fall-back charts contain 289 or 301 physical categories: midnight
    through 01:55 DST, a repeated 01:00 through 01:55 standard time, and then
    02:00 through either 23:00 or 24:00. The repeated wall-clock samples are
    averaged; an unavailable 23:05 through 24:00 tail is held separately and
    marked unmeasured by the caller.
    """
    if len(source_values) not in {POINT_COUNT, 301}:
        raise ValueError(
            f"fall-back chart has {len(source_values)} values, expected "
            f"{POINT_COUNT} or 301"
        )
    overlap = tuple(
        (source_values[index] + source_values[index + 12]) / 2.0
        for index in DST_OVERLAP_INDICES
    )
    observed = source_values[36:]
    tail = (
        (source_values[-1],) * len(DST_TAIL_INDICES)
        if len(source_values) == POINT_COUNT
        else ()
    )
    canonical = source_values[:12] + overlap + observed + tail
    if len(canonical) != POINT_COUNT:
        raise AssertionError("fall-back canonicalization changed point count")
    return canonical


def source_indices_for_canonical_index(
    index: int,
    performance_date: str,
    source_point_count: int = POINT_COUNT,
) -> tuple[int, ...]:
    """Map a canonical point back to source-polyline elapsed-axis indices."""
    if not 0 <= index < POINT_COUNT:
        return ()
    if not _is_dst_fall_back_date(performance_date):
        return (index,)
    if index < 12:
        return (index,)
    if index < 24:
        return index, index + 12
    if source_point_count == 301 or index <= DST_LAST_OBSERVED_INDEX:
        return (index + 12,)
    return ()


def _canonicalize_fall_back_gap_indices(
    source_indices: tuple[int, ...],
    source_point_count: int,
) -> tuple[int, ...]:
    source = set(source_indices)
    canonical = set()
    for index in range(POINT_COUNT):
        if source.intersection(
            source_indices_for_canonical_index(
                index, "2018-11-04", source_point_count
            )
        ):
            canonical.add(index)
    return tuple(sorted(canonical))


def peak_from_points(
    points: tuple[ChartPoint, ...], series_code: str
) -> tuple[float, str]:
    point = max(
        (row for row in points if series_code in row.values_mw),
        key=lambda row: row.values_mw[series_code],
    )
    return point.values_mw[series_code], point.time_local


def _bbox(path: VectorPath) -> tuple[float, float, float, float]:
    xs = [point[0] for point in path.points]
    ys = [point[1] for point in path.points]
    return min(xs), min(ys), max(xs), max(ys)


def _rgb(color: tuple[float, ...]) -> tuple[float, float, float] | None:
    if len(color) == 1:
        return color[0], color[0], color[0]
    if len(color) == 3:
        return color
    if len(color) == 4:
        cyan, magenta, yellow, black = color
        return (
            1.0 - min(1.0, cyan * (1.0 - black) + black),
            1.0 - min(1.0, magenta * (1.0 - black) + black),
            1.0 - min(1.0, yellow * (1.0 - black) + black),
        )
    return None


def _rendered_rgbs(path: VectorPath) -> tuple[tuple[float, float, float], ...]:
    colors = tuple(
        rgb for color in path.rendered_colors if (rgb := _rgb(color)) is not None
    )
    return tuple(dict.fromkeys(colors))


def _is_colored(rgb: tuple[float, float, float]) -> bool:
    return max(rgb) - min(rgb) >= 0.1


def _horizontal_candidates(
    page: PageLayout,
) -> list[tuple[float, float, float]]:
    candidates = []
    max_thickness = max(0.75, page.height * 0.001)
    for path in page.paths:
        x0, y0, x1, y1 = _bbox(path)
        span_ratio = (x1 - x0) / page.width
        center_y = (y0 + y1) / 2.0
        if not 0.52 <= span_ratio <= 0.72:
            continue
        if y1 - y0 > max_thickness:
            continue
        if not 0.08 <= center_y / page.height <= 0.45:
            continue
        candidates.append((x0, x1, center_y))
    return candidates


def _cluster_grid_lines(
    page: PageLayout,
) -> list[list[tuple[float, float, float]]]:
    groups: list[list[tuple[float, float, float]]] = []
    for candidate in _horizontal_candidates(page):
        for group in groups:
            reference = group[0]
            if (
                abs(candidate[0] - reference[0]) <= 0.2
                and abs(candidate[1] - reference[1]) <= 0.2
            ):
                group.append(candidate)
                break
        else:
            groups.append([candidate])

    unique_groups = []
    for group in groups:
        lines = []
        for line in sorted(group, key=lambda item: item[2]):
            if lines and abs(line[2] - lines[-1][2]) <= 0.2:
                continue
            lines.append(line)
        unique_groups.append(lines)
    return unique_groups


def _tick_value(raw: str) -> float | None:
    if NUMERIC_TICK_RE.fullmatch(raw) is None:
        return None
    value = float(raw.replace(",", ""))
    return value if 100 <= value <= 5000 else None


def _ticks_for_grid(
    page: PageLayout,
    grid: list[tuple[float, float, float]],
) -> list[tuple[float, float]]:
    x0 = sum(line[0] for line in grid) / len(grid)
    ticks = []
    used_words = set()
    for _, _, line_y in grid:
        matches = []
        for index, word in enumerate(page.words):
            value = _tick_value(word.text)
            if value is None or index in used_words:
                continue
            gap = x0 - word.x1
            word_y = (word.top + word.bottom) / 2.0
            if 3.0 <= gap <= 12.0 and abs(word_y - line_y) <= 2.0:
                matches.append((abs(word_y - line_y), index, value))
        if matches:
            _, index, value = min(matches)
            used_words.add(index)
            ticks.append((line_y, value))
    return ticks


def _detect_plot(
    page: PageLayout,
) -> tuple[tuple[float, float, float, float], float, float, float]:
    matches = []
    for grid in _cluster_grid_lines(page):
        if not 6 <= len(grid) <= 12:
            continue
        ticks = _ticks_for_grid(page, grid)
        if len(ticks) < 3:
            continue
        try:
            slope, intercept = calibrate_linear_axis(ticks)
        except ValueError:
            continue
        residual = max(
            abs(slope * y + intercept - value) for y, value in ticks
        )
        x0 = sum(line[0] for line in grid) / len(grid)
        x1 = sum(line[1] for line in grid) / len(grid)
        y0 = min(line[2] for line in grid)
        y1 = max(line[2] for line in grid)
        matches.append(
            (len(ticks), len(grid), (x0, y0, x1, y1), slope, intercept, residual)
        )
    if not matches:
        raise ValueError("chart plot/grid ticks not found")
    _, _, plot_bbox, slope, intercept, residual = max(
        matches,
        key=lambda item: (item[0], item[1]),
    )
    return plot_bbox, slope, intercept, residual


@dataclass(frozen=True)
class _LegendMarker:
    path: VectorPath
    color: tuple[float, float, float]
    x1: float
    center_x: float
    center_y: float


@dataclass(frozen=True)
class _LegendLabel:
    x0: float
    center_y: float


def _legend_markers(
    page: PageLayout,
    plot_bbox: tuple[float, float, float, float],
) -> list[_LegendMarker]:
    _, _, _, plot_bottom = plot_bbox
    markers = []
    for path in page.paths:
        x0, y0, x1, y1 = _bbox(path)
        x_span_ratio = (x1 - x0) / page.width
        center_y = (y0 + y1) / 2.0
        if not 0.005 <= x_span_ratio <= 0.06:
            continue
        if y1 - y0 > max(3.0, page.height * 0.01):
            continue
        if not plot_bottom < center_y <= plot_bottom + page.height * 0.08:
            continue
        for color in _rendered_rgbs(path):
            if _is_colored(color):
                markers.append(
                    _LegendMarker(path, color, x1, (x0 + x1) / 2.0, center_y)
                )
    return markers


def _normalized_tokens(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[a-z0-9]+", text.casefold()))


def _legend_rows(
    page: PageLayout,
    plot_bbox: tuple[float, float, float, float],
) -> tuple[tuple[WordBox, ...], ...]:
    _, _, _, plot_bottom = plot_bbox
    words = [
        word
        for word in page.words
        if plot_bottom
        < (word.top + word.bottom) / 2.0
        <= plot_bottom + page.height * 0.08
    ]
    rows: list[list[WordBox]] = []
    for word in sorted(words, key=lambda item: (item.top, item.x0)):
        center_y = (word.top + word.bottom) / 2.0
        for row in rows:
            reference_y = (row[0].top + row[0].bottom) / 2.0
            if abs(center_y - reference_y) <= max(3.0, page.height * 0.005):
                row.append(word)
                break
        else:
            rows.append([word])
    return tuple(tuple(sorted(row, key=lambda item: item.x0)) for row in rows)


def _legend_label_matches(
    page: PageLayout,
    plot_bbox: tuple[float, float, float, float],
    label: str,
) -> tuple[_LegendLabel, ...]:
    aliases = (label,) + LEGEND_ALIASES.get(label, ())
    matches: list[_LegendLabel] = []
    for words in _legend_rows(page, plot_bbox):
        tokens: list[tuple[str, WordBox]] = []
        for word in words:
            tokens.extend(
                (token, word) for token in _normalized_tokens(word.text)
            )
        for alias in aliases:
            wanted = _normalized_tokens(alias)
            for start in range(len(tokens) - len(wanted) + 1):
                found = tuple(
                    token
                    for token, _ in tokens[start : start + len(wanted)]
                )
                if found != wanted:
                    continue
                end = start + len(wanted)
                if (
                    wanted[-1] in {"supply", "demand"}
                    and end < len(tokens)
                    and tokens[end][0] in {"less", "plus"}
                ):
                    continue
                matched_words = [word for _, word in tokens[start:end]]
                matches.append(
                    _LegendLabel(
                        x0=matched_words[0].x0,
                        center_y=sum(
                            (word.top + word.bottom) / 2.0
                            for word in matched_words
                        )
                        / len(matched_words),
                    )
                )
    return tuple(dict.fromkeys(matches))


def _legend_score(
    page: PageLayout,
    plot_bbox: tuple[float, float, float, float],
    marker: _LegendMarker,
    label: str,
) -> float:
    scores = []
    for match in _legend_label_matches(page, plot_bbox, label):
        dx = match.x0 - marker.x1
        dy = abs(match.center_y - marker.center_y)
        if 0 <= dx <= page.width * 0.25 and dy <= max(
            10.0,
            page.height * 0.015,
        ):
            scores.append(dy + dx / page.width)
    return min(scores) if scores else float("inf")


def _curve_color_candidates(
    page: PageLayout,
    plot_bbox: tuple[float, float, float, float],
    legend_colors: tuple[tuple[float, float, float], ...],
) -> tuple[tuple[float, float, float], ...]:
    plot_x0, plot_y0, plot_x1, plot_y1 = plot_bbox
    colors = []
    for path in page.paths:
        x0, y0, x1, y1 = _bbox(path)
        if (x1 - x0) / page.width < 0.02:
            continue
        if x1 < plot_x0 or x0 > plot_x1:
            continue
        if y1 < plot_y0 - page.height * 0.02:
            continue
        if y0 > plot_y1 + page.height * 0.02:
            continue
        for color in _rendered_rgbs(path):
            if any(
                dist(color, legend_color) <= SERIES_COLOR_DISTANCE
                for legend_color in legend_colors
            ):
                colors.append(color)
    return tuple(dict.fromkeys(colors))


def _minimum_color_assignment(
    legend: tuple[tuple[str, tuple[float, float, float]], ...],
    curve_colors: tuple[tuple[float, float, float], ...],
) -> tuple[tuple[str, tuple[float, float, float]], ...]:
    if len(curve_colors) < len(legend):
        raise ValueError("not enough distinct chart curve colors")
    assignments = []
    for color_order in permutations(curve_colors, len(legend)):
        distances = tuple(
            dist(legend_color, curve_color)
            for (_, legend_color), curve_color in zip(legend, color_order)
        )
        if all(distance <= SERIES_COLOR_DISTANCE for distance in distances):
            assignments.append((sum(distances), color_order))
    if not assignments:
        raise ValueError("chart curve colors could not be matched one-to-one")
    _, color_order = min(assignments, key=lambda item: item[0])
    return tuple((code, color) for (code, _), color in zip(legend, color_order))


def _detect_legend_colors(
    page: PageLayout,
    family: TemplateFamily,
    plot_bbox: tuple[float, float, float, float],
) -> tuple[tuple[str, tuple[float, float, float]], ...]:
    vocabulary = LEGEND_CODES.get(family)
    if vocabulary is None:
        raise ValueError(f"unsupported chart family: {family}")
    roles = tuple(vocabulary.items())
    markers = _legend_markers(page, plot_bbox)
    if not markers:
        raise ValueError("chart legend markers not found")

    assignments = []
    assignment_size = min(len(roles), len(markers))
    for role_order in combinations(roles, assignment_size):
        for marker_order in permutations(markers, assignment_size):
            if len({marker.path for marker in marker_order}) != assignment_size:
                continue
            scores = tuple(
                _legend_score(page, plot_bbox, marker, label)
                for (label, _), marker in zip(role_order, marker_order)
            )
            if all(isfinite(score) for score in scores):
                assignments.append((sum(scores), role_order, marker_order))
    if not assignments:
        raise ValueError("chart legend labels could not be matched to colors")
    _, role_order, marker_order = min(assignments, key=lambda item: item[0])
    marker_by_code = {
        code: marker
        for (_, code), marker in zip(role_order, marker_order)
    }
    semantic_markers = tuple(
        (code, marker.color)
        for _, code in roles
        if (marker := marker_by_code.get(code)) is not None
    )
    curve_colors = _curve_color_candidates(
        page,
        plot_bbox,
        tuple(color for _, color in semantic_markers),
    )
    return _minimum_color_assignment(semantic_markers, curve_colors)


def _matches_color(
    path: VectorPath, target: tuple[float, float, float]
) -> bool:
    return any(
        dist(color, target) <= SERIES_COLOR_DISTANCE
        for color in _rendered_rgbs(path)
    )


def _series_paths(
    page: PageLayout,
    plot_bbox: tuple[float, float, float, float],
    color: tuple[float, float, float],
) -> tuple[VectorPath, ...]:
    plot_x0, plot_y0, plot_x1, plot_y1 = plot_bbox
    matches = []
    for path in page.paths:
        if not _matches_color(path, color):
            continue
        x0, y0, x1, y1 = _bbox(path)
        if (x1 - x0) / page.width < 0.02:
            continue
        if x1 < plot_x0 or x0 > plot_x1:
            continue
        if y1 < plot_y0 - page.height * 0.02:
            continue
        if y0 > plot_y1 + page.height * 0.02:
            continue
        matches.append(path)
    if not matches:
        raise ValueError("colored chart series path not found")
    return tuple(sorted(matches, key=lambda path: _bbox(path)[0]))


def _cubic_points(
    start: tuple[float, float],
    control_1: tuple[float, float],
    control_2: tuple[float, float],
    end: tuple[float, float],
    steps: int = 8,
) -> tuple[tuple[float, float], ...]:
    points = []
    for step in range(1, steps + 1):
        t = step / steps
        inverse = 1.0 - t
        points.append(
            (
                inverse**3 * start[0]
                + 3 * inverse**2 * t * control_1[0]
                + 3 * inverse * t**2 * control_2[0]
                + t**3 * end[0],
                inverse**3 * start[1]
                + 3 * inverse**2 * t * control_1[1]
                + 3 * inverse * t**2 * control_2[1]
                + t**3 * end[1],
            )
        )
    return tuple(points)


def _flatten_path(path: VectorPath) -> tuple[tuple[tuple[float, float], ...], ...]:
    if not path.commands:
        return (path.points,)
    subpaths = []
    current_path: list[tuple[float, float]] = []
    current: tuple[float, float] | None = None
    start: tuple[float, float] | None = None
    for command in path.commands:
        operator = command.operator.casefold()
        if operator == "m":
            if current_path:
                subpaths.append(tuple(current_path))
            current = command.points[-1]
            start = current
            current_path = [current]
        elif operator == "l" and current is not None:
            current = command.points[-1]
            current_path.append(current)
        elif operator in {"c", "v", "y"} and current is not None:
            if operator == "c":
                control_1, control_2, end = command.points
            elif operator == "v":
                control_1 = current
                control_2, end = command.points
            else:
                control_1, end = command.points
                control_2 = end
            current_path.extend(
                _cubic_points(current, control_1, control_2, end)
            )
            current = end
        elif operator == "h" and current is not None and start is not None:
            if current != start:
                current_path.append(start)
            current = start
    if current_path:
        subpaths.append(tuple(current_path))
    return tuple(subpaths)


def _vertical_intersections(
    subpaths: tuple[tuple[tuple[float, float], ...], ...],
    x: float,
) -> list[float]:
    intersections = []
    epsilon = 1e-7
    for points in subpaths:
        for start, end in zip(points, points[1:]):
            low_x, high_x = sorted((start[0], end[0]))
            if x < low_x - epsilon or x > high_x + epsilon:
                continue
            delta_x = end[0] - start[0]
            if abs(delta_x) <= epsilon:
                if abs(x - start[0]) <= epsilon:
                    intersections.extend((start[1], end[1]))
                continue
            fraction = (x - start[0]) / delta_x
            intersections.append(start[1] + fraction * (end[1] - start[1]))
    intersections.sort()
    unique = []
    for value in intersections:
        if not unique or abs(value - unique[-1]) > 1e-5:
            unique.append(value)
    return unique


def _sample_series_with_gap(
    paths: tuple[VectorPath, ...],
    x: float,
    max_gap: float,
    endpoint_tolerance: float,
) -> _SampleResult:
    intersections = []
    fill_only = all(path.paints_fill and not path.paints_stroke for path in paths)
    flattened = []
    for path in paths:
        subpaths = _flatten_path(path)
        flattened.extend(subpaths)
        x0, _, x1, _ = _bbox(path)
        if x0 - 1e-5 <= x <= x1 + 1e-5:
            intersections.extend(_vertical_intersections(subpaths, x))
    if not intersections:
        vertices = [point for subpath in flattened for point in subpath]
        nearest = min(vertices, key=lambda point: abs(point[0] - x))
        if abs(nearest[0] - x) <= endpoint_tolerance:
            return _SampleResult(nearest[1])
        left = [point for point in vertices if point[0] <= x]
        right = [point for point in vertices if point[0] >= x]
        if left and right:
            left_point = max(left, key=lambda point: point[0])
            right_point = min(right, key=lambda point: point[0])
            gap = right_point[0] - left_point[0]
            if gap <= max_gap:
                if gap <= 1e-7:
                    return _SampleResult(
                        (left_point[1] + right_point[1]) / 2.0,
                        interpolated=True,
                    )
                fraction = (x - left_point[0]) / gap
                return _SampleResult(
                    left_point[1]
                    + fraction * (right_point[1] - left_point[1]),
                    interpolated=True,
                )
        raise ValueError(f"chart series has no geometry at x={x:.3f}")
    if fill_only:
        return _SampleResult((min(intersections) + max(intersections)) / 2.0)
    return _SampleResult(sum(intersections) / len(intersections))


def _has_flat_peak(values: list[float]) -> bool:
    maximum = max(values)
    maxima = [
        index for index, value in enumerate(values) if abs(value - maximum) <= 1e-6
    ]
    return len(maxima) > 1


def _has_near_flat_peak(values: list[float]) -> bool:
    maximum = max(values)
    near_maxima = [
        index
        for index, value in enumerate(values)
        if maximum - value <= NEAR_FLAT_PEAK_MW
    ]
    return (near_maxima[-1] - near_maxima[0]) * 5 > NEAR_FLAT_PEAK_MINUTES


def _stroke_centerline_with_gaps(
    paths: tuple[VectorPath, ...],
    plot_bbox: tuple[float, float, float, float],
    point_count: int = POINT_COUNT,
    allow_fall_back_tail_hold: bool = False,
) -> _CenterlineResult:
    plot_x0, _, plot_x1, _ = plot_bbox
    plot_span = plot_x1 - plot_x0
    subpaths = tuple(
        subpath for path in paths for subpath in _flatten_path(path)
    )
    if not subpaths:
        raise ValueError("stroked chart series has no category vertices")
    vertices = tuple(point for subpath in subpaths for point in subpath)
    category_width = plot_span / point_count
    endpoint_tolerance = category_width * 0.25
    buckets: dict[int, list[tuple[float, float]]] = {}
    for x, y in vertices:
        index = round((x - plot_x0) / plot_span * point_count - 0.5)
        if 0 <= index < point_count:
            buckets.setdefault(index, []).append((x, y))
    centerline = []
    interpolated_indices = []
    held_indices = []
    for index in range(point_count):
        x = plot_x0 + (index + 0.5) * category_width
        nearby_vertices = [
            y
            for vertex_x, y in buckets.get(index, ())
            if abs(vertex_x - x) <= endpoint_tolerance
        ]
        if nearby_vertices:
            centerline.append(sum(nearby_vertices) / len(nearby_vertices))
            continue
        intersections = _vertical_intersections(subpaths, x)
        if intersections:
            centerline.append(sum(intersections) / len(intersections))
            continue
        nearest = min(vertices, key=lambda point: abs(point[0] - x))
        if abs(nearest[0] - x) <= endpoint_tolerance:
            centerline.append(nearest[1])
            continue
        left = [point for point in vertices if point[0] < x]
        right = [point for point in vertices if point[0] > x]
        if (
            allow_fall_back_tail_hold
            and left
            and not right
            and index >= POINT_COUNT
        ):
            centerline.append(max(left, key=lambda point: point[0])[1])
            held_indices.append(index)
            continue
        if not left or not right:
            raise ValueError(
                "stroked chart series is missing boundary categories 0 or "
                f"{point_count - 1}"
            )
        left_point = max(left, key=lambda point: point[0])
        right_point = min(right, key=lambda point: point[0])
        fraction = (x - left_point[0]) / (right_point[0] - left_point[0])
        centerline.append(
            left_point[1]
            + fraction * (right_point[1] - left_point[1])
        )
        interpolated_indices.append(index)
    return _CenterlineResult(
        values=tuple(centerline),
        interpolated_indices=tuple(interpolated_indices),
        held_indices=tuple(held_indices),
    )


def _stroke_centerline(
    paths: tuple[VectorPath, ...],
    plot_bbox: tuple[float, float, float, float],
) -> tuple[float, ...]:
    return _stroke_centerline_with_gaps(paths, plot_bbox).values


def _series_centerline_with_gaps(
    paths: tuple[VectorPath, ...],
    plot_bbox: tuple[float, float, float, float],
    sample_xs: tuple[float, ...],
    point_count: int = POINT_COUNT,
    allow_fall_back_tail_hold: bool = False,
) -> _CenterlineResult:
    if all(path.paints_fill and not path.paints_stroke for path in paths):
        plot_span = plot_bbox[2] - plot_bbox[0]
        category_width = plot_span / point_count
        sampled = tuple(
            _sample_series_with_gap(
                paths,
                x,
                max_gap=plot_span * 0.05,
                endpoint_tolerance=category_width * 0.25,
            )
            for x in sample_xs
        )
        return _CenterlineResult(
            values=tuple(sample.value for sample in sampled),
            interpolated_indices=tuple(
                index
                for index, sample in enumerate(sampled)
                if sample.interpolated
            )
        )
    return _stroke_centerline_with_gaps(
        paths,
        plot_bbox,
        point_count,
        allow_fall_back_tail_hold=allow_fall_back_tail_hold,
    )


def _series_centerline(
    paths: tuple[VectorPath, ...],
    plot_bbox: tuple[float, float, float, float],
    sample_xs: tuple[float, ...],
) -> tuple[float, ...]:
    return _series_centerline_with_gaps(paths, plot_bbox, sample_xs).values


def _fall_back_source_point_count(
    paths_by_code: dict[str, tuple[VectorPath, ...]],
) -> int:
    """Detect whether a fall-back PDF carries 289 or 301 categories."""
    for paths in paths_by_code.values():
        unique_x = {
            round(x, 5)
            for path in paths
            for subpath in _flatten_path(path)
            for x, _ in subpath
        }
        if len(unique_x) >= 301:
            return 301
    return POINT_COUNT


def _consecutive_ranges(indices: set[int]) -> tuple[tuple[int, int], ...]:
    if not indices:
        return ()
    ranges = []
    start = previous = min(indices)
    for index in sorted(indices)[1:]:
        if index == previous + 1:
            previous = index
            continue
        ranges.append((start, previous))
        start = previous = index
    ranges.append((start, previous))
    return tuple(ranges)


def _has_daylight_saving_marker(page: PageLayout) -> bool:
    tokens = {
        token
        for word in page.words
        for token in _normalized_tokens(word.text)
    }
    return (
        {"daylight", "time", "change"} <= tokens
        and bool({"saving", "savings"} & tokens)
    )


def _gap_warnings(
    page: PageLayout,
    gap_indices_by_code: dict[str, tuple[int, ...]],
) -> tuple[str, ...]:
    if not gap_indices_by_code:
        return ()
    all_gaps = set().union(
        *(set(indices) for indices in gap_indices_by_code.values())
    )
    warnings = []
    daylight_marker = _has_daylight_saving_marker(page)
    for start, end in _consecutive_ranges(all_gaps):
        time_range = f"{_time(start * 5)}-{_time(end * 5)}"
        if daylight_marker and start <= 35 and end >= 24:
            warnings.append(
                f"daylight_saving_time_gap_interpolated:{time_range}"
            )
        else:
            warnings.append(f"chart_geometry_gap_interpolated:{time_range}")
    return tuple(warnings)


def extract_chart(
    layout: PdfLayout,
    family: TemplateFamily,
    document_sha256: str,
    performance_date: str,
) -> ChartExtraction:
    if not layout.pages:
        raise ValueError("chart extraction requires a report page")
    page = layout.pages[0]
    plot_bbox, slope, intercept, residual = _detect_plot(page)
    legend = _detect_legend_colors(page, family, plot_bbox)
    series_codes = tuple(code for code, _ in legend)
    paths_by_code = {
        code: _series_paths(page, plot_bbox, color) for code, color in legend
    }

    plot_x0, _, plot_x1, _ = plot_bbox
    plot_span = plot_x1 - plot_x0
    fall_back = _is_dst_fall_back_date(performance_date)
    source_point_count = (
        _fall_back_source_point_count(paths_by_code)
        if fall_back
        else POINT_COUNT
    )
    sample_xs = tuple(
        plot_x0 + (index + 0.5) * plot_span / source_point_count
        for index in range(source_point_count)
    )
    centerline_results = {
        code: _series_centerline_with_gaps(
            paths_by_code[code],
            plot_bbox,
            sample_xs,
            source_point_count,
            allow_fall_back_tail_hold=(
                fall_back and source_point_count == 301
            ),
        )
        for code in series_codes
    }
    centerlines = {
        code: (
            _canonicalize_fall_back_values(centerline_results[code].values)
            if fall_back
            else centerline_results[code].values
        )
        for code in series_codes
    }
    gap_indices_by_code = {
        code: (
            _canonicalize_fall_back_gap_indices(
                centerline_results[code].interpolated_indices,
                source_point_count,
            )
            if fall_back
            else centerline_results[code].interpolated_indices
        )
        for code in series_codes
    }
    any_gap_indices = set().union(
        *(set(indices) for indices in gap_indices_by_code.values())
    )
    held_indices = set().union(
        *(
            set(
                _canonicalize_fall_back_gap_indices(
                    centerline_results[code].held_indices,
                    source_point_count,
                )
            )
            for code in series_codes
        )
    )
    polylines = {
        # Preserve the source's physical elapsed-time geometry for overlays.
        code: tuple(
            zip(
                sample_xs,
                centerline_results[code].values[
                    : (
                        centerline_results[code].held_indices[0]
                        if centerline_results[code].held_indices
                        else None
                    )
                ],
            )
        )
        for code in series_codes
    }

    base_confidence = max(0.7, min(0.99, 1.0 - residual / 10.0))
    overlap_indices = set(DST_OVERLAP_INDICES) if fall_back else set()
    tail_indices = (
        set(DST_TAIL_INDICES)
        if fall_back and source_point_count == POINT_COUNT
        else set()
    )
    tail_indices.update(held_indices)

    points = []
    for index in range(POINT_COUNT):
        minute = index * 5
        values = {
            code: slope * centerlines[code][index] + intercept
            for code in series_codes
        }
        if not all(isfinite(value) for value in values.values()):
            raise ValueError("chart interpolation produced a non-finite value")
        points.append(
            ChartPoint(
                document_sha256=document_sha256,
                performance_date=performance_date,
                minute_of_day=minute,
                time_local=_time(minute),
                values_mw=values,
                method=(
                    "pdf_vector_gap_interpolation"
                    if index in any_gap_indices
                    else (
                        DST_TAIL_METHOD
                        if index in tail_indices
                        else (
                            DST_OVERLAP_METHOD
                            if index in overlap_indices
                            else "pdf_vector_digitization"
                        )
                    )
                ),
                confidence=(
                    0.0
                    if index in any_gap_indices or index in tail_indices
                    else base_confidence
                ),
            )
        )

    expected_codes = tuple(LEGEND_CODES[family].values())
    missing_codes = tuple(
        code for code in expected_codes if code not in series_codes
    )
    warnings = [f"missing_series:{code}" for code in missing_codes]
    warnings.extend(_gap_warnings(page, gap_indices_by_code))
    if fall_back:
        warnings.append(
            "daylight_saving_time_overlap_averaged:01:00-01:55"
        )
        if tail_indices:
            warnings.append(
                "daylight_saving_time_tail_imputed:23:05-24:00"
            )
    if not missing_codes:
        demand_code = (
            "demand_plus_lil_ml_exports"
            if family == TemplateFamily.EXPORTS_AWARE_V2
            else next(
                code for code in series_codes if code.endswith("demand")
            )
        )
        demand_values = [point.values_mw[demand_code] for point in points]
        if _has_flat_peak(demand_values):
            warnings.append("flat_peak_time_ambiguous")
        elif (
            family
            in {
                TemplateFamily.EXPORTS_AWARE_V2,
                TemplateFamily.MODERN_EXPORTS_V3,
            }
            and _has_near_flat_peak(demand_values)
        ):
            warnings.append("near_flat_peak_time_ambiguous")
    return ChartExtraction(
        points=tuple(points),
        series_codes=series_codes,
        plot_bbox=plot_bbox,
        polylines=polylines,
        confidence=base_confidence,
        warnings=tuple(warnings),
    )
