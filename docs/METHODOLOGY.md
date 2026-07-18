# Methodology

## Collection and provenance

The corpus was collected from PUB's
[Demand Status Reports page](http://www.pub.nl.ca/applications/IslandInterconnectedSystem/DemandStatusReports.php)
and its linked monthly pages. Older pages use `.html` or `.htm` as well as
`.php`, so collection includes all three page styles. A locally added
`YYYY_MM__` prefix records the source month and prevents different links from
overwriting one another.

Every occurrence remains in the corpus. SHA-256 groups byte-identical files so
the expensive extraction runs once per distinct byte sequence, while
`source_occurrences.jsonl` preserves all links and stored filenames. Distinct
revisions are never deduplicated.

The final corpus has 4,493 occurrences and 4,409 distinct hashes. Two hashes are
non-daily publications and one 2022-01-07 PDF is malformed, leaving 4,406
distinct readable daily versions.

## What is inside the PDFs

The reports are digital, mostly one-page PDFs and mostly generated from an
Excel print workflow. Of 4,492 readable PDFs, 3,797 are tagged and 695 are
untagged. Tagged files can expose a structure such as
`Document -> Table -> TR -> TD -> P`, but that structure is not present across
the corpus and does not contain a native measurement dataset.

Some files contain XMP XML, but it is document metadata such as creator,
timestamps, and identifiers. Positioned XML/XHTML emitted by a PDF conversion
tool is reconstructed from glyph coordinates, not an embedded worksheet. Chart
curves, table borders, and text are separate page objects. This is why the
pipeline uses position and vector geometry instead of expecting semantic XML.

## Template classification

Stable headings and layout fingerprints classify five daily-report families:

| Family | Approximate source era | Main characteristics |
|---|---|---|
| `early_pre_section` | Jan-Mar 2014 | Original NLH chart, notes, five-day forecast, no numbered sections |
| `nlh_five_day_sectioned` | Mar-Nov 2014 | Sectioned NLH report and five-day forecast |
| `island_seven_day_v1` | Dec 2014-Jan 2018 | Island-wide supply/demand and seven-day forecast |
| `exports_aware_v2` | Jan 2018-Jan 2024 | Four-curve import/export-aware chart and fields |
| `modern_exports_v3` | Jan 2024-Jul 2026 | Current LIL/ML wording and modern outlook layout |

Major transitions are detected from report-body headings and dates, not only
from filenames. Spatial regions are normalized by page width and height because
print scaling can differ even between a baseline and its revision.

## Table and text extraction

The extractor reads positioned words, detects the family, and applies
family-specific regions and parsing rules to:

- `performance_date`, `filed_date`, and `outlook_date`;
- printed peak demand and time;
- outlook supply, generation, purchases, owned generation, imports, and peak
  forecast fields;
- five- or seven-day forecast rows, including temperature and adjusted values
  when present;
- exports-at-peak and LIL energy fields in later reports; and
- supply notes and footnotes.

Raw printed numeric tokens and complete note text remain alongside parsed
values. A field absent from a template is null rather than inferred from a
different field. Expected forecast-row and chart-series counts are specific to
the detected family. A template expects two or four curves, but the emitted
point rows contain only the paths successfully reconstructed for that document;
the validation record preserves both expected and extracted counts.

## Chart digitization

Charts are vector drawings rather than raster screenshots. The digitizer:

1. locates the plot rectangle and reads axis labels;
2. identifies colored vector paths and maps legend colors to stable series
   codes;
3. reconstructs disconnected path segments when the PDF drawing operators
   split a curve;
4. calibrates horizontal position to local time and vertical position to MW;
5. samples the reconstructed curves every five minutes; and
6. compares the printed peak with the corresponding reconstructed curve:
   `nlh_system_demand` for the two early NLH families,
   `demand_plus_lil_ml_exports` for `exports_aware_v2`, and `island_demand` for
   `island_seven_day_v1` and `modern_exports_v3`.

The series codes retain the publisher's legend labels. Adjusted curves are
reconstructed as drawn; the pipeline does not independently verify the
arithmetic implied by words such as “plus” or “less.”

Most ordinary days produce 289 canonical points from `00:00` through `24:00`.
The latter is a plotted endpoint, so it is retained in the five-minute file but
excluded from hourly averages.

The normal point method is `pdf_vector_digitization`. When vector gaps require
bridging, affected rows use `pdf_vector_gap_interpolation` and confidence 0.0.
This keeps a rectangular time grid without presenting interpolation as a
measured point.

## Daylight-saving handling

The charts use local wall-clock labels. On fall-back days, some source paths
contain 301 physical samples because `01:00` through `01:55` occurs twice. Each
pair is averaged to one canonical wall-clock row with method
`pdf_vector_dst_overlap_average`. The resulting hourly `01:00` mean equals the
mean of all 24 physical points, although `samples_used` is 12 canonical rows.

Some fall-back charts contain only 289 physical samples, or one series stops
at that length. When local `23:05` through `24:00` is unavailable, the last
measured value is held only to keep the schema rectangular. Those rows use
`pdf_vector_dst_tail_hold`, confidence 0.0, and an explicit warning.

Spring-forward gaps are interpolated only when the vector geometry lacks the
corresponding local timestamps. Interpolated rows have confidence 0.0 and a
date/time-range warning.

## Revisions and logical reports

Revision labels include `Rev1`, `Rev 1`, `Rev-1`, `Rev.1`, `Revision 1`, and
`(Revised)`, and some revisions appear only inside a PDF. Every distinct
version is extracted. The latest-version flag is derived within a logical
`(performance_date, outlook_date, demand_scope)` group by filename revision,
internal revision date, then SHA-256 for deterministic ties.

This flag supports ordinary one-version analyses, but it does not alter the
corpus. Source occurrences, baselines, revisions, and identical-link provenance
remain queryable.

## Validation and visual verification

Machine validation records:

- family-aware expected and extracted forecast-row counts;
- expected and extracted chart-series counts;
- required dates and scalar values;
- chart extraction and hourly aggregation failures;
- printed versus reconstructed peak MW and time; and
- low confidence, layout differences, and source-date conflicts.

Implemented peak error gates are 15 MW and 10 minutes. A flat curve can make a
single reconstructed peak timestamp ambiguous even when MW geometry is sound;
that condition remains a warning.

A deterministic 200-document review sample covers all five families, all known
errors, and passing/warning controls stratified by family, layout, year, and
issue signature. Reviewers compare structured tables to rendered originals and
chart traces to colored overlays. In the delivered review, all 200 structured
and table checks passed; 191 chart checks passed and 9 were not applicable
because a chart could not be extracted. This is sample validation, not a claim
that every page was manually reviewed.

## Derived outputs

Hourly demand is computed only after canonical five-minute JSON is written.
Each hour uses twelve rows from `HH:00` through `HH:55`; confidence is the
minimum of the contributing points. The `24:00` endpoint is excluded.

The five Excel workbooks are generated entirely from JSON and then reopened to
verify sheets and structure. The JSON therefore remains sufficient for custom
five-minute, hourly, daily, supply, demand, or adjusted-series analysis even if
the workbook format changes.

## Runtime and reproducibility

Use Python 3.11 or newer and install the pinned Python packages from
`requirements.txt` in a virtual environment. Poppler is a separate system
dependency: `pdftotext` must be on
`PATH` for inventory/text work and `pdftoppm` for rendered visual review.

The canonical JSON pipeline does not require the Excel runtime. Workbook
regeneration additionally needs Node.js and `@oai/artifact-tool`. The exporter
accepts `PUBNL_NODE_RUNTIME` as the Node executable and `PUBNL_NODE_MODULES` as
the directory containing `@oai/artifact-tool`; `NODE_PATH` is also searched.
That package can be available only in a provisioned environment. When it is not
available, use the verified workbooks included in the structured release and
continue to treat JSON as canonical.

The exact inventory, extraction, visual-audit, Excel, and test commands are in
the repository `README.md`. A regenerated release should record dependency
versions and must rerun the full test and validation checks.
