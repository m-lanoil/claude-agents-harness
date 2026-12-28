#!/usr/bin/env python3
"""Wait for a coordinator run to end, then print its new rows of logs/coordinator_runs.md.

  python3 <repo>/scripts/wait_for_run.py [--limit <minutes>] [--interval <seconds>]
Standard library only. Writes no file. It may be started before the run.

The run has ended when no coordinator process is left and the log has a "coordinator →" row that
was not there at the start. A row alone is not the end: the coordinator also writes rows during
a run.

Exit codes:
  0  the run has ended; the new rows are printed
  2  bad arguments, or the log cannot be read
  3  processes cannot be listed, so whether the run has ended is not known
  4  time limit reached
  5  a coordinator process was seen and is gone, but there is no new row
1 is not used, because Python exits with 1 after an unexpected error.

Processes are listed with pgrep, which does not work inside Claude Code's shell sandbox on macOS.
"""
import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
COORDINATOR = ["pgrep", "-f", "[Pp]ython -m coordinator"]
# Children of process 1 belong to the system. If none is found, other processes are hidden.
SYSTEM = ["pgrep", "-P", "1", "."]
ROW = re.compile(r"\|[^|]*\| `coordinator → ")


class CannotList(Exception):
    """Processes cannot be listed."""


def found(command):
    """Whether pgrep finds a process."""
    try:
        done = subprocess.run(command, capture_output=True)
    except OSError as exc:
        raise CannotList(f"{command[0]} did not start ({type(exc).__name__})")
    if done.returncode not in (0, 1):
        reason = done.stderr.decode("utf-8", "replace").strip()
        raise CannotList(f"{command[0]} exit code {done.returncode}: {reason or 'no reason given'}")
    return done.returncode == 0


def is_running():
    if found(COORDINATOR):
        return True
    if not found(SYSTEM):
        raise CannotList("no system process is visible, so a coordinator process may be hidden too")
    return False


def coordinator_rows(log):
    try:
        text = log.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []  # the coordinator creates it
    return [line for line in text.split("\n") if ROW.match(line)]


def say(text):
    # As bytes, because the rows hold characters that the output's own encoding may not have.
    sys.stdout.buffer.write((text + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


def wait(log, limit, interval):
    """Wait for the run to end; the exit code."""
    known = coordinator_rows(log)
    deadline = time.monotonic() + limit
    seen = False
    while True:
        # Processes first: the last row is written before the process ends.
        running = is_running()
        new = [row for row in coordinator_rows(log) if row not in known]
        if not running and new:
            say("The coordinator run has ended. New rows:")
            say("\n".join(new))
            return 0
        if not running and seen:
            say("The coordinator process is gone, but the log has no new row. The run may have been stopped.")
            return 5
        seen = seen or running
        if time.monotonic() >= deadline:
            state = "is still running" if running else "was not seen"
            say(f"Time limit reached. A coordinator process {state}. New rows: {len(new)}.")
            return 4
        time.sleep(interval)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="wait_for_run.py",
                                     description="Wait for a coordinator run to end and print its new log rows.")
    parser.add_argument("--limit", type=float, default=115, metavar="MINUTES", help="time limit; default: 115")
    parser.add_argument("--interval", type=float, default=5, metavar="SECONDS",
                        help="time between two looks; default: 5")
    parser.add_argument("--repo-root", default=str(REPO_ROOT), help="repo root; default: the repo holding this script")
    args = parser.parse_args(argv)
    if not (args.limit >= 0 and args.interval > 0):
        parser.error("--limit must be 0 or more, --interval more than 0")
    try:
        code = wait(Path(args.repo_root) / "logs" / "coordinator_runs.md", args.limit * 60, args.interval)
    except CannotList as exc:
        say(f"Processes cannot be listed: {exc}. Whether the run has ended is not known.")
        code = 3
    except OSError as exc:
        say(f"The log cannot be read ({type(exc).__name__}). Whether the run has ended is not known.")
        code = 2
    sys.exit(code)


if __name__ == "__main__":
    main()
