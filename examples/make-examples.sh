#!/usr/bin/env bash
# Regenerate every committed example artifact from the engine.
# CI replays this and fails if the committed files differ (drift gate).
set -euo pipefail
cd "$(dirname "$0")"

M="../rewind.py"

# Clean the generated artifacts first: the engine (correctly) refuses
# to clobber existing files without --force, so a replay would fail.
rm -f triage-chart.md plan-chart.md consent-gate.md apply-chart.md \
      verify-chart.md rewind-chart.md replay-chart.md diff-chart.md \
      sales-export.clean.csv sales-export.ledger.jsonl \
      sales-export.quarantine.csv sales-export.plan.json \
      sales-export.rewound.csv sales-export-q2.clean.csv \
      sales-export-q2.quarantine.csv

# run EXPECTED_EXIT cmd...  - engine exit codes are semantic, so capture
# the full console transcript (stdout + stderr) to the file named by
# $OUT and assert the exit code.
run() {
  local expect="$1"; shift
  local got=0
  python3 "$M" "$@" > "$OUT" 2>&1 || got=$?
  if [ "$got" -ne "$expect" ]; then
    echo "expected exit $expect, got $got for: $*" >&2
    exit 1
  fi
}

# ---------------------------------------------------------------- sources
# 1. A European ERP quarterly export: BOM + CRLF + semicolons, a report
#    preamble row, formatted amounts, non-ISO dates, mixed booleans,
#    duplicate rows, a formula-injection cell, a control character, a
#    null token, an empty header column, a constant column, a repeated
#    header row, an overlong row, and a trailing Total row.
printf '\xef\xbb\xbfQ1 2026 - QUARTERLY SALES REPORT (do not edit)\r\n' > sales-export.csv
{
  printf 'Region;Invoice;Amount EUR;Due Date;Active;Notes;;Source\r\n'
  printf 'West;INV-001;  1.234,56 \xe2\x82\xac ;31.03.2026;yes;ok;;ERP\r\n'
  printf 'West;INV-001;  1.234,56 \xe2\x82\xac ;31.03.2026;yes;ok;;ERP\r\n'
  printf "East;INV-002;780,50;15.04.2026;no;=cmd|' /C calc';;ERP\r\n"
  printf 'East;INV-003;999;01.05.2026;y;NA;;ERP\r\n'
  printf 'Region;Invoice;Amount EUR;Due Date;Active;Notes;;Source\r\n'
  printf 'South;INV-004;42,00;07.05.2026;n;fine;toomany;ERP;extra\r\n'
  printf 'South;INV-005;-;09.05.2026;n;ok\x01;;ERP\r\n'
  printf 'Total;;;;;;;\r\n'
} >> sales-export.csv

# 2. Next quarter's export, same shape but without the constant
#    Source column and the empty column - the replay demo shows the
#    recipe adapting with honest skips.
printf '\xef\xbb\xbfQ2 2026 - QUARTERLY SALES REPORT (do not edit)\r\n' > sales-export-q2.csv
{
  printf 'Region;Invoice;Amount EUR;Due Date;Active;Notes\r\n'
  printf 'North;INV-101;  2.500,75 \xe2\x82\xac ;30.06.2026;yes;ok\r\n'
  printf 'North;INV-102;1.100,00;15.07.2026;no;pending\r\n'
  printf 'North;INV-101;  2.500,75 \xe2\x82\xac ;30.06.2026;yes;ok\r\n'
  printf 'South;INV-103;90,25;31.07.2026;y;NA\r\n'
  printf 'Total;;;;;\r\n'
} >> sales-export-q2.csv

# ---------------------------------------------------------------- artifacts
# 1. triage: read-only diagnosis (exit 4 = consent required).
OUT=triage-chart.md   run 4 triage sales-export.csv

# 2. the flight plan, written for review (exit 4 = risky steps pending).
OUT=plan-chart.md     run 4 plan sales-export.csv \
    -o sales-export.plan.json

# 3. the consent gate: apply without --consent writes nothing (exit 4).
OUT=consent-gate.md   run 4 apply sales-export.csv --auto \
    -o sales-export.clean.csv --ledger sales-export.ledger.jsonl \
    --quarantine sales-export.quarantine.csv

# 4. the flight: full consent + formula neutralization (exit 2 = dirty,
#    now clean).
OUT=apply-chart.md    run 2 apply sales-export.csv --auto \
    --consent C02,C03,C04,C05,C06,C07,C08,C10,C13,C14,C15,C16,C17,C18,C20 \
    --neutralize-formulas \
    -o sales-export.clean.csv --ledger sales-export.ledger.jsonl \
    --quarantine sales-export.quarantine.csv --force

# 5. the inquiry: deep verify of the whole hash chain (exit 0).
OUT=verify-chart.md   run 0 verify sales-export.clean.csv \
    --ledger sales-export.ledger.jsonl --deep \
    --original sales-export.csv

# 6. turning back: rebuild the original byte for byte (exit 0).
OUT=rewind-chart.md   run 0 rewind --ledger sales-export.ledger.jsonl \
    --to 0 -o sales-export.rewound.csv

# 7. next quarter: replay the recipe, honest skips for the two columns
#    the new export no longer has (exit 2 = partial).
OUT=replay-chart.md   run 2 replay sales-export-q2.csv \
    --ledger sales-export.ledger.jsonl \
    -o sales-export-q2.clean.csv

# 8. the review: what did the cleaning remove? (exit 2 = differences).
OUT=diff-chart.md     run 2 diff sales-export.csv \
    sales-export.clean.csv

# 9. rewind correctness proof: the rewound file is byte-identical.
if ! cmp -s sales-export.csv sales-export.rewound.csv; then
  echo "rewound file differs from the original" >&2
  exit 1
fi

echo "examples regenerated"
