#!/usr/bin/env python3
"""Clean trace data so it can leave this machine.

Usage: python3 clean_trace.py <input> --kind transcript|event|text --repo-root <dir>
                              [--denylist <file>]
Writes the cleaned input to stdout: JSONL for transcript and event, the text for text.
Exit codes: 0 cleaned, 2 bad invocation.

--kind transcript keeps an allowlist of metadata per Claude Code transcript line: ids,
timestamps, versions, models, token counts, tool names and ids, permission decisions,
cost totals. Message text, thinking, tool inputs, tool results and every field not on the
allowlist are dropped, so a field added by a later Claude Code version is dropped too.
--kind event keeps every field of a trace event.
--kind text cleans a plain-text file (a brief, a report, a hop record) as one string and
otherwise keeps it as it is, line endings included. The file must be UTF-8.

Every kind then, at any depth (text: the whole text):
- drop the keys accountUuid, organizationUuid and cwd;
- rewrite a file:// URL with an absolute path as the repo-relative path if it is under
  --repo-root ("file://<root>/a/b" -> "a/b"), else as <redacted-path>;
- rewrite paths under --repo-root as repo-relative ("<root>/a/b" -> "a/b", "<root>" -> ".");
- replace any other absolute path or "~/" path with <redacted-path>; an absolute path also
  when it follows ":" ("host:/a") or "://" ("vscode:///a"), a "~/" path also when it follows
  a word character, "/" or ":" ("x/~/a", "host:~/a");
- replace the home directory or --repo-root (any case) with <redacted-path> wherever it still
  appears, e.g. after a word character or "/" ("x<home>/a" -> "x<redacted-path>");
- replace the home directory's Claude Code projects-folder name ("-Users-<user>-...", any
  case) with <redacted-path>;
- replace each name in --denylist, and the user name (the last part of the home directory), with
  <redacted-name> (whole word, any case). The user name needs no denylist.
URLs other than file://, relative paths and other text are kept.
The denylist is a local text file, one name per line; blank lines and lines starting
with "#" are ignored. No denylist ships with this script.

A JSONL line that is not valid JSON is dropped and reported on stderr by line number only.
JSONL lines end at \n, \r\n or \r only, so a raw U+2028 inside a JSON string stays in its line.
"""
import argparse
import json
import re
import sys
from pathlib import Path

DROP_KEYS = frozenset({"accountUuid", "organizationUuid", "cwd"})
REDACTED_PATH = "<redacted-path>"
REDACTED_NAME = "<redacted-name>"

# What a path runs over: everything up to whitespace, a quote or closing punctuation.
PATH_TAIL = r"[^\s\"'<>|`)\]},;]*"
# An absolute or home path: "/" not preceded by a word character, "/", ".", "~" or "-" and
# followed by a path character (so URLs and relative paths are left alone: the first "/" of
# "scheme://" is followed by "/", the second follows "/"; "host:/a" is a path), or the third
# "/" of "scheme:///a" (a URL with a host has none there), or "~/" not preceded by ".", "~"
# or "-". export_trace.py's leftover check uses this same pattern.
ABS_PATH = re.compile(
    r"(?:(?:(?<![\w/.~-])|(?<=://))/(?=[\w.-])|(?<![.~-])~/)" + PATH_TAIL)
# A file URL with an absolute path (file:///a, file://localhost/a, file:/a); group 1 is the path.
FILE_URL = re.compile(r"(?<![\w.+-])file:(?://(?:localhost)?)?(?=/[\w.-])(" + PATH_TAIL + ")",
                      re.IGNORECASE)
# A JSONL line end. str.splitlines also splits at U+2028, U+2029, U+0085 and other
# characters that may sit raw inside a JSON string.
LINE_END = re.compile(r"\r\n|\r|\n")
# The character rule of Claude Code's projects-folder names, as hop_close.slug applies it.
SLUG_CHARS = re.compile(r"[^A-Za-z0-9]")

