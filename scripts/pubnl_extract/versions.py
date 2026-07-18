"""Logical report grouping and deterministic latest-version selection."""

from __future__ import annotations

from collections import defaultdict
from typing import Any


def _revision(report: Any) -> dict[str, Any]:
    return report["revision"] if isinstance(report, dict) else report.revision


def _document_sha256(report: Any) -> str:
    return (
        report["document_sha256"]
        if isinstance(report, dict)
        else report.document_sha256
    )


def report_key(report: Any) -> tuple[str, str, str]:
    """Return the body-date and demand-scope key for a logical report."""
    dates = report["dates"] if isinstance(report, dict) else report.dates
    scope = (
        report["demand_scope"]
        if isinstance(report, dict)
        else report.demand_scope.value
    )
    return dates["performance_date"], dates["outlook_date"], scope


def _version_key(report: Any) -> tuple[int, str, str]:
    revision = _revision(report)
    return (
        revision["filename_revision"],
        revision["internal_revision_date"] or "",
        _document_sha256(report),
    )


def mark_latest_versions(reports: list[Any]) -> list[Any]:
    """Mark each logical report's deterministic latest document in place.

    The input list, its order, and its report objects are retained. The only
    mutation is to each report's existing ``revision["is_latest_version"]``
    value; the same list is returned for convenient pipeline composition.
    Reports tied through the internal revision date use document SHA-256 as a
    stable final ordering key.
    """
    groups: dict[tuple[str, str, str], list[Any]] = defaultdict(list)
    for report in reports:
        groups[report_key(report)].append(report)

    for rows in groups.values():
        winner_sha256 = _document_sha256(max(rows, key=_version_key))
        for row in rows:
            _revision(row)["is_latest_version"] = (
                _document_sha256(row) == winner_sha256
            )

    return reports
