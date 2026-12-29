#!/usr/bin/env python3
"""Make the local files that a fresh clone needs, from the tracked templates.

Usage, from the repo root:
  uv run python scripts/setup_clone.py --harness-evals <dir> --exchange <dir> [--dry-run]
Both folders are required: the trace, evals, feedback loop needs both.
Installs nothing and never changes a file that exists, so it can be run again at any time.
Standard library only. macOS and Linux.
Exit codes: 0 everything is in place; 1 something needs you (a line starts with "!"); 2 stopped
before anything was written.

What it makes:
- A local file from every tracked *.template.json: settings, .mcp.json, the docs_fetcher registries.
  Example addresses (example.com) are left out, so that nobody can fetch them as approved sources.
- The logs of LOG_TEMPLATES, without example rows. Those of MADE_BY_SCRIPTS are not made.
- The folders in the repo that a capture hook requires and that are missing.
- The exchange folder, shared with harness-evals, if it is missing. Its parent must exist.

Placeholders:
- <YOUR_PROJECT_ROOT> is the folder of this repo, <YOUR_UID> your user ID.
- <YOUR_HARNESS_EVALS_ROOT> is --harness-evals, <YOUR_HARNESS_EXCHANGE_ROOT> is --exchange.

A path may have only the letters, digits and signs of PLAIN_CHARACTER in capture_steps.py. A space or
a quote would break the SessionStart commands without a message, a "*" would change the meaning of
permission rules, and the capture hook knows the wait_for_run.py command only by a plain path.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import capture_steps

REPO_ROOT = Path(__file__).resolve().parent.parent
PROJECT = "<YOUR_PROJECT_ROOT>"
USER_ID = "<YOUR_UID>"
HARNESS_EVALS = "<YOUR_HARNESS_EVALS_ROOT>"
EXCHANGE = "<YOUR_HARNESS_EXCHANGE_ROOT>"
ANY_PLACEHOLDER = re.compile(r"<YOUR_[A-Z_]+>")
PLAIN_PATH = re.compile(rf"/{capture_steps.PLAIN_CHARACTER}*")
EXAMPLE_URL = re.compile(r"https://(?:[\w-]+\.)*example\.com(?:/.*)?")
JSON_TEMPLATE = ".template.json"
SERVER_FILE = re.compile(r"servers/([^/]+)/server\.py")

# {template in logs/: the log that is made from it}. "{server}" makes one log for each server.
LOG_TEMPLATES = {
    "CAUGHT_HALLUCINATIONS_TEMPLATE.md": "caught_hallucinations.md",
    "COORDINATOR_RUNS_TEMPLATE.md": "coordinator_runs.md",
    "SERVER_LOG_TEMPLATE.md": "{server}.md",
    "TOOL_LOG_TEMPLATE.md": "TOOL_LOG.md",
    "TRACE_DENYLIST_TEMPLATE.txt": "trace_denylist.txt",
    "TRACK_RECORD_TEMPLATE.md": "TRACK_RECORD.md",
    "WORKER_UPDATES_TEMPLATE.md": "worker_updates.md",
}
# {log: the script that makes it}. The example rows of a template would read as real alerts.
MADE_BY_SCRIPTS = {
    "KB_STALENESS_LOG.md": "check_kb_staleness.py",
    "MARKDOWN_LENGTH_ALERTS.md": "check_markdown_length.py",
    "SERVER_FRESHNESS_ALERTS.md": "check_server_freshness.py",
    "compactions.jsonl": "context_size.py",
    "TRACK_RECORD_BUILT.md": "build_track_record.py",
    "CAUGHT_CLAIMS_BUILT.md": "build_track_record.py",
    "steps": "capture_steps.py",
}
EXAMPLE_DATE = "YYYY-MM-DD"
SERVER_NAME = "[server_name]"

GATE_CHECK_PYTHON = (3, 11)  # check_live_gates.py skips its check on an older python3
BY_HAND = """\
Left to do by hand:
- Registries: add the documentation addresses that workers may fetch to libraries.json, clis.json
  and other_sources.json in servers/docs_fetcher/.
