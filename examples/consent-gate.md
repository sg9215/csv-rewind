consent required: C02, C06, C07, C08, C10, C15, C16, C17, C18
risky operations pending - nothing was written:
  op 3 promote_header [C16]: 1 preamble row(s) before the real header
  op 4 drop_repeated_headers [C18]: repeated header rows inside the data
  op 5 drop_trailing_rows [C17]: trailing summary/junk rows
  op 10 quarantine_ragged_rows [C02]: 1 row(s) have extra fields - quarantined, never cut
  op 11 coerce_numeric [C06]: formatted numerics (currency / thousands / percent) rewritten as plain numbers
  op 12 coerce_date [C07]: dates rewritten as ISO 8601 using the detected format
  op 13 coerce_bool [C15]: boolean vocabulary mapped to true/false
  op 14 dedupe_rows [C08]: exact duplicate rows
  op 15 drop_empty_columns [C10]: columns with no non-null values
  op 16 drop_constant_columns [C10]: columns holding a single constant value
re-run with --consent CODES to allow them
