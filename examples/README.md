# Examples

Every artifact here is real engine output, byte-for-byte. Run
`bash make-examples.sh` to regenerate them; CI does exactly that and
fails if the committed files drift by a single byte (the
determinism gate).

## The story

`sales-export.csv` is a European ERP quarterly export that
accumulates every classic defect: a UTF-8 BOM, CRLF line endings,
semicolons as the delimiter, a title/preamble row above the real
header, `1.234,56 €` amounts, `31.03.2026` dates, `yes`/`y`/`n`
booleans, `NA` and `-` nulls, a duplicate row, a repeated header row
from concatenated exports, an overlong row, an empty header column,
a constant `Source` column, a control character, a formula-injection
cell (`=cmd|' /C calc'`), and a trailing `Total` row.

`sales-export-q2.csv` is next quarter's export: same shape, new
data, but without the constant/empty columns - the replay demo.

## Artifacts, in order

| File | Produced by | Shows |
|---|---|---|
| `triage-chart.md` | `triage` (exit 4) | the 19-finding diagnosis and the pending consent codes |
| `plan-chart.md` | `plan` (exit 4) | the 17-step flight plan with tiers and resolved parameters |
| `sales-export.plan.json` | `plan` | the machine-readable plan (review it, edit it, apply it) |
| `consent-gate.md` | `apply` without `--consent` (exit 4) | the gate: every risky op listed, nothing written |
| `apply-chart.md` | `apply --consent ... --neutralize-formulas` (exit 2) | the flight: 17 ops, accounting 9 = 4 kept + 4 dropped + 1 quarantined |
| `sales-export.clean.csv` | `apply` | the discharge: comma, UTF-8, LF, slug headers, ISO dates, plain numbers, true/false, formula neutralized |
| `sales-export.quarantine.csv` | `apply` | the overlong row with its row number, reason and full cells |
| `sales-export.ledger.jsonl` | `apply` | the flight recorder: per-op state hashes, evidence, accounting |
| `verify-chart.md` | `verify --deep` (exit 0) | all five integrity checks pass, including the full hash-chain replay |
| `rewind-chart.md` | `rewind --to 0` (exit 0) | the undo: `sales-export.rewound.csv` is byte-identical to the original (checked by `cmp`) |
| `replay-chart.md` | `replay` onto the Q2 file (exit 2) | the recipe applied to the next export, with honest skips for the two vanished columns |
| `diff-chart.md` | `diff` (exit 2) | the row-level before/after review |