- logs/trace_denylist.txt: add the names that must not be in a trace export.
- Content: run "uv sync --project workers/content/doc_env", install LibreOffice, Poppler and pandoc,
  run "npm install -g docx pptxgenjs react react-dom react-icons sharp", and accept the
  document-skills plugin when the first Content session offers it.
- Scout: export BRAVE_SEARCH_API_KEY where an interactive shell reads it.
- Weekly checks: schedule check_kb_staleness.py and check_server_freshness.py, or run them by hand.
- After the first session with a shell command, run
  python3 scripts/capture_steps.py --check <transcript>
  It must say that every call is fully known. Otherwise the runs cannot be scored."""


class Stop(Exception):
    """Nothing may be written; the message says why."""


# ---------------------------------------------------------------------------
# What to make
# ---------------------------------------------------------------------------

def tracked_files(repo_root):
    """The paths of the tracked files, relative to repo_root."""
    try:
        done = subprocess.run(["git", "ls-files", "-z"], cwd=repo_root, capture_output=True, encoding="utf-8", timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        raise Stop("git could not be started, and the templates are found with it") from None
    if done.returncode != 0 or not done.stdout:
        raise Stop("git lists no tracked files; run this in a clone of the repo")
    return [name for name in done.stdout.split("\0") if name]


def server_names(tracked):
    matches = (SERVER_FILE.fullmatch(name) for name in tracked)
    return sorted({match.group(1) for match in matches if match})


def log_sources(servers):
    """{log: (its template, the server it is for or None)}, all in logs/."""
    sources = {}
    for template, log in LOG_TEMPLATES.items():
        for server in servers if "{server}" in log else [None]:
            sources[log.replace("{server}", server or "")] = (template, server)
    return sources


def log_text(template_text, server):
    """The text of a template without its example rows, with the server's name filled in."""
    lines = [line for line in template_text.splitlines() if not (line.startswith("|") and EXAMPLE_DATE in line)]
    return "\n".join(lines).replace(SERVER_NAME, server or SERVER_NAME) + "\n"


def filled(value, values):
    """A JSON value with its placeholders filled in. values: {placeholder: text}."""
    if isinstance(value, dict):
        return {key: filled(item, values) for key, item in value.items()
                if not (isinstance(item, str) and EXAMPLE_URL.fullmatch(item))}
    if isinstance(value, list):
        return [filled(item, values) for item in value]
    if isinstance(value, str):
        for name, text in values.items():
            value = value.replace(name, text)
    return value


def capture_hooks(settings, project_dir):
    """The parsed options of every capture hook in settings. project_dir: where the session starts."""
    for entries in settings.get("hooks", {}).values():
        for hook in [hook for entry in entries for hook in entry["hooks"]]:
            words = [word.replace("${CLAUDE_PROJECT_DIR}", str(project_dir)) for word in hook.get("args", [])]
            if words and Path(words[0]).name == "capture_steps.py":
                yield capture_steps.build_parser().parse_args(words[1:])


def missing_roots(settings, local, repo_root):
    """(folders in the repo, folders outside it) that a capture hook in settings requires and that do
    not exist. Stops if the hook would refuse its folders."""
    inside, outside = set(), set()
    for options in capture_hooks(settings, (repo_root / local).parent.parent):
        try:
            capture_steps.Roots(options.root, options.optional_root, options.shared, repo_root)
        except capture_steps.Skip as exc:
            raise Stop(f"the capture hook of {local} would not work: {exc}") from None
        for path in (Path(text).expanduser().resolve() for text in options.root):
            if not path.is_dir():
                inner = capture_steps.below(path, repo_root)
                if inner is None:
                    outside.add(str(path))
                else:
                    inside.add(inner)
    return inside, outside


