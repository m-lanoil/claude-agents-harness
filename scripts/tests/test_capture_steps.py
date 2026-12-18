"""Tests for scripts/capture_steps.py: what a record holds, commands that overlap, never finish
or leave a process behind, commands outside the lock, error handling, the coverage check, and the
files that doc_render wrote.

The script runs as a separate process, as Claude Code runs it, from a working directory outside
the repo, against a fake repo root. A test plays the command itself between the two hook calls."""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "capture_steps.py"
SECRET = "SECRET-CONTENT-4b7d"
S1 = "11111111-1111-4111-8111-111111111111"
S2 = "22222222-2222-4222-8222-222222222222"
WORKER = "workers/developer"
CHANGES = ("added", "changed", "deleted", "generated", "uncredited")
EXCLUDED = ["git push *", "gh pr *", "git fetch"]


class Env:
    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.repo = tmp_path / "repo"
        self.worker = self.repo / WORKER
        self.output = self.repo / "output"
        self.temp = tmp_path / "claude-1"
        for folder in (self.worker, self.output, self.temp):
            folder.mkdir(parents=True)
        self.options = ["--root", str(self.worker), "--root", str(self.output), "--root", str(self.temp)]
        self.command_file = self.repo / "logs" / "steps" / "open" / f"{S1}.command.json"
        self.transcript = tmp_path / f"{S1}.jsonl"

    def call(self, *args, stdin=""):
        done = subprocess.run([sys.executable, str(SCRIPT), "--repo-root", str(self.repo), *args],
                              input=stdin, capture_output=True, text=True, cwd=self.tmp, timeout=60)
        written = [p.read_text(encoding="utf-8") for p in (self.repo / "logs").rglob("*") if p.is_file()]
        assert SECRET not in done.stdout + done.stderr + "".join(written)
        return done

    def hook(self, event, call_id=None, tool="Bash", session=S1, **fields):
        """The hook's JSON output, or None if it printed nothing."""
        payload = {"session_id": session, "prompt_id": "p1", "hook_event_name": event, **fields}
        if call_id is not None:
            payload = {"tool_name": tool, "tool_use_id": call_id, "tool_input": {"command": SECRET}, **payload}
        done = self.call(*self.options, stdin=json.dumps(payload))
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout) if done.stdout.strip() else None

    def before(self, call_id, **fields):
        return self.hook("PreToolUse", call_id, **fields)

    def after(self, call_id, **fields):
        fields = {"tool_response": {"stdout": SECRET, "stderr": "", "interrupted": False, "isImage": False}, **fields}
        assert self.hook("PostToolUse", call_id, **fields) is None

    def write_tool(self, event, call_id, path):
        assert self.hook(event, call_id, tool="Write", tool_input={"file_path": str(path), "content": SECRET}) is None

    def records(self, session=S1):
        path = self.repo / "logs" / "steps" / f"{session}.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def record(self, session=S1):
        """The only record of a command."""
        records = [record for record in self.records(session) if "tool" not in record]
        assert len(records) == 1
        return records[0]

    def check(self, rows, subagent_rows=None):
        self.transcript.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        if subagent_rows is not None:
            folder = self.tmp / S1 / "subagents"
            folder.mkdir(parents=True)
            text = "".join(json.dumps(r) + "\n" for r in subagent_rows)
            (folder / "agent-1.jsonl").write_text(text, encoding="utf-8")
        return self.call("--check", str(self.transcript))


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def put(path, text=SECRET):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def denied(output):
    return output is not None and output["hookSpecificOutput"]["permissionDecision"] == "deny"


def codes(record):
    return [error["code"] for error in record["errors"]]


def running(command, **fields):
    """The tool_input of a command. The secret shows whether its text is written anywhere."""
    return {"tool_input": {"command": f"echo {SECRET}; {command}", **fields}}


def left_by(call_id):
    return {"session_id": S1, "tool_use_id": call_id, "tool": "Bash", "may_leave_process": True}


def call_line(call_id, side=False):
    return {"type": "assistant", "isSidechain": side, "sessionId": S1,
            "message": {"content": [{"type": "tool_use", "id": call_id, "name": "Bash", "input": {"command": SECRET}}]}}


# ---------------------------------------------------------------------------
# What a record holds
# ---------------------------------------------------------------------------

def test_added_changed_and_deleted_files_are_recorded(env):
    put(env.worker / "a.txt", "old")
    put(env.output / "b.txt", "old")
    put(env.output / "same.txt", "same")
    assert env.before("toolu_1") is None
    put(env.worker / "a.txt", SECRET)
    (env.output / "b.txt").unlink()
    put(env.temp / "deep" / "c.txt", "new")
    env.after("toolu_1")
    record = env.record()
    assert (record["tool_use_id"], record["session_id"]) == ("toolu_1", S1)
    assert (record["result"], record["capture"], record["errors"], record["overlaps"]) == ("succeeded", "complete", [], [])
    assert record["started_at"] < record["ended_at"]
    assert record["changed"] == [{"path": f"{WORKER}/a.txt", "type": "file", "size": len(SECRET), "sha256": sha(SECRET)}]
    assert record["deleted"] == [{"path": "output/b.txt"}]
    assert record["added"] == [{"path": "claude-1/deep/c.txt", "type": "file", "size": 3, "sha256": sha("new")}]
    assert list(env.command_file.parent.iterdir()) == []


