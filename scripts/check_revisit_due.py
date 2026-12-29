#!/usr/bin/env python3
"""Tell whether a review is due, and name each rule or instruction that needs one, with the evidence.
Reads only; no option writes.

Usage: python3 scripts/check_revisit_due.py [--repo-root <dir>] [--exchange <dir>]
The exchange folder is --exchange, else HARNESS_EXCHANGE_DIR.
Standard library only. Runs from any working directory.
Exit codes: 0 nothing due, 1 a revisit, a review or an eval review is due, 2 bad invocation, or
something that is needed could not be read: logs/TRACK_RECORD.md is missing, it or
logs/TRACK_RECORD_BUILT.md holds something that could not be read, there is no exchange folder, or
the eval results cannot be used. With 2, stderr names the place and the problem, never the cell
text, and nothing is said about what is due.

logs/TRACK_RECORD_BUILT.md, which build_track_record.py writes, is read after logs/TRACK_RECORD.md,
if it is there: its rows continue the count. The "Last revisit", "Last eval review" and "Last trigger
review" lines are read from logs/TRACK_RECORD.md only.

Revisit: due 20 entries after the count in the line "Last revisit: <date>, at <n> entries", or
after 0 without that line. An entry is a table row whose first cell is a YYYY-MM-DD date.

Triggers, each of which opens a review of one thing only:
- a rule: 3 misses in its last 5 scorable hops (pass or miss), over all workers and tasks, by the
  time of the hop;
- an instruction, named "<path>, <heading>": 2 corrections name it;
- context_pressure: 2 corrections have the context verdict "likely";
- subagents: 3 entries since the last revisit used subagents. The revisit line's <n> means that the
  first n entries, in file order, came before the revisit. An entry counts once if its Worker chain
  cell contains "with subagents", in any letter case. A later entry whose cell mentions subagents in
  other words, apart from "without subagents", is noted and not counted.

Hops and corrections come from results/eval_results.json in the exchange folder. A missing file is
accepted only while the exchange holds no delivery.

A closed review is a line "Last trigger review: <trigger>, <UTC time>, <result>". The latest line per
trigger counts. After "fixed", "kept" or "declined" only later hops and corrections count; for
subagents, only entries dated on or after the review's date. "dropped" means never due.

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
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from export_trace import delivery_numbers, exchange_folder
from summarize_transcripts import read_jsonl
from trace_event import LINE_END, SEPARATOR_CELL, Stop, split_row

REPO_ROOT = Path(__file__).resolve().parent.parent
LOG_PATH = Path("logs") / "TRACK_RECORD.md"
BUILT_PATH = Path("logs") / "TRACK_RECORD_BUILT.md"
TRACES_PATH = Path("output") / "intermediate_outputs"
TRACE_PREFIX = "trace_live_"
TRACE_VERSION = "0.3"
COMPACTIONS_PATH = Path("logs") / "compactions.jsonl"
RESULTS_PATH = Path("results") / "eval_results.json"
RESULTS_VERSION = "0.1"

REVISIT_EVERY = 20
REVIEW_EVERY = 5
SUBAGENT_DUE = 3
MISS_DUE = 3
MISS_WINDOW = 5
CORRECTION_DUE = 2

RULES = ("staleness_log", "fetch_checkpoint", "fetch_budget", "source_registration", "standards_read")
CONTEXT = "context_pressure"
SUBAGENTS = "subagents"
RULE_RESULTS = ("pass", "miss", "unknown", "not_applicable")
SCORABLE = ("pass", "miss")
FAULTS = ("not_followed", "wrong", "missing", "none", None)
VERDICTS = ("likely", "possible", "ruled_out", None)
CLOSING = ("fixed", "kept", "declined", "dropped")
DROPPED = "dropped"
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
TRIGGER_LIKE = re.compile(r"[\s>*_#-]*last\s+trigger\s+review\b.*", re.IGNORECASE)
# The name may hold commas, so the time and the result are read from the end.
TRIGGER_LINE = re.compile(rf"Last trigger review: (.+), ([^,]+), ({'|'.join(CLOSING)})")
LINE_TIME = re.compile(rf"{DATE}T[0-9]{{2}}:[0-9]{{2}}(:[0-9]{{2}}(\.[0-9]{{1,6}})?)?Z")
# The one form of a time in the results. In this form, text order is time order.
RESULT_TIME = re.compile(rf"{DATE}T[0-9]{{2}}:[0-9]{{2}}:[0-9]{{2}}\.[0-9]{{6}}Z")
INSTRUCTION_NAME = re.compile(r".+?\.md, .+")
CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f\x85\u2028\u2029]")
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
        self.with_subagents = []  # (position among the entries, from 1, date) of each entry that counts
        self.near_misses = []     # (position among the entries, its line, as named in the note)
        self.results = []         # (main worker, Eval result) of each readable entry, in order
        self.built_ids = set()    # the task IDs of the built rows
        self.not_built = {}       # task ID -> reason, from the built file
        self.revisit = None  # (date, entries at that time)
        self.revisit_line = None
        self.reviews = {}    # main worker -> (date, scored evals at that time)
        self.trigger_reviews = {}  # trigger -> (time in the results' form, time as written, result)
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


def utc_form(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def line_time(text):
    """The time of a review line in the form of the results' times, or None if it is no time."""
    if not LINE_TIME.fullmatch(text):
        return None
    try:
        return utc_form(datetime.fromisoformat(text))
    except ValueError:
        return None


