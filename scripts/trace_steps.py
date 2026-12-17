#!/usr/bin/env python3
"""List every tool call of one or more sessions, and what filled their context.

Usage: python3 scripts/trace_steps.py --session-id <id> [--session-id <id> ...]
           [--transcripts-dir <dir> | --projects-root <dir>] [--repo-root <dir>]
           [--watched-folder <dir> ...] [--window-tokens <n>] [--skill-shell-off] [--json]
Prints a summary, or with --json one object {"step_list", "context"}: the parts of those names in
trace contract v0.2. Writes no file. Standard library only.
Exit codes: 0 the step list is complete, 1 it is not complete, 2 bad input, 3 the result breaks a
rule of the contract (the broken rules go to stderr, and nothing is printed to stdout).

Input, per session, in the order given:
- <session id>.jsonl, in --transcripts-dir or else in any folder of --projects-root (default
  ~/.claude/projects). Of several copies the one modified last is read.
- <session id>/subagents/agent-*.jsonl next to it
- logs/steps/<session id>.jsonl in the repo: the records of capture_steps.py
The transcript format is undocumented; the rules below follow the lines seen. Calls are read from
"assistant" lines and results from "user" lines only, because other lines repeat them.

Steps:
- target: a path in the repo is relative to it. A path in a --watched-folder starts with that
  folder's name, if the session's records say that a folder of that name was watched. Any other
  path is "<redacted-path>". A URL has no user info and no fragment, and its query string is
  replaced by "<redacted-query>".
- changes: for Bash and for a doc_render call that succeeded, as in the capture record, but
  everything below a folder named pytest-of-<user>, where pytest keeps the files of its test runs,
  is one "generated" entry for that folder. A doc_render call that wrote no file has empty lists.
- fully_known: for Bash, what the capture record says. For doc_render, whether the result shows what
  the server wrote (doc_effect_known in capture_steps.py) and, if the call succeeded, what the capture
  record says. For a Skill call, see below. For other tools, whether the tool is in NO_FILE_TOOLS or
  ONE_FILE_TOOLS below.

A Skill call is fully known if all of this holds:
- It is one of DOCUMENT_SKILLS.
- The caller of build() says that the session's settings turn off shell commands in skills.
  hop_close.py and export_trace.py read those settings. On this command line --skill-shell-off says so.
- Nothing of the version that was loaded runs by itself, such as a hook, a monitor or a server. The
  transcript names its folder (SKILL_FOLDER), which is read now, not as it was in the session. Only
  what is listed in PLUGIN_PARTS, PLUGIN_KEYS and SKILL_KEYS passes, so anything new makes the step not
  fully known until it was looked at.
- If the transcript only says that the skill is already loaded (ALREADY_LOADED), the folder is that of
  the last earlier call in the same file that loaded this skill. It does not count if a skill of that
  name was loaded from another folder in between.

Reasons why a list is not complete:
  step_not_fully_known          see the unknown_reasons of the steps
  session_not_known             no session is named, or the caller knows that the names are not all
  session_open                  a session has not ended: its transcript has no cost-state line after
                                its last main-chain model reply, so more steps may follow
  missing_transcript            a session has no transcript
  missing_subagent_transcript   a call started a subagent whose transcript is not there
  unreadable_transcript         a transcript cannot be read or is empty
  unreadable_line               a transcript line is not a JSON object
  malformed_call                a tool call has no usable id or name
  copies_differ                 a session has several transcripts that are not the same
  unreadable_records            the capture records, or a line of them, cannot be read
  record_without_call           a capture record belongs to a call that is in no transcript

Context (main chain only): the tokens that came in between two replies are the next reply's
context_tokens - this reply's context_tokens - this reply's output_tokens. They are split over the
tool results and prompts between the two by text length. Where that cannot be measured (after the
last reply, across a compaction), a result's tokens are its length divided by the session's own
characters per token. The same is done if a result without measurable text, such as an image,
came in too; that one gets the rest. Other text that Claude Code adds, such as reminders, is not
measured, so its tokens are counted with the results and prompts next to it.
"""
import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from capture_steps import (
    COMMAND_TOOL, DOC_TOOLS, TOOL_USE_ID, below, content_text, doc_effect_known, doc_result, join, read_records,
)
from summarize_transcripts import (
    SESSION_ID, UTC_TS, compactions, identifier, is_count, is_open, main_replies, read_jsonl,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCS = "mcp__docs_fetcher__"
MONITOR = "mcp__system_monitor__"
AGENT_TOOL = "Agent"
SKILL_TOOL = "Skill"
# Skills that only give instructions to the model, unless something of them runs by itself.
DOCUMENT_SKILLS = ("document-skills:pdf", "document-skills:docx", "document-skills:pptx", "document-skills:xlsx")
# How the line begins with which Claude Code names the folder of a skill that it loads.
SKILL_FOLDER = "Base directory for this skill: "
# The whole text that it passes on instead if the session has the skill already.
ALREADY_LOADED = "Skill /{} is already loaded above; instructions unchanged."
# What may lie in a plugin's folder, next to texts (TEXT_FILES). Nothing here runs by itself.
PLUGIN_PARTS = frozenset({".claude-plugin", "skills", "spec", "template", "LICENSE", ".gitignore", ".DS_Store",
                          ".in_use", ".orphaned_at"})
TEXT_FILES = (".md", ".txt")
# Keys of plugin.json, and of a plugin's entry in marketplace.json, that start nothing.
PLUGIN_KEYS = frozenset({
    "$schema", "name", "displayName", "version", "description", "author", "homepage", "repository", "license",
    "keywords", "metadata", "icon", "documentationUrl", "supportUrl", "privacyPolicyUrl", "termsOfServiceUrl",
    "defaultEnabled", "engines", "network", "skills",
})
ENTRY_KEYS = PLUGIN_KEYS | {"source", "strict"}
MARKETPLACE_KEYS = frozenset({"name", "owner", "metadata", "plugins"})
# Fields at the top of a SKILL.md that start nothing.
SKILL_KEYS = frozenset({
    "name", "description", "when_to_use", "argument-hint", "arguments", "disable-model-invocation", "user-invocable",
    "allowed-tools", "disallowed-tools", "model", "effort", "license", "compatibility", "metadata",
})
SKILL_FIELD = re.compile(r"([A-Za-z_-]+):(?: .*)?")

# Tools that change no file. What Claude Code itself saves in its session folder does not count.
NO_FILE_TOOLS = frozenset({
    "Read", "Grep", "Glob",
    "WebFetch", "WebSearch", "mcp__web_search__web_search",
    "ToolSearch", "AskUserQuestion", "TaskStop", "SubagentHandback",
    AGENT_TOOL,  # the subagent's own calls are steps of their own
    DOCS + "fetch_url", DOCS + "fetch_docs", DOCS + "search_docs", DOCS + "crawl_docs",
    DOCS + "list_libraries", DOCS + "list_clis", DOCS + "list_other_sources", DOCS + "get_fetch_stats",
    MONITOR + "get_cpu_stats", MONITOR + "get_memory_stats", MONITOR + "get_disk_stats",
    MONITOR + "scan_large_files", MONITOR + "get_directory_size",
})
# Tools that change one file: the one the call names, or the registry file that belongs to the tool.
ONE_FILE_TOOLS = frozenset({
    "Write", "Edit", "NotebookEdit",
    DOCS + "add_library", DOCS + "add_cli", DOCS + "add_other_source",
})
PATH_FIELDS = {"Read": "file_path", "Write": "file_path", "Edit": "file_path",
               "NotebookEdit": "notebook_path", "Grep": "path", "Glob": "path",
               **dict.fromkeys(DOC_TOOLS, "file_path")}
RESULT_URL_TOOLS = (DOCS + "fetch_docs", DOCS + "search_docs")

REDACTED_PATH = "<redacted-path>"
REDACTED_URL = "<redacted-url>"
REDACTED_QUERY = "<redacted-query>"
USER_REJECTED = "user-rejected"
CODE = re.compile(r"[a-z][a-z0-9_]{0,39}")
LIST_REASONS = ("step_not_fully_known", "session_not_known", "session_open", "missing_transcript",
                "missing_subagent_transcript", "unreadable_transcript", "unreadable_line", "malformed_call", "copies_differ",
                "unreadable_records", "record_without_call")
CREDITED = ("added", "changed", "deleted", "generated")
COUNTS = ("added", "changed", "deleted")
# pytest keeps the files of its test runs in pytest-of-<user>.
TEST_FOLDER = "pytest-of-"
BEGINNING = datetime.fromtimestamp(0, tz=timezone.utc)


class Run:
    """step_list and context as in the contract, and what they were made from: calls, {tool_use_id:
    call} with the inputs and results, and transcripts, {session id: (rows of its own transcript,
    [rows of each subagent's])} of the sessions read. Those two hold contents and must never be
    written out."""

    def __init__(self, step_list, context, calls, transcripts):
        self.step_list = step_list
        self.context = context
        self.calls = calls
        self.transcripts = transcripts


def moment(ts):
    """The time of a UTC timestamp, or None if it is not one."""
    if not isinstance(ts, str) or not UTC_TS.fullmatch(ts):
        return None
    try:
        return datetime.fromisoformat(ts)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Paths and URLs
# ---------------------------------------------------------------------------

def on_disk(text, cwd):
    """The absolute path that a call names, or None if that is not certain."""
    try:
        if text.startswith("~/"):
            return (Path.home() / text[2:]).resolve()
        path = Path(text)
        if not path.is_absolute():
            if not isinstance(cwd, str) or not Path(cwd).is_absolute():
                return None
            path = Path(cwd) / path
        return path.resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def recorded_path(path, repo_root, folders):
    """The form in which a path may be written. folders: {name: folder outside the repo}."""
    if path is None:
        return REDACTED_PATH
    try:
        inner = below(path, repo_root)
        if inner is not None:
            return inner
        for name, folder in folders.items():
            inner = below(path, folder)
            if inner is not None:
                return name if inner == "." else join(name, inner)
    except ValueError:  # a character that no path can have
        pass
    return REDACTED_PATH


def clean_url(url):
    """A web address without user info, query text and fragment."""
    try:
        parts = urlsplit(url)
        usable = parts.scheme in ("http", "https") and parts.hostname
    except ValueError:
        usable = False
    if not usable:
        return REDACTED_URL
    host = parts.netloc.split("@")[-1]
    return urlunsplit((parts.scheme, host, parts.path, REDACTED_QUERY if parts.query else "", ""))


def target_of(call, repo_root, folders):
    name, given = call["name"], call["input"]
    if name == COMMAND_TOOL:
        return None
    if name in PATH_FIELDS:
        path = given.get(PATH_FIELDS[name])
        if not isinstance(path, str) or not path:
            return None
        if name in DOC_TOOLS:  # its server starts at the repo root, and takes "~" for a folder there
            if path.startswith("~"):
                return REDACTED_PATH
            path = str(repo_root / path)
        return recorded_path(on_disk(path, call["cwd"]), repo_root, folders)
    url = (call["answer"] or {}).get("url") if name in RESULT_URL_TOOLS else given.get("url")
    return clean_url(url) if isinstance(url, str) and url else None


# ---------------------------------------------------------------------------
# Reading transcripts
# ---------------------------------------------------------------------------

def read_rows(path, reasons):
    """The rows of a transcript; what is wrong with it is added to reasons."""
    try:
        rows, bad = read_jsonl(path)
    except (OSError, UnicodeDecodeError):
        rows, bad = [], 0
    if bad:
        reasons.append("unreadable_line")
    if not rows:
        reasons.append("unreadable_transcript")
    return rows


def blocks(line, kind):
    """The content blocks of an "assistant" or "user" line; [] for a line of another kind."""
    message = line.get("message")
    content = message.get("content") if line.get("type") == kind and isinstance(message, dict) else None
    return [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []


def text_length(content):
    """Characters of a message's or result's content; None if a part of it is not text."""
    if content is None:
        return 0
    if isinstance(content, str):
        return len(content)
    if not isinstance(content, list):
        return None
    lengths = [len(part["text"]) if isinstance(part, dict) and part.get("type") == "text"
               and isinstance(part.get("text"), str) else None for part in content]
    return None if None in lengths else sum(lengths)


def json_object(text):
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def called_skills(rows):
    """{tool_use_id: skill} of the Skill calls in the rows of one transcript file."""
    found = {}
    for line in rows:
        for block in blocks(line, "assistant"):
            call_id, given = block.get("id"), block.get("input")
            if block.get("name") == SKILL_TOOL and isinstance(call_id, str) and isinstance(given, dict):
                found.setdefault(call_id, given.get("skill"))
    return found


def added_texts(rows):
    """[(tool_use_id or None, text)] of what Claude Code itself added as a user's message, in order."""
    found = []
    for line in rows:
        call_id, message = line.get("sourceToolUseID"), line.get("message")
        if line.get("type") == "user" and line.get("isMeta") is True and isinstance(message, dict):
            found.append((call_id if isinstance(call_id, str) else None, content_text(message.get("content"))))
    return found


def loaded_folder(text):
    return text.split("\n")[0][len(SKILL_FOLDER):] if text.startswith(SKILL_FOLDER) else None


def skill_folders(rows):
    """{tool_use_id: {folder}} of the skills that were loaded for a call, or that it found loaded."""
    skills, added = called_skills(rows), added_texts(rows)
    texts, found = {}, {}
    for call_id, text in added:
        if call_id is not None:
            texts.setdefault(call_id, set()).add(text.strip())
            if loaded_folder(text) is not None:
                found.setdefault(call_id, set()).add(loaded_folder(text))
    latest = {}  # {skill: the folders of the last call that loaded it}
    for call_id, text in added:
        skill, folder = skills.get(call_id), loaded_folder(text)
        if folder is not None:
            # Another folder with a skill of that name: which one a later "already loaded" means is not certain.
            latest = {known: folders for known, folders in latest.items()
                      if folders == {folder} or known.split(":")[-1] != Path(folder).name}
            if isinstance(skill, str):
                latest[skill] = found[call_id]
        elif isinstance(skill, str) and skill in latest and texts[call_id] == {ALREADY_LOADED.format(skill)}:
            found[call_id] = latest[skill]
    return found


def read_calls(rows, subagent, reasons):
    """The distinct tool calls in the rows of one transcript file, each with its result."""
    loaded = skill_folders(rows)
    results = {}
    for line in rows:
        for block in blocks(line, "user"):
            if block.get("type") == "tool_result" and isinstance(block.get("tool_use_id"), str):
                results.setdefault(block["tool_use_id"], (line, block))
    calls, latest = {}, BEGINNING
    for index, line in enumerate(rows):
        latest = moment(line.get("timestamp")) or latest
        for block in blocks(line, "assistant"):
            if block.get("type") != "tool_use":
                continue
            call_id, name = block.get("id"), block.get("name")
            if (not isinstance(call_id, str) or not re.fullmatch(TOOL_USE_ID, call_id)
                    or not isinstance(name, str) or not name):
                reasons.append("malformed_call")
                continue
            if call_id in calls:
                continue
            name = identifier(name)
            result_line, result = results.get(call_id, (None, None))
            calls[call_id] = {
                "id": call_id, "name": name, "input": block["input"] if isinstance(block.get("input"), dict) else {},
                "ts": line["timestamp"] if moment(line.get("timestamp")) else None, "order": latest,
                "cwd": line.get("cwd"), "index": index, "message_id": line["message"].get("id"),
                "sidechain": subagent or line.get("isSidechain") is True,
                "result_line": result_line, "result": result,
                "answer": json_object(content_text(result.get("content"))) if result and name.startswith(DOCS) else None,
                "skill_folders": loaded.get(call_id, set()), "reply": None, "estimate": None,
            }
    return calls


def copies_of(session_id, folders):
    """The transcripts of a session, the one modified last first."""
    paths = [folder / f"{session_id}.jsonl" for folder in folders]
    return sorted((path for path in paths if path.is_file()), key=lambda path: path.stat().st_mtime_ns, reverse=True)


def same_bytes(paths):
    try:
        return all(path.read_bytes() == paths[0].read_bytes() for path in paths[1:])
    except OSError:
        return False


def subagent_files(copies):
    """{file name: path} of the subagent transcripts next to the copies of a session."""
    found = {}
    for copy in copies:
        for path in sorted((copy.parent / copy.stem / "subagents").glob("agent-*.jsonl")):
            found.setdefault(path.name, path)
    return found


def starting_call(path):
    """The id of the call that started a subagent, from the file next to its transcript, or None."""
    try:
        details = json_object(path.with_name(path.stem + ".meta.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None
    return (details or {}).get("toolUseId")


def lacks_transcript(call, result, files, started):
    """Whether a call started a subagent whose transcript is not there. A skill can do so too."""
    details = (call["result_line"] or {}).get("toolUseResult")
    agent_id = details.get("agentId") if isinstance(details, dict) else None
    if call["name"] != AGENT_TOOL and not isinstance(agent_id, str):
        return False
    return result != "refused" and call["id"] not in started and f"agent-{agent_id}.jsonl" not in files


# ---------------------------------------------------------------------------
# Results and effects
# ---------------------------------------------------------------------------

def denial(call):
    """How the result line says that the call was refused, or None."""
    line = call["result_line"] or {}
    decision = line.get("permissionDecision")
    decision = decision.get("decision") if isinstance(decision, dict) else None
    if line.get("toolDenialKind"):
        return line["toolDenialKind"]
    return "permission" if isinstance(decision, str) and decision != "accept" else None


def result_of(call, records):
    if denial(call) or (records and all(record.get("result") == "refused" for record in records)):
        return "refused"
    if call["result"] is None:
        return "unknown"
    if call["result"].get("is_error") is True or "error" in (call["answer"] or {}):
        return "failed"
    return "succeeded"


def record_reasons(records):
    """Codes for why the effect of a call with these records is not fully known. It is empty
    exactly when problems() of capture_steps.py is."""
    if not records:
        return ["no_record"]
    found = ["several_records"] if len(records) > 1 else []
    for record in records:
        if record.get("capture") != "complete":
            errors = record.get("errors")
            codes = [error.get("code") for error in errors if isinstance(error, dict)] if isinstance(errors, list) else []
            found += [code if isinstance(code, str) and CODE.fullmatch(code) else "capture_failed"
                      for code in codes] or ["capture_failed"]
        if record.get("overlaps"):
            found.append("overlapping")
    return list(dict.fromkeys(found))


def no_changes():
    return {"added": [], "changed": [], "deleted": [], "generated": [], "uncredited": []}


def changes_of(record):
    """The changes of a capture record in the contract's form; None if it is malformed."""
    try:
        files = {key: [{"path": e["path"], "sha256": e["sha256"]} for e in record[key]] for key in ("added", "changed")}
        counts = {key: [{name: e[name] for name in ("path", "added", "changed", "deleted")} for e in record[key]]
                  for key in ("generated", "uncredited")}
        return {**files, "deleted": [e["path"] for e in record["deleted"]], **counts}
    except (KeyError, TypeError):
        return None


def test_folder(path):
    """The outermost folder named pytest-of-<anything> that path lies in, or None."""
    parts = path.split("/") if isinstance(path, str) else []
    for index, part in enumerate(parts[:-1]):
        if part.startswith(TEST_FOLDER):
            return "/".join(parts[:index + 1])
    return None


def fold_test_folders(changes):
    """changes with everything below a TEST_FOLDER as one "generated" entry per such folder. What is
    "uncredited" stays there, because another process may have made those changes."""
    if changes is None:
        return None
    kept, folded = {**changes, **{key: [] for key in CREDITED}}, {}
    for key in CREDITED:
        for entry in changes[key]:
            folder = test_folder(entry if key == "deleted" else entry["path"])
            counts = {name: entry[name] for name in COUNTS} if key == "generated" else {key: 1}
            if folder is None or not all(is_count(count) for count in counts.values()):
                kept[key].append(entry)
                continue
            sums = folded.setdefault(folder, {"path": folder, **dict.fromkeys(COUNTS, 0)})
            for name, count in counts.items():
                sums[name] += count
    kept["generated"] += folded.values()
    return kept


def recorded_effect(call, result, records):
    """(changes, outside_sandbox, reasons why they are not fully known) of a call that the capture
    hook records."""
    reasons = record_reasons(records)
    found = [changes_of(record) for record in records]
    if None in found:
        reasons.append("malformed_record")
    with_changes = [changes for changes in found if changes and any(changes[key] for key in CREDITED)]
    changes = (with_changes or found or [None])[-1]
    outside = records[0].get("outside_sandbox") if len(records) == 1 else None
    outside = outside if isinstance(outside, bool) else None
    if result != "refused":
        return changes, outside, reasons
    if with_changes:
        return changes, outside, ["refused_with_changes", *reasons]
    # "user-rejected" may also stand for a command that was interrupted while it ran, so only a
    # faultless record shows that nothing changed.
    if None in found or (denial(call) == USER_REJECTED and reasons):
        return changes, outside, reasons
    return no_changes(), outside, []


def doc_reasons(call, result):
    """Why it is not fully known what a doc_render call wrote; [] if it is."""
    if result == "refused":  # for "user-rejected" see recorded_effect()
        return ["may_have_run"] if denial(call) == USER_REJECTED else []
    if call["result"] is None:
        return ["no_result"]
    return [] if doc_effect_known(call["name"], content_text(call["result"].get("content"))) else ["unclear_result"]


def doc_effect(call, result, records):
    """As recorded_effect(), for a doc_render call. Only a call that succeeded needs a record."""
    reasons = doc_reasons(call, result)
    if reasons:
        return None, None, reasons
    if result == "refused" or doc_result(call["name"], content_text(call["result"].get("content"))) is None:
        return no_changes(), None, []
    return recorded_effect(call, result, records)


def plugin_starts_nothing(folder, plugin):
    """Whether nothing in a plugin's folder runs by itself. Raises OSError or ValueError if a file
    cannot be read."""
    if not all(path.name in PLUGIN_PARTS or path.name.endswith(TEXT_FILES) for path in folder.iterdir()):
        return False
    manifests = folder / ".claude-plugin"
    try:
        manifest = json.loads((manifests / "plugin.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        manifest = {}  # then the marketplace entry is the manifest
    marketplace = json.loads((manifests / "marketplace.json").read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or not isinstance(marketplace, dict) or not isinstance(marketplace.get("plugins"), list):
        return False
    entries = [entry for entry in marketplace["plugins"] if isinstance(entry, dict) and entry.get("name") == plugin]
    # With another source, the plugin's folder would not be the one that holds this marketplace.json.
    return (len(entries) == 1 and entries[0].get("source") == "./" and entries[0].keys() <= ENTRY_KEYS
            and manifest.keys() <= PLUGIN_KEYS and marketplace.keys() <= MARKETPLACE_KEYS)


def skill_starts_nothing(path):
    """Whether the fields at the top of a SKILL.md are all in SKILL_KEYS. This is no YAML parser: what
    is not plainly "key: value", or an indented line below one, does not pass."""
    parts = ("\n" + path.read_text(encoding="utf-8")).split("\n---\n", 2)
    if len(parts) != 3 or parts[0]:
        return False
    below_key = False
    for line in parts[1].splitlines():
        if not line.strip() or (below_key and line.startswith((" ", "\t"))):
            continue
        field = SKILL_FIELD.fullmatch(line)
        if field is None or field.group(1) not in SKILL_KEYS:
            return False
        below_key = True
    return True


def skill_reasons(call, result):
    """Why a call of one of DOCUMENT_SKILLS is not fully known; [] if it is."""
    if result == "refused" and denial(call) != USER_REJECTED:
        return []
    if result == "unknown":
        return ["no_result"]
    plugin, skill = call["input"]["skill"].split(":")
    folders = [Path(text) for text in call["skill_folders"]]
    # <plugin folder>/<version>/skills/<name>
    if len(folders) != 1 or not folders[0].is_absolute() or folders[0].parts[-2:] != ("skills", skill):
        return ["skill_version_not_named"]
    try:
        inert = plugin_starts_nothing(folders[0].parent.parent, plugin) and skill_starts_nothing(folders[0] / "SKILL.md")
    except (OSError, ValueError):
        return ["skill_not_readable"]
    return [] if inert else ["skill_may_run_something"]


def effect(call, result, records, skill_shell_off):
    if call["name"] == COMMAND_TOOL:
        return recorded_effect(call, result, records)
    if call["name"] in DOC_TOOLS:
        return doc_effect(call, result, records)
    if call["name"] == SKILL_TOOL and skill_shell_off and call["input"].get("skill") in DOCUMENT_SKILLS:
        return None, None, skill_reasons(call, result)
    if call["name"] == AGENT_TOOL and call["input"].get("isolation"):
        return None, None, ["agent_isolation"]  # makes a copy of the repo
    if call["name"] in NO_FILE_TOOLS:
        return None, None, []
    if call["name"] in ONE_FILE_TOOLS:
        return None, None, ["no_result"] if result == "unknown" else []
    return None, None, ["unlisted_tool"]


# ---------------------------------------------------------------------------
# Context
# ---------------------------------------------------------------------------

def growth(reply, following, cut):
    """Tokens that came in between two replies; None if that cannot be measured."""
    if following is None or cut:
        return None
    sizes = (reply["context_tokens"], reply["output_tokens"], following["context_tokens"])
    if None in sizes or sizes[2] < sizes[0] + sizes[1]:
        return None
    return sizes[2] - sizes[0] - sizes[1]


def split(parts, grown, ratio):
    """Tokens of each part. parts: [(call id or None for a prompt, length or None)], grown: what
    came in with them or None, ratio: characters per token or None."""
    lengths = [length for _, length in parts]
    if grown is not None and None not in lengths:
        return [round(grown * length / sum(lengths)) if length else 0 for length in lengths]
    tokens = [None if length is None else 0 if length == 0 else round(length / ratio) if ratio else None
              for length in lengths]
    measured = [value for value, length in zip(tokens, lengths) if length is not None]
    if grown is None or None in measured:
        return tokens
    share = max(grown - sum(measured), 0) // lengths.count(None)
    return [share if length is None else value for value, length in zip(tokens, lengths)]


def estimates(rows, replies):
    """{tool_use_id: tokens or None} for the results in a chain's rows."""
    starts = {reply["index"]: reply["n"] for reply in replies}
    cuts = {compaction["after_reply"] for compaction in compactions(rows)}
    between, n, seen = {}, 0, set()
    for index, line in enumerate(rows):
        n = starts.get(index, n)
        if line.get("type") != "user" or line.get("isSidechain") is True:
            continue
        parts = between.setdefault(n, [])
        for block in blocks(line, "user"):
            if block.get("type") != "tool_result":
                parts.append((None, text_length([block])))
            elif isinstance(block.get("tool_use_id"), str) and block["tool_use_id"] not in seen:
                seen.add(block["tool_use_id"])
                parts.append((block["tool_use_id"], text_length(block.get("content"))))
        message = line.get("message")
        if isinstance(message, dict) and isinstance(message.get("content"), str):
            parts.append((None, len(message["content"])))

    following = [*replies[1:], None]
    grown = {reply["n"]: growth(reply, after, reply["n"] in cuts) for reply, after in zip(replies, following)}
    # The session's characters per token, from the gaps where every part is text.
    characters = tokens = 0
    for n, parts in between.items():
        lengths = [length for _, length in parts]
        if grown.get(n) and None not in lengths and any(call_id for call_id, _ in parts):
            characters += sum(lengths)
            tokens += grown[n]
    ratio = characters / tokens if characters and tokens else None
    found = {}
    for n, parts in between.items():
        for (call_id, _), value in zip(parts, split(parts, grown.get(n), ratio)):
            if call_id is not None:
                found[call_id] = value
    return found


def add_estimates(rows, calls, subagent):
    """Set reply and estimate of the calls of one transcript file; return its main-chain replies."""
    if subagent:  # its own chain is the one to measure
        rows = [{**line, "isSidechain": False} for line in rows]
    replies = main_replies(rows)
    tokens = estimates(rows, replies)
    numbers = {reply["message_id"] or reply["index"]: reply["n"] for reply in replies}
    for call in calls.values():
        if subagent or not call["sidechain"]:
            call["estimate"] = tokens.get(call["id"])
        if not call["sidechain"]:
            call["reply"] = numbers.get(call["message_id"] if isinstance(call["message_id"], str) else call["index"])
    return replies


def total(values):
    """The sum, or None if a value is missing or there is none."""
    values = list(values)
    return None if not values or None in values else sum(values)


def mcp_server(name):
    parts = name.split("__", 2)
    return parts[1] if len(parts) == 3 and parts[0] == "mcp" and parts[1] else None


def shrank(points):
    """Whether the context became smaller from one reply to the next."""
    sizes = [point["context_tokens"] for point in points]
    return any(a is not None and b is not None and b < a for a, b in zip(sizes, sizes[1:]))


def context_session(session_id, rows, replies, calls, window_tokens):
    """calls: the session's main-chain calls that are steps of the list."""
    points = [{key: reply[key] for key in ("n", "ts", "context_tokens", "output_tokens")} for reply in replies]
    cuts = [{key: value for key, value in found.items() if key != "model"} for found in compactions(rows)]
    tools = {}
    for call in calls:
        tool = tools.setdefault(call["name"], {"tool": call["name"], "mcp_server": mcp_server(call["name"]),
                                               "calls": 0, "tokens_estimate": 0})
        tool["calls"] += 1
        if call["result"] is not None and tool["tokens_estimate"] is not None:
            tool["tokens_estimate"] = total([tool["tokens_estimate"], call["estimate"]])
    start = points[0]["context_tokens"] if points else None
    own = total(point["output_tokens"] for point in points)
    other = None
    if points and not cuts and not shrank(points):
        parts = total([start, own, *(tool["tokens_estimate"] for tool in tools.values())])
        end = total([points[-1]["context_tokens"], points[-1]["output_tokens"]])
        other = None if parts is None or end is None else end - parts
    return {"session_id": session_id, "window_tokens": window_tokens, "points": points, "compactions": cuts,
            "start_tokens": start, "own_output_tokens": own, "other_tokens_estimate": other,
            "tools": list(tools.values())}


# ---------------------------------------------------------------------------
# The whole list
# ---------------------------------------------------------------------------

def common_folders(records):
    """The folders watched in every captured command. None if no capture ran, or if a record of a
    command that ran does not say which folders were watched. For a doc_render call none are."""
    lists = []
    for record in records:
        if record.get("tool") in DOC_TOOLS:
            continue
        folders = record.get("watched_folders")
        if isinstance(folders, list):
            lists.append([folder for folder in folders if isinstance(folder, str)])
        elif record.get("result") != "refused" and record.get("capture") == "complete":
            return None
    return [folder for folder in lists[0] if all(folder in others for others in lists)] if lists else None


def make_step(call, session_id, records, repo_root, folders, skill_shell_off):
    result = result_of(call, records)
    changes, outside, reasons = effect(call, result, records, skill_shell_off)
    changes = fold_test_folders(changes)
    return {"session_id": session_id, "tool_use_id": call["id"], "reply": call["reply"],
            "sidechain": call["sidechain"], "ts": call["ts"], "tool": call["name"],
            "target": target_of(call, repo_root, folders), "result": result, "changes": changes,
            "reads_recorded": call["name"] != COMMAND_TOOL, "outside_sandbox": outside,
            "fully_known": not reasons, "unknown_reasons": reasons, "context_tokens_estimate": call["estimate"]}


def build(session_ids, transcript_folders, repo_root, watched=None, window_tokens=None, sessions_known=True,
          skill_shell_off=False):
    """The Run of these sessions. transcript_folders: the folders that may hold their transcripts.
    watched: {name: folder} for folders outside the repo whose paths may be written. sessions_known:
    False if the run may have had a session that is not in session_ids. skill_shell_off: True if the
    settings of the sessions turn off shell commands in skills."""
    reasons, missing, steps, sessions, all_calls, all_records, transcripts = [], [], [], [], {}, [], {}
    if not session_ids or not sessions_known:
        reasons.append("session_not_known")
    for session_id in session_ids:
        copies = copies_of(session_id, transcript_folders)
        if not copies:
            missing.append(session_id)
            reasons.append("missing_transcript")
            continue
        if not same_bytes(copies):
            reasons.append("copies_differ")
        try:
            records, bad = read_records(repo_root / "logs" / "steps" / f"{session_id}.jsonl")
        except (OSError, UnicodeDecodeError):
            records, bad = {}, 1
        if bad:
            reasons.append("unreadable_records")
        found_records = [record for found in records.values() for record in found]
        all_records += found_records
        names = {name for record in found_records for name in record.get("watched_folders") or []}
        folders = {name: folder for name, folder in (watched or {}).items() if name in names}

        rows = read_rows(copies[0], reasons)
        if rows and is_open(rows):
            reasons.append("session_open")
        transcripts[session_id] = (rows, [])
        calls = read_calls(rows, False, reasons)
        replies = add_estimates(rows, calls, False)
        files = subagent_files(copies)
        for path in files.values():
            subagent_rows = read_rows(path, reasons)
            transcripts[session_id][1].append(subagent_rows)
            subagent_calls = read_calls(subagent_rows, True, reasons)
            add_estimates(subagent_rows, subagent_calls, True)
            calls = {**subagent_calls, **calls}
        if any(call_id not in calls for call_id in records):
            reasons.append("record_without_call")

        started = {starting_call(path) for path in files.values()}
        new = [call for call in calls.values() if call["id"] not in all_calls]
        new.sort(key=lambda call: (call["order"], call["sidechain"], call["index"]))
        for call in new:
            all_calls[call["id"]] = call
            step = make_step(call, session_id, records.get(call["id"], []), repo_root, folders, skill_shell_off)
            steps.append({"n": len(steps) + 1, **step})
            if lacks_transcript(call, step["result"], files, started):
                reasons.append("missing_subagent_transcript")
        main_calls = [call for call in new if not call["sidechain"]]
        sessions.append(context_session(session_id, rows, replies, main_calls, window_tokens))

    unknown = sum(1 for step in steps if not step["fully_known"])
    if unknown:
        reasons.append("step_not_fully_known")
    reasons = [reason for reason in LIST_REASONS if reason in reasons]
    step_list = {"complete": not reasons, "incomplete_reasons": reasons, "step_count": len(steps),
                 "not_fully_known_count": unknown, "session_ids": list(session_ids),
                 "missing_session_ids": missing, "watched_folders": common_folders(all_records), "steps": steps}
    return Run(step_list, {"sessions": sessions} if sessions else None, all_calls, transcripts)


# ---------------------------------------------------------------------------
# Self-check: the rules of the contract that its schema cannot check
# ---------------------------------------------------------------------------

def is_clean_target(target):
    if target is None or target in (REDACTED_PATH, REDACTED_URL):
        return True
    if "://" in target:
        return clean_url(target) == target
    return not target.startswith(("/", "~/")) and "\n" not in target and ".." not in target.split("/")


def check_session(session, steps):
    """The broken rules of one session's context. steps: the session's main-chain steps."""
    points, cuts = session["points"], session["compactions"]
    numbers = [point["n"] for point in points]
    found = []
    if numbers != list(range(1, len(points) + 1)):
        found.append("the points are not numbered 1, 2, 3")
    if session["start_tokens"] != (points[0]["context_tokens"] if points else None):
        found.append("start_tokens is not the size of the first point")
    if session["own_output_tokens"] != total(point["output_tokens"] for point in points):
        found.append("own_output_tokens is not the sum over the points")
    if any(step["reply"] is not None and step["reply"] not in numbers for step in steps):
        found.append("a step names a reply that is no point")
    places = [cut["after_reply"] for cut in cuts]
    if any(place is not None and place not in numbers for place in places):
        found.append("a compaction names a reply that is no point")
    times = [moment(cut["ts"]) for cut in cuts if cut["ts"] is not None]
    if [place or 0 for place in places] != sorted(place or 0 for place in places) or times != sorted(times):
        found.append("the compactions are not in order")

    listed = {}
    for step in steps:
        listed.setdefault(step["tool"], []).append(step)
    if {tool["tool"]: tool["calls"] for tool in session["tools"]} != {name: len(of) for name, of in listed.items()}:
        found.append("the calls per tool are not those of the steps")
    for tool in session["tools"]:
        known = [step["context_tokens_estimate"] for step in listed.get(tool["tool"], [])]
        if tool["tokens_estimate"] is not None and tool["tokens_estimate"] != sum(value or 0 for value in known):
            found.append("a tool's tokens are not the sum over its steps")

    other = session["other_tokens_estimate"]
    parts = [session["start_tokens"], session["own_output_tokens"],
             *(tool["tokens_estimate"] for tool in session["tools"])]
    end = total([points[-1]["context_tokens"], points[-1]["output_tokens"]]) if points else None
    if cuts and other is not None:
        found.append("other_tokens_estimate is not null after a compaction")
    elif other is None and not cuts and not shrank(points) and None not in [*parts, end]:
        found.append("other_tokens_estimate is null without a cause")
    elif other is not None and (None in [*parts, end] or sum(parts) + other != end):
        found.append("the context parts do not add up")
    return found


def self_check(step_list, context):
    """The broken rules, as lines without any content; [] if there is none."""
    steps, reasons = step_list["steps"], step_list["incomplete_reasons"]
    session_ids, missing = step_list["session_ids"], step_list["missing_session_ids"]
    unknown = [step for step in steps if not step["fully_known"]]
    ids = [step["tool_use_id"] for step in steps]
    read = [session_id for session_id in session_ids if session_id not in missing]
    sessions = (context or {"sessions": []})["sessions"]
    rules = [
        (step_list["step_count"] == len(steps), "step_count is not the number of steps"),
        (step_list["not_fully_known_count"] == len(unknown), "not_fully_known_count is wrong"),
        ([step["n"] for step in steps] == list(range(1, len(steps) + 1)), "the steps are not numbered 1, 2, 3"),
        (len(ids) == len(set(ids)), "a tool_use_id appears twice"),
        (all(session_id in session_ids for session_id in missing), "a missing session is not in session_ids"),
        (all(step["session_id"] in read for step in steps), "a step belongs to a session that was not read"),
        (step_list["complete"] == (not reasons), "complete does not agree with incomplete_reasons"),
        (("step_not_fully_known" in reasons) == bool(unknown), "incomplete_reasons does not agree with the steps"),
        (("missing_transcript" in reasons) == bool(missing), "incomplete_reasons does not agree with the sessions"),
        (bool(session_ids) or "session_not_known" in reasons, "no session is named, but no reason says so"),
        (all(step["fully_known"] == (not step["unknown_reasons"]) for step in steps),
         "fully_known does not agree with unknown_reasons"),
        (all(reason in LIST_REASONS for reason in reasons), "an incomplete reason is no known code"),
        (all(CODE.fullmatch(reason) for step in steps for reason in step["unknown_reasons"]),
         "an unknown reason is no code"),
        (all(is_clean_target(step["target"]) for step in steps), "a target is not in its cleaned form"),
        (all(step["reply"] is None for step in steps if step["sidechain"]), "a subagent's step names a reply"),
        ([session["session_id"] for session in sessions] == read, "the context does not cover the sessions read"),
    ]
    found = [text for holds, text in rules if not holds]
    for session in sessions:
        own = [step for step in steps if step["session_id"] == session["session_id"] and not step["sidechain"]]
        found += [f"session {session['session_id']}: {text}" for text in check_session(session, own)]
    return found


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def add_options(parser):
    """The options that say what to read; check_source_registration.py has the same ones."""
    parser.add_argument("--session-id", required=True, action="append", dest="session_ids",
                        help="a session; repeat for several, in order")
    place = parser.add_mutually_exclusive_group()
    place.add_argument("--transcripts-dir", help="the folder that holds the transcripts")
    place.add_argument("--projects-root", default=str(Path.home() / ".claude" / "projects"),
                       help="look in every folder of this one; default ~/.claude/projects")
    parser.add_argument("--repo-root", default=str(REPO_ROOT), help="repo root; default: the repo holding this script")
    parser.add_argument("--watched-folder", action="append", default=[], metavar="DIR",
                        help="a folder outside the repo that the capture hook watched; repeatable")
    parser.add_argument("--json", action="store_true", help="print the result as JSON")


def run_from(args, parser, window_tokens=None, skill_shell_off=False):
    """The Run for parsed options; bad input ends the program with exit code 2."""
    for session_id in args.session_ids:
        if not SESSION_ID.fullmatch(session_id):
            parser.error("--session-id must be letters, digits and hyphens only")
    repo_root = Path(args.repo_root).resolve()
    place = Path(args.transcripts_dir or args.projects_root)
    if not place.is_dir():
        parser.error("the transcripts folder is not a directory")
    if not repo_root.is_dir():
        parser.error("--repo-root is not a directory")
    folders = [place] if args.transcripts_dir else sorted(path for path in place.iterdir() if path.is_dir())
    watched = {}
    for text in args.watched_folder:
        folder = Path(text).expanduser().resolve()
        if not folder.is_dir():
            parser.error("a --watched-folder is not a directory")
        if watched.setdefault(folder.name, folder) != folder:
            parser.error("two --watched-folder options have the same folder name")
    return build(list(dict.fromkeys(args.session_ids)), folders, repo_root, watched, window_tokens,
                 skill_shell_off=skill_shell_off)


def shown(value):
    return "not known" if value is None else str(value)


def summary_lines(step_list, context):
    steps = step_list["steps"]
    state = "complete" if step_list["complete"] else f"not complete ({', '.join(step_list['incomplete_reasons'])})"
    lines = [f"step list: {state}",
             f"steps: {len(steps)}, of which {step_list['not_fully_known_count']} not fully known",
             f"watched folders: {', '.join(step_list['watched_folders'] or []) or 'none or not known'}"]
    lines += [f"no transcript: session {session_id}" for session_id in step_list["missing_session_ids"]]
    counts = {}
    for step in steps:
        key = (step["tool"], step["result"])
        counts[key] = counts.get(key, 0) + 1
    lines += [f"  {tool}  {result}: {count}" for (tool, result), count in sorted(counts.items())]
    if step_list["not_fully_known_count"]:
        lines.append("not fully known:")
        lines += [f"  step {step['n']}  {step['tool']}  {step['result']}: {', '.join(step['unknown_reasons'])}"
                  for step in steps if not step["fully_known"]]
    for session in (context or {"sessions": []})["sessions"]:
        lines += [f"context of session {session['session_id']}: {len(session['points'])} replies, "
                  f"{len(session['compactions'])} compactions",
                  f"  start: {shown(session['start_tokens'])}",
                  f"  own output: {shown(session['own_output_tokens'])}"]
        lines += [f"  {tool['tool']} ({tool['calls']} calls): {shown(tool['tokens_estimate'])} (estimated)"
                  for tool in session["tools"]]
        lines.append(f"  other: {shown(session['other_tokens_estimate'])} (estimated)")
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="trace_steps.py",
        description="List every tool call of one or more sessions, and what filled their context.",
    )
    add_options(parser)
    parser.add_argument("--window-tokens", type=int, help="size of the model's context window in tokens")
    parser.add_argument("--skill-shell-off", action="store_true",
                        help="the settings of the sessions turn off shell commands in skills (disableSkillShellExecution)")
    args = parser.parse_args(argv)
    if args.window_tokens is not None and args.window_tokens < 1:
        parser.error("--window-tokens must be at least 1")
    run = run_from(args, parser, args.window_tokens, args.skill_shell_off)
    broken = self_check(run.step_list, run.context)
    if broken:
        for text in broken:
            print(f"self-check failed: {text}", file=sys.stderr)
        sys.exit(3)
    if args.json:
        print(json.dumps({"step_list": run.step_list, "context": run.context}))
    else:
        print("\n".join(summary_lines(run.step_list, run.context)))
    sys.exit(0 if run.step_list["complete"] else 1)


if __name__ == "__main__":
    main()
