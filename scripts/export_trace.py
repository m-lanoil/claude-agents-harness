#!/usr/bin/env python3
"""Export one task's trace as a self-contained, cleaned bundle.

Export (delivers <exchange>/traces/<task_id>/<n>/):
  uv run --with jsonschema python3 scripts/export_trace.py --topic <topic> --task-id <id>
      [--exchange <dir>] [--orchestrator-session <id> ...] [--context-window <tokens>] [--denylist <file>]
      [--replace] [--dry-run]
      [--projects-root <dir>] [--orchestrator-dir <dir> ...] [--transcripts-dir <dir>]
List candidate orchestrator transcripts (prints metadata only, writes nothing):
  python3 scripts/export_trace.py --list-candidates --since <time> --until <time>
      [--projects-root <dir>] [--orchestrator-dir <dir> ...] [--transcripts-dir <dir>]
Exit codes: 0 exported, also if a step list is not complete or a check across the task gave a
warning; 2 bad invocation, no exchange folder, invalid or conflicting events, a broken rule,
missing denylist or a cleaning leftover (nothing written), or a file system error while delivering.

Exchange: the folder shared with the harness-evals repo, from --exchange or else the environment
variable HARNESS_EXCHANGE_DIR; an empty value counts as not set. It must be an existing folder,
also for --dry-run; setup_clone.py makes it, this script makes only traces/ and traces/<task_id>/
in it. A delivery is written to a hidden folder in traces/<task_id>/ and then renamed to the task's
next number, which is one above the highest entry there that is named by a number (from 1, no
leading zero; other names are ignored). A delivery is never changed afterwards. A task that has a
numbered entry stops the export unless --replace, which adds the next number. A file system error
while delivering may leave the hidden folder behind; readers skip it.

Events: output/intermediate_outputs/<topic>/trace_live_<task_id>.jsonl and
trace_rebuilt_<task_id>.jsonl are merged (a missing file is skipped; both missing stops).
Every event is validated against the schema and must carry the task id. An event of another schema
version than trace_event.py writes stops the export, and the error names that cause. Events with the
same event_id are kept once; the same event_id with different content stops the export.
Events are sorted by ts, then hop (task-level events first), then file (live first) and
line. Each event is cleaned as clean_trace.py --kind event does, and validated again.

Orchestrator sessions: each --orchestrator-session gives one orchestrator_run event, with the figures
and the step list of hop_close.read_sessions(). It goes into the bundle only, never into a trace
file. Its event_id is derived from the task and the session, its ts is the session's last dated
line, and its mode is that of the task_opened event, which the task must then have exactly once. It
is placed by ts, but never before task_opened or after archived. A session that is still open is
exported with a warning.

Checks across the task: a hop with any of HOP_EVENTS must have each of them exactly once, and
hop_close.broken_rules() must find nothing in a hop or an orchestrator session; otherwise the export
stops. These only give a warning: a number of tool calls that differs from the number of steps, and a
fault_at or needed_info_at that names a session, reply or step that the task does not have. Warnings
go to stderr and into the manifest's "warnings", without any message text.

--dry-run does all of this up to and including the leftover check, prints the same report and the
size of events.jsonl, and writes nothing. It also runs if a delivery exists.

Artifacts: for every *_ref of an event, the file at that repo-relative path is read. If its
sha256 is still the ref's, a cleaned copy (clean_trace.py --kind text) is written to
artifacts/<sha256 of the cleaned copy>. Otherwise no artifact is written and the manifest
lists the ref as "missing" (no such file, or a path that is redacted or outside the repo),
"changed" (the file's sha256 differs) or "not_text" (not UTF-8). The export goes ahead.

Cleaning: the denylist is logs/trace_denylist.txt unless --denylist; a missing file stops
the export, an empty one is allowed. After cleaning, every bundle file is checked line by
line for a denylisted name, the user name, any path form the cleaner redacts, the repo root or the
home directory. Any hit stops the export and is reported by file and line number only.
events.jsonl and manifest.json keep non-ASCII text as it is, except U+2028, U+2029 and U+0085,
which are written as \\u escapes so that str.splitlines does not split a line there.

Cross-check (--orchestrator-session, repeatable; the owner confirms the sessions, e.g. from
--list-candidates): in each orchestrator transcript, an owner prompt is a main-chain "user"
line that is neither a tool result nor isMeta nor isCompactSummary (the summary Claude Code inserts
after a compaction), and whose origin.kind is "human" (a line without one counts unless its text
starts with NOTIFICATION_TAG). A prompt that follows an assistant
turn whose last text block ends with "?" needs a gate event; any other prompt that contains a
word of CORRECTION_KEYWORDS needs a correction event, or a gate whose decision is revised or
rejected. An owner answer is a main-chain "user" line with a tool_result for a main-chain
assistant tool_use named AskUserQuestion (matched by tool_use_id; the answer itself is never
read); it needs a gate event. The event is looked for in every
output/intermediate_outputs/*/trace_live_*.jsonl, with ts from the prompt or answer (to the
second) to the next owner prompt or answer (or the transcript's last line). An unmatched
prompt or answer is a flag <session_id>:<line>; flags never stop the export, and no message
text is printed or stored. Dismissals are read from
output/intermediate_outputs/<topic>/trace_dismissed_<task_id>.txt: one flag id per line,
optionally followed by a tab and a reason.
"""
import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import clean_trace
import hop_close
import trace_event as trace
import trace_steps
from trace_event import Stop

