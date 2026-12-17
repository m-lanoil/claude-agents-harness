#!/usr/bin/env python3
"""Export one task's trace as a self-contained, cleaned bundle.

Export (writes output/final_outputs/<topic>/export/<task_id>/):
  uv run --with jsonschema python3 scripts/export_trace.py --topic <topic> --task-id <id>
      [--orchestrator-session <id> ...] [--denylist <file>] [--replace]
      [--projects-root <dir>] [--orchestrator-dir <dir> ...] [--transcripts-dir <dir>]
List candidate orchestrator transcripts (prints metadata only, writes nothing):
  python3 scripts/export_trace.py --list-candidates --since <time> --until <time>
      [--projects-root <dir>] [--orchestrator-dir <dir> ...] [--transcripts-dir <dir>]
Exit codes: 0 exported, 2 bad invocation, invalid or conflicting events, missing denylist,
or a cleaning leftover (nothing written).

Events: output/intermediate_outputs/<topic>/trace_live_<task_id>.jsonl and
trace_rebuilt_<task_id>.jsonl are merged (a missing file is skipped; both missing stops).
Every event is validated against the schema and must carry the task id. An event of another schema
version than trace_event.py writes stops the export, and the error names that cause. Events with the
same event_id are kept once; the same event_id with different content stops the export.
Events are sorted by ts, then hop (task-level events first), then file (live first) and
line. Each event is cleaned as clean_trace.py --kind event does, and validated again.

Artifacts: for every *_ref of an event, the file at that repo-relative path is read. If its
sha256 is still the ref's, a cleaned copy (clean_trace.py --kind text) is written to
artifacts/<sha256 of the cleaned copy>. Otherwise no artifact is written and the manifest
lists the ref as "missing" (no such file, or a path that is redacted or outside the repo),
"changed" (the file's sha256 differs) or "not_text" (not UTF-8). The export goes ahead.

Cleaning: the denylist is logs/trace_denylist.txt unless --denylist; a missing file stops
the export, an empty one is allowed. After cleaning, every bundle file is checked line by
line for a denylisted name, any path form the cleaner redacts, the repo root or the home
directory. Any hit stops the export and is reported by file and line number only.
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

An existing bundle stops the export unless --replace, which moves it aside to
<task_id>.replaced-<time> next to it. Nothing is deleted.
"""
import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import clean_trace
import hop_close
import trace_event as trace
from trace_event import Stop

BUNDLE_FORMAT = 1
DENYLIST_PATH = Path("logs") / "trace_denylist.txt"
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


def warn_repeated_hop_events(events):
    """Warn when one hop has two events of a type in HOP_EVENTS (different event_ids)."""
    seen = {}
    for event in events:
        if event["event"] in HOP_EVENTS:
            key = (event["event"], event["hop"])
            seen[key] = seen.get(key, 0) + 1
    for (name, hop), count in sorted(seen.items(), key=lambda item: (str(item[0][1]), item[0][0])):
        if count > 1:
            warn(f"hop {hop} has {count} {name} events with different event_ids")


def count_by_type(events):
    counts = {}
    for event in events:
        counts[event["event"]] = counts.get(event["event"], 0) + 1
    return dict(sorted(counts.items()))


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
    return not text.startswith(NOTIFICATION_TAG)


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
    if args.transcripts_dir:
        return [Path(args.transcripts_dir)]
    dirs = args.orchestrator_dirs or [str(Path(repo_root) / "workers" / "orchestrator")]
    folders = []
    for directory in dirs:
        folders += hop_close.project_folders(args.projects_root, Path(directory).resolve())
    if not folders:
        note("no transcript folder for the orchestrator directory under --projects-root")
    return folders


