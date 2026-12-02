"""Operation semantics, plan building, and the consent protocol."""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import rewind  # noqa: E402
from util import SourceCase, run, EXIT_OK, EXIT_DIRTY, EXIT_CONSENT, \
    EXIT_OP, read_lines, read_ledger_records, ALL_CONSENT  # noqa


def state_of(header, rows):
    return rewind.make_state(header, [list(r) for r in rows])


class TestOperations(unittest.TestCase):

    def run_op(self, op, header, rows, params=None):
        state = state_of(header, rows)
        outcome = rewind.OP_FUNCS[op](state, params or {}, None)
        return state, outcome

    def test_trim_cells(self):
        state, out = self.run_op(
            "trim_cells", ["a", "b"], [[" x ", "y"], ["1", " 2 "]])
        self.assertEqual(state["rows"], [["x", "y"], ["1", "2"]])
        self.assertEqual(out.cells_changed, 2)

    def test_normalize_nulls(self):
        state, out = self.run_op(
            "normalize_nulls", ["a"], [["NA"], ["-"], ["1"]])
        self.assertEqual(state["rows"], [[""], [""], ["1"]])
        self.assertEqual(out.cells_changed, 2)

    def test_normalize_nulls_custom_tokens(self):
        state, out = self.run_op(
            "normalize_nulls", ["a"], [["n/a"], ["ok"]],
            {"tokens": ["n/a"]})
        self.assertEqual(state["rows"], [[""], ["ok"]])
        self.assertEqual(out.cells_changed, 1)

    def test_slugify_headers_renames_and_dedupes(self):
        state, out = self.run_op(
            "slugify_headers", ["Total $", "Due Date", "Total $"],
            [["1", "2", "3"]])
        self.assertEqual(
            state["header"], ["total", "due_date", "total_2"])
        self.assertEqual(out.cells_changed, 3)

    def test_pad_short_rows(self):
        state, out = self.run_op(
            "pad_short_rows", ["a", "b", "c"], [["1", "2"], ["1", "2", "3"]])
        self.assertEqual(state["rows"], [["1", "2", ""], ["1", "2", "3"]])
        self.assertEqual(out.cells_changed, 1)

    def test_quarantine_ragged_rows(self):
        state, out = self.run_op(
            "quarantine_ragged_rows", ["a", "b"],
            [["1", "2"], ["3", "4", "5"]])
        self.assertEqual(state["rows"], [["1", "2"]])
        self.assertEqual(out.rows_quarantined, 1)
        entry = out.quarantine_rows[0]
        self.assertEqual(entry["row"], 2)
        self.assertIn("overlong row", entry["reason"])
        self.assertEqual(entry["cells"], ["3", "4", "5"])
        self.assertEqual(entry["header"], ["a", "b"])

    def test_sanitize_control_chars(self):
        state, out = self.run_op(
            "sanitize_control_chars", ["a"], [["ok\x00\x1f"], ["\x7fz"]])
        self.assertEqual(state["rows"], [["ok"], ["z"]])
        self.assertEqual(out.cells_changed, 2)

    def test_promote_header(self):
        state, out = self.run_op(
            "promote_header", ["JUNK ROW"], [["real_a", "real_b"],
                                             ["1", "2"]],
            {"row_index": 1})
        self.assertEqual(state["header"], ["real_a", "real_b"])
        self.assertEqual(state["rows"], [["1", "2"]])
        self.assertEqual(out.rows_dropped, 1)

    def test_promote_header_skips_when_header_already_valid(self):
        state, out = self.run_op(
            "promote_header", ["real_a", "real_b"], [["1", "2"]],
            {"row_index": 1})
        self.assertEqual(state["header"], ["real_a", "real_b"])
        self.assertEqual(out.rows_out, 1)
        self.assertTrue(any("skipped" in n for n in out.notes))

    def test_drop_repeated_headers_stripped_match(self):
        state, out = self.run_op(
            "drop_repeated_headers", ["a", "b"],
            [["1", "2"], [" a ", " b"], ["3", "4"]])
        self.assertEqual(len(state["rows"]), 2)
        self.assertEqual(out.rows_dropped, 1)

    def test_drop_trailing_rows_prefix(self):
        state, out = self.run_op(
            "drop_trailing_rows", ["a", "b"],
            [["1", "2"], ["Total", ""]], {"prefixes": ["total", "sum"]})
        self.assertEqual(state["rows"], [["1", "2"]])
        self.assertEqual(out.rows_dropped, 1)

    def test_drop_trailing_rows_stops_at_data(self):
        state, out = self.run_op(
            "drop_trailing_rows", ["a", "b"],
            [["Total Ltd", "x"], ["1", "2"]],
            {"prefixes": ["total", "sum"]})
        # the junk detector scans from the tail only: a data row stops it
        self.assertEqual(len(state["rows"]), 2)
        self.assertEqual(out.rows_dropped, 0)

    def test_coerce_numeric_eu(self):
        state, out = self.run_op(
            "coerce_numeric", ["amount"], [["1.234,56"], ["780,50"]],
            {"columns": {"amount": {"style": "eu"}}})
        self.assertEqual(state["rows"], [["1234.56"], ["780.5"]])
        self.assertEqual(out.cells_changed, 2)

    def test_coerce_numeric_us_decorated(self):
        state, out = self.run_op(
            "coerce_numeric", ["price"],
            [["$1,234.56"], ["45%"], ["(780.50)"]],
            {"columns": {"price": {"style": "us"}}})
        self.assertEqual(
            state["rows"], [["1234.56"], ["45"], ["-780.5"]])
        self.assertEqual(out.cells_changed, 3)

    def test_coerce_numeric_failure_left_unchanged(self):
        state, out = self.run_op(
            "coerce_numeric", ["amount"], [["1.234,56"], ["INV-9"]],
            {"columns": {"amount": {"style": "eu"}}})
        self.assertEqual(state["rows"][1], ["INV-9"])
        self.assertTrue(any("did not parse" in n for n in out.notes))

    def test_coerce_numeric_missing_column_noted(self):
        state, out = self.run_op(
            "coerce_numeric", ["other"], [["1"]],
            {"columns": {"amount": {"style": "eu"}}})
        self.assertTrue(any("skipped column" in n for n in out.notes))

    def test_coerce_date_iso_output(self):
        state, out = self.run_op(
            "coerce_date", ["due"], [["31.03.2026"]],
            {"columns": {"due": "%d.%m.%Y"}})
        self.assertEqual(state["rows"], [["2026-03-31"]])
        self.assertEqual(out.cells_changed, 1)

    def test_coerce_date_with_time_keeps_time(self):
        state, out = self.run_op(
            "coerce_date", ["ts"], [["31.03.2026 10:30"]],
            {"columns": {"ts": "%d.%m.%Y %H:%M"}})
        self.assertEqual(state["rows"], [["2026-03-31 10:30:00"]])

    def test_coerce_date_failure_left_unchanged(self):
        state, out = self.run_op(
            "coerce_date", ["due"], [["xx"]],
            {"columns": {"due": "%d.%m.%Y"}})
        self.assertEqual(state["rows"], [["xx"]])

    def test_coerce_bool(self):
        state, out = self.run_op(
            "coerce_bool", ["active"], [["YES"], ["no"], ["y"]],
            {"columns": ["active"]})
        self.assertEqual(
            state["rows"], [["true"], ["false"], ["true"]])
        self.assertEqual(out.cells_changed, 3)

    def test_dedupe_rows_keep_first(self):
        state, out = self.run_op(
            "dedupe_rows", ["a"], [["1"], ["1"], ["2"]])
        self.assertEqual(state["rows"], [["1"], ["2"]])
        self.assertEqual(out.rows_dropped, 1)
        self.assertIn("duplicate of row 1", out.dropped_evidence[0]["reason"])

    def test_drop_empty_columns(self):
        state, out = self.run_op(
            "drop_empty_columns", ["a", "b"], [["1", ""]],
            {"columns": ["b"]})
        self.assertEqual(state["header"], ["a"])
        self.assertEqual(state["rows"], [["1"]])

    def test_drop_constant_columns(self):
        state, out = self.run_op(
            "drop_constant_columns", ["a", "b"], [["1", "x"], ["2", "x"]],
            {"columns": ["b"]})
        self.assertEqual(state["header"], ["a"])
        self.assertEqual(state["rows"], [["1"], ["2"]])

    def test_neutralize_formulas(self):
        state, out = self.run_op(
            "neutralize_formulas", ["note"],
            [["=SUM(A1)"], ["plain"], ["-123"]],
            {})
        self.assertEqual(
            state["rows"], [["'=SUM(A1)"], ["plain"], ["-123"]])
        self.assertEqual(out.cells_changed, 1)

    def test_transcode_and_resniff_are_record_only(self):
        state, out = self.run_op(
            "transcode", ["a"], [["1"]], {"encoding": "cp1252"})
        self.assertEqual(state["rows"], [["1"]])
        self.assertIn("cp1252", out.notes[0])
        state, out = self.run_op(
            "resniff_delimiter", ["a"], [["1"]], {"from": ";"})
        self.assertIn(";", out.notes[0])