BUNDLE_FORMAT = 1
DENYLIST_PATH = Path("logs") / "trace_denylist.txt"
EXCHANGE_VARIABLE = "HARNESS_EXCHANGE_DIR"  # harness-evals uses the same name
DELIVERY_NUMBER = re.compile(r"[1-9][0-9]*")
CORRECTION_KEYWORDS = ("no", "wrong", "instead", "revise", "fix", "not what", "undo")
CORRECTION_WORDS = re.compile(
    r"(?<!\w)(?:" + "|".join(re.escape(word) for word in CORRECTION_KEYWORDS) + r")(?!\w)",
    re.IGNORECASE,
)
REVISING_DECISIONS = ("revised", "rejected")
# The cleaner's own pattern, so the two cannot drift apart. The placeholders are replaced
# by PLACEHOLDER_PROBE before the search.
LEFTOVER_PATH = clean_trace.ABS_PATH
DIALOG_TOOL = "AskUserQuestion"
OWNER_ORIGIN = "human"
NOTIFICATION_TAG = "<task-notification"
# Claude Code marks a Stop hook's reminder isMeta; the prefix is checked too, in case it does not.
HOOK_FEEDBACK = "Stop hook feedback:"
# Line breaks of str.splitlines that json.dumps(ensure_ascii=False) leaves raw in a string.
RAW_LINE_BREAKS = {"\u2028": "\\u2028", "\u2029": "\\u2029", "\x85": "\\u0085"}
PLACEHOLDERS = (clean_trace.REDACTED_NAME, clean_trace.REDACTED_PATH)
# Stands in for a placeholder in the leftover check and must block a path match on both
# sides: "<" cannot follow a path's leading "/" ("/<redacted-path>" is not a path), and "_"
# is a word character, so no path starts right after it ("<redacted-name>/x" is not a path).
PLACEHOLDER_PROBE = "<_"
SOURCES = (("trace_live", "trace_live_{}.jsonl"), ("trace_rebuilt", "trace_rebuilt_{}.jsonl"))
# The events that a hop has once.
HOP_EVENTS = ("brief", "hop_run", "hop_steps", "hop_result")
SESSION_EVENT = "orchestrator_run"
PLACE_FIELDS = ("fault_at", "needed_info_at")


def note(text):
    print(f"note: {text}", file=sys.stderr)


def warn(text):
    print(f"warning: {text}", file=sys.stderr)


def parse_ts(value):
    """An ISO 8601 time with an offset as an aware UTC datetime, else None."""
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    return moment.astimezone(timezone.utc)


def iso(moment):
    return None if moment is None else hop_close.to_utc(moment)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# Merge
# ---------------------------------------------------------------------------