LINE_KEYS = (
    "type",
    "subtype",
    "uuid",
    "parentUuid",
    "sessionId",
    "timestamp",
    "version",
    "entrypoint",
    "isSidechain",
    "isMeta",
    "requestId",
    "requestedModel",
    "effort",
    "attributionMcpServer",
    "attributionMcpTool",
    "sandboxed",
    "durationMs",
    "messageCount",
)
MESSAGE_KEYS = ("id", "model", "role", "type", "stop_reason")
USAGE_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)
PERMISSION_KEYS = ("decision", "source", "reasonType")
COST_KEYS = ("totalCostUSD", "totalDuration", "totalAPIDuration")
MODEL_USAGE_KEYS = (
    "inputTokens",
    "outputTokens",
    "cacheReadInputTokens",
    "cacheCreationInputTokens",
    "costUSD",
)


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def split_lines(text):
    """The lines of text, split at \\n, \\r\\n or \\r only; a final line end adds no line."""
    lines = LINE_END.split(text)
    if lines[-1] == "":
        lines.pop()
    return lines


def load_denylist(path):
    """Return the names in a denylist file: one per line, blank and '#' lines ignored."""
    names = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        name = line.strip()
        if name and not name.startswith("#"):
            names.append(name)
    return names


def project_slug(path):
    """The Claude Code projects-folder name of a directory ("/Users/me/x" -> "-Users-me-x")."""
    return SLUG_CHARS.sub("-", str(path))


def absolute_forms(path):
    """The path as given and resolved, absolute and not "/" only, longest first."""
    forms = {str(path), str(path.resolve())}
    return sorted((f for f in forms if Path(f).is_absolute() and f != "/"), key=len, reverse=True)


def alternatives(texts):
    return "(?:" + "|".join(re.escape(t) for t in texts) + ")"


class Cleaner:
    """Rewrites strings and drops identifying keys in any JSON value.

    home defaults to the current user's home directory. Its last part is redacted like a name."""

    def __init__(self, repo_root, names=(), home=None):
        roots = absolute_forms(Path(repo_root))
        homes = absolute_forms(Path(home) if home is not None else Path.home())
        self._root = re.compile(
            r"(?<![\w./~-])" + alternatives(roots) + r"(?:/|(?![\w.-]))"
        ) if roots else None
        self._under_root = re.compile(alternatives(roots) + r"(?:/(.*))?") if roots else None
        known = sorted(set(roots) | set(homes), key=len, reverse=True)
        self._known = re.compile(
            alternatives(known) + r"(?![\w.-])" + PATH_TAIL, re.IGNORECASE
        ) if known else None
        slugs = sorted({project_slug(h) for h in homes}, key=len, reverse=True)
        self._slugs = re.compile(
            alternatives(slugs) + r"(?![A-Za-z0-9])[A-Za-z0-9-]*", re.IGNORECASE
        ) if slugs else None
        names = sorted({n for n in [*names, *(Path(h).name for h in homes)] if n}, key=len, reverse=True)
        self._names = re.compile(
            r"(?<!\w)(?:" + "|".join(re.escape(n) for n in names) + r")(?!\w)",
            re.IGNORECASE,
        ) if names else None

    def has_name(self, value):
        """Whether value still holds a denylisted name or the user name (whole word, any case)."""
        return self._names is not None and self._names.search(value) is not None

    def redact_names(self, value):
        return value if self._names is None else self._names.sub(REDACTED_NAME, value)

    def has_other_path(self, value):
        """Whether value still holds a path form that ABS_PATH does not find: a file URL with
        an absolute path, the home directory or repo root, or the home's projects-folder name."""
        return any(p is not None and p.search(value) is not None
                   for p in (FILE_URL, self._known, self._slugs))

    def _file_url(self, match):
        under = self._under_root.fullmatch(match.group(1)) if self._under_root is not None else None
        if under is None:
            return REDACTED_PATH
        return under.group(1) or "."

    def text(self, value):
        value = FILE_URL.sub(self._file_url, value)
        if self._root is not None:
            value = self._root.sub(lambda m: "" if m.group(0).endswith("/") else ".", value)
        value = ABS_PATH.sub(REDACTED_PATH, value)
        if self._known is not None:
            value = self._known.sub(REDACTED_PATH, value)
        if self._slugs is not None:
            value = self._slugs.sub(REDACTED_PATH, value)
        return self.redact_names(value)

    def value(self, value):
        if isinstance(value, dict):
            return {
                self.text(key) if isinstance(key, str) else key: self.value(item)
                for key, item in value.items()
                if key not in DROP_KEYS
            }
        if isinstance(value, list):
            return [self.value(item) for item in value]
        if isinstance(value, str):
            return self.text(value)
        return value