class TestPlanBuilding(SourceCase):

    def plan_for(self, content, **kw):
        path = self.source(content)
        report = rewind.triage_file(path, rewind.HARD_MAX_BYTES)
        return rewind.build_plan(report, **kw)

    def ops_of(self, plan):
        return [s["op"] for s in plan["steps"]]

    def test_plan_order_follows_registry(self):
        plan = self.plan_for(
            "\ufeffPRE\r\na ; b\r\n1 ; 2 \n1 ; 2\r\nTotal ;;\r\n")
        ops = self.ops_of(plan)
        self.assertEqual(
            ops,
            ["transcode", "resniff_delimiter", "promote_header",
             "drop_trailing_rows", "normalize_newlines", "trim_cells",
             "slugify_headers", "dedupe_rows", "drop_constant_columns"])

    def test_plan_params_use_slug_names(self):
        plan = self.plan_for(
            'Price ($),Due\n"$1,200",2026-01-01\n"$1,300",2026-02-01\n')
        steps = {s["op"]: s for s in plan["steps"]}
        self.assertIn("price", steps["coerce_numeric"]["params"]["columns"])

    def test_conservative_profile_omits_coercions(self):
        plan = self.plan_for(
            "amount;due\n1.234,56;31.03.2026\n780,50;15.04.2026\n",
            profile="conservative")
        ops = self.ops_of(plan)
        self.assertNotIn("coerce_numeric", ops)
        self.assertNotIn("coerce_date", ops)
        self.assertNotIn("drop_constant_columns", ops)

    def test_neutralize_flag_adds_the_op(self):
        content = "a,b\n=SUM(A),1\n+cmd,2\n"
        without = self.plan_for(content)
        with_flag = self.plan_for(content, neutralize=True)
        self.assertNotIn(
            "neutralize_formulas", self.ops_of(without))
        self.assertIn("neutralize_formulas", self.ops_of(with_flag))

    def test_pending_consent_lists_risky_codes(self):
        plan = self.plan_for("a,b\n1,2\n1,2\n")
        self.assertIn("C08", plan["pending_consent"])

    def test_healthy_plan_has_no_steps(self):
        plan = self.plan_for(
            "a,b\n1,2\n3,4\n")
        self.assertEqual(plan["steps"], [])
        self.assertEqual(plan["verdict"], "healthy")