@pytest.mark.parametrize("event, fields", [
    ("PostToolUseFailure", {"error": f"Exit code 1\n{SECRET}", "is_interrupt": False}),
    ("PostToolUse", {"tool_response": f"Exit code 1\n{SECRET}"}),
])
def test_a_failed_command_still_records_its_changes(env, event, fields):
    env.before("toolu_1")
    put(env.output / "half.txt")
    assert env.hook(event, "toolu_1", **fields) is None
    record = env.record()
    assert (record["result"], record["capture"]) == ("failed", "complete")
    assert [entry["path"] for entry in record["added"]] == ["output/half.txt"]


def test_a_command_without_changes(env):
    put(env.output / "a.txt")
    env.before("toolu_1")
    (env.output / "a.txt").read_text(encoding="utf-8")
    env.after("toolu_1")
    record = env.record()
    assert record["capture"] == "complete"
    assert [record[key] for key in CHANGES] == [[], [], [], [], []]


def test_a_rewrite_that_restores_size_and_modification_time_is_found(env):
    path = env.output / "a.txt"
    put(path, "one")
    times = path.stat()
    env.before("toolu_1")
    put(path, "two")
    os.utime(path, ns=(times.st_atime_ns, times.st_mtime_ns))
    env.after("toolu_1")
    assert [entry["sha256"] for entry in env.record()["changed"]] == [sha("two")]


def test_a_generated_folder_is_one_entry_with_counts(env):
    cache = env.output / "project" / "__pycache__"
    for name in ("changed", "deleted", "same"):
        put(cache / name, "old")
    env.before("toolu_1")
    put(cache / "changed", "newer")
    (cache / "deleted").unlink()
    put(cache / "sub" / "added_1")
    put(cache / "sub" / "added_2")
    env.after("toolu_1")
    record = env.record()
    assert record["generated"] == [{"path": "output/project/__pycache__", "added": 2, "changed": 1, "deleted": 1}]
    assert (record["added"], record["changed"], record["deleted"]) == ([], [], [])


def test_a_shared_folder_is_counted_but_not_credited(env):
    env.options += ["--shared", str(env.temp / "-*")]
    env.before("toolu_1")
    put(env.temp / "-other-session" / "tasks" / "x.output")
    put(env.temp / "mine.txt")
    env.after("toolu_1")
    record = env.record()
    assert record["uncredited"] == [{"path": "claude-1/-other-session", "added": 1, "changed": 0, "deleted": 0}]
    assert [entry["path"] for entry in record["added"]] == ["claude-1/mine.txt"]


@pytest.mark.parametrize("ending", ["", "/"])
def test_a_shared_folder_without_a_star_is_that_folder_only(env, ending):
    env.options += ["--shared", f"{env.temp / 's'}{ending}"]
    env.before("toolu_1")
    put(env.temp / "s" / "one.txt")
    put(env.temp / "s" / "deep" / "two.txt")
    put(env.temp / "sandbox1" / "mine.txt")
    env.after("toolu_1")
    record = env.record()
    assert record["uncredited"] == [{"path": "claude-1/s", "added": 2, "changed": 0, "deleted": 0}]
    assert [entry["path"] for entry in record["added"]] == ["claude-1/sandbox1/mine.txt"]


def test_a_link_is_recorded_and_not_followed(env):
    outside = env.tmp / "outside"
    put(outside / "x.txt")
    env.before("toolu_1")
    os.symlink(outside, env.output / "link")
    env.after("toolu_1")
    (entry,) = env.record()["added"]
    assert (entry["path"], entry["type"], entry["sha256"]) == ("output/link", "link", None)


def test_a_root_reached_through_a_link_keeps_its_repo_path(env):
    os.symlink(env.repo, env.tmp / "alias")
    env.options = ["--root", str(env.tmp / "alias" / "output")]
    env.before("toolu_1")
    put(env.output / "a.txt")
    env.after("toolu_1")
    assert [entry["path"] for entry in env.record()["added"]] == ["output/a.txt"]


@pytest.mark.parametrize("root, expected", [
    (".", ["logs/note.md", "output/steps/a.txt"]),
    ("logs", ["logs/note.md"]),
    ("logs/steps", []),
])
def test_the_folder_of_the_records_is_never_listed(env, root, expected):
    """And paths in the repo root itself are plain repo paths."""
    env.options = ["--root", str(env.repo / root)]
    put(env.repo / "logs" / "steps" / "old.jsonl", "x")
    env.before("toolu_1")
    put(env.repo / "logs" / "steps" / "old.jsonl", "longer")
    put(env.repo / "logs" / "steps" / "other.jsonl", "x")
    put(env.repo / "logs" / "note.md", "x")
    put(env.output / "steps" / "a.txt", "x")
    env.after("toolu_1")
    record = env.record()
    assert (record["capture"], record["changed"]) == ("complete", [])
    assert [entry["path"] for entry in record["added"]] == expected


def test_a_write_in_the_repo_root_is_matched_to_the_change(env):
    env.options = ["--root", str(env.repo)]
    target = env.repo / "README.md"
    env.before("toolu_1")
    env.write_tool("PreToolUse", "toolu_w", target)
    put(target)
    env.after("toolu_1")
    assert [other["path"] for other in env.record()["overlaps"]] == ["README.md"]


def test_an_outside_root_may_not_be_confused_with_a_repo_folder(env):
    env.options = ["--root", str(env.repo), "--root", str(env.temp)]
    (env.repo / env.temp.name).mkdir()
    assert list(env.before("toolu_1")) == ["systemMessage"]


