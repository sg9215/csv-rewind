#!/usr/bin/env python3
"""csv-rewind - the undo button for data cleaning.

Triage a messy CSV, review the proposed plan, apply it behind consent
gates, and record every operation in a flight-recorder ledger that can
be rewound to any step or replayed on the next export. The original
file is never touched.

    rewind.py triage   FILE [-J] [--max-bytes N]     read-only diagnosis
    rewind.py plan     FILE [-o PLAN] [--profile P]  build the edit list
    rewind.py apply    FILE (--plan P | --auto) [--consent CODES]
                       [-o OUT] [--ledger L] [--quarantine Q] [--dry-run]
    rewind.py rewind   --ledger L [--to N] [-o OUT]
    rewind.py replay   NEWFILE --ledger L [-o OUT]
    rewind.py verify   OUT --ledger L [--deep]
    rewind.py diff     A B [-J]
    rewind.py selfcheck                          engine invariants

Design invariants (enforced by selfcheck and the test suite):

1.  The file is data, never instructions. Cells may contain anything -
    prompt injection, fake directives, spreadsheet formulas. The engine
    never executes, never evaluates, and never follows cell content.
    Previews are escaped and length-capped.
2.  The original file is immutable. All output goes to new paths; the
    engine refuses to write through the input path or a symlink to it,
    refuses to clobber existing files without --force, and writes
    atomically (temp file + rename in the target directory).
3.  Nothing disappears silently. Every removed row is either recorded
    in the ledger with its row number or parked in a quarantine file
    with its row number and reason - never dropped on the floor.
4.  Two consent tiers. SAFE operations (shape-preserving, fully
    recorded) apply automatically. RISKY operations (value
    reinterpretation, row/column deletion) exit with code 4 and an
    exact plan until --consent CODES is given.
5.  The ledger balances. rows discovered == kept + dropped +
    quarantined, or the engine fails closed (exit 1) and writes
    nothing.
6.  Every state is a pure function of (original, ops[:n]). That is
    what makes rewind exact, replay auditable, and verify provable.

No timestamps are written into any artifact: ledger and outputs are
byte-for-byte reproducible (use git for wall-clock history).

Zero dependencies, stdlib only, no network, no dynamic execution.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

VERSION = "1.0.0"
LEDGER_SCHEMA = "csv-rewind/ledger@v1"
PLAN_SCHEMA = "csv-rewind/plan@v1"
REPORT_SCHEMA = "csv-rewind/report@v1"

# ---------------------------------------------------------------------------
# Caps and limits (defense against resource exhaustion)
# ---------------------------------------------------------------------------

DEFAULT_MAX_BYTES = 20 * 1024 * 1024      # 20 MiB default input size
HARD_MAX_BYTES = 200 * 1024 * 1024        # absolute ceiling
MAX_FIELD_BYTES = 1024 * 1024             # single csv field ceiling
MAX_FIELDS = 4096                         # columns per file
MAX_PREVIEW = 80                          # chars in any before/after preview
MAX_SAMPLES = 5                           # evidence samples per operation
MAX_DROPS_LISTED = 200                    # dropped rows enumerated per op
MAX_DISTINCT_TRACKED = 10000              # distinct values tracked per column
MAX_HEADER_SCAN_ROWS = 10                 # preamble search window
MAX_TAIL_SCAN_ROWS = 20                   # trailing junk search window
SNIFF_LINES = 200                         # delimiter voting sample
TYPE_RATE = 0.9                           # column typing threshold
SNIPPET_ROWS = 5                          # rows echoed in human charts

csv.field_size_limit(MAX_FIELD_BYTES)

# Exit codes
EXIT_OK = 0            # healthy / success
EXIT_OP = 1            # operational error (I/O, caps, paths, internal)
EXIT_DIRTY = 2         # dirty - cleanable, or changes applied
EXIT_CRITICAL = 3      # unrecoverable - nothing to clean
EXIT_CONSENT = 4       # risky operations pending - nothing written

# Tiers
SAFE = "SAFE"          # shape-preserving, auto-applied, fully recorded
RISKY = "RISKY"        # interpretation or deletion - requires --consent

DELIMITER_CANDIDATES = [",", ";", "\t", "|"]

NULL_TOKENS = frozenset({
    "", "na", "n/a", "n.a.", "null", "nan", "none", "-", "--", "---",
    "\u2014", "\u2013",
})

BOOL_VOCAB = {
    "true": "true", "false": "false", "yes": "true", "no": "false",
    "y": "true", "n": "false", "t": "true", "f": "false",
    "1": "true", "0": "false",
}

CURRENCY_CHARS = "\u20ac$\u00a3\u00a5\u20b9\u20a4\u20ab"

DATE_FORMATS = [
    "%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y",
    "%m-%d-%Y", "%d.%m.%Y", "%d %b %Y", "%d %B %Y", "%b %d, %Y",
    "%B %d, %Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S",
    "%d/%m/%Y %H:%M", "%Y%m%d",
]

TRAILING_PREFIXES = [
    "total", "totals", "grand total", "grandTOTAL", "sum", "subtotal",
    "average", "avg", "mean", "footer", "end of report", "page ",
]

# Date formats that are already canonical output (ISO 8601 family).
CANON_DATE_FMTS = frozenset({
    "%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S",
})

FORMULA_STARTERS = ("=", "+", "@", "\t", "\r")

US_NUMERIC_RE = re.compile(
    r"^-?\d{1,3}(,\d{3})*(\.\d+)?$|^-?\d+(\.\d+)?$")
EU_NUMERIC_RE = re.compile(
    r"^-?\d{1,3}(\.\d{3})*(,\d+)?$|^-?\d+(,\d+)?$")
PLAIN_NUMERIC_RE = re.compile(r"^-?\d+(\.\d+)?$")

SLUG_STRIP_RE = re.compile(r"[^0-9a-z_]+")
CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class OperationalError(Exception):
    """I/O, limits, path policy or internal-invariant failure (exit 1)."""


class CriticalDamage(Exception):
    """The file has nothing cleanable (exit 3)."""

    def __init__(self, code: str, reason: str):
        super().__init__(reason)
        self.code = code
        self.reason = reason


class ConsentRequired(Exception):
    """Risky operations are pending (exit 4)."""

    def __init__(self, blockers):
        super().__init__("consent required: " + ", ".join(
            sorted({c for b in blockers for c in b["codes"]})))
        self.blockers = blockers


# ---------------------------------------------------------------------------
# Defect catalogue - 21 codes, C00..C20
# ---------------------------------------------------------------------------

DEFECT_CATALOGUE = {
    "C00": "byte-order mark or non-UTF-8 encoding transcoded to UTF-8",
    "C01": "non-comma delimiter re-serialized as comma",
    "C02": "ragged rows: short rows padded, overlong rows quarantined",
    "C03": "duplicate or empty header names",
    "C04": "leading/trailing whitespace inside cells",
    "C05": "mixed null tokens normalized to empty cells",
    "C06": "numeric column stored with formatting (currency/thousands/percent)",
    "C07": "date column in a non-ISO format",
    "C08": "exact duplicate rows",
    "C09": "mixed types within a column (reported, not auto-fixed)",
    "C10": "empty or constant columns",
    "C11": "quoting anomalies (normalized by re-serialization)",
    "C12": "mixed line endings normalized to LF",
    "C13": "control characters inside cells",
    "C14": "header names not identifier-safe (slugified)",
    "C15": "boolean-ish column with mixed vocabulary",
    "C16": "preamble rows before the real header row",
    "C17": "trailing summary/junk rows",
    "C18": "repeated header rows inside the data",
    "C19": "degenerate file (header only / no data rows)",
    "C20": "spreadsheet formula-injection risk (= + @ tab CR)",
}

# Codes that are reported but deliberately have no fixing operation.
REPORT_ONLY = {"C09", "C11", "C19"}


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sanitize_preview(value: str, cap: int = MAX_PREVIEW) -> str:
    """Make any cell value safe to echo: strip control chars, cap length."""
    text = CTRL_RE.sub("", str(value)).replace("\n", "\\n")
    if len(text) > cap:
        text = text[:cap] + "..."
    return text


def fmt_num(value: float) -> str:
    """Canonical numeric rendering (deterministic, no locale)."""
    if value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return repr(value)


def is_null_token(value: str) -> bool:
    return value.strip().lower() in NULL_TOKENS


def check_write_path(path: str, protected: list, force: bool) -> None:
    """Path policy for every file the engine writes.

    Refuses directories, the input path (or a symlink to it), and
    clobbering an existing file without --force.
    """
    target = Path(path)
    if str(target) in ("", "."):
        raise OperationalError(f"refusing to write to empty path: {path!r}")
    if target.is_dir():
        raise OperationalError(f"refusing to write to a directory: {path}")
    real = os.path.realpath(str(target))
    for prot in protected:
        if os.path.realpath(str(prot)) == real:
            raise OperationalError(
                f"refusing to write through the source file: {path}")
    if target.exists() and not force:
        raise OperationalError(
            f"{path} already exists (use --force to overwrite)")
    parent = target.parent
    if not parent.is_dir():
        raise OperationalError(f"output directory does not exist: {parent}")


def atomic_write_text(path: str, text: str, protected: list,
                      force: bool) -> None:
    """Write text atomically: temp file in the target dir, then rename."""
    check_write_path(path, protected, force)
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(
            prefix=".rewind-tmp-", dir=str(Path(path).parent))
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except OSError as exc:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)
        raise OperationalError(f"cannot write {path}: {exc}") from exc


def read_source(path: str, max_bytes: int) -> bytes:
    try:
        size = os.path.getsize(path)
    except OSError as exc:
        raise OperationalError(f"cannot stat {path}: {exc}") from exc
    if size > max_bytes:
        raise OperationalError(
            f"{path} is {size} bytes, over the {max_bytes} byte cap "
            "(raise --max-bytes up to the hard ceiling)")
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as exc:
        raise OperationalError(f"cannot read {path}: {exc}") from exc
    return data


def default_sibling(path: str, suffix: str) -> str:
    """sales-export.csv -> sales-export.clean.csv (any source extension)."""
    base = str(Path(path).with_suffix(""))
    return f"{base}{suffix}"


# ---------------------------------------------------------------------------
# Loading: encoding detection, delimiter sniffing, parsing
# ---------------------------------------------------------------------------

def detect_encoding(data: bytes) -> str:
    """Pick a decoding for the source bytes (lossless whenever possible)."""
    if data.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        return "utf-16"
    try:
        data.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        pass
    for enc in ("cp1252",):
        try:
            data.decode(enc)
            return enc
        except UnicodeDecodeError:
            pass
    return "latin-1"          # total 1:1 byte mapping - never fails


def count_line_endings(data: bytes) -> dict:
    return {
        "crlf": data.count(b"\r\n"),
        "lf": data.count(b"\n") - data.count(b"\r\n"),
        "cr": data.count(b"\r") - data.count(b"\r\n"),
    }


def sniff_delimiter(text: str):
    """Vote on a delimiter by field-count consistency over sample lines.

    Returns (delimiter, stats). Comma wins ties (conservative default).
    """
    lines = [ln for ln in text.splitlines() if ln.strip()][:SNIFF_LINES]
    if not lines:
        return ",", {}
    stats = {}
    best = None
    for cand in DELIMITER_CANDIDATES:
        counts = []
        for ln in lines:
            try:
                row = next(csv.reader([ln], delimiter=cand))
            except csv.Error:
                continue          # over-size or malformed line: no vote
            counts.append(len(row))
        if not counts:
            continue
        modal = max(set(counts), key=counts.count)
        consistency = counts.count(modal) / len(counts)
        stats[cand if cand != "\t" else "tab"] = {
            "modal_fields": modal, "consistency": round(consistency, 4)}
        if modal < 2:
            continue
        score = (consistency, modal)
        if best is None or score > best[0]:
            best = (score, cand)
    if best is None:
        return ",", stats
    return best[1], stats


def parse_table(text: str, delimiter: str):
    """Parse decoded text into (header_row, rows, notes).

    'header_row' is the first parsed row (the loader does not decide
    what the *real* header is - promote_header does, with consent).
    Raises OperationalError when a field exceeds the size ceiling.
    NUL bytes are stripped at load on every Python version (the 3.10
    csv reader rejects them outright); they are counted by the triage
    scan as C13 control characters, so the removal is visible.
    """
    if "\x00" in text:
        text = text.replace("\x00", "")
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    rows = []
    try:
        for row in reader:
            if len(row) > MAX_FIELDS:
                raise OperationalError(
                    f"row has {len(row)} fields, over the {MAX_FIELDS} cap")
            rows.append(row)
    except csv.Error as exc:
        raise OperationalError(f"csv parse failure: {exc}") from exc
    # Drop trailing empty parse artifacts (blank trailing lines).
    while rows and all(cell == "" for cell in rows[-1]):
        rows.pop()
    notes = []
    quoted_fields = sum(
        1 for row in rows for cell in row
        if cell[:1] == '"' and cell[-1:] == '"' and len(cell) > 1)
    if quoted_fields:
        notes.append(f"{quoted_fields} quoted fields re-serialized")
    return rows[0] if rows else [], rows[1:], notes


def serialize_state(state) -> str:
    """Canonical serialization: comma, QUOTE_MINIMAL, LF, UTF-8 text."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow(state["header"])
    for row in state["rows"]:
        writer.writerow(row)
    return out.getvalue()