class TestConsentProtocol(SourceCase):

    def test_consent_gate_blocks_everything(self):
        path = self.source("a,b\n1,2\n1,2\n")
        result = self.apply(
            path, "-o", str(self.dir / "c.csv"),
            "--ledger", str(self.dir / "l.jsonl"))
        self.assertEqual(result.code, EXIT_CONSENT)
        self.assertFalse(self.exists("c.csv"))
        self.assertFalse(self.exists("l.jsonl"))
        self.assertIn("consent required", result.err)
        self.assertIn("dedupe_rows", result.err)

    def test_partial_consent_still_blocked(self):
        path = self.source("a,b\n1,2\n1,2\n,,\nTotal,\n")
        result = self.apply(
            path, "--consent", "C08",
            "-o", str(self.dir / "c.csv"))
        # C17 (trailing rows) still unconsented
        self.assertEqual(result.code, EXIT_CONSENT)
        self.assertFalse(self.exists("c.csv"))

    def test_unknown_consent_code_rejected(self):
        path = self.source("a,b\n1,2\n")
        result = self.apply(path, "--consent", "C99")
        self.assertEqual(result.code, EXIT_OP)
        self.assertIn("unknown defect code", result.err)

    def test_consent_allows_the_run(self):
        path = self.source("a,b\n1,2\n3,4\n1,2\n")
        result = self.apply(
            path, "--consent", "C08", "-o", str(self.dir / "c.csv"),
            "--ledger", str(self.dir / "l.jsonl"))
        self.assertEqual(result.code, EXIT_DIRTY)
        self.assertTrue(self.exists("c.csv"))

    def test_dry_run_writes_nothing(self):
        path = self.source("a , b\n 1 , 2 \n3,4\n")
        result = self.apply(
            path, "-o", str(self.dir / "c.csv"),
            "--ledger", str(self.dir / "l.jsonl"), "--dry-run")
        self.assertFalse(self.exists("c.csv"))
        self.assertFalse(self.exists("l.jsonl"))
        self.assertIn("nothing written (dry run)", result.out)

    def test_apply_healthy_file_is_a_no_op(self):
        path = self.source("a,b\n1,2\n3,4\n")
        result = self.apply(path)
        self.assertEqual(result.code, EXIT_OK)
        self.assertIn("nothing to do", result.out)