def read_trigger_review(log, number, line):
    match = TRIGGER_LINE.fullmatch(line.strip())
    time = line_time(match.group(2)) if match else None
    if time is None:
        log.problem(number, 'malformed "Last trigger review" line')
        return
    name, written, result = match.groups()
    if name not in (*RULES, CONTEXT, SUBAGENTS) and not INSTRUCTION_NAME.fullmatch(name):
        log.problem(number, 'the "Last trigger review" line names no known trigger')
    elif time > utc_form(datetime.now(timezone.utc)):
        log.problem(number, 'the "Last trigger review" line holds a time in the future')
    # Of two lines with one time, the later line counts.
    elif name not in log.trigger_reviews or time >= log.trigger_reviews[name][0]:
        log.trigger_reviews[name] = (time, written, result)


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
        log.with_subagents.append((log.entries, cells[0]))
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
        elif TRIGGER_LIKE.fullmatch(line):
            read_trigger_review(log, number, line)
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
# Eval results
# ---------------------------------------------------------------------------

def unusable(text):
    return Stop(f"{RESULTS_PATH.as_posix()}: {text}")


def member(item, place, key, check):
    """item[key], if item is an object that holds key and check accepts the value."""
    if not isinstance(item, dict):
        raise unusable(f"{place or 'the top value'} is not an object")
    name = f"{place}/{key}" if place else key
    if key not in item:
        raise unusable(f"{name} is missing")
    if not check(item[key]):
        raise unusable(f"{name} has the wrong type or value")
    return item[key]


def is_list(value):
    return isinstance(value, list)


def is_object_or_null(value):
    return value is None or isinstance(value, dict)


def is_name(value):
    """Whether value is text that can be printed as part of one line."""
    return isinstance(value, str) and value != "" and not CONTROL.search(value)


def is_name_or_null(value):
    return value is None or is_name(value)


def is_time(value):
    return isinstance(value, str) and RESULT_TIME.fullmatch(value) is not None


def is_time_or_null(value):
    return value is None or is_time(value)


def is_hop_number(value):
    return value is None or type(value) is int


def read_hop(item, place, task_id):
    rules = member(item, place, "rules", is_object_or_null)
    if rules is not None:
        if any(name not in RULES for name in rules):
            raise unusable(f"{place}/rules holds a rule that this script does not know")
        rules = {name: member(member(rules, f"{place}/rules", name, lambda v: isinstance(v, dict)),
                              f"{place}/rules/{name}", "result", lambda v: v in RULE_RESULTS)
                 for name in RULES}
    events = member(item, place, "events", lambda v: isinstance(v, dict))
    return {"task_id": task_id, "rules": rules,
            "hop": member(item, place, "hop", is_hop_number),
            "worker": member(item, place, "worker", is_name_or_null),
            "time": member(item, place, "time", is_time_or_null),
            "steps": member(events, f"{place}/events", "hop_steps", is_name_or_null)}


