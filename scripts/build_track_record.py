#!/usr/bin/env python3
"""Build the track-record rows and the caught-claims list from the eval results.

Usage: uv run --with jsonschema python3 scripts/build_track_record.py [--exchange <dir>] [--repo-root <dir>]

Reads <exchange>/results/eval_results.json, which harness-evals writes, and for typed text the
delivery that the results' coverage names. Writes logs/TRACK_RECORD_BUILT.md and
logs/CAUGHT_CLAIMS_BUILT.md, each rebuilt whole. Only tasks of trace schema 0.3 are used.

Measured values come from the results only, typed text from the delivery, joined by event_id, and
a null is printed as "unknown".

Rows are ordered by the exported_at of the task's delivery 1, then by task ID.

Exit codes: 0 written, 1 written but harness-evals refused a task, 2 bad invocation or bad input
(neither file is changed).
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

import export_trace
import trace_event as trace
from trace_event import LINE_END, Stop

VERSION = trace.SCHEMA_VERSION
RESULTS_PATH = Path("results") / "eval_results.json"
RESULTS_SCHEMA = Path("contracts") / "results.v0.1.schema.json"
TRACK_PATH = Path("logs") / "TRACK_RECORD_BUILT.md"
CLAIMS_PATH = Path("logs") / "CAUGHT_CLAIMS_BUILT.md"
SCRIPT_NAME = "scripts/build_track_record.py"

TRACK_COLUMNS = ("Date", "Task ID", "Task type", "Baseline", "Worker chain", "Subagent turns", "Touchpoints",
                 "Unsupported claims fixed", "Deliverable faults fixed", "Process errors fixed", "Cost (USD)",
                 "Peak context", "Rule misses", "Steps not fully known", "How found", "Error cost",
                 "Used as deliverable", "Eval result", "Harness issues")
CLAIM_COLUMNS = ("Date", "Task ID", "Claims", "What was wrong", "How found", "Cause", "Verdict on context",
                 "Instruction", "Event ID")
RULES = ("staleness_log", "fetch_checkpoint", "fetch_budget", "source_registration", "standards_read")
DECISIONS = ("approved", "revised", "rejected")
FIX_FIELDS = ("unsupported_claims_fixed", "deliverable_faults_fixed", "process_errors_fixed")
UNKNOWN = "unknown"
NO_OUTCOME = "no outcome in this delivery"
SCHEMA_ERRORS_SHOWN = 5


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

def reject_constant(name):
    raise ValueError(f"{name} is not JSON")


def parse_json(data, what):
    """The JSON value of the bytes data; raise Stop, without the text, if there is none."""
    try:
        return json.loads(data.decode("utf-8"), parse_constant=reject_constant)
    except ValueError:
        raise Stop(f"{what} is not valid JSON") from None


def read_bytes(path, what):
    try:
        return path.read_bytes()
    except OSError as exc:
        raise Stop(f"{what} is missing or cannot be read ({type(exc).__name__})") from None


def task_of(results, path):
    """The task_id behind a schema error's path such as "tasks/0/date", or None."""
    parts = path.split("/")
    if len(parts) < 2 or parts[0] not in ("tasks", "coverage") or not re.fullmatch(r"[0-9]+", parts[1]):
        return None
    item = results[parts[0]][int(parts[1])]
    task_id = item.get("task_id") if isinstance(item, dict) else None
    return task_id if isinstance(task_id, str) else None


def read_results(exchange, repo_root):
    name = RESULTS_PATH.as_posix()
    results = parse_json(read_bytes(exchange / RESULTS_PATH, f"{name} in the exchange"), name)
    validator = trace.load_validator(repo_root, RESULTS_SCHEMA)
    errors = trace.validation_errors(validator, results)
    if errors:
        shown = []
        for path, keyword, _ in errors[:SCHEMA_ERRORS_SHOWN]:
            task_id = task_of(results, path)
            shown.append(f"{one_line(task_id)}: " * (task_id is not None) + f"{path}: failed '{keyword}'")
        raise Stop(f"{name} fails its schema ({len(errors)} error(s)): {'; '.join(shown)}")
    return results


