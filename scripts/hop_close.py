#!/usr/bin/env python3
"""Rebuild the brief, hop_run and hop_result trace events of one hop at hop close.

Close a hop (writes output/intermediate_outputs/<topic>/trace_rebuilt_<task_id>.jsonl):
  uv run --with jsonschema python3 scripts/hop_close.py --topic <topic> --task-id <id> --hop <n>
      --mode manual|coordinator --worker <name> --brief <file> --deliverable <file>
      --section <name> [--section ...]
      [--hop-record <file>]            coordinator mode: required; manual mode: not allowed
      [--session-id <id> ...]          manual: the sessions the owner confirmed;
                                       coordinator: added to the record's sessions
      [--projects-root <dir>] [--worker-dir <dir>] [--transcripts-dir <dir>]
      [--context-window <tokens>] [--fetch-budget <n>] [--approved-url <url> ...]
      [--unverified-claims-flagged true|false] [--gap <text> ...] [--self-critique <file>]
      [--acceptance pass|fail|escalated] [--validator <text>]
      [--grounding <quotes> <unmatched> <case_differs>] [--brief-ts <ISO 8601>]
List candidate transcripts of a manual hop (prints metadata only, writes nothing):
  python3 scripts/hop_close.py --list-candidates --worker <name> --since <time> --until <time>
      [--projects-root <dir>] [--worker-dir <dir>]
Exit codes: 0 done, 2 bad invocation, invalid event or unreadable trace file (nothing written).

Transcripts are looked up in the worker's folder under --projects-root (default
~/.claude/projects). The folder name is the worker directory's absolute path with every
character other than a letter or digit replaced by "-", matched case-insensitively (an
observed convention, not a documented one). --transcripts-dir replaces that lookup.

Events (event_id is a UUID derived from task id, hop and event name, so a rerun replaces the
three events in place and never duplicates them; other lines of the file are kept as they are):
- brief: brief_ref and output_ref (the deliverable) are path + sha256 at hop close.
  fetch_budget is --fetch-budget, else the first line starting "Suggested fetch budget: <n>"
  in the brief, else its first "fetch budget: <n>", else null.
  ts is --brief-ts, else the first prompt time of the hop record (local time), else the brief
  file's modified time.
- hop_run: the counting of summarize_transcripts.py over the hop's sessions. Coordinator mode
  takes the sessions from the record's trace blocks, sets compacted from their precompact_count
  (true if any is above 0, false if all are 0, else null) and warns on stderr when turns differs
  from the sum of their num_turns. A record without trace blocks (made before they existed), a
  result entry without a session id, no session at all, or a session without a transcript file
  gives fidelity "reconstructed".
- hop_result: the section scan of coordinator/acceptance.py (case-insensitive substring of the
  deliverable's text). acceptance is "pass" when the deliverable exists and no section is
  missing, else "fail", unless --acceptance is given. gaps come from the last result entry of
  the record (coordinator) plus --gap. self_critique_ref is --self-critique, else the hop record
  (coordinator), else the deliverable if its text mentions "self-critique". grounding is null
  unless --grounding gives the three counts.
"""
import argparse
import json
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import doc_text
import summarize_transcripts as summary
import trace_event as trace
from trace_event import Stop

TRACE_LABEL = "Trace fields (JSON):"
GAPS_LABEL = "- gaps:"
FENCE_OPEN = r"(`{3,})(\S*)"
PROMPT_HEADING = r"## [0-9]+\. .+ — ([0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2})"
RESULT_HEADING = r"## Result [0-9]+: .+"
RECORD_STAMP_FORMAT = "%Y-%m-%d %H:%M:%S"
# "Fetch budget: 3", also with markdown emphasis around the label ("**Fetch budget:** 3").
FETCH_BUDGET = r"fetch budget[*_]*:[\s*_]*([0-9]+)"
# The brief's own budget line, which wins over a budget quoted elsewhere in the brief. A list
# marker and markdown emphasis may come before the label.
SUGGESTED_BUDGET = (r"^[ \t]*(?:(?:[-*+]|[0-9]+[.)])[ \t]+)?[*_]*suggested fetch budget[*_]*:"
                    r"[ \t*_]*([0-9]+)")
SESSION_ID = r"[A-Za-z0-9-]{1,64}"
WORKER = r"[a-z0-9_-]{1,40}"
DEFAULT_VALIDATOR = "section scan (hop_close.py)"
TRACE_KEYS = ("session_id", "num_turns", "precompact_count")