def cross_check(args, repo_root, folders, dismissals_path):
    """The manifest's cross_check value. Raises Stop if a confirmed session has no transcript."""
    if not args.sessions:
        return {"ran": False, "sessions": [], "open_flags": [], "dismissed_flags": [],
                "unmatched_dismissals": 0}
    decisions, skipped = live_decisions(repo_root)
    if skipped:
        note(f"{skipped} trace_live line(s) not readable as an event with a time; not used by the cross-check")
    flags = []
    for session_id in args.sessions:
        path = next((f / f"{session_id}.jsonl" for f in folders if (f / f"{session_id}.jsonl").is_file()), None)
        if path is None:
            raise Stop(f"orchestrator session {session_id}: no transcript file found")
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
    return {"ran": True, "sessions": list(args.sessions), "open_flags": open_flags,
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


def write_bundle(export_root, task_id, files, stamp):
    """Write files into export_root/<task_id>, moving an existing bundle aside first.
    Returns (bundle dir, moved-aside dir or None)."""
    target = export_root / task_id
    export_root.mkdir(parents=True, exist_ok=True)
    partial = export_root / f".{task_id}.partial-{stamp}"
    try:
        partial.mkdir()
    except FileExistsError:
        raise Stop(f"{partial.name} already exists under the export folder; try again") from None
    (partial / "artifacts").mkdir()
    for name, data in files.items():
        (partial / name).write_bytes(data)
    moved = None
    if target.exists():
        moved = export_root / f"{task_id}.replaced-{stamp}"
        target.rename(moved)
    partial.rename(target)
    return target, moved


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(
        prog="export_trace.py",
        description="Merge, clean and export one task's trace events and artifacts, or list "
                    "candidate orchestrator transcripts.",
    )
    parser.add_argument("--topic", help="folder under output/intermediate_outputs/")
    parser.add_argument("--task-id", help="<YYYY-MM-DD>-<short-slug>")
    parser.add_argument("--orchestrator-session", action="append", default=[], dest="sessions",
                        help="an orchestrator session the owner confirmed; repeat")
    parser.add_argument("--denylist", help="names to redact; default logs/trace_denylist.txt")
    parser.add_argument("--replace", action="store_true",
                        help="move an existing bundle aside instead of stopping")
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
    folders = orchestrator_folders(args, repo_root)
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


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    repo_root = Path(args.repo_root)
    if args.list_candidates:
        run_list_candidates(args, parser, repo_root)
    check_args(args, parser)

    try:
        trace.check_ids(args.task_id, args.topic)
        export_root = repo_root / "output" / "final_outputs" / args.topic / "export"
        if (export_root / args.task_id).exists() and not args.replace:
            raise Stop(f"a bundle for {args.task_id} already exists; pass --replace to move it aside")
        denylist = Path(args.denylist) if args.denylist else repo_root / DENYLIST_PATH
        if not denylist.is_file():
            raise Stop("denylist not found (default logs/trace_denylist.txt); an empty file is allowed")
        names = clean_trace.load_denylist(denylist)
        validator = trace.load_validator(repo_root)

        topic_dir = trace.trace_dir(repo_root, args.topic)
        sources = [(label, topic_dir / pattern.format(args.task_id)) for label, pattern in SOURCES]
        events, counts = merge(sources, args.task_id, validator)
        warn_repeated_hop_events(events)

        cleaner = clean_trace.Cleaner(repo_root, names)
        artifacts, files = build_artifacts(events, repo_root, cleaner)
        folders = orchestrator_folders(args, repo_root) if args.sessions else []
        checked = cross_check(args, repo_root, folders,
                              topic_dir / f"trace_dismissed_{args.task_id}.txt")
        commit, dirty = trace.git_state(repo_root)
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
        })
        files["events.jsonl"] = "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in cleaned).encode("utf-8")
        files["manifest.json"] = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")

        literals = [str(Path.home()), *clean_trace.absolute_forms(repo_root)]
        hits = leftovers(files, cleaner, literals)
        if hits:
            for name, number in hits:
                print(f"  leftover: {name} line {number}", file=sys.stderr)
            raise Stop(f"{len(hits)} line(s) still hold a denylisted name or an absolute path; nothing exported")

        # After the leftover check: a name or path right after an escape would follow its last
        # digit, a word character, and the check would not see it.
        for name in ("events.jsonl", "manifest.json"):
            files[name] = escape_line_breaks(files[name])

        stamp = re.sub(r"[^0-9TZ]", "", exported_at)
        target, moved = write_bundle(export_root, args.task_id, files, stamp)
    except Stop as exc:
        print(f"export_trace.py: error: {exc}", file=sys.stderr)
        sys.exit(2)

    statuses = {}
    for entry in artifacts:
        statuses[entry["status"]] = statuses.get(entry["status"], 0) + 1
    if moved is not None:
        print(f"moved the previous bundle to {trace.repo_relative(moved, repo_root)}")
    print(f"exported {len(events)} event(s) to {trace.repo_relative(target, repo_root)}")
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
