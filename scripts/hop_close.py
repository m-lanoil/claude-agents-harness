#!/usr/bin/env python3
"""Rebuild the brief, hop_run, hop_steps and hop_result trace events of one hop at hop close.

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
Exit codes: 0 done, also if the step list is not complete or a check did not pass (a warning says
why); 2 bad invocation, invalid event, events that contradict each other, or a trace file that is
unreadable or holds an event of another schema version (nothing written).

Transcripts are looked up in the worker's folder under --projects-root (default
~/.claude/projects). The folder name is the worker directory's absolute path with every
character other than a letter or digit replaced by "-", matched case-insensitively (an
observed convention, not a documented one). --transcripts-dir replaces that lookup.

Events (event_id is a UUID derived from task id, hop and event name, so a rerun replaces the
four events in place and never duplicates them; other lines of the file are kept as they are):
- brief: brief_ref and output_ref (the deliverable) are path + sha256 at hop close.
  fetch_budget is --fetch-budget, else the first line starting "Suggested fetch budget: <n>"
  in the brief, else its first "fetch budget: <n>", else null.
  ts is --brief-ts, else the first prompt time of the hop record (local time), else the brief
  file's modified time.
- hop_run and hop_steps: read_sessions() over the hop's sessions. Coordinator mode takes the sessions
  from the record's trace blocks, and warns on stderr when turns differs from the sum of their
  num_turns, or the compactions from their precompact_count. A record without trace blocks (made
  before they existed), a result entry without a session id, no session at all, or a session without
  a transcript file gives fidelity "reconstructed".
  hop_run has the figures of summarize_transcripts.py and the context of trace_steps.py. cost_usd,
  duration_s and tokens are null if a session has not ended. compacted is true if a session was
  compacted, false if none was, and null if that is not known because a transcript was not read.
  hop_steps has the step list of trace_steps.py. It is not complete if a session is not known or has
  not ended. Folders outside the repo are named as in the --root and --optional-root options of the
  capture hook, read from the settings in the worker's folder. Whether a call of a document skill
  is fully known depends on those settings (skill_shell_off) and on the files of the plugin version
  that was loaded, both read at hop close.
- hop_result: the section scan of coordinator/acceptance.py (case-insensitive substring of the
  deliverable's text). acceptance is "pass" when the deliverable exists and no section is
  missing, else "fail", unless --acceptance is given. gaps come from the last result entry of
  the record (coordinator) whose status is not "malformed", plus --gap, each text once: the gaps of
  a malformed entry are the text of an error. self_critique_ref is --self-critique, else the hop record
  (coordinator), else the deliverable if its text mentions "self-critique". grounding is null
  unless --grounding gives the three counts. checks has the result of check_source_registration.py;
  run the hop close within 24 hours of the hop, or that check can become "unknown".
"""
import argparse
import json
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import capture_steps
import check_source_registration as registration
import doc_text
import summarize_transcripts as summary
import trace_event as trace
import trace_steps
from trace_event import Stop

