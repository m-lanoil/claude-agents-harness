"""Read Claude Code session transcripts: run figures, model replies and compactions.

A module without a command line. Tally and summarise() give the figures of a hop_run event of
trace contract v0.2, for hop_close.py. main_replies(), compactions() and is_open() are also used by
trace_steps.py and context_size.py. Standard library only.

Counting rules (the transcript format is undocumented; these follow the lines seen). "All files"
means a session's own transcript and those of its subagents; the other figures come from the
session's own transcript only.
- turns: "user" lines with isSidechain not true (prompts and tool results), without the summaries
  that Claude Code inserts after a compaction (isCompactSummary). This matched the SDK's num_turns
  on the sessions inspected; the SDK does not document its unit.
  subagent_turns: the same for sidechain lines, in all files; they do not add to turns.
- assistant_messages: distinct message.id values on main-chain "assistant" lines. One API
  message can span several assistant lines.
- cost_usd, duration_s and tokens: from the last cost-state line of each session's own transcript
  (totalCostUSD; totalDuration, in ms; modelUsage, per model), summed across sessions. That line
  is cumulative within a file (a resumed session appends to the same file), so it is never summed
  there. They are null if a session is open: no cost-state line follows its last model reply. A
  resume or fork that writes a new file would carry earlier usage in two files; that case is not
  detected.
- tool_calls: distinct tool_use block ids, in all files; mcp_calls: those whose tool name starts
  "mcp__".
- distinct_urls_fetched: distinct "url" values in tool_use inputs, in all files. The inputs
  themselves are never written out.
- models: in all files.
- sandbox_violations: total length of sandboxViolations lists. permission_denials: lines
  whose permissionDecision.decision is anything other than "accept".
- peak_context_pct: largest input + cache-read + cache-creation tokens of one main-chain
  assistant message (usage from its first line), as a percentage of the context window; null
  without a window size (transcripts carry none).
- stop_reasons: count of distinct main-chain messages per message.stop_reason.
- compacted and context stay null here; hop_close.py sets them.
Model names, versions, effort and stop reasons that do not look like short identifiers
are written as "<unrecognised>".
"""
import json
import re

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
        self.open_sessions = 0
        self.latest_ts = None
        self._anonymous = 0

    def _fallback_id(self, prefix, line):
        line_uuid = line.get("uuid")
        if isinstance(line_uuid, str):
            return f"{prefix}:{line_uuid}"
        self._anonymous += 1
        return f"{prefix}:#{self._anonymous}"

    def add_file(self, rows):
        """Add the rows of a session's own transcript."""
        cost_state = None
        for line in rows:
            self.add_line(line)
            if line.get("type") == "cost-state":
                cost_state = line
        if is_open(rows):
            self.open_sessions += 1
            return
        cost = cost_state.get("totalCostUSD")
        duration = cost_state.get("totalDuration")
        self.costs.append(cost if is_number(cost) else None)
        self.durations.append(duration / 1000 if is_number(duration) else None)
        self.token_maps.append(model_tokens(cost_state.get("modelUsage")))

    def add_subagent_file(self, rows):
        """Add the rows of a subagent's transcript: its turns, models and tool calls."""
        for line in rows:
            message = line.get("message")
            if line.get("type") == "user":
                self.side_user_lines += line.get("isCompactSummary") is not True
            elif line.get("type") == "assistant" and isinstance(message, dict):
                self._add_model(message)
                self._add_tool_calls(line, message)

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
            if line.get("isCompactSummary") is True:
                pass
            elif line.get("isSidechain") is True:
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

        self._add_model(message)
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
        self._add_tool_calls(line, message)

    def _add_model(self, message):
        model = message.get("model")
        if isinstance(model, str):
            self.models.add(identifier(model))

    def _add_tool_calls(self, line, message):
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
        if self.open_sessions or not self.token_maps or any(m is None for m in self.token_maps):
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
        if self.open_sessions or not values or any(v is None for v in values):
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


def reply_message(line):
    """The message of a line that belongs to a main-chain model reply, else None. Assistant lines
    that Claude Code wrote itself are no model replies."""
    message = line.get("message")
    if line.get("type") != "assistant" or line.get("isSidechain") is True or not isinstance(message, dict):
        return None
    return None if message.get("model") == SYNTHETIC_MODEL else message


def is_open(rows):
    """Whether a session has not ended: no cost-state line follows its last main-chain model reply."""
    last_reply = last_cost_state = -1
    for index, line in enumerate(rows):
        if line.get("type") == "cost-state":
            last_cost_state = index
        elif reply_message(line) is not None:
            last_reply = index
    return last_cost_state <= last_reply


def main_replies(rows):
    """[{n, model, context_tokens, output_tokens, ts, message_id, index}] of a session's main-chain
    model replies, in order, n from 1.

    Lines with the same message.id are one reply; a line without one is a reply of its own.
    The values are those of the reply's first line, and index is that line's position in rows.
    context_tokens is input + cache read + cache creation. A value that is missing or malformed
    is null."""
    replies, seen = [], set()
    for index, line in enumerate(rows):
        message = reply_message(line)
        if message is None:
            continue
        model, message_id = message.get("model"), message.get("id")
        if isinstance(message_id, str) and message_id in seen:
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
    """The data of a hop_run event for which no transcript was read."""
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
        "context": None,
    }


def summarise(tally, session_ids, missing, context_window):
    """(the data of a hop_run event without compacted and context, notes on figures that are null)."""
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
    if tally.open_sessions:
        notes.append(
            f"cost_usd, duration_s and tokens are null: {tally.open_sessions} "
            "transcript(s) have no cost-state line after the last model reply"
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
