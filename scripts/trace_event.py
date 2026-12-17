#!/usr/bin/env python3
"""Append one live trace event to output/intermediate_outputs/<topic>/trace_live_<task_id>.jsonl.

Usage: uv run --with jsonschema python3 scripts/trace_event.py <event> --topic <topic> --task-id <id>
           --mode manual|coordinator [--hop <n>] [--ts <ISO 8601 UTC>] [--source ...] [--fidelity ...]
           [event options]
Events and their options:
  task_opened  --goal --consumer --task-type [--baseline] [--baseline-estimate] [--planned-chain ...]
               [--eval-sampled true|false]
  gate         --gate --decision approved|revised|rejected [--note]
  correction   --what-was-wrong --how-found [--unsupported-claims-fixed <n>]
               [--deliverable-faults-fixed <n>] [--process-errors-fixed <n>]
               [--before <file>] [--after <file>] [--cause] [--fault-at <place>] [--needed-info-at <place>]
  rule_change  --file <path> [--file ...] [--commit] [--worker-updates-entry] [--triggered-by-event]
  outcome      --track-record <file> --line <n> [--template <file>]
  archived     --archive-path <path> --reason <text>
Exit codes: 0 event appended, 2 bad invocation, invalid event, or a trace file that holds an event
of another schema version (nothing written).

The header is filled here: event_id (a random UUID), ts (now, unless --ts), harness_commit
(git rev-parse --verify HEAD), harness_dirty (git status --porcelain prints anything) and
schema_version. The event is validated against contracts/trace.v0.2.schema.json before it is
appended, and its ts must be a time datetime.fromisoformat reads with an offset (as
export_trace.py reads it); an invalid event is printed with its errors and not written.

correction: a count that is left out is null (not recorded). A <place> is
<session id>[,reply=<n>][,step=<n>]: the number of a point in that session's context, and of a step
in the step list that covers the session. Give --fault-at where the fault was made, and
--needed-info-at where the information was that would have prevented it.

outcome reads one row of the owner's track-record log. The column names come from the header
row of logs/TRACK_RECORD_TEMPLATE.md, never from the log. "Baseline estimate" and "Owner time"
take an integer, an N-M range or n/a, optionally followed by one parenthetical, which goes to the
matching *_note field; "not recorded" gives null. The three "... fixed" counts at the end of the row
take an integer or "not recorded" (null). "Claims fixed", the column they replaced, is not read.
Errors in a row name the column and never repeat the cell text; an invalid outcome event is
printed with its values withheld.
*_ref values are the file's path relative to the repo root and the sha256 of its bytes now.
archived records where a finished task's files were moved; an absolute --archive-path is
written relative to the repo root (or as <redacted-path> if it is outside the repo).
"""
import argparse
import hashlib
import json
import re
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = "0.2"
REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = Path("contracts") / "trace.v0.2.schema.json"
TEMPLATE_PATH = Path("logs") / "TRACK_RECORD_TEMPLATE.md"
TASK_ID = r"[0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z0-9]+(-[a-z0-9]+)*"
TOPIC = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}"
PLACE = r"([A-Za-z0-9-]{1,64})(?:,reply=([1-9][0-9]*))?(?:,step=([1-9][0-9]*))?"
REDACTED_PATH = "<redacted-path>"
EVENTS = ("task_opened", "gate", "correction", "rule_change", "outcome", "archived")
DEFAULT_SOURCE = {
    "task_opened": "orchestrator",
    "gate": "owner",
    "correction": "orchestrator",
    "rule_change": "orchestrator",
    "outcome": "owner",
    "archived": "orchestrator",
}

