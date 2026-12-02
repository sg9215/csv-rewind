  A           sales-export.csv (9 rows)
  B           sales-export.clean.csv (4 rows)
  identical   : 0 rows
  removed from A : 9
  added in B     : 4
   - row 1: Region | Invoice | Amount EUR | Due Date
   - row 2: West | INV-001 |   1.234,56 €  | 31.03.2026
   - row 3: West | INV-001 |   1.234,56 €  | 31.03.2026
   - row 4: East | INV-002 | 780,50 | 15.04.2026
   - row 5: East | INV-003 | 999 | 01.05.2026
   + row 1: West | INV-001 | 1234.56 | 2026-03-31
   + row 2: East | INV-002 | 780.5 | 2026-04-15
   + row 3: East | INV-003 | 999 | 2026-05-01
   + row 4: South | INV-005 |  | 2026-05-09
