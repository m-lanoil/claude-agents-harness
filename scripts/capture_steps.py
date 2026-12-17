#!/usr/bin/env python3
"""Record which files each shell command and each doc_render call of a session changes.

As a Claude Code hook (the hook's JSON input on stdin):
  python3 scripts/capture_steps.py --root <dir> [--root <dir> ...]
      [--optional-root <dir> ...] [--shared <dir or prefix*> ...]
      [--background-script <file>] [--excluded-commands [<pattern> ...]]
List the Bash calls (not the doc_render calls) of a session whose effect on files is not fully known:
  python3 scripts/capture_steps.py --check <transcript>
Standard library only. Runs from any working directory.
Exit codes: as a hook always 0; --check: 0 every call fully known, 1 not, 2 bad input.

Hook events and tools:
  PreToolUse, PostToolUse, PostToolUseFailure   Bash, Write, Edit, NotebookEdit, and where the
                                                session has them the tools of doc_render
  PostToolBatch                                 no matcher
Before a Bash command the folders named by --root are listed (no file is read). After it they
are listed again, the two lists are compared, and one JSON line is appended to
logs/steps/<session_id>.jsonl:
  tool_use_id, session_id, agent_id (null outside a subagent), started_at, ended_at
  result       succeeded, failed, refused (it did not run), or unknown (no after hook ran)
  capture      complete, or failed: the lists below may be wrong or incomplete
  errors       why capture failed: [{"code", "path" or "type"}]
  overlaps     calls that may have made some of the changes: they ran at the same time, or
               ("may_leave_process": true) started a process that may still have been running
  added, changed   [{"path", "type", "size", "sha256"}]; sha256 is null unless type is "file"
  deleted      [{"path"}]
  generated    one entry per generated folder (.venv, .git, ...) with counts
  uncredited   one entry per --shared folder with counts; another process may have made them
  outside_sandbox   whether the command ran outside the shell's lock (the sandbox); null if that
               is not certain, or if the command was refused or may not have run
  watched_folders   the folders that were compared; null if they were not
A doc_render call that succeeded gets a line of the same form with one more field, "tool". No folder
is compared for it: its result names the files it wrote, and they are hashed right after the call.
"added" has the page images or the backup, "changed" the recalculated workbook. capture is failed if
a file is not where the server writes, or cannot be hashed. Any other doc_render call gets no line.
Paths are relative to the repo root ("." is the repo itself), or start with the root's folder
name outside it. The command text, its output, file contents and the --excluded-commands patterns
are never written.

A change is seen only in the folders that are compared. A command that ran outside the lock can
have changed other files. Inside the lock, a folder that is writable but is no root has the same
gap: in orchestrator sessions that is the uv cache (~/.cache/uv), left out on purpose. The folder
logs/steps, which this hook writes itself, is never listed, whatever the roots are.

A file counts as changed if its type, permissions, size, inode, modification time or metadata
change time differs, so a command that only touches a file or changes its permissions counts.

--root must exist before or after each command, otherwise capture failed. --optional-root may
be missing. --shared names one folder, or with a "*" at the end every folder whose path starts
with the text before it. Each such folder is summarised under "uncredited".

Outside the lock: --excluded-commands says that the settings lock the shell strictly (no start
without the lock, no retry outside it) and lists every excludedCommands pattern that applies to
the session; no pattern after it means none. Without the option outside_sandbox is always null.
It is true for one plain command that matches a pattern as a whole, false if no pattern occurs in
the text, and null otherwise, because Claude Code keeps some calls inside despite a match. Quotes,
backslashes and repeated spaces are ignored in the search, so a pattern that is only quoted gives
null too.

Overlaps: while a Bash command is open, a second one of the same session is refused. Commands
of other sessions that use this hook are recorded as overlaps. A Write, Edit or NotebookEdit
call that ran at the same time is recorded as one if its target is among the changes. So is a
doc_render call if one of the changes lies where its server writes: the topic's build/render or
build/backup folder, the workbook that is recalculated, the .recalc_* folder beside it, or a
doc_render_* folder for temporary files. Such a call counts as running until its result shows that
it is over (doc_effect_known), because the server goes on after a timeout or an interrupt, but not
longer than OPEN_LIMIT.

Processes left behind: a command whose text has a sign of one (the "&" operator, nohup, setsid,
disown) gets capture "failed" with code "left_process", unless it was refused. The signs are
looked for in the text only, also inside quotes, so there are false alarms, and a process started
in another way is missed. Until the owner's next prompt, later commands of the session that have
changes list that command under "overlaps". The same goes for a command that was interrupted or
moved to the background.

--background-script names one script that changes no file, so a command that runs it may go to
the background and still be fully known. The whole command must be "python3 <absolute path of the
script>" with plain arguments: no quotes, operators, substitutions or second line.

A command whose after hook never ran is closed by PostToolBatch, or else by the next command
once the owner has sent a new prompt or OPEN_LIMIT has passed.

Open commands are kept in logs/steps/open/. Errors never stop a command: they give a record
with capture "failed" where one can be written, and a note to the user (systemMessage) that
names the error's type only.
"""
import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

