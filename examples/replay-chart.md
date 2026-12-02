  RECIPE      replayed onto sales-export-q2.csv
  RESULT      6 rows in, 3 kept, 3 dropped, 0 quarantined
  SKIPPED     2 op(s):
   op 15 drop_empty_columns: target column(s) not present: column_7
   op 16 drop_constant_columns: target column(s) not present: source
  NOTES
   op 1 transcode: new file decoded as utf-8-sig
   op 2 resniff_delimiter: new file parsed with ';'
   op 3 promote_header: row 2 in file order promoted to header; 1 preamble row(s)
   op 9 slugify_headers: header rename map: {"Active": "active", "Amount EUR": "a
  OUTPUT      sales-export-q2.clean.csv