def warn(text):
    print(f"warning: {text}", file=sys.stderr)


def note(text):
    print(f"note: {text}", file=sys.stderr)


def event_id(task_id, hop, event):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"trace-event:{task_id}:{hop}:{event}"))


def to_utc(moment):
    """An aware or naive (taken as local time) datetime as ISO 8601 UTC with a Z."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# Hop record
# ---------------------------------------------------------------------------

def is_count(value):
    return isinstance(value, int) and not isinstance(value, bool)


def trace_fields(raw):
    """The three trace fields from a parsed trace block; anything malformed becomes None."""
    fields = dict.fromkeys(TRACE_KEYS)
    if not isinstance(raw, dict):
        return fields
    session_id = raw.get("session_id")
    if isinstance(session_id, str) and re.fullmatch(SESSION_ID, session_id):
        fields["session_id"] = session_id
    for key in ("num_turns", "precompact_count"):
        if is_count(raw.get(key)):
            fields[key] = raw[key]
    return fields


def parse_hop_record(text):
    """Return {"first_prompt": stamp or None, "results": [{"trace": dict or None, "gaps": list or None}]}.

    Only top-level lines count: every prompt, self-critique and JSON value in a record sits
    in a fence, so a heading or label inside one is never taken for the record's own.
    A fenced block belongs to the label on the last non-blank top-level line before it.
    """
    record = {"first_prompt": None, "results": []}
    fence, info, body, label, last_line = None, "", [], None, None
    for line in text.split("\n"):
        if fence is not None:
            if line == fence:
                if record["results"] and info == "json":
                    store_block(record["results"][-1], label, "\n".join(body))
                fence = None
            else:
                body.append(line)
            continue
        opening = re.fullmatch(FENCE_OPEN, line)
        if opening:
            fence, info, body, label = opening.group(1), opening.group(2), [], last_line
            continue
        if not line.strip():
            continue
        last_line = line.strip()
        prompt = re.fullmatch(PROMPT_HEADING, line)
        if prompt and record["first_prompt"] is None:
            record["first_prompt"] = prompt.group(1)
        if re.fullmatch(RESULT_HEADING, line):
            record["results"].append({"trace": None, "gaps": None})
    return record


def store_block(result, label, text):
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return
    if label == TRACE_LABEL:
        result["trace"] = trace_fields(value)
    elif label == GAPS_LABEL and isinstance(value, list):
        result["gaps"] = [item if isinstance(item, str) else json.dumps(item) for item in value]


# ---------------------------------------------------------------------------
# Transcript folders
# ---------------------------------------------------------------------------

def slug(path):
    """The projects-folder name observed for a working directory."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def project_folders(projects_root, worker_dir):
    root = Path(projects_root)
    if not root.is_dir():
        return []
    want = slug(worker_dir).casefold()
    return sorted(p for p in root.iterdir() if p.is_dir() and p.name.casefold() == want)


def main_user_lines(rows):
    return sum(1 for r in rows if r.get("type") == "user" and r.get("isSidechain") is not True)


def list_candidates(folders, since, until):
    """[(session id, modified UTC, size in bytes, main-chain user lines)] modified in [since, until]."""
    found = []
    for folder in folders:
        for path in sorted(folder.glob("*.jsonl")):
            stat = path.stat()
            modified = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
            if since <= modified <= until:
                rows, _ = summary.read_jsonl(path)
                found.append((path.stem, to_utc(modified), stat.st_size, main_user_lines(rows)))
    return sorted(found, key=lambda row: row[1])


def parse_time(text, flag, parser):
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        parser.error(f"{flag} must be an ISO 8601 time, e.g. 2026-12-09T10:00:00Z")
    return moment.astimezone(timezone.utc)


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------

def fetch_budget(args, brief_text):
    if args.fetch_budget is not None:
        return args.fetch_budget
    match = (re.search(SUGGESTED_BUDGET, brief_text, flags=re.IGNORECASE | re.MULTILINE)
             or re.search(FETCH_BUDGET, brief_text, flags=re.IGNORECASE))
    return int(match.group(1)) if match else None


def brief_ts(args, record):
    if args.brief_ts:
        return args.brief_ts
    if record is not None and record["first_prompt"]:
        return to_utc(datetime.strptime(record["first_prompt"], RECORD_STAMP_FORMAT))
    return to_utc(datetime.fromtimestamp(Path(args.brief).stat().st_mtime, tz=timezone.utc))


