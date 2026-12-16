#!/usr/bin/env python3
"""Summarise Claude Code session transcripts into one hop_run trace event.

Usage: python3 summarize_transcripts.py --transcripts-dir <dir> --session-id <id> [--session-id <id> ...]
           --task-id <id> --hop <n> --mode manual|coordinator
           --harness-commit <sha> --harness-dirty true|false
           [--context-window <tokens>] [--ts <ISO 8601 UTC>]
Prints one JSONL line, a schema_version 0.1 hop_run event, to stdout. Notes go to stderr.
Exit codes: 0 event written, 2 bad invocation.

Each session is read from <dir>/<session-id>.jsonl. A session with no file is listed in
missing_session_ids and makes the event fidelity "reconstructed"; it is not an error.
Counts come from the sessions that were read; with none read they are null.

Counting rules (the transcript format is undocumented; these follow the lines seen):
- turns: "user" lines with isSidechain not true (prompts and tool results). This matched
  the SDK's num_turns on the sessions inspected; the SDK does not document its unit.
  subagent_turns: "user" lines with isSidechain true, the same unit; they do not add to turns.
- assistant_messages: distinct message.id values on main-chain "assistant" lines. One API
  message can span several assistant lines.
- tokens: per model, from the modelUsage of the last cost-state line of each file, summed
  across files; null unless every file read has one. Within a file cost-state is
  cumulative (a resumed session appends to the same file), so it is never summed. A
  resume or fork that writes a new file would carry earlier usage in two files; that
  case is not detected.
- tool_calls: distinct tool_use block ids; mcp_calls: those whose tool name starts "mcp__".
- distinct_urls_fetched: distinct "url" values in tool_use inputs. The inputs themselves
  are never written out.
- sandbox_violations: total length of sandboxViolations lists. permission_denials: lines
  whose permissionDecision.decision is anything other than "accept".
- cost_usd and duration_s: from the same last cost-state line of each file (totalCostUSD,
  totalDuration in ms), summed across files; null unless every file read has one.
- peak_context_pct: largest input + cache-read + cache-creation tokens of one main-chain
  assistant message (usage from its first line), as a percentage of --context-window;
  null without it (transcripts carry no context window size).
- stop_reasons: count of distinct main-chain messages per message.stop_reason.
- compacted: always null in this event. compactions() below reads the markers, for other scripts.
- ts: --ts if given, else the latest line timestamp read.
- event_id: a UUID derived from task id, hop and session ids, so a rerun gives the same id.
Model names, versions, effort and stop reasons that do not look like short identifiers
are written as "<unrecognised>".
"""
import argparse
import json
import re
import sys
import uuid
from pathlib import Path

SCHEMA_VERSION = "0.1"
SESSION_ID = re.compile(r"[A-Za-z0-9-]{1,64}")
UTC_TS = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,9})?(Z|\+00:00)")
IDENTIFIER = re.compile(r"[\w.:\[\]-]{1,80}")
UNRECOGNISED = "<unrecognised>"
TOKEN_KEYS = {
    "input": "inputTokens",
    "output": "outputTokens",
    "cache_read": "cacheReadInputTokens",
    "cache_creation": "cacheCreationInputTokens",
}
CONTEXT_KEYS = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
# The model name of assistant lines that Claude Code writes itself, such as an API error.
SYNTHETIC_MODEL = "<synthetic>"
COMPACTION_SUBTYPE = "compact_boundary"
LINE_END = re.compile(r"\r\n|\r|\n")


def is_count(value):
    return isinstance(value, int) and not isinstance(value, bool)


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def identifier(value):
    return value if IDENTIFIER.fullmatch(value) else UNRECOGNISED


def split_lines(text):
    """The lines of text, split at \\n, \\r\\n or \\r only; a final line end adds no line.
    str.splitlines also splits at U+2028 and other characters that may sit raw inside a
    JSON string."""
    lines = LINE_END.split(text)
    if lines[-1] == "":
        lines.pop()
    return lines


def read_jsonl(path):
    """Return (list of JSON objects, count of lines that were not a JSON object)."""
    rows, bad = [], 0
    for line in split_lines(path.read_text(encoding="utf-8")):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            bad += 1
            continue
        if isinstance(value, dict):
            rows.append(value)
        else:
            bad += 1
    return rows, bad


