#!/usr/bin/env python3
"""Inventory and classify every PUB NL supply-and-demand PDF."""

from __future__ import annotations

import argparse
import csv
import hashlib
import logging
import re
import subprocess
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from pypdf import PdfReader

from pubnl_extract.families import detect_family
from pubnl_extract.scalars import parse_revision


HYPHEN_RE = re.compile(r"[\u2010-\u2015\u2212\ufe58\ufe63\uff0d]")
FILENAME_DATE_RE = re.compile(r"(20\d{2})[- _](\d{2})[- _](\d{2})")
FILED_DATE_RE = re.compile(
    r"Supply and Demand Status Report Filed\s+\w+,\s+"
    r"([A-Z][a-z]+\s+\d{1,2},\s+\d{4})",
    re.IGNORECASE,
)
PERFORMANCE_DATE_RE = re.compile(
    r"Actual 24 Hour System Performance For\s+\w+,\s+"
    r"([A-Z][a-z]+\s+\d{1,2},\s+\d{4})",
    re.IGNORECASE,
)
EARLY_TITLE_DATE_RE = re.compile(
    r"NLH System Supply and Demand\s+([A-Z][a-z]+\s+\d{1,2},\s+\d{4})",
    re.IGNORECASE,
)


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    return HYPHEN_RE.sub("-", text).replace("\u00a0", " ")


def classify_template(text: str) -> str:
    return detect_family(text).value


def parse_named_date(match: re.Match[str] | None) -> str:
    if match is None:
        return ""
    try:
        return datetime.strptime(match.group(1), "%B %d, %Y").date().isoformat()
    except ValueError:
        return ""


def extract_filename_date(filename: str) -> str:
    publisher_name = filename.split("__", 1)[-1]
    match = FILENAME_DATE_RE.search(publisher_name)
    return "-".join(match.groups()) if match else ""


def required_marker_issues(template: str, text: str) -> list[str]:
    requirements = {
        "early_pre_section": ["NLH System Supply and Demand"],
        "nlh_five_day_sectioned": ["Section 1", "Section 2", "Section 3", "Five-Day Forecast"],
        "island_seven_day_v1": ["Section 1", "Section 2", "Section 3", "Seven-Day Forecast"],
        "exports_aware_v2": ["Section 1", "Section 2", "Section 3", "Supply, Demand & Exports"],
        "modern_exports_v3": [
            "Section 1",
            "Section 2",
            "Section 3",
            "Supply, Demand & Exports",
            "Exports at Peak",
            "LIL Net Imports to Island",
        ],
    }
    return [f"missing_marker:{marker}" for marker in requirements.get(template, []) if marker not in text]


def inventory_one(path: Path, pdftotext: str) -> dict[str, object]:
    raw = path.read_bytes()
    row: dict[str, object] = {
        "source_file": path.name,
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "pdf_signature": raw.startswith(b"%PDF-"),
        "revision": parse_revision(path.name),
        "filename_date": extract_filename_date(path.name),
        "parse_ok": False,
        "text_ok": False,
        "pages": "",
        "tagged": False,
        "creator": "",
        "producer": "",
        "filed_date": "",
        "performance_date": "",
        "template_family": "unclassified",
        "validation_status": "error",
        "validation_issues": "",
    }
    issues: list[str] = []
    try:
        reader = PdfReader(path, strict=False)
        row["parse_ok"] = True
        row["pages"] = len(reader.pages)
        metadata = reader.metadata or {}
        row["creator"] = str(metadata.get("/Creator", ""))
        row["producer"] = str(metadata.get("/Producer", ""))
        row["tagged"] = "/StructTreeRoot" in reader.trailer["/Root"]
        if len(reader.pages) not in (1, 2):
            issues.append(f"unexpected_page_count:{len(reader.pages)}")
    except Exception as exc:  # the exception class is more stable than its message
        issues.append(f"pdf_parse_error:{type(exc).__name__}")

    result = subprocess.run(
        [pdftotext, "-layout", str(path), "-"],
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    text = normalize_text(result.stdout)
    if result.returncode == 0 and text.strip():
        row["text_ok"] = True
    else:
        issues.append(f"text_extract_error:{result.returncode}")

    template = classify_template(text) if text.strip() else "unclassified"
    row["template_family"] = template
    row["filed_date"] = parse_named_date(FILED_DATE_RE.search(text))
    row["performance_date"] = parse_named_date(PERFORMANCE_DATE_RE.search(text))
    if not row["performance_date"]:
        row["performance_date"] = parse_named_date(EARLY_TITLE_DATE_RE.search(text))

    if template == "unclassified":
        issues.append("unclassified_template")
    issues.extend(required_marker_issues(template, text))

    filename_date = str(row["filename_date"])
    performance_date = str(row["performance_date"])
    if filename_date and performance_date:
        delta = (
            datetime.fromisoformat(performance_date).date()
            - datetime.fromisoformat(filename_date).date()
        ).days
        if abs(delta) > 31:
            issues.append(f"large_internal_date_mismatch:{delta}")

    row["validation_issues"] = "|".join(issues)
    row["validation_status"] = "ok" if not issues else "warning"
    if not row["parse_ok"] or not row["text_ok"]:
        row["validation_status"] = "error"
    return row


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, default=Path("data/pdfs"))
    parser.add_argument("--output", type=Path, default=Path("data/pdf_structure_inventory.csv"))
    parser.add_argument("--pdftotext", default="pdftotext")
    parser.add_argument("--workers", type=int, default=24)
    args = parser.parse_args()

    paths = sorted(p for p in args.source.iterdir() if p.is_file() and p.suffix.lower() == ".pdf")
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        rows = list(pool.map(lambda path: inventory_one(path, args.pdftotext), paths))

    args.output.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = list(rows[0].keys()) if rows else []
    with args.output.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    print(f"inventoried={len(rows)} output={args.output}")


if __name__ == "__main__":
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    main()