# export_trace.py is imported inside run_check, so that the hook does not depend on it.

REPO_ROOT = Path(__file__).resolve().parent.parent
GENERATED = {".venv", "__pycache__", ".pytest_cache", ".git", "node_modules"}
# Longer than the 10 minutes a foreground command may take by default.
OPEN_LIMIT = timedelta(minutes=15)
SESSION_ID = r"[A-Za-z0-9-]{1,64}"
TOOL_USE_ID = r"[A-Za-z0-9_-]{1,128}"
COMMAND_TOOL = "Bash"
FILE_TOOLS = ("Write", "Edit", "NotebookEdit")
RENDER_TOOL = "mcp__doc_render__render_document"
RECALCULATE_TOOL = "mcp__doc_render__recalculate_spreadsheet"
DOC_TOOLS = (RENDER_TOOL, RECALCULATE_TOOL)
DOC_RESULT_KEYS = {RENDER_TOOL: ("pages", "truncated"), RECALCULATE_TOOL: ("formulas", "backup")}
# How the errors begin that servers/doc_render/server.py raises before it writes a file into output/.
DOC_STOPPED = (
    "Refused: ", "soffice is not installed", "pdftoppm is not installed", "soffice exceeded ",
    "pdftoppm exceeded ", "soffice failed: ", "pdftoppm failed: ", "LibreOffice produced no output",
)
# The exception: recalculate_spreadsheet can also raise this one after it wrote the backup.
DOC_TOO_LARGE = "Refused: the file is too large"
CHUNK = 1024 * 1024
# Text that would hide an "&" operator from BACKGROUND: an escaped character, as in "\>&", and the
# zsh number range, as in "<1-9>&".
HIDES_OPERATOR = re.compile(r"\\.|<\d*-\d*>", re.DOTALL)
# An "&" that is not part of && &> >& <& |&
BACKGROUND = re.compile(r"(?<![&|<>])&(?![&>])")
DETACHING_WORD = re.compile(r"\b(?:nohup|setsid|disown)\b")
PLAIN_CHARACTER = r"[A-Za-z0-9_@%+=:,./-]"
PLAIN_WORDS = re.compile(rf"{PLAIN_CHARACTER}+(?: {PLAIN_CHARACTER}+)*")
# One command whose arguments may be quoted, without anything that the shell would expand.
PLAIN_COMMAND = re.compile(
    rf"""{PLAIN_CHARACTER}+(?: (?:{PLAIN_CHARACTER}|'[^'\r\n]*'|"[^"$`\\!\r\n]*")+)*"""
)
# Plain commands that Claude Code can keep inside the lock although a pattern matches.
KEPT_INSIDE = re.compile(
    r"(?:sudo|eval|xargs|unshare|cd|pushd|popd|make|git (?:clone|init|worktree|bundle))(?: |$)|[^ ]*/"
)
# What the shell removes from a word: a line continuation, other backslashes, quotes, $' and $"
QUOTING = re.compile(r"\\\n|\\|\$?['\"]")
REFUSAL = (
    "Another shell command of this session is still open. The file changes of each shell command "
    "are recorded separately, so only one can run at a time. This command did not run. Wait for "
    "the open one to finish, then run this command again as the only tool call of a message."
)


class Skip(Exception):
    """The hook cannot do its work; the message is safe to show."""


def now():
    return datetime.now(timezone.utc)


def stamp(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def may_leave_process(command):
    """Whether a command's text has a sign that it leaves a process behind. A false alarm is
    acceptable, a missed "&" operator is not."""
    if not isinstance(command, str):
        return True
    return bool(DETACHING_WORD.search(command) or BACKGROUND.search(HIDES_OPERATOR.sub("x", command)))


def simplified(text):
    """Text without quotes, backslashes and repeated whitespace."""
    return " ".join(QUOTING.sub("", text).split())


def pattern_regex(pattern):
    """(regex, may_end) for an excludedCommands pattern. may_end: the pattern ends in " *", which
    also matches the command without arguments; the regex then leaves that ending out."""
    if pattern.endswith(":*"):
        pattern = pattern[:-2] + " *"
    may_end = pattern.endswith(" *") and pattern.count("*") == 1
    if may_end:
        pattern = pattern[:-2]
    return ".*".join(re.escape(part) for part in pattern.split("*")), may_end


def outside_lock(command, patterns):
    """Whether a command runs outside the lock: True, False, or None if that is not certain."""
    if patterns is None or not isinstance(command, str):
        return None
    plain = PLAIN_COMMAND.fullmatch(command) and not KEPT_INSIDE.match(command)
    text = simplified(command)
    uncertain = False
    for pattern in patterns:
        regex, may_end = pattern_regex(pattern)
        if plain and re.fullmatch(regex + ("(?: .*)?" if may_end else ""), command):
            return True
        regex, _ = pattern_regex(simplified(pattern))
        uncertain = uncertain or re.search(rf"(?<![\w-]){regex}(?![\w-])", text) is not None
    return None if uncertain else False


def runs_script(command, script):
    """Whether the whole command is python3 with this script and plain arguments."""
    if script is None or not isinstance(command, str) or not PLAIN_WORDS.fullmatch(command):
        return False
    words = command.split(" ")
    return (len(words) > 1 and words[0] == "python3" and Path(words[1]).is_absolute()
            and same_path(Path(words[1]), Path(script).expanduser()))


def content_text(content):
    """The text of a tool result: a string, or a list of content blocks."""
    if isinstance(content, str):
        return content
    parts = content if isinstance(content, list) else []
    return "".join(part["text"] for part in parts if isinstance(part, dict) and isinstance(part.get("text"), str))


def doc_result(tool, text):
    """What a doc_render call that succeeded returned; None for any other result text."""
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) and all(key in value for key in DOC_RESULT_KEYS[tool]) else None


