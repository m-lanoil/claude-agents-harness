#!/usr/bin/env python3
"""Tell whether a review of the Track-record log is due. Reads only; no option writes.

Usage: python3 scripts/check_revisit_due.py [--repo-root <dir>]
Standard library only. Runs from any working directory.
Exit codes: 0 nothing due, 1 a revisit or an eval review is due, 2 bad invocation, or
logs/TRACK_RECORD.md is missing or holds something that could not be read. With 2, stderr names
the line numbers and the problems, never the cell text, and nothing is said about what is due.

Revisit: due 20 entries after the count in the line "Last revisit: <date>, at <n> entries", or
after 0 without that line. An entry is a table row whose first cell is a YYYY-MM-DD date.

Also due once 3 entries since the last revisit used subagents. The line's <n> means that the first
n entries, in file order, came before the revisit. An entry counts once if its Worker chain cell
contains "with subagents", in any letter case. A later entry whose cell mentions subagents in other
words, apart from "without subagents", is noted and not counted.

Eval review: due for a main worker at 5 scored evals and at every 5 more. The main worker is the
first word of the Worker chain cell; "none" and "orchestrator" are one group. An eval is scored if
its Eval result cell starts with "preferred:". Reviews held are optional lines
"Last eval review: <worker>, <date>, at <n> evals"; the latest one per worker counts.

Compactions in logs/compactions.jsonl dated on or after the last revisit are listed for a person to
judge. They never change the exit code.
"""
import argparse
import re
import sys
from datetime import datetime
from pathlib import Path

from summarize_transcripts import read_jsonl
from trace_event import LINE_END, SEPARATOR_CELL, split_row

REPO_ROOT = Path(__file__).resolve().parent.parent
LOG_PATH = Path("logs") / "TRACK_RECORD.md"
COMPACTIONS_PATH = Path("logs") / "compactions.jsonl"

REVISIT_EVERY = 20
REVIEW_EVERY = 5
SUBAGENT_DUE = 3
# Rows written before the last three columns were added to the end of the table.
OLD_ROW_CELLS = 16
PROBLEMS_SHOWN = 5

DATE_COLUMN, CHAIN_COLUMN, EVAL_COLUMN = "Date", "Worker chain", "Eval result"
WORKERS = ("developer", "architect", "content", "researcher", "scout")
ORCHESTRATOR = "orchestrator"
GROUPS = (*WORKERS, ORCHESTRATOR)
SCORED = "preferred:"
NOT_SCORED = ("n/a", "declined")

DATE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
COUNT = r"[0-9]{1,6}"
MAIN_WORKER = re.compile(rf"({'|'.join(GROUPS)}|none)\b.*")
WITH_SUBAGENTS = re.compile(r"\bwith subagents\b", re.IGNORECASE)
WITHOUT_SUBAGENTS = re.compile(r"\bwithout\s+sub-?agents?\b", re.IGNORECASE)
SUBAGENT_MENTION = re.compile(r"sub-?agent", re.IGNORECASE)
# Loose forms find a record line, also one that is mistyped; strict forms read it.
REVISIT_LIKE = re.compile(r"[\s>*_#-]*last\s+revisit\b.*", re.IGNORECASE)
REVISIT_LINE = re.compile(rf"Last revisit: ({DATE}), at ({COUNT}) entries")
REVIEW_LIKE = re.compile(r"[\s>*_#-]*last\s+eval\s+review\b.*", re.IGNORECASE)
REVIEW_LINE = re.compile(rf"Last eval review: ({'|'.join(GROUPS)}), ({DATE}), at ({COUNT}) evals")
# A row that starts like an entry, whether or not the rest of it can be read.
ENTRY_LIKE = re.compile(rf"\s*\|\s*{DATE}\s*(\|.*)?")


def is_date(text):
    """Whether text is a YYYY-MM-DD date that exists."""
    if not re.fullmatch(DATE, text):
        return False
    try:
        datetime.fromisoformat(text)
    except ValueError:
        return False
    return True


# ---------------------------------------------------------------------------
# Track-record log
# ---------------------------------------------------------------------------

class Log:
    """What was read from the log. Anything in problems means that no due check may be made."""

    def __init__(self):
        self.entries = 0
        self.scored = {}     # main worker -> scored evals
        self.with_subagents = []  # position among the entries, from 1, of each entry that counts
        self.near_misses = []     # (position among the entries, line number)
        self.revisit = None  # (date, entries at that time)
        self.revisit_line = None
        self.reviews = {}    # main worker -> (date, scored evals at that time)
        self.problems = []   # (line number, or None for the whole file, text)
        self.notes = []

    def problem(self, number, text):
        self.problems.append((number, text))


