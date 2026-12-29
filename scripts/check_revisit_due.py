#!/usr/bin/env python3
"""Tell whether a review of the Track-record log is due. Reads only; no option writes.

Usage: python3 scripts/check_revisit_due.py [--repo-root <dir>]
Standard library only. Runs from any working directory.
Exit codes: 0 nothing due, 1 a revisit or an eval review is due, 2 bad invocation, or
logs/TRACK_RECORD.md is missing, or it or logs/TRACK_RECORD_BUILT.md holds something that could not
be read. With 2, stderr names the file, the line numbers and the problems, never the cell text, and
nothing is said about what is due.

logs/TRACK_RECORD_BUILT.md, which build_track_record.py writes, is read after logs/TRACK_RECORD.md,
if it is there: its rows continue the count. The "Last revisit" and "Last eval review" lines are
read from logs/TRACK_RECORD.md only.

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

Listed for a person, without a change of the exit code:
- each task whose live trace holds a v0.3 outcome and that has no built row;
- the main workers for which none of the 3 latest entries, over both logs, has an Eval result other
  than one starting with "n/a": an eligible task of theirs is offered a baseline eval
  (docs/protocols/BASELINE_EVAL_PROTOCOL.md).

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
BUILT_PATH = Path("logs") / "TRACK_RECORD_BUILT.md"
TRACES_PATH = Path("output") / "intermediate_outputs"
TRACE_PREFIX = "trace_live_"
TRACE_VERSION = "0.3"
COMPACTIONS_PATH = Path("logs") / "compactions.jsonl"

REVISIT_EVERY = 20
REVIEW_EVERY = 5
SUBAGENT_DUE = 3
# Rows written before the last three columns were added to the end of the table.
OLD_ROW_CELLS = 16
PROBLEMS_SHOWN = 5
OFFER_AFTER = 3
NO_EVAL = "n/a"
NOT_EXPORTED = "not exported, or exchange or the build has not run since"

DATE_COLUMN, CHAIN_COLUMN, EVAL_COLUMN = "Date", "Worker chain", "Eval result"
WORKERS = ("developer", "architect", "content", "researcher", "scout")
ORCHESTRATOR = "orchestrator"
GROUPS = (*WORKERS, ORCHESTRATOR)
TASK_COLUMN = "Task ID"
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
# A line of the built file's "Not built" list.
NOT_BUILT_LINE = re.compile(r"- (.+?), delivery [0-9]+: (.*)")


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
        self.near_misses = []     # (position among the entries, its line, as named in the note)
        self.results = []         # (main worker, Eval result) of each readable entry, in order
        self.built_ids = set()    # the task IDs of the built rows
        self.not_built = {}       # task ID -> reason, from the built file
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


def read_entry(log, number, cells, header, counts, file=None):
    """counts: the numbers of cells a row may have. file: named in notes, None for the typed log."""
    log.entries += 1
    place = f"line {number}" if file is None else f"{file.as_posix()} line {number}"
    if len(cells) not in counts:
        log.problem(number, f"the row has {len(cells)} cells; expected {' or '.join(map(str, counts))}")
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
        log.near_misses.append((log.entries, place))
    result = cells[eval_at]
    log.results.append((worker, result))
    if result.startswith(SCORED):
        log.scored[worker] = log.scored.get(worker, 0) + 1
    elif not result.startswith(NOT_SCORED):
        log.notes.append(f"{place}: '{EVAL_COLUMN}' is in no known form, not counted as scored")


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
                read_entry(log, number, cells, header, (OLD_ROW_CELLS, len(header)))
            elif cells is None and (in_table or ENTRY_LIKE.fullmatch(line)):
                log.problem(number, "not a readable table row")
            elif in_table and not all(re.fullmatch(SEPARATOR_CELL, cell) for cell in cells):
                log.problem(number, "the row's first cell is not a YYYY-MM-DD date")
    return log


def read_built(log, text):
    """Add the built file's rows and its "Not built" list to what was read from the typed log."""
    lines = LINE_END.split(text)
    header_at, header = find_header(lines)
    if header is None:
        log.problem(None, f"no header row starting with '| {DATE_COLUMN} |'")
        return
    missing = [name for name in (TASK_COLUMN, CHAIN_COLUMN, EVAL_COLUMN) if name not in header]
    if missing:
        log.problem(header_at + 1, f"the header row has no column {' or '.join(missing)}")
        return

    task_at = header.index(TASK_COLUMN)
    in_table = False
    for index, line in enumerate(lines):
        number = index + 1
        if index == header_at:
            in_table = True
        elif not line.strip():
            in_table = False
        elif not in_table and NOT_BUILT_LINE.fullmatch(line):
            task_id, reason = NOT_BUILT_LINE.fullmatch(line).groups()
            log.not_built[task_id] = reason
        else:
            cells = split_row(line)
            if cells and re.fullmatch(DATE, cells[0]):
                read_entry(log, number, cells, header, (len(header),), BUILT_PATH)
                if len(cells) == len(header):
                    log.built_ids.add(cells[task_at])
            elif cells is None and (in_table or ENTRY_LIKE.fullmatch(line)):
                log.problem(number, "not a readable table row")
            elif in_table and not all(re.fullmatch(SEPARATOR_CELL, cell) for cell in cells):
                log.problem(number, "the row's first cell is not a YYYY-MM-DD date")