def read_events(path, label):
    """[(line number, event)] of a trace file; raise Stop on a line that is not a JSON object."""
    events = []
    for number, line in enumerate(clean_trace.split_lines(path.read_text(encoding="utf-8")), start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            raise Stop(f"{label} line {number} is not JSON") from None
        if not isinstance(value, dict):
            raise Stop(f"{label} line {number} is not a JSON object")
        events.append((number, value))
    return events


def merge(sources, task_id, validator):
    """The events of sources [(label, path)], validated, deduplicated by event_id and sorted.

    Returns (events, {label: events read or None if there is no file})."""
    seen, merged, problems, counts, other_version = {}, [], [], {}, 0
    for index, (label, path) in enumerate(sources):
        if not path.is_file():
            counts[label] = None
            note(f"{label}: no file for this task; skipped")
            continue
        read = read_events(path, label)
        counts[label] = len(read)
        for number, event in read:
            where = f"{label} line {number}"
            if event.get("schema_version") != trace.SCHEMA_VERSION:
                problems.append(f"{where}: schema_version is not {trace.SCHEMA_VERSION}")
                other_version += 1
                continue
            errors = trace.validation_errors(validator, event)
            if errors:
                problems += [f"{where}: {p}: failed '{keyword}'" for p, keyword, _ in errors]
                continue
            if event["task_id"] != task_id:
                problems.append(f"{where}: task_id is not {task_id}")
                continue
            if event["event"] == SESSION_EVENT:
                problems.append(f"{where}: an {SESSION_EVENT} event, which only the export makes")
                continue
            event_id = event["event_id"]
            if event_id in seen:
                first, first_where = seen[event_id]
                if first != event:
                    raise Stop(f"event_id {event_id} has different content at {first_where} and {where}")
                note(f"{where}: duplicate of {first_where}; kept once")
                continue
            seen[event_id] = (event, where)
            moment = parse_ts(event["ts"])
            if moment is None:
                problems.append(f"{where}: ts is not a readable time")
                continue
            hop = event["hop"]
            merged.append(((moment, hop is not None, hop if hop is not None else 0, index, number), event))
    if all(count is None for count in counts.values()):
        raise Stop("no trace file for this task (neither trace_live nor trace_rebuilt)")
    if problems:
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        cause = (f", {other_version} of them events of another schema version than {trace.SCHEMA_VERSION}"
                 if other_version else "")
        raise Stop(f"{len(problems)} problem(s) in the trace files{cause}; nothing exported")
    if not merged:
        raise Stop("the trace files hold no event")
    merged.sort(key=lambda item: item[0])
    return [event for _, event in merged], counts


def count_by_type(events):
    counts = {}
    for event in events:
        counts[event["event"]] = counts.get(event["event"], 0) + 1
    return dict(sorted(counts.items()))


# ---------------------------------------------------------------------------
# Orchestrator sessions
# ---------------------------------------------------------------------------

def find_sessions(session_ids, places):
    """{session id: (its transcript, the folder it was started in)}. places: see
    orchestrator_folders(). Of several copies it is the one that hop_close.read_sessions() reads."""
    started_in, found = dict(places), {}
    for session_id in session_ids:
        copies = trace_steps.copies_of(session_id, list(started_in))
        if not copies:
            raise Stop(f"orchestrator session {session_id}: no transcript file found")
        found[session_id] = (copies[0], started_in[copies[0].parent])
    return found


def task_mode(events):
    opened = [event for event in events if event["event"] == "task_opened"]
    if len(opened) != 1:
        raise Stop(f"the task has {len(opened)} task_opened events; with --orchestrator-session it needs "
                   "exactly one, which gives the mode")
    return opened[0]["mode"]


def session_events(args, sessions, folders, repo_root, header, validator):
    """One SESSION_EVENT per session of find_sessions(). header: the header fields that all share."""
    repo_root = Path(repo_root).resolve()
    events, settings = [], {}
    for session_id, (_, started_in) in sessions.items():
        if started_in not in settings:
            settings[started_in] = (hop_close.watched_folders(started_in, repo_root),
                                    hop_close.skill_shell_off(started_in))
        watched, skills_inert = settings[started_in]
        run = hop_close.read_sessions([session_id], folders, repo_root, watched, args.context_window,
                                      skills_inert=skills_inert)
        for text in run.notes:
            note(f"orchestrator session {session_id}: {text}")
        if parse_ts(run.latest_ts) is None:
            raise Stop(f"orchestrator session {session_id}: its transcript has no line with a readable time")
        event = trace.header(SESSION_EVENT, hop=None, source="transcript", fidelity="recorded", ts=run.latest_ts,
                             event_id=hop_close.event_id(args.task_id, session_id, SESSION_EVENT), **header)
        event["data"] = {**run.figures, "step_list": run.step_list}
        errors = trace.validation_errors(validator, event)
        if errors:
            for path, keyword, _ in errors:
                print(f"  orchestrator session {session_id}: {path}: failed '{keyword}'", file=sys.stderr)
            raise Stop(f"the event of orchestrator session {session_id} is invalid; nothing exported")
        events.append(event)
    return events


def insert_by_time(events, new):
    """events with new ones added by ts, but none before task_opened or after archived: the bundle's
    readers expect those two first and last. An orchestrator session can end outside of them."""
    names, moments = [event["event"] for event in events], [parse_ts(event["ts"]) for event in events]
    first = names.index("task_opened") + 1
    last = names.index("archived") if "archived" in names else len(events)
    added = {}
    for event in sorted(new, key=lambda event: parse_ts(event["ts"])):
        place = sum(1 for moment in moments if moment <= parse_ts(event["ts"]))
        added.setdefault(max(first, min(place, last)), []).append(event)
    merged = []
    for index in range(len(events) + 1):
        merged += [*added.get(index, []), *events[index:index + 1]]
    return merged


# ---------------------------------------------------------------------------
# Checks across the task
# ---------------------------------------------------------------------------

def hops_of(events):
    """{hop: {event name: event}}; raise Stop if a hop does not have each of HOP_EVENTS once."""
    hops = {}
    for event in events:
        if event["event"] in HOP_EVENTS:
            hops.setdefault(event["hop"], {}).setdefault(event["event"], []).append(event)
    hops = dict(sorted(hops.items(), key=lambda item: -1 if item[0] is None else item[0]))
    problems = []
    for hop, found in hops.items():
        counts = [f"{len(found.get(name, []))} {name}" for name in HOP_EVENTS if len(found.get(name, [])) != 1]
        if counts:
            problems.append(f"hop {'null' if hop is None else hop} has {', '.join(counts)}")
    if problems:
        raise Stop(f"a hop must have each of {', '.join(HOP_EVENTS)} exactly once, but {'; '.join(problems)}. "
                   "Run hop_close.py for it again; nothing exported")
    return {hop: {name: event for name, (event,) in found.items()} for hop, found in hops.items()}


class CheckedRun:
    """A hop or an orchestrator session: what the checks and the report need of its events."""

    def __init__(self, label, figures, step_list, checks):
        self.label = label
        self.figures = figures
        self.step_list = step_list
        self.checks = checks


def checked_runs(hops, sessions):
    """The CheckedRuns of hops_of() and session_events()."""
    runs = [CheckedRun(f"hop {hop}", found["hop_run"]["data"], found["hop_steps"]["data"],
                       found["hop_result"]["data"]["checks"]) for hop, found in hops.items()]
    return runs + [CheckedRun(f"orchestrator session {event['data']['session_ids'][0]}", event["data"],
                              event["data"]["step_list"], []) for event in sessions]


def stop_on_broken_rules(runs):
    broken = [(run, hop_close.broken_rules(run.figures, run.step_list, run.checks)) for run in runs]
    broken = [(run, rules) for run, rules in broken if rules]
    for run, rules in broken:
        for text in rules:
            print(f"  {run.label}: {text}", file=sys.stderr)
    if broken:
        raise Stop(f"events contradict each other in {', '.join(run.label for run, _ in broken)}; nothing exported")


def place_warnings(events, runs):
    """What the places in corrections name that the task does not have. The values are not shown."""
    points, steps = {}, {}
    for run in runs:
        for session_id in run.step_list["session_ids"]:
            points.setdefault(session_id, set())
            steps.setdefault(session_id, set())
        for session in (run.figures["context"] or {"sessions": []})["sessions"]:
            points[session["session_id"]].update(point["n"] for point in session["points"])
        for step in run.step_list["steps"]:
            steps[step["session_id"]].add(step["n"])
    found = []
    for event in events:
        if event["event"] != "correction":
            continue
        for field in PLACE_FIELDS:
            place = event["data"][field]
            if place is None:
                continue
            text = f"correction {event['event_id']}: {field} names a "
            if place["session_id"] not in points:
                found.append(text + "session that is neither of a hop nor given with --orchestrator-session")
                continue
            if place["reply"] is not None and place["reply"] not in points[place["session_id"]]:
                found.append(text + "reply that its session does not have")
            if place["step"] is not None and place["step"] not in steps[place["session_id"]]:
                found.append(text + "step that does not belong to its session")
    return found


def task_warnings(events, runs, sessions):
    """Every warning of the checks across the task."""
    found = [f"orchestrator session {event['data']['session_ids'][0]} is still open; its step list is not complete"
             for event in sessions if "session_open" in event["data"]["step_list"]["incomplete_reasons"]]
    for run in runs:
        difference = hop_close.call_difference(run.figures, run.step_list)
        if difference:
            found.append(f"{run.label}: {difference}")
    return found + place_warnings(events, runs)


def report_runs(runs):
    """Print whether each step list is complete, and each check that did not pass."""
    for run in runs:
        print(f"{run.label}: step list {hop_close.list_state(run.step_list)}")
        for check in run.checks:
            if check["result"] in ("fail", "unknown"):
                print(f"{run.label}: check {hop_close.check_state(check)}")


# ---------------------------------------------------------------------------
# Artifacts
# ---------------------------------------------------------------------------

def refs_of(event):
    return [value for key, value in event["data"].items() if key.endswith("_ref") and isinstance(value, dict)]


def resolve_ref(path_text, repo_root):
    """The file a ref's path names, or None if the path is redacted, absolute or leaves the repo."""
    if path_text == trace.REDACTED_PATH:
        return None
    relative = Path(path_text)
    if relative.is_absolute():
        return None
    root = Path(repo_root).resolve()
    resolved = (root / relative).resolve()
    return resolved if resolved.is_relative_to(root) else None


def build_artifacts(events, repo_root, cleaner):
    """(artifact map entries, {bundle name: bytes}) for every distinct (path, sha256) ref."""
    entries, files, done = [], {}, set()
    for event in events:
        for ref in refs_of(event):
            key = (ref["path"], ref["sha256"])
            if key in done:
                continue
            done.add(key)
            entry = {"path": ref["path"], "sha256": ref["sha256"], "status": "missing", "artifact": None}
            target = resolve_ref(ref["path"], repo_root)
            if target is not None and target.is_file():
                data = target.read_bytes()
                if sha256(data) != ref["sha256"]:
                    entry["status"] = "changed"
                else:
                    try:
                        text = data.decode("utf-8")
                    except UnicodeDecodeError:
                        entry["status"] = "not_text"
                    else:
                        cleaned = clean_trace.clean_text(text, cleaner).encode("utf-8")
                        name = f"artifacts/{sha256(cleaned)}"
                        files[name] = cleaned
                        entry["status"], entry["artifact"] = "exported", name
            entries.append(entry)
    return entries, files


# ---------------------------------------------------------------------------
# Cross-check
# ---------------------------------------------------------------------------

def read_transcript(path):
    """([(line number, JSON object)], count of lines that are not a JSON object)."""
    rows, bad = [], 0
    for number, line in enumerate(clean_trace.split_lines(path.read_text(encoding="utf-8")), start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            bad += 1
            continue
        if isinstance(value, dict):
            rows.append((number, value))
        else:
            bad += 1
    return rows, bad


def main_chain(line):
    return line.get("isSidechain") is not True


def assistant_texts(line):
    """The text blocks of a main-chain assistant line."""
    if line.get("type") != "assistant" or not main_chain(line) or not isinstance(line.get("message"), dict):
        return []
    content = line["message"].get("content")
    if isinstance(content, str):
        return [content]
    if not isinstance(content, list):
        return []
    return [b["text"] for b in content
            if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)]


def prompt_text(line):
    """The text of a main-chain prompt, whoever sent it ("" if it has none), or None if the
    line is not one."""
    if line.get("type") != "user" or not main_chain(line) or line.get("isMeta") is True:
        return None
    if line.get("isCompactSummary") is True:
        return None
    message = line.get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return None
    if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
        return None
    return "\n".join(b["text"] for b in content
                     if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str))


