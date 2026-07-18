from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any


class TemplateFamily(StrEnum):
    EARLY_PRE_SECTION = "early_pre_section"
    NLH_FIVE_DAY_SECTIONED = "nlh_five_day_sectioned"
    ISLAND_SEVEN_DAY_V1 = "island_seven_day_v1"
    EXPORTS_AWARE_V2 = "exports_aware_v2"
    MODERN_EXPORTS_V3 = "modern_exports_v3"
    NON_DAILY_CORRESPONDENCE = "non_daily_correspondence"
    NON_DAILY_CHANGES = "non_daily_changes"
    UNCLASSIFIED = "unclassified"


class DemandScope(StrEnum):
    NLH_SYSTEM = "nlh_system"
    ISLAND_INTERCONNECTED = "island_interconnected"


@dataclass(frozen=True)
class RawNumber:
    raw: str
    value: float | None
    unit: str | None


@dataclass(frozen=True)
class SourceOccurrence:
    source_occurrence_id: str
    source_month: str
    source_page: str | None
    source_url: str | None
    local_filename: str
    document_sha256: str
    document_type: str
    pdf_parse_status: str


@dataclass(frozen=True)
class PeakValue:
    demand_mw: float
    time_local: str
    scope: DemandScope
    source: str


@dataclass(frozen=True)
class ForecastRow:
    forecast_date: str
    horizon_day: int
    morning_temp_c: RawNumber | None = None
    evening_temp_c: RawNumber | None = None
    morning_demand_mw: RawNumber | None = None
    evening_demand_mw: RawNumber | None = None
    daily_forecast_mw: RawNumber | None = None
    adjusted_mw: RawNumber | None = None


@dataclass(frozen=True)
class SupplyNote:
    note_id: str | None
    section_date: str | None
    event_date: str | None
    event_time: str | None
    equipment: str | None
    status: str | None
    available_mw: float | None
    rated_mw: float | None
    raw_text: str


@dataclass(frozen=True)
class ChartPoint:
    document_sha256: str
    performance_date: str
    minute_of_day: int
    time_local: str
    values_mw: dict[str, float]
    method: str
    confidence: float


@dataclass(frozen=True)
class HourlyDemand:
    document_sha256: str
    performance_date: str
    demand_scope: DemandScope
    hour_start: str
    point_on_hour_mw: float
    hourly_average_mw: float
    hourly_min_mw: float
    hourly_max_mw: float
    samples_used: int
    confidence: float


@dataclass
class ReportRecord:
    schema_version: str
    document_sha256: str
    source_filename: str
    template_family: TemplateFamily
    demand_scope: DemandScope
    revision: dict[str, Any]
    dates: dict[str, str | None]
    actual_peak: PeakValue | None
    additional_peaks: list[dict[str, Any]] = field(default_factory=list)
    outlook: dict[str, RawNumber | None] = field(default_factory=dict)
    peak_exports: dict[str, RawNumber | None] = field(default_factory=dict)
    forecast_rows: list[ForecastRow] = field(default_factory=list)
    supply_notes: list[SupplyNote] = field(default_factory=list)
    footnotes: list[str] = field(default_factory=list)
    chart: dict[str, Any] = field(default_factory=dict)
    extraction: dict[str, Any] = field(default_factory=dict)


@dataclass
class ValidationRecord:
    document_sha256: str
    status: str
    table_validation: str
    expected_forecast_rows: int | None
    extracted_forecast_rows: int | None
    expected_chart_series: int | None
    extracted_chart_series: int | None
    printed_peak_mw: float | None
    reconstructed_peak_mw: float | None
    peak_error_mw: float | None
    printed_peak_time: str | None
    reconstructed_peak_time: str | None
    visual_review: str
    issues: list[str] = field(default_factory=list)


def to_json_dict(value: Any) -> dict[str, Any]:
    return asdict(value)
