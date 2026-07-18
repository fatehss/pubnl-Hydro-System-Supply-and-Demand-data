#!/usr/bin/env python3
"""Build deterministic release archives for the PubNL extraction dataset."""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import os
import shutil
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Iterable, Sequence


STRUCTURED_ARCHIVE = "pubnl-structured-data-2014-2026.zip"
SOURCE_ARCHIVE = "pubnl-source-pdfs-2014-2026.zip"
STRUCTURED_ROOT = "pubnl-structured-data-2014-2026"
SOURCE_ROOT = "pubnl-source-pdfs-2014-2026"
SOURCE_URL = (
    "http://www.pub.nl.ca/applications/IslandInterconnectedSystem/"
    "DemandStatusReports.php"
)
CHUNK_SIZE = 1024 * 1024
ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)


@dataclass(frozen=True)
class PackageOutputs:
    structured_archive: Path
    source_archive: Path
    checksum_manifest: Path


class MissingInputsError(FileNotFoundError):
    """Raised when one or more required release inputs are unavailable."""


STRUCTURED_FILES = (
    ("README.md", "README.md"),
    ("AGENTS.md", "AGENTS.md"),
    ("docs/DATA_DICTIONARY.md", "docs/DATA_DICTIONARY.md"),
    ("docs/METHODOLOGY.md", "docs/METHODOLOGY.md"),
    ("docs/QUALITY_AND_LIMITATIONS.md", "docs/QUALITY_AND_LIMITATIONS.md"),
    ("output/json/reports.jsonl", "data/reports.jsonl.gz"),
    ("output/json/source_occurrences.jsonl", "data/source_occurrences.jsonl.gz"),
    (
        "output/json/extraction_validation.jsonl",
        "data/extraction_validation.jsonl.gz",
    ),
    ("output/json/hourly_demand.jsonl", "derived/hourly_demand.jsonl.gz"),
    ("output/excel/demand_hourly.xlsx", "derived/excel/demand_hourly.xlsx"),
    (
        "output/excel/extraction_quality.xlsx",
        "derived/excel/extraction_quality.xlsx",
    ),
    ("output/excel/forecasts.xlsx", "derived/excel/forecasts.xlsx"),
    ("output/excel/report_values.xlsx", "derived/excel/report_values.xlsx"),
    ("output/excel/supply_notes.xlsx", "derived/excel/supply_notes.xlsx"),
    (
        "data/pdf_structure_inventory.csv",
        "metadata/pdf_structure_inventory.csv",
    ),
    ("output/qa/full_audit/review.csv", "metadata/visual_review.csv"),
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_archive_path(path: str) -> str:
    pure = PurePosixPath(path)
    if pure.is_absolute() or ".." in pure.parts or "\\" in path:
        raise ValueError(f"Unsafe archive member path: {path!r}")
    if not pure.parts or any(part in ("", ".") for part in pure.parts):
        raise ValueError(f"Invalid archive member path: {path!r}")
    return pure.as_posix()


def _zip_info(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(_safe_archive_path(name), date_time=ZIP_TIMESTAMP)
    info.compress_type = zipfile.ZIP_STORED
    info.create_system = 3
    info.external_attr = 0o100644 << 16
    return info


def _copy_stream(source: BinaryIO, destination: BinaryIO) -> None:
    while True:
        chunk = source.read(CHUNK_SIZE)
        if not chunk:
            return
        destination.write(chunk)


def _write_file_member(archive: zipfile.ZipFile, name: str, source_path: Path) -> None:
    with source_path.open("rb") as source, archive.open(_zip_info(name), "w") as target:
        _copy_stream(source, target)


def _write_bytes_member(archive: zipfile.ZipFile, name: str, payload: bytes) -> None:
    archive.writestr(_zip_info(name), payload)


def _gzip_deterministically(source_path: Path, destination_path: Path) -> None:
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    opener = gzip.open if source_path.suffix.lower() == ".gz" else open
    with opener(source_path, "rb") as source, destination_path.open("wb") as raw_target:
        with gzip.GzipFile(fileobj=raw_target, mode="wb", filename="", mtime=0) as target:
            _copy_stream(source, target)


def _sanitize_visual_review(source_path: Path, destination_path: Path) -> None:
    """Replace machine-local QA image paths with portable document labels."""

    destination_path.parent.mkdir(parents=True, exist_ok=True)
    with source_path.open("r", encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        fieldnames = reader.fieldnames
        required = {"document_sha256", "original_png", "overlay_png"}
        if fieldnames is None or not required.issubset(fieldnames):
            missing = sorted(required.difference(fieldnames or []))
            raise ValueError(
                "visual review CSV is missing required columns: " + ", ".join(missing)
            )
        rows = list(reader)
    for row in rows:
        document_sha256 = row["document_sha256"].strip()
        for field, filename in (
            ("original_png", "original.png"),
            ("overlay_png", "overlay.png"),
        ):
            row[field] = (
                f"{document_sha256}/{filename}"
                if document_sha256 and row[field].strip()
                else ""
            )
    with destination_path.open("w", encoding="utf-8", newline="") as destination:
        writer = csv.DictWriter(
            destination,
            fieldnames=fieldnames,
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerows(rows)


def _manifest_bytes(rows: Iterable[tuple[str, str]]) -> bytes:
    return "".join(
        f"{digest}  {_safe_archive_path(name)}\n"
        for name, digest in sorted(rows, key=lambda row: row[0])
    ).encode("utf-8")


def _find_chart_source(repo_root: Path) -> Path | None:
    plain = repo_root / "output/json/chart_points_5min.jsonl"
    compressed = repo_root / "output/json/chart_points_5min.jsonl.gz"
    if plain.is_file():
        return plain
    if compressed.is_file():
        return compressed
    return None


def _collect_pdf_sources(pdf_root: Path) -> list[tuple[str, Path]]:
    if not pdf_root.is_dir():
        return []
    rows: list[tuple[str, Path]] = []
    for source_path in pdf_root.rglob("*"):
        if not source_path.is_file() or source_path.suffix.lower() != ".pdf":
            continue
        relative = source_path.relative_to(pdf_root).as_posix()
        rows.append((_safe_archive_path(f"pdfs/{relative}"), source_path))
    return sorted(rows, key=lambda row: row[0])


def _validate_inputs(repo_root: Path) -> tuple[Path, list[tuple[str, Path]]]:
    missing = [source for source, _ in STRUCTURED_FILES if not (repo_root / source).is_file()]
    chart_source = _find_chart_source(repo_root)
    if chart_source is None:
        missing.append(
            "output/json/chart_points_5min.jsonl "
            "(or output/json/chart_points_5min.jsonl.gz)"
        )
    pdf_root = repo_root / "data/pdfs"
    pdf_sources = _collect_pdf_sources(pdf_root)
    if not pdf_root.is_dir():
        missing.append("data/pdfs")
    elif not pdf_sources:
        missing.append("data/pdfs (contains no .pdf or .PDF files)")
    if missing:
        details = "\n".join(f"  - {name}" for name in sorted(missing))
        raise MissingInputsError(f"Missing required release-package inputs:\n{details}")
    assert chart_source is not None
    return chart_source, pdf_sources


def _stage_structured_payload(
    repo_root: Path, chart_source: Path, staging_root: Path
) -> Path:
    payload_root = staging_root / STRUCTURED_ROOT
    for source_name, member_name in STRUCTURED_FILES:
        source_path = repo_root / source_name
        destination_path = payload_root / member_name
        destination_path.parent.mkdir(parents=True, exist_ok=True)
        if member_name.endswith(".jsonl.gz"):
            _gzip_deterministically(source_path, destination_path)
        elif member_name == "metadata/visual_review.csv":
            _sanitize_visual_review(source_path, destination_path)
        else:
            shutil.copyfile(source_path, destination_path)
    _gzip_deterministically(
        chart_source, payload_root / "data/chart_points_5min.jsonl.gz"
    )
    payload_files = sorted(
        (path for path in payload_root.rglob("*") if path.is_file()),
        key=lambda path: path.relative_to(payload_root).as_posix(),
    )
    manifest = _manifest_bytes(
        (
            path.relative_to(payload_root).as_posix(),
            _sha256_file(path),
        )
        for path in payload_files
    )
    (payload_root / "SHA256SUMS").write_bytes(manifest)
    return payload_root


def _build_structured_archive(payload_root: Path, destination: Path) -> None:
    files = sorted(
        (path for path in payload_root.rglob("*") if path.is_file()),
        key=lambda path: path.relative_to(payload_root).as_posix(),
    )
    with zipfile.ZipFile(destination, "w", allowZip64=True) as archive:
        for source_path in files:
            relative = source_path.relative_to(payload_root).as_posix()
            _write_file_member(
                archive, f"{STRUCTURED_ROOT}/{relative}", source_path
            )


def _source_readme() -> bytes:
    return (
        "# PubNL source PDF corpus\n\n"
        "This archive contains the source Supply and Demand Status Report PDFs "
        "used to produce the companion structured-data release. Paths under "
        "`pdfs/` preserve the local archive organization and every PDF payload "
        "is byte-identical to the downloaded file.\n\n"
        f"Source index: {SOURCE_URL}\n\n"
        "`SHA256SUMS` records one SHA-256 digest for every PDF in this archive.\n"
    ).encode("utf-8")


def _build_source_archive(
    pdf_sources: Sequence[tuple[str, Path]], destination: Path
) -> None:
    pdf_hashes = [(name, _sha256_file(source)) for name, source in pdf_sources]
    manifest = _manifest_bytes(pdf_hashes)
    with zipfile.ZipFile(destination, "w", allowZip64=True) as archive:
        members: list[tuple[str, bytes | Path]] = [
            ("README.md", _source_readme()),
            *[(name, source) for name, source in pdf_sources],
            ("SHA256SUMS", manifest),
        ]
        for relative, payload in sorted(members, key=lambda row: row[0]):
            name = f"{SOURCE_ROOT}/{relative}"
            if isinstance(payload, Path):
                _write_file_member(archive, name, payload)
            else:
                _write_bytes_member(archive, name, payload)


def build_release_packages(repo_root: Path, output_dir: Path) -> PackageOutputs:
    """Build and atomically replace both release archives and their checksums."""

    repo_root = repo_root.resolve()
    chart_source, pdf_sources = _validate_inputs(repo_root)
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".release-packages-", dir=output_dir) as tmp:
        staging_root = Path(tmp)
        payload_root = _stage_structured_payload(repo_root, chart_source, staging_root)
        staged_structured = staging_root / STRUCTURED_ARCHIVE
        staged_source = staging_root / SOURCE_ARCHIVE
        staged_manifest = staging_root / "SHA256SUMS"
        _build_structured_archive(payload_root, staged_structured)
        _build_source_archive(pdf_sources, staged_source)
        staged_manifest.write_bytes(
            _manifest_bytes(
                (
                    (STRUCTURED_ARCHIVE, _sha256_file(staged_structured)),
                    (SOURCE_ARCHIVE, _sha256_file(staged_source)),
                )
            )
        )
        final_structured = output_dir / STRUCTURED_ARCHIVE
        final_source = output_dir / SOURCE_ARCHIVE
        final_manifest = output_dir / "SHA256SUMS"
        os.replace(staged_structured, final_structured)
        os.replace(staged_source, final_source)
        os.replace(staged_manifest, final_manifest)
    return PackageOutputs(final_structured, final_source, final_manifest)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="repository root containing data, output, and reader documentation",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="destination directory (default: REPO_ROOT/dist)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    output_dir = args.output_dir or args.repo_root / "dist"
    try:
        outputs = build_release_packages(args.repo_root, output_dir)
    except (MissingInputsError, ValueError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(outputs.structured_archive)
    print(outputs.source_archive)
    print(outputs.checksum_manifest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