class Tally:
    """Counts gathered across every transcript line read."""

    def __init__(self):
        self.versions = set()
        self.models = set()
        self.efforts = set()
        self.main_user_lines = 0
        self.side_user_lines = 0
        self.main_messages = set()
        self.usage_seen = set()
        self.stop_reasons = {}
        self.peak = None
        self.tool_ids = set()
        self.mcp_ids = set()
        self.urls = set()
        self.sandbox_violations = 0
        self.permission_denials = 0
        self.costs = []
        self.durations = []
        self.token_maps = []
        self.files_without_cost_state = 0
        self.latest_ts = None
        self._anonymous = 0

    def _fallback_id(self, prefix, line):
        line_uuid = line.get("uuid")
        if isinstance(line_uuid, str):
            return f"{prefix}:{line_uuid}"
        self._anonymous += 1
        return f"{prefix}:#{self._anonymous}"

    def add_file(self, rows):
        cost_state = None
        for line in rows:
            self.add_line(line)
            if line.get("type") == "cost-state":
                cost_state = line
        if cost_state is None:
            self.files_without_cost_state += 1
            return
        cost = cost_state.get("totalCostUSD")
        duration = cost_state.get("totalDuration")
        self.costs.append(cost if is_number(cost) else None)
        self.durations.append(duration / 1000 if is_number(duration) else None)
        self.token_maps.append(model_tokens(cost_state.get("modelUsage")))

    def add_line(self, line):
        version = line.get("version")
        if isinstance(version, str):
            self.versions.add(identifier(version))
        ts = line.get("timestamp")
        if isinstance(ts, str) and UTC_TS.fullmatch(ts) and (self.latest_ts is None or ts > self.latest_ts):
            self.latest_ts = ts
        kind = line.get("type")
        if kind == "assistant" and isinstance(line.get("message"), dict):
            self._add_assistant(line, line["message"])
        elif kind == "user":
            if line.get("isSidechain") is True:
                self.side_user_lines += 1
            else:
                self.main_user_lines += 1
            violations = line.get("sandboxViolations")
            if isinstance(violations, list):
                self.sandbox_violations += len(violations)
            decision = line.get("permissionDecision")
            if isinstance(decision, dict) and isinstance(decision.get("decision"), str):
                if decision["decision"] != "accept":
                    self.permission_denials += 1

    def _add_assistant(self, line, message):
        message_id = message.get("id")
        if not isinstance(message_id, str):
            message_id = self._fallback_id("line", line)
        sidechain = line.get("isSidechain") is True
        if not sidechain:
            self.main_messages.add(message_id)

        model = message.get("model")
        if isinstance(model, str):
            self.models.add(identifier(model))
        effort = line.get("effort")
        if isinstance(effort, str):
            self.efforts.add(identifier(effort))

        usage = message.get("usage")
        if not sidechain and isinstance(usage, dict) and message_id not in self.usage_seen:
            self.usage_seen.add(message_id)
            if is_count(usage.get("input_tokens")):
                context = sum(usage[k] for k in CONTEXT_KEYS if is_count(usage.get(k)))
                if self.peak is None or context > self.peak:
                    self.peak = context
        stop = message.get("stop_reason")
        if not sidechain and isinstance(stop, str):
            self.stop_reasons[message_id] = identifier(stop)

        content = message.get("content")
        if not isinstance(content, list):
            return
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            tool_id = block.get("id")
            if not isinstance(tool_id, str):
                tool_id = self._fallback_id("tool", line)
            self.tool_ids.add(tool_id)
            name = block.get("name")
            if isinstance(name, str) and name.startswith("mcp__"):
                self.mcp_ids.add(tool_id)
            tool_input = block.get("input")
            if isinstance(tool_input, dict):
                url = tool_input.get("url")
                if isinstance(url, str) and url:
                    self.urls.add(url)

    def tokens(self):
        if self.files_without_cost_state or not self.token_maps or any(m is None for m in self.token_maps):
            return None
        totals = {}
        for token_map in self.token_maps:
            for model, counts in token_map.items():
                total = totals.setdefault(model, {name: None for name in TOKEN_KEYS})
                for name, value in counts.items():
                    if value is not None:
                        total[name] = (total[name] or 0) + value
        return dict(sorted(totals.items()))

    def stop_reason_counts(self):
        counts = {}
        for reason in self.stop_reasons.values():
            counts[reason] = counts.get(reason, 0) + 1
        return dict(sorted(counts.items()))

    def total(self, values):
        if self.files_without_cost_state or not values or any(v is None for v in values):
            return None
        return sum(values)