def test_a_record_names_the_watched_folders(env):
    env.before("toolu_1")
    env.after("toolu_1")
    env.after("toolu_2")
    compared, not_compared = env.records()
    assert compared["watched_folders"] == [WORKER, "output", "claude-1"]
    assert not_compared["watched_folders"] is None


# ---------------------------------------------------------------------------
# Commands outside the lock
# ---------------------------------------------------------------------------

def outside(env, command, patterns, **fields):
    """The outside_sandbox value recorded for a command."""
    if patterns is not None:
        env.options += ["--excluded-commands", *patterns]
    fields = {"tool_input": {"command": command, **fields}}
    env.before("toolu_1", **fields)
    env.after("toolu_1", **fields)
    for path in (env.repo / "logs").rglob("*.json*"):
        assert "push" not in path.read_text(encoding="utf-8")
    return env.record()["outside_sandbox"]


@pytest.mark.parametrize("command", [
    "git push",
    "git push -u origin feat/x",
    "git fetch",
    """gh pr create --title "a; b" --body 'c $d & e'""",
])
def test_one_plain_excluded_command_runs_outside(env, command):
    assert outside(env, command, EXCLUDED) is True


@pytest.mark.parametrize("command", ["ls", "git status && ls > log", "git -C . push", "git pushx", "legit push"])
def test_a_command_without_a_match_stays_inside(env, command):
    assert outside(env, command, EXCLUDED) is False


@pytest.mark.parametrize("command", [
    "git fetch origin",
    "cd /x && git push",
    "git push; ls",
    "git push\nls",
    "git push | cat",
    "git push &",
    "git push > log",
    "git push 2>&1",
    "git push $(cat branch)",
    "git push `cat branch`",
    'git push "$BRANCH"',
    "git push $BRANCH",
    "(git push)",
    "if true; then git push; fi",
    "sh -c 'git push'",
    "/usr/bin/git push",
    "timeout 9 git push",
    "A=1 git push",
    "eval git push",
    "git  push",
    "git 'push'",
    "git $'push'",
    "git \\\npush",
    "git pu\\\nsh",
    "echo git push",
])
def test_any_other_call_with_a_match_is_uncertain(env, command):
    assert outside(env, command, EXCLUDED) is None


@pytest.mark.parametrize("pattern, command, expected", [
    ("docker:*", "docker ps", True),
    ("docker", "docker ps", None),
    ("ls*", "lsof", True),
    ("ls *", "lsof", False),
    ("* --version", "node --version", True),
    ("git log * main", "git log main", False),
    ("sudo *", "sudo ls", None),
    ("git *", "git clone x /y", None),
    ("git *", "git status", True),
])
def test_patterns_match_as_permission_rules_do(env, pattern, command, expected):
    assert outside(env, command, [pattern]) is expected


def test_without_the_option_nothing_is_known(env):
    assert outside(env, "ls", None) is None


def test_a_strict_lock_without_exclusions_keeps_everything_inside(env):
    assert outside(env, "git push > log", []) is False


def test_a_request_to_leave_the_lock_is_uncertain(env):
    assert outside(env, "ls", EXCLUDED, dangerouslyDisableSandbox=True) is None


def test_a_command_that_did_not_run_was_not_outside(env):
    env.options += ["--excluded-commands", *EXCLUDED]
    push = {"tool_input": {"command": "git push"}}
    env.before("toolu_1", **push)
    assert denied(env.before("toolu_2", **push))
    env.hook("PostToolBatch", tool_calls=[{"tool_name": "Bash", "tool_use_id": "toolu_1"}])
    assert [(r["result"], r["outside_sandbox"]) for r in env.records()] == [("refused", None), ("unknown", None)]


# ---------------------------------------------------------------------------
# Overlaps and commands that never finish
# ---------------------------------------------------------------------------

def test_a_second_command_is_refused_until_the_first_is_done(env):
    assert env.before("toolu_1") is None
    assert denied(env.before("toolu_2"))
    put(env.output / "a.txt")
    env.after("toolu_1")
    assert env.before("toolu_3") is None
    env.after("toolu_3")
    refused, first, third = env.records()
    assert (refused["tool_use_id"], refused["result"], refused["capture"]) == ("toolu_2", "refused", "complete")
    assert (first["tool_use_id"], first["overlaps"], len(first["added"])) == ("toolu_1", [], 1)
    assert (third["tool_use_id"], third["added"]) == ("toolu_3", [])


@pytest.mark.parametrize("new_prompt", [True, False])
def test_an_unfinished_command_does_not_block_for_good(env, new_prompt):
    """It is given up after a new prompt, or after the time limit."""
    env.before("toolu_1")
    if not new_prompt:
        os.utime(env.command_file, (0, 0))
    prompt = "p2" if new_prompt else "p1"
    assert env.before("toolu_2", prompt_id=prompt) is None
    env.after("toolu_2", prompt_id=prompt)
    lost, second = env.records()
    assert (lost["tool_use_id"], lost["result"], codes(lost)) == ("toolu_1", "unknown", ["not_closed"])
    assert [other["tool_use_id"] for other in second["overlaps"]] == ["toolu_1"]


@pytest.mark.parametrize("changed", [False, True])
def test_the_end_of_a_batch_closes_a_command_without_an_after_hook(env, changed):
    """As after a permission denial. Without changes the effect is known: none."""
    env.before("toolu_1")
    if changed:
        put(env.output / "a.txt")
    assert env.hook("PostToolBatch", tool_calls=[{"tool_name": "Bash", "tool_use_id": "toolu_1",
                                                  "tool_response": SECRET}]) is None
    record = env.record()
    assert (record["result"], record["capture"]) == ("unknown", "failed" if changed else "complete")
    assert codes(record) == (["no_after_hook"] if changed else [])
    assert env.before("toolu_2") is None


