"""Regression pins: every bug found during development, frozen as a
test so it can never silently return."""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import rewind  # noqa: E402
from util import SourceCase, run, sha, read_ledger_records, \
    ALL_CONSENT  # noqa
from util import EXIT_OK, EXIT_OP, EXIT_DIRTY, EXIT_CONSENT  # noqa


class TestRegressions(SourceCase):

    def test_pin_profiles_ignore_junk_rows(self):
        # Bug: the repeated-header row and the trailing Total row used
        # to poison column typing ("Amount EUR" text landed in the
        # numeric column and dropped its parse rate below 90%).
        path = self.source(
            "Region;Invoice;Amount;Due\n"
            "West;A-1;1.200,50;31.03.2026\n"
            "Region;Invoice;Amount;Due\n"
            "East;A-2;780,25;15.04.2026\n"
            "Total;;;\n")
        report = rewind.triage_file(path, rewind.HARD_MAX_BYTES)
        amount = report["columns"][2]
        self.assertEqual(amount["numeric_style"], "eu")
        due = report["columns"][3]
        self.assertEqual(due["date_fmt"], "%d.%m.%Y")

    def test_pin_preview_snapshot_is_frozen(self):
        # Bug: the structural snapshot shared list objects with the
        # preview state, so trim/pad/nulls mutated the snapshot and the
        # raw-defect scan (C04/C05/C13) saw nothing to report.
        path = self.source("a,b\n 1 , NA \nok,2\n")
        report = rewind.triage_file(path, rewind.HARD_MAX_BYTES)
        codes = {d["code"] for d in report["defects"]}
        self.assertIn("C04", codes)
        self.assertIn("C05", codes)

    def test_pin_plan_params_use_slugified_names(self):
        # Bug: plan params carried raw header names while ops execute
        # after slugify, so drop_constant/drop_empty/coerce ops could
        # never find their target columns.
        path = self.source(
            "Amount $, Notes \n1, ok\n2, ok\n3, ok\n")
        report = rewind.triage_file(path, rewind.HARD_MAX_BYTES)
        plan = rewind.build_plan(report)
        steps = {s["op"]: s for s in plan["steps"]}
        self.assertIn(
            "notes", steps["drop_constant_columns"]["params"]["columns"])

    def test_pin_c14_uses_raw_header_names(self):
        # Bug: the identifier-safety check compared stripped names, so
        # headers like "a " passed and slugify was never proposed while
        # the output header kept its whitespace.
        path = self.source("a , b\n1,2\n3,4\n")
        result = run(
            "apply", path, "--auto", "--consent", ALL_CONSENT,
            "-o", str(self.dir / "c.csv"),
            "--ledger", str(self.dir / "l.jsonl"))
        self.assertEqual(result.code, EXIT_DIRTY)
        first = Path(self.dir / "c.csv").read_text(
            encoding="utf-8").splitlines()[0]
        self.assertEqual(first, "a,b")

    def test_pin_canonical_numbers_are_not_recoerced(self):
        # Bug: plain dot-decimal columns voted as "us" style and were
        # proposed for numeric coercion, breaking idempotence.
        path = self.source("amount\n1234.56\n999\n42.25\n")
        result = self.triage(path)
        self.assertEqual(result.code, EXIT_OK)

    def test_pin_iso_dates_are_not_recoerced(self):
        path = self.source("due\n2026-03-31\n2026-04-15\n")
        self.assertEqual(self.triage(path).code, EXIT_OK)

    def test_pin_constants_with_one_distinct_value_are_not_bool(self):
        # Bug: a constant column of 0/1 was flagged C15 boolean.
        path = self.source("flag\n1\n1\n1\n")
        report = rewind.triage_file(path, rewind.HARD_MAX_BYTES)
        codes = {d["code"] for d in report["defects"]}
        self.assertNotIn("C15", codes)
        self.assertIn("C10", codes)

    def test_pin_drop_trailing_evidence_is_rows_not_ints(self):
        # Bug: a zip-order mistake unpacked (row, number) backwards and
        # crashed the evidence builder with 'int' not subscriptable.
        path = self.source("a,b\n1,2\n3,4\nTotal,\n")
        result = run(
            "apply", path, "--auto", "--consent", ALL_CONSENT,
            "-o", str(self.dir / "c.csv"),
            "--ledger", str(self.dir / "l.jsonl"))
        self.assertEqual(result.code, EXIT_DIRTY)
        records = read_ledger_records(str(self.dir / "l.jsonl"))
        op = next(r for r in records if r.get("op") == "drop_trailing_rows")
        entry = op["evidence"]["dropped_rows"][0]
        self.assertEqual(entry["row"], 3)
        self.assertEqual(entry["reason"], "trailing summary/junk row")
        self.assertEqual(entry["preview"], ["Total", ""])

    def test_pin_sniff_survives_oversize_fields(self):
        # Bug: csv.Error raised inside the delimiter sniffer crashed
        # triage before the parse guard could convert it.
        huge = "y" * (rewind.MAX_FIELD_BYTES + 10)
        path = self.source(f"a,b\n1,{huge}\n")
        result = self.triage(path)
        self.assertEqual(result.code, EXIT_OP)

    def test_pin_header_only_file_is_cleanable_not_healthy(self):
        # Bug: a header-only file had report-only C19, zero plan steps,
        # and was wrongly reported as healthy.
        path = self.source("a,b,c\n")
        result = self.triage(path, "-J")
        self.assertEqual(result.code, EXIT_DIRTY)
        self.assertEqual(result.json()["verdict"], "cleanable")

    def test_pin_normalize_nulls_defaults_without_params(self):
        # Bug: invoking the op with empty params (replay, direct call)
        # nullified the token set and matched nothing.
        state = rewind.make_state(["a"], [["NA"], ["ok"]])
        rewind.op_normalize_nulls(state, {}, None)
        self.assertEqual(state["rows"], [[""], ["ok"]])

    def test_pin_replay_accounting_uses_actual_drops(self):
        # Bug: replay accounting summed rows_dropped from the ledger
        # records instead of the new file's actual outcomes.
        src = self.source("a,b\n1,2\n1,2\n3,4\n")
        ledger = str(self.dir / "l.jsonl")
        run("apply", src, "--auto", "--consent", "C08",
            "-o", str(self.dir / "c.csv"), "--ledger", ledger)
        fresh = self.source("a,b\n7,8\n9,9\n", name="fresh.csv")
        result = run(
            "replay", fresh, "--ledger", ledger,
            "-o", str(self.dir / "f.csv"))
        # the new file has no duplicates: nothing may be reported as
        # dropped even though the ledger recorded one drop
        self.assertIn("0 dropped", result.out)

    def test_pin_promote_header_is_safe_on_replay(self):
        # Bug: replaying promote_header onto a file without a preamble
        # would eat the real header and first data row.
        src = self.source("JUNK\na,b\n1,2\n")
        ledger = str(self.dir / "l.jsonl")
        run("apply", src, "--auto", "--consent", ALL_CONSENT,
            "-o", str(self.dir / "c.csv"), "--ledger", ledger)
        clean_source = self.source("a,b\n1,2\n", name="plain.csv")
        out = str(self.dir / "p.csv")
        run("replay", clean_source, "--ledger", ledger, "-o", out)
        text = Path(out).read_text(encoding="utf-8")
        self.assertTrue(text.startswith("a,b\n"))
        self.assertIn("1,2", text)

    def test_pin_constant_columns_need_repetition(self):
        # Bug: a single-row file made every column trivially constant
        # and drop_constant_columns proposed wiping the entire table.
        path = self.source("a,b\n1,2\n")
        report = rewind.triage_file(path, rewind.HARD_MAX_BYTES)
        plan = rewind.build_plan(report)
        ops = [s["op"] for s in plan["steps"]]
        self.assertNotIn("drop_constant_columns", ops)

    def test_pin_ledger_determinism_same_paths(self):
        src = self.source("a , b\n 1 , 2 \n3,4\n")
        out = str(self.dir / "c.csv")
        ledger = str(self.dir / "l.jsonl")
        run("apply", src, "--auto", "--consent", ALL_CONSENT,
            "-o", out, "--ledger", ledger)
        first = Path(ledger).read_bytes()
        run("apply", src, "--auto", "--consent", ALL_CONSENT,
            "-o", out, "--ledger", ledger, "--force")
        self.assertEqual(Path(ledger).read_bytes(), first)


if __name__ == "__main__":
    unittest.main()