def from_owner(line, text):
    """Whether a prompt line with this text was sent by the owner, not by Claude Code."""
    origin = line.get("origin")
    kind = origin.get("kind") if isinstance(origin, dict) else None
    if kind is not None:
        return kind == OWNER_ORIGIN
    return not text.startswith((NOTIFICATION_TAG, HOOK_FEEDBACK))


def owner_prompt_text(line):
    """The text of a main-chain owner prompt ("" if it has none), or None if the line is not one."""
    text = prompt_text(line)
    return text if text is not None and from_owner(line, text) else None


def ends_with_question(text):
    return text.rstrip().rstrip("*_").rstrip().endswith("?")


def blocks(line, kind):
    """The content blocks of a main-chain line of type kind ("user" or "assistant")."""
    if line.get("type") != kind or not main_chain(line) or not isinstance(line.get("message"), dict):
        return []
    content = line["message"].get("content")
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def dialog_tool_ids(line):
    """The ids of a main-chain assistant line's tool_use blocks named DIALOG_TOOL."""
    return {b["id"] for b in blocks(line, "assistant")
            if b.get("type") == "tool_use" and b.get("name") == DIALOG_TOOL and isinstance(b.get("id"), str)}


def is_dialog_answer(line, dialog_ids):
    """Whether line is a main-chain user line with a tool_result for one of dialog_ids.
    Only the block type and tool_use_id are read, never the answer."""
    return any(b.get("type") == "tool_result" and isinstance(b.get("tool_use_id"), str)
               and b["tool_use_id"] in dialog_ids for b in blocks(line, "user"))