def state_hash(state) -> str:
    return sha256_bytes(serialize_state(state).encode("utf-8"))


def make_state(header, rows, row_numbers=None) -> dict:
    n = len(rows)
    if row_numbers is None:
        row_numbers = list(range(1, n + 1))
    return {
        "header": list(header),
        "rows": [list(r) for r in rows],
        "row_numbers": row_numbers,
    }


def slugify(name: str, index: int) -> str:
    text = name.strip().lower()
    text = SLUG_STRIP_RE.sub("_", text)
    text = re.sub(r"_+", "_", text).strip("_")
    return text if text else f"column_{index + 1}"


def parse_number_cell(value: str, style: str):
    """Parse one numeric candidate under a separator style.

    Returns (number, flags) or (None, None) when the cell is not
    numeric under this style. Handles currency prefixes/suffixes,
    percent signs, NBSP thin spaces and parenthesized negatives.
    """
    s = value.strip().replace("\u00a0", " ").replace("\u202f", "")
    flags = set()
    if not s:
        return None, None
    percent = s.endswith("%")
    if percent:
        flags.add("percent")
        s = s[:-1].strip()
    negative_paren = s.startswith("(") and s.endswith(")")
    if negative_paren:
        flags.add("paren_negative")
        s = s[1:-1].strip()
    if percent and negative_paren:
        return None, None
    for ch in CURRENCY_CHARS:
        s = s.replace(ch, "")
    s = s.strip()
    if not s:
        return None, None
    if style == "us":
        pattern = US_NUMERIC_RE
        thousands, decimal = ",", "."
    elif style == "eu":
        pattern = EU_NUMERIC_RE
        thousands, decimal = ".", ","
    else:
        pattern = PLAIN_NUMERIC_RE
        thousands, decimal = None, "."
    if not pattern.match(s):
        return None, None
    if thousands and thousands in s:
        flags.add("thousands")
    if thousands:
        s = s.replace(thousands, "")
    if decimal == ",":
        s = s.replace(",", ".")
    try:
        number = float(s)
    except ValueError:
        return None, None
    if negative_paren:
        number = -number
    return number, flags


def parse_date_cell(value: str, fmt: str):
    """Strictly parse one date candidate; None on any mismatch."""
    s = value.strip()
    if not s:
        return None
    try:
        parsed = datetime.strptime(s, fmt)
    except ValueError:
        return None
    if fmt == "%Y%m%d" and len(s) != 8:
        return None
    if any(part in fmt for part in ("%H", "%M", "%S")):
        return parsed
    return parsed.date()


def is_formula_risky(value: str) -> bool:
    """OWASP CSV-injection starters: = + @ tab CR, plus a leading
    dash that is not part of a number."""
    if value == "":
        return False
    if value.startswith(FORMULA_STARTERS):
        return True
    if value.startswith("-") and len(value) > 1 and \
            not PLAIN_NUMERIC_RE.match(value[1:]):
        return True
    return False


# ---------------------------------------------------------------------------
# Triage: read-only diagnosis
# ---------------------------------------------------------------------------

@dataclass
class ColumnProfile:
    index: int
    name: str
    nonnull: int = 0
    distinct: int = 0
    constant_value: str = None
    numeric_style: str = None
    numeric_cells: int = 0
    numeric_flags: set = field(default_factory=set)
    date_fmt: str = None
    date_ambiguous: bool = False
    boolish: bool = False
    bool_canonical: bool = False
    mixed: bool = False

    def as_dict(self):
        out = {
            "index": self.index, "name": self.name,
            "nonnull": self.nonnull, "distinct": self.distinct,
        }
        if self.constant_value is not None:
            out["constant_value"] = sanitize_preview(self.constant_value)
        if self.numeric_style:
            out["numeric_style"] = self.numeric_style
            out["numeric_decorated"] = bool(self.numeric_flags)
        if self.date_fmt:
            out["date_fmt"] = self.date_fmt
            out["date_ambiguous"] = self.date_ambiguous
        if self.boolish:
            out["boolish"] = True
            out["bool_canonical"] = self.bool_canonical
        if self.mixed:
            out["mixed"] = True
        return out


@dataclass
class Finding:
    code: str
    count: int
    detail: str


