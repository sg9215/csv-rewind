# Engine Design and Threat Model

## Architecture

```
bytes -> detect_encoding -> decode -> sniff_delimiter -> parse_table
      -> triage (findings + structural preview + column profiles)
      -> build_plan (ordered steps, resolved params, consent tiers)
      -> apply_plan (state machine + accounting) -> outputs
            FILE.clean.csv        canonical serialization
            FILE.ledger.jsonl     the flight recorder
            FILE.quarantine.csv   rows moved out, with reasons
```

One state model flows through everything: `{header: [names],
rows: [[cells]], row_numbers: [ints]}`. Operations are pure
deterministic functions over that state; the state after op N is a
function of `(original, ops[:N])` alone. Every artifact is derived
by re-executing that function:

- **rewind --to N** re-executes ops[:N] on the re-parsed original
  (using the ledger's recorded `load` spec, not a re-sniff).
- **replay** re-sniffs a *new* file, then re-executes the resolved
  ops with honest skips.
- **verify --deep** re-executes everything and compares the state
  hash chain recorded in the ledger.

## The structural preview

Plan-time estimates must match apply-time behavior. The plan builder
therefore simulates the exact SAFE prefix plus the structural RISKY
ops (`promote_header`, `drop_repeated_headers`, `drop_trailing_rows`,
`quarantine_ragged_rows`, and the sanitize/trim/nulls/pad sequence)
on a scratch state before profiling columns and counting duplicates.
A frozen copy of the pre-op rows is kept for the raw-defect scan
(C04/C05/C13/C20) and the ragged-row measurement - the plan must
*see* the damage the ops will repair.

Because any `apply` that actually runs has every RISKY step
consented (unconsented steps block the whole run, exit 4), the
preview - which models the fully-consented execution - is always
consistent with what runs.

## Determinism policy

- No timestamps, no randomness, no dict-order dependence; ledger and
  outputs are byte-identical across runs with the same inputs and
  paths.
- Canonical output: comma delimiter, UTF-8 without BOM, LF endings,
  `QUOTE_MINIMAL`, ISO dates, plain numbers, slug headers.
- Idempotence is a tested property: `triage` on a fully-consented
  output returns `healthy`.

## Threat model

| Threat | Mitigation |
|---|---|
| Prompt injection via cell content | Cells are data: never parsed as instructions, never interpolated into commands; previews are control-stripped and capped; injection payloads are pinned by tests landing verbatim in the output |
| CSV formula injection (OWASP) | C20 detection always on; neutralization is opt-in (`--neutralize-formulas`) because it mutates data; negative numbers are not flagged |
| Silent data loss | Accounting invariant fails closed; quarantine sidecar with row numbers; ledger evidence for every drop |
| Source corruption | Path policy: no writes through the input or symlinks to it, atomic temp+rename, clobber requires `--force`; immutability is asserted by hashing before and after every command in tests |
| Path traversal / unsafe writes | Outputs go only to explicitly named paths; directories, empty paths, and missing parent directories are refused; output/ledger/quarantine must be pairwise distinct |
| Resource exhaustion | 20 MiB default input cap (200 MiB hard ceiling via `--max-bytes`), 1 MiB per field (`csv.field_size_limit`), 4096 columns, bounded evidence; the delimiter sniffer skips over-size lines instead of crashing |
| Unsafe deserialization / RCE | stdlib only, no `eval`/`exec`/`subprocess`/dynamic imports, no shell, no network - enforced by source-scan tests |
| Secret leakage | No secrets in engine, tests or examples (pattern-scan test); the ledger records only paths, hashes and counts |
| Tampering with evidence | `verify` checks structure, accounting, and state hashes; `--deep` re-derives the whole chain; `read_ledger` rejects schema/sequence/tier drift |

## Known limitations

- Header detection (`looks_like_header`) is a heuristic; numeric
  header names (year matrices) read as data. `promote_header` is
  consent-gated, recorded, and reversible.
- C11/C12 detection are heuristics on parsed shape / raw bytes.
- Date ambiguity is surfaced and consent-gated, not resolved.
- Replay applies resolved parameters - it is a recipe, not a
  clairvoyant; absent columns produce honest skips (exit 2).
- The ledger embeds the original's path; moved originals need
  `--original`.