def read_correction(item, place, task_id):
    instruction = member(item, place, "instruction", is_object_or_null)
    if instruction is not None:
        instruction = ", ".join(member(instruction, f"{place}/instruction", key, is_name)
                                for key in ("path", "heading"))
    return {"task_id": task_id, "instruction": instruction,
            "event_id": member(item, place, "event_id", is_name),
            "time": member(item, place, "time", is_time),
            "fault": member(item, place, "instruction_fault", lambda v: v in FAULTS),
            "verdict": member(item, place, "context_verdict", lambda v: v in VERDICTS)}


def reject_constant(name):
    raise ValueError(f"{name} is not JSON")


def has_delivery(exchange):
    try:
        names = [entry.name for entry in (exchange / "traces").iterdir()
                 if entry.is_dir() and not entry.name.startswith(".")]
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise Stop(f"traces/ of the exchange cannot be read ({type(exc).__name__})") from None
    return any(delivery_numbers(exchange, name) for name in names)


def read_results(exchange):
    """(hops in time order, corrections, number of refused tasks), or None if there are no results yet.
    Raises Stop if the results cannot be used."""
    try:
        data = (exchange / RESULTS_PATH).read_bytes()
    except FileNotFoundError:
        if has_delivery(exchange):
            raise unusable("is missing, but the exchange holds a delivery; run `exchange` in harness-evals") from None
        return None
    except OSError as exc:
        raise unusable(f"cannot be read ({type(exc).__name__})") from None
    try:
        results = json.loads(data.decode("utf-8"), parse_constant=reject_constant)
    except (ValueError, RecursionError):
        raise unusable("is not valid JSON") from None

    member(results, "", "results_version", lambda v: v == RESULTS_VERSION)
    hops, corrections, refused = [], [], 0
    for index, item in enumerate(member(results, "", "coverage", is_list)):
        status = member(item, f"coverage/{index}", "status", lambda v: v in ("evaluated", "refused"))
        refused += status == "refused"
    for index, task in enumerate(member(results, "", "tasks", is_list)):
        place = f"tasks/{index}"
        task_id = member(task, place, "task_id", is_name)
        for number, item in enumerate(member(task, place, "hops", is_list)):
            hops.append(read_hop(item, f"{place}/hops/{number}", task_id))
        for number, item in enumerate(member(task, place, "corrections", is_list)):
            corrections.append(read_correction(item, f"{place}/corrections/{number}", task_id))
    hops.sort(key=lambda hop: (hop["time"] or "", hop["task_id"], hop["hop"] or 0))
    corrections.sort(key=lambda found: found["time"])
    return hops, corrections, refused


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

    subagents_due, subagent_lines = check_subagents(log, start)
    return entries_due or subagents_due, lines + subagent_lines


def check_subagents(log, start):
    """start: the number of entries that the last revisit counted."""
    review = log.trigger_reviews.get(SUBAGENTS)
    if review and review[2] == DROPPED:
        due, lines = False, [dropped_line(SUBAGENTS, review)]
    else:
        day = review[0][:10] if review else ""
        used = sum(position > start and date >= day for position, date in log.with_subagents)
        since = "since the last revisit" + (f" and the review of {review[1]}" if review else "")
        due = used >= SUBAGENT_DUE
        if due:
            lines = [f"review due: {SUBAGENTS}: {used} entries with subagents {since}, due at {SUBAGENT_DUE}; "
                     "it reviews subagent use only"]
        else:
            lines = [f"subagent entries {since}: {used} of {SUBAGENT_DUE}"]
    lines += [f"note: {place}: '{CHAIN_COLUMN}' mentions subagents without the words 'with subagents', "
              "not counted" for position, place in log.near_misses if position > start]
    return due, lines


def dropped_line(name, review):
    return f"{name}: dropped by the review of {review[1]}, never due"


def plural(count, word, more=None):
    return f"{count} {word if count == 1 else more or word + 's'}"


def since_review(review):
    return f" since the review of {review[1]}" if review else ""