def brief_data(args, repo_root, brief_text):
    return {
        "worker": args.worker,
        "brief_ref": trace.file_ref(args.brief, repo_root),
        "fetch_budget": fetch_budget(args, brief_text),
        "approved_urls": args.approved_urls,
        "output_ref": trace.file_ref_or_none(args.deliverable, repo_root),
        "required_sections": args.sections,
        "unverified_claims_flagged": trace.bool_or_none(args.unverified_claims_flagged),
    }


def hop_sessions(args, record):
    """(session ids in order, reasons the hop_run is reconstructed)."""
    reasons, ids = [], []
    if record is not None:
        traces = [r["trace"] for r in record["results"]]
        if not record["results"]:
            reasons.append("the hop record has no result entry")
        elif all(t is None for t in traces):
            reasons.append("the hop record has no trace block (written before trace blocks existed)")
        elif any(t is None or t["session_id"] is None for t in traces):
            reasons.append("a result entry of the hop record has no session id")
        ids = [t["session_id"] for t in traces if t is not None and t["session_id"] is not None]
    ids = list(dict.fromkeys(ids + args.session_ids))
    if not ids:
        reasons.append("no session id: none in the record and none confirmed with --session-id")
    return ids, reasons


def compacted_from(traces):
    counts = [t["precompact_count"] for t in traces]
    if any(c is not None and c > 0 for c in counts):
        return True
    if counts and all(c is not None for c in counts):
        return False
    return None


def hop_run_event(args, record, folders, base):
    session_ids, reasons = hop_sessions(args, record)
    tally, missing, read = summary.Tally(), [], 0
    for session_id in session_ids:
        path = next((f / f"{session_id}.jsonl" for f in folders if (f / f"{session_id}.jsonl").is_file()), None)
        if path is None:
            missing.append(session_id)
            note(f"session {session_id}: no transcript file found; fidelity is reconstructed")
            continue
        rows, bad = summary.read_jsonl(path)
        if bad:
            note(f"session {session_id}: {bad} line(s) not a JSON object, skipped")
        tally.add_file(rows)
        read += 1
    if read:
        data, notes = summary.summarise(tally, session_ids, missing, args.context_window)
        for text in notes:
            note(text)
    else:
        data = summary.empty_data(session_ids, missing)
    for reason in reasons:
        note(f"hop_run is reconstructed: {reason}")

    # An entry without a trace block counts as unknown on every field.
    traces = [r["trace"] or dict.fromkeys(TRACE_KEYS) for r in record["results"]] if record else []
    if record is None:
        note("compacted is null: manual hops have no PreCompact count")
    else:
        data["compacted"] = compacted_from(traces)
        if data["compacted"] is None:
            note("compacted is null: a result entry has no precompact_count")
        nums = [t["num_turns"] for t in traces]
        if missing or not read or not nums:
            note("turns not compared with num_turns: a session was not read or the record has no result entry")
        elif any(n is None for n in nums):
            note("turns not compared: a result entry has no num_turns")
        elif data["turns"] != sum(nums):
            warn(f"transcript turns {data['turns']} differs from num_turns {sum(nums)} "
                 f"(sum over {len(nums)} result entr{'y' if len(nums) == 1 else 'ies'} of the hop record)")

    reconstructed = bool(missing or reasons)
    event = trace.header("hop_run", source="transcript",
                         fidelity="reconstructed" if reconstructed else "recorded",
                         ts=tally.latest_ts or base["close_ts"], **base["header"],
                         event_id=event_id(args.task_id, args.hop, "hop_run"))
    event["data"] = data
    return event


def section_scan(path, sections):
    """(sections present, sections missing, lowercased text or None), as acceptance.py scans."""
    path = Path(path)
    if not path.is_file():
        note("the deliverable does not exist; every section is missing")
        return [], list(sections), None
    try:
        text = doc_text.read_text(path).lower()
    except UnicodeDecodeError:
        note("the deliverable is not readable as UTF-8 text; every section is missing")
        return [], list(sections), None
    except doc_text.ExtractionError as exc:
        note(f"the deliverable's text could not be read ({exc}); every section is missing")
        return [], list(sections), None
    present = [s for s in sections if s.lower() in text]
    return present, [s for s in sections if s.lower() not in text], text


