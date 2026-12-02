# Ledger Format (`csv-rewind/ledger@v1`)

The flight recorder. One JSON object per line, appended atomically:
a **header** record, one **op** record per applied operation, and a
**footer**. No timestamps are written anywhere - the ledger is
byte-for-byte reproducible (use git for wall-clock history), which
is what lets CI replay the committed examples and fail on drift.

## Header record (first line)

```json
{
  "schema": "csv-rewind/ledger@v1",
  "kind": "header",
  "original": {"path": "sales.csv", "sha256": "...", "bytes": 2890},
  "load": {"encoding": "utf-8-sig", "delimiter": ";"},
  "structure": {"rows_discovered": 540, "fields": 9},
  "plan_verdict": "consent-required",
  "engine_version": "1.0.0",
  "output": "sales.clean.csv"
}
```

`load` is how the original is re-parsed on rewind: the recorded
encoding and delimiter, not a re-sniff, so the reconstruction is
exact. `original.sha256` is verified before any rewind or deep
verify - a moved original can be supplied with `--original`.

## Op records (one per operation, in order)

```json
{
  "schema": "csv-rewind/ledger@v1",
  "kind": "op",
  "seq": 4,
  "op": "coerce_numeric",
  "tier": "RISKY",
  "codes": ["C06"],
  "params": {"columns": {"amount": {"style": "eu"}}},
  "skipped": false,
  "rows_in": 539, "rows_out": 539,
  "rows_dropped": 0, "rows_quarantined": 0,
  "cells_examined": 539, "cells_changed": 538,
  "state_sha256": "64aa9aed...",
  "evidence": {
    "samples": [
      {"row": 3, "col": "amount", "before": "  1.234,56 ",
       "after": "1234.56"}
    ],
    "samples_listed": 5,
    "dropped_rows": [
      {"row": 7, "reason": "duplicate of row 3 (keep-first policy)",
       "preview": ["West", "INV-001", "..."]}
    ],
    "dropped_rows_listed": 200,
    "notes": ["2 cell(s) did not parse under the resolved style ..."]
  }
}
```

- `seq` is 1-based and gapless; `read_ledger` rejects any break.
- `tier` must match the operation registry; tier drift is rejected.
- `state_sha256` is the SHA-256 of the canonical serialization
  (comma, QUOTE_MINIMAL, LF, UTF-8) of the state *after* this op -
  the hash chain that `verify --deep` re-derives by replay.
- Samples, previews and notes are control-stripped and length-capped;
  evidence listings are bounded (5 samples, 200 dropped rows).

## Footer record (last line)

```json
{
  "schema": "csv-rewind/ledger@v1",
  "kind": "footer",
  "ops_applied": 16,
  "accounting": {
    "rows_discovered": 540, "rows_kept": 536,
    "rows_dropped": 3, "rows_quarantined": 1,
    "balanced": true
  },
  "final_state_sha256": "64aa9aed...",
  "quarantine": "sales.quarantine.csv"
}
```

`rows_discovered == kept + dropped + quarantined` is the accounting
invariant; `apply` fails closed (exit 1, nothing written) if it does
not balance. Preamble/header-candidate rows discarded by
`promote_header` count as dropped, and the row that became the
header is accounted for in `rows_discovered` - see
`references/engine-design.md`.

## States and rewinding

State 0 is defined as **the original file itself**; states 1..K are
the canonical serializations after each op. `rewind --to 0` writes a
byte-identical copy of the original (checksum-verified); `--to N`
re-serializes state N. `verify` parses the output file and compares
its state hash against `final_state_sha256` (shallow), and
`--deep` replays every op from the original, comparing the whole
hash chain.

## Quarantine sidecar

`_row` (1-based data-row number), `_reason`, then the cells as they
were when the row was quarantined, under the header captured at
quarantine time (before any later column drops).
