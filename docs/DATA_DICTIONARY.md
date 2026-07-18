# Data dictionary

The structured release contains canonical newline-delimited JSON, derived
views, and provenance metadata. Each JSONL line is a complete UTF-8 JSON
object. Dates use `YYYY-MM-DD`; local times use `HH:MM`; power values are MW
unless a field explicitly says MWh.

## Identifiers, versions, and nulls

`document_sha256` is the primary join key. It identifies one exact PDF byte
sequence. A source occurrence identifies one downloaded file/link; multiple
occurrences can share a hash. A logical report can have multiple distinct
revision hashes.

In `reports.jsonl.gz`, printed numeric fields generally retain all three parts:

```json
{"raw": "1 ,884", "value": 1884.0, "unit": "MW"}
```

`raw` preserves the publisher's token. `value` is `null` when the printed token
is not numeric. An entire field is `null` when that report template does not
publish the concept. Absence is not zero.

## `data/source_occurrences.jsonl.gz`

Grain: one row per downloaded source occurrence, including revisions,
byte-identical repeat links, non-daily documents, and an unreadable PDF.

| Field | Type | Meaning |
|---|---|---|
| `source_occurrence_id` | string | Stable occurrence identifier based on the stored filename |
| `source_month` | string | PUB month page associated with the occurrence, `YYYY-MM` |
| `source_page` | string or null | Source page identifier when retained |
| `source_url` | string or null | Original PDF URL when retained |
| `local_filename` | string | Filename used in the source-PDF archive |
| `document_sha256` | string | Exact document identity and join key |
| `document_type` | string | Classification such as `daily_report` or `non_daily` |
| `pdf_parse_status` | string | Inventory-level readability status |

Null source-page or URL values reflect unavailable historical crawl metadata;
the month prefix and filename still preserve the collected occurrence.

## `data/reports.jsonl.gz`

Grain: one row per distinct, readable daily-report document version. It has 16
top-level fields:

| Field | Type | Meaning |
|---|---|---|
| `schema_version` | string | Report schema version, currently `1.0` |
| `document_sha256` | string | Document join key |
| `source_filename` | string | Preferred occurrence used for extraction |
| `template_family` | string | One of the five detected report layouts |
| `demand_scope` | string | `nlh_system` or `island_interconnected` |
| `revision` | object | `filename_revision`, `internal_revision_date`, and `is_latest_version` |
| `dates` | object | Body-derived `performance_date`, `filed_date`, and `outlook_date` |
| `actual_peak` | object | Printed `demand_mw`, `time_local`, `scope`, and `source` |
| `additional_peaks` | array | Other printed actual or forecast peak objects described below |
| `outlook` | object | Reported supply, generation, purchase, import, and forecast values |
| `peak_exports` | object | Later-era exports-at-peak and LIL energy values |
| `forecast_rows` | array | Five- or seven-day forecast rows |
| `supply_notes` | array | Raw notes plus best-effort event parsing |
| `footnotes` | array | Full extracted footnote strings |
| `chart` | object | Reconstructed series, points-file reference, method, confidence, warnings, or failure metadata |
| `extraction` | object | Parser status/version, confidence, layout metadata, warnings, and optional downstream errors |

### Revision and dates

`revision.filename_revision` is the number inferred from several inconsistent
filename spellings; zero means no numbered filename revision.
`revision.internal_revision_date` is a printed revision date when one exists.
`revision.is_latest_version` is derived within a logical
`(performance_date, outlook_date, demand_scope)` group by ordering filename
revision, internal revision date, and SHA-256 as a stable tie-breaker. All
versions remain in the file.

`performance_date` belongs to the chart and five-minute rows. `filed_date`
belongs to the report heading. `outlook_date` belongs to the outlook table.
They may differ by one or more days.

### Outlook and peak fields

`outlook` can contain these numeric objects:

- `available_supply_mw`
- `generation_mw`
- `purchases_mw`
- `other_generation_mw`
- `net_imports_mw`
- `peak_forecast_mw`
- `nlh_generation_and_purchases_mw`

`peak_exports` can contain `exports_at_peak_mw` and `lil_net_imports_mwh`.
Availability varies by template family; nulls must be retained.

### Additional peaks

Every `additional_peaks` element has `kind`, `demand_mw`, `time_local`,
`scope`, and `source`. Observed `kind` values are:

| `kind` | Meaning |
|---|---|
| `actual_island` | Printed previous-day actual Island Interconnected peak; it can differ from the NLH chart peak in early reports |
| `forecast_island` | Printed Island peak forecast |
| `forecast_nlh_section_3` | Additional NLH forecast printed in Section 3 of a small early-report subset |

`time_local` can be null for a forecast that prints MW without a time. `scope`
must remain attached to the value. `source` is normally `printed` and is
`printed_section_3` for `forecast_nlh_section_3`; both identify text annotations
rather than vector-reconstructed chart estimates.

### Forecast rows

| Field | Meaning |
|---|---|
| `forecast_date` | Body-derived date of the forecast |
| `horizon_day` | One-based position in the five- or seven-day table |
| `morning_temp_c`, `evening_temp_c` | Early/later reported temperature fields where present |
| `morning_demand_mw`, `evening_demand_mw` | Early five-day demand forecasts where present |
| `daily_forecast_mw` | Later daily forecast peak where present |
| `adjusted_mw` | Publisher's adjusted forecast where present |

### Supply notes

| Field | Meaning |
|---|---|
| `note_id` | Printed note label |
| `section_date` | Date of the supply-note section |
| `event_date`, `event_time` | Best-effort parsed event date and local time |
| `equipment` | Best-effort parsed equipment name |
| `status` | Best-effort parsed state such as available or unavailable |
| `available_mw`, `rated_mw` | Parsed capacity values where stated |
| `raw_text` | Complete reconstructed note; the auditable source for interpretation |

### Chart metadata

For a successful chart, `chart` contains:

| Field | Meaning |
|---|---|
| `series_available` | Series codes successfully reconstructed for this document |
| `points_file` | Join target, normally `chart_points_5min.jsonl.gz` |
| `method` | Overall reconstruction method |
| `confidence` | Document-level chart confidence, 0.0 through 1.0 |
| `warnings` | Ordered chart warnings such as ambiguity, interpolation, or daylight-saving handling |

For a failed chart, `series_available` is empty and the object uses `status` and
`error` to preserve the terminal failure. `points_file` still names the
canonical join target even when that document contributes no point rows. The
family determines how many curves were expected; use
`extraction_validation.expected_chart_series` and
`extraction_validation.extracted_chart_series` to distinguish family absence
from reconstruction failure.

### Extraction metadata

| Field | Meaning |
|---|---|
| `status` | Report parser status, independent of the terminal document-validation status |
| `parser_version` | Parser schema/implementation version |
| `confidence` | Text/table extraction confidence |
| `warnings` | Ordered parser warnings |
| `page_count` | Number of source PDF pages |
| `layout_fingerprint` | Stable detected-layout fingerprint |
| `chart_error` | Optional chart exception summary when digitization failed |
| `hourly_error` | Optional hourly exception or unavailable-source summary |

Optional error fields explain missing derived rows without discarding table data.

## `data/chart_points_5min.jsonl.gz`

Grain: one estimated point per distinct report version and canonical five-minute
timestamp. There are seven top-level fields:

| Field | Type | Meaning |
|---|---|---|
| `document_sha256` | string | Join key to the report version |
| `performance_date` | string | Date represented by the chart |
| `minute_of_day` | integer | 0 through 1,440 in five-minute increments |
| `time_local` | string | `00:00` through the plotted endpoint `24:00` |
| `values_mw` | object | Every graph series successfully reconstructed at this timestamp |
| `method` | string | Digitization, interpolation, overlap-average, or tail-hold method |
| `confidence` | number | Point confidence from 0.0 through 1.0 |

Flattening `values_mw` produces 14 possible leaf columns: the six scalar fields
other than `values_mw` plus these eight series:

| Series code | Report era / definition |
|---|---|
| `nlh_system_supply` | Early report's narrower NLH System Supply |
| `nlh_system_demand` | Early report's narrower NLH System Demand |
| `island_supply` | Base Island Interconnected System Supply |
| `island_demand` | Base Island Interconnected System Demand |
| `supply_less_lil_ml_imports` | Base supply less LIL/ML imports in the first export-aware template |
| `demand_plus_lil_ml_exports` | Base demand plus LIL/ML exports in the first export-aware template |
| `supply_plus_lil_for_ml_exports` | Base supply plus LIL energy for ML exports in the modern template |
| `demand_plus_ml_exports` | Base demand plus ML exports in the modern template |