# Track-record template column -> outcome field, None for a column that is not read. Estimate
# columns also fill a note field.
OUTCOME_COLUMNS = {
    "Date": "date",
    "Task type": "task_type",
    "Worker chain": "worker_chain",
    "Baseline": "baseline",
    "Baseline estimate": "baseline_estimate",
    "Claims fixed": None,
    "How found": "how_found",
    "Used as deliverable": "used_as_deliverable",
    "Human touchpoints": "human_touchpoints",
    "Handed off": "handed_off",
    "Extension needed": "extension_needed",
    "Recurrence": "recurrence",
    "Error cost": "error_cost",
    "Owner time": "owner_time_min_estimate",
    "Eval result": "eval_result",
    "Harness issues": "harness_issues",
    "Unsupported claims fixed": "unsupported_claims_fixed",
    "Deliverable faults fixed": "deliverable_faults_fixed",
    "Process errors fixed": "process_errors_fixed",
}
COUNT_FIELDS = ("unsupported_claims_fixed", "deliverable_faults_fixed", "process_errors_fixed")
ESTIMATE_NOTES = {"Baseline estimate": "baseline_estimate_note", "Owner time": "owner_time_note"}
ESTIMATE = r"([0-9]+|[0-9]+-[0-9]+|n/a)(?:\s*\((.*)\))?"
NOT_RECORDED = "not recorded"
SEPARATOR_CELL = r":?-+:?"
UNESCAPED_PIPE = r"(?<!\\)\|"
# A line end of the track-record log or a trace file. str.splitlines also splits at U+2028, U+2029, U+0085
# and other characters, which would split a row or a JSON string and shift later line numbers.
LINE_END = re.compile(r"\r\n|\r|\n")


class Stop(Exception):
    """A bad invocation or bad input: the message is printed and the exit code is 2."""


# ---------------------------------------------------------------------------
# Shared helpers (also used by hop_close.py)
# ---------------------------------------------------------------------------

