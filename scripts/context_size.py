#!/usr/bin/env python3
"""Save the compactions found in local transcripts, and print a session's context size.

Usage: python3 scripts/context_size.py [--session-id <id>]
           [--projects-root <dir>] [--repo-root <dir>]
Standard library only. Runs from any working directory.
Exit codes: 0 size printed, 2 bad invocation, 3 the session or its size was not found (no size
is printed), 4 size printed, but the saved compactions could not be read or written.

Saving: every <project folder>/<session id>.jsonl under --projects-root (default
~/.claude/projects) is searched for compactions. The ones not yet saved are appended to
logs/compactions.jsonl, one JSON object per line: ts, session_id, model (of the last reply
before it), trigger, tokens_before, tokens_after (the marker's own figures). Saved lines are
never changed or removed, so they outlive their transcript. Two runs at the same moment can save
a compaction twice. Subagent transcripts (<session id>/subagents/) are left out.

Size: the tokens the model read for the session's last main-chain reply (input + cache read +
cache creation). It does not count what was added after that reply, and the transcript can lag
behind the session. If the session was compacted after its last reply, the size is not known
until the next one. The session is --session-id, or else the one in CLAUDE_CODE_SESSION_ID. If
its transcript is in several project folders, the one modified last is read.

The size is printed next to the smallest saved automatic compaction of the same model. That is
an observation and not a fixed point: sessions of that model can grow past it.

No message text and no file path is printed or saved.
"""
import argparse
import json
import os
import sys
from pathlib import Path