def test_a_batch_of_other_calls_leaves_the_command_open(env):
    env.before("toolu_1")
    env.hook("PostToolBatch", tool_calls=[{"tool_name": "Read", "tool_use_id": "toolu_9"}])
    assert denied(env.before("toolu_2"))


@pytest.mark.parametrize("write_first", [True, False])
def test_a_write_at_the_same_time_to_a_changed_file_is_an_overlap(env, write_first):
    target = env.output / "a.txt"
    if write_first:
        env.write_tool("PreToolUse", "toolu_w", target)
        env.before("toolu_1")
    else:
        env.before("toolu_1")
        env.write_tool("PreToolUse", "toolu_w", target)
    put(target)
    env.write_tool("PostToolUse", "toolu_w", target)
    env.after("toolu_1")
    assert env.record()["overlaps"] == [{"session_id": S1, "tool_use_id": "toolu_w", "tool": "Write",
                                         "path": "output/a.txt"}]


def test_a_write_at_the_same_time_to_another_file_is_no_overlap(env):
    env.before("toolu_1")
    env.write_tool("PreToolUse", "toolu_w", env.output / "w.txt")
    put(env.output / "a.txt")
    env.after("toolu_1")
    record = env.record()
    assert (record["overlaps"], len(record["added"])) == ([], 1)


def test_a_write_that_finished_before_the_command_is_no_overlap(env):
    target = env.output / "a.txt"
    env.write_tool("PreToolUse", "toolu_w", target)
    put(target, "one")
    env.write_tool("PostToolUse", "toolu_w", target)
    env.before("toolu_1")
    put(target, "three")
    env.after("toolu_1")
    record = env.record()
    assert (record["overlaps"], len(record["changed"])) == ([], 1)


def test_commands_of_two_sessions_are_both_marked(env):
    assert env.before("toolu_1") is None
    assert env.before("toolu_2", session=S2) is None
    env.after("toolu_2", session=S2)
    env.after("toolu_1")
    assert [other["tool_use_id"] for other in env.record(S1)["overlaps"]] == ["toolu_2"]
    assert [other["tool_use_id"] for other in env.record(S2)["overlaps"]] == ["toolu_1"]


# ---------------------------------------------------------------------------
# Processes left behind
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "(sleep 4; echo late > late.txt) & echo started",
    "sleep 4&",
    "sleep 4 > log 2>&1 &",
    "make && sleep 4 &",
    "sleep 4 &!",
    r"echo a\&& echo b",
    r"echo 'a\'& echo b",
    "ls <1-5>&",
    "nohup sleep 4",
    r"\nohup sleep 4",
    "setsid sleep 4",
    "sleep 4; disown",
])
def test_a_command_that_may_leave_a_process_is_not_complete(env, command):
    env.before("toolu_1", **running(command))
    put(env.output / "a.txt")
    env.after("toolu_1", **running(command))
    record = env.record()
    assert (record["result"], record["capture"], codes(record)) == ("succeeded", "failed", ["left_process"])
    assert [entry["path"] for entry in record["added"]] == ["output/a.txt"]


@pytest.mark.parametrize("command", [
    "make && ls",
    "ls &> log",
    "ls >& log",
    "ls > log 2>&1",
    "cat <&3",
    "ls |& cat",
    r"echo a \& b",
])
def test_other_uses_of_an_ampersand_are_no_sign(env, command):
    env.before("toolu_1", **running(command))
    env.after("toolu_1", **running(command))
    assert env.record()["capture"] == "complete"


def test_later_changes_may_come_from_a_process_left_behind(env):
    """Until the next prompt, and only for a command that has changes."""
    env.before("toolu_1", **running("sleep 4 &"))
    env.after("toolu_1", **running("sleep 4 &"))
    env.before("toolu_2")
    put(env.output / "late.txt")
    env.after("toolu_2")
    env.before("toolu_3")
    env.after("toolu_3")
    env.before("toolu_4", prompt_id="p2")
    put(env.output / "own.txt")
    env.after("toolu_4", prompt_id="p2")
    first, second, third, fourth = env.records()
    assert (first["added"], first["overlaps"]) == ([], [])
    assert ([entry["path"] for entry in second["added"]], second["overlaps"]) == (["output/late.txt"], [left_by("toolu_1")])
    assert (third["capture"], third["overlaps"]) == ("complete", [])
    assert (len(fourth["added"]), fourth["capture"], fourth["overlaps"]) == (1, "complete", [])
    done = env.check([call_line(f"toolu_{number}") for number in range(1, 5)])
    assert done.returncode == 1
    assert done.stdout.splitlines() == ["toolu_1\tcapture failed (left_process)", "toolu_2\toverlapping",
                                        "4 Bash call(s), 2 fully known, 2 not"]


@pytest.mark.parametrize("option, response", [
    ({"run_in_background": True}, {}),
    ({}, {"backgroundTaskId": "b1"}),
])
def test_later_changes_may_come_from_a_background_command(env, option, response):
    env.before("toolu_1", **running("sleep 4", **option))
    env.after("toolu_1", **running("sleep 4", **option), tool_response=response)
    env.before("toolu_2")
    put(env.output / "late.txt")
    env.after("toolu_2")
    first, second = env.records()
    assert codes(first) == ["background"]
    assert second["overlaps"] == [left_by("toolu_1")]