def check_paths(repo_root, evals, exchange):
    repo, evals_named, exchange_named = ("this repo", repo_root), ("--harness-evals", evals), ("--exchange", exchange)
    for name, path in (("repo", repo_root), evals_named, exchange_named):
        if not PLAIN_PATH.fullmatch(str(path)):
            raise Stop(f"the path of the {name} folder has a space or another character that the settings cannot "
                       f"hold: {path}\nUse a path with letters, digits and _ @ % + = : , . - only")
    if not evals.is_dir():
        raise Stop(f"--harness-evals is not a folder: {evals}")
    if exchange.exists() and not exchange.is_dir():
        raise Stop(f"--exchange is not a folder: {exchange}")
    if not exchange.is_dir() and not exchange.parent.is_dir():
        raise Stop(f"the folder that should hold --exchange does not exist: {exchange.parent}")
    for (first, a), (second, b) in ((repo, evals_named), (repo, exchange_named), (evals_named, exchange_named)):
        if capture_steps.below(a, b) is not None or capture_steps.below(b, a) is not None:
            raise Stop(f"{first} and {second} must not lie in each other")


class Plan:
    """files: {path: text}. evals_files, exchange_files: those that name the harness-evals folder or the
    exchange folder. folders, outside: what missing_roots() found, sorted, without the exchange folder,
    which is made. All paths but those of outside are relative to the repo."""

    def __init__(self, repo_root, evals, exchange):
        check_paths(repo_root, evals, exchange)
        tracked = tracked_files(repo_root)
        values = {PROJECT: str(repo_root), USER_ID: str(os.getuid()), HARNESS_EVALS: str(evals),
                  EXCHANGE: str(exchange)}
        self.files, self.evals_files, self.exchange_files, folders, outside = {}, set(), set(), set(), set()
        for template in tracked:
            if not template.endswith(JSON_TEMPLATE):
                continue
            local = template[:-len(JSON_TEMPLATE)] + ".json"
            text = self.read(repo_root / template, template)
            try:
                content = filled(json.loads(text), values)
            except ValueError:
                raise Stop(f"{template} is not valid JSON") from None
            self.files[local] = json.dumps(content, indent=2, ensure_ascii=False) + "\n"
            if HARNESS_EVALS in text:
                self.evals_files.add(local)
            if EXCHANGE in text:
                self.exchange_files.add(local)
            inside, elsewhere = missing_roots(content, local, repo_root)
            folders |= inside
            outside |= elsewhere
        for log, (template, server) in log_sources(server_names(tracked)).items():
            self.files[f"logs/{log}"] = log_text(self.read(repo_root / "logs" / template, f"logs/{template}"), server)
        for local, text in self.files.items():
            left = ANY_PLACEHOLDER.search(text)
            if left:
                raise Stop(f"the template of {local} has a placeholder that this script does not know: {left.group()}")
        self.folders, self.outside = sorted(folders), sorted(outside - {str(exchange)})

    @staticmethod
    def read(path, name):
        try:
            return path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise Stop(f"{name} cannot be read ({type(exc).__name__})") from None


# ---------------------------------------------------------------------------
# Making it
# ---------------------------------------------------------------------------

def create(path, text):
    """Write a new file. Raises FileExistsError if there is one, and leaves no half-written file."""
    handle = path.open("x", encoding="utf-8")
    try:
        with handle:
            handle.write(text)
    except Exception:
        path.unlink()
        raise