def by_task(entries, what):
    found = {}
    for entry in entries:
        if entry["task_id"] in found:
            raise Stop(f"{one_line(entry['task_id'])}: two entries in {what} of the results")
        found[entry["task_id"]] = entry
    return found


def exchange_warnings(exchange, coverage):
    """A line for each task whose deliveries the results do not reflect."""
    try:
        names = sorted(entry.name for entry in (exchange / "traces").iterdir()
                       if entry.is_dir() and not entry.name.startswith("."))
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise Stop(f"traces/ of the exchange cannot be read ({type(exc).__name__})") from None
    found = []
    for name in names:
        numbers = export_trace.delivery_numbers(exchange, name)
        if not numbers:
            continue
        if name not in coverage:
            found.append(f"{one_line(name)}: has a delivery but is not in the results")
        elif max(numbers) > coverage[name]["delivery"]:
            found.append(f"{one_line(name)}: delivery {max(numbers)} is newer than delivery "
                         f"{int(coverage[name]['delivery'])}, which the results used")
    return [f"{text}; run `exchange` in harness-evals again" for text in found]


def read_delivery_events(path, task_id, place):
    """{event_id: event} of a delivery's events.jsonl, in the order of the bundle."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise Stop(f"{task_id}: events.jsonl of {place} is missing or cannot be read "
                   f"({type(exc).__name__})") from None
    events = {}
    for number, line in enumerate(LINE_END.split(text), start=1):
        if not line.strip():
            continue
        event = parse_json(line.encode("utf-8"), f"{task_id}: events.jsonl line {number} of {place}")
        event_id = event.get("event_id") if isinstance(event, dict) else None
        if not isinstance(event_id, str) or event_id in events:
            raise Stop(f"{task_id}: events.jsonl line {number} of {place} has no event_id of its own")
        events[event_id] = event
    return events


def referenced_ids(task):
    """Every event_id that the results give for a task."""
    ids = list(task["date"]["event_ids"])
    for worker in task["workers"]:
        ids += worker["event_ids"]
    for decision in task["gates"]["by_decision"].values():
        ids += decision["event_ids"]
    ids += [correction["event_id"] for correction in task["corrections"]]
    for total in [*task["fix_counts"].values(), task["worker_cost_usd"], task["orchestrator_cost_usd"]]:
        ids += total["event_ids"]
    for hop in task["hops"]:
        ids += [event_id for event_id in hop["events"].values() if event_id is not None]
    ids += [session["event_id"] for session in task["orchestrator_sessions"]]
    return ids


def checked(events, event_id, name, task_id, validator):
    """The data of the event event_id, which must be a valid trace event of this kind and task."""
    event = events[event_id]
    errors = trace.validation_errors(validator, event)
    if errors:
        path, keyword, _ = errors[0]
        raise Stop(f"{task_id}: the {name} event is not valid trace {VERSION} ({path}: failed '{keyword}')")
    if event["event"] != name or event["task_id"] != task_id:
        raise Stop(f"{task_id}: an event that should be its {name} is another event or of another task")
    return event["data"]


class Task:
    """One evaluated v0.3 task: its results entry and what the delivery says in words."""

    def __init__(self, exchange, task, cover, validator):
        self.results = task
        self.id = task["task_id"]
        if not re.fullmatch(trace.TASK_ID, self.id):
            raise Stop(f"{one_line(self.id)}: not a task ID")
        number = int(cover["delivery"])
        place = f"delivery {number}"
        folder = exchange / "traces" / self.id
        manifest = read_bytes(folder / str(number) / "manifest.json", f"{self.id}: manifest.json of {place}")
        if export_trace.sha256(manifest) != cover["manifest_sha256"]:
            raise Stop(f"{self.id}: manifest.json of {place} does not have the sha256 in the results")

        first = parse_json(read_bytes(folder / "1" / "manifest.json", f"{self.id}: manifest.json of delivery 1"),
                           f"{self.id}: manifest.json of delivery 1")
        exported = export_trace.parse_ts(first.get("exported_at") if isinstance(first, dict) else None)
        if exported is None:
            raise Stop(f"{self.id}: manifest.json of delivery 1 has no readable exported_at")
        self.order = (exported, self.id)

        events = read_delivery_events(folder / str(number) / "events.jsonl", self.id, place)
        if any(event_id not in events for event_id in referenced_ids(task)):
            raise Stop(f"{self.id}: an event_id of the results is not in {place}")

        # (results entry, data of the event), in the order of the bundle
        self.corrections = [(entry, checked(events, entry["event_id"], "correction", self.id, validator))
                            for entry in task["corrections"]]
        self.opened = self.outcome = None
        if task["date"]["value"] is None:
            return
        last = [event_id for event_id in events if event_id in task["date"]["event_ids"]]
        if not last:
            raise Stop(f"{self.id}: the results give a date but no event_id of its outcome")
        self.outcome = checked(events, last[-1], "outcome", self.id, validator)
        opened = [event_id for event_id, event in events.items() if event.get("event") == "task_opened"]
        if not opened:
            raise Stop(f"{self.id}: {place} has no task_opened event")
        self.opened = checked(events, opened[0], "task_opened", self.id, validator)


# ---------------------------------------------------------------------------
# Cells
# ---------------------------------------------------------------------------

def one_line(value):
    """value as text on one line, each run of white space as one space."""
    return " ".join(str(value).split())


def cell(value):
    return UNKNOWN if value is None else one_line(value).replace("|", "\\|")


def table_row(cells):
    return "| " + " | ".join(cell(value) for value in cells) + " |"


def number_text(value):
    return str(int(value)) if value == int(value) else str(value)


def plural(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


def sum_text(values):
    """The sum of the known values, saying how many are unknown; UNKNOWN if none is known."""
    known = [value for value in values if value is not None]
    if not known:
        return UNKNOWN
    text = number_text(sum(known))
    missing = len(values) - len(known)
    return f"{text} known, {missing} unknown" if missing else text


def chain_text(hops):
    workers = {}  # worker -> [hops, whether one used subagents], in the order of the first hop
    for hop in hops:
        name = UNKNOWN if hop["worker"] is None else hop["worker"]
        found = workers.setdefault(name, [0, False])
        found[0] += 1
        found[1] = found[1] or (hop["subagent_turns"] or 0) > 0
    return ", ".join(f"{name} ({plural(count, 'hop')}{', with subagents' if used else ''})"
                     for name, (count, used) in workers.items()) or "none (orchestrator)"


def subagent_text(hops, sessions):
    workers = sum_text([hop["subagent_turns"] for hop in hops]) if hops else "none"
    return f"workers {workers}; orchestrator {sum_text([s['subagent_turns'] for s in sessions])}"


def touchpoint_text(gates):
    decided = ", ".join(f"{int(gates['by_decision'][name]['count'])} {name}" for name in DECISIONS)
    return f"{plural(int(gates['count']), 'gate')}: {decided}"


def fix_text(total, corrections):
    if not corrections:
        return "0"
    if total["value"] is None:
        return UNKNOWN
    text = number_text(total["value"])
    return f"{text} known, {int(total['null'])} unknown" if total["null"] else text


def cost_text(total):
    if total["value"] is None:
        return UNKNOWN
    text = f"{total['value']:.2f}"
    return f"{text} known, {int(total['null'])} unknown" if total["null"] else text


def peak_text(records):
    known = [r["peak_context_pct"] for r in records if r["peak_context_pct"] is not None]
    if not known:
        return UNKNOWN
    text = f"{max(known):g}%"
    missing = len(records) - len(known)
    return f"{text} known, {missing} unknown" if missing else text


def context_text(hops, sessions):
    compacted = [record["compacted"] for record in [*hops, *sessions]]
    if True in compacted:
        state = "yes"
    elif not sessions or None in compacted:
        state = UNKNOWN
    else:
        state = "no"
    return f"hops {peak_text(hops) if hops else 'none'}; orchestrator {peak_text(sessions)}; compacted: {state}"


def miss_text(hops):
    checked_hops = [hop for hop in hops if hop["rules"] is not None]
    if not checked_hops:
        return "not checked"
    misses = [f"{rule} (hop {UNKNOWN if hop['hop'] is None else int(hop['hop'])})"
              for hop in checked_hops for rule in RULES if hop["rules"][rule]["result"] == "miss"]
    return ", ".join(misses) or "none"


def steps_text(hops, sessions):
    hop_lists = [hop["step_list"] for hop in hops]
    session_lists = [session["step_list"] for session in sessions]
    lists = [*hop_lists, *session_lists]

    def not_known(found):
        return sum_text([None if item is None else item["not_fully_known_count"] for item in found])

    reasons = {}
    for item in lists:
        for reason, count in (item or {"unknown_reasons": {}})["unknown_reasons"].items():
            reasons[reason] = reasons.get(reason, 0) + count
    listed = ", ".join(f"{reason} {number_text(count)}" for reason, count in sorted(reasons.items()))
    incomplete = sum_text([None if item is None else int(not item["complete"]) for item in lists])
    return (f"hop steps {not_known(hop_lists) if hops else '0'} in {plural(len(hops), 'hop')}; "
            f"orchestrator steps {not_known(session_lists)} in {plural(len(sessions), 'session')}"
            + (f" ({listed})" if listed else "") + f"; incomplete lists: {incomplete}")


def found_text(corrections):
    seen = dict.fromkeys(one_line(data["how_found"]) for _, data in corrections)
    return "; ".join(seen) if corrections else "none"


def instruction_text(entry):
    fault, instruction = entry["instruction_fault"], entry["instruction"]
    if fault is None or instruction is None:
        return fault
    return f"{instruction['path']}, {instruction['heading']}: {fault}"


def track_cells(task):
    """The cells of a task with an outcome, in the order of TRACK_COLUMNS."""
    results, hops, sessions = task.results, task.results["hops"], task.results["orchestrator_sessions"]
    opened, outcome = task.opened, task.outcome
    return [
        results["date"]["value"], task.id, opened["task_type"], opened["baseline"], chain_text(hops),
        subagent_text(hops, sessions), touchpoint_text(results["gates"]),
        *(fix_text(results["fix_counts"][field], task.corrections) for field in FIX_FIELDS),
        f"workers {cost_text(results['worker_cost_usd']) if hops else 'none'}; "
        f"orchestrator {cost_text(results['orchestrator_cost_usd'])}",
        context_text(hops, sessions), miss_text(hops), steps_text(hops, sessions), found_text(task.corrections),
        outcome["error_cost"], outcome["used_as_deliverable"], outcome["eval_result"], outcome["harness_issues"],
    ]


def claim_rows(task):
    """The caught-claims rows of a task, in the order of the bundle."""
    return [table_row([entry["time"][:10], task.id, data["unsupported_claims_fixed"], data["what_was_wrong"],
                       data["how_found"], data["cause"], entry["context_verdict"], instruction_text(entry),
                       entry["event_id"]])
            for entry, data in task.corrections if (data["unsupported_claims_fixed"] or 0) >= 1]


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------

def encoded(lines, what):
    try:
        return "".join(f"{line}\n" for line in lines).encode("utf-8")
    except UnicodeError:
        raise Stop(f"{what}: typed text holds a character that cannot be written as UTF-8") from None


def head_lines(title, results, columns):
    commit = results["harness_evals_commit"]
    dirty = " with uncommitted changes" if results["harness_evals_dirty"] else ""
    return [
        f"Generated by {SCRIPT_NAME}; do not edit, edits are lost.",
        "",
        f"Results made {one_line(results['made_at'])} by harness-evals commit "
        f"{UNKNOWN if commit is None else one_line(commit)}{dirty}.",
        "",
        f"# {title}",
        "",
        table_row(columns),
        "|" + "---|" * len(columns),
    ]


def build(exchange, repo_root):
    """({path relative to the repo root: bytes}, rows, claim rows, refused tasks, warnings)."""
    results = read_results(exchange, repo_root)
    coverage = by_task(results["coverage"], "coverage")
    by_task(results["tasks"], "tasks")
    warnings = exchange_warnings(exchange, coverage)
    for text in warnings:
        print(f"warning: {text}", file=sys.stderr)

    validator = trace.load_validator(repo_root)
    tasks = []
    for entry in results["tasks"]:
        if entry["schema_version"] != VERSION:
            continue
        cover = coverage.get(entry["task_id"])
        if cover is None or cover["status"] != "evaluated":
            raise Stop(f"{one_line(entry['task_id'])}: in the tasks of the results, but not evaluated in coverage")
        tasks.append(Task(exchange, entry, cover, validator))
    tasks.sort(key=lambda task: task.order)

    rows, claims, not_built = [], [], []
    for task in tasks:
        found = claim_rows(task)
        claims += found
        if task.outcome is not None:
            row = table_row(track_cells(task))
            rows.append(row)
            found = [*found, row]
        else:
            not_built.append((task.id, int(coverage[task.id]["delivery"]), NO_OUTCOME))
        encoded(found, task.id)
    refused = [(one_line(entry["task_id"]), int(entry["delivery"]), one_line(entry["reason"]))
               for entry in results["coverage"] if entry["status"] == "refused"]
    listed = [f"- {task_id}, delivery {number}: {reason}"
              for task_id, number, reason in sorted([*not_built, *refused])]

    track = [*head_lines("Track-record rows", results, TRACK_COLUMNS), *rows,
             "", "## Not built", "", *(listed or ["None."])]
    caught = [*head_lines("Caught claims", results, CLAIM_COLUMNS), *claims]
    files = {TRACK_PATH: encoded(track, "the Not built list"), CLAIMS_PATH: encoded(caught, "the claims list")}
    return files, len(rows), len(claims), len(refused)


def write_files(repo_root, files):
    """Write every file under a hidden temporary name first, then replace the old ones."""
    targets = [(repo_root / path, data) for path, data in files.items()]
    for target, _ in targets:
        if target.is_dir():
            raise Stop(f"{target.name} is a folder; nothing written")
    partials = [(target.with_name(f".{target.name}.partial"), target, data) for target, data in targets]
    try:
        for partial, _, data in partials:
            partial.write_bytes(data)
        for partial, target, _ in partials:
            os.replace(partial, target)
    except OSError as exc:
        for partial, _, _ in partials:
            partial.unlink(missing_ok=True)
        raise Stop(f"the built files could not be written ({type(exc).__name__})") from None


def build_parser():
    parser = argparse.ArgumentParser(
        prog="build_track_record.py",
        description="Build the track-record rows and the caught-claims list from the eval results.",
    )
    parser.add_argument("--exchange", metavar="DIR",
                        help=f"the folder shared with harness-evals; default: {export_trace.EXCHANGE_VARIABLE}")
    parser.add_argument("--repo-root", default=str(trace.REPO_ROOT), help="repo root; default: the repo holding this script")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    repo_root = Path(args.repo_root)
    try:
        exchange = export_trace.exchange_folder(args.exchange)
        files, rows, claims, refused = build(exchange, repo_root)
        write_files(repo_root, files)
    except Stop as exc:
        print(f"build_track_record.py: error: {exc}", file=sys.stderr)
        sys.exit(2)
    print(f"wrote {TRACK_PATH.as_posix()} ({plural(rows, 'row')}) and {CLAIMS_PATH.as_posix()} "
          f"({plural(claims, 'row')}); {plural(refused, 'refused task')}")
    sys.exit(1 if refused else 0)


if __name__ == "__main__":
    main()