class TestPlanCommand(SourceCase):

    def test_plan_command_writes_reviewable_file(self):
        path = self.source("a ; b\n 1 ; 2 \n1 ; 2\n")
        result = run(
            "plan", path, "-o", str(self.dir / "p.json"))
        # duplicated rows make the plan consent-required (exit 4),
        # but the plan file itself is still written for review
        self.assertEqual(result.code, EXIT_CONSENT)
        plan = json.loads((self.dir / "p.json").read_text())
        self.assertEqual(plan["schema"], rewind.PLAN_SCHEMA)
        self.assertTrue(any(s["op"] == "trim_cells" for s in plan["steps"]))
        self.assertIn("PLAN", result.out)

    def test_apply_from_plan_file(self):
        path = self.source("a , b\n 1 , 2 \n3,4\n")
        run("plan", path, "-o", str(self.dir / "p.json"))
        result = run(
            "apply", path, "--plan", str(self.dir / "p.json"),
            "-o", str(self.dir / "c.csv"),
            "--ledger", str(self.dir / "l.jsonl"))
        self.assertEqual(result.code, EXIT_DIRTY)
        self.assertTrue(self.exists("c.csv"))

    def test_apply_rejects_drifted_source(self):
        path = self.source("a , b\n 1 , 2 \n3,4\n")
        run("plan", path, "-o", str(self.dir / "p.json"))
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("9,9\n")
        result = run(
            "apply", path, "--plan", str(self.dir / "p.json"),
            "-o", str(self.dir / "c.csv"))
        self.assertEqual(result.code, EXIT_OP)
        self.assertIn("changed since the plan", result.err)

    def test_apply_rejects_non_plan_json(self):
        path = self.source("a,b\n1,2\n")
        other = self.dir / "other.json"
        other.write_text('{"schema": "something/else"}', encoding="utf-8")
        result = run(
            "apply", path, "--plan", str(other))
        self.assertEqual(result.code, EXIT_OP)

    def test_apply_rejects_missing_plan_file(self):
        path = self.source("a,b\n1,2\n")
        result = run(
            "apply", path, "--plan", str(self.dir / "nope.json"))
        self.assertEqual(result.code, EXIT_OP)


if __name__ == "__main__":
    unittest.main()
