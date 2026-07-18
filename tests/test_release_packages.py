from __future__ import annotations

import csv
import gzip
import hashlib
import io
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path, PurePosixPath


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/build_release_packages.py"
STRUCTURED_ARCHIVE = "pubnl-structured-data-2014-2026.zip"
SOURCE_ARCHIVE = "pubnl-source-pdfs-2014-2026.zip"
STRUCTURED_ROOT = "pubnl-structured-data-2014-2026"
SOURCE_ROOT = "pubnl-source-pdfs-2014-2026"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _parse_manifest(data: bytes) -> dict[str, str]:
    rows: dict[str, str] = {}
    for line in data.decode("utf-8").splitlines():
        digest, name = line.split("  ", 1)
        rows[name] = digest
    return rows


class ReleasePackageTests(unittest.TestCase):
    def _make_repo(self, root: Path, *, compressed_chart: bool = False) -> dict[str, bytes]:
        files: dict[str, bytes] = {
            "README.md": b"# Fixture data\n",
            "AGENTS.md": b"# Repository guide\n",
            "docs/DATA_DICTIONARY.md": b"dictionary\n",
            "docs/METHODOLOGY.md": b"methods\n",
            "docs/QUALITY_AND_LIMITATIONS.md": b"limitations\n",
            "output/json/chart_points_5min.jsonl": b'{"minute":0}\n{"minute":5}\n',
            "output/json/reports.jsonl": b'{"report":1}\n',
            "output/json/source_occurrences.jsonl": b'{"source":1}\n',
            "output/json/extraction_validation.jsonl": b'{"status":"pass"}\n',
            "output/json/hourly_demand.jsonl": b'{"hour":0}\n',
            "output/excel/demand_hourly.xlsx": b"demand workbook",
            "output/excel/extraction_quality.xlsx": b"quality workbook",
            "output/excel/forecasts.xlsx": b"forecasts workbook",
            "output/excel/report_values.xlsx": b"values workbook",
            "output/excel/supply_notes.xlsx": b"notes workbook",
            "data/pdf_structure_inventory.csv": b"name,sha256\na.pdf,abc\n",
            "output/qa/full_audit/review.csv": (
                b"document_sha256,original_png,overlay_png,status,review_note\n"
                b"abc123,/Users/private/a/original.png,/tmp/private/a/overlay.png,pass,keep me\n"
                b",/Users/private/b/original.png,/tmp/private/b/overlay.png,warning,no sha\n"
            ),
            "data/pdfs/2014/a.pdf": b"%PDF-a fixture",
            "data/pdfs/2026/UPPER.PDF": b"%PDF-uppercase fixture",
        }
        if compressed_chart:
            chart = files.pop("output/json/chart_points_5min.jsonl")
            files["output/json/chart_points_5min.jsonl.gz"] = gzip.compress(
                chart, mtime=123456
            )
        for relative, payload in files.items():
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload)
        return files

    def _run(self, repo: Path, output: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--repo-root",
                str(repo),
                "--output-dir",
                str(output),
            ],
            text=True,
            capture_output=True,
            check=False,
        )

    def _assert_safe_single_root(self, names: list[str], expected_root: str) -> None:
        self.assertTrue(names)
        for name in names:
            path = PurePosixPath(name)
            self.assertFalse(path.is_absolute(), name)
            self.assertNotIn("..", path.parts, name)
            self.assertEqual(path.parts[0], expected_root, name)

    def test_builds_complete_safe_archives_with_verified_payloads(self):
        with tempfile.TemporaryDirectory() as tmp:
            temporary = Path(tmp)
            repo = temporary / "repo"
            output = temporary / "dist"
            fixture = self._make_repo(repo)

            result = self._run(repo, output)

            self.assertEqual(result.returncode, 0, result.stderr)
            structured_path = output / STRUCTURED_ARCHIVE
            source_path = output / SOURCE_ARCHIVE
            self.assertTrue(structured_path.is_file())
            self.assertTrue(source_path.is_file())
            self.assertTrue((output / "SHA256SUMS").is_file())

            with zipfile.ZipFile(structured_path) as archive:
                names = archive.namelist()
                self._assert_safe_single_root(names, STRUCTURED_ROOT)
                expected = {
                    f"{STRUCTURED_ROOT}/README.md",
                    f"{STRUCTURED_ROOT}/AGENTS.md",
                    f"{STRUCTURED_ROOT}/docs/DATA_DICTIONARY.md",
                    f"{STRUCTURED_ROOT}/docs/METHODOLOGY.md",
                    f"{STRUCTURED_ROOT}/docs/QUALITY_AND_LIMITATIONS.md",
                    f"{STRUCTURED_ROOT}/data/chart_points_5min.jsonl.gz",
                    f"{STRUCTURED_ROOT}/data/reports.jsonl.gz",
                    f"{STRUCTURED_ROOT}/data/source_occurrences.jsonl.gz",
                    f"{STRUCTURED_ROOT}/data/extraction_validation.jsonl.gz",
                    f"{STRUCTURED_ROOT}/derived/hourly_demand.jsonl.gz",
                    f"{STRUCTURED_ROOT}/derived/excel/demand_hourly.xlsx",
                    f"{STRUCTURED_ROOT}/derived/excel/extraction_quality.xlsx",
                    f"{STRUCTURED_ROOT}/derived/excel/forecasts.xlsx",
                    f"{STRUCTURED_ROOT}/derived/excel/report_values.xlsx",
                    f"{STRUCTURED_ROOT}/derived/excel/supply_notes.xlsx",
                    f"{STRUCTURED_ROOT}/metadata/pdf_structure_inventory.csv",
                    f"{STRUCTURED_ROOT}/metadata/visual_review.csv",
                    f"{STRUCTURED_ROOT}/SHA256SUMS",
                }
                self.assertEqual(set(names), expected)
                for stem, source_name in (
                    ("chart_points_5min", "chart_points_5min"),
                    ("reports", "reports"),
                    ("source_occurrences", "source_occurrences"),
                    ("extraction_validation", "extraction_validation"),
                ):
                    packed = archive.read(f"{STRUCTURED_ROOT}/data/{stem}.jsonl.gz")
                    self.assertEqual(
                        gzip.decompress(packed),
                        fixture[f"output/json/{source_name}.jsonl"],
                    )
                hourly = archive.read(f"{STRUCTURED_ROOT}/derived/hourly_demand.jsonl.gz")
                self.assertEqual(
                    gzip.decompress(hourly),
                    fixture["output/json/hourly_demand.jsonl"],
                )
                manifest_name = f"{STRUCTURED_ROOT}/SHA256SUMS"
                manifest = _parse_manifest(archive.read(manifest_name))
                expected_manifest_names = {
                    name.removeprefix(f"{STRUCTURED_ROOT}/")
                    for name in names
                    if name != manifest_name
                }
                self.assertEqual(set(manifest), expected_manifest_names)
                for relative, digest in manifest.items():
                    self.assertEqual(
                        digest, _sha256(archive.read(f"{STRUCTURED_ROOT}/{relative}"))
                    )
                review_payload = archive.read(
                    f"{STRUCTURED_ROOT}/metadata/visual_review.csv"
                )
                review_rows = list(
                    csv.DictReader(io.StringIO(review_payload.decode("utf-8")))
                )
                self.assertEqual(
                    review_rows,
                    [
                        {
                            "document_sha256": "abc123",
                            "original_png": "abc123/original.png",
                            "overlay_png": "abc123/overlay.png",
                            "status": "pass",
                            "review_note": "keep me",
                        },
                        {
                            "document_sha256": "",
                            "original_png": "",
                            "overlay_png": "",
                            "status": "warning",
                            "review_note": "no sha",
                        },
                    ],
                )
                self.assertNotIn(b"/Users/", review_payload)
                self.assertNotIn(b"private", review_payload)
                self.assertNotIn(b"/tmp/", review_payload)
                self.assertNotIn(b"\r\n", review_payload)

            with zipfile.ZipFile(source_path) as archive:
                names = archive.namelist()
                self._assert_safe_single_root(names, SOURCE_ROOT)
                self.assertEqual(
                    set(names),
                    {
                        f"{SOURCE_ROOT}/README.md",
                        f"{SOURCE_ROOT}/pdfs/2014/a.pdf",
                        f"{SOURCE_ROOT}/pdfs/2026/UPPER.PDF",
                        f"{SOURCE_ROOT}/SHA256SUMS",
                    },
                )
                self.assertEqual(
                    archive.read(f"{SOURCE_ROOT}/pdfs/2014/a.pdf"),
                    fixture["data/pdfs/2014/a.pdf"],
                )
                self.assertEqual(
                    archive.read(f"{SOURCE_ROOT}/pdfs/2026/UPPER.PDF"),
                    fixture["data/pdfs/2026/UPPER.PDF"],
                )
                source_manifest = _parse_manifest(
                    archive.read(f"{SOURCE_ROOT}/SHA256SUMS")
                )
                self.assertEqual(
                    set(source_manifest), {"pdfs/2014/a.pdf", "pdfs/2026/UPPER.PDF"}
                )
                for relative, digest in source_manifest.items():
                    self.assertEqual(
                        digest, _sha256(archive.read(f"{SOURCE_ROOT}/{relative}"))
                    )

            outer_manifest = _parse_manifest((output / "SHA256SUMS").read_bytes())
            self.assertEqual(set(outer_manifest), {STRUCTURED_ARCHIVE, SOURCE_ARCHIVE})
            self.assertEqual(
                outer_manifest[STRUCTURED_ARCHIVE],
                _sha256(structured_path.read_bytes()),
            )
            self.assertEqual(outer_manifest[SOURCE_ARCHIVE], _sha256(source_path.read_bytes()))

    def test_repeated_builds_are_byte_identical_and_replace_existing_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            temporary = Path(tmp)
            repo = temporary / "repo"
            output_a = temporary / "dist-a"
            output_b = temporary / "dist-b"
            self._make_repo(repo)
            output_b.mkdir()
            for name in (STRUCTURED_ARCHIVE, SOURCE_ARCHIVE, "SHA256SUMS"):
                (output_b / name).write_bytes(b"obsolete")

            first = self._run(repo, output_a)
            second = self._run(repo, output_b)

            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(second.returncode, 0, second.stderr)
            for name in (STRUCTURED_ARCHIVE, SOURCE_ARCHIVE, "SHA256SUMS"):
                self.assertEqual((output_a / name).read_bytes(), (output_b / name).read_bytes())
            self.assertEqual(
                sorted(path.name for path in output_b.iterdir()),
                ["SHA256SUMS", SOURCE_ARCHIVE, STRUCTURED_ARCHIVE],
            )

    def test_accepts_a_gzipped_chart_source_and_normalizes_its_gzip_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            temporary = Path(tmp)
            repo = temporary / "repo"
            output = temporary / "dist"
            fixture = self._make_repo(repo, compressed_chart=True)

            result = self._run(repo, output)

            self.assertEqual(result.returncode, 0, result.stderr)
            with zipfile.ZipFile(output / STRUCTURED_ARCHIVE) as archive:
                payload = archive.read(
                    f"{STRUCTURED_ROOT}/data/chart_points_5min.jsonl.gz"
                )
            self.assertEqual(
                gzip.decompress(payload),
                gzip.decompress(fixture["output/json/chart_points_5min.jsonl.gz"]),
            )
            self.assertEqual(payload[4:8], b"\x00\x00\x00\x00")

    def test_reports_all_missing_inputs_before_creating_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            temporary = Path(tmp)
            repo = temporary / "empty-repo"
            output = temporary / "dist"
            repo.mkdir()

            result = self._run(repo, output)

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Missing required release-package inputs", result.stderr)
            self.assertIn("README.md", result.stderr)
            self.assertIn("chart_points_5min.jsonl", result.stderr)
            self.assertIn("demand_hourly.xlsx", result.stderr)
            self.assertIn("data/pdfs", result.stderr)
            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
