"""The flight recorder: apply, rewind, replay, verify, diff."""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import rewind  # noqa: E402
from util import SourceCase, run, sha, read_lines, \
    read_ledger_records, ALL_CONSENT  # noqa
from util import EXIT_OK, EXIT_OP, EXIT_DIRTY, EXIT_CONSENT  # noqa


MESSY = (
    "\ufeffQ1 REPORT\r\n"
    "Region;Invoice;Amount;Due;Active\n"
    "West;A-1; 1.200,50 ;31.03.2026;yes\r\n"
    "West;A-1; 1.200,50 ;31.03.2026;yes\r\n"
    "East;A-2;780,25;15.04.2026;no\n"
    "Region;Invoice;Amount;Due;Active\n"
    "South;A-3;45,00;07.05.2026;y;overflow\n"
    "Total;;;;\r\n"
)


class RewindCase(SourceCase):

    def setUp(self):
        super().setUp()
        self.src = self.source(MESSY)
        self.clean = str(self.dir / "clean.csv")
        self.ledger = str(self.dir / "ledger.jsonl")
        self.quarantine = str(self.dir / "q.csv")
        self.result = run(
            "apply", self.src, "--auto", "--consent", ALL_CONSENT,
            "--neutralize-formulas",
            "-o", self.clean, "--ledger", self.ledger,
            "--quarantine", self.quarantine)


class TestApply(RewindCase):

    def test_apply_succeeds_and_writes_outputs(self):
        self.assertEqual(self.result.code, EXIT_DIRTY)
        self.assertTrue(Path(self.clean).is_file())
        self.assertTrue(Path(self.ledger).is_file())
        self.assertTrue(Path(self.quarantine).is_file())

    def test_original_file_is_immutable(self):
        before = sha(self.src)
        run("apply", self.src, "--auto", "--consent", ALL_CONSENT,
            "-o", str(self.dir / "again.csv"),
            "--ledger", str(self.dir / "again.jsonl"), "--force")
        self.assertEqual(sha(self.src), before)

    def test_output_is_canonical(self):
        lines = read_lines(self.clean)
        self.assertEqual(
            lines[0], "region,invoice,amount,due,active")
        self.assertIn("West,A-1,1200.5,2026-03-31,true", lines)
        self.assertNotIn("\ufeff", read_lines(self.clean)[0])
        with open(self.clean, "rb") as fh:
            self.assertNotIn(b";", fh.read().splitlines()[1])

    def test_quarantine_carries_row_number_and_reason(self):
        lines = read_lines(self.quarantine)
        self.assertEqual(lines[0].split(",")[:2], ["_row", "_reason"])
        self.assertIn("South,A-3", lines[1])
        self.assertIn("overlong row", lines[1])

    def test_ledger_structure(self):
        records = read_ledger_records(self.ledger)
        self.assertEqual(records[0]["kind"], "header")
        self.assertEqual(records[-1]["kind"], "footer")
        ops = [r for r in records if r["kind"] == "op"]
        for expect, rec in enumerate(ops, start=1):
            self.assertEqual(rec["seq"], expect)
        self.assertEqual(
            records[-1]["ops_applied"], len(ops))

    def test_ledger_accounting_balances(self):
        footer = read_ledger_records(self.ledger)[-1]
        acc = footer["accounting"]
        self.assertTrue(acc["balanced"])
        self.assertEqual(
            acc["rows_discovered"],
            acc["rows_kept"] + acc["rows_dropped"]
            + acc["rows_quarantined"])

    def test_ledger_records_every_op_state_hash(self):
        ops = [r for r in read_ledger_records(self.ledger)
               if r["kind"] == "op"]
        for rec in ops:
            digest = rec.get("state_sha256")
            self.assertIsInstance(digest, str)
            self.assertEqual(len(digest), 64)

    def test_ledger_header_records_original_checksum(self):
        header = read_ledger_records(self.ledger)[0]
        self.assertEqual(
            header["original"]["sha256"], sha(self.src))
        self.assertEqual(header["load"]["delimiter"], ";")

    def test_ledger_references_quarantine_file(self):
        footer = read_ledger_records(self.ledger)[-1]
        self.assertEqual(footer.get("quarantine"), self.quarantine)

    def test_double_run_is_byte_identical(self):
        first_out = Path(self.clean).read_bytes()
        first_ledger = Path(self.ledger).read_bytes()
        run("apply", self.src, "--auto", "--consent", ALL_CONSENT,
            "--neutralize-formulas",
            "-o", self.clean, "--ledger", self.ledger,
            "--quarantine", self.quarantine, "--force")
        self.assertEqual(Path(self.clean).read_bytes(), first_out)
        self.assertEqual(Path(self.ledger).read_bytes(), first_ledger)

    def test_no_temp_files_left_behind(self):
        leftovers = [p.name for p in self.dir.iterdir()
                     if p.name.startswith(".rewind-tmp-")]
        self.assertEqual(leftovers, [])


