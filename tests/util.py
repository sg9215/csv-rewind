"""Shared test harness: run the csv-rewind CLI in-process."""

import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1] / "rewind.py"

sys.path.insert(0, str(ENGINE.parent))

import rewind  # noqa: E402

EXIT_OK = rewind.EXIT_OK
EXIT_OP = rewind.EXIT_OP
EXIT_DIRTY = rewind.EXIT_DIRTY
EXIT_CRITICAL = rewind.EXIT_CRITICAL
EXIT_CONSENT = rewind.EXIT_CONSENT

ALL_CONSENT = ",".join(
    c for c in rewind.DEFECT_CATALOGUE if c not in rewind.REPORT_ONLY)


class Result:
    def __init__(self, code, out, err):
        self.code = code
        self.out = out
        self.err = err

    def json(self):
        return json.loads(self.out)


def run(*args):
    """Run rewind.main(argv) in-process and capture everything."""
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = rewind.main(list(args))
    except SystemExit as exc:  # argparse failures
        code = exc.code if isinstance(exc.code, int) else 1
    return Result(code, out.getvalue(), err.getvalue())


def sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def read_lines(path):
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read().splitlines()


def read_ledger_records(path):
    return [json.loads(ln) for ln in read_lines(path) if ln.strip()]


class SourceCase(unittest.TestCase):
    """A test case with its own scratch directory and file factory."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="csv-rewind-test-")
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def source(self, content, name="source.csv"):
        """Write a source file. *content*: str or bytes."""
        path = self.dir / name
        if isinstance(content, str):
            content = content.encode("utf-8")
        path.write_bytes(content)
        return str(path)

    def exists(self, name):
        return (self.dir / name).exists()

    def apply(self, path, *args, **kw):
        args = ("apply", path, "--auto") + tuple(args)
        return run(*args, **kw)

    def triage(self, path, *args, **kw):
        args = ("triage", path) + tuple(args)
        return run(*args, **kw)

    def codes(self, result):
        report = result.json()
        return {d["code"] for d in report["defects"]}

    def full_clean(self, path, name="source.csv", extra=()):
        """Apply every consent, return the Result."""
        return self.apply(
            path, "--consent", ALL_CONSENT,
            "-o", str(self.dir / "clean.csv"),
            "--ledger", str(self.dir / "ledger.jsonl"),
            "--quarantine", str(self.dir / "q.csv"),
            "--neutralize-formulas", *extra)