TRACE_LABEL = "Trace fields (JSON):"
GAPS_LABEL = "- gaps:"
STATUS_LINE = r"- status: (.+)"
MALFORMED = "malformed"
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
REGISTRY_DIR = Path("servers") / "docs_fetcher"
SETTINGS_FILES = ("settings.local.json", "settings.json")
CAPTURE_SCRIPT = "capture_steps.py"
PROJECT_DIR = "${CLAUDE_PROJECT_DIR}"
SKILL_SHELL_KEY = "disableSkillShellExecution"
# Reasons of a step list that also leave it open whether a session was compacted.
UNREAD = ("session_not_known", "missing_transcript", "unreadable_transcript")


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
    """Return {"first_prompt": stamp or None,
    "results": [{"trace": dict or None, "gaps": list or None, "status": text or None}]}.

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
            record["results"].append({"trace": None, "gaps": None, "status": None})
        status = re.fullmatch(STATUS_LINE, last_line)
        if status and record["results"] and record["results"][-1]["status"] is None:
            record["results"][-1]["status"] = status.group(1)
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


def record_gaps(record):
    """The gaps of the last result entry that is not malformed. An entry without a status is usable."""
    with_gaps = [result for result in record["results"] if result["gaps"] is not None]
    usable = [result["gaps"] for result in with_gaps if result["status"] != MALFORMED]
    if usable:
        return list(usable[-1])
    note("every result entry with gaps in the hop record is malformed; no gaps taken from it" if with_gaps
         else "no gaps list found in the hop record")
    return []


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
# What the settings of a session's folder say
# ---------------------------------------------------------------------------

def read_settings(session_dir):
    """[(file name, settings)] of the settings files in session_dir; None for one that cannot be read."""
    found = []
    for name in SETTINGS_FILES:
        path = Path(session_dir) / ".claude" / name
        if path.is_file():
            try:
                found.append((name, json.loads(path.read_text(encoding="utf-8"))))
            except (OSError, ValueError):
                found.append((name, None))
    return found


def skill_shell_off(session_dir):
    """Whether the settings there turn off the shell commands in skills. Every file that has the key
    must say so, and every file must be readable, so no order of the files is assumed."""
    files = [settings for _, settings in read_settings(session_dir)]
    if not all(isinstance(settings, dict) for settings in files):
        return False
    values = [settings[SKILL_SHELL_KEY] for settings in files if SKILL_SHELL_KEY in settings]
    return bool(values) and all(value is True for value in values)


def capture_options(settings):
    """The options of every capture hook in a settings object, one list per hook."""
    hooks = settings.get("hooks") if isinstance(settings, dict) else None
    found = []
    for groups in hooks.values() if isinstance(hooks, dict) else []:
        for group in groups if isinstance(groups, list) else []:
            handlers = group.get("hooks") if isinstance(group, dict) else None
            for handler in handlers if isinstance(handlers, list) else []:
                options = handler.get("args") if isinstance(handler, dict) else None
                if not isinstance(options, list) or not all(isinstance(option, str) for option in options):
                    continue
                names = [Path(option).name for option in options]
                if CAPTURE_SCRIPT in names:
                    found.append(options[names.index(CAPTURE_SCRIPT) + 1:])
    return found


def watched_folders(session_dir, repo_root):
    """{name: folder} of the folders outside the repo that the capture hook watches in sessions
    started in session_dir, as its settings there say. The names are those of the capture records."""
    required, optional = [], []
    for name, settings in read_settings(session_dir):
        if settings is None:
            warn(f"{name} in the session's folder cannot be read; its watched folders are not known")
            continue
        for options in capture_options(settings):
            options = [option.replace(PROJECT_DIR, str(session_dir)) for option in options]
            args, _ = capture_steps.build_parser().parse_known_args(options)
            required += args.root
            optional += args.optional_root
    if not required:
        note("no capture hook in the settings of the session's folder; paths outside the repo are redacted")
        return {}
    # Every hook event repeats the same options, and Roots refuses a missing folder named twice.
    required = list(dict.fromkeys(required))
    optional = [text for text in dict.fromkeys(optional) if text not in required]
    try:
        roots = capture_steps.Roots(required, optional, [], repo_root)
    except capture_steps.Skip as exc:
        warn(f"the capture hook's folders cannot be used ({exc}); paths outside the repo are redacted")
        return {}
    return {name: folder for name, folder in roots.folders.items()
            if capture_steps.below(folder, repo_root) is None}


# ---------------------------------------------------------------------------
# What the sessions of a run say
# ---------------------------------------------------------------------------

class SessionRun:
    """The sessions of a hop, or one orchestrator session.

    figures     the data of hop_run, with compacted and context
    step_list   the data of hop_steps
    calls       the tool calls with their inputs and results, for checks; never write them out
    latest_ts   the time of the last dated line of the sessions' own transcripts, or None
    notes       why a figure is null"""

    def __init__(self, figures, step_list, calls, latest_ts, notes):
        self.figures = figures
        self.step_list = step_list
        self.calls = calls
        self.latest_ts = latest_ts
        self.notes = notes


def compacted_from(step_list, context):
    """Whether a session was compacted; None if none is known to be and a transcript was not read."""
    if any(session["compactions"] for session in (context or {"sessions": []})["sessions"]):
        return True
    return None if any(reason in UNREAD for reason in step_list["incomplete_reasons"]) else False


def read_sessions(session_ids, folders, repo_root, watched=None, window_tokens=None, sessions_known=True,
                  skills_inert=False):
    """The SessionRun of these sessions. Figures, context and steps come from the same reading of the
    transcripts, so a session that is still being written cannot make them differ.

    folders: where the transcripts may be. watched: see watched_folders(). sessions_known: False if
    the run may have had a session that is not in session_ids. skills_inert: see skill_shell_off()."""
    run = trace_steps.build(session_ids, folders, repo_root, watched, window_tokens, sessions_known, skills_inert)
    missing = list(run.step_list["missing_session_ids"])
    tally = summary.Tally()
    for rows, subagents in run.transcripts.values():
        tally.add_file(rows)
        for subagent_rows in subagents:
            tally.add_subagent_file(subagent_rows)
    if run.transcripts:
        figures, notes = summary.summarise(tally, list(session_ids), missing, window_tokens)
    else:
        figures, notes = summary.empty_data(list(session_ids), missing), []
    figures["context"] = run.context
    figures["compacted"] = compacted_from(run.step_list, run.context)
    return SessionRun(figures, run.step_list, run.calls, tally.latest_ts, notes)


def check_registration(run, repo_root):
    """The source registration check of a SessionRun, as it stands now."""
    return registration.check(run.step_list, run.calls, repo_root / REGISTRY_DIR, repo_root,
                              datetime.now(timezone.utc))


def call_difference(figures, step_list):
    """How tool_calls differs from the number of steps, or None. tool_calls is null if nothing was read."""
    calls, steps = figures["tool_calls"], step_list["step_count"]
    return None if (calls or 0) == steps else f"tool_calls is {calls}, but step_count is {steps}"


def broken_rules(figures, step_list, checks):
    """The rules of the contract that its schema cannot check and that a run's events break, as lines
    without any content; [] if there is none. tool_calls is left to call_difference()."""
    numbers = {step["n"] for step in step_list["steps"]}
    named = {n for check in checks for part in (check, *check["items"]) for n in part["steps"]}
    rules = [
        (figures["session_ids"] == step_list["session_ids"], "session_ids differs between the figures and the step list"),
        (figures["missing_session_ids"] == step_list["missing_session_ids"],
         "missing_session_ids differs between the figures and the step list"),
        (figures["compacted"] == compacted_from(step_list, figures["context"]),
         "compacted does not agree with the compactions"),
        (named <= numbers, "a check names a step that is not in the list"),
    ]
    return trace_steps.self_check(step_list, figures["context"]) + [text for holds, text in rules if not holds]


def list_state(step_list):
    """"complete", or "not complete" with the reasons."""
    if step_list["complete"]:
        return "complete"
    text = f"not complete ({', '.join(step_list['incomplete_reasons'])})"
    codes = dict.fromkeys(code for step in step_list["steps"] for code in step["unknown_reasons"])
    if codes:
        text += f"; {step_list['not_fully_known_count']} step(s) not fully known: {', '.join(codes)}"
    return text


def check_state(check):
    """A check's result and reason, with the items that did not pass."""
    items = [f"{item['item']} ({item['detail']})" for item in check["items"] if item["result"] in ("fail", "unknown")]
    return f"{check['rule']}: {check['result']}. {check['reason']}" + (f" {'; '.join(items)}" if items else "")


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