def run_in_background(env, command):
    """The records of a background command and of a later command with a change."""
    script = env.repo / "scripts" / "wait.py"
    put(script, "")
    put(script.with_name("other.py"), "")
    env.options += ["--background-script", str(script)]
    fields = {"tool_input": {"command": command.replace("SCRIPTS", str(script.parent)), "run_in_background": True}}
    env.before("toolu_1", **fields)
    env.after("toolu_1", **fields, tool_response={"backgroundTaskId": "b1"})
    env.before("toolu_2")
    put(env.output / "a.txt")
    env.after("toolu_2")
    return env.records()


@pytest.mark.parametrize("command", ["python3 SCRIPTS/wait.py", "python3 SCRIPTS/wait.py --limit 5 --interval=0.5"])
def test_the_background_script_is_fully_known(env, command):
    first, second = run_in_background(env, command)
    assert (first["result"], first["capture"], first["errors"]) == ("succeeded", "complete", [])
    assert (second["capture"], second["overlaps"]) == ("complete", [])


@pytest.mark.parametrize("command", [
    "python3 SCRIPTS/other.py",
    "python3 scripts/wait.py",
    "python3 -i SCRIPTS/wait.py",
    "python3",
    "SCRIPTS/wait.py",
    "A=1 python3 SCRIPTS/wait.py",
    "cd /x && python3 SCRIPTS/wait.py",
    "python3 SCRIPTS/wait.py; ls",
    "python3 SCRIPTS/wait.py\nls",
    "python3 SCRIPTS/wait.py > log",
    "python3 SCRIPTS/wait.py | cat",
    "python3 SCRIPTS/wait.py &",
    "python3 SCRIPTS/wait.py $(ls)",
    "python3 SCRIPTS/wait.py '5'",
])
def test_any_other_background_command_is_not_known(env, command):
    first, second = run_in_background(env, command)
    assert "background" in codes(first)
    assert second["overlaps"] == [left_by("toolu_1")]


def test_a_refused_command_leaves_no_process(env):
    env.before("toolu_1")
    assert denied(env.before("toolu_2", **running("sleep 4 &")))
    env.after("toolu_1")
    env.before("toolu_3")
    put(env.output / "a.txt")
    env.after("toolu_3")
    refused, _, third = env.records()
    assert (refused["result"], refused["capture"], refused["errors"]) == ("refused", "complete", [])
    assert (len(third["added"]), third["overlaps"]) == (1, [])


def test_a_batch_end_does_not_clear_a_command_that_may_leave_a_process(env):
    """Without the sign, no after hook and no changes give a complete record."""
    env.before("toolu_1", **running("sleep 4 &"))
    env.hook("PostToolBatch", tool_calls=[{"tool_name": "Bash", "tool_use_id": "toolu_1"}])
    record = env.record()
    assert (record["result"], record["capture"], codes(record)) == ("unknown", "failed", ["left_process"])


def test_an_unfinished_command_that_may_leave_a_process_is_listed_once(env):
    env.before("toolu_1", **running("sleep 4 &"))
    os.utime(env.command_file, (0, 0))
    env.before("toolu_2")
    put(env.output / "a.txt")
    env.after("toolu_2")
    lost, second = env.records()
    assert codes(lost) == ["not_closed", "left_process"]
    assert second["overlaps"] == [left_by("toolu_1")]


def test_a_process_is_noticed_when_the_before_hook_did_not_run(env):
    env.after("toolu_1", **running("sleep 4 &"))
    env.before("toolu_2")
    put(env.output / "late.txt")
    env.after("toolu_2")
    first, second = env.records()
    assert codes(first) == ["no_snapshot", "left_process"]
    assert second["overlaps"] == [left_by("toolu_1")]


# ---------------------------------------------------------------------------
# Records that say they may be wrong
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("event, fields, code", [
    ("PostToolUse", {"tool_response": {"stdout": "", "stderr": "", "interrupted": True}}, "interrupted"),
    ("PostToolUseFailure", {"error": "x", "is_interrupt": True}, "interrupted"),
    ("PostToolUse", {"tool_input": {"command": SECRET, "run_in_background": True}, "tool_response": {}}, "background"),
])
def test_a_command_that_may_still_be_running_is_not_complete(env, event, fields, code):
    env.before("toolu_1")
    env.hook(event, "toolu_1", **fields)
    record = env.record()
    assert (record["capture"], codes(record)) == ("failed", [code])


def test_an_after_hook_without_a_snapshot(env):
    env.after("toolu_1")
    record = env.record()
    assert (record["capture"], codes(record)) == ("failed", ["no_snapshot"])


def test_a_missing_root_is_an_error_and_the_command_runs(env):
    env.temp.rmdir()
    assert env.before("toolu_1") is None
    env.after("toolu_1")
    record = env.record()
    assert record["capture"] == "failed"
    assert record["errors"] == [{"code": "root_missing", "path": "claude-1"}]


def test_an_optional_root_may_be_missing_and_may_appear(env):
    late = env.tmp / "late"
    env.options += ["--optional-root", str(late)]
    env.before("toolu_1")
    env.after("toolu_1")
    env.before("toolu_2")
    put(late / "a.txt")
    env.after("toolu_2")
    first, second = env.records()
    assert (first["capture"], second["capture"]) == ("complete", "complete")
    assert [entry["path"] for entry in second["added"]] == ["late/a.txt"]


def test_a_folder_that_cannot_be_listed_is_an_error(env):
    locked = env.output / "locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        assert env.before("toolu_1") is None
        env.after("toolu_1")
    finally:
        locked.chmod(0o700)
    record = env.record()
    assert record["capture"] == "failed"
    assert record["errors"] == [{"code": "unreadable", "path": "output/locked"}]


