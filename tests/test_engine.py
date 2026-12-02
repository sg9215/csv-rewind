"""Defect detection matrix: every catalogue code C00..C20."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import rewind  # noqa: E402
from util import SourceCase, run, EXIT_OK, EXIT_DIRTY, \
    EXIT_CRITICAL, EXIT_CONSENT  # noqa


HEALTHY = (
    "region,invoice,amount,due_date,active,notes\n"
    "West,INV-001,120.5,2026-03-31,true,ok\n"
    "East,INV-002,780.5,2026-04-15,false,fine\n"
    "South,INV-003,999,2026-05-01,true,backlog\n"
)


class TestTriageCodes(SourceCase):

    def test_healthy_file_has_no_defects(self):
        path = self.source(HEALTHY)
        result = self.triage(path)
        self.assertEqual(result.code, EXIT_OK)
        self.assertIn("clean - no defects found", result.out)

    def test_C00_bom(self):
        path = self.source(b"\xef\xbb\xbf" + HEALTHY.encode())
        self.assertIn("C00", self.codes(self.triage(path, "-J")))

    def test_C00_cp1252(self):
        text = "name,city\nJos\xe9,Madrid\nAna,Seville\n"
        path = self.source(text.encode("cp1252"))
        result = self.triage(path, "-J")
        self.assertIn("C00", self.codes(result))
        self.assertEqual(result.json()["file"]["encoding"], "cp1252")

    def test_C01_semicolon(self):
        path = self.source("a;b\n1;2\n2;3\n")
        result = self.triage(path, "-J")
        self.assertIn("C01", self.codes(result))
        self.assertEqual(result.json()["file"]["delimiter"], ";")

    def test_C01_tab(self):
        path = self.source("a\tb\tc\n1\t2\t3\n4\t5\t6\n")
        result = self.triage(path, "-J")
        self.assertIn("C01", self.codes(result))

    def test_C02_short_and_overlong(self):
        path = self.source("a,b,c\n1,2,3\n4,5\n6,7,8,9\n")
        result = self.triage(path, "-J")
        self.assertIn("C02", self.codes(result))
        structure = result.json()["structure"]
        self.assertEqual(structure["short_rows"], 1)
        self.assertEqual(structure["long_rows"], 1)

    def test_C03_duplicate_and_empty_headers(self):
        path = self.source("id,id,,val\n1,2,3,4\n5,6,7,8\n")
        result = self.triage(path, "-J")
        self.assertIn("C03", self.codes(result))

    def test_C04_outer_whitespace(self):
        path = self.source("a,b\n 1 , 2 \n3,4\n")
        self.assertIn("C04", self.codes(self.triage(path, "-J")))

    def test_C05_null_tokens(self):
        path = self.source("a,b\nNA,-\n1,2\n")
        result = self.triage(path, "-J")
        self.assertIn("C05", self.codes(result))

    def test_C06_european_numbers(self):
        path = self.source("a;b\n1.234,56;780,50\n999;42,00\n")
        self.assertIn("C06", self.codes(self.triage(path, "-J")))

    def test_C06_us_currency_and_thousands(self):
        path = self.source('price,qty\n"$1,234.56",10\n"$780.50",2\n')
        self.assertIn("C06", self.codes(self.triage(path, "-J")))

    def test_C06_percent(self):
        path = self.source("a\n45%\n30%\n12%\n")
        self.assertIn("C06", self.codes(self.triage(path, "-J")))

    def test_C07_european_dates(self):
        path = self.source("a\n31.03.2026\n15.04.2026\n")
        result = self.triage(path, "-J")
        self.assertIn("C07", self.codes(result))

    def test_C07_us_dates(self):
        path = self.source("a\n03/31/2026\n04/15/2026\n")
        self.assertIn("C07", self.codes(self.triage(path, "-J")))

    def test_C07_iso_dates_are_not_defects(self):
        path = self.source("a\n2026-03-31\n2026-04-15\n")
        self.assertNotIn("C07", self.codes(self.triage(path, "-J")))

    def test_C07_ambiguous_us_eu_flagged(self):
        path = self.source("a\n01/02/2026\n03/04/2026\n")
        report = self.triage(path, "-J").json()
        col = report["columns"][0]
        self.assertTrue(col.get("date_ambiguous"))

    def test_C08_duplicate_rows(self):
        path = self.source("a,b\n1,2\n1,2\n3,4\n")
        result = self.triage(path, "-J")
        self.assertIn("C08", self.codes(result))

    def test_C09_mixed_types(self):
        path = self.source("a\n1\n2\nmaybe\n4\n5\n")
        self.assertIn("C09", self.codes(self.triage(path, "-J")))

    def test_C10_empty_column(self):
        path = self.source("a,b\n1,\n2,\n")
        self.assertIn("C10", self.codes(self.triage(path, "-J")))

    def test_C10_constant_column(self):
        path = self.source("a,b\n1,active\n2,active\n")
        self.assertIn("C10", self.codes(self.triage(path, "-J")))

    def test_C11_quoting_anomaly_heuristic(self):
        path = self.source('a,b\n"""5""",2\n"""6""",3\n')
        self.assertIn("C11", self.codes(self.triage(path, "-J")))

    def test_C12_mixed_line_endings(self):
        path = self.source("a,b\r\n1,2\n3,4\r\n")
        self.assertIn("C12", self.codes(self.triage(path, "-J")))

    def test_C13_control_characters(self):
        path = self.source("a,b\n1,ok\x00\n")
        self.assertIn("C13", self.codes(self.triage(path, "-J")))

    def test_C14_non_identifier_headers(self):
        path = self.source("Total $,Due Date\n1,2026-01-01\n")
        self.assertIn("C14", self.codes(self.triage(path, "-J")))

    def test_C15_boolean_vocabulary(self):
        path = self.source("a\nyes\nno\ny\nn\n")
        self.assertIn("C15", self.codes(self.triage(path, "-J")))

    def test_C15_canonical_true_false_not_a_defect(self):
        path = self.source("a\ntrue\nfalse\ntrue\n")
        self.assertNotIn("C15", self.codes(self.triage(path, "-J")))

    def test_C16_preamble_rows(self):
        path = self.source(
            "MONTHLY REPORT\n\nid,amount\nA1,10\nA2,20\n")
        result = self.triage(path, "-J")
        self.assertIn("C16", self.codes(result))
        self.assertEqual(result.json()["structure"]["header_row"], 3)

    def test_C17_trailing_total_row(self):
        path = self.source("a,b\n1,2\n3,4\nTotal,\n")
        result = self.triage(path, "-J")
        self.assertIn("C17", self.codes(result))

    def test_C17_junk_streak_continues_after_prefix(self):
        path = self.source("a,b\n1,2\n3,4\nTotal,\n,,\n")
        result = self.triage(path, "-J")
        self.assertIn("C17", self.codes(result))

    def test_C18_repeated_header(self):
        path = self.source("a,b\n1,2\na,b\n3,4\n")
        result = self.triage(path, "-J")
        self.assertIn("C18", self.codes(result))

    def test_C19_header_only(self):
        path = self.source("a,b,c\n")
        result = self.triage(path, "-J")
        self.assertIn("C19", self.codes(result))
        self.assertEqual(result.code, EXIT_DIRTY)

    def test_C19_empty_file_is_critical(self):
        path = self.source("")
        result = self.triage(path)
        self.assertEqual(result.code, EXIT_CRITICAL)
        self.assertIn("critical", result.err)

    def test_C20_formula_injection(self):
        path = self.source("a,b\n=SUM(A1),ok\n@import('x'),no\n")
        result = self.triage(path, "-J")
        self.assertIn("C20", self.codes(result))

    def test_C20_negative_numbers_not_formula_risk(self):
        path = self.source("a\n-123\n-45.6\n")
        self.assertNotIn("C20", self.codes(self.triage(path, "-J")))


class TestVerdicts(SourceCase):

    def test_healthy_exit_0(self):
        path = self.source(HEALTHY)
        self.assertEqual(self.triage(path).code, EXIT_OK)

    def test_only_safe_defects_exit_2(self):
        path = self.source("a , b\n 1 , 2 \n3,4\n")
        result = self.triage(path, "-J")
        self.assertEqual(result.code, EXIT_DIRTY)
        self.assertEqual(result.json()["verdict"], "cleanable")

    def test_risky_defects_exit_4(self):
        path = self.source("a,b\n1,2\n1,2\n")
        result = self.triage(path, "-J")
        self.assertEqual(result.code, EXIT_CONSENT)
        self.assertEqual(result.json()["verdict"], "consent-required")
        self.assertIn("C08", result.json()["pending_consent"])


class TestNumericParsing(unittest.TestCase):

    def test_us_thousands(self):
        value, flags = rewind.parse_number_cell("1,234.56", "us")
        self.assertEqual(value, 1234.56)
        self.assertIn("thousands", flags)

    def test_eu_thousands(self):
        value, flags = rewind.parse_number_cell("1.234,56", "eu")
        self.assertEqual(value, 1234.56)
        self.assertIn("thousands", flags)

    def test_currency_euro_suffix(self):
        value, _ = rewind.parse_number_cell("1.234,56 \u20ac", "eu")
        self.assertEqual(value, 1234.56)

    def test_percent(self):
        value, flags = rewind.parse_number_cell("45%", "us")
        self.assertEqual(value, 45.0)
        self.assertIn("percent", flags)

    def test_paren_negative(self):
        value, flags = rewind.parse_number_cell("(1,234.56)", "us")
        self.assertEqual(value, -1234.56)
        self.assertIn("paren_negative", flags)

    def test_non_numeric_rejected(self):
        self.assertEqual(
            rewind.parse_number_cell("INV-001", "us"), (None, None))

    def test_garbage_rejected(self):
        self.assertEqual(
            rewind.parse_number_cell("12x3", "us"), (None, None))

    def test_null_token_not_numeric(self):
        self.assertEqual(
            rewind.parse_number_cell("-", "us"), (None, None))

    def test_integral_renders_without_decimal(self):
        self.assertEqual(rewind.fmt_num(42.0), "42")
        self.assertEqual(rewind.fmt_num(1234.56), "1234.56")


class TestSlugify(unittest.TestCase):

    def test_basic_slug(self):
        self.assertEqual(rewind.slugify("Total $", 0), "total")
        self.assertEqual(rewind.slugify("Due Date", 1), "due_date")
        self.assertEqual(rewind.slugify("  ", 2), "column_3")
        self.assertEqual(rewind.slugify("Amount (EUR)", 3), "amount_eur")

    def test_dedupe_suffixes(self):
        self.assertEqual(
            rewind.slug_header_names(["id", "id", "id"]),
            ["id", "id_2", "id_3"])

    def test_empty_becomes_positional(self):
        self.assertEqual(
            rewind.slug_header_names(["a", "", "b"]),
            ["a", "column_2", "b"])


if __name__ == "__main__":
    unittest.main()