def doc_effect_known(tool, text):
    """Whether the result text of a doc_render call shows that the call is over, and that it wrote
    either everything or no file into output/. Any other text, such as a timeout or an error that
    the server did not expect, leaves that open."""
    error = text[len("Error: "):] if text.startswith("Error: ") else text
    if error.startswith(DOC_STOPPED):
        return not (tool == RECALCULATE_TOOL and error.startswith(DOC_TOO_LARGE))
    return doc_result(tool, text) is not None


# ---------------------------------------------------------------------------
# Roots
# ---------------------------------------------------------------------------

def same_path(a, b):
    try:
        return a.samefile(b)
    except OSError:
        return False


def below(path, folder):
    """path relative to folder, or None if it is not inside. Folders are compared on disk, so
    another spelling of the same folder (letter case, links) is recognised."""
    for parent in (path, *path.parents):
        if same_path(parent, folder):
            return path.relative_to(parent).as_posix()
    return None


def join(label, name):
    """The recorded form of a path inside a folder. The repo root itself has the label "."."""
    return name if label == "." else f"{label}/{name}"


def doc_writes(tool, text, repo_root):
    """{"path", "places"} of a doc_render call on the file that text names: its path in the repo, and
    where the server writes (a * at the end makes a prefix). None if the server refuses the file."""
    inner = below((repo_root / text).resolve(), repo_root / "output")
    parts = inner.split("/") if inner else []
    if len(parts) < 3:  # not <area>/<topic>/<file>
        return None
    build = f"output/intermediate_outputs/{parts[1]}/build"
    path, folder = join("output", inner), join("output", "/".join(parts[:-1]))
    places = [f"{build}/render"] if tool == RENDER_TOOL else [f"{build}/backup", path, f"{folder}/.recalc_*"]
    return {"path": path, "places": places}


class Roots:
    def __init__(self, required, optional, shared, repo_root):
        self.steps = repo_root / "logs" / "steps"  # written by this hook, so never listed
        self.folders = {}  # label -> Path
        self.required = set()
        for text in [*required, *optional]:
            path = Path(text).expanduser().resolve()
            label = below(path, repo_root) or path.name
            if label in self.folders and not same_path(self.folders[label], path):
                raise Skip("two roots have the same name")
            self.folders[label] = path
            if text in required:
                self.required.add(label)
        if not self.required:
            raise Skip("no --root given")
        for label, path in self.folders.items():
            if "." in self.folders and below(path, repo_root) is None and (repo_root / label).exists():
                raise Skip("a root outside the repo has the name of something in the repo")
        paths = [Path(text).expanduser() for text in shared]
        paths = [str(path.parent.resolve() / path.name) for path in paths]
        self.shared_folders = {path for path in paths if not path.endswith("*")}
        self.shared_prefixes = tuple(path[:-1] for path in paths if path.endswith("*"))

    def is_shared(self, path):
        return path in self.shared_folders or path.startswith(self.shared_prefixes)

    def label(self, path):
        """The recorded form of a path inside a root, or None if it is in none."""
        path = path.resolve()
        for label, folder in self.folders.items():
            inner = below(path, folder)
            if inner is not None:
                return join(label, inner)
        return None


# ---------------------------------------------------------------------------
# Snapshots
# ---------------------------------------------------------------------------

def signature(kind, status):
    return [kind, status.st_mode, status.st_size, status.st_ino, status.st_mtime_ns, status.st_ctime_ns]


def kind_of(entry):
    if entry.is_symlink():
        return "link"
    return "file" if entry.is_file(follow_symlinks=False) else "other"


