#!/usr/bin/env python3
"""End-of-turn check: was every owner decision of this turn recorded as a trace event?

As a Claude Code Stop hook (the hook's JSON input on stdin):
  python3 scripts/check_live_gates.py
Dismiss a flag that is not a decision or a correction:
  python3 scripts/check_live_gates.py --dismiss <session_id>:<line> --topic <topic>
      --task-id <id> --reason <text>
Needs Python 3.11 or later, standard library only. Runs from any working directory.
Exit codes: as a hook always 0; --dismiss: 0 written, 2 bad invocation (nothing written).

The check applies the cross-check rules of export_trace.py to the owner prompts and
question-dialog answers of the turn that is ending: one after a question needs a gate event;
one with correction words needs a correction event, or a gate that is revised or rejected.
Two things differ from the export:
- Only the ending turn is checked. It starts at the first prompt after the last assistant
  message whose stop_reason is "end_turn"; the prompt may be a notification, which is not
  checked itself. The prompts of an interrupted turn, where no Stop hook ran, are included.
- The last prompt's window has no end, because the transcript may lag behind the session.

On a miss the hook prints a "block" decision, which sends Claude back once with the flag ids,
what each needs and how to clear it. No message text is ever printed. If the stop already
follows a stop hook's message (stop_hook_active), the turn ends.

The check is active only while a task is open: logs/ holds an active_task_log*.md, or an event
in any trace_live file is dated after the session's first dated line.

A dismissal is appended to output/intermediate_outputs/<topic>/trace_dismissed_<task_id>.txt,
which the export reads. A flag dismissed in any topic's file is cleared.

Any error lets the turn end, with a note to the user (systemMessage) that names the error's
type only.
"""
import argparse
import json
import re
import sys
from pathlib import Path

# export_trace.py and the modules it uses are imported inside the functions, so that a broken
# import is reported like any other error and the turn still ends.

REPO_ROOT = Path(__file__).resolve().parent.parent
TURN_END = "end_turn"
NEEDS = {
    "gate": "a gate event",
    "correction": "a correction event, or a gate event with decision revised or rejected",
}
# Sent to the Orchestrator. It avoids the cross-check's correction words and does not end with a
# question mark, so it cannot raise a flag if a transcript holds it as an ordinary message.
REMINDER = """\
Trace check: {count} owner message(s) or dialog answer(s) of this turn lack a trace event.
{flags}
Clear each flag in one of two ways, from the repo root, then end the turn:
1. If it was a decision or a correction, record the event. Pass the flag's time as --ts; an event \
dated later may fall outside the time window that is checked.
   uv run --with jsonschema python3 scripts/trace_event.py <gate|correction> --topic <topic> \
--task-id <id> --mode <manual|coordinator> --ts <flag time> <event options>
2. If it was neither, dismiss the flag.
   python3 scripts/check_live_gates.py --dismiss <flag id> --topic <topic> --task-id <id> \
--reason <text>"""


class Skip(Exception):
    """The check cannot run; the message is safe to show."""


# ---------------------------------------------------------------------------
# Check
# ---------------------------------------------------------------------------

def ends_turn(export, line):
    """Whether line belongs to a main-chain assistant message that ended its turn."""
    message = line.get("message")
    return (line.get("type") == "assistant" and export.main_chain(line)
            and isinstance(message, dict) and message.get("stop_reason") == TURN_END)


def turn_start(export, rows):
    """The line number of the first prompt of the transcript's last turn, or None."""
    start, ended = None, True
    for number, line in rows:
        if ends_turn(export, line):
            ended = True
        elif ended and export.prompt_text(line) is not None:
            start, ended = number, False
    return start


def task_open(export, rows, repo_root):
    """Whether a task log is active or a live event is dated after the session's first line."""
    if any((repo_root / "logs").glob("active_task_log*.md")):
        return True
    times = (export.parse_ts(line.get("timestamp")) for _, line in rows)
    first = next((moment for moment in times if moment is not None), None)
    if first is None:
        return False
    events, _ = export.live_events(repo_root)
    moments = (export.parse_ts(event.get("ts")) for event in events)
    return any(moment is not None and moment > first for moment in moments)


def dismissed_flags(export, repo_root):
    """The flag ids dismissed in any topic's file."""
    found = set()
    for path in (repo_root / "output" / "intermediate_outputs").glob("*/trace_dismissed_*.txt"):
        found |= set(export.read_dismissals(path))
    return found