def clean_block(block):
    """A content block reduced to its type, plus name and id for tool_use and tool_result."""
    if not isinstance(block, dict):
        return {"type": "unknown"}
    kind = block.get("type")
    out = {"type": kind}
    if kind == "tool_use":
        for key in ("id", "name"):
            if key in block:
                out[key] = block[key]
    elif kind == "tool_result":
        for key in ("tool_use_id", "is_error"):
            if key in block:
                out[key] = block[key]
    return out


def clean_message(message):
    out = {key: message[key] for key in MESSAGE_KEYS if key in message}
    usage = message.get("usage")
    if isinstance(usage, dict):
        out["usage"] = {key: usage[key] for key in USAGE_KEYS if is_number(usage.get(key))}
    content = message.get("content")
    if isinstance(content, list):
        out["content"] = [clean_block(block) for block in content]
    elif isinstance(content, str):
        out["content"] = [{"type": "text"}]
    return out


def clean_transcript_line(line):
    """Keep only allowlisted metadata of one transcript line; text and tool data are dropped."""
    if not isinstance(line, dict):
        return {}
    out = {key: line[key] for key in LINE_KEYS if key in line}
    kind = line.get("type")
    message = line.get("message")
    if kind in ("assistant", "user") and isinstance(message, dict):
        out["message"] = clean_message(message)
    violations = line.get("sandboxViolations")
    if isinstance(violations, list):
        out["sandboxViolationCount"] = len(violations)
    decision = line.get("permissionDecision")
    if isinstance(decision, dict):
        out["permissionDecision"] = {k: decision[k] for k in PERMISSION_KEYS if k in decision}
    if kind == "cost-state":
        out.update({key: line[key] for key in COST_KEYS if is_number(line.get(key))})
        model_usage = line.get("modelUsage")
        if isinstance(model_usage, dict):
            out["modelUsage"] = {
                model: {k: usage[k] for k in MODEL_USAGE_KEYS if is_number(usage.get(k))}
                for model, usage in model_usage.items()
                if isinstance(usage, dict)
            }
    attachment = line.get("attachment")
    if kind == "attachment" and isinstance(attachment, dict) and "type" in attachment:
        out["attachment"] = {"type": attachment["type"]}
    return out


def clean_text(text, cleaner):
    """A plain text with paths rewritten and names redacted; everything else is kept."""
    return cleaner.text(text)


def clean_lines(lines, kind, cleaner):
    """Yield (line_number, cleaned value or None) for each non-blank input line."""
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            yield number, None
            continue
        if kind == "transcript":
            value = clean_transcript_line(value)
        yield number, cleaner.value(value)


def main():
    parser = argparse.ArgumentParser(
        prog="clean_trace.py",
        description="Clean a transcript or trace-event JSONL file, or a text file; the result goes to stdout.",
    )
    parser.add_argument("input", help="JSONL file (transcript, event) or UTF-8 text file (text) to clean")
    parser.add_argument("--kind", required=True, choices=["transcript", "event", "text"])
    parser.add_argument("--repo-root", required=True, help="paths under it become repo-relative")
    parser.add_argument("--denylist", help="local file of names to redact, one per line")
    args = parser.parse_args()

    source = Path(args.input)
    if not source.is_file():
        parser.error(f"input file not found: {source.name}")
    if not Path(args.repo_root).is_dir():
        parser.error("--repo-root is not a directory")
    names = []
    if args.denylist is not None:
        if not Path(args.denylist).is_file():
            parser.error("--denylist file not found")
        names = load_denylist(args.denylist)

    cleaner = Cleaner(args.repo_root, names)
    if args.kind == "text":
        try:
            text = source.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            parser.error("input is not UTF-8 text")
        sys.stdout.write(clean_text(text, cleaner))
        sys.exit(0)
    lines = split_lines(source.read_text(encoding="utf-8"))
    for number, value in clean_lines(lines, args.kind, cleaner):
        if value is None:
            print(f"line {number}: not valid JSON, dropped", file=sys.stderr)
            continue
        print(json.dumps(value))
    sys.exit(0)


if __name__ == "__main__":
    main()
