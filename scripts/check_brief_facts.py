#!/usr/bin/env python3
"""Rerun the sources in a task brief's fact table and compare them with the stated values. Reads
only; no option writes, corrects a brief or adds a command.

Usage: python3 scripts/check_brief_facts.py <brief.md> [--repo-root <dir>]
Standard library only. Commands run with the repo root as working directory.
Exit codes: 0 nothing differs and every command on the list ran, even if rows are left to check by
hand; 1 a row differs or could not run; 2 bad invocation, or the brief is missing or unreadable, has
no fact table, or has a table row that cannot be read (stderr names the lines, nothing is run).

A fact table has the header | Fact | Value | Source | and ends at a blank line.
  Source  exactly one backticked command and nothing else. A cell that starts with "prediction" or
          "unverified" is reported as that.
  Value   the exact output, one backticked value per output line, in order. Text outside the
          backticks is a comment, printed as "not checked". `(no output)` stands for empty output.
A row that does not fit this is "check by hand", with the reason, and its command is not run.

Commands that may run, and how the values are matched:
  grep -c|-n [-E|-F] <pattern> <file in the repo>
          -c: equal. -n: each value is the line number alone or the whole number:line.
  git rev-parse --short HEAD
  git status --short [--branch]
          equal, without the spaces at both ends of each line.
  python3 scripts/<name>.py [arguments], for check_revisit_due, check_docs_state, check_imports
          each value equals one whole output line, in the order stated; other lines are allowed.

Pipes: a | inside a table cell is written \\|, and it is read as a plain |. So '^a\\|^b' with -E means
"a or b". For a literal pipe under -E the pattern needs [|], which is written [\\|] in the table.
Quoting: put a pattern in single quotes. A command that a shell would expand, split or redirect is
not run. Neither is one whose pattern grep would read as an option (-x, --long): without -F, write
its first character as [-].
"""
import argparse
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True  # before the sibling import, so that a run leaves no file behind

from trace_event import LINE_END, SEPARATOR_CELL, split_row

REPO_ROOT = Path(__file__).resolve().parent.parent
HEADER = ["Fact", "Value", "Source"]
# A header that is almost right. Skipping its table in silence would hide unchecked rows.
HEADER_LIKE = re.compile(r"[\s>|*_]*fact[\s*_]*\|[\s*_]*value[\s*_]*\|[\s*_]*source\b.*", re.IGNORECASE)

MATCH, DIFFERS, NOT_RUN, BY_HAND = "match", "differs", "could not run", "check by hand"
PREDICTION, UNVERIFIED = "prediction", "unverified"
STATUSES = (MATCH, DIFFERS, NOT_RUN, BY_HAND, PREDICTION, UNVERIFIED)
NO_OUTPUT = "(no output)"

GREP = "/usr/bin/grep"
GREP_FLAGS = re.compile(r"-[cnEF]+")
OPTION_LIKE = re.compile(r"-[-A-Za-z0-9].*")
# Keeps status from writing the index and from starting the program named in core.fsmonitor.
GIT = ("git", "--no-optional-locks", "-c", "core.fsmonitor=false")
SCRIPTS = ("check_revisit_due", "check_docs_state", "check_imports")
SCRIPT_PATH = re.compile(rf"scripts/({'|'.join(SCRIPTS)})\.py")
# An absolute path at the start of an argument, after a character such as = or :, or in -k/path.
ABSOLUTE = re.compile(r"(^|[^\w.-])/|^-[^=]*/")
# Variables that change which repo git reads, which options grep takes or which modules Python loads.
DROPPED_VARIABLES = ("GIT_", "GREP_", "PYTHON")
TIMEOUT_SECONDS = 60

# The whole command, if a shell would pass it on as it stands: quoted text, escaped characters, and
# characters without a meaning to the shell. "$" is refused in double quotes too.
SHELL_PLAIN = re.compile(
    r"""(?:'[^']*'|\\.|"(?:[^"\\$`]|\\[^$`])*"|[^'"\\|&;<>()$`*?\[\]{}~#!])*""")
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
# Python also exits with 1 when a script crashes, which is not a finding.
CRASH = re.compile(r"^(Traceback \(most recent call last\)|\w*Error\b)", re.MULTILINE)

