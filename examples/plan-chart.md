  PLAN        16 operation(s), profile standard, verdict consent-required
    1. transcode                SAFE   [C00] count 1
        source decodes as utf-8-sig, not plain UTF-8
    2. resniff_delimiter        SAFE   [C01] count 1
        delimiter ';'
    3. promote_header           RISKY  [C16] rows 1
        1 preamble row(s) before the real header
    4. drop_repeated_headers    RISKY  [C18] rows 1
        repeated header rows inside the data
    5. drop_trailing_rows       RISKY  [C17] rows 1
        trailing summary/junk rows
    6. sanitize_control_chars   SAFE   [C13] cells 1
        cells containing control characters
    7. trim_cells               SAFE   [C04] cells 2
        cells with outer whitespace
    8. normalize_nulls          SAFE   [C05] cells 2
        non-empty null tokens
    9. slugify_headers          SAFE   [C03/C14] columns 8
        empty header names
   10. quarantine_ragged_rows   RISKY  [C02] rows 1
        1 row(s) have extra fields - quarantined, never cut
   11. coerce_numeric           RISKY  [C06] cells 4, columns ['amount_eur']
        formatted numerics (currency / thousands / percent) rewritten as plain numbe
   12. coerce_date              RISKY  [C07] cells 1, columns ['due_date']
        dates rewritten as ISO 8601 using the detected format
   13. coerce_bool              RISKY  [C15] columns ['active']
        boolean vocabulary mapped to true/false
   14. dedupe_rows              RISKY  [C08] rows 1
        exact duplicate rows
   15. drop_empty_columns       RISKY  [C10] columns ['column_7']
        columns with no non-null values
   16. drop_constant_columns    RISKY  [C10] columns ['source']
        columns holding a single constant value
  consent     : C02 C06 C07 C08 C10 C15 C16 C17 C18  (--consent CODES to allow)
  plan        : sales-export.plan.json