from summarize_transcripts import (
    COMPACTION_SUBTYPE, SESSION_ID, UNRECOGNISED, compactions, main_replies, read_jsonl,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SAVED_PATH = Path("logs") / "compactions.jsonl"
SESSION_VARIABLE = "CLAUDE_CODE_SESSION_ID"
SAVED_FIELDS = ("ts", "session_id", "model", "trigger", "tokens_before", "tokens_after")
# What makes two saved entries the same compaction.
KEY_FIELDS = ("session_id", "ts", "tokens_before")
AUTOMATIC = "auto"


class NotFound(Exception):
    """The session or its size cannot be found; the message is safe to show."""


def note(text):
    print(f"note: {text}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Saved compactions
# ---------------------------------------------------------------------------

def scan(projects_root):
    """({session id: [transcript paths]}, saved-form entries found, files that could not be read)"""
    transcripts, found, unreadable = {}, [], 0
    root = Path(projects_root)
    for path in sorted(root.glob("*/*.jsonl")) if root.is_dir() else []:
        session_id = path.stem
        if not SESSION_ID.fullmatch(session_id):
            continue
        transcripts.setdefault(session_id, []).append(path)
        try:
            # Most transcripts have no compaction; parsing only the others keeps the scan fast.
            if COMPACTION_SUBTYPE not in path.read_text(encoding="utf-8"):
                continue
            rows, _ = read_jsonl(path)
        except (OSError, UnicodeDecodeError):
            unreadable += 1
            continue
        for compaction in compactions(rows):
            entry = {"session_id": session_id, **compaction}
            found.append({field: entry[field] for field in SAVED_FIELDS})
    return transcripts, found, unreadable


def entry_key(entry):
    return json.dumps([entry.get(field) for field in KEY_FIELDS])


def save_new(path, found):
    """Append the entries of found that path does not hold yet. Returns (all entries, number added)."""
    saved, bad = read_jsonl(path) if path.is_file() else ([], 0)
    if bad:
        note(f"{bad} saved line(s) not a JSON object, skipped")
    seen, new = {entry_key(entry) for entry in saved}, []
    for entry in sorted(found, key=lambda e: e["ts"] or ""):
        if entry_key(entry) not in seen:
            seen.add(entry_key(entry))
            new.append(entry)
    if new:
        # A line left unfinished by an interrupted run must not swallow the first new one.
        existing = path.read_text(encoding="utf-8") if path.is_file() else ""
        separator = "\n" if existing and not existing.endswith("\n") else ""
        with path.open("a", encoding="utf-8") as handle:
            handle.write(separator + "".join(json.dumps(entry) + "\n" for entry in new))
    return saved + new, len(new)


def smallest_automatic(saved, model):
    """The saved automatic compaction of model with the smallest tokens_before, or None."""
    if model in (None, UNRECOGNISED):
        return None
    same = [entry for entry in saved
            if entry.get("model") == model and entry.get("trigger") == AUTOMATIC
            and isinstance(entry.get("tokens_before"), int)]
    return min(same, key=lambda entry: entry["tokens_before"], default=None)


# ---------------------------------------------------------------------------
# Current size
# ---------------------------------------------------------------------------

def chosen_session(option):
    session_id = option or os.environ.get(SESSION_VARIABLE)
    if not session_id:
        raise NotFound(f"no session: {SESSION_VARIABLE} is not set; pass --session-id")
    if not SESSION_ID.fullmatch(session_id):
        raise NotFound(f"no session: {SESSION_VARIABLE} does not hold a session id")
    return session_id


def last_reply(session_id, transcripts):
    """The last main-chain reply of the session, with a known size; raise NotFound otherwise."""
    paths = transcripts.get(session_id)
    if not paths:
        raise NotFound(f"session {session_id}: no transcript found")
    try:
        rows, _ = read_jsonl(max(paths, key=lambda path: path.stat().st_mtime_ns))
    except (OSError, UnicodeDecodeError) as exc:
        raise NotFound(f"session {session_id}: the transcript could not be read ({type(exc).__name__})") from None
    replies, cuts = main_replies(rows), compactions(rows)
    if not replies:
        raise NotFound(f"session {session_id}: no model reply yet, so its size is not known")
    if cuts and cuts[-1]["after_reply"] == replies[-1]["n"]:
        raise NotFound(f"session {session_id}: compacted after its last reply; "
                       "its size is not known until the next one")
    if replies[-1]["context_tokens"] is None:
        raise NotFound(f"session {session_id}: the last reply reports no size")
    return replies[-1]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(
        prog="context_size.py",
        description="Save the compactions found in local transcripts and print a session's context size.",
    )
    parser.add_argument("--session-id", help=f"the session to size; default: {SESSION_VARIABLE}")
    parser.add_argument("--projects-root", default=str(Path.home() / ".claude" / "projects"),
                        help="Claude Code projects folder; default ~/.claude/projects")
    parser.add_argument("--repo-root", default=str(REPO_ROOT), help="repo root; default: the repo holding this script")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.session_id is not None and not SESSION_ID.fullmatch(args.session_id):
        parser.error("--session-id must be letters, digits and hyphens only")

    transcripts, found, unreadable = scan(args.projects_root)
    if unreadable:
        note(f"{unreadable} transcript(s) could not be read")
    saved = None
    try:
        saved, added = save_new(Path(args.repo_root) / SAVED_PATH, found)
        print(f"compactions: {added} newly saved, {len(saved)} saved in total")
    except (OSError, UnicodeDecodeError) as exc:
        note(f"the saved compactions could not be read or written ({type(exc).__name__})")

    try:
        session_id = chosen_session(args.session_id)
        reply = last_reply(session_id, transcripts)
    except NotFound as exc:
        print(f"context_size.py: {exc}", file=sys.stderr)
        sys.exit(3)

    model = reply["model"] or "unknown"
    print(f"session: {session_id}")
    print(f"model: {model}")
    print(f"context size at the last reply: {reply['context_tokens']} tokens")
    if saved is None:
        print("smallest automatic compaction of this model: not looked up")
        sys.exit(4)
    smallest = smallest_automatic(saved, reply["model"])
    if smallest is None:
        print("smallest automatic compaction of this model: none known")
    else:
        print(f"smallest automatic compaction of this model: at {smallest['tokens_before']} tokens "
              "(an observation; sessions can grow past it)")
    sys.exit(0)


if __name__ == "__main__":
    main()