WIDTH = 100
LINES_SHOWN = 3
PROBLEMS_SHOWN = 5


class ByHand(Exception):
    """The row cannot be checked by this script; nothing was run for it."""


class NotRun(Exception):
    """The command is on the list, but gave no result that can be compared."""


# ---------------------------------------------------------------------------
# Brief
# ---------------------------------------------------------------------------

def is_separator(cells):
    return cells is not None and all(re.fullmatch(SEPARATOR_CELL, cell) for cell in cells)


def read_rows(text):
    """([(line number, fact, value, source)], [(line number, problem)]) of all fact tables."""
    lines = LINE_END.split(text)
    rows, problems = [], []
    table = None  # "fact", "other", or None outside a table
    separator_at, seen = None, False
    for index, line in enumerate(lines):
        number, cells = index + 1, split_row(line)
        below = split_row(lines[index + 1]) if index + 1 < len(lines) else None
        if not line.strip():
            table = None
        elif cells == HEADER:
            table, separator_at, seen = "fact", index + 1, True
            if not is_separator(below) or len(below) != len(HEADER):
                problems.append((number, "no separator row with three cells below the header"))
        elif HEADER_LIKE.fullmatch(line):
            table = "other"
            problems.append((number, "almost a fact table header; it must be | Fact | Value | Source |"))
        elif table == "fact":
            if index == separator_at and is_separator(cells):
                continue
            if cells is None:
                problems.append((number, "not a readable table row"))
            elif len(cells) != len(HEADER):
                problems.append((number, f"the row has {len(cells)} cells, expected 3 (write a | inside a cell as \\|)"))
            else:
                rows.append((number, *cells))
        elif table is None:
            if is_separator(below) and cells is not None:
                table = "other"
            elif seen and cells is not None and len(cells) == len(HEADER):
                problems.append((number, "a row outside any table; is there a blank line above it?"))
    if not rows and not problems:
        problems.append((None, "the fact table has no rows" if seen else "no fact table (| Fact | Value | Source |)"))
    return rows, problems


def read_value(cell):
    """(backticked values, comments outside the backticks) of a Value cell."""
    if "`" not in cell:
        raise ByHand("the value has no backticks")
    pieces = cell.split("`")
    if "``" in cell or len(pieces) % 2 == 0:
        raise ByHand("the backticks in the value are not in single pairs")
    comments = [piece.strip() for piece in pieces[::2] if re.search(r"[^\s,;]", piece)]
    return pieces[1::2], comments


# ---------------------------------------------------------------------------
# Commands: each function returns (kind, argument list) or raises ByHand or NotRun
# ---------------------------------------------------------------------------

def grep_command(words, root):
    letters, at = "", 0
    while at < len(words) and GREP_FLAGS.fullmatch(words[at]):
        letters += words[at][1:]
        at += 1
    operands = words[at:]
    if operands and OPTION_LIKE.fullmatch(operands[0]):
        raise ByHand(f"grep would read '{operands[0]}' as an option that is not on the list")
    modes = [letter for letter in letters if letter in "cn"]
    if len(modes) != 1:
        raise ByHand("grep needs exactly one of -c and -n")
    if len(letters) - len(modes) > 1:
        raise ByHand("grep takes at most one of -E and -F")
    if len(operands) != 2:
        raise ByHand("grep needs one pattern and one file")
    pattern, name = operands
    if name.startswith("-"):
        raise ByHand(f"grep would read '{name}' as an option or as standard input")
    # The resolved path is absolute, so grep cannot read it as an option either.
    return f"-{modes[0]}", [GREP, f"-{letters}", "-e", pattern, str(repo_file(name, root))]