def faults_of_kept(path, named):
    """What is wrong with a file that was there before. named: [(option, folder)] that it should name."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return [f"cannot be read ({type(exc).__name__})"]
    if path.suffix != ".json":  # a log may speak of a placeholder
        return []
    found = [f"still has {name}" for name in sorted(set(ANY_PLACEHOLDER.findall(text)))]
    for option, folder in named:
        # With the quotes: one folder's path may be the start of the other's.
        if f'"{folder}"' not in text:
            found.append(f"does not name the {option} folder; add it, or move the file away and run this again")
    return found


def make_exchange(exchange, dry_run):
    """Make the exchange folder if it is missing and print its line. Returns whether it is in order."""
    if exchange.is_dir():
        print(f"kept  {exchange}/")
        return True
    try:
        if not dry_run:
            exchange.mkdir()
    except OSError as exc:
        print(f"! {exchange}/ could not be made ({type(exc).__name__})")
        return False
    print(f"{'would make' if dry_run else 'made'}  {exchange}/")
    return True


def make(plan, repo_root, evals, exchange, dry_run):
    """Make what is missing and print a line for each path. Returns whether all of it is in order."""
    made = "would make" if dry_run else "made"
    fine = make_exchange(exchange, dry_run)
    for local in [*plan.files, *plan.folders]:
        path, is_folder = repo_root / local, local not in plan.files
        shown = f"{local}/" if is_folder else local
        try:
            if path.is_symlink() or path.exists():
                raise FileExistsError
            if not dry_run and is_folder:
                path.mkdir(parents=True)
            elif not dry_run:
                create(path, plan.files[local])
            print(f"{made}  {shown}")
        except FileExistsError:
            print(f"kept  {shown}")
            named = [(option, folder) for option, folder, files in (
                ("--harness-evals", evals, plan.evals_files), ("--exchange", exchange, plan.exchange_files))
                if local in files]
            faults = ["is not a folder"] if is_folder else faults_of_kept(path, named)
            for fault in faults:
                print(f"! {shown} {fault}")
            fine = fine and not faults
        except OSError as exc:
            print(f"! {shown} could not be made ({type(exc).__name__})")
            fine = False
    return fine


# ---------------------------------------------------------------------------
# Programs
# ---------------------------------------------------------------------------

def search_path():
    """The PATH of the shell that started this. "uv run" puts the folder of its own Python first (seen,
    not documented), and the hooks of Claude Code do not get that one."""
    folders = os.get_exec_path()
    return ":".join(folders[1:] if "UV" in os.environ else folders)


def first_line(command, path):
    """The first line that a program prints, or None if it is missing or fails."""
    try:
        done = subprocess.run(command, env={**os.environ, "PATH": path}, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = done.stdout.splitlines()
    return lines[0] if done.returncode == 0 and lines else None


def check_programs():
    """Print what was found. Returns whether nothing is missing."""
    path = search_path()
    show_python = "import sys; print('%d.%d.%d' % sys.version_info[:3], sys.executable)"
    needs = {
        "uv": (["uv", "--version"], "no server can start"),
        "claude": (["claude", "--version"], "no session can start"),
        "python3": (["python3", "-c", show_python], "no shell command can be recorded"),
    }
    found = {name: first_line(command, path) for name, (command, _) in needs.items()}
    for name, line in found.items():
        print(f"! {name} was not found or does not run: {needs[name][1]}" if line is None else f"{name}: {line}")
    if found["python3"] is not None:
        version = tuple(int(part) for part in found["python3"].split(" ")[0].split("."))
        if version < GATE_CHECK_PYTHON:
            print("  Older than 3.11: the end-of-turn check for unrecorded decisions is skipped. Put a newer\n"
                  "  python3 first on the PATH. The capture hook worked on 3.9.6.")
    return None not in found.values()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="setup_clone.py",
        description="Make the local files that a fresh clone needs, from the tracked templates. --harness-evals "
                    "and --exchange are required: the trace, evals, feedback loop needs both.")
    parser.add_argument("--harness-evals", metavar="DIR", required=True, help="your clone of harness-evals")
    parser.add_argument("--exchange", metavar="DIR", required=True,
                        help="the folder shared with harness-evals; made if missing, but not its parent")
    parser.add_argument("--dry-run", action="store_true", help="show what would be made, and write nothing")
    parser.add_argument("--repo-root", default=str(REPO_ROOT), help="repo root; default: the repo holding this script")
    args = parser.parse_args(argv)
    if not args.harness_evals or not args.exchange:
        parser.error("--harness-evals and --exchange must not be empty")
    repo_root = Path(args.repo_root).resolve()
    evals, exchange = (Path(text).expanduser().resolve() for text in (args.harness_evals, args.exchange))
    try:
        plan = Plan(repo_root, evals, exchange)
    except Stop as exc:
        print(f"stopped, nothing was written: {exc}", file=sys.stderr)
        sys.exit(2)

    fine = make(plan, repo_root, evals, exchange, args.dry_run)
    print("\nNot made, because their scripts make them: "
          + ", ".join(f"logs/{log}" for log in MADE_BY_SCRIPTS))
    for folder in plan.outside:
        print(f"Not there yet: {folder}. Until it exists, the records of shell commands say root_missing.")
    print()
    fine = check_programs() and fine
    print(f"\n{BY_HAND}")
    sys.exit(0 if fine else 1)


if __name__ == "__main__":
    main()
