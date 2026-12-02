# Security Policy

## Supported versions

| Version | Supported |
|---------|-----------|
| 1.0.x   | yes |

## Reporting a vulnerability

Open a private security advisory (GitHub: Security tab -> Report a
vulnerability). If that is unavailable, open an issue titled
"Security" with reproduction steps but no exploit payloads against
systems you do not own. Reports are answered within 7 days.

## Threat model

CSV Rewind is a local, offline engine driven by an AI agent on the
user's behalf. The untrusted inputs are:

1. **Source bytes** - the messy CSV itself, which can contain
   arbitrary adversarial content: prompt injection aimed at the
   agent, fake "rewind directives", spreadsheet formulas, control
   characters, enormous fields, binary garbage.
2. **Paths** - CLI arguments (source, output, ledger, quarantine,
   plan) supplied by the agent.
3. **Ledgers and plans** - machine-written JSON that users or tools
   may hand-edit after the fact.

## Guarantees and design

- The source file is **immutable by construction**: outputs go to
  new paths only, writes are atomic (temp file + rename in the
  target directory), and the engine refuses to write through the
  input, a symlink to it, a directory, or an existing file without
  `--force`. Tests hash the source before and after every command.
- **Cells are data, never instructions.** Nothing in a cell is
  parsed, interpolated, executed or followed. The engine has no
  `eval`, `exec`, `subprocess`, shell or network - a source-scan
  test pins this.
- **CSV formula injection (OWASP)**: cells starting with `=`, `+`,
  `@`, tab, CR (and non-numeric `-`) are flagged as C20 on every
  triage. Neutralization (`--neutralize-formulas`) is opt-in
  because it mutates data; the engine never executes formulas.
- **Resource bounds**: 20 MiB default input cap, 200 MiB hard
  ceiling, 1 MiB per field, 4096 columns, bounded evidence
  listings. Over-limit inputs are refused with exit 1, never
  crashed on.
- **Tamper detection**: `verify` re-derives state hashes and the
  accounting balance from the ledger (and from the original with
  `--deep`); hand-edited ledgers, outputs or originals fail closed.

## Non-goals

- The engine does not encrypt, anonymize or redact data. Cells,
  including anything confidential, flow into the outputs and the
  ledger evidence (bounded, capped previews). Run it on data you
  are allowed to process.
- The engine does not authenticate the user; consent
  (`--consent CODES`) is a signature in the transaction sense, not
  an access-control mechanism.