def owner_prompts(rows):
    """([{line, ts, after_question, correction_words}], latest line time) of the owner prompts
    and dialog answers; an answer always counts as following a question. No text is kept."""
    prompts, last_text, latest, dialog_ids = [], None, None, set()
    for number, line in rows:
        moment = parse_ts(line.get("timestamp"))
        if moment is not None and (latest is None or moment > latest):
            latest = moment
        dialog_ids |= dialog_tool_ids(line)
        texts = assistant_texts(line)
        if texts:
            last_text = texts[-1]
            continue
        if is_dialog_answer(line, dialog_ids):
            prompts.append({"line": number, "ts": moment, "after_question": True, "correction_words": False})
            last_text = None
            continue
        text = owner_prompt_text(line)
        if text is None:
            continue
        prompts.append({
            "line": number,
            "ts": moment,
            "after_question": last_text is not None and ends_with_question(last_text),
            "correction_words": CORRECTION_WORDS.search(text) is not None,
        })
        last_text = None
    return prompts, latest


def live_events(repo_root):
    """([event] of every JSON object in any trace_live file, count of lines that are not JSON)."""
    events, bad = [], 0
    for path in sorted((Path(repo_root) / "output" / "intermediate_outputs").glob("*/trace_live_*.jsonl")):
        for line in clean_trace.split_lines(path.read_text(encoding="utf-8")):
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                bad += 1
                continue
            if isinstance(event, dict):
                events.append(event)
    return events, bad


def live_decisions(repo_root):
    """([(ts, event, decision)] of every gate and correction in any trace_live file, lines skipped)."""
    events, skipped = live_events(repo_root)
    found = []
    for event in events:
        if event.get("event") not in ("gate", "correction"):
            continue
        moment = parse_ts(event.get("ts"))
        if moment is None:
            skipped += 1
            continue
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        found.append((moment, event["event"], data.get("decision")))
    return found, skipped


def satisfies(check, event, decision):
    if check == "gate":
        return event == "gate"
    return event == "correction" or (event == "gate" and decision in REVISING_DECISIONS)