def model_tokens(model_usage):
    """Return {model: {input, output, cache_read, cache_creation}} from a modelUsage object, or None."""
    if not isinstance(model_usage, dict):
        return None
    result = {}
    for model, usage in model_usage.items():
        if not isinstance(usage, dict):
            continue
        counts = result.setdefault(identifier(model), {name: None for name in TOKEN_KEYS})
        for name, key in TOKEN_KEYS.items():
            value = usage.get(key)
            if is_count(value):
                counts[name] = (counts[name] or 0) + value
    return result


def main_replies(rows):
    """[{n, model, context_tokens, output_tokens, ts, message_id, index}] of a session's main-chain
    model replies, in order, n from 1.

    Lines with the same message.id are one reply; a line without one is a reply of its own.
    Assistant lines that Claude Code wrote itself are no model replies and are left out.
    The values are those of the reply's first line, and index is that line's position in rows.
    context_tokens is input + cache read + cache creation. A value that is missing or malformed
    is null."""
    replies, seen = [], set()
    for index, line in enumerate(rows):
        message = line.get("message")
        if line.get("type") != "assistant" or line.get("isSidechain") is True or not isinstance(message, dict):
            continue
        model, message_id = message.get("model"), message.get("id")
        if model == SYNTHETIC_MODEL or (isinstance(message_id, str) and message_id in seen):
            continue
        if isinstance(message_id, str):
            seen.add(message_id)
        usage = message.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        known, output, ts = is_count(usage.get("input_tokens")), usage.get("output_tokens"), line.get("timestamp")
        replies.append({
            "n": len(replies) + 1,
            "model": identifier(model) if isinstance(model, str) else None,
            "context_tokens": sum(usage[k] for k in CONTEXT_KEYS if is_count(usage.get(k))) if known else None,
            "output_tokens": output if is_count(output) and output >= 0 else None,
            "ts": ts if isinstance(ts, str) and UTC_TS.fullmatch(ts) else None,
            "message_id": message_id if isinstance(message_id, str) else None,
            "index": index,
        })
    return replies


def compactions(rows):
    """The compactions of a session's main chain, in order, from its transcript rows.

    Each is {after_reply, ts, trigger, tokens_before, tokens_after, model}: the fields of a
    compaction in trace contract v0.2, plus the model of the last reply before it, which the
    contract does not have. after_reply is that reply's n in main_replies(). The token figures
    are the marker's own. A value that is missing or malformed is null. No text is read."""
    found = []
    for index, line in enumerate(rows):
        if (line.get("type") != "system" or line.get("subtype") != COMPACTION_SUBTYPE
                or line.get("isSidechain") is True):
            continue
        details = line.get("compactMetadata")
        details = details if isinstance(details, dict) else {}
        before = main_replies(rows[:index])
        last = before[-1] if before else {"n": None, "model": None}
        ts, trigger = line.get("timestamp"), details.get("trigger")
        tokens = [value if is_count(value) and value >= 0 else None
                  for value in (details.get("preTokens"), details.get("postTokens"))]
        found.append({
            "after_reply": last["n"],
            "ts": ts if isinstance(ts, str) and UTC_TS.fullmatch(ts) else None,
            "trigger": identifier(trigger) if isinstance(trigger, str) else None,
            "tokens_before": tokens[0],
            "tokens_after": tokens[1],
            "model": last["model"],
        })
    return found


def empty_data(session_ids, missing):
    return {
        "session_ids": session_ids,
        "missing_session_ids": missing,
        "cc_versions": [],
        "models": [],
        "effort": None,
        "turns": None,
        "assistant_messages": None,
        "tool_calls": None,
        "mcp_calls": None,
        "distinct_urls_fetched": None,
        "tokens": None,
        "cost_usd": None,
        "duration_s": None,
        "sandbox_violations": None,
        "permission_denials": None,
        "subagent_turns": None,
        "compacted": None,
        "peak_context_pct": None,
        "stop_reasons": {},
    }