def find_header(lines):
    """(index of the log's header row, its cells), or (None, None)."""
    for index, line in enumerate(lines):
        cells = split_row(line)
        if cells and cells[0] == DATE_COLUMN:
            return index, cells
    return None, None


def read_revisit(log, number, line):
    match = REVISIT_LINE.fullmatch(line.strip())
    if not match or not is_date(match.group(1)):
        log.problem(number, 'malformed "Last revisit" line')
    elif log.revisit is not None:
        log.problem(number, 'a second "Last revisit" line')
    else:
        log.revisit, log.revisit_line = (match.group(1), int(match.group(2))), number


def read_review(log, number, line):
    match = REVIEW_LINE.fullmatch(line.strip())
    if not match or not is_date(match.group(2)):
        log.problem(number, 'malformed "Last eval review" line')
        return
    worker, date, count = match.group(1), match.group(2), int(match.group(3))
    # ISO dates sort as text. Of two lines with one date, the later line counts.
    if worker not in log.reviews or date >= log.reviews[worker][0]:
        log.reviews[worker] = (date, count)


def read_entry(log, number, cells, header):
    log.entries += 1
    if len(cells) not in (OLD_ROW_CELLS, len(header)):
        log.problem(number, f"the row has {len(cells)} cells; expected {OLD_ROW_CELLS} or {len(header)}")
        return
    chain_at, eval_at = header.index(CHAIN_COLUMN), header.index(EVAL_COLUMN)
    if max(chain_at, eval_at) >= len(cells):
        log.problem(number, f"the row is too short to hold '{CHAIN_COLUMN}' and '{EVAL_COLUMN}'")
        return
    match = MAIN_WORKER.fullmatch(cells[chain_at])
    if not match:
        log.problem(number, f"'{CHAIN_COLUMN}' does not start with a known worker, 'none' or '{ORCHESTRATOR}'")
        return
    worker = match.group(1) if match.group(1) in WORKERS else ORCHESTRATOR
    chain = cells[chain_at]
    if WITH_SUBAGENTS.search(chain):
        log.with_subagents.append(log.entries)
    elif SUBAGENT_MENTION.search(WITHOUT_SUBAGENTS.sub("", chain)):
        log.near_misses.append((log.entries, number))
    result = cells[eval_at]
    if result.startswith(SCORED):
        log.scored[worker] = log.scored.get(worker, 0) + 1
    elif not result.startswith(NOT_SCORED):
        log.notes.append(f"line {number}: '{EVAL_COLUMN}' is in no known form, not counted as scored")


def read_log(text):
    log, lines = Log(), LINE_END.split(text)
    header_at, header = find_header(lines)
    if header is None:
        log.problem(None, f"no header row starting with '| {DATE_COLUMN} |'")
        return log
    missing = [name for name in (CHAIN_COLUMN, EVAL_COLUMN) if name not in header]
    if missing:
        log.problem(header_at + 1, f"the header row has no column {' or '.join(missing)}")
        return log

    in_table = False  # from the header to the next blank line, every line must be readable
    for index, line in enumerate(lines):
        number = index + 1
        if index == header_at:
            in_table = True
        elif not line.strip():
            in_table = False
        elif REVISIT_LIKE.fullmatch(line):
            read_revisit(log, number, line)
        elif REVIEW_LIKE.fullmatch(line):
            read_review(log, number, line)
        else:
            cells = split_row(line)
            if cells and re.fullmatch(DATE, cells[0]):
                read_entry(log, number, cells, header)
            elif cells is None and (in_table or ENTRY_LIKE.fullmatch(line)):
                log.problem(number, "not a readable table row")
            elif in_table and not all(re.fullmatch(SEPARATOR_CELL, cell) for cell in cells):
                log.problem(number, "the row's first cell is not a YYYY-MM-DD date")

    if log.revisit is not None and log.revisit[1] > log.entries:
        log.problem(log.revisit_line, f'the "Last revisit" line counts {log.revisit[1]} entries, '
                                      f"but the log holds {log.entries}")
    return log


# ---------------------------------------------------------------------------
# Due checks: each returns (due, lines to print)
# ---------------------------------------------------------------------------