def hop_result_data(args, repo_root, record):
    present, missing, text = section_scan(args.deliverable, args.sections)
    if args.self_critique is not None:
        self_critique_ref = trace.file_ref(args.self_critique, repo_root)
    elif record is not None:
        self_critique_ref = trace.file_ref(args.hop_record, repo_root)
    elif text is not None and "self-critique" in text:
        self_critique_ref = trace.file_ref(args.deliverable, repo_root)
    else:
        self_critique_ref = None
    gaps = []
    if record is not None:
        with_gaps = [r["gaps"] for r in record["results"] if r["gaps"] is not None]
        if with_gaps:
            gaps = list(with_gaps[-1])
        else:
            note("no gaps list found in the hop record")
    gaps += args.gaps
    deliverable_ref = trace.file_ref_or_none(args.deliverable, repo_root)
    acceptance = args.acceptance or ("pass" if deliverable_ref is not None and not missing else "fail")
    grounding = None
    if args.grounding is not None:
        quotes, unmatched, case_differs = args.grounding
        grounding = {"quotes": quotes, "unmatched": unmatched, "case_differs": case_differs}
    return {
        "deliverable_ref": deliverable_ref,
        "sections_present": present,
        "sections_missing": missing,
        "self_critique_ref": self_critique_ref,
        "gaps": gaps,
        "acceptance": acceptance,
        "validator": args.validator,
        "grounding": grounding,
    }


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

def upsert(path, events):
    """Write events into the JSONL file at path: an event whose event_id is already there
    replaces that line in place; the others are appended. Returns the number replaced.
    Raises Stop, writing nothing, if an existing line is not JSON."""
    existing = []
    if path.is_file():
        for number, line in enumerate(summary.split_lines(path.read_text(encoding="utf-8")), start=1):
            if not line.strip():
                continue
            try:
                existing.append(json.loads(line))
            except json.JSONDecodeError:
                raise Stop(f"line {number} of {path.name} is not JSON; nothing written") from None
    new = {e["event_id"]: e for e in events}
    out, replaced = [], set()
    for item in existing:
        eid = item.get("event_id") if isinstance(item, dict) else None
        if isinstance(eid, str) and eid in new:
            if eid not in replaced:
                out.append(new[eid])
                replaced.add(eid)
            continue
        out.append(item)
    out += [e for eid, e in new.items() if eid not in replaced]
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text("".join(json.dumps(item) + "\n" for item in out), encoding="utf-8")
    temporary.replace(path)
    return len(replaced)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(
        prog="hop_close.py",
        description="Rebuild the brief, hop_run and hop_result events of one hop, or list candidate transcripts.",
    )
    parser.add_argument("--list-candidates", action="store_true",
                        help="list transcripts changed between --since and --until; write nothing")
    parser.add_argument("--since", help="list-candidates: start time, ISO 8601 (no offset = local time)")
    parser.add_argument("--until", help="list-candidates: end time, ISO 8601 (no offset = local time)")
    parser.add_argument("--worker", help="worker name, e.g. developer")
    parser.add_argument("--worker-dir", help="the worker's working directory; default <repo>/workers/<worker>")
    parser.add_argument("--projects-root", default=str(Path.home() / ".claude" / "projects"),
                        help="Claude Code projects folder; default ~/.claude/projects")
    parser.add_argument("--transcripts-dir", help="read <session-id>.jsonl from here instead")

    parser.add_argument("--topic")
    parser.add_argument("--task-id")
    parser.add_argument("--hop", type=int)
    parser.add_argument("--mode", choices=["manual", "coordinator"])
    parser.add_argument("--brief")
    parser.add_argument("--deliverable")
    parser.add_argument("--section", action="append", default=[], dest="sections")
    parser.add_argument("--hop-record")
    parser.add_argument("--session-id", action="append", default=[], dest="session_ids")
    parser.add_argument("--context-window", type=int)
    parser.add_argument("--fetch-budget", type=int)
    parser.add_argument("--approved-url", action="append", default=[], dest="approved_urls")
    parser.add_argument("--unverified-claims-flagged", choices=["true", "false"])
    parser.add_argument("--gap", action="append", default=[], dest="gaps")
    parser.add_argument("--self-critique")
    parser.add_argument("--acceptance", choices=["pass", "fail", "escalated"])
    parser.add_argument("--validator", default=DEFAULT_VALIDATOR)
    parser.add_argument("--grounding", nargs=3, type=int, metavar=("QUOTES", "UNMATCHED", "CASE_DIFFERS"))
    parser.add_argument("--brief-ts", help="brief event time, ISO 8601 UTC")
    parser.add_argument("--repo-root", default=str(trace.REPO_ROOT), help="repo root; default: the repo holding this script")
    return parser