def repo_file(name, root):
    """The resolved path of a regular file inside root, which must be resolved itself."""
    try:
        path = (root / name).resolve()
    except (OSError, RuntimeError) as exc:
        raise ByHand(f"the path of the file cannot be resolved ({type(exc).__name__})") from None
    if not path.is_relative_to(root):
        raise ByHand("the file is outside the repo")
    if not path.exists():
        raise NotRun("the file is missing")
    if not path.is_file():
        raise ByHand("not a regular file")
    return path


def git_command(words):
    if words == ["rev-parse", "--short", "HEAD"]:
        return "git", [*GIT, *words]
    if words[:1] == ["status"] and sorted(words[1:]) in (["--short"], ["--branch", "--short"]):
        return "git", [*GIT, *words]
    raise ByHand("only 'git rev-parse --short HEAD' and 'git status --short [--branch]' are on the list")


def script_command(words, root):
    if not words or not SCRIPT_PATH.fullmatch(words[0]):
        raise ByHand(f"python3 may only run scripts/<name>.py for {', '.join(SCRIPTS)}")
    for word in words[1:]:
        if ".." in word or ABSOLUTE.search(word):
            raise ByHand(f"the argument '{word}' holds '..' or an absolute path")
    path = root / words[0]
    if path.resolve() != path:
        raise ByHand("the script is a link to another file")
    if not path.exists():
        raise NotRun("the script is missing")
    if not path.is_file():
        raise ByHand("the script is not a regular file")
    return "script", [sys.executable, "-B", *words]


def read_command(text, root):
    if CONTROL.search(text):
        raise ByHand("the command holds a control character")
    try:
        words = shlex.split(text)
    except ValueError:
        raise ByHand("the quotes or backslashes in the command are not balanced") from None
    if not SHELL_PLAIN.fullmatch(text):
        raise ByHand("the command holds shell syntax (put a pattern in single quotes)")
    name = words[0] if words else ""
    if name == "grep":
        return grep_command(words[1:], root)
    if name == "git":
        return git_command(words[1:])
    if name == "python3":
        return script_command(words[1:], root)
    raise ByHand(f"'{name}' is not on the list of commands")