def take_snapshot(roots):
    """(snapshot, {label: path on disk}). The snapshot can be stored as JSON:
    files    {label: signature}
    groups   {folder label: {"kind": "generated" or "uncredited", "files": {label: signature}}}
    missing  labels of the roots that do not exist
    errors   what could not be listed
    """
    files, groups, missing, errors, paths = {}, {}, [], [], {}
    for root_label, root in roots.folders.items():
        if below(root, roots.steps) is not None:
            continue
        if not root.is_dir():
            missing.append(root_label)
            continue
        todo = [(str(root), root_label, None)]
        while todo:
            folder, label, group = todo.pop()
            try:
                with os.scandir(folder) as found:
                    entries = list(found)
            except (FileNotFoundError, NotADirectoryError):
                continue  # removed since its parent was listed
            except OSError:
                errors.append({"code": "unreadable", "path": label})
                continue
            for entry in entries:
                name = join(label, entry.name)
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name == "steps" and same_path(Path(entry.path), roots.steps):
                            continue
                        inner = group
                        if inner is None and roots.is_shared(entry.path):
                            inner = name
                            groups[name] = {"kind": "uncredited", "files": {}}
                        elif inner is None and entry.name in GENERATED:
                            inner = name
                            groups[name] = {"kind": "generated", "files": {}}
                        todo.append((entry.path, name, inner))
                        continue
                    found_signature = signature(kind_of(entry), entry.stat(follow_symlinks=False))
                except FileNotFoundError:
                    continue
                except OSError:
                    errors.append({"code": "unreadable", "path": name})
                    continue
                if group is None:
                    files[name] = found_signature
                    paths[name] = entry.path
                else:
                    groups[group]["files"][name] = found_signature
    # A --shared folder is not credited to the command, so it cannot make the record wrong.
    shared = [label for label, group in groups.items() if group["kind"] == "uncredited"]
    errors = [e for e in errors if not any(inside(e["path"], label) for label in shared)]
    return {"files": files, "groups": groups, "missing": missing, "errors": errors}, paths


def inside(label, folder):
    return label == folder or label.startswith(folder + "/")


def in_place(label, place):
    if place.endswith("*"):
        return label.startswith(place[:-1])
    return inside(label, place) or inside(place, label)


def may_have_made(call, touched):
    """Whether an overlapping call may have made one of the changes. touched: casefolded labels."""
    if "places" in call:
        places = [place.casefold() for place in call["places"]]
        return any("/doc_render_" in label or any(in_place(label, place) for place in places) for label in touched)
    target = call.get("path")
    return target is None or any(inside(target.casefold(), label) for label in touched)


def differences(before, after):
    """Sorted labels (added, changed, deleted)."""
    added = sorted(label for label in after if label not in before)
    changed = sorted(label for label in after if label in before and after[label] != before[label])
    deleted = sorted(label for label in before if label not in after)
    return added, changed, deleted


def group_changes(before, after, kind):
    entries = []
    for label in sorted({**before, **after}):
        old, new = before.get(label), after.get(label)
        if (new or old)["kind"] != kind:
            continue
        added, changed, deleted = differences((old or {"files": {}})["files"], (new or {"files": {}})["files"])
        if added or changed or deleted:
            entries.append({"path": label, "added": len(added), "changed": len(changed), "deleted": len(deleted)})
    return entries


def describe(label, found_signature, path, errors):
    """The record entry of an added or changed file. A file that cannot be read, or that changes
    while it is read, is added to errors."""
    entry = {"path": label, "type": found_signature[0], "size": found_signature[2], "sha256": None}
    if found_signature[0] != "file":
        return entry
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            while True:
                chunk = handle.read(CHUNK)
                if not chunk:
                    break
                digest.update(chunk)
        unchanged = signature("file", os.stat(path, follow_symlinks=False)) == found_signature
    except FileNotFoundError:
        unchanged = False
    except OSError:
        errors.append({"code": "unreadable", "path": label})
        return entry
    if unchanged:
        entry["sha256"] = digest.hexdigest()
    else:
        errors.append({"code": "still_changing", "path": label})
    return entry


def describe_written(text, place, repo_root, errors):
    """The record entry of a file that a doc_render call wrote, or None if text names no file in
    place, a label. What is wrong with the file is added to errors."""
    path = label = None
    if isinstance(text, str):
        path = Path(text)
        path = path.parent.resolve() / path.name
        label = below(path, repo_root)
    if label is None or not inside(label.casefold(), place.casefold()):
        errors.append({"code": "unexpected_path"})
        return None
    try:
        if path.is_file() and not path.is_symlink():
            return describe(label, signature("file", os.stat(path, follow_symlinks=False)), path, errors)
    except OSError:
        pass  # removed, or not readable
    errors.append({"code": "no_such_file", "path": label})
    return {"path": label, "type": None, "size": None, "sha256": None}


# ---------------------------------------------------------------------------
# State of open calls: logs/steps/open/<session_id>.<kind>...json
#   command     the session's open Bash command; created exclusively, so there is at most one
#   snapshot    the folders before that command, the overlaps known at its start, and the
#               earlier calls that may have left a process behind
#   file.<id>   an open Write, Edit or NotebookEdit call
#   doc.<id>    a doc_render call that may be running; ignored after OPEN_LIMIT, and left there if
#               its result never showed that it is over
#   note.<id>   a call that started while the session's command was open
#   left.<id>   a command that may have left a process behind; ignored after a new prompt, and
#               never removed
# A call first writes its own file and then looks for others. Of two calls that start
# together, at least one therefore sees the other.
# ---------------------------------------------------------------------------