def compare_with_record(record, run):
    """Warn if the transcripts and the hop record disagree on turns or compactions."""
    # An entry without a trace block counts as unknown on every field.
    traces = [result["trace"] or dict.fromkeys(TRACE_KEYS) for result in record["results"]]
    figures = run.figures
    nums = [fields["num_turns"] for fields in traces]
    if figures["missing_session_ids"] or figures["turns"] is None or not nums:
        note("turns not compared with num_turns: a session was not read or the record has no result entry")
    elif None in nums:
        note("turns not compared: a result entry has no num_turns")
    elif figures["turns"] != sum(nums):
        warn(f"transcript turns {figures['turns']} differs from num_turns {sum(nums)} "
             f"(sum over {len(nums)} result entr{'y' if len(nums) == 1 else 'ies'} of the hop record)")

    counts = [fields["precompact_count"] for fields in traces]
    known = sum(count for count in counts if count is not None)
    if figures["compacted"] is None or not counts:
        note("compactions not compared with precompact_count: a session was not read or the record has no result entry")
        return
    found = sum(len(session["compactions"]) for session in figures["context"]["sessions"])
    if known > found or (None not in counts and known != found):
        warn(f"the transcripts show {found} compaction(s), but the hop record's precompact_count is {known}")


def run_events(args, run, reasons, base):
    """The hop_run and hop_steps events. reasons: why not every session of the hop is known."""
    missing = run.step_list["missing_session_ids"]
    for session_id in missing:
        note(f"session {session_id}: no transcript file found; fidelity is reconstructed")
    for reason in reasons:
        note(f"hop_run and hop_steps are reconstructed: {reason}")
    events = []
    for name, data in (("hop_run", run.figures), ("hop_steps", run.step_list)):
        event = trace.header(name, source="transcript", fidelity="reconstructed" if missing or reasons else "recorded",
                             ts=run.latest_ts or base["close_ts"], **base["header"],
                             event_id=event_id(args.task_id, args.hop, name))
        event["data"] = data
        events.append(event)
    return events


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