def summarise(tally, session_ids, missing, context_window):
    """Return (hop_run data, list of notes)."""
    notes = []
    data = empty_data(session_ids, missing)
    peak_pct = None
    if tally.peak is not None and context_window:
        peak_pct = round(100 * tally.peak / context_window, 2)
        if peak_pct > 100:
            notes.append("peak_context_pct is null: the peak exceeds --context-window")
            peak_pct = None
    elif tally.peak is not None:
        notes.append("peak_context_pct is null: pass --context-window to compute it")
    if tally.files_without_cost_state:
        notes.append(
            f"cost_usd, duration_s and tokens are null: {tally.files_without_cost_state} "
            "transcript(s) have no cost-state line"
        )
    elif any(token_map is None for token_map in tally.token_maps):
        notes.append("tokens is null: a last cost-state line has no modelUsage object")
    data.update({
        "cc_versions": sorted(tally.versions),
        "models": sorted(tally.models),
        "effort": ",".join(sorted(tally.efforts)) or None,
        "turns": tally.main_user_lines,
        "assistant_messages": len(tally.main_messages),
        "tool_calls": len(tally.tool_ids),
        "mcp_calls": len(tally.mcp_ids),
        "distinct_urls_fetched": len(tally.urls),
        "tokens": tally.tokens(),
        "cost_usd": tally.total(tally.costs),
        "duration_s": tally.total(tally.durations),
        "sandbox_violations": tally.sandbox_violations,
        "permission_denials": tally.permission_denials,
        "subagent_turns": tally.side_user_lines,
        "peak_context_pct": peak_pct,
        "stop_reasons": tally.stop_reason_counts(),
    })
    return data, notes


def event_id(task_id, hop, session_ids):
    name = f"trace-event:{task_id}:{hop}:hop_run:{','.join(session_ids)}"
    return str(uuid.uuid5(uuid.NAMESPACE_URL, name))


def parse_args(parser):
    parser.add_argument("--transcripts-dir", required=True, help="folder holding <session-id>.jsonl files")
    parser.add_argument("--session-id", required=True, action="append", dest="session_ids",
                        help="a session of this hop; repeat for several")
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--hop", required=True, type=int)
    parser.add_argument("--mode", required=True, choices=["manual", "coordinator"])
    parser.add_argument("--harness-commit", required=True)
    parser.add_argument("--harness-dirty", required=True, choices=["true", "false"])
    parser.add_argument("--context-window", type=int, help="context window size in tokens")
    parser.add_argument("--ts", help="event time, ISO 8601 UTC; default: latest transcript timestamp")
    args = parser.parse_args()

    if not Path(args.transcripts_dir).is_dir():
        parser.error("--transcripts-dir is not a directory")
    for session_id in args.session_ids:
        if not SESSION_ID.fullmatch(session_id):
            parser.error("--session-id must be letters, digits and hyphens only")
    if not args.task_id.strip():
        parser.error("--task-id is empty")
    if not args.harness_commit.strip():
        parser.error("--harness-commit is empty")
    if args.context_window is not None and args.context_window <= 0:
        parser.error("--context-window must be a positive integer")
    if args.ts is not None and not UTC_TS.fullmatch(args.ts):
        parser.error("--ts must be ISO 8601 UTC, e.g. 2026-12-01T10:00:00Z")
    return args


def main():
    parser = argparse.ArgumentParser(
        prog="summarize_transcripts.py",
        description="Turn Claude Code session transcripts into one hop_run trace event (stdout).",
    )
    args = parse_args(parser)

    session_ids = list(dict.fromkeys(args.session_ids))
    folder = Path(args.transcripts_dir)
    tally = Tally()
    missing, read = [], 0
    notes = []
    for session_id in session_ids:
        path = folder / f"{session_id}.jsonl"
        if not path.is_file():
            missing.append(session_id)
            notes.append(f"session {session_id}: no transcript file; fidelity is reconstructed")
            continue
        rows, bad = read_jsonl(path)
        if bad:
            notes.append(f"session {session_id}: {bad} line(s) not a JSON object, skipped")
        tally.add_file(rows)
        read += 1

    if read:
        data, summary_notes = summarise(tally, session_ids, missing, args.context_window)
        notes.extend(summary_notes)
    else:
        data = empty_data(session_ids, missing)
    notes.append("compacted is null: no compaction marker is read from transcripts")

    ts = args.ts or tally.latest_ts
    if ts is None:
        parser.error("--ts is required when no transcript timestamp was read")

    event = {
        "schema_version": SCHEMA_VERSION,
        "event_id": event_id(args.task_id, args.hop, session_ids),
        "event": "hop_run",
        "task_id": args.task_id,
        "hop": args.hop,
        "ts": ts,
        "harness_commit": args.harness_commit,
        "harness_dirty": args.harness_dirty == "true",
        "mode": args.mode,
        "source": "transcript",
        "fidelity": "reconstructed" if missing else "recorded",
        "data": data,
    }
    for note in notes:
        print(f"note: {note}", file=sys.stderr)
    print(json.dumps(event))
    sys.exit(0)


if __name__ == "__main__":
    main()
