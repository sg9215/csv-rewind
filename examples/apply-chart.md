  PLAN        17 operation(s) (6 SAFE, 11 RISKY)
  OPERATIONS
   transcode                SAFE   rows 9
   resniff_delimiter        SAFE   rows 9
   promote_header           RISKY  rows 9->8, 1 dropped
   drop_repeated_headers    RISKY  rows 8->7, 1 dropped
   drop_trailing_rows       RISKY  rows 7->6, 1 dropped
   sanitize_control_chars   SAFE   rows 6, 1 cells changed
   trim_cells               SAFE   rows 6, 2 cells changed
   normalize_nulls          SAFE   rows 6, 2 cells changed
   slugify_headers          SAFE   rows 6, 8 cells changed
   quarantine_ragged_rows   RISKY  rows 6->5, 1 quarantined
   coerce_numeric           RISKY  rows 5, 3 cells changed
   coerce_date              RISKY  rows 5, 5 cells changed
   coerce_bool              RISKY  rows 5, 5 cells changed
   dedupe_rows              RISKY  rows 5->4, 1 dropped
   drop_empty_columns       RISKY  rows 4
   drop_constant_columns    RISKY  rows 4
   neutralize_formulas      RISKY  rows 4, 1 cells changed
  ACCOUNTING - every row accounted for
   rows discovered : 9
   kept            : 4
   dropped         : 4
   quarantined     : 1
   ledger balanced : YES
  LEDGER       output: sales-export.clean.csv
  LEDGER       ledger: sales-export.ledger.jsonl
  LEDGER       quarantine: sales-export.quarantine.csv