def session_flags(session_id, prompts, latest, decisions):
    """[{id, check, ts}] for each owner prompt whose check finds no event in its window. The last
    prompt's window ends at latest, or is open if latest is None."""
    flags = []
    for index, prompt in enumerate(prompts):
        if prompt["after_question"]:
            check = "gate"
        elif prompt["correction_words"]:
            check = "correction"
        else:
            continue
        start = prompt["ts"]
        following = prompts[index + 1]["ts"] if index + 1 < len(prompts) else None
        end = following or latest
        matched = start is not None and any(
            satisfies(check, event, decision)
            and start.replace(microsecond=0) <= moment
            and (end is None or moment <= end)
            for moment, event, decision in decisions
        )
        if not matched:
            flags.append({"id": f"{session_id}:{prompt['line']}", "check": check, "ts": iso(start)})
    return flags


def read_dismissals(path):
    """{flag id: reason or None} from a dismissals file; blank and '#' lines are ignored."""
    if not path.is_file():
        return {}
    dismissed = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        flag_id, _, reason = line.partition("\t")
        dismissed[flag_id.strip()] = reason.strip() or None
    return dismissed


def orchestrator_folders(args, repo_root):
    """[(a folder with transcripts, the folder their sessions were started in)]"""
    dirs = [Path(directory).resolve()
            for directory in args.orchestrator_dirs or [Path(repo_root) / "workers" / "orchestrator"]]
    if args.transcripts_dir:
        return [(Path(args.transcripts_dir), dirs[0])]
    places = {folder: directory for directory in dirs
              for folder in hop_close.project_folders(args.projects_root, directory)}
    if not places:
        note("no transcript folder for the orchestrator directory under --projects-root")
    return list(places.items())


def cross_check(sessions, repo_root, dismissals_path):
    """The manifest's cross_check value. sessions: see find_sessions()."""
    if not sessions:
        return {"ran": False, "sessions": [], "open_flags": [], "dismissed_flags": [],
                "unmatched_dismissals": 0}
    decisions, skipped = live_decisions(repo_root)
    if skipped:
        note(f"{skipped} trace_live line(s) not readable as an event with a time; not used by the cross-check")
    flags = []
    for session_id, (path, _) in sessions.items():
        rows, bad = read_transcript(path)
        if bad:
            note(f"session {session_id}: {bad} line(s) not a JSON object, skipped")
        prompts, latest = owner_prompts(rows)
        flags += session_flags(session_id, prompts, latest, decisions)
    dismissals = read_dismissals(dismissals_path)
    open_flags = [f for f in flags if f["id"] not in dismissals]
    dismissed = [dict(f, reason=dismissals[f["id"]]) for f in flags if f["id"] in dismissals]
    flag_ids = {f["id"] for f in flags}
    unmatched = sum(1 for flag_id in dismissals if flag_id not in flag_ids)
    if unmatched:
        note(f"{unmatched} dismissal(s) match no flag of this cross-check")
    return {"ran": True, "sessions": list(sessions), "open_flags": open_flags,
            "dismissed_flags": dismissed, "unmatched_dismissals": unmatched}


# ---------------------------------------------------------------------------
# Bundle
# ---------------------------------------------------------------------------

def clean_events(events, cleaner, validator):
    """The events as clean_trace.py --kind event cleans them; raise Stop if one turns invalid."""
    lines = [json.dumps(event) for event in events]
    cleaned = [value for _, value in clean_trace.clean_lines(lines, "event", cleaner)]
    problems = []
    for number, event in enumerate(cleaned, start=1):
        problems += [f"events.jsonl line {number}: {p}: failed '{keyword}'"
                     for p, keyword, _ in trace.validation_errors(validator, event)]
    if problems:
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        raise Stop("an event is invalid after cleaning (a denylisted name may match a fixed value)")
    return cleaned


def leftovers(files, cleaner, literals):
    """[(bundle file, line number)] of lines still holding a denylisted name, a path form the
    cleaner redacts or one of literals (any case). The redaction placeholders are ignored."""
    folded = [literal.casefold() for literal in literals if len(literal) > 1]
    hits = []
    for name in sorted(files):
        text = files[name].decode("utf-8")
        for number, line in enumerate(text.split("\n"), start=1):
            probe = line
            for placeholder in PLACEHOLDERS:
                probe = probe.replace(placeholder, PLACEHOLDER_PROBE)
            if (cleaner.has_name(probe) or LEFTOVER_PATH.search(probe) is not None
                    or cleaner.has_other_path(probe) or any(literal in line.casefold() for literal in folded)):
                hits.append((name, number))
    return hits


def escape_line_breaks(data):
    """JSON bytes with each raw character of RAW_LINE_BREAKS written as its \\u escape."""
    text = data.decode("utf-8")
    for raw, escaped in RAW_LINE_BREAKS.items():
        text = text.replace(raw, escaped)
    return text.encode("utf-8")