def write_json(path, value):
    """Write a file so that a reader sees the old content or the new, never a part."""
    partial = path.with_name(path.name + ".tmp")
    partial.write_text(json.dumps(value, separators=(",", ":")), encoding="utf-8")
    os.replace(partial, path)


def read_json(path):
    """The object in a state file, {} if it is not complete yet, None if there is no file."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def reference(state):
    """How an overlapping call is named in a record, with the places that overlaps() needs."""
    named = {key: state.get(key) for key in ("session_id", "tool_use_id", "tool")}
    return {**named, **{key: state[key] for key in ("path", "places", "may_leave_process") if key in state}}


class Hook:
    """One hook call."""

    def __init__(self, payload, args, repo_root):
        self.payload = payload
        self.args = args
        self.repo_root = repo_root
        self.session = payload.get("session_id")
        if not isinstance(self.session, str) or not re.fullmatch(SESSION_ID, self.session):
            raise Skip("the hook input has no valid session_id")
        self.steps = repo_root / "logs" / "steps"  # also in Roots
        self.open = self.steps / "open"
        self.command_path = self.open / f"{self.session}.command.json"
        self.snapshot_path = self.open / f"{self.session}.snapshot.json"

    def roots(self):
        return Roots(self.args.root, self.args.optional_root, self.args.shared, self.repo_root)

    def call_id(self):
        call_id = self.payload.get("tool_use_id")
        if not isinstance(call_id, str) or not re.fullmatch(TOOL_USE_ID, call_id):
            raise Skip("the hook input has no valid tool_use_id")
        return call_id

    def state(self, **fields):
        return {"session_id": self.session, "tool_use_id": self.call_id(),
                "tool": self.payload.get("tool_name"), "agent_id": self.payload.get("agent_id"),
                "prompt_id": self.payload.get("prompt_id"), "started_at": stamp(now()), **fields}

    def of_another_prompt(self, state):
        """Whether a call of this session is known to belong to another prompt than this one."""
        old, new = state.get("prompt_id"), self.payload.get("prompt_id")
        return old is not None and new is not None and old != new

    def abandoned(self, path, state):
        """Whether the call of a state file can no longer be running."""
        own = state.get("session_id") == self.session and state.get("tool") not in DOC_TOOLS
        if own and self.of_another_prompt(state):  # the doc_render server does not stop with the prompt
            return True
        try:
            written = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        except FileNotFoundError:
            return True
        return now() - written > OPEN_LIMIT

    def others(self, pattern):
        """[(file, state)] of the calls in progress whose state file matches pattern."""
        found = []
        for path in sorted(self.open.glob(pattern)):
            state = read_json(path)
            if state is not None and not self.abandoned(path, state):
                found.append((path, state))
        return found

    def leave_note(self, command_path, command, mine):
        session = command_path.name.split(".")[0]
        note = {"for": command.get("tool_use_id"), **reference(mine)}
        write_json(self.open / f"{session}.note.{mine['tool_use_id']}.json", note)

    def tool_input(self):
        tool_input = self.payload.get("tool_input")
        return tool_input if isinstance(tool_input, dict) else {}

    def leaves_process(self):
        return may_leave_process(self.tool_input().get("command"))

    def outside_sandbox(self):
        if self.tool_input().get("dangerouslyDisableSandbox"):
            return None  # a strict lock ignores it, but this hook cannot see the lock
        return outside_lock(self.tool_input().get("command"), self.args.excluded_commands)

    def mark_left_process(self, state):
        self.open.mkdir(parents=True, exist_ok=True)
        path = self.open / f"{self.session}.left.{state['tool_use_id']}.json"
        write_json(path, {**state, "may_leave_process": True})

    def left_processes(self):
        """The earlier calls of this prompt that may have left a process behind."""
        states = [read_json(path) for path in sorted(self.open.glob(f"{self.session}.left.*.json"))]
        return [reference(state) for state in states if state is not None and not self.of_another_prompt(state)]

    def clear_command(self):
        """Remove the state of the session's open command. The command file goes last: until
        then no other command can start."""
        for path in self.open.glob(f"{self.session}.note.*.json"):
            path.unlink(missing_ok=True)
        self.snapshot_path.unlink(missing_ok=True)
        self.command_path.unlink(missing_ok=True)

    # -- records ------------------------------------------------------------

    def record(self, state, result, errors, **changes):
        if state.get("may_leave_process") and result != "refused":
            errors = [*errors, {"code": "left_process"}]
        line = {"tool_use_id": state["tool_use_id"], "session_id": self.session,
                "agent_id": state.get("agent_id"), "started_at": state.get("started_at"),
                "ended_at": stamp(now()), "result": result,
                "capture": "failed" if errors else "complete", "errors": errors,
                "overlaps": [], "added": [], "changed": [], "deleted": [], "generated": [],
                "uncredited": [],
                "outside_sandbox": state.get("outside_sandbox") if result in ("succeeded", "failed") else None,
                "watched_folders": None, **changes}
        self.steps.mkdir(parents=True, exist_ok=True)
        # One unbuffered write in append mode, so lines of parallel hooks do not mix.
        with open(self.steps / f"{self.session}.jsonl", "ab", buffering=0) as handle:
            handle.write((json.dumps(line) + "\n").encode("utf-8"))

    # -- before a call ------------------------------------------------------

    def before_command(self):
        mine = self.state(outside_sandbox=self.outside_sandbox())
        if self.leaves_process():
            mine["may_leave_process"] = True
        self.open.mkdir(parents=True, exist_ok=True)
        overlaps = []
        while True:
            try:
                with open(self.command_path, "x", encoding="utf-8") as handle:
                    handle.write(json.dumps(mine))
                break
            except FileExistsError:
                current = read_json(self.command_path)
            if current is None:
                continue  # closed in the meantime
            if current.get("tool_use_id") != mine["tool_use_id"]:
                if not self.abandoned(self.command_path, current):
                    self.record(mine, "refused", [])
                    return REFUSAL
                overlaps.append(reference(current))
                if isinstance(current.get("tool_use_id"), str):
                    self.record(current, "unknown", [{"code": "not_closed"}])
            self.clear_command()

        earlier = self.left_processes()
        if "may_leave_process" in mine:
            self.mark_left_process(mine)
        for path, state in self.others("*.command.json"):
            if path != self.command_path:
                overlaps.append(reference(state))
                self.leave_note(path, state, mine)
        overlaps += [reference(state) for kind in ("file", "doc") for _, state in self.others(f"*.{kind}.*.json")]
        snapshot, _ = take_snapshot(self.roots())
        write_json(self.snapshot_path, {"tool_use_id": mine["tool_use_id"], "overlaps": overlaps,
                                        "earlier": earlier, **snapshot})
        return None

    def before_file_tool(self):
        target = self.tool_input().get("file_path")
        label = None  # an unknown target may be any of the changes
        if isinstance(target, str):
            label = self.roots().label(Path(target))
            if label is None:
                return
        self.open_call("file", path=label)

    def before_doc_tool(self, tool):
        target = self.tool_input().get("file_path")
        writes = doc_writes(tool, target, self.repo_root) if isinstance(target, str) else {"path": None}
        if writes is not None:
            self.open_call("doc", **writes)

    def open_call(self, kind, **fields):
        """Note a call that is no command as open, also for the commands that are open now."""
        mine = self.state(**fields)
        self.open.mkdir(parents=True, exist_ok=True)
        write_json(self.open / f"{self.session}.{kind}.{mine['tool_use_id']}.json", mine)
        for path, state in self.others("*.command.json"):
            self.leave_note(path, state, mine)

    # -- after a call -------------------------------------------------------

    def after_file_tool(self, call_id):
        (self.open / f"{self.session}.file.{call_id}.json").unlink(missing_ok=True)

    def after_doc_tool(self, tool, call_id, content):
        text = content_text(content)
        if not doc_effect_known(tool, text):
            return
        path = self.open / f"{self.session}.doc.{call_id}.json"
        state = read_json(path)
        try:
            path.unlink()  # before the files are read, so that it is no overlap of a later command
        except FileNotFoundError:
            return  # the hook of the other event has closed the call, or no before hook ran
        returned = doc_result(tool, text)
        if state and returned is not None:
            self.record_doc_call(tool, state, returned)

    def record_doc_call(self, tool, state, returned):
        target, errors = state.get("path"), []
        if target is None:
            self.record(state, "succeeded", [{"code": "unknown_target"}], tool=tool)
            return
        place = state["places"][0]  # the folder of the images or of the backup, see doc_writes()
        if tool == RENDER_TOOL:
            pages = returned["pages"]
            written = {"added": [(page, place) for page in (pages if isinstance(pages, list) else [None])], "changed": []}
        else:
            written = {"added": [(returned["backup"], place)], "changed": [(str(self.repo_root / target), target)]}
        entries = {key: [describe_written(text, where, self.repo_root, errors) for text, where in files]
                   for key, files in written.items()}
        self.record(state, "succeeded", errors, tool=tool,
                    **{key: [entry for entry in found if entry] for key, found in entries.items()})

    def overlaps(self, call_id, known, touched):
        """The overlaps to record: the calls that may have made one of the changes."""
        for path in sorted(self.open.glob(f"{self.session}.note.*.json")):
            note = read_json(path)
            if note and note.get("for") in (None, call_id):
                known = [*known, reference(note)]
        touched = [label.casefold() for label in touched]
        kept = []
        for other in known:
            named = {key: value for key, value in other.items() if key != "places"}
            if may_have_made(other, touched) and named not in kept:
                kept.append(named)
        return kept

    def after_command(self, call_id, result, errors):
        """Compare and record. result "unknown" means that no after hook ran for the command."""
        command, before = read_json(self.command_path), read_json(self.snapshot_path)
        if command is None or command.get("tool_use_id") != call_id:
            self.record({"tool_use_id": call_id, "agent_id": self.payload.get("agent_id"),
                         "may_leave_process": self.leaves_process(),
                         "outside_sandbox": self.outside_sandbox()}, result, [*errors, {"code": "no_snapshot"}])
            return
        try:
            if before is None or before.get("tool_use_id") != call_id:
                self.record(command, result, [*errors, {"code": "no_snapshot"}])
                return
            roots = self.roots()
            after, paths = take_snapshot(roots)
            errors = [*errors, *before["errors"], *(e for e in after["errors"] if e not in before["errors"])]
            errors += [{"code": "root_missing", "path": label} for label in after["missing"]
                       if label in roots.required and label in before["missing"]]
            added, changed, deleted = differences(before["files"], after["files"])
            generated = group_changes(before["groups"], after["groups"], "generated")
            touched = [*added, *changed, *deleted, *(entry["path"] for entry in generated)]
            if result == "unknown" and touched:
                errors.append({"code": "no_after_hook"})
            changes = {
                "added": [describe(label, after["files"][label], paths[label], errors) for label in added],
                "changed": [describe(label, after["files"][label], paths[label], errors) for label in changed],
                "deleted": [{"path": label} for label in deleted],
                "generated": generated,
                "uncredited": group_changes(before["groups"], after["groups"], "uncredited"),
                "watched_folders": list(roots.folders),
            }
            # Read last: a call that starts after this point cannot have changed what was compared.
            known = [*before["overlaps"], *(before["earlier"] if touched else [])]
            overlaps = self.overlaps(call_id, known, touched)
            self.record(command, result, errors, overlaps=overlaps, **changes)
        except Exception as exc:
            self.record(command, result, [*errors, {"code": "error", "type": type(exc).__name__}])
            raise
        finally:
            self.clear_command()

    def after_batch(self):
        """Close the calls of a finished batch for which no after hook ran."""
        calls = self.payload.get("tool_calls")
        ids = {call.get("tool_use_id") for call in calls if isinstance(call, dict)} if isinstance(calls, list) else set()
        for path in self.open.glob(f"{self.session}.file.*.json"):
            if path.name.split(".")[2] in ids:
                path.unlink(missing_ok=True)
        command = read_json(self.command_path)
        if command and command.get("tool_use_id") in ids:
            self.after_command(command["tool_use_id"], "unknown", [])
        for call in calls if ids else []:
            call_id = call.get("tool_use_id") if isinstance(call, dict) else None
            if isinstance(call_id, str) and re.fullmatch(TOOL_USE_ID, call_id) and call.get("tool_name") in DOC_TOOLS:
                self.after_doc_tool(call["tool_name"], call_id, call.get("tool_response"))

    # -- dispatch -----------------------------------------------------------

    def outcome(self):
        """(result, errors) of a Bash call from its after hook."""
        failed = self.payload.get("hook_event_name") == "PostToolUseFailure"
        response = self.payload.get("tool_response")
        errors = []
        interrupted = self.payload.get("is_interrupt") is True
        background = self.tool_input().get("run_in_background") is True
        if isinstance(response, dict):
            interrupted = interrupted or response.get("interrupted") is True
            background = background or any(key.startswith("background") and value for key, value in response.items())
        if interrupted:
            errors.append({"code": "interrupted"})
        if background and not runs_script(self.tool_input().get("command"), self.args.background_script):
            errors.append({"code": "background"})
        # After a failed call, PostToolUse gets the error text instead of an object.
        return ("failed" if failed or isinstance(response, str) else "succeeded"), errors

    def run(self):
        """Handle the event; the reason if the call is refused, else None."""
        event, tool = self.payload.get("hook_event_name"), self.payload.get("tool_name")
        if event == "PostToolBatch":
            self.after_batch()
        elif event == "PreToolUse" and tool == COMMAND_TOOL:
            return self.before_command()
        elif event == "PreToolUse" and tool in FILE_TOOLS:
            self.before_file_tool()
        elif event == "PreToolUse" and tool in DOC_TOOLS:
            self.before_doc_tool(tool)
        elif event in ("PostToolUse", "PostToolUseFailure") and tool == COMMAND_TOOL:
            result, errors = self.outcome()
            if errors or self.leaves_process():  # interrupted and background: it may still run
                self.mark_left_process(self.state())
            self.after_command(self.call_id(), result, errors)
        elif event in ("PostToolUse", "PostToolUseFailure") and tool in FILE_TOOLS:
            self.after_file_tool(self.call_id())
        elif event in ("PostToolUse", "PostToolUseFailure") and tool in DOC_TOOLS:
            field = "tool_response" if event == "PostToolUse" else "error"
            self.after_doc_tool(tool, self.call_id(), self.payload.get(field))
        return None


def leave_alone(note):
    """Let the tool call go on, with a note to the user."""
    print(json.dumps({"systemMessage": f"Step capture failed: {note}"}))
    sys.exit(0)


def run_hook(args, repo_root):
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if not isinstance(payload, dict):
            raise Skip("the hook input is not a JSON object")
        refusal = Hook(payload, args, repo_root).run()
    except Skip as exc:
        leave_alone(str(exc))
    except Exception as exc:
        leave_alone(type(exc).__name__)
    if refusal is not None:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": refusal}}))
    sys.exit(0)


# ---------------------------------------------------------------------------
# Coverage check
# ---------------------------------------------------------------------------

def problems(records):
    """Why the effect of a Bash call with these records is not fully known; [] if it is."""
    if not records:
        return ["no record"]
    found = ["more than one record"] if len(records) > 1 else []
    for record in records:
        if record.get("capture") != "complete":
            errors = record.get("errors")
            codes = sorted({str(e.get("code")) for e in errors if isinstance(e, dict)}) if isinstance(errors, list) else []
            found.append(f"capture failed ({', '.join(codes) or 'no reason given'})")
        if record.get("overlaps"):
            found.append("overlapping")
    return found


def bash_calls(rows):
    """The ids of the Bash calls in transcript rows, main chain and side chain."""
    ids = []
    for _, line in rows:
        message = line.get("message")
        content = message.get("content") if line.get("type") == "assistant" and isinstance(message, dict) else None
        for block in content if isinstance(content, list) else []:
            if (isinstance(block, dict) and block.get("type") == "tool_use"
                    and block.get("name") == COMMAND_TOOL and block.get("id") not in ids):
                ids.append(block.get("id"))
    return ids


def read_records(path):
    """({tool_use_id: [record]}, count of lines that are not a record)."""
    records, bad = {}, 0
    if not path.is_file():
        return records, bad
    for line in path.read_text(encoding="utf-8").split("\n"):
        if not line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            record = None
        if isinstance(record, dict) and isinstance(record.get("tool_use_id"), str):
            records.setdefault(record["tool_use_id"], []).append(record)
        else:
            bad += 1
    return records, bad


def run_check(transcript, parser, repo_root):
    from export_trace import read_transcript

    # Claude Code keeps the side chain of a subagent in its own file.
    subagents = transcript.parent / transcript.stem / "subagents"
    rows, bad_lines = [], 0
    try:
        for path in [transcript, *sorted(subagents.glob("*.jsonl"))]:
            found, bad = read_transcript(path)
            rows += found
            bad_lines += bad
    except (OSError, UnicodeDecodeError) as exc:
        parser.error(f"cannot read the transcript ({type(exc).__name__})")
    if not rows:
        parser.error("the transcript holds no JSON lines")

    sessions = {line.get("sessionId") for _, line in rows} | {transcript.stem}
    records, bad_records = {}, 0
    for session in sorted(s for s in sessions if isinstance(s, str) and re.fullmatch(SESSION_ID, s)):
        try:
            found, bad = read_records(repo_root / "logs" / "steps" / f"{session}.jsonl")
        except (OSError, UnicodeDecodeError) as exc:
            parser.error(f"cannot read the step records ({type(exc).__name__})")
        bad_records += bad
        for call_id, items in found.items():
            records.setdefault(call_id, []).extend(items)

    calls = bash_calls(rows)
    unknown = 0
    for call_id in calls:
        reasons = problems(records.get(call_id, []))
        if reasons:
            unknown += 1
            print(f"{call_id}\t{'; '.join(reasons)}")
    if bad_lines:
        print(f"{bad_lines} transcript line(s) are not JSON objects and may hold calls")
    if bad_records:
        print(f"{bad_records} step record line(s) cannot be read")
    uncredited = sum(1 for call_id in calls if any(r.get("uncredited") for r in records.get(call_id, [])))
    if uncredited:
        print(f"note: shared folders changed during {uncredited} call(s); those changes are not credited")
    print(f"{len(calls)} Bash call(s), {len(calls) - unknown} fully known, {unknown} not")
    sys.exit(1 if unknown or bad_lines or bad_records else 0)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(
        prog="capture_steps.py",
        description="Hook: record the files each shell command adds, changes or deletes. With --check: "
                    "list the Bash calls of a session whose effect is not fully known.",
    )
    parser.add_argument("--root", action="append", default=[], help="folder to compare; repeatable")
    parser.add_argument("--optional-root", action="append", default=[],
                        help="like --root, but it may be missing; repeatable")
    parser.add_argument("--shared", action="append", default=[], metavar="DIR",
                        help="folder other processes write to; counted, not credited; a * at the end "
                             "makes it a prefix; repeatable")
    parser.add_argument("--background-script", metavar="FILE",
                        help="script that changes no file; a plain python3 command that runs it may go to "
                             "the background")
    parser.add_argument("--excluded-commands", nargs="*", metavar="PATTERN",
                        help="the shell's lock is strict, and these are all its excludedCommands patterns; "
                             "put this option last")
    parser.add_argument("--check", metavar="TRANSCRIPT", help="the session's transcript (.jsonl)")
    parser.add_argument("--repo-root", default=str(REPO_ROOT), help="repo root; default: the repo holding this script")
    return parser


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        # argparse exits 2 on a bad argument, which would refuse every tool call.
        if any(a in ("-h", "--help") or a.startswith("--check") for a in argv):
            raise
        leave_alone("unexpected arguments")
    repo_root = Path(args.repo_root).resolve()
    if args.check is not None:
        run_check(Path(args.check).expanduser(), parser, repo_root)
    run_hook(args, repo_root)


if __name__ == "__main__":
    main()
