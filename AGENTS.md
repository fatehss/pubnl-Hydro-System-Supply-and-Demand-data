# Repository maintenance guide

This repository extracts structured data from PUB Newfoundland and Labrador's
Island Interconnected System Supply and Demand Status Reports. The canonical
source page is:

`http://www.pub.nl.ca/applications/IslandInterconnectedSystem/DemandStatusReports.php`

These rules apply to human maintainers and automated coding agents.

## Source-of-truth hierarchy

1. The original bytes in `data/pdfs/` are the evidentiary source. Preserve
   every downloaded occurrence, including revisions and byte-identical links.
2. `data/pdf_structure_inventory.csv` is the file/hash inventory and the join
   between source filenames and distinct documents.
3. `output/json/reports.jsonl`, `chart_points_5min.jsonl`,
   `source_occurrences.jsonl`, and `extraction_validation.jsonl` are the
   canonical structured outputs of the PDF extraction.
4. `output/json/hourly_demand.jsonl` and `output/excel/*.xlsx` are derived
   views. Regenerate them from canonical JSON; do not edit them manually.
5. Release archives in `dist/` are delivery artifacts, never an alternative
   source of truth.

The distributed release compresses JSONL files with gzip and places the hourly
file under `derived/`. Local extraction output may remain uncompressed while it
is being validated.

## Invariants

- Never select only one PDF per filename date. Extract every distinct SHA-256
  and preserve every source occurrence.
- Never overwrite an older revision. Use `revision.is_latest_version` as a
  filter only when an analysis calls for one logical version.
- Join datasets with `document_sha256`, not a filename or date alone.
- Keep `performance_date`, `filed_date`, and `outlook_date` separate.
- Keep `demand_scope`; `nlh_system` and `island_interconnected` are not
  interchangeable.
- Keep exact graph series codes. Base and import/export-adjusted curves are not
  interchangeable and must not be algebraically inferred when absent.
- Treat vector-digitized chart numbers as estimates and retain `method`,
  `confidence`, and warnings.
- Preserve raw printed numeric tokens and note text in `reports.jsonl`.
- Keep terminal `error`, `non_daily`, and `unreadable` records. Nothing may
  disappear silently from `extraction_validation.jsonl`.
- The chart's `24:00` endpoint is not a twenty-fifth hourly bin. Hourly
  aggregates use `HH:00` through `HH:55` only.
- Output generation must be deterministic for identical inputs. Sort records,
  use stable serialization, and write canonical files atomically.

## Generated and local-only paths

These paths are intentionally excluded from Git and may be large:

- `data/pdfs/` — original PDF corpus, distributed as a release archive;
- `output/` — generated JSON, workbooks, and visual-QA artifacts;
- `dist/` — final release archives and checksums;
- `tmp/` — resumable extraction work and scratch artifacts;
- virtual environments, caches, rendered page images, and editor files.

Do not commit source PDFs, generated JSONL, workbooks, QA PNGs, ZIP archives,
dependency trees, or runtime caches. Before deleting local generated files,
verify that the release archive is complete and its SHA-256 matches the
published checksum.

## Standard commands

Run from the repository root. Rebuild the inventory after the corpus changes:

```sh
python3 scripts/inventory_pdf_structure.py \
  --source data/pdfs \
  --output data/pdf_structure_inventory.csv \
  --workers 24
```

Run full extraction, deterministic visual sampling, and derived Excel export:

```sh
python3 scripts/extract_pubnl.py \
  --source data/pdfs \
  --inventory data/pdf_structure_inventory.csv \
  --output output/json \
  --work tmp/pubnl-extraction \
  --workers 16

python3 scripts/generate_pubnl_audit.py \
  --source data/pdfs \
  --inventory data/pdf_structure_inventory.csv \
  --json output/json \
  --output output/qa/full_audit \
  --per-family 10 \
  --seed 20260716 \
  --max-sources 200

python3 scripts/export_pubnl_excel.py \
  --json output/json \
  --output output/excel
```

Run all Python tests after code or schema changes:

```sh
PYTHONPATH=scripts python3 -m unittest discover -s tests -p 'test_*.py' -v
```

For a parser change, add or update a focused fixture and test first, run that
test, then run the complete suite. Rebuild all downstream JSON, QA, and Excel
artifacts because they share `document_sha256` and schema assumptions.

## Release checks

Before publishing a release:

1. Confirm source-occurrence, distinct-document, report, chart, and hourly row
   counts against the previous release and explain any change.
2. Confirm every distinct inventory hash has exactly one terminal validation
   record.
3. Run the complete test suite.
4. Visually compare selected original pages with chart overlays and extracted
   tables across all five template families; include every known error in the
   review sample.
5. Reopen all Excel workbooks and check their sheet names, row counts, types,
   formulas, and filters.
6. Inspect archive member paths, verify internal and external SHA-256 files,
   and test both archives from a clean temporary directory.
7. Confirm Git contains no PDF, generated output, archive, credential, absolute
   local path, or private process note.

Schema definitions are in `docs/DATA_DICTIONARY.md`; extraction details and
known limitations are in `docs/METHODOLOGY.md` and
`docs/QUALITY_AND_LIMITATIONS.md`.