def exchange_folder(option):
    """The exchange folder, from the option or else the environment. Raises Stop if neither names
    an existing folder."""
    text = option or os.environ.get(EXCHANGE_VARIABLE)
    if not text:
        raise Stop(f"no exchange folder: pass --exchange <dir> or set {EXCHANGE_VARIABLE}")
    folder = Path(text)
    if not folder.is_dir():
        raise Stop("the exchange folder is not an existing folder; setup_clone.py --exchange makes it")
    return folder


def delivery_numbers(exchange, task_id):
    """The numbers of the task's entries in the exchange, of whatever kind they are."""
    try:
        names = [entry.name for entry in (exchange / "traces" / task_id).iterdir()]
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise Stop(f"traces/{task_id} of the exchange cannot be read ({type(exc).__name__})") from None
    return [int(name) for name in names if DELIVERY_NUMBER.fullmatch(name)]


def deliver(exchange, task_id, number, files, stamp):
    """Write files as traces/<task_id>/<number> of the exchange, complete at once. Raises OSError."""
    task_dir = exchange / "traces" / task_id
    # Without parents, so that an exchange folder that is gone is not made again.
    (exchange / "traces").mkdir(exist_ok=True)
    task_dir.mkdir(exist_ok=True)
    partial = task_dir / f".partial-{stamp}"
    partial.mkdir()
    (partial / "artifacts").mkdir()
    for name, data in files.items():
        (partial / name).write_bytes(data)
    target = task_dir / str(number)
    # A rename of a folder replaces an empty folder without an error.
    if target.exists():
        raise FileExistsError(f"{number} was taken")
    partial.rename(target)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(
        prog="export_trace.py",
        description="Merge and clean one task's trace events and artifacts and deliver them to the "
                    "exchange folder, or list candidate orchestrator transcripts.",
    )
    parser.add_argument("--topic", help="folder under output/intermediate_outputs/")
    parser.add_argument("--task-id", help="<YYYY-MM-DD>-<short-slug>")
    parser.add_argument("--orchestrator-session", action="append", default=[], dest="sessions",
                        help="an orchestrator session the owner confirmed; repeat")
    parser.add_argument("--context-window", type=int,
                        help="size in tokens of the model's context window in the orchestrator sessions")
    parser.add_argument("--denylist", help="names to redact; default logs/trace_denylist.txt")
    parser.add_argument("--exchange", metavar="DIR",
                        help=f"the existing folder shared with harness-evals; default: {EXCHANGE_VARIABLE}")
    parser.add_argument("--replace", action="store_true",
                        help="deliver under the next number if the task has a delivery; earlier ones stay")
    parser.add_argument("--dry-run", action="store_true",
                        help="do everything except writing the delivery, and print its size")
    parser.add_argument("--list-candidates", action="store_true",
                        help="list orchestrator transcripts changed between --since and --until; write nothing")
    parser.add_argument("--since", help="list-candidates: start time, ISO 8601 (no offset = local time)")
    parser.add_argument("--until", help="list-candidates: end time, ISO 8601 (no offset = local time)")
    parser.add_argument("--projects-root", default=str(Path.home() / ".claude" / "projects"),
                        help="Claude Code projects folder; default ~/.claude/projects")
    parser.add_argument("--orchestrator-dir", action="append", default=[], dest="orchestrator_dirs",
                        help="the orchestrator's working directory; repeat; default <repo>/workers/orchestrator")
    parser.add_argument("--transcripts-dir", help="read <session-id>.jsonl from here instead")
    parser.add_argument("--repo-root", default=str(trace.REPO_ROOT), help="repo root; default: the repo holding this script")
    return parser


def run_list_candidates(args, parser, repo_root):
    if not args.since or not args.until:
        parser.error("--list-candidates needs --since and --until")
    since = hop_close.parse_time(args.since, "--since", parser)
    until = hop_close.parse_time(args.until, "--until", parser)
    if since > until:
        parser.error("--since is after --until")
    folders = [folder for folder, _ in orchestrator_folders(args, repo_root)]
    print("session_id\tmodified_utc\tsize_bytes\tmain_user_lines")
    for session_id, modified, size, users in hop_close.list_candidates(folders, since, until):
        print(f"{session_id}\t{modified}\t{size}\t{users}")
    note("confirm the orchestrator sessions with the owner, then pass each with --orchestrator-session")
    sys.exit(0)