def check_rule(log, rule, hops):
    review = log.trigger_reviews.get(rule)
    if review and review[2] == DROPPED:
        return False, [dropped_line(rule, review)]
    after = review[0] if review else ""
    scorable = [hop for hop in hops if hop["time"] is not None and hop["time"] > after
                and hop["rules"] is not None and hop["rules"][rule] in SCORABLE]
    misses = [hop for hop in scorable[-MISS_WINDOW:] if hop["rules"][rule] == "miss"]
    over = plural(len(scorable), "scorable hop")
    if len(scorable) > MISS_WINDOW:
        over = f"the last {MISS_WINDOW} of {over}"
    count = f"{plural(len(misses), 'miss', 'misses')} in {over}{since_review(review)}"
    if len(misses) < MISS_DUE:
        return False, [f"{rule}: {count}"]
    lines = [f"review due: {rule}: {count}, due at {MISS_DUE} misses in {MISS_WINDOW}"]
    for hop in misses:
        number = "unknown" if hop["hop"] is None else hop["hop"]
        lines.append(f"  miss: {hop['task_id']}, hop {number}, {hop['worker'] or 'unknown'}, "
                     f"hop_steps {hop['steps'] or 'unknown'}")
    return True, lines


def check_corrections(log, name, corrections, words="", quiet=False):
    """The trigger of an instruction or of context pressure, from the corrections that are about it.
    quiet: print nothing if none of them counts."""
    review = log.trigger_reviews.get(name)
    if review and review[2] == DROPPED:
        return False, [dropped_line(name, review)]
    after = review[0] if review else ""
    counted = [found for found in corrections if found["time"] > after]
    if quiet and not counted:
        return False, []
    count = f"{plural(len(counted), 'correction')}{words}{since_review(review)}"
    if len(counted) < CORRECTION_DUE:
        return False, [f"{name}: {count}"]
    lines = [f"review due: {name}: {count}, due at {CORRECTION_DUE}"]
    lines += [f"  correction: {found['task_id']}, {found['event_id']}, {found['time']}, "
              f"fault {found['fault'] or 'unknown'}" for found in counted]
    return True, lines


def check_triggers(log, results):
    """The rules, context pressure and the instructions."""
    hops, corrections, refused = results or ([], [], 0)
    named = {}
    for found in corrections:
        if found["instruction"] is not None:
            named.setdefault(found["instruction"], []).append(found)
    checks = [check_rule(log, rule, hops) for rule in RULES]
    likely = [found for found in corrections if found["verdict"] == "likely"]
    checks.append(check_corrections(log, CONTEXT, likely, words=" with the verdict likely"))
    checks += [check_corrections(log, name, named[name], quiet=True) for name in sorted(named)]

    lines = [] if results else ["no results yet: the exchange has no results file and no delivery"]
    lines += [line for _, found in checks for line in found]
    nameless = sum(found["instruction"] is None for found in corrections)
    lines.append(f"corrections that name no instruction, counted for none: {nameless}")
    lines.append(f"tasks the results refused, not counted: {refused}")
    lines += [f"note: {hop['task_id']} hop {'unknown' if hop['hop'] is None else hop['hop']}: "
              "rule results but no time, not counted"
              for hop in hops if hop["rules"] is not None and hop["time"] is None]
    lines += [f"note: the trigger review of '{name}' matches no correction in the results; check the path and heading"
              for name in sorted(log.trigger_reviews)
              if name not in (*RULES, CONTEXT, SUBAGENTS) and name not in named]
    return any(due for due, _ in checks), lines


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
        description="Tell whether a revisit of the Track-record log, a review of a rule or instruction, "
                    "or an eval review is due.",
    )
    parser.add_argument("--repo-root", default=str(REPO_ROOT), help="repo root; default: the repo holding this script")
    parser.add_argument("--exchange", help="the exchange folder; default: HARNESS_EXCHANGE_DIR")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    root = Path(args.repo_root)
    log, built = read_logs(root)
    try:
        results = read_results(exchange_folder(args.exchange))
    except Stop as exc:
        stop([(None, str(exc))], Path("exchange"))

    revisit_due, revisit_lines = check_revisit(log)
    trigger_due, trigger_lines = check_triggers(log, results)
    review_due, review_lines = check_reviews(log)
    since = log.revisit[0] if log.revisit else None
    notes = [f"note: {text}" for text in log.notes]
    more = [eval_offer_line(log), *closed_task_lines(root, log)]
    if not built:
        more.append(f"no built log ({BUILT_PATH.as_posix()}): only the typed rows are counted")
    compactions = compaction_lines(root / COMPACTIONS_PATH, since)
    for line in [*revisit_lines, *trigger_lines, *review_lines, *more, *notes, *compactions]:
        print(line)
    sys.exit(1 if revisit_due or trigger_due or review_due else 0)


if __name__ == "__main__":
    main()
