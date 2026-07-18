# Quality and limitations

## Release snapshot

The verified structured dataset covers performance dates from **2014-01-10
through 2026-07-15**.

| Measure | Count |
|---|---:|
| Source occurrences | 4,493 |
| Distinct documents | 4,409 |
| Readable daily report versions | 4,406 |
| Latest-version logical reports | 4,228 |
| Five-minute chart rows | 1,270,733 across 4,397 documents |
| Hourly demand rows | 105,288 across 4,387 documents |
| Gap-interpolated points | 192 across 14 documents |
| Zero-confidence hourly rows | 21 |

Validation status is 2,525 `pass`, 1,840 `warning`, 41 `error`, 2 `non_daily`,
and 1 `unreadable`. Status belongs to the exact `document_sha256`; revisions of
the same logical report can have different results.

## What the values represent

Printed tables and annotations are extracted from the publisher's text objects.
Five-minute chart values are estimates reconstructed from plotted vector paths;
they are not the original telemetry used to draw the report. Preserve
`method`, `confidence`, and chart warnings in derived work.

The eight series are not one continuous eight-column measurement system. Each
template expects two or four publisher-labeled curves, and definitions evolved
over time. `values_mw` includes only successfully reconstructed paths. A missing
code may reflect the template or an extraction failure, so check the
validation record's expected and extracted chart-series counts. In particular:

- early `nlh_system_demand` and later `island_demand` use different scopes;
- base supply/demand and import/export-adjusted curves answer different
  questions; and
- the two generations of adjusted-series wording must retain their exact codes.

Do not copy values between series to fill nulls, and do not combine demand
across eras without retaining `demand_scope`. The adjusted paths were
reconstructed as drawn; the arithmetic implied by their “plus” and “less”
labels was not independently verified.

## Warnings versus errors

`pass` means no validator issue or chart confidence concern was raised.
`warning` preserves usable output with a non-fatal concern, such as a
filename/body-date disagreement, unfamiliar layout fingerprint, low chart
confidence, chart ambiguity, or a flat peak whose exact timestamp cannot be
identified reliably.

`error` marks a missing required field, wrong table or series count, chart or
hourly failure, or peak disagreement outside implemented tolerances. An overall
chart error does not automatically invalidate parsed tables: check
`table_validation` separately.

All terminal validation issue-code counts are non-mutually-exclusive:

| Issue | Count |
|---|---:|
| `peak_time_error` | 21 |
| `chart_series_count` | 18 |
| `chart_extract_error:ValueError` | 9 |
| `hourly_aggregate_error:ValueError` | 9 |
| `peak_mw_error` | 2 |
| `hourly_unavailable:source_truth_missing_island_demand` | 1 |
| `filename_internal_date_conflict` | 1 |
| `non_daily:non_daily_correspondence` | 1 |
| `non_daily:non_daily_changes` | 1 |
| `unreadable:PdfLayoutError` | 1 |

Analyses that require complete curves should filter validation records, require
the needed series code, and choose a confidence threshold appropriate to the
use case. Report tables may remain usable when a curve is not.

## Date pitfalls

The filename, filing heading, chart, and outlook table may describe different
dates. Use:

- `performance_date` for chart and hourly data;
- `filed_date` for publication/filing chronology; and
- `outlook_date` for the outlook and forecast section.

The local `YYYY_MM__` prefix identifies the month page that linked the PDF, not
a report date. One publisher-misnamed file beginning `2025-01-01` internally
describes the January 1, 2026 outlook. Body-derived dates take precedence.

Across the reported range, 342 calendar dates are absent from the readable
daily-report corpus. The corpus does not prove why each date is absent or
distinguish non-publication from an unlisted/broken link or collection gap.
Confirmed source-page examples include no listed report for 2014-01-30 or
2014-04-22 and broken PUB PDF links for 2014-04-30 and 2016-06-23. A missing
date is not automatically an extraction failure.

## Time-axis and hourly pitfalls

Most chart rows include `minute_of_day=1440`, `time_local="24:00"`. That point
closes the plotted day. It is not hour 24 and does not belong in the `23:00`
average. Hourly summaries use the twelve points `HH:00` through `HH:55`.

On fall-back daylight-saving dates, repeated `01:00` points are pair-averaged
into twelve canonical wall-clock rows. On shortened source paths, the
end-of-day tail can be held with confidence 0.0. Spring-forward and geometric
gaps can also be interpolated at confidence 0.0. Use `method` and warning codes
to identify these cases; a rectangular table does not mean every point was
measured from a source path.

Hourly minimum, maximum, and average must all fall within the same hour's
five-minute base-demand values. Compare them with the report's
`performance_date`, not the filing or filename date. The validator's printed
peak comparison uses `nlh_system_demand` for both early NLH families,
`demand_plus_lil_ml_exports` for `exports_aware_v2`, and `island_demand` for
`island_seven_day_v1` and `modern_exports_v3`. Do not compare a printed peak to
a supply curve or assume that it always targets the base series used in
`hourly_demand.jsonl.gz`.

## Revisions and duplicates

There are 184 filenames with explicit revision wording, including seven Rev 2
files, plus reports whose revision is stated only internally. Revisions can
correct numbers, forecasts, equipment, and outage notes. Older versions remain
valid provenance records and are intentionally retained.

There are 53 identical-hash groups containing 137 source occurrences. These are
not duplicate extracted documents: the occurrence table preserves all links,
while extraction processes their shared bytes once. Select
`revision.is_latest_version=true` for a conventional one-version series, but
retain all versions when auditing corrections.

## Terminal source exceptions

Three distinct source documents cannot produce ordinary daily rows:

| Status | Source file | Reason |
|---|---|---|
| `non_daily` | `2014_01__NLH-IslandInterconnectedSystem-StatusReports-2014-01-10.PDF` | Board correspondence, not a daily report |
| `non_daily` | `2014_12__Daily-Supply-and-Demand-Reports-Changes-effective-December-2014.pdf` | Report-format change notice |
| `unreadable` | `2022_01__2022-01-07_NLH_Island Supply and Demand Report.pdf` | Malformed PDF trailer/xref with no usable page layout |

The two-page 2024-03-31 report is valid; a note spills onto page two. The
2024-08-28 PDF is also two pages, with a blank second page.

## Visual-review scope

The 200-document review sample contains 15 `early_pre_section`, 16
`nlh_five_day_sectioned`, 75 `island_seven_day_v1`, 66 `exports_aware_v2`, and
28 `modern_exports_v3` documents. All 200 structured and table checks passed.
Chart overlays passed for 191 documents; 9 were marked not applicable because
no chart trace was available for comparison.

Sampling gives strong evidence across templates and known failure modes, but it
does not replace source-level review for high-stakes use. The PDF archive,
SHA-256 joins, raw printed tokens, validation records, and review metadata allow
any result to be traced and checked against its original page.