def check_revisit(log):
    date, start = log.revisit or (None, 0)
    due_at = start + REVISIT_EVERY
    since = f"last revisit {date} at {start}" if date else "no revisit is recorded, counted from 0"
    entries_due = log.entries >= due_at
    if entries_due:
        lines = [f"revisit due: {log.entries} entries, due at entry {due_at} ({since})"]
    else:
        lines = [f"revisit: {due_at - log.entries} entries left, due at entry {due_at} "
                 f"({log.entries} now; {since})"]

    used = sum(position > start for position in log.with_subagents)
    subagents_due = used >= SUBAGENT_DUE
    if subagents_due:
        lines.append(f"revisit due: {used} entries with subagents since the last revisit, due at {SUBAGENT_DUE}")
    else:
        lines.append(f"subagent entries since the last revisit: {used} of {SUBAGENT_DUE}")
    lines += [f"note: line {number}: '{CHAIN_COLUMN}' mentions subagents without the words 'with subagents', "
              "not counted" for position, number in log.near_misses if position > start]
    return entries_due or subagents_due, lines


def check_reviews(log):
    counts = [f"{worker} {log.scored[worker]}" for worker in GROUPS if worker in log.scored]
    lines, due = [f"evals scored: {', '.join(counts) or 'none'}"], False
    for worker in GROUPS:
        scored = log.scored.get(worker, 0)
        date, reviewed = log.reviews.get(worker, (None, 0))
        if reviewed > scored:
            lines.append(f"note: the last eval review of {worker} counts {reviewed} evals, but {scored} are scored now")
        if scored // REVIEW_EVERY * REVIEW_EVERY > reviewed:
            due = True
            since = f"last review {date} at {reviewed}" if date else "no review is recorded"
            lines.append(f"eval review due: {worker} ({scored} scored; {since})")
    if not due:
        lines.append("eval review: none due")
    return due, lines


# ---------------------------------------------------------------------------
# Compactions
# ---------------------------------------------------------------------------

def has_time(entry):
    """Whether the entry's ts is an ISO 8601 time that starts with a YYYY-MM-DD date."""
    ts = entry.get("ts")
    if not isinstance(ts, str) or not re.fullmatch(DATE, ts[:10]):
        return False
    try:
        datetime.fromisoformat(ts)
    except ValueError:
        return False
    return True


def shown(entry, field):
    value = entry.get(field)
    return "unknown" if value is None else str(value)


def compaction_lines(path, since):
    """Lines on the saved compactions dated on or after since, or on all of them if it is None."""
    try:
        rows, bad = read_jsonl(path)
    except FileNotFoundError:
        return [f"no compaction file ({COMPACTIONS_PATH.as_posix()})"]
    except (OSError, UnicodeDecodeError) as exc:
        return [f"compactions: not checked, the file could not be read ({type(exc).__name__})"]
    timed = [entry for entry in rows if has_time(entry)]
    bad += len(rows) - len(timed)
    listed = [entry for entry in timed if since is None or entry["ts"][:10] >= since]
    lines = [f"compactions {'since ' + since if since else 'saved (no revisit is recorded)'}: {len(listed)}"]
    for entry in sorted(listed, key=lambda e: e["ts"]):
        lines.append(f"  {entry['ts']} {shown(entry, 'session_id')[:8]} {shown(entry, 'model')} "
                     f"{shown(entry, 'trigger')} tokens_before={shown(entry, 'tokens_before')}")
    if bad:
        lines.append(f"  {bad} saved line(s) could not be read and are not listed")
    lines.append("  a person must judge these: the file also holds sessions of other projects, and is only "
                 "updated when scripts/context_size.py runs")
    return lines


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def stop(problems):
    """Print the problems to stderr and exit 2."""
    print("check_revisit_due.py: error: not known whether a review is due", file=sys.stderr)
    for number, text in problems[:PROBLEMS_SHOWN]:
        place = LOG_PATH.as_posix() if number is None else f"{LOG_PATH.as_posix()} line {number}"
        print(f"  {place}: {text}", file=sys.stderr)
    if len(problems) > PROBLEMS_SHOWN:
        print(f"  and {len(problems) - PROBLEMS_SHOWN} more", file=sys.stderr)
    sys.exit(2)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="check_revisit_due.py",
        description="Tell whether a revisit of the Track-record log or an eval review is due.",
    )
    parser.add_argument("--repo-root", default=str(REPO_ROOT), help="repo root; default: the repo holding this script")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    root = Path(args.repo_root)
    try:
        text = (root / LOG_PATH).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        stop([(None, f"missing or unreadable ({type(exc).__name__})")])
    log = read_log(text)
    if log.problems:
        stop(log.problems)

    revisit_due, revisit_lines = check_revisit(log)
    review_due, review_lines = check_reviews(log)
    since = log.revisit[0] if log.revisit else None
    notes = [f"note: {text}" for text in log.notes]
    for line in [*revisit_lines, *review_lines, *notes, *compaction_lines(root / COMPACTIONS_PATH, since)]:
        print(line)
    sys.exit(1 if revisit_due or review_due else 0)


if __name__ == "__main__":
    main()