def looks_like_header(row) -> bool:
    """Header heuristic: enough non-empty cells, none purely numeric."""
    nonempty = [c for c in row if c.strip()]
    if len(nonempty) < 2 or len(nonempty) < max(2, len(row) // 2):
        return False
    return all(c.strip() and not PLAIN_NUMERIC_RE.match(c.strip())
               for c in nonempty)


def detect_trailing_junk(rows, header_len):
    """Count junk rows at the tail (summary rows / near-empty rows)."""
    count = 0
    for row in reversed(rows[-MAX_TAIL_SCAN_ROWS:]):
        first = next((c for c in row if c.strip()), "")
        probe = first.strip().lower()
        if any(probe.startswith(p) for p in TRAILING_PREFIXES):
            count += 1
            continue
        nonempty = [c for c in row if c.strip()]
        if len(nonempty) <= 1 and len(row) >= header_len - 1 and count > 0:
            count += 1
            continue
        break
    return count


def profile_columns(header, rows):
    """Typing profiles for plan decisions. *rows* must already be the
    structural preview (as the ops leave it), so type votes are not
    poisoned by junk rows. Raw cell defects (whitespace, null tokens,
    control characters, formula starters) are counted separately by
    the triage scan."""
    profiles = []
    for idx in range(len(header)):
        prof = ColumnProfile(index=idx, name=header[idx])
        cells = [row[idx] if idx < len(row) else None for row in rows]
        values = [v for v in cells if v is not None]
        trimmed = [v.strip() for v in values]
        nonnull = [v for v in trimmed
                   if v != "" and v.lower() not in NULL_TOKENS]
        prof.nonnull = len(nonnull)
        distinct_vals = set()
        for v in nonnull[:MAX_DISTINCT_TRACKED]:
            distinct_vals.add(v)
        prof.distinct = len(distinct_vals)
        # a constant needs repetition: with a single non-null value the
        # column says nothing (otherwise 1-row files lose every column)
        if nonnull and len(nonnull) >= 2 and prof.distinct == 1:
            prof.constant_value = nonnull[0]
        # numeric vote per style
        best_style, best_count, best_flags = None, 0, set()
        for style in ("us", "eu", "plain"):
            hit = 0
            flags = set()
            for v in nonnull:
                number, cell_flags = parse_number_cell(v, style)
                if number is not None:
                    hit += 1
                    flags |= cell_flags
            if hit > best_count:
                best_style, best_count, best_flags = style, hit, flags
        total = max(len(nonnull), 1)
        if nonnull and best_count / total >= TYPE_RATE:
            prof.numeric_style = best_style
            prof.numeric_cells = best_count
            prof.numeric_flags = best_flags
        # date formats
        if nonnull:
            hits = []
            for fmt in DATE_FORMATS:
                hit = sum(1 for v in nonnull if parse_date_cell(v, fmt))
                if hit / total >= TYPE_RATE:
                    hits.append(fmt)
            if hits:
                prof.date_fmt = hits[0]
                if {"%d/%m/%Y", "%m/%d/%Y"}.issubset(set(hits)) or \
                        {"%d-%m-%Y", "%m-%d-%Y"}.issubset(set(hits)):
                    prof.date_ambiguous = True
        # boolean vocabulary: needs at least two distinct values, else
        # a constant column of 0/1 is just a constant
        if nonnull and prof.distinct >= 2:
            vocab = {v.lower() for v in nonnull}
            if vocab and vocab <= set(BOOL_VOCAB):
                prof.bool_canonical = vocab <= {"true", "false"}
                prof.boolish = not prof.bool_canonical or len(vocab) > 1
        # mixed types: nothing dominates
        typed = (
            (prof.numeric_style is not None) or
            (prof.date_fmt is not None) or
            prof.bool_canonical)
        if nonnull and not typed and prof.distinct > 1:
            numeric_share = best_count / total
            if 0.1 <= numeric_share <= 0.9:
                prof.mixed = True
        profiles.append(prof)
    return profiles


def triage_file(path, max_bytes):
    """Full read-only diagnosis. Returns the report dict."""
    data = read_source(path, max_bytes)
    if len(data) == 0:
        raise CriticalDamage("C19", "the file is empty - nothing to clean")
    encoding = detect_encoding(data)
    try:
        text = data.decode(encoding)
    except (UnicodeDecodeError, LookupError) as exc:
        raise OperationalError(f"cannot decode as {encoding}: {exc}") from exc
    delimiter, sniff_stats = sniff_delimiter(text)
    header, rows, parse_notes = parse_table(text, delimiter)
    if not rows and not header:
        raise CriticalDamage("C19", "no parseable rows - nothing to clean")
    if not any(cell.strip() for cell in header) and not rows:
        raise CriticalDamage("C19", "no parseable content - nothing to clean")
    line_stats = count_line_endings(data)
    findings = []
    if encoding != "utf-8":
        findings.append(Finding(
            "C00", 1, f"source decodes as {encoding}, not plain UTF-8"))
    if delimiter != ",":
        label = "tab" if delimiter == "\t" else repr(delimiter)
        findings.append(Finding("C01", 1, f"delimiter {label}"))
    header_scan = [header] + rows[:MAX_HEADER_SCAN_ROWS]
    promote_index = 0
    if header and not looks_like_header(header):
        for i, row in enumerate(header_scan[1:], start=1):
            if looks_like_header(row):
                promote_index = i
                break
    if promote_index:
        findings.append(Finding(
            "C16", promote_index,
            f"{promote_index} preamble row(s) before the real header"))
    # rebase structure on the detected real header
    if promote_index:
        real_header = header_scan[promote_index]
        data_rows = rows[promote_index:]
    else:
        real_header = header
        data_rows = rows
    width = len(real_header)
    # Structural preview: simulate exactly the op sequence that runs
    # before the typing-dependent operations (promote, repeated-header
    # and trailing-junk removal, control-char sanitization, trim,
    # null-token normalization, short-row padding). Typing profiles
    # and duplicate counts then see the data the ops will leave.
    preview_state = make_state(real_header, data_rows)
    if promote_index:
        op_promote_header(preview_state, {"row_index": promote_index},
                          None)
    op_drop_repeated_headers(preview_state, {}, None)
    op_drop_trailing_rows(
        preview_state, {"prefixes": TRAILING_PREFIXES}, None)
    # frozen copy: the ops below mutate rows in place, but the raw-defect
    # scan and the ragged-row measurement must see the PRE-op damage
    structural_rows = [list(r) for r in preview_state["rows"]]
    op_sanitize_control_chars(preview_state, {}, None)
    op_trim_cells(preview_state, {}, None)
    op_normalize_nulls(preview_state, {}, None)
    op_pad_short_rows(preview_state, {}, None)
    # the preview models the fully-consented execution, and any apply
    # that actually runs has every RISKY step consented - so the
    # quarantine (which removes overlong rows before the typing ops)
    # belongs in the preview too
    op_quarantine_ragged_rows(preview_state, {}, None)
    preview_rows = preview_state["rows"]
    if not data_rows:
        findings.append(Finding(
            "C19", 1, "header only - the file has no data rows"))
    # raw cell defects are scanned on the structural rows (pre-trim),
    # because the plan must *see* the damage the ops will repair;
    # NUL bytes were stripped at load on every Python version and are
    # counted here so the removal is visible in the C13 finding
    nul_cells = text.count("\x00")
    ws_cells = 0
    null_cells = 0
    ctrl_cells = nul_cells
    formula_cells = 0
    for row in structural_rows:
        for cell in row:
            if cell != cell.strip() and cell.strip() != "":
                ws_cells += 1
            if cell != "" and cell.strip().lower() in NULL_TOKENS:
                null_cells += 1
            if CTRL_RE.search(cell):
                ctrl_cells += 1
            if is_formula_risky(cell.strip()):
                formula_cells += 1
    profiles = profile_columns(real_header, preview_rows) \
        if preview_rows else []
    # ragged rows (measured on the structural preview, before padding)
    short_rows = [i for i, r in enumerate(structural_rows, start=1)
                  if len(r) < width]
    long_rows = [i for i, r in enumerate(structural_rows, start=1)
                 if len(r) > width]
    for i in short_rows:
        findings.append(Finding("C02", 1, f"data row {i}: short row"))
    for i in long_rows:
        findings.append(Finding("C02", 1, f"data row {i}: overlong row"))
    header_names = [h.strip() for h in real_header]
    dup = len(header_names) - len(set(header_names))
    if dup:
        findings.append(Finding("C03", dup, "duplicate header names"))
    empty_headers = sum(1 for h in header_names if h == "")
    if empty_headers:
        findings.append(Finding(
            "C03", empty_headers, "empty header names"))
    if any(h != slugify(h, i) for i, h in enumerate(real_header)):
        findings.append(Finding(
            "C14", 1, "header names are not identifier-safe"))
    # whitespace / nulls / control chars / formulas across all cells
    if ws_cells:
        findings.append(Finding(
            "C04", ws_cells, "cells with outer whitespace"))
    if null_cells:
        findings.append(Finding(
            "C05", null_cells, "non-empty null tokens"))
    if ctrl_cells:
        findings.append(Finding(
            "C13", ctrl_cells, "cells containing control characters"))
    if formula_cells:
        findings.append(Finding(
            "C20", formula_cells,
            "cells that could execute as formulas in a spreadsheet"))
    # typing findings
    for p in profiles:
        if p.numeric_style in ("us", "eu") and (
                p.numeric_flags or p.numeric_style == "eu"
                or p.numeric_cells < p.nonnull):
            findings.append(Finding(
                "C06", p.numeric_cells,
                f"column {p.name!r}: formatted numerics "
                f"({p.numeric_style} style)"))
        elif p.numeric_style == "plain" and p.numeric_flags:
            findings.append(Finding(
                "C06", p.numeric_cells,
                f"column {p.name!r}: currency/percent decoration"))
        if p.date_fmt and p.date_fmt not in CANON_DATE_FMTS:
            amb = " (US/EU ambiguous)" if p.date_ambiguous else ""
            findings.append(Finding(
                "C07", p.nonnull,
                f"column {p.name!r}: dates as {p.date_fmt}{amb}"))
        if p.boolish and not p.bool_canonical:
            findings.append(Finding(
                "C15", p.nonnull,
                f"column {p.name!r}: boolean vocabulary"))
        if p.mixed:
            findings.append(Finding(
                "C09", p.nonnull,
                f"column {p.name!r}: mixed types (reported only)"))
        if p.nonnull == 0:
            findings.append(Finding(
                "C10", 1, f"column {p.name!r}: empty"))
        elif p.constant_value is not None and p.distinct == 1:
            findings.append(Finding(
                "C10", 1,
                f"column {p.name!r}: constant "
                f"{sanitize_preview(p.constant_value)!r}"))
    # duplicates (measured on the full preview, post-trim, exactly as
    # the dedupe op will see them)
    seen, dup_rows = {}, 0
    for r in preview_rows:
        key = tuple(c for c in r)
        if key in seen:
            dup_rows += 1
        seen[key] = True
    if dup_rows:
        findings.append(Finding(
            "C08", dup_rows, "exact duplicate rows"))
    # repeated header rows
    repeated = sum(1 for r in data_rows
                   if [c.strip() for c in r] == header_names)
    if repeated:
        findings.append(Finding(
            "C18", repeated, "repeated header rows inside the data"))
    trailing = detect_trailing_junk(data_rows, width)
    if trailing:
        findings.append(Finding(
            "C17", trailing, "trailing summary/junk rows"))
    mixed_endings = sum(
        1 for v in line_stats.values() if v > 0) > 1
    if mixed_endings:
        variants = [k for k, v in line_stats.items() if v > 0]
        findings.append(Finding(
            "C12", 1, f"mixed line endings: {'/'.join(variants)}"))
    if any("quoted fields" in n for n in parse_notes):
        quoted = int(parse_notes[0].split()[0])
        findings.append(Finding(
            "C11", quoted, "quoted fields re-serialized"))
    return {
        "schema": REPORT_SCHEMA,
        "file": {
            "path": str(path), "bytes": len(data),
            "sha256": sha256_bytes(data),
            "encoding": encoding, "delimiter": delimiter,
            "line_endings": line_stats,
            "delimiter_sniff": sniff_stats,
        },
        "structure": {
            "header_row": 1 + promote_index if promote_index else 1,
            "rows": len(data_rows), "fields": width,
            "short_rows": len(short_rows), "long_rows": len(long_rows),
            "header_names": list(real_header),
        },
        "defects": [f.__dict__ for f in findings],
        "columns": [p.as_dict() for p in profiles],
        "parse_notes": parse_notes,
    }


# ---------------------------------------------------------------------------
# Plan builder
# ---------------------------------------------------------------------------

def op_specs():
    """The operation registry: tier, codes, one-line semantics."""
    return {
        "transcode": (SAFE, ("C00",),
                      "decode source with the detected encoding, emit UTF-8"),
        "resniff_delimiter": (SAFE, ("C01",),
                              "re-parse with the sniffed delimiter, emit comma"),
        "promote_header": (RISKY, ("C16",),
                           "drop preamble rows, promote the real header"),
        "drop_repeated_headers": (RISKY, ("C18",),
                                  "drop rows equal to the header"),
        "drop_trailing_rows": (RISKY, ("C17",),
                               "drop trailing summary/junk rows"),
        "normalize_newlines": (SAFE, ("C12",),
                               "re-serialize with LF line endings"),
        "sanitize_control_chars": (SAFE, ("C13",),
                                   "strip control characters from cells"),
        "trim_cells": (SAFE, ("C04",),
                       "strip outer whitespace from every cell"),
        "normalize_nulls": (SAFE, ("C05",),
                            "map null tokens to empty cells"),
        "slugify_headers": (SAFE, ("C03", "C14"),
                            "rename headers to identifier-safe slugs"),
        "pad_short_rows": (SAFE, ("C02",),
                           "pad short rows with empty cells"),
        "quarantine_ragged_rows": (RISKY, ("C02",),
                                   "move overlong rows to quarantine"),
        "coerce_numeric": (RISKY, ("C06",),
                           "reformat formatted numerics to plain numbers"),
        "coerce_date": (RISKY, ("C07",),
                        "reformat dates to ISO 8601"),
        "coerce_bool": (RISKY, ("C15",),
                        "map boolean vocabularies to true/false"),
        "dedupe_rows": (RISKY, ("C08",),
                        "drop exact duplicate rows, keep first"),
        "drop_empty_columns": (RISKY, ("C10",),
                               "drop columns with no non-null values"),
        "drop_constant_columns": (RISKY, ("C10",),
                                  "drop columns with a single constant value"),
        "neutralize_formulas": (RISKY, ("C20",),
                                "prefix formula-risky cells with an apostrophe"),
    }


PLAN_ORDER = [
    "transcode", "resniff_delimiter", "promote_header",
    "drop_repeated_headers", "drop_trailing_rows", "normalize_newlines",
    "sanitize_control_chars", "trim_cells", "normalize_nulls",
    "slugify_headers", "pad_short_rows", "quarantine_ragged_rows",
    "coerce_numeric", "coerce_date", "coerce_bool", "dedupe_rows",
    "drop_empty_columns", "drop_constant_columns", "neutralize_formulas",
]


def build_plan(report, profile="standard", neutralize=False):
    """Turn a triage report into an ordered, reviewable edit list."""
    steps = []
    codes = {f["code"]: f for f in report["defects"]}
    specs = op_specs()
    pending = []

    def add(op, params, rationale, impact):
        tier, op_codes, _ = specs[op]
        step = {
            "seq": len(steps) + 1, "op": op, "tier": tier,
            "codes": list(op_codes), "params": params,
            "rationale": rationale, "impact": impact,
        }
        steps.append(step)
        if tier == RISKY:
            pending.extend(op_codes)
        return step

    if "C00" in codes:
        add("transcode", {"encoding": report["file"]["encoding"]},
            codes["C00"]["detail"], {"count": 1})
    if "C01" in codes:
        delim = report["file"]["delimiter"]
        add("resniff_delimiter", {"from": delim},
            codes["C01"]["detail"], {"count": 1})
    if "C16" in codes:
        add("promote_header",
            {"row_index": report["structure"]["header_row"] - 1},
            codes["C16"]["detail"],
            {"rows": codes["C16"]["count"]})
    if "C18" in codes:
        add("drop_repeated_headers", {},
            codes["C18"]["detail"], {"rows": codes["C18"]["count"]})
    if "C17" in codes:
        add("drop_trailing_rows", {"prefixes": TRAILING_PREFIXES},
            codes["C17"]["detail"], {"rows": codes["C17"]["count"]})
    if "C12" in codes:
        add("normalize_newlines",
            {"counts": report["file"]["line_endings"]},
            codes["C12"]["detail"], {"count": 1})
    if "C13" in codes:
        add("sanitize_control_chars", {},
            codes["C13"]["detail"], {"cells": codes["C13"]["count"]})
    if "C04" in codes:
        add("trim_cells", {},
            codes["C04"]["detail"], {"cells": codes["C04"]["count"]})
    if "C05" in codes:
        add("normalize_nulls", {"tokens": sorted(NULL_TOKENS)},
            codes["C05"]["detail"], {"cells": codes["C05"]["count"]})
    if "C03" in codes or "C14" in codes:
        detail = codes.get("C03", codes.get("C14"))["detail"]
        add("slugify_headers", {}, detail,
            {"columns": report["structure"]["fields"]})
    short = report["structure"]["short_rows"]
    if short:
        add("pad_short_rows", {},
            f"{short} row(s) have fewer fields than the header",
            {"rows": short})
    longn = report["structure"]["long_rows"]
    if longn:
        add("quarantine_ragged_rows", {},
            f"{longn} row(s) have extra fields - quarantined, never cut",
            {"rows": longn})
    # value coercion (profile-gated; params use post-slugify names)
    slug_names = slug_header_names(
        report["structure"].get("header_names", []))

    def slug_col(col):
        idx = col.get("index")
        if idx is not None and idx < len(slug_names):
            return slug_names[idx]
        return slugify(col["name"], idx or 0)

    numeric_cols, date_cols, bool_cols = {}, {}, []
    for col in report["columns"]:
        if profile != "conservative":
            # only columns with actual decoration or EU style need
            # coercion - plain dot-decimal numbers are already canonical
            if (col.get("numeric_decorated") or
                    col.get("numeric_style") == "eu"):
                numeric_cols[slug_col(col)] = {
                    "style": col.get("numeric_style", "us")}
            if (col.get("date_fmt") and
                    col["date_fmt"] not in CANON_DATE_FMTS):
                date_cols[slug_col(col)] = col["date_fmt"]
            if col.get("boolish") and not col.get("bool_canonical"):
                bool_cols.append(slug_col(col))
    if numeric_cols:
        cells = codes.get("C06", {}).get("count", 0)
        add("coerce_numeric", {"columns": numeric_cols},
            "formatted numerics (currency / thousands / percent) "
            "rewritten as plain numbers",
            {"cells": cells, "columns": sorted(numeric_cols)})
    if date_cols:
        amb = [n for n, f in date_cols.items() if f in
               ("%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y", "%m-%d-%Y")]
        add("coerce_date", {"columns": date_cols},
            "dates rewritten as ISO 8601 using the detected format"
            + ("; US/EU ambiguity unresolved - consent decides" if amb
               else ""),
            {"cells": len(date_cols), "columns": sorted(date_cols)})
    if bool_cols:
        add("coerce_bool", {"columns": sorted(bool_cols)},
            "boolean vocabulary mapped to true/false",
            {"columns": sorted(bool_cols)})
    if "C08" in codes:
        add("dedupe_rows", {"keep": "first"},
            codes["C08"]["detail"], {"rows": codes["C08"]["count"]})
    empty_cols = [slug_col(c) for c in report["columns"]
                  if c["nonnull"] == 0]
    if empty_cols:
        add("drop_empty_columns", {"columns": empty_cols},
            "columns with no non-null values",
            {"columns": empty_cols})
    const_cols = [slug_col(c) for c in report["columns"]
                  if c.get("constant_value") is not None]
    if const_cols and profile != "conservative":
        add("drop_constant_columns", {"columns": const_cols},
            "columns holding a single constant value",
            {"columns": const_cols})
    if neutralize and "C20" in codes:
        add("neutralize_formulas", {},
            "cells that could execute as formulas are prefixed with ' "
            "(OWASP CSV-injection defense)",
            {"cells": codes["C20"]["count"]})

    risky = any(s["tier"] == RISKY for s in steps)
    verdict = ("consent-required" if risky else
               "cleanable" if (steps or codes) else "healthy")
    return {
        "schema": PLAN_SCHEMA,
        "file": report["file"],
        "structure": report["structure"],
        "profile": profile,
        "verdict": verdict,
        "steps": steps,
        "pending_consent": sorted(set(pending)),
    }


# ---------------------------------------------------------------------------
# Operation execution
# ---------------------------------------------------------------------------

@dataclass
class OpOutcome:
    op: str
    tier: str
    codes: list
    params: dict
    rows_in: int = 0
    rows_out: int = 0
    rows_dropped: int = 0
    rows_quarantined: int = 0
    cells_examined: int = 0
    cells_changed: int = 0
    dropped_evidence: list = field(default_factory=list)
    quarantine_rows: list = field(default_factory=list)
    samples: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    def to_record(self, seq, state_digest, skipped=False):
        rec = {
            "schema": LEDGER_SCHEMA, "kind": "op", "seq": seq,
            "op": self.op, "tier": self.tier, "codes": list(self.codes),
            "params": self.params, "skipped": skipped,
            "rows_in": self.rows_in, "rows_out": self.rows_out,
            "rows_dropped": self.rows_dropped,
            "rows_quarantined": self.rows_quarantined,
            "cells_examined": self.cells_examined,
            "cells_changed": self.cells_changed,
            "state_sha256": state_digest,
            "evidence": {
                "samples": self.samples[:MAX_SAMPLES],
                "samples_listed": min(len(self.samples), MAX_SAMPLES),
                "dropped_rows": self.dropped_evidence[:MAX_DROPS_LISTED],
                "dropped_rows_listed": min(
                    len(self.dropped_evidence), MAX_DROPS_LISTED),
                "notes": self.notes,
            },
        }
        return rec


def _add_sample(outcome, state, ridx, col_name, before, after):
    if len(outcome.samples) < MAX_SAMPLES:
        outcome.samples.append({
            "row": ridx, "col": sanitize_preview(str(col_name)),
            "before": sanitize_preview(before),
            "after": sanitize_preview(after),
        })


def op_transcode(state, params, ctx):
    out = OpOutcome("transcode", SAFE, ["C00"], dict(params))
    out.rows_in = out.rows_out = len(state["rows"])
    out.notes.append(f"source decoded as {params.get('encoding')}; "
                     "output written as UTF-8 without BOM")
    return out


def op_resniff_delimiter(state, params, ctx):
    out = OpOutcome("resniff_delimiter", SAFE, ["C01"], dict(params))
    out.rows_in = out.rows_out = len(state["rows"])
    frm = params.get("from")
    label = "tab" if frm == "\t" else repr(frm)
    out.notes.append(f"source parsed with {label} delimiter; "
                     "output written comma-delimited")
    return out


def op_promote_header(state, params, ctx):
    out = OpOutcome("promote_header", RISKY, ["C16"], dict(params))
    idx = int(params.get("row_index", 0))
    all_rows = [state["header"]] + state["rows"]
    out.rows_in = len(state["rows"])
    if idx <= 0 or idx >= len(all_rows):
        out.rows_out = len(state["rows"])
        out.notes.append("no preamble to promote - skipped")
        return out
    if looks_like_header(state["header"]):
        out.rows_out = len(state["rows"])
        out.notes.append(
            "current header already looks like a header - skipped "
            "(replay safety check)")
        return out
    if not looks_like_header(all_rows[idx]):
        out.rows_out = len(state["rows"])
        out.notes.append(
            "resolved header row does not look like a header - skipped "
            "(replay safety check)")
        return out
    dropped = all_rows[:idx]
    state["header"] = list(all_rows[idx])
    state["rows"] = [list(r) for r in all_rows[idx + 1:]]
    state["row_numbers"] = list(range(1, len(state["rows"]) + 1))
    out.rows_out = len(state["rows"])
    out.rows_dropped = len(dropped)
    for i, row in enumerate(dropped, start=1):
        if len(out.dropped_evidence) < MAX_DROPS_LISTED:
            out.dropped_evidence.append({
                "row": i,
                "reason": "preamble row removed while promoting the "
                          "real header",
                "preview": [sanitize_preview(c) for c in row[:8]],
            })
    out.notes.append(
        f"row {idx + 1} in file order promoted to header; "
        f"{len(dropped)} preamble row(s) dropped and recorded")
    return out


def op_drop_repeated_headers(state, params, ctx):
    out = OpOutcome("drop_repeated_headers", RISKY, ["C18"],
                    dict(params))
    out.rows_in = len(state["rows"])
    header_key = tuple(h.strip() for h in state["header"])
    kept_rows, kept_nums, dropped = [], [], []
    for row, num in zip(state["rows"], state["row_numbers"]):
        if tuple(c.strip() for c in row) == header_key:
            dropped.append((num, row))
        else:
            kept_rows.append(row)
            kept_nums.append(num)
    state["rows"] = kept_rows
    state["row_numbers"] = kept_nums
    out.rows_out = len(kept_rows)
    out.rows_dropped = len(dropped)
    for num, row in dropped[:MAX_DROPS_LISTED]:
        out.dropped_evidence.append({
            "row": num, "reason": "repeated header row",
            "preview": [sanitize_preview(c) for c in row[:8]]})
    return out


def op_drop_trailing_rows(state, params, ctx):
    out = OpOutcome("drop_trailing_rows", RISKY, ["C17"], dict(params))
    prefixes = tuple(p.lower() for p in params.get("prefixes", []))
    out.rows_in = len(state["rows"])
    drop_from = len(state["rows"])
    for row in reversed(state["rows"][-MAX_TAIL_SCAN_ROWS:]):
        first = next((c for c in row if c.strip()), "")
        probe = first.strip().lower()
        nonempty = [c for c in row if c.strip()]
        if (probe.startswith(prefixes) if prefixes else False) or (
                len(nonempty) <= 1 and drop_from < len(state["rows"])):
            drop_from -= 1
        else:
            break
    dropped = list(zip(state["rows"][drop_from:],
                       state["row_numbers"][drop_from:]))
    state["rows"] = state["rows"][:drop_from]
    state["row_numbers"] = state["row_numbers"][:drop_from]
    out.rows_out = len(state["rows"])
    out.rows_dropped = len(dropped)
    for row, num in dropped[:MAX_DROPS_LISTED]:
        out.dropped_evidence.append({
            "row": num, "reason": "trailing summary/junk row",
            "preview": [sanitize_preview(c) for c in row[:8]]})
    return out


def op_normalize_newlines(state, params, ctx):
    out = OpOutcome("normalize_newlines", SAFE, ["C12"], dict(params))
    out.rows_in = out.rows_out = len(state["rows"])
    out.notes.append("output serialized with LF line endings")
    return out


def op_sanitize_control_chars(state, params, ctx):
    out = OpOutcome("sanitize_control_chars", SAFE, ["C13"],
                    dict(params))
    out.rows_in = out.rows_out = len(state["rows"])
    for ridx, row in enumerate(state["rows"], start=1):
        for cidx, cell in enumerate(row):
            out.cells_examined += 1
            if CTRL_RE.search(cell):
                cleaned = CTRL_RE.sub("", cell)
                if cleaned != cell:
                    row[cidx] = cleaned
                    out.cells_changed += 1
                    _add_sample(out, state, ridx,
                                state["header"][cidx]
                                if cidx < len(state["header"]) else cidx,
                                cell, cleaned)
    return out


def op_trim_cells(state, params, ctx):
    out = OpOutcome("trim_cells", SAFE, ["C04"], dict(params))
    out.rows_in = out.rows_out = len(state["rows"])
    for ridx, row in enumerate(state["rows"], start=1):
        for cidx, cell in enumerate(row):
            out.cells_examined += 1
            stripped = cell.strip()
            if stripped != cell:
                row[cidx] = stripped
                out.cells_changed += 1
                _add_sample(out, state, ridx,
                            state["header"][cidx]
                            if cidx < len(state["header"]) else cidx,
                            cell, stripped)
    return out


def op_normalize_nulls(state, params, ctx):
    if "tokens" in params:
        tokens = {t.lower() for t in params["tokens"]} | {""}
    else:
        tokens = {t.lower() for t in NULL_TOKENS}
    out = OpOutcome("normalize_nulls", SAFE, ["C05"], dict(params))
    out.rows_in = out.rows_out = len(state["rows"])
    for ridx, row in enumerate(state["rows"], start=1):
        for cidx, cell in enumerate(row):
            out.cells_examined += 1
            if cell != "" and cell.strip().lower() in tokens:
                row[cidx] = ""
                out.cells_changed += 1
                _add_sample(out, state, ridx,
                            state["header"][cidx]
                            if cidx < len(state["header"]) else cidx,
                            cell, "")
    return out


def slug_header_names(header):
    """Deterministic slugified header, shared by the plan builder and
    the slugify op so plan params always match post-slugify names."""
    used = {}
    out = []
    for i, name in enumerate(header):
        slug = slugify(name, i)
        used[slug] = used.get(slug, 0) + 1
        if used[slug] > 1:
            slug = f"{slug}_{used[slug]}"
        out.append(slug)
    return out


def op_slugify_headers(state, params, ctx):
    out = OpOutcome("slugify_headers", SAFE, ["C03", "C14"], dict(params))
    out.rows_in = out.rows_out = len(state["rows"])
    new_header = slug_header_names(state["header"])
    renames = {old: new for old, new in zip(state["header"], new_header)
               if old != new}
    changed = sum(1 for old, new in zip(state["header"], new_header)
                  if old != new)
    state["header"] = new_header
    out.cells_examined = len(new_header)
    out.cells_changed = changed
    out.notes.append("header rename map: " + json.dumps(
        {sanitize_preview(k): v for k, v in renames.items()},
        ensure_ascii=False, sort_keys=True))
    return out


def op_pad_short_rows(state, params, ctx):
    out = OpOutcome("pad_short_rows", SAFE, ["C02"], dict(params))
    out.rows_in = len(state["rows"])
    width = len(state["header"])
    for ridx, row in enumerate(state["rows"], start=1):
        if len(row) < width:
            pad = width - len(row)
            row.extend([""] * pad)
            out.cells_changed += pad
            _add_sample(out, state, ridx, "(row)",
                        f"{len(row) - pad} fields", f"{width} fields")
    out.rows_out = len(state["rows"])
    return out


def op_quarantine_ragged_rows(state, params, ctx):
    out = OpOutcome("quarantine_ragged_rows", RISKY, ["C02"],
                    dict(params))
    out.rows_in = len(state["rows"])
    width = len(state["header"])
    kept_rows, kept_nums = [], []
    for row, num in zip(state["rows"], state["row_numbers"]):
        if len(row) > width:
            entry = {
                "row": num,
                "reason": "overlong row: "
                          f"{len(row)} fields vs {width} columns",
                "cells": [sanitize_preview(c) for c in row],
                "header": list(state["header"]),
            }
            out.quarantine_rows.append(entry)
        else:
            kept_rows.append(row)
            kept_nums.append(num)
    state["rows"] = kept_rows
    state["row_numbers"] = kept_nums
    out.rows_out = len(kept_rows)
    out.rows_quarantined = len(out.quarantine_rows)
    return out


def _col_index(state, name):
    try:
        return state["header"].index(name)
    except ValueError:
        return None


def op_coerce_numeric(state, params, ctx):
    out = OpOutcome("coerce_numeric", RISKY, ["C06"], dict(params))
    out.rows_in = out.rows_out = len(state["rows"])
    failures = 0
    percent_cells = 0
    for col_name, spec in sorted(params.get("columns", {}).items()):
        cidx = _col_index(state, col_name)
        if cidx is None:
            out.notes.append(
                f"skipped column {col_name!r}: not present in this file")
            continue
        style = spec.get("style", "us") if isinstance(spec, dict) else "us"
        for ridx, row in enumerate(state["rows"], start=1):
            if cidx >= len(row):
                continue
            cell = row[cidx]
            out.cells_examined += 1
            if cell == "":
                continue
            number, flags = parse_number_cell(cell, style)
            if number is None:
                if cell.strip().lower() in NULL_TOKENS:
                    continue
                failures += 1
                continue
            if "percent" in flags:
                percent_cells += 1
            rendered = fmt_num(number)
            if rendered != cell:
                row[cidx] = rendered
                out.cells_changed += 1
                _add_sample(out, state, ridx, col_name, cell, rendered)
    if failures:
        out.notes.append(
            f"{failures} cell(s) did not parse under the resolved "
            "style and were left unchanged")
    if percent_cells:
        out.notes.append(
            f"{percent_cells} percent cell(s) recorded as their "
            "numeric part (45% -> 45); the unit lives in this note")
    return out


def op_coerce_date(state, params, ctx):
    out = OpOutcome("coerce_date", RISKY, ["C07"], dict(params))
    out.rows_in = out.rows_out = len(state["rows"])
    failures = 0
    for col_name, fmt in sorted(params.get("columns", {}).items()):
        cidx = _col_index(state, col_name)
        if cidx is None:
            out.notes.append(
                f"skipped column {col_name!r}: not present in this file")
            continue
        for ridx, row in enumerate(state["rows"], start=1):
            if cidx >= len(row):
                continue
            cell = row[cidx]
            out.cells_examined += 1
            if cell == "":
                continue
            parsed = parse_date_cell(cell, fmt)
            if parsed is None:
                if cell.strip().lower() in NULL_TOKENS:
                    continue
                failures += 1
                continue
            rendered = parsed.isoformat(sep=" ") if isinstance(
                parsed, datetime) else parsed.isoformat()
            if rendered != cell:
                row[cidx] = rendered
                out.cells_changed += 1
                _add_sample(out, state, ridx, col_name, cell, rendered)
    if failures:
        out.notes.append(
            f"{failures} cell(s) did not match the resolved format "
            "and were left unchanged")
    return out


def op_coerce_bool(state, params, ctx):
    out = OpOutcome("coerce_bool", RISKY, ["C15"], dict(params))
    out.rows_in = out.rows_out = len(state["rows"])
    for col_name in params.get("columns", []):
        cidx = _col_index(state, col_name)
        if cidx is None:
            out.notes.append(
                f"skipped column {col_name!r}: not present in this file")
            continue
        for ridx, row in enumerate(state["rows"], start=1):
            if cidx >= len(row):
                continue
            cell = row[cidx]
            out.cells_examined += 1
            canonical = BOOL_VOCAB.get(cell.strip().lower())
            if canonical is not None and canonical != cell:
                row[cidx] = canonical
                out.cells_changed += 1
                _add_sample(out, state, ridx, col_name, cell, canonical)
    return out


def op_dedupe_rows(state, params, ctx):
    out = OpOutcome("dedupe_rows", RISKY, ["C08"], dict(params))
    out.rows_in = len(state["rows"])
    seen = {}
    kept_rows, kept_nums = [], []
    for row, num in zip(state["rows"], state["row_numbers"]):
        key = tuple(row)
        if key in seen:
            if len(out.dropped_evidence) < MAX_DROPS_LISTED:
                out.dropped_evidence.append({
                    "row": num,
                    "reason": "duplicate of row "
                              f"{seen[key]} (keep-first policy)",
                    "preview": [sanitize_preview(c) for c in row[:8]]})
        else:
            seen[key] = num
            kept_rows.append(row)
            kept_nums.append(num)
    state["rows"] = kept_rows
    state["row_numbers"] = kept_nums
    out.rows_out = len(kept_rows)
    out.rows_dropped = out.rows_in - out.rows_out
    return out


def _drop_columns(state, col_names):
    """Remove columns by name; returns (dropped, kept_names_map)."""
    drop_idx = set()
    for name in col_names:
        cidx = _col_index(state, name)
        if cidx is not None:
            drop_idx.add(cidx)
    if not drop_idx:
        return [], []
    dropped = [state["header"][i] for i in sorted(drop_idx)]
    keep = [i for i in range(len(state["header"])) if i not in drop_idx]
    state["header"] = [state["header"][i] for i in keep]
    state["rows"] = [[row[i] for i in keep if i < len(row)]
                     for row in state["rows"]]
    return dropped, keep


def op_drop_empty_columns(state, params, ctx):
    out = OpOutcome("drop_empty_columns", RISKY, ["C10"], dict(params))
    out.rows_in = out.rows_out = len(state["rows"])
    dropped, _ = _drop_columns(state, params.get("columns", []))
    if dropped:
        out.notes.append("dropped empty column(s): " + ", ".join(
            sanitize_preview(d) for d in dropped))
    else:
        out.notes.append("no empty columns present - skipped")
    return out


def op_drop_constant_columns(state, params, ctx):
    out = OpOutcome("drop_constant_columns", RISKY, ["C10"],
                    dict(params))
    out.rows_in = out.rows_out = len(state["rows"])
    dropped, _ = _drop_columns(state, params.get("columns", []))
    if dropped:
        out.notes.append("dropped constant column(s): " + ", ".join(
            sanitize_preview(d) for d in dropped))
    else:
        out.notes.append("no constant columns present - skipped")
    return out


def op_neutralize_formulas(state, params, ctx):
    out = OpOutcome("neutralize_formulas", RISKY, ["C20"], dict(params))
    out.rows_in = out.rows_out = len(state["rows"])
    for ridx, row in enumerate(state["rows"], start=1):
        for cidx, cell in enumerate(row):
            out.cells_examined += 1
            stripped = cell.strip()
            risky = stripped.startswith(FORMULA_STARTERS) or (
                stripped.startswith("-")
                and not PLAIN_NUMERIC_RE.match(stripped[1:]))
            if risky and cell and not cell.startswith("'"):
                neutralized = "'" + cell
                row[cidx] = neutralized
                out.cells_changed += 1
                _add_sample(out, state, ridx,
                            state["header"][cidx]
                            if cidx < len(state["header"]) else cidx,
                            cell, neutralized)
    return out


OP_FUNCS = {
    "transcode": op_transcode,
    "resniff_delimiter": op_resniff_delimiter,
    "promote_header": op_promote_header,
    "drop_repeated_headers": op_drop_repeated_headers,
    "drop_trailing_rows": op_drop_trailing_rows,
    "normalize_newlines": op_normalize_newlines,
    "sanitize_control_chars": op_sanitize_control_chars,
    "trim_cells": op_trim_cells,
    "normalize_nulls": op_normalize_nulls,
    "slugify_headers": op_slugify_headers,
    "pad_short_rows": op_pad_short_rows,
    "quarantine_ragged_rows": op_quarantine_ragged_rows,
    "coerce_numeric": op_coerce_numeric,
    "coerce_date": op_coerce_date,
    "coerce_bool": op_coerce_bool,
    "dedupe_rows": op_dedupe_rows,
    "drop_empty_columns": op_drop_empty_columns,
    "drop_constant_columns": op_drop_constant_columns,
    "neutralize_formulas": op_neutralize_formulas,
}


# ---------------------------------------------------------------------------
# Apply: execute a plan and write the flight recorder
# ---------------------------------------------------------------------------

def check_consent(steps, consented):
    """Return the list of steps that still need consent."""
    blockers = []
    for step in steps:
        if step.get("tier") == RISKY:
            needed = set(step["codes"])
            if not needed <= set(consented):
                blockers.append(step)
    return blockers


def apply_plan(report, plan, consented):
    """Execute every step. Raises ConsentRequired before running
    anything if risky steps are unconsented. Returns (state, outcomes,
    digests, quarantines, accounting); digests[i] is the state hash
    after step i+1."""
    blockers = check_consent(plan["steps"], consented)
    if blockers:
        raise ConsentRequired(blockers)
    header, rows = _load_rows_from_report(report)
    state = make_state(header, rows)
    outcomes = []
    digests = []
    quarantines = []
    for step in plan["steps"]:
        fn = OP_FUNCS[step["op"]]
        outcome = fn(state, step["params"], None)
        outcomes.append(outcome)
        digests.append(state_hash(state))
        quarantines.extend(outcome.quarantine_rows)
    discovered = len(rows)
    dropped = sum(o.rows_dropped for o in outcomes)
    quarantined = sum(o.rows_quarantined for o in outcomes)
    kept = len(state["rows"])
    accounting = {
        "rows_discovered": discovered,
        "rows_kept": kept,
        "rows_dropped": dropped,
        "rows_quarantined": quarantined,
        "balanced": discovered == kept + dropped + quarantined,
    }
    if not accounting["balanced"]:
        raise OperationalError(
            "accounting invariant violated: "
            f"{discovered} != {kept} + {dropped} + {quarantined} "
            "- failing closed, nothing written")
    return state, outcomes, digests, quarantines, accounting


def _load_rows_from_report(report):
    """Re-parse the source using the triage report's load spec."""
    path = report["file"]["path"]
    data = read_source(path, HARD_MAX_BYTES)
    if sha256_bytes(data) != report["file"]["sha256"]:
        raise OperationalError(
            f"{path} changed since triage - re-run plan before apply")
    text = data.decode(report["file"]["encoding"])
    header, rows, _ = parse_table(text, report["file"]["delimiter"])
    return header, rows


def build_ledger(report, plan, outcomes, digests, accounting,
                 final_digest, out_path, quarantine_path=None):
    """Assemble the flight recorder: header record, one record per
    applied op (each carrying the state hash after that op), and the
    accounting footer."""
    records = [{
        "schema": LEDGER_SCHEMA, "kind": "header",
        "original": {
            "path": report["file"]["path"],
            "sha256": report["file"]["sha256"],
            "bytes": report["file"]["bytes"],
        },
        "load": {
            "encoding": report["file"]["encoding"],
            "delimiter": report["file"]["delimiter"],
        },
        "structure": {
            "rows_discovered": accounting["rows_discovered"],
            "fields": report["structure"].get("fields", 0),
        },
        "plan_verdict": plan["verdict"],
        "engine_version": VERSION,
        "output": out_path,
    }]
    for step, outcome, digest in zip(plan["steps"], outcomes, digests):
        records.append(outcome.to_record(step["seq"], digest))
    records.append({
        "schema": LEDGER_SCHEMA, "kind": "footer",
        "ops_applied": len(outcomes),
        "accounting": accounting,
        "final_state_sha256": final_digest,
        "quarantine": quarantine_path,
    })
    return records


def write_ledger(path, records, protected, force):
    text = "".join(
        json.dumps(rec, ensure_ascii=False, sort_keys=False) + "\n"
        for rec in records)
    atomic_write_text(path, text, protected, force)


def read_ledger(path):
    """Parse and structurally validate a ledger file."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            lines = [ln for ln in fh.read().splitlines() if ln.strip()]
    except OSError as exc:
        raise OperationalError(f"cannot read ledger {path}: {exc}") from exc
    records = []
    for i, ln in enumerate(lines, start=1):
        try:
            rec = json.loads(ln)
        except json.JSONDecodeError as exc:
            raise OperationalError(
                f"ledger line {i} is not JSON: {exc}") from exc
        if not isinstance(rec, dict) or rec.get("schema") != LEDGER_SCHEMA:
            raise OperationalError(
                f"ledger line {i} is not a {LEDGER_SCHEMA} record")
        records.append(rec)
    if not records or records[0].get("kind") != "header":
        raise OperationalError("ledger is missing its header record")
    if records[-1].get("kind") != "footer":
        raise OperationalError("ledger is missing its footer record")
    ops = [r for r in records if r.get("kind") == "op"]
    for expect, rec in enumerate(ops, start=1):
        if rec.get("seq") != expect:
            raise OperationalError(
                f"ledger op sequence broken: expected {expect}, "
                f"got {rec.get('seq')}")
    specs = op_specs()
    for rec in ops:
        if rec["op"] not in specs:
            raise OperationalError(
                f"ledger references unknown op {rec['op']!r}")
        if rec.get("tier") != specs[rec["op"]][0]:
            raise OperationalError(
                f"ledger op {rec['op']} tier drift: {rec.get('tier')}")
    return records


def _replay_state(records, upto, original_path=None):
    """Reconstruct the state after `upto` ops from the original."""
    header_rec = records[0]
    ops = [r for r in records if r.get("kind") == "op"]
    upto = max(0, min(upto, len(ops)))
    src = original_path or header_rec["original"]["path"]
    data = read_source(src, HARD_MAX_BYTES)
    if sha256_bytes(data) != header_rec["original"]["sha256"]:
        raise OperationalError(
            f"original {src} no longer matches the ledger checksum")
    text = data.decode(header_rec["load"]["encoding"])
    header, rows, _ = parse_table(text, header_rec["load"]["delimiter"])
    state = make_state(header, rows)
    digests = [state_hash(state)]
    for rec in ops[:upto]:
        fn = OP_FUNCS[rec["op"]]
        fn(state, rec["params"], None)
        digests.append(state_hash(state))
    return state, digests, ops


def write_quarantine(path, quarantines, header, protected, force):
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    # the header captured when the row was quarantined (before any
    # later column drops) keeps the sidecar self-describing
    side_header = list(header)
    for entry in quarantines:
        if entry.get("header"):
            side_header = entry["header"]
            break
    writer.writerow(["_row", "_reason"] + side_header)
    for entry in quarantines:
        writer.writerow([entry["row"], entry["reason"]] + entry["cells"])
    atomic_write_text(path, out.getvalue(), protected, force)


# ---------------------------------------------------------------------------
# Replay: apply a recorded recipe to a new export
# ---------------------------------------------------------------------------

def load_clean_csv(path, max_bytes):
    """Load a file the way a cleaned artifact is expected to parse:
    sniffed encoding + delimiter (tolerant), rows as strings."""
    data = read_source(path, max_bytes)
    encoding = detect_encoding(data)
    text = data.decode(encoding)
    delimiter, _ = sniff_delimiter(text)
    header, rows, _ = parse_table(text, delimiter)
    return make_state(header, rows)


def _replay_targets_present(state, rec):
    """Do the columns this op targets exist in the current state?"""
    params = rec.get("params", {})
    targets = params.get("columns", [])
    if isinstance(targets, dict):
        targets = list(targets)
    if not targets:
        return True, []
    header = set(state["header"])
    missing = [t for t in targets if t not in header]
    return (not missing), missing


def replay_ledger(new_path, records, max_bytes):
    """Apply a ledger's resolved recipe to a different file.

    Load-normalization ops are re-evaluated against the new file (the
    loader sniffs it independently). Ops whose target columns are
    absent are skipped and reported. Returns (state, skipped, notes,
    accounting, quarantines).
    """
    data = read_source(new_path, max_bytes)
    header_rec = records[0]
    same_file = sha256_bytes(data) == header_rec["original"]["sha256"]
    encoding = detect_encoding(data)
    text = data.decode(encoding)
    delimiter, _ = sniff_delimiter(text)
    header, rows, _ = parse_table(text, delimiter)
    state = make_state(header, rows)
    skipped = []
    notes = []
    quarantines = []
    total_dropped = 0
    ops = [r for r in records if r.get("kind") == "op"]
    for rec in ops:
        op = rec["op"]
        if op == "transcode":
            if encoding == "utf-8":
                notes.append(
                    f"op {rec['seq']} transcode: skipped - new file is "
                    "already plain UTF-8")
            else:
                notes.append(
                    f"op {rec['seq']} transcode: new file decoded as "
                    f"{encoding}")
            continue
        if op == "resniff_delimiter":
            if delimiter == ",":
                notes.append(
                    f"op {rec['seq']} resniff_delimiter: skipped - new "
                    "file is already comma-delimited")
            else:
                notes.append(
                    f"op {rec['seq']} resniff_delimiter: new file "
                    f"parsed with {delimiter!r}")
            continue
        present, missing = _replay_targets_present(state, rec)
        if not present:
            skipped.append({
                "op": op, "seq": rec["seq"],
                "reason": "target column(s) not present: "
                          + ", ".join(sanitize_preview(m) for m in missing)})
            continue
        outcome = OP_FUNCS[op](state, rec["params"], None)
        total_dropped += outcome.rows_dropped
        quarantines.extend(outcome.quarantine_rows)
        notes.extend(
            f"op {rec['seq']} {op}: {note}" for note in outcome.notes)
    discovered = len(rows)
    quarantined = len(quarantines)
    kept = len(state["rows"])
    accounting = {
        "rows_discovered": discovered,
        "rows_kept": kept,
        "rows_dropped": total_dropped,
        "rows_quarantined": quarantined,
        "balanced": discovered == kept + total_dropped + quarantined,
    }
    if not accounting["balanced"]:
        raise OperationalError(
            "replay accounting invariant violated: "
            f"{discovered} != {kept} + {total_dropped} + {quarantined} "
            "- failing closed, nothing written")
    if same_file:
        notes.insert(0, "new file is byte-identical to the ledger's "
                        "original - exact replay")
    return state, skipped, notes, accounting, quarantines


# ---------------------------------------------------------------------------
# Verify: flight-recorder integrity
# ---------------------------------------------------------------------------

def verify_ledger(out_path, ledger_path, deep, original_path, max_bytes):
    """Check a cleaned artifact against its ledger.

    Shallow mode: structure, accounting balance, and the final state
    hash of the output. Deep mode additionally replays every op from
    the original and compares all intermediate state hashes.
    """
    records = read_ledger(ledger_path)
    header_rec, footer = records[0], records[-1]
    ops = [r for r in records if r.get("kind") == "op"]
    checks = []
    acc = footer.get("accounting", {})
    balanced = (acc.get("balanced") is True and
                acc.get("rows_discovered") ==
                acc.get("rows_kept", 0) + acc.get("rows_dropped", 0) +
                acc.get("rows_quarantined", 0))
    checks.append(("ledger accounting balances", balanced))
    out_state = load_clean_csv(out_path, max_bytes)
    out_digest = state_hash(out_state)
    checks.append(("output state matches ledger final state",
                   out_digest == footer.get("final_state_sha256")))
    if deep:
        _, digests, _ = _replay_state(
            records, len(ops), original_path)
        per_op = all(
            rec.get("state_sha256") == dig
            for rec, dig in zip(ops, digests[1:]))
        checks.append(("deep replay reproduces every op state", per_op))
        checks.append(("deep replay reproduces the final state",
                       digests[-1] == footer.get("final_state_sha256")))
    src = original_path or header_rec["original"]["path"]
    status = _original_status(src, header_rec)
    if status is None:
        checks.append((
            "original not available - checksum not re-checked "
            "(use --deep with --original to force)", True))
    else:
        checks.append(("original still matches the recorded checksum",
                       status))
    return checks, records


def _original_status(src, header_rec):
    """True/False when the original can be read, None when absent."""
    try:
        data = read_source(src, HARD_MAX_BYTES)
    except OperationalError:
        return None
    return sha256_bytes(data) == header_rec["original"]["sha256"]


# ---------------------------------------------------------------------------
# Diff: row-level delta between two files
# ---------------------------------------------------------------------------

def diff_files(path_a, path_b, max_bytes):
    from collections import Counter
    state_a = load_clean_csv(path_a, max_bytes)
    state_b = load_clean_csv(path_b, max_bytes)
    count_a = Counter(tuple(r) for r in state_a["rows"])
    count_b = Counter(tuple(r) for r in state_b["rows"])
    removed = count_a - count_b
    added = count_b - count_a
    kept = count_a & count_b
    removed_samples = []
    remaining = dict(removed)
    for row, num in zip(state_a["rows"], state_a["row_numbers"]):
        key = tuple(row)
        if remaining.get(key, 0) > 0:
            remaining[key] -= 1
            if len(removed_samples) < SNIPPET_ROWS:
                removed_samples.append({
                    "row": num,
                    "cells": [sanitize_preview(c) for c in row[:8]]})
    added_samples = []
    remaining = dict(added)
    for row, num in zip(state_b["rows"], state_b["row_numbers"]):
        key = tuple(row)
        if remaining.get(key, 0) > 0:
            remaining[key] -= 1
            if len(added_samples) < SNIPPET_ROWS:
                added_samples.append({
                    "row": num,
                    "cells": [sanitize_preview(c) for c in row[:8]]})
    return {
        "schema": REPORT_SCHEMA,
        "a": {"path": path_a, "rows": len(state_a["rows"])},
        "b": {"path": path_b, "rows": len(state_b["rows"])},
        "identical_rows": sum(kept.values()),
        "removed_rows": sum(removed.values()),
        "added_rows": sum(added.values()),
        "removed_samples": removed_samples,
        "added_samples": added_samples,
    }


# ---------------------------------------------------------------------------
# Human-readable charts
# ---------------------------------------------------------------------------

def code_tiers():
    tiers = {}
    for _op, (tier, codes, _doc) in op_specs().items():
        for c in codes:
            tiers.setdefault(c, set()).add(tier)
    return {c: "/".join(sorted(t)) for c, t in tiers.items()}


def chart_triage(report, plan):
    f = report["file"]
    s = report["structure"]
    tiers = code_tiers()
    lines = []
    delim = f["delimiter"]
    delim_label = "tab" if delim == "\t" else repr(delim)
    lines.append(
        f"  SOURCE      {f['path']} - {f['bytes']} bytes, "
        f"{f['encoding']}, delimiter {delim_label}")
    lines.append(
        f"  STRUCTURE   {s['rows']} rows x {s['fields']} fields "
        f"(header at file row {s['header_row']})")
    if report["defects"]:
        lines.append("  DIAGNOSIS")
        for d in report["defects"]:
            tier = tiers.get(d["code"], "report-only")
            lines.append(
                f"   [{d['code']}] {d['detail'][:70]}  x{d['count']}"
                f"  ({tier})")
    else:
        lines.append("  DIAGNOSIS   clean - no defects found")
    verdict = plan["verdict"].upper()
    lines.append(f"  verdict     : {verdict}")
    if plan["pending_consent"]:
        lines.append(
            "  pending     : " + " ".join(plan["pending_consent"])
            + "  (risky ops wait for --consent)")
    return "\n".join(lines)


def chart_plan(plan):
    lines = [
        f"  PLAN        {len(plan['steps'])} operation(s), "
        f"profile {plan['profile']}, verdict {plan['verdict']}",
    ]
    for s in plan["steps"]:
        impact = ", ".join(
            f"{k} {v}" for k, v in s["impact"].items()) or "n/a"
        lines.append(
            f"   {s['seq']:>2}. {s['op']:<24} {s['tier']:<6} "
            f"[{'/'.join(s['codes'])}] {impact}")
        lines.append(f"        {s['rationale'][:76]}")
    if plan["pending_consent"]:
        lines.append(
            "  consent     : " + " ".join(plan["pending_consent"])
            + "  (--consent CODES to allow)")
    return "\n".join(lines)


def chart_apply(base, plan, outcomes, accounting, written, dry):
    lines = []
    tag = "  DRY RUN    " if dry else "  LEDGER      "
    lines.append(
        f"  PLAN        {len(plan['steps'])} operation(s) "
        f"({sum(1 for s in plan['steps'] if s['tier'] == SAFE)} SAFE, "
        f"{sum(1 for s in plan['steps'] if s['tier'] == RISKY)} RISKY)")
    lines.append("  OPERATIONS")
    for outcome in outcomes:
        changed = (f"rows {outcome.rows_in}->{outcome.rows_out}"
                   if outcome.rows_in != outcome.rows_out
                   else f"rows {outcome.rows_out}")
        cells = (f", {outcome.cells_changed} cells changed"
                 if outcome.cells_changed else "")
        drops = (f", {outcome.rows_dropped} dropped"
                 if outcome.rows_dropped else "")
        quar = (f", {outcome.rows_quarantined} quarantined"
                if outcome.rows_quarantined else "")
        lines.append(
            f"   {outcome.op:<24} {outcome.tier:<6} {changed}"
            f"{cells}{drops}{quar}")
    lines.append("  ACCOUNTING - every row accounted for")
    lines.append(f"   rows discovered : {accounting['rows_discovered']}")
    lines.append(f"   kept            : {accounting['rows_kept']}")
    lines.append(f"   dropped         : {accounting['rows_dropped']}")
    lines.append(
        f"   quarantined     : {accounting['rows_quarantined']}")
    lines.append(
        f"   ledger balanced : "
        f"{'YES' if accounting['balanced'] else 'NO'}")
    if dry:
        lines.append("  nothing written (dry run)")
    else:
        for label, path in written:
            lines.append(f"  {tag.strip():<12} {label}: {path}")
    return "\n".join(lines)


def chart_rewind(records, upto, out_path):
    ops = [r for r in records if r.get("kind") == "op"]
    lines = [
        f"  LEDGER      {len(ops)} recorded operation(s)",
        f"  REWOUND     to state {upto} "
        f"({'the original file' if upto == 0 else ops[upto - 1]['op']})",
    ]
    if upto == 0:
        lines.append("  output      : byte-identical copy of the original")
    else:
        applied = ", ".join(o["op"] for o in ops[:upto])
        lines.append(f"  applied     : {applied}")
    lines.append(f"  OUTPUT      {out_path}")
    return "\n".join(lines)


def chart_replay(new_path, state, skipped, notes, accounting):
    lines = [
        f"  RECIPE      replayed onto {new_path}",
        f"  RESULT      {accounting['rows_discovered']} rows in, "
        f"{accounting['rows_kept']} kept, {accounting['rows_dropped']} "
        f"dropped, {accounting['rows_quarantined']} quarantined",
    ]
    if skipped:
        lines.append(f"  SKIPPED     {len(skipped)} op(s):")
        for s in skipped:
            lines.append(
                f"   op {s['seq']} {s['op']}: {s['reason'][:70]}")
    if notes:
        lines.append("  NOTES")
        for n in notes[:SNIPPET_ROWS]:
            lines.append(f"   {n[:78]}")
    return "\n".join(lines)


def chart_verify(checks):
    lines = ["  FLIGHT RECORDER VERIFY"]
    ok = True
    for name, passed in checks:
        lines.append(f"   {'PASS' if passed else 'FAIL'}  {name}")
        ok = ok and passed
    lines.append(f"  verdict     : {'VERIFIED' if ok else 'TAMPERED'}")
    return "\n".join(lines), ok


def chart_diff(report):
    lines = [
        f"  A           {report['a']['path']} "
        f"({report['a']['rows']} rows)",
        f"  B           {report['b']['path']} "
        f"({report['b']['rows']} rows)",
        f"  identical   : {report['identical_rows']} rows",
        f"  removed from A : {report['removed_rows']}",
        f"  added in B     : {report['added_rows']}",
    ]
    for sample in report["removed_samples"][:SNIPPET_ROWS]:
        cells = " | ".join(sample["cells"][:4])
        lines.append(f"   - row {sample['row']}: {cells[:70]}")
    for sample in report["added_samples"][:SNIPPET_ROWS]:
        cells = " | ".join(sample["cells"][:4])
        lines.append(f"   + row {sample['row']}: {cells[:70]}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Selfcheck: engine invariants
# ---------------------------------------------------------------------------

SELFCHECK_SAMPLE = (
    "\ufeffQUARTERLY REPORT - do not edit\r\n"
    "Region;Invoice;Amount EUR;Due Date;Active;Notes;Extra;;Junk\r\n"
    "West;INV-001;  1.234,56 \u20ac ;31.03.2026;yes;ok;1;;const\r\n"
    "West;INV-001;  1.234,56 \u20ac ;31.03.2026;yes;ok;1;;const\r\n"
    "East;INV-002;780,50;15.04.2026;no;=cmd|' /C calc';1;;const\r\n"
    "East;INV-003;999;01.05.2026;y;NA;1;;const\r\n"
    "Region;Invoice;Amount EUR;Due Date;Active;Notes;Extra;;Junk\r\n"
    "South;INV-004;42,00;07.05.2026;y;fine;1;toomany;const;extra\r\n"
    "South;INV-005;-;09.05.2026;n;\x00ctrl;1;;const\r\n"
    "Total;;;;;;;\r\n"
)


def _selfcheck_case(tmp, consent=True, neutralize=True, force=False):
    tmp.mkdir(parents=True, exist_ok=True)
    src = tmp / "sample.csv"
    src.write_text(SELFCHECK_SAMPLE, encoding="utf-8", newline="")
    import contextlib
    import io as _io
    out, err = _io.StringIO(), _io.StringIO()
    args = ["apply", str(src), "--auto", "-o", str(tmp / "clean.csv"),
            "--ledger", str(tmp / "ledger.jsonl"),
            "--quarantine", str(tmp / "q.csv")]
    if neutralize:
        args.append("--neutralize-formulas")
    if force:
        args.append("--force")
    if consent:
        args += ["--consent", ",".join(
            c for c in DEFECT_CATALOGUE if c not in REPORT_ONLY)]
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(args)
    return code, out.getvalue(), err.getvalue()


def selfcheck():
    """Prove the engine invariants on a synthetic worst-case file."""
    results = []

    def check(name, ok, detail=""):
        results.append((name, bool(ok), detail))

    import shutil
    import tempfile
    from pathlib import Path as _P
    tmp = _P(tempfile.mkdtemp(prefix="rewind-selfcheck-"))
    try:
        # 1. registry completeness
        specs = op_specs()
        check("every ordered op has a spec and a function",
              all(op in specs and op in OP_FUNCS for op in PLAN_ORDER)
              and set(PLAN_ORDER) == set(OP_FUNCS) == set(specs))
        # 2. catalogue contiguity and coverage
        expected = [f"C{i:02d}" for i in range(21)]
        check("defect catalogue is contiguous C00..C20",
              list(DEFECT_CATALOGUE) == expected)
        covered = {c for _o, (_t, codes, _d) in specs.items() for c in codes}
        check("every code is fixed by an op or report-only",
              set(DEFECT_CATALOGUE) <= covered | REPORT_ONLY)
        # 3. consent gate blocks before anything runs
        code, _out, _err = _selfcheck_case(tmp / "gate", consent=False)
        gate_ok = code == EXIT_CONSENT and not (
            tmp / "gate" / "clean.csv").exists()
        check("unconsented risky ops exit 4 and write nothing", gate_ok)
        # 4. full run + determinism (same paths, so the ledger's
        # recorded paths are identical across runs)
        d1 = tmp / "run1"
        c1, _, _ = _selfcheck_case(d1)
        saved_out = (d1 / "clean.csv").read_bytes()
        saved_ledger = (d1 / "ledger.jsonl").read_bytes()
        c2, _, _ = _selfcheck_case(d1, force=True)
        same_out = (d1 / "clean.csv").read_bytes() == saved_out
        same_ledger = (d1 / "ledger.jsonl").read_bytes() == saved_ledger
        check("apply is deterministic (identical output + ledger)",
              same_out and same_ledger)
        # 5. idempotence: cleaning the output is a no-op
        report = triage_file(str(d1 / "clean.csv"), HARD_MAX_BYTES)
        plan = build_plan(report)
        check("cleaned output re-triages as healthy",
              plan["verdict"] == "healthy")
        # 6. accounting + consent acceptance
        records = read_ledger(str(d1 / "ledger.jsonl"))
        footer = records[-1]
        acc = footer["accounting"]
        check("ledger accounting balances",
              acc["balanced"] and acc["rows_discovered"] ==
              acc["rows_kept"] + acc["rows_dropped"]
              + acc["rows_quarantined"])
        # 7. rewind to 0 is the original, byte for byte
        out, err = _run_cli(
            "rewind", "--ledger", str(d1 / "ledger.jsonl"), "--to", "0",
            "-o", str(d1 / "rewound.csv"))
        original = (d1 / "sample.csv").read_bytes()
        check("rewind --to 0 restores the original bytes",
              (d1 / "rewound.csv").read_bytes() == original)
        # 8. verify (shallow + deep)
        vout, _ = _run_cli(
            "verify", str(d1 / "clean.csv"),
            "--ledger", str(d1 / "ledger.jsonl"), "--deep",
            "--original", str(d1 / "sample.csv"))
        check("verify passes shallow and deep on a real run",
              "VERIFIED" in vout)
        # 9. replay on the identical file reproduces the output
        rout, _ = _run_cli(
            "replay", str(d1 / "sample.csv"),
            "--ledger", str(d1 / "ledger.jsonl"),
            "-o", str(d1 / "replayed.csv"))
        check("replaying the recipe on the original reproduces it",
              (d1 / "replayed.csv").read_bytes() ==
              (d1 / "clean.csv").read_bytes())
        # 10. formula neutralization happened
        text = (d1 / "clean.csv").read_text(encoding="utf-8")
        check("formula-injection cell was neutralized with '",
              "'=cmd" in text)
        # 11. numeric parsing sanity
        n_us, _ = parse_number_cell("1,234.56", "us")
        n_eu, _ = parse_number_cell("1.234,56", "eu")
        check("US/EU numeric styles parse to the same value",
              n_us == n_eu == 1234.56)
        # 12. bool vocabulary maps to canonical values
        check("boolean vocabulary maps onto true/false only",
              set(BOOL_VOCAB.values()) == {"true", "false"})
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    ok = True
    for name, passed, detail in results:
        print(f"  {'PASS' if passed else 'FAIL'}  {name}"
              + (f"  [{detail}]" if detail and not passed else ""))
        ok = ok and passed
    print(f"  selfcheck verdict: "
          f"{'ALL INVARIANTS HOLD' if ok else 'INVARIANT VIOLATED'}")
    return EXIT_OK if ok else EXIT_OP


def _run_cli(*args):
    import contextlib
    import io as _io
    out, err = _io.StringIO(), _io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        main(list(args))
    return out.getvalue(), err.getvalue()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def parse_consent_arg(value):
    codes = [c.strip().upper() for c in value.split(",") if c.strip()]
    for code in codes:
        if code not in DEFECT_CATALOGUE:
            raise OperationalError(
                f"unknown defect code in --consent: {code!r} "
                "(codes are C00..C20)")
    return codes


def load_plan_file(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            plan = json.load(fh)
    except OSError as exc:
        raise OperationalError(f"cannot read plan {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise OperationalError(f"plan is not JSON: {exc}") from exc
    if plan.get("schema") != PLAN_SCHEMA:
        raise OperationalError(
            f"{path} is not a {PLAN_SCHEMA} document")
    for key in ("file", "steps", "verdict"):
        if key not in plan:
            raise OperationalError(f"plan is missing {key!r}")
    return plan


def cmd_triage(args):
    report = triage_file(args.file, args.max_bytes)
    plan = build_plan(report, neutralize=False)
    if args.json:
        payload = dict(report)
        payload["verdict"] = plan["verdict"]
        payload["pending_consent"] = plan["pending_consent"]
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(chart_triage(report, plan))
    return {"healthy": EXIT_OK, "cleanable": EXIT_DIRTY,
            "consent-required": EXIT_CONSENT}[plan["verdict"]]


def cmd_plan(args):
    report = triage_file(args.file, args.max_bytes)
    plan = build_plan(
        report, profile=args.profile,
        neutralize=args.neutralize_formulas)
    out = args.out or default_sibling(args.file, ".plan.json")
    atomic_write_text(out, json.dumps(
        plan, ensure_ascii=False, indent=2) + "\n", [args.file],
        args.force)
    print(chart_plan(plan))
    print(f"  plan        : {out}")
    return {"healthy": EXIT_OK, "cleanable": EXIT_DIRTY,
            "consent-required": EXIT_CONSENT}[plan["verdict"]]


def cmd_apply(args):
    if args.plan:
        plan = load_plan_file(args.plan)
        current = read_source(args.file, args.max_bytes)
        if sha256_bytes(current) != plan["file"]["sha256"]:
            raise OperationalError(
                f"{args.file} changed since the plan was built - "
                "re-run plan")
        base = {"file": plan["file"],
                "structure": plan.get("structure", {})}
    else:
        report = triage_file(args.file, args.max_bytes)
        plan = build_plan(
            report, neutralize=args.neutralize_formulas)
        base = report
    consented = set(parse_consent_arg(args.consent or ""))
    state, outcomes, digests, quarantines, accounting = apply_plan(
        base, plan, consented)
    if not plan["steps"]:
        remaining = sorted({
            f["code"] for f in base.get("defects", [])})
        if remaining:
            print("  nothing to apply - no operation covers the "
                  "remaining defect(s): " + " ".join(remaining))
            print("  (C20 formula cells need --neutralize-formulas; "
                  "C09/C11/C19 are report-only)")
        else:
            print("  nothing to do - the file is already clean")
        return EXIT_OK
    out = args.out or default_sibling(args.file, ".clean.csv")
    ledger_path = args.ledger or default_sibling(args.file,
                                                 ".ledger.jsonl")
    quarantine_path = args.quarantine or default_sibling(
        args.file, ".quarantine.csv")
    outputs = {out, ledger_path, quarantine_path}
    if len(outputs) != 3:
        raise OperationalError(
            "output, ledger and quarantine paths must be distinct")
    written = []
    if not args.dry_run:
        atomic_write_text(out, serialize_state(state), [args.file],
                          args.force)
        records = build_ledger(
            base, plan, outcomes, digests, accounting, digests[-1], out,
            quarantine_path if quarantines else None)
        write_ledger(ledger_path, records, [args.file, out], args.force)
        written.append(("output", out))
        written.append(("ledger", ledger_path))
        if quarantines:
            write_quarantine(quarantine_path, quarantines,
                             state["header"], [args.file, out, ledger_path],
                             args.force)
            written.append(("quarantine", quarantine_path))
    print(chart_apply(base, plan, outcomes, accounting, written,
                      args.dry_run))
    return EXIT_DIRTY


def cmd_rewind(args):
    records = read_ledger(args.ledger)
    ops = [r for r in records if r.get("kind") == "op"]
    upto = args.to
    if not 0 <= upto <= len(ops):
        raise OperationalError(
            f"--to must be between 0 and {len(ops)}")
    original = args.original or records[0]["original"]["path"]
    out = args.out or default_sibling(original, ".rewound.csv")
    if upto == 0:
        data = read_source(original, HARD_MAX_BYTES)
        if sha256_bytes(data) != records[0]["original"]["sha256"]:
            raise OperationalError(
                f"original {original} no longer matches the ledger")
        atomic_write_bytes(out, data, [original], args.force)
    else:
        state, _digests, _ops = _replay_state(
            records, upto, args.original)
        atomic_write_text(out, serialize_state(state), [original],
                          args.force)
    print(chart_rewind(records, upto, out))
    return EXIT_OK


def cmd_replay(args):
    records = read_ledger(args.ledger)
    state, skipped, notes, accounting, quarantines = replay_ledger(
        args.file, records, args.max_bytes)
    out = args.out or default_sibling(args.file, ".clean.csv")
    atomic_write_text(out, serialize_state(state), [args.file],
                      args.force)
    if quarantines:
        qpath = default_sibling(args.file, ".quarantine.csv")
        write_quarantine(qpath, quarantines, state["header"],
                         [args.file, out], args.force)
        notes.append(f"quarantine: {qpath}")
    print(chart_replay(args.file, state, skipped, notes, accounting))
    print(f"  OUTPUT      {out}")
    return EXIT_DIRTY if skipped else EXIT_OK


def cmd_verify(args):
    checks, records = verify_ledger(
        args.out, args.ledger, args.deep, args.original, args.max_bytes)
    chart, ok = chart_verify(checks)
    print(chart)
    return EXIT_OK if ok else EXIT_OP


def cmd_diff(args):
    report = diff_files(args.file_a, args.file_b, args.max_bytes)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(chart_diff(report))
    return EXIT_DIRTY if (report["removed_rows"] or
                          report["added_rows"]) else EXIT_OK


def build_parser():
    parser = argparse.ArgumentParser(
        prog="rewind.py",
        description="csv-rewind - the undo button for data cleaning")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def add_max_bytes(p):
        p.add_argument(
            "--max-bytes", type=int, default=DEFAULT_MAX_BYTES,
            help=f"input size cap in bytes (default {DEFAULT_MAX_BYTES}, "
                 f"hard ceiling {HARD_MAX_BYTES})")

    p = sub.add_parser("triage", help="read-only diagnosis")
    p.add_argument("file")
    p.add_argument("-J", "--json", action="store_true",
                   help="machine-readable report on stdout")
    add_max_bytes(p)
    p.set_defaults(fn=cmd_triage)

    p = sub.add_parser("plan", help="build the proposed edit list")
    p.add_argument("file")
    p.add_argument("-o", "--out")
    p.add_argument("--profile", choices=["standard", "conservative"],
                   default="standard")
    p.add_argument("--neutralize-formulas", action="store_true",
                   help="include the formula-neutralization op")
    p.add_argument("--force", action="store_true")
    add_max_bytes(p)
    p.set_defaults(fn=cmd_plan)

    p = sub.add_parser("apply", help="execute a plan, write the ledger")
    p.add_argument("file")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--plan", help="plan file from `rewind.py plan`")
    group.add_argument("--auto", action="store_true",
                       help="build the plan in memory and run it")
    p.add_argument("--consent", default="",
                   help="comma-separated defect codes to allow")
    p.add_argument("-o", "--out")
    p.add_argument("--ledger")
    p.add_argument("--quarantine")
    p.add_argument("--neutralize-formulas", action="store_true",
                   help="with --auto: also neutralize formula cells")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--force", action="store_true")
    add_max_bytes(p)
    p.set_defaults(fn=cmd_apply)

    p = sub.add_parser(
        "rewind", help="rebuild any earlier state from the ledger")
    p.add_argument("--ledger", required=True)
    p.add_argument("--to", type=int, default=0,
                   help="state to rebuild: 0 = the original file")
    p.add_argument("-o", "--out")
    p.add_argument("--original",
                   help="override the recorded original path")
    p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_rewind)

    p = sub.add_parser(
        "replay", help="apply the recorded recipe to a new file")
    p.add_argument("file")
    p.add_argument("--ledger", required=True)
    p.add_argument("-o", "--out")
    p.add_argument("--force", action="store_true")
    add_max_bytes(p)
    p.set_defaults(fn=cmd_replay)

    p = sub.add_parser(
        "verify", help="check an output against its ledger")
    p.add_argument("out")
    p.add_argument("--ledger", required=True)
    p.add_argument("--deep", action="store_true",
                   help="replay every op and compare all state hashes")
    p.add_argument("--original",
                   help="override the recorded original path")
    add_max_bytes(p)
    p.set_defaults(fn=cmd_verify)

    p = sub.add_parser("diff", help="row-level delta between two files")
    p.add_argument("file_a")
    p.add_argument("file_b")
    p.add_argument("-J", "--json", action="store_true")
    add_max_bytes(p)
    p.set_defaults(fn=cmd_diff)

    p = sub.add_parser("selfcheck", help="engine invariants")
    p.set_defaults(fn=lambda _args: selfcheck())
    return parser


def atomic_write_bytes(path, data, protected, force):
    check_write_path(path, protected, force)
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(
            prefix=".rewind-tmp-", dir=str(Path(path).parent))
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except OSError as exc:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)
        raise OperationalError(f"cannot write {path}: {exc}") from exc


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "max_bytes", None) is not None:
        if args.max_bytes > HARD_MAX_BYTES:
            print("operational error: --max-bytes over the hard ceiling "
                  f"of {HARD_MAX_BYTES}", file=sys.stderr)
            return EXIT_OP
    try:
        return args.fn(args)
    except CriticalDamage as exc:
        print(f"critical: [{exc.code}] {exc.reason}", file=sys.stderr)
        return EXIT_CRITICAL
    except ConsentRequired as exc:
        print(f"{exc}", file=sys.stderr)
        print("risky operations pending - nothing was written:",
              file=sys.stderr)
        for step in exc.blockers:
            print(f"  op {step['seq']} {step['op']} "
                  f"[{'/'.join(step['codes'])}]: "
                  f"{step['rationale']}", file=sys.stderr)
        print("re-run with --consent CODES to allow them",
              file=sys.stderr)
        return EXIT_CONSENT
    except OperationalError as exc:
        print(f"operational error: {exc}", file=sys.stderr)
        return EXIT_OP


if __name__ == "__main__":
    sys.exit(main())
