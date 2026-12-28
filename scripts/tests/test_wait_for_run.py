"""Tests for scripts/wait_for_run.py: when it ends, with which exit code, and what it prints.

pgrep and the clock are replaced. Each look at the processes takes the next state of a list, so
no test waits or depends on the processes of this computer."""
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
OLD = "| 2026-12-15 10:00:00 | `coordinator → developer` | Hop 1/1 accepted. Old |"
MIDDLE = "| 2026-12-15 11:00:00 | `coordinator → developer` | validator_fail: x |"
LAST = "| 2026-12-15 11:30:00 | `coordinator → developer` | Hop 1/1 accepted. New |"
OTHER = "| 2026-12-15 11:10:00 | `workers/orchestrator/CLAUDE.md` | Waits for a `coordinator → ` row |"


class Output:
    """Stands in for sys.stdout; keeps the bytes written to its buffer."""

    def __init__(self):
        self.buffer, self.data = self, b""

    def write(self, data):
        self.data += data

    def flush(self):
        pass


class Run:
    """looks: one (is a coordinator running, rows written just before this look) per look. The
    last one repeats."""

    def __init__(self, tmp_path, monkeypatch):
        monkeypatch.syspath_prepend(str(SCRIPT_DIR))
        import wait_for_run

        self.module, self.monkeypatch = wait_for_run, monkeypatch
        self.repo = tmp_path
        self.log = tmp_path / "logs" / "coordinator_runs.md"
        self.log.parent.mkdir()
        self.log.write_text(f"# Log\n{OLD}\n", encoding="utf-8")
        self.looks, self.clock = [], 0.0
        self.system = 0  # pgrep's exit code for the system's own processes
        self.commands = []
        monkeypatch.setattr(self.module.subprocess, "run", self.pgrep)
        monkeypatch.setattr(self.module.time, "sleep", self.sleep)
        monkeypatch.setattr(self.module.time, "monotonic", lambda: self.clock)

    def sleep(self, seconds):
        self.clock += seconds

    def pgrep(self, command, **options):
        self.commands.append(command)
        if command == self.module.SYSTEM:
            return subprocess.CompletedProcess(command, self.system, b"", b"")
        state, rows = self.looks.pop(0) if len(self.looks) > 1 else self.looks[0]
        if isinstance(state, Exception):
            raise state
        with self.log.open("a", encoding="utf-8") as handle:
            handle.write("".join(row + "\n" for row in rows))
        code = {True: 0, False: 1}.get(state, 3)
        return subprocess.CompletedProcess(command, code, b"", b"Cannot get process list" if code == 3 else b"")

    def __call__(self, *looks, arguments=("--limit", "1", "--interval", "10")):
        self.looks = list(looks)
        output = Output()
        with self.monkeypatch.context() as patch, pytest.raises(SystemExit) as end:
            patch.setattr(sys, "stdout", output)
            self.module.main(["--repo-root", str(self.repo), *arguments])
        return end.value.code, output.data.decode("utf-8")


@pytest.fixture
def run(tmp_path, monkeypatch):
    return Run(tmp_path, monkeypatch)


def test_it_ends_when_the_process_is_gone_and_prints_the_new_rows(run):
    code, out = run((True, []), (True, []), (False, [LAST]))
    assert code == 0
    assert out.splitlines()[1:] == [LAST]


def test_a_row_in_the_middle_of_a_run_is_not_the_end(run):
    code, out = run((True, [MIDDLE]), (True, [OTHER]), (False, [LAST]))
    assert code == 0
    assert out.splitlines()[1:] == [MIDDLE, LAST]
    assert run.clock == 20


def test_it_may_be_started_before_the_run(run):
    code, out = run((False, []), (False, [OTHER]), (True, []), (False, [LAST]))
    assert (code, out.splitlines()[1:]) == (0, [LAST])


def test_a_run_that_was_never_seen_still_ends_with_its_row(run):
    assert run((False, []), (False, [LAST]))[0] == 0


def test_a_log_that_does_not_exist_yet_has_no_rows(run):
    run.log.unlink()
    assert run((True, []), (False, [LAST]))[0] == 0


def test_a_process_that_is_gone_without_a_new_row(run):
    code, out = run((True, []), (False, [OTHER]))
    assert code == 5
    assert "no new row" in out


@pytest.mark.parametrize("state, text", [(True, "still running"), (False, "not seen")])
def test_the_time_limit(run, state, text):
    code, out = run((state, []))
    assert (code, run.clock) == (4, 60)
    assert text in out


@pytest.mark.parametrize("state", ["internal error", FileNotFoundError(), PermissionError()])
def test_processes_that_cannot_be_listed_are_not_an_end(run, state):
    """Not even when a new row is there."""
    code, out = run((True, [LAST]), (state, []))
    assert code == 3
    assert "cannot be listed" in out and LAST not in out


def test_hidden_processes_are_not_an_end(run):
    """pgrep answers "no match", but does not see the system's own processes either."""
    run.system = 1
    code, out = run((True, [LAST]), (False, []))
    assert code == 3
    assert LAST not in out


def test_a_log_that_cannot_be_read(run):
    run.log.unlink()
    run.log.mkdir()
    assert run((False, []))[0] == 2


@pytest.mark.parametrize("arguments", [("--limit", "-1"), ("--interval", "0"), ("--limit", "x"), ("now",)])
def test_bad_arguments(run, arguments):
    assert run((False, []), arguments=arguments)[0] == 2
    assert run.commands == []


def test_it_looks_for_the_coordinator_and_writes_nothing(run):
    before = run.log.read_bytes()
    run((True, []), (False, []))
    assert run.commands[0] == ["pgrep", "-f", "[Pp]ython -m coordinator"]
    assert run.log.read_bytes() == before
    assert [path.name for path in run.repo.rglob("*")] == ["logs", "coordinator_runs.md"]