def hop_result_data(args, repo_root, record, checks):
    present, missing, text = section_scan(args.deliverable, args.sections)
    if args.self_critique is not None:
        self_critique_ref = trace.file_ref(args.self_critique, repo_root)
    elif record is not None:
        self_critique_ref = trace.file_ref(args.hop_record, repo_root)
    elif text is not None and "self-critique" in text:
        self_critique_ref = trace.file_ref(args.deliverable, repo_root)
    else:
        self_critique_ref = None
    gaps = (record_gaps(record) if record is not None else []) + args.gaps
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
        "gaps": list(dict.fromkeys(gaps)),
        "acceptance": acceptance,
        "validator": args.validator,
        "grounding": grounding,
        "checks": checks,
    }


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

def upsert(path, events):
    """Write events into the JSONL file at path: an event whose event_id is already there
    replaces that line in place; the others are appended. Returns the number replaced.
    Raises Stop, writing nothing, if an existing line is not JSON or is an event of another schema
    version."""
    trace.check_version(path)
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
        description="Rebuild the brief, hop_run, hop_steps and hop_result events of one hop, or list candidate "
                    "transcripts.",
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


def worker_directory(args, repo_root):
    return (Path(args.worker_dir) if args.worker_dir else repo_root / "workers" / args.worker).resolve()


def transcript_folders(transcripts_dir, projects_root, session_dir):
    """The folders that may hold the transcripts of sessions started in session_dir."""
    if transcripts_dir:
        return [Path(transcripts_dir)]
    folders = project_folders(projects_root, session_dir)
    if not folders:
        note("no transcript folder for the worker directory under --projects-root")
    return folders


def run_list_candidates(args, parser, repo_root):
    if not args.worker or not args.since or not args.until:
        parser.error("--list-candidates needs --worker, --since and --until")
    since, until = parse_time(args.since, "--since", parser), parse_time(args.until, "--until", parser)
    if since > until:
        parser.error("--since is after --until")
    folders = transcript_folders(args.transcripts_dir, args.projects_root, worker_directory(args, repo_root))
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
    repo_root = Path(args.repo_root).resolve()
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
        session_dir = worker_directory(args, repo_root)
        folders = transcript_folders(args.transcripts_dir, args.projects_root, session_dir)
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
        session_ids, reasons = hop_sessions(args, record)
        run = read_sessions(session_ids, folders, repo_root, watched_folders(session_dir, repo_root),
                            args.context_window, sessions_known=not reasons,
                            skills_inert=skill_shell_off(session_dir))
        checks = [check_registration(run, repo_root)]
        broken = broken_rules(run.figures, run.step_list, checks)
        difference = call_difference(run.figures, run.step_list)
        if difference and "malformed_call" not in run.step_list["incomplete_reasons"]:
            broken.append(difference)
        if broken:
            for text in broken:
                print(f"broken rule: {text}", file=sys.stderr)
            raise Stop("the events of the hop contradict each other; nothing written")
        for text in run.notes:
            note(text)
        if record is not None:
            compare_with_record(record, run)
        hop_result = trace.header("hop_result", source="check", fidelity="recorded",
                                  ts=base["close_ts"], **base["header"],
                                  event_id=event_id(args.task_id, args.hop, "hop_result"))
        hop_result["data"] = hop_result_data(args, repo_root, record, checks)

        events = [brief, *run_events(args, run, reasons, base), hop_result]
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

    if not run.step_list["complete"]:
        warn(f"the step list is {list_state(run.step_list)}")
    for check in checks:
        if check["result"] in ("fail", "unknown"):
            warn(check_state(check))
    print(f"wrote brief, hop_run, hop_steps and hop_result ({replaced} replaced) to "
          f"{trace.repo_relative(target, repo_root)}")
    sys.exit(0)


if __name__ == "__main__":
    main()
