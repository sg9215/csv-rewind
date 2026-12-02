# Changelog

All notable changes to this project are documented here. The format
follows Keep a Changelog; the project adheres to semantic versioning.

## [1.0.0] - 2026-12-02

### Added

- Triage: read-only diagnosis of 21 defect classes (C00-C20)
  covering encoding, delimiter, structure, raggedness, headers,
  whitespace, null tokens, formatted numerics (US/EU), non-ISO
  dates, duplicates, mixed types, empty/constant columns, quoting,
  line endings, control characters, boolean vocabularies, preamble
  and trailing junk rows, repeated headers, degenerate files, and
  spreadsheet formula-injection risk.
- Plan: reviewable, ordered edit list with resolved parameters,
  SAFE/RISKY consent tiers, and a `conservative` profile that
  leaves value reinterpretation out.
- Apply: consent-gated execution (exit 4 until `--consent CODES`),
  atomic writes, accounting invariant (fails closed), quarantine
  sidecar for overlong rows, `--dry-run`, `--neutralize-formulas`
  (OWASP CSV-injection defense).
- Ledger: flight-recorder JSONL with the original's checksum, the
  load spec, per-op state hashes and evidence, and a balancing
  footer; byte-for-byte reproducible (no timestamps).
- Rewind: rebuild any earlier state from the ledger; `--to 0`
  restores the original byte for byte.
- Replay: apply the recorded recipe to a new export with honest
  skips for absent columns and safety checks that stop structural
  ops from eating clean files.
- Verify: shallow (structure, accounting, final state hash) and
  deep (full hash-chain replay) integrity checks with tamper
  detection.
- Diff: row-level multiset delta between two files.
- Selfcheck: 13 engine invariants proven on a synthetic
  worst-case file.
- Test suite: 162 tests across detection, operations, consent,
  rewind/replay/verify/diff, adversarial security (injection
  inertness, path policy, resource bounds, source scans), and
  regression pins for every bug found during development.
- CI: Python 3.10-3.13 matrix, selfcheck, and a byte-reproducible
  example replay gate.