def read_logs(root):
    """The Log of both files, and whether there is a built file. Stops if nothing may be said."""
    try:
        text = (root / LOG_PATH).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        stop([(None, f"missing or unreadable ({type(exc).__name__})")])
    log = read_log(text)
    typed_problems, log.problems = log.problems, []

    built = True
    try:
        read_built(log, (root / BUILT_PATH).read_text(encoding="utf-8"))
    except FileNotFoundError:
        built = False
    except (OSError, UnicodeDecodeError) as exc:
        log.problem(None, f"unreadable ({type(exc).__name__})")

    # The line may count built rows, so it is checked once both files are read.
    if not log.problems and log.revisit is not None and log.revisit[1] > log.entries:
        holds = "logs hold" if built else "log holds"
        typed_problems.append((log.revisit_line, f'the "Last revisit" line counts {log.revisit[1]} entries, '
                                                 f"but the {holds} {log.entries}"))
    if typed_problems:
        stop(typed_problems)
    if log.problems:
        stop(log.problems, BUILT_PATH)
    return log, built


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
    lines += [f"note: {place}: '{CHAIN_COLUMN}' mentions subagents without the words 'with subagents', "
              "not counted" for position, place in log.near_misses if position > start]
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


def eval_offer_line(log):
    """The main workers whose latest entries hold neither a run nor a declined eval."""
    due = []
    for worker in GROUPS:
        latest = [result for name, result in log.results if name == worker][-OFFER_AFTER:]
        if latest and all(result.startswith(NO_EVAL) for result in latest):
            due.append(worker)
    return f"eval offer due for an eligible task: {', '.join(due) or 'none'}"


# ---------------------------------------------------------------------------
# Closed tasks
# ---------------------------------------------------------------------------

def closed_task_lines(root, log):
    """A line for each task with a v0.3 outcome in its live trace and no built row."""
    closed, notes = set(), []
    for path in sorted((root / TRACES_PATH).glob(f"*/{TRACE_PREFIX}*.jsonl")):
        name = path.relative_to(root).as_posix()
        try:
            events, bad = read_jsonl(path)
        except (OSError, UnicodeDecodeError) as exc:
            notes.append(f"note: {name} could not be read ({type(exc).__name__})")
            continue
        current = [event for event in events if event.get("schema_version") == TRACE_VERSION]
        if len(current) < len(events):
            continue
        if bad:
            notes.append(f"note: {name}: {bad} line(s) could not be read")
        if any(event.get("event") == "outcome" for event in current):
            closed.add(path.stem[len(TRACE_PREFIX):])
    return [f"closed task without a row: {task_id}: {log.not_built.get(task_id, NOT_EXPORTED)}"
            for task_id in sorted(closed - log.built_ids)] + notes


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

def stop(problems, path=LOG_PATH):
    """Print the problems of one file to stderr and exit 2."""
    print("check_revisit_due.py: error: not known whether a review is due", file=sys.stderr)
    for number, text in problems[:PROBLEMS_SHOWN]:
        place = path.as_posix() if number is None else f"{path.as_posix()} line {number}"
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
    log, built = read_logs(root)

    revisit_due, revisit_lines = check_revisit(log)
    review_due, review_lines = check_reviews(log)
    since = log.revisit[0] if log.revisit else None
    notes = [f"note: {text}" for text in log.notes]
    more = [eval_offer_line(log), *closed_task_lines(root, log)]
    if not built:
        more.append(f"no built log ({BUILT_PATH.as_posix()}): only the typed rows are counted")
    for line in [*revisit_lines, *review_lines, *more, *notes, *compaction_lines(root / COMPACTIONS_PATH, since)]:
        print(line)
    sys.exit(1 if revisit_due or review_due else 0)


if __name__ == "__main__":
    main()