@pytest.mark.parametrize("arguments, stdin", [
    ([], ""),
    ([], "[]"),
    ([], json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "../x"})),
    (["--unknown"], "{}"),
])
def test_bad_input_never_refuses_the_command(env, arguments, stdin):
    done = env.call(*env.options, *arguments, stdin=stdin)
    assert done.returncode == 0
    assert list(json.loads(done.stdout)) == ["systemMessage"]


def test_an_unwritable_log_folder_never_refuses_the_command(env):
    (env.repo / "logs").write_text("", encoding="utf-8")
    assert list(env.before("toolu_1")) == ["systemMessage"]


# ---------------------------------------------------------------------------
# Coverage check
# ---------------------------------------------------------------------------

def test_check_passes_when_every_call_is_known(env):
    env.before("toolu_1")
    env.before("toolu_2")
    env.after("toolu_1")
    env.before("toolu_3")
    env.after("toolu_3")
    done = env.check([call_line("toolu_1"), call_line("toolu_2")], [call_line("toolu_3", side=True)])
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout == "3 Bash call(s), 3 fully known, 0 not\n"


@pytest.mark.parametrize("case, reason", [
    ("absent", "no record"),
    ("failed", "capture failed (no_snapshot)"),
    ("twice", "more than one record"),
    ("overlap", "overlapping"),
])
def test_check_lists_a_call_that_is_not_known(env, case, reason):
    if case in ("failed", "twice"):
        env.after("toolu_1")
    if case == "twice":
        env.after("toolu_1")
    if case == "overlap":
        env.before("toolu_1")
        env.before("toolu_2", session=S2)
        env.after("toolu_1")
    done = env.check([call_line("toolu_1")])
    assert done.returncode == 1
    first = done.stdout.splitlines()[0]
    assert first.startswith("toolu_1\t") and reason in first


@pytest.mark.parametrize("own_file", [True, False])
def test_check_covers_side_chain_calls(env, own_file):
    env.before("toolu_1")
    env.after("toolu_1")
    side = [call_line("toolu_side", side=True)]
    done = env.check([call_line("toolu_1")], side) if own_file else env.check([call_line("toolu_1"), *side])
    assert done.returncode == 1
    assert done.stdout.splitlines()[0] == "toolu_side\tno record"


def test_check_fails_on_a_transcript_line_it_cannot_read(env):
    env.transcript.write_text(json.dumps({"type": "user", "sessionId": S1}) + "\n{broken\n", encoding="utf-8")
    assert env.call("--check", str(env.transcript)).returncode == 1


@pytest.mark.parametrize("exists", [True, False])
def test_check_exits_2_on_bad_input(env, exists):
    if exists:
        env.transcript.write_text("", encoding="utf-8")
    assert env.call("--check", str(env.transcript)).returncode == 2


# ---------------------------------------------------------------------------
# doc_render at the same time as a command
# ---------------------------------------------------------------------------

RENDER = "mcp__doc_render__render_document"
RECALCULATE = "mcp__doc_render__recalculate_spreadsheet"
TOPIC = "output/final_outputs/t"
BUILD = "output/intermediate_outputs/t/build"
PAGE = f"{BUILD}/render/a.xlsx/run_1/page-1.png"
RENDERED = json.dumps({"pages": ["x"], "truncated": False})


def doc_tool(env, event, tool=RENDER, path=f"{TOPIC}/a.xlsx", **fields):
    assert env.hook(event, "toolu_d", tool=tool, **{"tool_input": {"file_path": path}, **fields}) is None


def doc_overlap(tool=RENDER, session=S1, path=f"{TOPIC}/a.xlsx"):
    return {"session_id": session, "tool_use_id": "toolu_d", "tool": tool, "path": path}


@pytest.mark.parametrize("doc_first", [True, False])
@pytest.mark.parametrize("tool, changed, overlaps", [
    (RENDER, PAGE, True),
    (RENDER, f"{TOPIC}/a.xlsx", False),
    (RENDER, f"{BUILD}/build.py", False),
    (RECALCULATE, f"{BUILD}/backup/a.xlsx/run_1/a.xlsx", True),
    (RECALCULATE, f"{TOPIC}/a.xlsx", True),
    (RECALCULATE, f"{TOPIC}/.recalc_x1/a.xlsx", True),
    (RECALCULATE, f"{TOPIC}/b.xlsx", False),
    (RECALCULATE, PAGE, False),
])
def test_a_change_where_doc_render_writes_is_an_overlap(env, doc_first, tool, changed, overlaps):
    if doc_first:
        doc_tool(env, "PreToolUse", tool)
        env.before("toolu_1")
    else:
        env.before("toolu_1")
        doc_tool(env, "PreToolUse", tool)
    put(env.repo / changed)
    result = RENDERED if tool == RENDER else json.dumps({"formulas": 1, "error_count": 0, "errors": [], "backup": "x"})
    doc_tool(env, "PostToolUse", tool, tool_response=result)
    env.after("toolu_1")
    record = env.record()
    assert [entry["path"] for entry in record["added"]] == [changed]
    assert record["overlaps"] == ([doc_overlap(tool)] if overlaps else [])


def test_a_deleted_folder_beside_the_workbook_is_an_overlap(env):
    staged = env.repo / TOPIC / ".recalc_x1" / "a.xlsx"
    put(staged)
    doc_tool(env, "PreToolUse", RECALCULATE)
    env.before("toolu_1")
    staged.unlink()
    env.after("toolu_1")
    record = env.record()
    assert (len(record["deleted"]), record["overlaps"]) == (1, [doc_overlap(RECALCULATE)])


