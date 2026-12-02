# Operation Catalog

Nineteen operations. Each is a pure, deterministic function
`state x params -> state` (plus an outcome with counts and evidence),
which is what makes rewind and replay exact: state after op N is a
function of (original, ops[:N]) - nothing else.

Execution order is fixed by the plan builder:

```
transcode, resniff_delimiter, promote_header, drop_repeated_headers,
drop_trailing_rows, normalize_newlines, sanitize_control_chars,
trim_cells, normalize_nulls, slugify_headers, pad_short_rows,
quarantine_ragged_rows, coerce_numeric, coerce_date, coerce_bool,
dedupe_rows, drop_empty_columns, drop_constant_columns,
neutralize_formulas
```

| Op | Tier | Codes | Semantics |
|---|---|---|---|
| `transcode` | SAFE | C00 | record the load encoding; output is UTF-8 without BOM. On replay: skipped when the new file is already UTF-8 |
| `resniff_delimiter` | SAFE | C01 | record the sniffed delimiter; output is comma. On replay: skipped when already comma |
| `promote_header` | RISKY | C16 | drop preamble rows, promote row `row_index` to header. Refuses (records "skipped") when the current header already looks like a header - the replay safety check that stops the recipe from eating a clean file's real header |
| `drop_repeated_headers` | RISKY | C18 | drop rows equal to the header (stripped comparison). Predicate-based: re-detected on replay |
| `drop_trailing_rows` | RISKY | C17 | drop summary/junk rows from the tail (`total`, `sum`, ... prefixes, then near-empty continuation). Predicate-based: re-detected on replay |
| `normalize_newlines` | SAFE | C12 | re-serialize with LF (recording the raw CRLF/LF/CR counts as evidence) |
| `sanitize_control_chars` | SAFE | C13 | strip C0 controls and 0x7F from cells |
| `trim_cells` | SAFE | C04 | strip outer whitespace per cell |
| `normalize_nulls` | SAFE | C05 | map null tokens (`NA`, `N/A`, `null`, `NaN`, `-`, ...) to empty cells; token set is resolved in params |
| `slugify_headers` | SAFE | C03, C14 | rename headers to snake_case identifiers, dedupe with `_2` suffixes; the full rename map is recorded in the ledger |
| `pad_short_rows` | SAFE | C02 | pad short rows with empty cells to header width |
| `quarantine_ragged_rows` | RISKY | C02 | move overlong rows to the quarantine sidecar with row number and reason - never truncated |
| `coerce_numeric` | RISKY | C06 | rewrite decorated numerics as plain numbers under the resolved US/EU style: currency symbols, thousands separators, percents (`45%` -> `45`, unit noted), parenthesized negatives. Per-cell failures are left unchanged and counted |
| `coerce_date` | RISKY | C07 | rewrite dates as ISO 8601 using the resolved per-column format. Per-cell failures left unchanged and counted |
| `coerce_bool` | RISKY | C15 | map `yes/no/y/n/1/0/t/f` to `true`/`false` |
| `dedupe_rows` | RISKY | C08 | drop exact duplicate rows, keep-first; each drop records which row it duplicates |
| `drop_empty_columns` | RISKY | C10 | drop columns with no non-null values |
| `drop_constant_columns` | RISKY | C10 | drop columns holding a single repeated value |
| `neutralize_formulas` | RISKY | C20 | prefix formula-risky cells with `'` (OWASP CSV-injection defense); opt-in |

## Resolved parameters

Plan parameters are *resolved* - they name concrete columns (using
post-slugify header names), concrete styles and concrete formats - so
the ledger is a complete recipe, not a reference to a heuristic.

## Replay semantics

- Load ops (`transcode`, `resniff_delimiter`) are re-evaluated
  against the new file: skipped with a note when it is already
  canonical.
- Predicate ops (`drop_repeated_headers`, `drop_trailing_rows`,
  `dedupe_rows`) re-detect their targets on the new data.
- Parameter ops (`coerce_*`, `drop_*_columns`) apply their resolved
  parameters; when a target column is absent the op is **skipped and
  reported**, never guessed around. Per-cell coercion failures are
  left unchanged and counted.
- `promote_header` validates its safety preconditions; a new file
  without a preamble is left untouched.

This honesty has a price documented in the README: a replay is a
recipe, not a clairvoyant - the report always states what was
skipped.