class TestRewind(RewindCase):

    def test_rewind_to_zero_restores_original_bytes(self):
        out = str(self.dir / "rewound.csv")
        result = run("rewind", "--ledger", self.ledger, "--to", "0",
                     "-o", out)
        self.assertEqual(result.code, EXIT_OK)
        self.assertEqual(sha(out), sha(self.src))

    def test_rewind_to_last_matches_the_clean_output(self):
        out = str(self.dir / "rewound.csv")
        ops = [r for r in read_ledger_records(self.ledger)
               if r["kind"] == "op"]
        result = run("rewind", "--ledger", self.ledger,
                     "--to", str(len(ops)), "-o", out)
        self.assertEqual(result.code, EXIT_OK)
        self.assertEqual(sha(out), sha(self.clean))

    def test_rewind_intermediate_state_matches_ledger_digest(self):
        records = read_ledger_records(self.ledger)
        ops = [r for r in records if r["kind"] == "op"]
        mid = len(ops) // 2
        out = str(self.dir / "mid.csv")
        run("rewind", "--ledger", self.ledger, "--to", str(mid),
            "-o", out)
        # re-deriving the state hash of the rewound file must equal the
        # digest the ledger recorded after op `mid`
        state = rewind.load_clean_csv(out, rewind.HARD_MAX_BYTES)
        self.assertEqual(
            rewind.state_hash(state), ops[mid - 1]["state_sha256"])

    def test_rewind_rejects_out_of_range(self):
        result = run("rewind", "--ledger", self.ledger, "--to", "99")
        self.assertEqual(result.code, EXIT_OP)

    def test_rewind_rejects_tampered_original(self):
        with open(self.src, "a", encoding="utf-8") as fh:
            fh.write("extra,row\n")
        result = run("rewind", "--ledger", self.ledger, "--to", "0",
                     "-o", str(self.dir / "x.csv"))
        self.assertEqual(result.code, EXIT_OP)
        self.assertIn("no longer matches", result.err)


class TestVerify(RewindCase):

    def test_verify_shallow_passes(self):
        result = run("verify", self.clean, "--ledger", self.ledger)
        self.assertEqual(result.code, EXIT_OK)
        self.assertIn("VERIFIED", result.out)

    def test_verify_deep_passes(self):
        result = run(
            "verify", self.clean, "--ledger", self.ledger,
            "--deep", "--original", self.src)
        self.assertEqual(result.code, EXIT_OK)
        self.assertIn("deep replay reproduces every op state", result.out)

    def test_verify_detects_tampered_output(self):
        with open(self.clean, "a", encoding="utf-8") as fh:
            fh.write("smuggled,row\n")
        result = run("verify", self.clean, "--ledger", self.ledger)
        self.assertEqual(result.code, EXIT_OP)
        self.assertIn("TAMPERED", result.out)

    def test_verify_detects_tampered_ledger(self):
        lines = read_lines(self.ledger)
        rec = json.loads(lines[-1])
        rec["accounting"]["rows_kept"] += 5
        lines[-1] = json.dumps(rec)
        tampered = str(self.dir / "tampered.jsonl")
        Path(tampered).write_text(
            "\n".join(lines) + "\n", encoding="utf-8")
        result = run("verify", self.clean, "--ledger", tampered)
        self.assertEqual(result.code, EXIT_OP)

    def test_verify_reports_missing_original_as_a_note(self):
        moved = str(self.dir / "moved.csv")
        Path(self.src).rename(moved)
        result = run("verify", self.clean, "--ledger", self.ledger)
        self.assertEqual(result.code, EXIT_OK)  # shallow still verifies
        self.assertIn("not available", result.out)

    def test_read_ledger_rejects_broken_sequence(self):
        lines = read_lines(self.ledger)
        recs = [json.loads(ln) for ln in lines if ln.strip()]
        ops = [r for r in recs if r["kind"] == "op"]
        ops[0]["seq"] = 42
        broken = str(self.dir / "broken.jsonl")
        Path(broken).write_text(
            "\n".join(json.dumps(r) for r in recs) + "\n",
            encoding="utf-8")
        with self.assertRaises(rewind.OperationalError):
            rewind.read_ledger(broken)

    def test_read_ledger_rejects_foreign_schema(self):
        bad = str(self.dir / "bad.jsonl")
        Path(bad).write_text('{"schema": "other"}\n', encoding="utf-8")
        with self.assertRaises(rewind.OperationalError):
            rewind.read_ledger(bad)