def run_command(kind, argv, root):
    """The output lines of a command that read_command returned."""
    env = {name: value for name, value in os.environ.items() if not name.startswith(DROPPED_VARIABLES)}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        done = subprocess.run(argv, cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        raise NotRun(f"no result after {TIMEOUT_SECONDS} seconds") from None
    except OSError as exc:
        raise NotRun(f"the command could not be started ({type(exc).__name__})") from None
    errors = done.stderr.decode("utf-8", errors="replace").strip()
    crashed = kind == "script" and done.returncode == 1 and CRASH.search(errors)
    if crashed or done.returncode not in ((0,) if kind == "git" else (0, 1)):
        last = f": {shorten(LINE_END.split(errors)[-1])}" if errors else ""
        raise NotRun(f"exit code {done.returncode}{last}")
    try:
        lines = done.stdout.decode("utf-8").split("\n")
    except UnicodeDecodeError:
        raise NotRun("the output is not UTF-8") from None
    return lines[:-1] if lines[-1] == "" else lines


# ---------------------------------------------------------------------------
# Comparison
# ---------------------------------------------------------------------------

def find_difference(kind, stated, actual):
    """None if the values match, else (index in stated, index in actual) where they part."""
    if not stated:
        return (0, 0) if actual else None
    if kind == "script":
        at = 0
        for index, value in enumerate(stated):
            start = at
            while at < len(actual) and actual[at] != value:
                at += 1
            if at == len(actual):
                return index, start
            at += 1
        return None
    for index, (value, line) in enumerate(zip(stated, actual)):
        if value != line and not (kind == "-n" and value == line.split(":", maxsplit=1)[0]):
            return index, index
    shorter = min(len(stated), len(actual))
    return None if len(stated) == len(actual) else (shorter, shorter)


def visible(text):
    """text with control characters written out, so that a row stays on one line."""
    return CONTROL.sub(lambda match: f"\\x{ord(match.group(0)):02x}", text)


def shorten(text, other=""):
    """text cut to WIDTH characters around the first place where it differs from other."""
    if len(text) <= WIDTH:
        return visible(text)
    at = 0
    while at < min(len(text), len(other)) and text[at] == other[at]:
        at += 1
    start = max(0, min(at - WIDTH // 2, len(text) - WIDTH))
    end = start + WIDTH
    return f"{'...' if start else ''}{visible(text[start:end])}{'...' if end < len(text) else ''}"


def shown_lines(lines, others, first):
    """The first few lines in backticks; first tells whether they are the whole output."""
    if not lines:
        return f"`{NO_OUTPUT}`" if first else "nothing more"
    shown = [f"`{shorten(line, others[index] if index < len(others) else '')}`"
             for index, line in enumerate(lines[:LINES_SHOWN])]
    more = f" and {len(lines) - LINES_SHOWN} more" if len(lines) > LINES_SHOWN else ""
    return " ".join(shown) + more


def compare(kind, stated, actual):
    """(status, detail) of a row whose command ran."""
    if kind == "git":
        stated, actual = [value.strip(" ") for value in stated], [line.strip(" ") for line in actual]
    difference = find_difference(kind, stated, actual)
    if difference is None:
        return MATCH, None
    index, at = difference
    stated_rest, actual_rest = stated[index:], actual[at:]
    after = f"after {index} matching: " if index else ""
    return DIFFERS, (f"{after}stated {shown_lines(stated_rest, actual_rest, index == 0)}, "
                     f"actual {shown_lines(actual_rest, stated_rest, at == 0)}")


# ---------------------------------------------------------------------------
# Rows
# ---------------------------------------------------------------------------

def check_row(value, source, root):
    """(status, detail or None, comments that were not checked)."""
    for status in (PREDICTION, UNVERIFIED):
        if source.startswith(status):
            return status, None, []
    comments = []
    try:
        stated, comments = read_value(value)
        if NO_OUTPUT in stated:
            if len(stated) > 1:
                raise ByHand(f"the value has `{NO_OUTPUT}` next to other values")
            stated = []
        if not re.fullmatch(r"`[^`]+`", source):
            raise ByHand("the source is not exactly one backticked command")
        kind, argv = read_command(source[1:-1], root)
        return *compare(kind, stated, run_command(kind, argv, root)), comments
    except ByHand as exc:
        return BY_HAND, str(exc), comments
    except NotRun as exc:
        return NOT_RUN, str(exc), comments


def row_line(number, fact, status, detail, comments):
    line = f"line {number}: {status}: {visible(fact)}"
    if detail:
        line += f" ({visible(detail)})"
    if comments:
        line += f"; not checked: {visible(' ... '.join(comments))}"
    return line


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def stop(problems):
    """Print the problems to stderr and exit 2."""
    print("check_brief_facts.py: error: nothing was checked", file=sys.stderr)
    for number, text in problems[:PROBLEMS_SHOWN]:
        print(f"  {'brief' if number is None else f'line {number}'}: {text}", file=sys.stderr)
    if len(problems) > PROBLEMS_SHOWN:
        print(f"  and {len(problems) - PROBLEMS_SHOWN} more", file=sys.stderr)
    sys.exit(2)


def build_parser():
    parser = argparse.ArgumentParser(prog="check_brief_facts.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("brief", help="the task brief, a markdown file")
    parser.add_argument("--repo-root", default=str(REPO_ROOT), help="repo root; default: the repo holding this script")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    root = Path(args.repo_root).resolve()
    if not root.is_dir():
        parser.error("--repo-root is not a folder")
    try:
        text = Path(args.brief).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        stop([(None, f"missing or unreadable ({type(exc).__name__})")])
    rows, problems = read_rows(text)
    if problems:
        stop(problems)

    counts = {status: 0 for status in STATUSES}
    for number, fact, value, source in rows:
        status, detail, comments = check_row(value, source, root)
        counts[status] += 1
        print(row_line(number, fact, status, detail, comments))
    print(", ".join(f"{counts[status]} {status}" for status in STATUSES))
    sys.exit(1 if counts[DIFFERS] or counts[NOT_RUN] else 0)


if __name__ == "__main__":
    main()