def open_flags(payload, repo_root):
    """The export's flags for the ending turn that are not dismissed; [] if no task is open."""
    import export_trace as export

    if export.parse_ts("2026-01-01T00:00:00Z") is None:
        raise Skip("python3 is older than 3.11")
    session_id, transcript = payload.get("session_id"), payload.get("transcript_path")
    if not isinstance(session_id, str) or not isinstance(transcript, str):
        raise Skip("the hook input has no session_id or transcript_path")
    rows, _ = export.read_transcript(Path(transcript).expanduser())
    if not task_open(export, rows, repo_root):
        return []
    start = turn_start(export, rows)
    if start is None:
        return []
    prompts, _ = export.owner_prompts(rows)
    decisions, _ = export.live_decisions(repo_root)
    flags = export.session_flags(session_id, [p for p in prompts if p["line"] >= start], None, decisions)
    dismissed = dismissed_flags(export, repo_root)
    return [flag for flag in flags if flag["id"] not in dismissed]


def reminder(flags):
    lines = [f"- {flag['id']} at {flag['ts'] or 'an unknown time (dismiss only)'}: needs {NEEDS[flag['check']]}"
             for flag in flags]
    return REMINDER.format(count=len(flags), flags="\n".join(lines))


def let_turn_end(note):
    """End the turn with a note to the user."""
    print(json.dumps({"systemMessage": f"Missed-gate check skipped: {note}"}))
    sys.exit(0)


def run_hook(repo_root):
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if not isinstance(payload, dict):
            raise Skip("the hook input is not a JSON object")
        flags = [] if payload.get("stop_hook_active") else open_flags(payload, repo_root)
        decision = {"decision": "block", "reason": reminder(flags)} if flags else None
    except Skip as exc:
        let_turn_end(str(exc))
    except Exception as exc:
        let_turn_end(type(exc).__name__)
    if decision is not None:
        print(json.dumps(decision))
    sys.exit(0)


# ---------------------------------------------------------------------------
# Dismiss
# ---------------------------------------------------------------------------

def run_dismiss(args, parser, repo_root):
    import export_trace as export
    from trace_event import Stop, check_ids, repo_relative, trace_dir

    if args.topic is None or args.task_id is None or args.reason is None:
        parser.error("--dismiss needs --topic, --task-id and --reason")
    if not re.fullmatch(export.hop_close.SESSION_ID + r":[1-9][0-9]*", args.dismiss):
        parser.error("--dismiss takes a flag id, <session_id>:<line>")
    # One line per dismissal: every run of whitespace, line breaks included, becomes a space.
    reason = " ".join(args.reason.split())
    if not reason:
        parser.error("--reason is empty")
    try:
        check_ids(args.task_id, args.topic)
    except Stop as exc:
        parser.error(str(exc))
    folder = trace_dir(repo_root, args.topic)
    if not folder.is_dir():
        parser.error("--topic has no folder under output/intermediate_outputs/")
    if not (folder / f"trace_live_{args.task_id}.jsonl").is_file():
        print("note: this task has no trace_live file in the topic; check --topic and --task-id",
              file=sys.stderr)

    path = folder / f"trace_dismissed_{args.task_id}.txt"
    existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    separator = "\n" if existing and not existing.endswith("\n") else ""
    with path.open("a", encoding="utf-8") as handle:
        handle.write(f"{separator}{args.dismiss}\t{reason}\n")
    print(f"dismissed {args.dismiss} in {repo_relative(path, repo_root)}")
    sys.exit(0)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(
        prog="check_live_gates.py",
        description="Stop hook: send Claude back once if an owner decision of this turn has no trace "
                    "event. With --dismiss: clear one flag.",
    )
    parser.add_argument("--dismiss", metavar="FLAG_ID", help="the flag to dismiss, <session_id>:<line>")
    parser.add_argument("--topic", help="dismiss: folder under output/intermediate_outputs/")
    parser.add_argument("--task-id", help="dismiss: <YYYY-MM-DD>-<short-slug>")
    parser.add_argument("--reason", help="dismiss: why the flag is not a decision or a correction")
    parser.add_argument("--repo-root", default=str(REPO_ROOT), help="repo root; default: the repo holding this script")
    return parser


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        # argparse exits 2 on a bad argument, which would block a Stop hook's turn every time.
        if any(a in ("-h", "--help") or a.startswith("--dismiss") for a in argv):
            raise
        let_turn_end("unexpected arguments")
    if args.dismiss is None:
        run_hook(Path(args.repo_root))
    run_dismiss(args, parser, Path(args.repo_root))


if __name__ == "__main__":
    main()