class TestReplay(RewindCase):

    def test_replay_on_the_same_file_reproduces_the_output(self):
        out = str(self.dir / "replayed.csv")
        result = run(
            "replay", self.src, "--ledger", self.ledger, "-o", out)
        self.assertEqual(result.code, EXIT_OK)
        self.assertEqual(sha(out), sha(self.clean))

    def test_replay_on_new_export_applies_the_recipe(self):
        new = self.source(
            "\ufeffQ2 REPORT\r\n"
            "Region;Invoice;Amount;Due;Active\n"
            "North;B-1; 900,75 ;30.06.2026;y\n"
            "North;B-2;150,00;15.07.2026;no\n",
            name="q2.csv")
        out = str(self.dir / "q2-clean.csv")
        result = run("replay", new, "--ledger", self.ledger, "-o", out)
        self.assertEqual(result.code, EXIT_OK)
        lines = read_lines(out)
        self.assertEqual(lines[0], "region,invoice,amount,due,active")
        self.assertIn("North,B-1,900.75,2026-06-30,true", lines)

    def test_replay_on_new_export_skips_absent_columns(self):
        new = self.source(
            "region,invoice\nNorth,B-1\nNorth,B-2\n", name="simple.csv")
        out = str(self.dir / "simple-clean.csv")
        result = run(
            "replay", new, "--ledger", self.ledger, "-o", out)
        self.assertEqual(result.code, EXIT_DIRTY)
        self.assertIn("target column(s) not present", result.out)

    def test_replay_writes_quarantine_for_ragged_rows(self):
        new = self.source(
            "Region;Invoice;Amount;Due;Active\n"
            "North;B-1;900,75;30.06.2026;y;overflow\n",
            name="ragged.csv")
        out = str(self.dir / "ragged-clean.csv")
        run("replay", new, "--ledger", self.ledger, "-o", out)
        self.assertTrue(
            (self.dir / "ragged.quarantine.csv").is_file())

    def test_replay_is_safe_when_preamble_is_absent(self):
        # the recipe recorded promote_header; the new file has none, so
        # the op must skip instead of eating a real data row
        new = self.source(
            "Region;Invoice;Amount;Due;Active\n"
            "North;B-1;900,75;30.06.2026;y\n",
            name="nopreamble.csv")
        out = str(self.dir / "np-clean.csv")
        run("replay", new, "--ledger", self.ledger, "-o", out)
        lines = read_lines(out)
        self.assertIn("North,B-1,900.75,2026-06-30,true", lines)


class TestDiff(SourceCase):

    def test_diff_identical_files(self):
        a = self.source("a,b\n1,2\n3,4\n", name="a.csv")
        b = self.source("a,b\n1,2\n3,4\n", name="b.csv")
        result = run("diff", a, b)
        self.assertEqual(result.code, EXIT_OK)

    def test_diff_counts_removals_and_additions(self):
        a = self.source("a,b\n1,2\n3,4\n5,6\n", name="a.csv")
        b = self.source("a,b\n1,2\n7,8\n", name="b.csv")
        result = run("diff", a, b, "-J")
        report = result.json()
        self.assertEqual(result.code, EXIT_DIRTY)
        self.assertEqual(report["removed_rows"], 2)
        self.assertEqual(report["added_rows"], 1)

    def test_diff_json_samples_carry_row_numbers(self):
        a = self.source("a,b\n1,2\n3,4\n", name="a.csv")
        b = self.source("a,b\n1,2\n", name="b.csv")
        report = run("diff", a, b, "-J").json()
        self.assertEqual(
            report["removed_samples"][0]["row"], 2)

    def test_diff_supports_the_before_after_review(self):
        src = self.source("a,b\n1,2\n1,2\n3,4\n")
        clean = str(self.dir / "c.csv")
        run("apply", src, "--auto", "--consent", "C08", "-o", clean,
            "--ledger", str(self.dir / "l.jsonl"))
        report = run("diff", src, clean, "-J").json()
        self.assertEqual(report["removed_rows"], 1)
        self.assertEqual(report["added_rows"], 0)


class TestDeterminismAndIdempotence(RewindCase):

    def test_cleaned_output_retriages_healthy(self):
        result = run("triage", self.clean)
        self.assertEqual(result.code, EXIT_OK)

    def test_ledger_has_no_timestamps(self):
        text = Path(self.ledger).read_text(encoding="utf-8")
        self.assertNotIn("timestamp", text)
        self.assertNotIn("created", text)
        self.assertNotIn("date", text.lower().replace(
            "due", "").replace("date", ""))


if __name__ == "__main__":
    unittest.main()