def test_a_temporary_folder_of_doc_render_is_an_overlap(env):
    env.before("toolu_1")
    doc_tool(env, "PreToolUse")
    put(env.temp / "doc_render_x1" / "input.xlsx")
    env.after("toolu_1")
    assert env.record()["overlaps"] == [doc_overlap()]


def test_a_doc_render_call_of_another_session_counts(env):
    env.before("toolu_1")
    doc_tool(env, "PreToolUse", session=S2)
    put(env.repo / PAGE)
    env.after("toolu_1")
    assert env.record()["overlaps"] == [doc_overlap(session=S2)]


@pytest.mark.parametrize("absolute", [True, False])
def test_doc_render_paths_start_at_the_repo_root(env, absolute):
    path = f"{TOPIC}/../t/a.xlsx"
    doc_tool(env, "PreToolUse", path=str(env.repo / path) if absolute else path)
    env.before("toolu_1")
    put(env.repo / PAGE)
    env.after("toolu_1")
    assert env.record()["overlaps"] == [doc_overlap()]


@pytest.mark.parametrize("path", ["/nowhere/final_outputs/t/a.xlsx", "output/a.xlsx", "output/t/a.xlsx", "~/a.xlsx"])
def test_a_file_that_doc_render_refuses_is_no_open_call(env, path):
    doc_tool(env, "PreToolUse", path=path)
    assert list((env.repo / "logs").rglob("*.doc.*")) == []


def test_a_doc_render_call_without_a_path_may_have_made_any_change(env):
    doc_tool(env, "PreToolUse", tool_input={"file_path": 5})
    env.before("toolu_1")
    put(env.output / "a.txt")
    env.after("toolu_1")
    assert env.record()["overlaps"] == [doc_overlap(path=None)]


def after_doc_render(env, prompt="p1"):
    """The overlaps of a later command that has a change where doc_render writes."""
    env.before("toolu_1", prompt_id=prompt)
    put(env.repo / PAGE)
    env.after("toolu_1", prompt_id=prompt)
    return env.record()["overlaps"]


@pytest.mark.parametrize("event, fields", [
    ("PostToolUse", {"tool_response": RENDERED}),
    ("PostToolUse", {"tool_response": [{"type": "text", "text": RENDERED}]}),
    ("PostToolUse", {"tool_response": f"Error: Refused: {SECRET}"}),
    ("PostToolUseFailure", {"error": f"Refused: {SECRET}"}),
    ("PostToolBatch", {"tool_calls": [{"tool_name": RENDER, "tool_use_id": "toolu_d", "tool_response": RENDERED}]}),
])
def test_a_doc_render_call_that_is_over_is_no_overlap(env, event, fields):
    doc_tool(env, "PreToolUse")
    doc_tool(env, event, **fields)
    assert after_doc_render(env) == []


@pytest.mark.parametrize("prompt", ["p1", "p2"])
@pytest.mark.parametrize("event, fields", [
    (None, {}),
    ("PostToolUse", {"tool_response": f"moved to the background {SECRET}"}),
    ("PostToolUseFailure", {"error": f"timed out {SECRET}"}),
    ("PostToolBatch", {"tool_calls": [{"tool_name": RENDER, "tool_use_id": "toolu_d", "tool_response": "timed out"}]}),
])
def test_a_doc_render_call_that_may_still_run_stays_open(env, event, fields, prompt):
    """Also after a new prompt, because an interrupt does not stop the server."""
    doc_tool(env, "PreToolUse")
    if event is not None:
        doc_tool(env, event, **fields)
    assert after_doc_render(env, prompt) == [doc_overlap()]


def test_a_doc_render_call_is_given_up_after_the_time_limit(env):
    doc_tool(env, "PreToolUse")
    os.utime(env.command_file.with_name(f"{S1}.doc.toolu_d.json"), (0, 0))
    assert after_doc_render(env) == []


# ---------------------------------------------------------------------------
# What doc_render wrote
# ---------------------------------------------------------------------------

WORKBOOK = f"{TOPIC}/a.xlsx"
BACKUP = f"{BUILD}/backup/a.xlsx/run_1/a.xlsx"


def entry_of(path, text):
    return {"path": path, "type": "file", "size": len(text), "sha256": sha(text)}


def pages(env, *paths):
    return json.dumps({"pages": [str(env.repo / path) for path in paths], "truncated": False})


def recalculated(env, backup=BACKUP):
    return json.dumps({"formulas": 1, "error_count": 0, "errors": [{"cell": SECRET}], "backup": str(env.repo / backup)})


def batch(tool, response):
    return {"tool_calls": [{"tool_name": tool, "tool_use_id": "toolu_d", "tool_response": response}]}


def test_the_page_images_are_recorded(env):
    second = PAGE.replace("page-1", "page-2")
    doc_tool(env, "PreToolUse")
    put(env.repo / PAGE, "one")
    put(env.repo / second, "two")
    doc_tool(env, "PostToolUse", tool_response=pages(env, PAGE, second))
    (record,) = env.records()
    assert (record["tool_use_id"], record["session_id"], record["tool"]) == ("toolu_d", S1, RENDER)
    assert (record["result"], record["capture"], record["errors"], record["overlaps"]) == ("succeeded", "complete", [], [])
    assert (record["outside_sandbox"], record["watched_folders"]) == (None, None)
    assert record["added"] == [entry_of(PAGE, "one"), entry_of(second, "two")]
    assert [record[key] for key in CHANGES[1:]] == [[], [], [], []]
    assert list(env.command_file.parent.iterdir()) == []