Each chart family expects two or four publisher-labeled curves, but
`values_mw` contains only curves successfully reconstructed for that document.
A missing code can mean that the family never published it or that extraction
failed. Check the expected/extracted counts in `extraction_validation.jsonl.gz`
before interpreting absence, and do not fill missing series by copying a
related curve. Adjusted paths are reconstructed as drawn; the arithmetic
implied by “plus” or “less” was not independently verified.

Typical `method` values are `pdf_vector_digitization`,
`pdf_vector_gap_interpolation`, `pdf_vector_dst_overlap_average`, and
`pdf_vector_dst_tail_hold`. Confidence-zero points are retained to preserve a
rectangular time grid but are explicitly unmeasured or imputed.

## `derived/hourly_demand.jsonl.gz`

Grain: 24 rows per report version with a complete base-demand series. It uses
`nlh_system_demand` for early `nlh_system` reports and `island_demand` for later
`island_interconnected` reports.

| Field | Type | Meaning |
|---|---|---|
| `document_sha256` | string | Join key to the source report version |
| `performance_date` | string | Chart date |
| `demand_scope` | string | Demand definition used for aggregation |
| `hour_start` | string | `00:00` through `23:00` |
| `point_on_hour_mw` | number | Estimated demand at exactly `HH:00` |
| `hourly_average_mw` | number | Mean of `HH:00` through `HH:55` |
| `hourly_min_mw` | number | Minimum of those twelve five-minute points |
| `hourly_max_mw` | number | Maximum of those twelve five-minute points |
| `samples_used` | integer | Normally 12 canonical chart points |
| `confidence` | number | Minimum confidence of the contributing points |

The chart endpoint `24:00` does not contribute to hour `23:00` and does not
create an additional row. No hourly rows exist when the relevant base-demand
curve cannot be reconstructed; the validation file records the reason.

## `data/extraction_validation.jsonl.gz`

Grain: one row per distinct PDF hash, including daily reports, two non-daily
files, and the unreadable source.

| Field | Meaning |
|---|---|
| `document_sha256` | Document identity |
| `status` | `pass`, `warning`, `error`, `non_daily`, or `unreadable` |
| `table_validation` | `pass`, `error`, or `not_applicable` |
| `expected_forecast_rows`, `extracted_forecast_rows` | Template-aware forecast row check |
| `expected_chart_series`, `extracted_chart_series` | Template-aware curve count check |
| `printed_peak_mw`, `reconstructed_peak_mw`, `peak_error_mw` | Printed/vector peak comparison |
| `printed_peak_time`, `reconstructed_peak_time` | Printed/vector peak-time comparison |
| `visual_review` | Extraction-time review status, not the separate sampled review CSV |
| `issues` | Ordered machine-readable issue codes |

`table_validation` is narrower than overall `status`: a chart issue does not
invalidate a successfully parsed table.

The printed-peak check is family-specific. It compares against
`nlh_system_demand` for `early_pre_section` and `nlh_five_day_sectioned`,
`demand_plus_lil_ml_exports` for `exports_aware_v2`, and `island_demand` for
`island_seven_day_v1` and `modern_exports_v3`.

## Excel workbooks

The workbooks are typed, filterable views generated from canonical JSON. They
are not an independent data source.

| Workbook | Sheets and content |
|---|---|
| `demand_hourly.xlsx` | `hourly_demand`, `daily_peaks`, `data_dictionary` |
| `report_values.xlsx` | `report_summary`, `outlook_values`, `actual_and_forecast_peaks`, `source_versions`, `data_dictionary` |
| `forecasts.xlsx` | `forecasts`, `data_dictionary` |
| `supply_notes.xlsx` | `supply_notes`, `data_dictionary` |
| `extraction_quality.xlsx` | `document_status`, `field_failures`, `chart_validation`, `visual_review_log`, `coverage_summary` |

The five-minute graph data is intentionally not placed in a workbook because
1,270,733 rows exceed Excel's 1,048,576-row worksheet limit. Successfully
reconstructed supply, demand, and adjusted curves remain available in
`chart_points_5min.jsonl.gz` and can be aggregated to any interval with explicit
series codes.

## Metadata CSV files

`metadata/pdf_structure_inventory.csv` has one row per occurrence and includes
file size, SHA-256, PDF signature, filename revision/date, parse and text status,
page/tag metadata, PDF creator/producer, body dates, template family, and
inventory validation issues.

`metadata/visual_review.csv` records the 200-document sampled review by source
file, SHA-256, family, structured-data result, chart result, table result, and
review notes. The delivered package does not include the large original/overlay
PNG set; path columns are provenance labels for those generated review
artifacts, not required inputs to the data.