def worker_folders(args, repo_root):
    if args.transcripts_dir:
        return [Path(args.transcripts_dir)]
    worker_dir = Path(args.worker_dir) if args.worker_dir else repo_root / "workers" / args.worker
    folders = project_folders(args.projects_root, worker_dir.resolve())
    if not folders:
        note("no transcript folder for the worker directory under --projects-root")
    return folders


def run_list_candidates(args, parser, repo_root):
    if not args.worker or not args.since or not args.until:
        parser.error("--list-candidates needs --worker, --since and --until")
    since, until = parse_time(args.since, "--since", parser), parse_time(args.until, "--until", parser)
    if since > until:
        parser.error("--since is after --until")
    folders = worker_folders(args, repo_root)
    print("session_id\tmodified_utc\tsize_bytes\tmain_user_lines")
    for session_id, modified, size, users in list_candidates(folders, since, until):
        print(f"{session_id}\t{modified}\t{size}\t{users}")
    note("confirm the hop's sessions with the owner, then pass each with --session-id")
    sys.exit(0)


def check_close_args(args, parser):
    for name in ("topic", "task_id", "hop", "mode", "worker", "brief", "deliverable"):
        if getattr(args, name) is None:
            parser.error(f"--{name.replace('_', '-')} is required")
    if not re.fullmatch(WORKER, args.worker):
        parser.error("--worker must be a worker name (lowercase letters, digits, '_', '-')")
    if args.mode == "coordinator" and not args.hop_record:
        parser.error("--hop-record is required in coordinator mode")
    if args.mode == "manual" and args.hop_record:
        parser.error("--hop-record is for coordinator mode; manual hops have no hop record")
    if not Path(args.brief).is_file():
        parser.error("--brief is not a file")
    if args.hop_record and not Path(args.hop_record).is_file():
        parser.error("--hop-record is not a file")
    if args.self_critique and not Path(args.self_critique).is_file():
        parser.error("--self-critique is not a file")
    for session_id in args.session_ids:
        if not re.fullmatch(SESSION_ID, session_id):
            parser.error("--session-id must be letters, digits and hyphens only")
    if args.context_window is not None and args.context_window <= 0:
        parser.error("--context-window must be a positive integer")


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    repo_root = Path(args.repo_root)
    if args.list_candidates:
        run_list_candidates(args, parser, repo_root)
    check_close_args(args, parser)

    try:
        trace.check_ids(args.task_id, args.topic)
        validator = trace.load_validator(repo_root)
        commit, dirty = trace.git_state(repo_root)
        record = None
        if args.hop_record:
            record = parse_hop_record(Path(args.hop_record).read_text(encoding="utf-8"))
        brief_text = Path(args.brief).read_text(encoding="utf-8", errors="replace")
        folders = worker_folders(args, repo_root)
        base = {
            "close_ts": trace.utc_now(),
            "header": {"task_id": args.task_id, "hop": args.hop, "mode": args.mode,
                       "commit": commit, "dirty": dirty},
        }
        record_source = "coordinator" if args.mode == "coordinator" else "orchestrator"

        brief = trace.header("brief", source=record_source, fidelity="recorded",
                             ts=brief_ts(args, record), **base["header"],
                             event_id=event_id(args.task_id, args.hop, "brief"))
        brief["data"] = brief_data(args, repo_root, brief_text)
        hop_run = hop_run_event(args, record, folders, base)
        hop_result = trace.header("hop_result", source="check", fidelity="recorded",
                                  ts=base["close_ts"], **base["header"],
                                  event_id=event_id(args.task_id, args.hop, "hop_result"))
        hop_result["data"] = hop_result_data(args, repo_root, record)

        events = [brief, hop_run, hop_result]
        invalid = False
        for event in events:
            errors = trace.validation_errors(validator, event) + trace.ts_errors(event)
            if errors:
                trace.report_invalid(event, errors)
                invalid = True
        if invalid:
            raise Stop("an event is invalid; nothing written")

        target = trace.trace_dir(repo_root, args.topic) / f"trace_rebuilt_{args.task_id}.jsonl"
        replaced = upsert(target, events)
    except Stop as exc:
        print(f"hop_close.py: error: {exc}", file=sys.stderr)
        sys.exit(2)

    print(f"wrote brief, hop_run and hop_result ({replaced} replaced) to "
          f"{trace.repo_relative(target, repo_root)}")
    sys.exit(0)


if __name__ == "__main__":
    main()