def check_args(args, parser):
    if args.topic is None or args.task_id is None:
        parser.error("--topic and --task-id are required")
    for session_id in args.sessions:
        if not re.fullmatch(hop_close.SESSION_ID, session_id):
            parser.error("--orchestrator-session must be letters, digits and hyphens only")
    if args.context_window is not None and args.context_window <= 0:
        parser.error("--context-window must be a positive integer")
    if args.transcripts_dir and len(args.orchestrator_dirs) > 1:
        parser.error("--transcripts-dir takes one --orchestrator-dir, the folder its sessions were started in")


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    repo_root = Path(args.repo_root)
    if args.list_candidates:
        run_list_candidates(args, parser, repo_root)
    check_args(args, parser)

    try:
        trace.check_ids(args.task_id, args.topic)
        exchange = exchange_folder(args.exchange)
        numbers = delivery_numbers(exchange, args.task_id)
        if numbers and not args.replace and not args.dry_run:
            raise Stop(f"a delivery for {args.task_id} already exists; pass --replace to add the next number")
        number = max(numbers, default=0) + 1
        place = f"traces/{args.task_id}/{number}"
        denylist = Path(args.denylist) if args.denylist else repo_root / DENYLIST_PATH
        if not denylist.is_file():
            raise Stop("denylist not found (default logs/trace_denylist.txt); an empty file is allowed")
        names = clean_trace.load_denylist(denylist)
        validator = trace.load_validator(repo_root)

        topic_dir = trace.trace_dir(repo_root, args.topic)
        sources = [(label, topic_dir / pattern.format(args.task_id)) for label, pattern in SOURCES]
        events, counts = merge(sources, args.task_id, validator)
        hops = hops_of(events)
        commit, dirty = trace.git_state(repo_root)

        sessions, new = {}, []
        if args.sessions:
            places = orchestrator_folders(args, repo_root)
            sessions = find_sessions(dict.fromkeys(args.sessions), places)
            header = {"task_id": args.task_id, "mode": task_mode(events), "commit": commit, "dirty": dirty}
            new = session_events(args, sessions, [folder for folder, _ in places], repo_root, header, validator)
            events = insert_by_time(events, new)
        runs = checked_runs(hops, new)
        stop_on_broken_rules(runs)
        warnings = task_warnings(events, runs, new)
        for text in warnings:
            warn(text)

        cleaner = clean_trace.Cleaner(repo_root, names)
        artifacts, files = build_artifacts(events, repo_root, cleaner)
        checked = cross_check(sessions, repo_root, topic_dir / f"trace_dismissed_{args.task_id}.txt")
        exported_at = trace.utc_now()

        cleaned = clean_events(events, cleaner, validator)
        manifest = cleaner.value({
            "bundle_format": BUNDLE_FORMAT,
            "schema_version": trace.SCHEMA_VERSION,
            "task_id": args.task_id,
            "topic": args.topic,
            "exported_at": exported_at,
            "harness_commit": commit,
            "harness_dirty": dirty,
            "sources": counts,
            "event_count": len(events),
            "events_by_type": count_by_type(events),
            "artifacts": artifacts,
            "denylist": {"used": bool(names), "entries": len(names)},
            "cross_check": checked,
            "warnings": warnings,
        })
        files["events.jsonl"] = "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in cleaned).encode("utf-8")
        files["manifest.json"] = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")

        literals = [str(Path.home()), *clean_trace.absolute_forms(repo_root)]
        # A path that the cleaner left may have lost the user name in it, and must still be found.
        literals += [cleaner.redact_names(literal) for literal in literals]
        hits = leftovers(files, cleaner, literals)
        if hits:
            for name, number in hits:
                print(f"  leftover: {name} line {number}", file=sys.stderr)
            raise Stop(f"{len(hits)} line(s) still hold a denylisted name or an absolute path; nothing exported")

        # After the leftover check: a name or path right after an escape would follow its last
        # digit, a word character, and the check would not see it.
        for name in ("events.jsonl", "manifest.json"):
            files[name] = escape_line_breaks(files[name])

        if not args.dry_run:
            stamp = re.sub(r"[^0-9TZ]", "", exported_at)
            try:
                deliver(exchange, args.task_id, number, files, stamp)
            except OSError as exc:
                raise Stop(f"{place} was not delivered ({type(exc).__name__}); a hidden partial folder "
                           f"may be left in traces/{args.task_id}") from None
    except Stop as exc:
        print(f"export_trace.py: error: {exc}", file=sys.stderr)
        sys.exit(2)

    statuses = {}
    for entry in artifacts:
        statuses[entry["status"]] = statuses.get(entry["status"], 0) + 1
    if args.dry_run:
        print(f"dry run: {len(events)} event(s) for {place}; nothing written")
        print(f"events.jsonl: {len(files['events.jsonl'])} bytes")
        if numbers:
            note("a delivery for this task exists; a real export needs --replace")
    else:
        print(f"exported {len(events)} event(s) to {place}")
    report_runs(runs)
    print("artifacts: " + (", ".join(f"{n} {s}" for s, n in sorted(statuses.items())) or "none"))
    if not checked["ran"]:
        print("cross-check: not run (no --orchestrator-session)")
    else:
        print(f"cross-check: {len(checked['open_flags'])} open flag(s), "
              f"{len(checked['dismissed_flags'])} dismissed")
        for flag in checked["open_flags"]:
            print(f"flag\t{flag['id']}\t{flag['check']}\t{flag['ts']}")
    sys.exit(0)


if __name__ == "__main__":
    main()
