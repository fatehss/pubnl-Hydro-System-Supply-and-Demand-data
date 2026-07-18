from __future__ import annotations

from .models import TemplateFamily


def detect_family(text: str) -> TemplateFamily:
    normalized = text.replace("‐", "-").replace("–", "-")
    if "Daily Supply and Demand Report: Changes effective" in normalized:
        return TemplateFamily.NON_DAILY_CHANGES
    if (
        "BOARD OF COMMISSIONERS OF PUBLIC UTILITIES" in normalized
        and "Section 1" not in normalized
    ):
        return TemplateFamily.NON_DAILY_CORRESPONDENCE
    if "Section 1" not in normalized:
        return TemplateFamily.EARLY_PRE_SECTION
    if "Exports at Peak" in normalized and "LIL Net Imports to Island" in normalized:
        return TemplateFamily.MODERN_EXPORTS_V3
    if "Supply, Demand & Exports" in normalized:
        return TemplateFamily.EXPORTS_AWARE_V2
    if "Seven-Day Forecast" in normalized:
        return TemplateFamily.ISLAND_SEVEN_DAY_V1
    if "Five-Day Forecast" in normalized:
        return TemplateFamily.NLH_FIVE_DAY_SECTIONED
    return TemplateFamily.UNCLASSIFIED