def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def git_state(repo_root):
    """Return (commit, dirty) for the repo at repo_root; raise Stop if git fails."""
    try:
        head = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=repo_root,
                              capture_output=True, text=True, check=True)
        status = subprocess.run(["git", "status", "--porcelain"], cwd=repo_root,
                                capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise Stop(f"git failed in the repo root ({type(exc).__name__}); is it a git work tree?") from None
    commit = head.stdout.strip()
    if not commit:
        raise Stop("git rev-parse printed no commit")
    return commit, bool(status.stdout.strip())


def repo_relative(path, repo_root):
    """path relative to repo_root as a POSIX string, or REDACTED_PATH if it is outside.

    The parts are compared case-insensitively as a fallback, because the repo path can be
    spelled with different case on a case-insensitive file system."""
    resolved, root = Path(path).resolve(), Path(repo_root).resolve()
    try:
        return resolved.relative_to(root).as_posix()
    except ValueError:
        pass
    parts, root_parts = resolved.parts, root.parts
    if len(parts) > len(root_parts) and all(
        a.casefold() == b.casefold() for a, b in zip(parts, root_parts)
    ):
        return Path(*parts[len(root_parts):]).as_posix()
    return REDACTED_PATH


def file_ref(path, repo_root):
    """{path, sha256} of a file as it is now."""
    path = Path(path)
    return {"path": repo_relative(path, repo_root), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def file_ref_or_none(path, repo_root):
    if path is None:
        return None
    path = Path(path)
    return file_ref(path, repo_root) if path.is_file() else None


def check_ids(task_id, topic):
    if not re.fullmatch(TASK_ID, task_id):
        raise Stop("--task-id must be <YYYY-MM-DD>-<short-slug> (lowercase letters, digits, hyphens)")
    if not re.fullmatch(TOPIC, topic) or ".." in topic:
        raise Stop("--topic must be one folder name (letters, digits, '.', '_', '-')")


def trace_dir(repo_root, topic):
    return Path(repo_root) / "output" / "intermediate_outputs" / topic


def header(event, *, task_id, hop, mode, source, fidelity, ts, commit, dirty, event_id):
    return {
        "schema_version": SCHEMA_VERSION,
        "event_id": event_id,
        "event": event,
        "task_id": task_id,
        "hop": hop,
        "ts": ts,
        "harness_commit": commit,
        "harness_dirty": dirty,
        "mode": mode,
        "source": source,
        "fidelity": fidelity,
    }


def check_version(path):
    """Raise Stop if the trace file at path holds an event of another schema version. A line that is
    not a JSON object is no event and is left to the other checks."""
    if not path.is_file():
        return
    for number, line in enumerate(LINE_END.split(path.read_text(encoding="utf-8")), start=1):
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("schema_version") != SCHEMA_VERSION:
            raise Stop(f"line {number} of {path.name} is an event of another schema version than "
                       f"{SCHEMA_VERSION}; one file holds one version, nothing written")


def load_validator(repo_root, schema_path=SCHEMA_PATH):
    try:
        from jsonschema.validators import Draft202012Validator
    except ImportError:
        raise Stop("jsonschema is not installed; run with: uv run --with jsonschema python3 ...") from None
    schema_file = Path(repo_root) / schema_path
    if not schema_file.is_file():
        raise Stop(f"schema not found at {schema_path.as_posix()} under the repo root")
    return Draft202012Validator(json.loads(schema_file.read_text(encoding="utf-8")))


def ts_errors(event):
    """[("ts", "format", message)] if the event's ts is a string that datetime.fromisoformat
    cannot read or that has no offset, else []. The schema's ts pattern accepts times such as
    hour 24 that export_trace.py cannot read; a ts that is not a string is left to the schema."""
    value = event.get("ts")
    if not isinstance(value, str):
        return []
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return [("ts", "format", "not a readable ISO 8601 time")]
    if moment.tzinfo is None:
        return [("ts", "format", "ISO 8601 time without an offset")]
    return []


def validation_errors(validator, event):
    """[(path, keyword, message)] for every schema error, sorted by path."""
    errors = []
    for error in validator.iter_errors(event):
        path = "/".join(str(part) for part in error.absolute_path) or "(event)"
        errors.append((path, str(error.validator), error.message))
    return sorted(errors)


def report_invalid(event, errors, withhold_values=False):
    """Print an invalid event and its errors to stderr."""
    if withhold_values:
        shown = dict(event)
        shown["data"] = {key: "<withheld>" for key in event.get("data", {})}
        print("invalid event (data values withheld):", file=sys.stderr)
        print(json.dumps(shown), file=sys.stderr)
        for path, keyword, _ in errors:
            print(f"  {path}: failed '{keyword}'", file=sys.stderr)
        return
    print("invalid event:", file=sys.stderr)
    print(json.dumps(event), file=sys.stderr)
    for path, keyword, message in errors:
        print(f"  {path}: {keyword}: {message}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Track-record row
# ---------------------------------------------------------------------------

def split_row(line):
    """Cells of a markdown table row, or None if the line is not one. '\\|' is a literal pipe."""
    text = line.strip()
    if len(text) < 2 or not text.startswith("|") or not text.endswith("|"):
        return None
    return [cell.strip().replace("\\|", "|") for cell in re.split(UNESCAPED_PIPE, text[1:-1])]


def template_columns(template_path):
    """The column names from the header row of the track-record template."""
    path = Path(template_path)
    if not path.is_file():
        raise Stop("track-record template not found")
    for line in path.read_text(encoding="utf-8").splitlines():
        cells = split_row(line)
        if cells and cells[0] == "Date":
            unknown = [c for c in cells if c not in OUTCOME_COLUMNS]
            if unknown or len(cells) != len(OUTCOME_COLUMNS):
                raise Stop(
                    f"template header has {len(cells)} columns; expected the {len(OUTCOME_COLUMNS)} "
                    f"known ones (unknown: {', '.join(unknown) or 'none'})"
                )
            return cells
    raise Stop("no header row (starting with '| Date |') in the track-record template")


def parse_estimate(cell, column):
    """(value, note) of an estimate cell; raise Stop naming the column, without the cell text."""
    text = cell.strip()
    if text.lower() == NOT_RECORDED:
        return None, None
    match = re.fullmatch(ESTIMATE, text, flags=re.DOTALL)
    if not match:
        raise Stop(f"column '{column}': not an integer, an N-M range or n/a "
                   "(optionally followed by one parenthetical)")
    value, note = match.group(1), match.group(2)
    if note is not None:
        note = note.strip() or None
    return (int(value) if re.fullmatch(r"[0-9]+", value) else value), note


def parse_count(cell, column):
    """The integer in a count cell, None if it is not recorded; raise Stop naming the column,
    without the cell text."""
    text = cell.strip()
    if text.lower() == NOT_RECORDED:
        return None
    if not re.fullmatch(r"[0-9]+", text):
        raise Stop(f"column '{column}': not an integer or \"{NOT_RECORDED}\"")
    return int(text)


def outcome_from_row(template_path, track_record_path, line_number):
    """The outcome data of one track-record row."""
    columns = template_columns(template_path)
    path = Path(track_record_path)
    if not path.is_file():
        raise Stop("--track-record is not a file")
    lines = LINE_END.split(path.read_text(encoding="utf-8"))
    if lines[-1] == "":
        lines.pop()
    if not 1 <= line_number <= len(lines):
        raise Stop(f"--line {line_number} is outside the file ({len(lines)} lines)")
    cells = split_row(lines[line_number - 1])
    if cells is None:
        raise Stop(f"line {line_number} is not a table row")
    if len(cells) != len(columns):
        raise Stop(f"line {line_number} has {len(cells)} columns; the template has {len(columns)}")
    if all(re.fullmatch(SEPARATOR_CELL, cell) for cell in cells):
        raise Stop(f"line {line_number} is the table's separator row")
    if cells == columns:
        raise Stop(f"line {line_number} is the table's header row")

    data = {}
    for column, cell in zip(columns, cells):
        field = OUTCOME_COLUMNS[column]
        if field is None:
            continue
        if column in ESTIMATE_NOTES:
            data[field], data[ESTIMATE_NOTES[column]] = parse_estimate(cell, column)
        elif field in COUNT_FIELDS:
            data[field] = parse_count(cell, column)
        else:
            data[field] = cell
    return data


# ---------------------------------------------------------------------------
# Event data per subcommand
# ---------------------------------------------------------------------------

def bool_or_none(value):
    return None if value is None else value == "true"


def place(text):
    """The place in a session that an option names, in the contract's form."""
    match = re.fullmatch(PLACE, text)
    if not match:
        raise argparse.ArgumentTypeError("must be <session id>[,reply=<n>][,step=<n>], numbers from 1")
    session_id, reply, step = match.groups()
    return {"session_id": session_id, "reply": int(reply) if reply else None, "step": int(step) if step else None}


def data_task_opened(args, repo_root):
    estimate = None
    if args.baseline_estimate is not None:
        estimate, note = parse_estimate(args.baseline_estimate, "--baseline-estimate")
        if note is not None:
            raise Stop("--baseline-estimate takes the value only; task_opened has no note field")
    return {
        "goal": args.goal,
        "consumer": args.consumer,
        "task_type": args.task_type,
        "topic": args.topic,
        "baseline": args.baseline,
        "baseline_estimate_min": estimate,
        "planned_chain": args.planned_chain,
        "eval_sampled": bool_or_none(args.eval_sampled),
    }


def data_gate(args, repo_root):
    return {"gate": args.gate, "decision": args.decision, "note": args.note}


def data_correction(args, repo_root):
    refs = {}
    for name in ("before", "after"):
        value = getattr(args, name)
        if value is not None and not Path(value).is_file():
            raise Stop(f"--{name} is not a file")
        refs[name] = file_ref_or_none(value, repo_root)
    return {
        "what_was_wrong": args.what_was_wrong,
        "how_found": args.how_found,
        **{field: getattr(args, field) for field in COUNT_FIELDS},
        "before_ref": refs["before"],
        "after_ref": refs["after"],
        "cause": args.cause,
        "fault_at": args.fault_at,
        "needed_info_at": args.needed_info_at,
    }


def data_rule_change(args, repo_root):
    return {
        "files": args.files,
        "commit": args.commit,
        "worker_updates_entry": args.worker_updates_entry,
        "triggered_by_event": args.triggered_by_event,
    }


def data_outcome(args, repo_root):
    template = args.template if args.template is not None else Path(repo_root) / TEMPLATE_PATH
    return outcome_from_row(template, args.track_record, args.line)


def data_archived(args, repo_root):
    path = args.archive_path
    if Path(path).is_absolute():
        path = repo_relative(path, repo_root)
    return {"archive_path": path, "reason": args.reason}


BUILDERS = {
    "task_opened": data_task_opened,
    "gate": data_gate,
    "correction": data_correction,
    "rule_change": data_rule_change,
    "outcome": data_outcome,
    "archived": data_archived,
}


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--topic", required=True, help="folder under output/intermediate_outputs/")
    common.add_argument("--task-id", required=True, help="<YYYY-MM-DD>-<short-slug>")
    common.add_argument("--mode", required=True, choices=["manual", "coordinator"])
    common.add_argument("--hop", type=int, help="hop number; omit for task-level events")
    common.add_argument("--ts", help="event time, ISO 8601 UTC; default: now")
    common.add_argument("--source", choices=["orchestrator", "coordinator", "transcript", "owner", "check"],
                        help="default depends on the event")
    common.add_argument("--fidelity", choices=["recorded", "reconstructed"], default="recorded")
    common.add_argument("--repo-root", default=str(REPO_ROOT), help="repo root; default: the repo holding this script")

    parser = argparse.ArgumentParser(
        prog="trace_event.py",
        description="Validate one live trace event and append it to trace_live_<task_id>.jsonl.",
    )
    sub = parser.add_subparsers(dest="event", required=True)

    p = sub.add_parser("task_opened", parents=[common])
    p.add_argument("--goal", required=True)
    p.add_argument("--consumer", required=True)
    p.add_argument("--task-type", required=True)
    p.add_argument("--baseline")
    p.add_argument("--baseline-estimate", help="minutes: integer, N-M or n/a")
    p.add_argument("--planned-chain", action="append", default=[], help="a worker; repeat in chain order")
    p.add_argument("--eval-sampled", choices=["true", "false"])

    p = sub.add_parser("gate", parents=[common])
    p.add_argument("--gate", required=True)
    p.add_argument("--decision", required=True, help="approved, revised or rejected")
    p.add_argument("--note")

    p = sub.add_parser("correction", parents=[common])
    p.add_argument("--what-was-wrong", required=True)
    p.add_argument("--how-found", required=True)
    p.add_argument("--unsupported-claims-fixed", type=int, help="claims fixed that had no source or a wrong one")
    p.add_argument("--deliverable-faults-fixed", type=int, help="bugs, wrong results and missing parts fixed")
    p.add_argument("--process-errors-fixed", type=int, help="rules or steps not followed")
    p.add_argument("--before", help="file as it was before the correction")
    p.add_argument("--after", help="file as it is after the correction")
    p.add_argument("--cause")
    p.add_argument("--fault-at", type=place, metavar="PLACE", help="<session id>[,reply=<n>][,step=<n>]")
    p.add_argument("--needed-info-at", type=place, metavar="PLACE", help="the same form")

    p = sub.add_parser("rule_change", parents=[common])
    p.add_argument("--file", action="append", default=[], dest="files", help="changed file; repeat")
    p.add_argument("--commit")
    p.add_argument("--worker-updates-entry")
    p.add_argument("--triggered-by-event")

    p = sub.add_parser("outcome", parents=[common])
    p.add_argument("--track-record", required=True, help="the owner's track-record log")
    p.add_argument("--line", required=True, type=int, help="1-based line number of the row")
    p.add_argument("--template", help="track-record template; default logs/TRACK_RECORD_TEMPLATE.md")

    p = sub.add_parser("archived", parents=[common])
    p.add_argument("--archive-path", required=True, help="where the task's files were moved")
    p.add_argument("--reason", required=True)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    repo_root = Path(args.repo_root)
    target = trace_dir(repo_root, args.topic) / f"trace_live_{args.task_id}.jsonl"
    try:
        check_ids(args.task_id, args.topic)
        check_version(target)
        data = BUILDERS[args.event](args, repo_root)
        validator = load_validator(repo_root)
        commit, dirty = git_state(repo_root)
    except Stop as exc:
        print(f"trace_event.py: error: {exc}", file=sys.stderr)
        sys.exit(2)

    event = header(
        args.event,
        task_id=args.task_id,
        hop=args.hop,
        mode=args.mode,
        source=args.source or DEFAULT_SOURCE[args.event],
        fidelity=args.fidelity,
        ts=args.ts or utc_now(),
        commit=commit,
        dirty=dirty,
        event_id=str(uuid.uuid4()),
    )
    event["data"] = data
    errors = validation_errors(validator, event) + ts_errors(event)
    if errors:
        report_invalid(event, errors, withhold_values=args.event == "outcome")
        sys.exit(2)

    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event) + "\n")
    print(f"appended {args.event} {event['event_id']} to {repo_relative(target, repo_root)}")
    sys.exit(0)


if __name__ == "__main__":
    main()
