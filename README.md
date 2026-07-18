# PUB NL Hydro System Supply and Demand Data

This repository contains reproducible tools and a structured export of the
Island Interconnected System Supply and Demand Status Reports published by the
Newfoundland and Labrador Board of Commissioners of Public Utilities (PUB).
The source reports are listed at
[PUB's Demand Status Reports page](http://www.pub.nl.ca/applications/IslandInterconnectedSystem/DemandStatusReports.php).

The extracted performance dates run from **2014-01-10 through 2026-07-15**.
Coverage is not continuous: 342 calendar dates in that interval are absent from
the readable daily-report corpus. The corpus alone cannot determine whether
each absence reflects non-publication, an unlisted or broken source link, or a
collection gap. Dates identify the day represented by the chart, not
necessarily the PDF filename or filing date.

## Download the data

Large files are distributed as GitHub Release assets rather than committed to
Git. Open the repository's
[Releases page](https://github.com/fatehss/pubnl-Hydro-System-Supply-and-Demand-data/releases)
and download one or both archives:

- `pubnl-structured-data-2014-2026.zip` contains the canonical JSONL datasets,
  derived hourly demand, five Excel views, inventories, review metadata, and
  documentation. This is the right download for analysis.
- `pubnl-source-pdfs-2014-2026.zip` contains all 4,493 downloaded PDFs,
  including revisions and repeated source occurrences, plus checksums. It is
  useful for provenance, re-extraction, and visual verification.

`SHA256SUMS` on the release verifies the two archives. The Git repository
contains the extraction code and tests but intentionally excludes both the
source corpus and generated outputs.

## Dataset at a glance

| Measure | Count |
|---|---:|
| Downloaded source occurrences | 4,493 PDFs |
| Distinct byte-level documents | 4,409 |
| Distinct readable daily-report versions | 4,406 |
| Logical reports marked as latest versions | 4,228 |
| Five-minute chart rows | 1,270,733 across 4,397 documents |
| Derived hourly-demand rows | 105,288 across 4,387 documents |
| Forecast rows in the Excel view | 30,124 |
| Supply-note and footnote rows in the Excel view | 63,323 |
| Manual visual-review sample | 200 documents across all five templates |

Validation records account for every distinct document: 2,525 `pass`, 1,840
`warning`, 41 `error`, 2 `non_daily`, and 1 `unreadable`. A warning does not
necessarily make the extracted tables unusable; consult
`extraction_validation.jsonl.gz` and the report-level warnings before choosing
records for an analysis.

### What “template family” means

`template_family` identifies the historical page layout detected from the
PDF's headings, fields, and geometry. It tells the parser which table columns
and graph curves the publisher's format is expected to contain. The eras are
approximate because layout is determined from the PDF body, not its filename.

| Template-family code | Approximate era | Report format |
|---|---|---|
| `early_pre_section` | Jan-Mar 2014 | Original NLH-system chart, unnumbered sections, and a five-day outlook |
| `nlh_five_day_sectioned` | Mar-Nov 2014 | Numbered NLH-system sections with a five-day outlook |
| `island_seven_day_v1` | Dec 2014-Jan 2018 | Island Interconnected System scope and a seven-day forecast |
| `exports_aware_v2` | Jan 2018-Jan 2024 | Island/export-aware layout with curves labeled for LIL/ML imports and exports |
| `modern_exports_v3` | Jan 2024-Jul 2026 | Current Island layout and modern LIL/ML export wording |

## Which files contain what

The structured archive is organized around canonical JSONL files and derived
convenience views:

| File | Grain and purpose |
|---|---|
| `data/chart_points_5min.jsonl.gz` | One estimated chart point per document and five-minute timestamp, containing the curves successfully reconstructed for that report |
| `data/reports.jsonl.gz` | One distinct readable daily PDF version, with dates, tables, peaks, forecasts, supply notes, footnotes, revision metadata, and extraction metadata |
| `data/source_occurrences.jsonl.gz` | One downloaded file/link occurrence, preserving repeated links and joins to byte-identical documents |
| `data/extraction_validation.jsonl.gz` | One terminal validation record per distinct document, including failures and non-daily files |
| `derived/hourly_demand.jsonl.gz` | Twenty-four demand summaries per eligible document, derived from the canonical five-minute chart points |
| `derived/excel/*.xlsx` | Five subject-specific workbooks for filtering and ordinary spreadsheet use |
| `metadata/pdf_structure_inventory.csv` | File-level PDF metadata, hashes, body dates, template classification, and parse status |
| `metadata/visual_review.csv` | Results of the 200-document visual verification sample |

The five-minute JSONL is the most complete graph dataset and should be the
starting point for custom time intervals, supply analyses, or adjusted-series
analyses. Excel cannot hold all five-minute rows on a single worksheet, so the
workbooks are deliberately smaller views. See
[`docs/DATA_DICTIONARY.md`](docs/DATA_DICTIONARY.md) for schemas and workbook
contents.

## Important date and time semantics

Three dates can legitimately differ:

- `performance_date` is the day represented by the 24-hour chart and is the
  correct date for chart rows and hourly summaries;
- `filed_date` is the date printed in the report's filing heading; and
- `outlook_date` is the date represented by the outlook and forecast section.

The locally added filename prefix records the PUB month page that linked the
file. Publisher filenames are not reliable logical dates. For example, a file
linked as March 29 can be filed March 30 and chart March 28; that is source
behavior, not a row-shift in the extraction.

Most charts yield 289 points from `00:00` through a plotted `24:00` endpoint.
`24:00` closes the curve and is not a twenty-fifth hour. Each hourly average,
minimum, and maximum uses the twelve points from `HH:00` through `HH:55`, so
the endpoint is excluded from hourly aggregation. Daylight-saving transitions
use explicit averaging or confidence-zero imputation flags described in
[`docs/QUALITY_AND_LIMITATIONS.md`](docs/QUALITY_AND_LIMITATIONS.md).

## How the data was extracted

The PDFs are digital and mostly tagged, but they do not contain a hidden
worksheet or a useful semantic XML time series. Their XML metadata describes
the document, while text, table borders, and chart curves are separate page
objects. The pipeline therefore:

1. inventories every source occurrence and groups only byte-identical files by
   SHA-256 while preserving every occurrence;
2. classifies five historical layout families;
3. reconstructs tables from positioned text and normalized page regions;
4. digitizes colored vector chart paths, calibrates the axes, and samples them
   at five-minute timestamps;
5. checks expected table/curve counts and compares the printed peak with the
   corresponding reconstructed curve: `nlh_system_demand` for both early NLH
   families, `demand_plus_lil_ml_exports` for `exports_aware_v2`, and
   `island_demand` for `island_seven_day_v1` and `modern_exports_v3`; and
6. generates hourly and Excel views from the canonical JSON rather than
   re-reading the PDFs.

All distinct revisions remain available. `revision.is_latest_version` is a
deterministic convenience flag, not a deletion rule. Detailed implementation,
validation, and source pitfalls are documented in
[`docs/METHODOLOGY.md`](docs/METHODOLOGY.md) and
[`docs/QUALITY_AND_LIMITATIONS.md`](docs/QUALITY_AND_LIMITATIONS.md).

## Reading the JSONL

Each line is one independent JSON object. This example streams a compressed
file without loading it into memory:

```python
import gzip
import json

with gzip.open("data/chart_points_5min.jsonl.gz", "rt", encoding="utf-8") as rows:
    for line in rows:
        point = json.loads(line)
        island_demand = point["values_mw"].get("island_demand")
```

### The eight possible graph series

Each template family expects two or four of the following publisher-labeled
curves. `values_mw` contains the curves successfully reconstructed for a
document. A missing code can mean either that the family never published that
curve or that extraction failed; compare `expected_chart_series` with
`extracted_chart_series` in `extraction_validation.jsonl.gz` before treating
absence as a source fact.

| Series code | Meaning |
|---|---|
| `nlh_system_supply` | Supply reported for the narrower NLH system in early reports |
| `nlh_system_demand` | Demand reported for the narrower NLH system in early reports |
| `island_supply` | Base Island Interconnected System supply |
| `island_demand` | Base Island Interconnected System demand |
| `supply_less_lil_ml_imports` | Curve labeled “supply less LIL/ML imports” by the 2018-2024 report family |
| `demand_plus_lil_ml_exports` | Curve labeled “demand plus LIL/ML exports” by the 2018-2024 report family |
| `supply_plus_lil_for_ml_exports` | Curve labeled “supply plus LIL for ML exports” by the modern report family |
| `demand_plus_ml_exports` | Curve labeled “demand plus ML exports” by the modern report family |

These definitions change with the report template. In particular, NLH-system
demand is not identical to Island-system demand, and an adjusted curve is not a
substitute for its base curve. The digitizer reconstructs publisher-labeled
paths as drawn; it does not independently verify the arithmetic implied by
“plus” or “less.” Keep the `demand_scope` and exact series code in all cross-era
analyses.

For a single non-duplicated report series, join on `document_sha256` and keep
reports where `revision.is_latest_version` is true. Preserve all versions for
revision studies or provenance audits.

## Reproducing the extraction

The source PDF archive must be unpacked to `data/pdfs/`. Commands are run from
the repository root:

```sh
python3 scripts/inventory_pdf_structure.py \
  --source data/pdfs \
  --output data/pdf_structure_inventory.csv \
  --workers 24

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

Use Python 3.11 or newer. Create a virtual environment and install the pinned
Python dependencies:

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r requirements.txt
```

Install Poppler with the operating system's package manager, then verify that
`pdftotext` and `pdftoppm` are on `PATH`. The inventory command uses
`pdftotext`; visual-audit rendering uses `pdftoppm`. The structured extractor's
Python dependencies are pinned in `requirements.txt`.

Excel regeneration additionally requires Node.js and
`@oai/artifact-tool`. Point the exporter to the executable and the directory
that contains the `@oai` package folder:

```sh
export PUBNL_NODE_RUNTIME="$(command -v node)"
export PUBNL_NODE_MODULES="/absolute/path/to/node_modules"
test -d "$PUBNL_NODE_MODULES/@oai/artifact-tool"
```

`NODE_PATH` can be used instead of `PUBNL_NODE_MODULES`. Availability of
`@oai/artifact-tool` can be environment-specific; users without that package
can use the five prebuilt workbooks in the structured release, and all
canonical JSON extraction remains usable without regenerating Excel.

Run the complete Python test suite before publishing regenerated data:

```sh
PYTHONPATH=scripts python3 -m unittest discover -s tests -p 'test_*.py' -v
```

Repository maintenance rules and invariants are in [`AGENTS.md`](AGENTS.md).