def test_the_backup_and_the_workbook_are_recorded(env):
    put(env.repo / WORKBOOK, "old")
    doc_tool(env, "PreToolUse", RECALCULATE)
    put(env.repo / BACKUP, "old")
    put(env.repo / WORKBOOK, "new")
    doc_tool(env, "PostToolUse", RECALCULATE, tool_response=recalculated(env))
    (record,) = env.records()
    assert (record["capture"], record["tool"]) == ("complete", RECALCULATE)
    assert (record["added"], record["changed"]) == ([entry_of(BACKUP, "old")], [entry_of(WORKBOOK, "new")])


def test_a_render_without_pages_has_empty_lists(env):
    doc_tool(env, "PreToolUse")
    doc_tool(env, "PostToolUse", tool_response=pages(env))
    (record,) = env.records()
    assert (record["capture"], [record[key] for key in CHANGES]) == ("complete", [[], [], [], [], []])


@pytest.mark.parametrize("readable", [True, False])
def test_two_hooks_after_one_call_give_one_record(env, readable):
    """PostToolBatch records the call if PostToolUse could not read its result."""
    doc_tool(env, "PreToolUse")
    put(env.repo / PAGE, "one")
    result = pages(env, PAGE)
    doc_tool(env, "PostToolUse", tool_response=[{"type": "text", "text": result}] if readable else {"odd": SECRET})
    doc_tool(env, "PostToolBatch", **batch(RENDER, result))
    (record,) = env.records()
    assert record["added"] == [entry_of(PAGE, "one")]


@pytest.mark.parametrize("case, code, added", [
    ("missing", "no_such_file", [PAGE]),
    ("link", "no_such_file", [PAGE]),
    ("folder", "no_such_file", [PAGE]),
    ("elsewhere", "unexpected_path", []),
    ("climbing", "unexpected_path", []),
    ("outside", "unexpected_path", []),
    ("number", "unexpected_path", []),
    ("no list", "unexpected_path", []),
])
def test_a_page_that_cannot_be_hashed_makes_the_record_fail(env, case, code, added):
    put(env.output / "a.txt")
    put(env.tmp / "a.png")
    (env.repo / PAGE).parent.mkdir(parents=True)
    if case == "link":
        os.symlink(env.output / "a.txt", env.repo / PAGE)
    if case == "folder":
        (env.repo / PAGE).mkdir()
    named = {"elsewhere": [str(env.output / "a.txt")], "climbing": [f"{env.repo / BUILD}/render/../../../../a.txt"],
             "outside": [str(env.tmp / "a.png")], "number": [5], "no list": 5}.get(case, [str(env.repo / PAGE)])
    doc_tool(env, "PreToolUse")
    doc_tool(env, "PostToolUse", tool_response=json.dumps({"pages": named, "truncated": False}))
    (record,) = env.records()
    assert (record["capture"], codes(record)) == ("failed", [code])
    assert [(entry["path"], entry["sha256"]) for entry in record["added"]] == [(path, None) for path in added]


def test_a_page_that_cannot_be_read_makes_the_record_fail(env):
    page = env.repo / PAGE
    put(page)
    page.chmod(0)
    try:
        doc_tool(env, "PreToolUse")
        doc_tool(env, "PostToolUse", tool_response=pages(env, PAGE))
    finally:
        page.chmod(0o600)
    (record,) = env.records()
    assert (codes(record), record["added"][0]["sha256"]) == (["unreadable"], None)


def test_a_missing_workbook_makes_the_record_fail(env):
    doc_tool(env, "PreToolUse", RECALCULATE)
    put(env.repo / BACKUP, "old")
    doc_tool(env, "PostToolUse", RECALCULATE, tool_response=recalculated(env))
    (record,) = env.records()
    assert (codes(record), record["added"]) == (["no_such_file"], [entry_of(BACKUP, "old")])


def test_a_call_whose_file_is_not_known_has_a_failed_record(env):
    doc_tool(env, "PreToolUse", tool_input={"file_path": 5})
    doc_tool(env, "PostToolUse", tool_response=pages(env))
    (record,) = env.records()
    assert (record["capture"], codes(record)) == ("failed", ["unknown_target"])


@pytest.mark.parametrize("before, event, fields", [
    (True, "PostToolUseFailure", {"error": f"Refused: {SECRET}"}),
    (True, "PostToolUse", {"tool_response": f"timed out {SECRET}"}),
    (False, "PostToolUse", {"tool_response": RENDERED}),
])
def test_a_call_that_wrote_nothing_or_is_not_clear_has_no_record(env, before, event, fields):
    if before:
        doc_tool(env, "PreToolUse")
    doc_tool(env, event, **fields)
    assert not (env.repo / "logs" / "steps" / f"{S1}.jsonl").exists()


def test_the_check_of_the_commands_ignores_doc_render(env):
    """Also if the record of the doc_render call failed."""
    doc_tool(env, "PreToolUse")
    doc_tool(env, "PostToolUse", tool_response=RENDERED)
    env.before("toolu_1")
    env.after("toolu_1")
    call = call_line("toolu_d")
    call["message"]["content"][0]["name"] = RENDER
    done = env.check([call, call_line("toolu_1")])
    assert (done.returncode, done.stdout) == (0, "1 Bash call(s), 1 fully known, 0 not\n")
