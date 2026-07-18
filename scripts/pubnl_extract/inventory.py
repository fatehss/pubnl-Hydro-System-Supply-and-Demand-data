from __future__ import annotations

import csv
from collections import defaultdict
from pathlib import Path

from .models import SourceOccurrence


def _source_month(filename: str) -> str:
    prefix = filename.split("__", 1)[0]
    return prefix.replace("_", "-")


def load_occurrences(source_dir: Path, inventory_csv: Path) -> list[SourceOccurrence]:
    with inventory_csv.open(newline="", encoding="utf-8") as handle:
        inventory = {row["source_file"]: row for row in csv.DictReader(handle)}
    paths = sorted(p for p in source_dir.iterdir() if p.is_file() and p.suffix.lower() == ".pdf")
    rows = []
    for path in paths:
        item = inventory[path.name]
        family = item["template_family"]
        if family.startswith("non_daily"):
            document_type = "non_daily"
        elif item["parse_ok"] == "False":
            document_type = "daily_report"
        else:
            document_type = "daily_report"
        month = _source_month(path.name)
        rows.append(SourceOccurrence(
            source_occurrence_id=path.name,
            source_month=month,
            source_page=None,
            source_url=None,
            local_filename=path.name,
            document_sha256=item["sha256"],
            document_type=document_type,
            pdf_parse_status="ok" if item["parse_ok"] == "True" else "unreadable",
        ))
    return rows


def group_occurrences_by_document(rows: list[SourceOccurrence]) -> dict[str, list[SourceOccurrence]]:
    grouped: dict[str, list[SourceOccurrence]] = defaultdict(list)
    for row in rows:
        grouped[row.document_sha256].append(row)
    return dict(grouped)


def preferred_local_path(rows: list[SourceOccurrence], source_dir: Path) -> Path:
    return source_dir / sorted(row.local_filename for row in rows)[0]
