from __future__ import annotations

from math import isfinite
from statistics import fmean

from .models import ChartPoint, DemandScope, HourlyDemand


_DEMAND_SERIES = {
    DemandScope.NLH_SYSTEM: "nlh_system_demand",
    DemandScope.ISLAND_INTERCONNECTED: "island_demand",
}
_EXPECTED_MINUTES = tuple(range(0, 1441, 5))


def _time_local(minute: int) -> str:
    if minute == 1440:
        return "24:00"
    return f"{minute // 60:02d}:{minute % 60:02d}"


def _validate_and_sort(
    points: tuple[ChartPoint, ...],
    demand_code: str,
) -> tuple[ChartPoint, ...]:
    if not points or all(point.minute_of_day != 0 for point in points):
        raise ValueError("hour-zero sample 00:00 is required")

    documents = {point.document_sha256 for point in points}
    if len(documents) != 1:
        raise ValueError("cannot aggregate mixed documents")
    dates = {point.performance_date for point in points}
    if len(dates) != 1:
        raise ValueError("cannot aggregate mixed performance dates")

    seen: set[int] = set()
    for point in points:
        minute = point.minute_of_day
        if not isinstance(minute, int) or isinstance(minute, bool):
            raise ValueError(f"non-canonical minute {minute!r}")
        if minute < 0 or minute > 1440 or minute % 5:
            label = _time_local(minute) if 0 <= minute <= 1440 else repr(minute)
            raise ValueError(f"non-canonical minute {label}")
        if minute in seen:
            raise ValueError(f"duplicate sample at {_time_local(minute)}")
        seen.add(minute)

    missing = set(_EXPECTED_MINUTES) - seen
    if missing:
        minute = min(missing)
        if minute == 0:
            raise ValueError("hour-zero sample 00:00 is required")
        raise ValueError(f"missing canonical sample at {_time_local(minute)}")

    ordered = tuple(sorted(points, key=lambda point: point.minute_of_day))
    for point in ordered:
        if demand_code not in point.values_mw:
            raise ValueError(
                f"demand series '{demand_code}' is unavailable at "
                f"{_time_local(point.minute_of_day)}"
            )
        value = point.values_mw[demand_code]
        try:
            value_is_finite = isfinite(value)
        except (TypeError, ValueError):
            value_is_finite = False
        if not value_is_finite:
            raise ValueError(
                f"non-finite value for demand series '{demand_code}' at "
                f"{_time_local(point.minute_of_day)}"
            )
        try:
            confidence_is_finite = isfinite(point.confidence)
        except (TypeError, ValueError):
            confidence_is_finite = False
        if not confidence_is_finite:
            raise ValueError(
                "non-finite confidence at "
                f"{_time_local(point.minute_of_day)}"
            )
        if not 0.0 <= point.confidence <= 1.0:
            raise ValueError(
                "confidence outside [0, 1] at "
                f"{_time_local(point.minute_of_day)}"
            )
    return ordered


def aggregate_hourly(
    points: tuple[ChartPoint, ...],
    demand_scope: DemandScope,
) -> list[HourlyDemand]:
    """Aggregate one canonical five-minute chart into 24 scoped hourly rows."""
    try:
        demand_code = _DEMAND_SERIES[demand_scope]
    except KeyError as error:
        raise ValueError(f"unsupported demand scope: {demand_scope!r}") from error

    ordered = _validate_and_sort(points, demand_code)
    document_sha256 = ordered[0].document_sha256
    performance_date = ordered[0].performance_date
    rows = []
    for hour in range(24):
        samples = ordered[hour * 12 : (hour + 1) * 12]
        if len(samples) != 12:
            raise ValueError(
                f"hour {hour:02d} has {len(samples)} samples, expected 12"
            )
        values = [point.values_mw[demand_code] for point in samples]
        rows.append(
            HourlyDemand(
                document_sha256=document_sha256,
                performance_date=performance_date,
                demand_scope=demand_scope,
                hour_start=f"{hour:02d}:00",
                point_on_hour_mw=values[0],
                hourly_average_mw=fmean(values),
                hourly_min_mw=min(values),
                hourly_max_mw=max(values),
                samples_used=12,
                confidence=min(point.confidence for point in samples),
            )
        )
    return rows
