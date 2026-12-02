# Defect Taxonomy (C00-C20)

Twenty-one codes describing everything the engine detects in a messy
CSV. Codes fixed by an operation carry the tier of that operation;
`C09`, `C11` and `C19` are **report-only** (the engine refuses to
guess a fix) and never block a `healthy` verdict silently - a file
that only has report-only defects is `cleanable` with zero steps.

| Code | Defect | Tier of the fix |
|---|---|---|
| C00 | byte-order mark or non-UTF-8 encoding transcoded to UTF-8 | SAFE |
| C01 | non-comma delimiter re-serialized as comma | SAFE |
| C02 | ragged rows: short rows padded, overlong rows quarantined | SAFE / RISKY |
| C03 | duplicate or empty header names | SAFE |
| C04 | leading/trailing whitespace inside cells | SAFE |
| C05 | mixed null tokens normalized to empty cells | SAFE |
| C06 | numeric column stored with formatting (currency / thousands / percent) | RISKY |
| C07 | date column in a non-ISO format | RISKY |
| C08 | exact duplicate rows | RISKY |
| C09 | mixed types within a column | report-only |
| C10 | empty or constant columns | RISKY |
| C11 | quoting anomalies (normalized by re-serialization) | report-only |
| C12 | mixed line endings normalized to LF | SAFE |
| C13 | control characters inside cells | SAFE |
| C14 | header names not identifier-safe (slugified) | SAFE |
| C15 | boolean-ish column with mixed vocabulary | RISKY |
| C16 | preamble rows before the real header row | RISKY |
| C17 | trailing summary/junk rows | RISKY |
| C18 | repeated header rows inside the data | RISKY |
| C19 | degenerate file (header only / no data rows) | report-only |
| C20 | spreadsheet formula-injection risk (= + @ tab CR) | RISKY (opt-in fix) |

## Consent tiers

- **SAFE** - shape-preserving, fully recorded, reversible by
  construction: applied automatically.
- **RISKY** - deletes rows/columns or reinterprets values: the engine
  exits with code 4 and an exact plan until the user signs
  `--consent CODES`. The ledger records the resolved parameters of
  every consented op (e.g. the exact date format used), so the
  decision is auditable after the fact.

## Detection notes worth knowing

- **Numeric styles** are voted per column over US (`1,234.56`),
  EU (`1.234,56`) and plain styles; a style only proposes coercion
  when there is actual decoration (currency, thousands, percent,
  parentheses) or the EU style is detected - plain dot-decimal
  numbers are already canonical and never re-coerced.
- **Date ambiguity**: a column whose values parse completely under
  both `%d/%m/%Y` and `%m/%d/%Y` (e.g. `01/02/2026`) is flagged
  `date_ambiguous` in the report. The plan still proposes the
  detected format, but the consent gate is where the user decides;
  the ledger records the format actually applied.
- **Constants need repetition**: a column with a single non-null
  value is *not* constant (otherwise one-row files would lose every
  column).
- **Booleans need two distinct values** and a non-canonical
  vocabulary: an all-`true`/`false` column is already clean.
- **C13 and NUL bytes**: NUL (`0x00`) bytes are stripped at load
  time on every Python version (the 3.10 csv reader rejects them
  outright) and counted in the C13 finding, so the removal is always
  visible; all other control characters survive parsing and are
  stripped by the sanitize operation with per-cell evidence.
- **C20 formula starters** are `=`, `+`, `@`, tab, CR, and a leading
  `-` that is not part of a number (negative numbers are fine).
  Detection always runs; the neutralization op is opt-in via
  `--neutralize-formulas` because it changes data.
- **C16/C17/C18** are detected on the structural preview - the data
  as the earlier structural ops leave it - so a repeated header row
  does not poison the numeric vote of the column it lands in.
