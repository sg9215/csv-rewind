# CSV Rewind

**The undo button for data cleaning: every fix is planned, consented,
recorded in a flight-recorder ledger, and reversible. The original
file is never touched.**

[![CI](https://github.com/sg9215/csv-rewind/actions/workflows/ci.yml/badge.svg)](https://github.com/sg9215/csv-rewind/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-blue)](https://www.python.org/)
[![Dependencies](https://img.shields.io/badge/dependencies-zero-success)](https://github.com/sg9215/csv-rewind)
[![License: MIT](https://img.shields.io/badge/license-MIT-informational)](LICENSE)

Every data person knows the ritual: open a messy export, fix the
semicolons, strip the title rows, coerce the European decimals, drop
the duplicates, save - and three weeks later nobody can say exactly
what was done to the data, or undo it. One-shot cleaners (a pandas
notebook, an AI pipeline) leave no record; commercial "AI data
cleaning" tools are black boxes that mail your file somewhere and
give you back a result you cannot audit.

CSV Rewind takes the opposite position: **a cleaning step you cannot
audit or undo is a data-loss event.** It is a flight-recorder
protocol around a deterministic engine: it diagnoses 21 defect
classes, proposes a reviewable plan, refuses risky surgery until you
sign a consent form, quarantines rows instead of deleting them, and
discharges a ledger from which any earlier state can be rebuilt -
byte for byte.

```
$ python3 rewind.py triage sales-export.csv
  SOURCE      sales-export.csv - 2890 bytes, utf-8-sig, delimiter ';'
  STRUCTURE   540 rows x 9 fields (header at file row 2)
  DIAGNOSIS
   [C00] source decodes as utf-8-sig, not plain UTF-8  x1  (SAFE)
   [C01] delimiter ';'  x1  (SAFE)
   [C16] 1 preamble row(s) before the real header  x1  (RISKY)
   ...
  verdict     : CONSENT-REQUIRED
  pending     : C02 C06 C07 C08 C10 C15 C16 C17 C18  (risky ops wait for --consent)

$ python3 rewind.py apply sales-export.csv --auto --consent C02,C06,C07,C08,C10,C15,C16,C17,C18
  OPERATIONS
   transcode                SAFE    rows 540
   resniff_delimiter        SAFE    rows 540
   promote_header           RISKY   rows 540->539, 1 dropped
   ...
  ACCOUNTING - every row accounted for
   rows discovered : 540
   kept            : 536
   dropped         : 3
   quarantined     : 1   (sales-export.quarantine.csv)
   ledger balanced : YES
  LEDGER      output: sales-export.clean.csv
  LEDGER      ledger: sales-export.ledger.jsonl

$ python3 rewind.py rewind --ledger sales-export.ledger.jsonl --to 0
  REWOUND     to state 0 (the original file)
  output      : byte-identical copy of the original
```

## What makes it different

| | One-shot cleaners / AI pipelines | CSV Rewind |
|---|---|---|
| What changed | undocumented | a ledger of every operation with counts, evidence and state hashes |
| Undo | hope you kept a backup | `rewind --to N` rebuilds any state; `--to 0` is the original, byte for byte |
| Next export | redo the work | `replay NEXT.csv` applies the same recipe, honestly skipping ops whose columns vanished |
| Risky fixes | applied silently | exit 4 + an exact plan until `--consent CODES` |
| Rows removed | gone | ledger evidence with row numbers, or a quarantine sidecar - never silent deletion |
| Data survival | trust me | rows discovered == kept + dropped + quarantined, or the engine fails closed |
| CSV injection | ignored | `=cmd`-style cells are flagged (C20) and can be neutralized (OWASP defense) |
| Determinism | - | outputs and ledgers are byte-reproducible; CI replays the examples and fails on drift |
| Trust boundary | file goes to a vendor | fully offline, stdlib only, no network, no dynamic execution |

## Usage

The core loop is triage -> plan -> apply -> verify, with rewind,
replay and diff as the time-travel tools around it.

1. **`triage FILE`** - read-only diagnosis: encoding, delimiter,
   structure, ragged rows, and per-column typing (US/EU numbers,
   dates, booleans). 21 defect codes `C00`-`C20`.
2. **`plan FILE [-o PLAN]`** - the flight plan: an ordered, reviewable
   list of operations, each with tier, defect codes, resolved
   parameters and expected impact. `--profile conservative` leaves
   value reinterpretation out entirely.
3. **`apply FILE (--plan P | --auto) [--consent CODES]`** - executes
   and writes three artifacts: `FILE.clean.csv` (canonical: comma,
   UTF-8, LF, ISO dates, plain numbers, slug headers),
   `FILE.ledger.jsonl` (the flight recorder) and, when needed,
   `FILE.quarantine.csv` (overlong rows with row numbers and
   reasons). `--dry-run` executes in memory and writes nothing.
4. **`rewind --ledger L [--to N]`** - rebuilds the state after
   operation N; `--to 0` returns the original file byte for byte.
5. **`replay NEWFILE --ledger L`** - the same recipe on the next
   export. Ops whose target columns are absent are skipped and
   reported, never guessed around.
6. **`verify CLEAN --ledger L [--deep]`** - checks the accounting and
   the final state hash; `--deep` replays every operation from the
   original and compares all state hashes. Tamper anywhere and it
   exits 1.
7. **`diff A B`** - row-level delta for before/after review.

## Security model

- **The source is immutable**: new-file outputs only; writes are
  atomic (temp + rename); the engine refuses to write through the
  input, a symlink to it, a directory, or an existing file without
  `--force`.
- **Cells are data, never instructions.** Prompt-injection payloads
  are cleaned as strings and land verbatim in the output. Previews
  are control-stripped and length-capped.
- **Spreadsheet formula injection** (OWASP): cells starting with
  `= + @` (and non-numeric `-`) are flagged as C20 and can be
  neutralized with an apostrophe prefix via `--neutralize-formulas`
  - opt-in, because it changes data.
- **Resource bounds**: 20 MiB default input cap (200 MiB ceiling),
  1 MiB per field, 4096 columns, bounded evidence listings.
- **No network, no eval/exec/subprocess, zero dependencies** -
  enforced by a source-scan test and CI.

## Testing

```
python3 -m unittest discover -s tests -v   # 162 tests
python3 rewind.py selfcheck                 # 13 engine invariants
bash examples/make-examples.sh              # byte-reproducible replay
```

CI runs the matrix on Python 3.10-3.13 and replays the committed
examples, failing if the engine output drifts by a single byte.

## Known limitations (documented honestly)

- Header detection is heuristic: numeric-looking header names (wide
  year-matrix exports) are treated as data; `promote_header` is
  consent-gated and reversible.
- `C11` (quoting anomalies) is a re-serialization heuristic; `C12`
  line-ending counts are computed on raw bytes.
- Date coercion applies the *detected* format per column; genuinely
  ambiguous US/EU columns are flagged and gated on consent - the
  ledger records the exact format chosen.
- Percent values are recorded as their numeric part (`45%` -> `45`)
  with the unit noted in the ledger.
- The ledger embeds the original's path and checksum; moving the
  original requires `--original` on `rewind`/`verify --deep`.

## License

MIT - see [LICENSE](LICENSE). Contributions follow
[CONTRIBUTING.md](CONTRIBUTING.md); security issues follow
[SECURITY.md](SECURITY.md).
