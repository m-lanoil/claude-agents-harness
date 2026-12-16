"""Tests for scripts/context_size.py: what is saved, the size that is printed, and the cases
where no size may be printed.

The script runs as a separate process from a working directory outside the repo, against a fake
projects folder and a fake repo root. Every call checks that no message text and no path shows up."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "context_size.py"
VARIABLE = "CLAUDE_CODE_SESSION_ID"
SECRET = "SECRET-TEXT-5c9e"
S1 = "11111111-1111-4111-8111-111111111111"
S2 = "22222222-2222-4222-8222-222222222222"
S3 = "33333333-3333-4333-8333-333333333333"


# Cut-down transcript lines with placeholder text.

def reply(message_id, context, model="model-a", **extra):
    return {"type": "assistant", "isSidechain": False, "timestamp": "2026-12-01T10:00:00.000Z",
            "message": {"id": message_id, "model": model, "content": [{"type": "text", "text": SECRET}],
                        "usage": {"input_tokens": 2, "cache_read_input_tokens": context - 12,
                                  "cache_creation_input_tokens": 10, "output_tokens": 7}}, **extra}


def synthetic():
    line = reply("msg_synthetic", 12, model="<synthetic>")
    line["message"]["usage"] = {"input_tokens": 0, "output_tokens": 0}
    return line


def compaction(before, ts="2026-12-01T10:10:00.000Z", trigger="auto", after=1000):
    return [{"type": "system", "subtype": "compact_boundary", "isSidechain": False, "timestamp": ts,
             "compactMetadata": {"trigger": trigger, "preTokens": before, "postTokens": after}},
            {"type": "user", "isCompactSummary": True, "message": {"role": "user", "content": SECRET}}]


def saved_entry(session_id, before, model="model-a", ts="2026-12-01T10:10:00.000Z", trigger="auto", after=1000):
    return {"ts": ts, "session_id": session_id, "model": model, "trigger": trigger,
            "tokens_before": before, "tokens_after": after}


class Env:
    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.projects = tmp_path / "projects"
        self.repo = tmp_path / "repo"
        self.saved_path = self.repo / "logs" / "compactions.jsonl"
        self.projects.mkdir()
        self.saved_path.parent.mkdir(parents=True)

    def transcript(self, session_id, *rows, folder="-project-one"):
        path = self.projects / folder / f"{session_id}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        return path

    def saved(self):
        if not self.saved_path.is_file():
            return []
        return [json.loads(line) for line in self.saved_path.read_text(encoding="utf-8").split("\n") if line]

    def call(self, *args, variable=None):
        environment = {key: value for key, value in os.environ.items() if key != VARIABLE}
        if variable is not None:
            environment[VARIABLE] = variable
        done = subprocess.run(
            [sys.executable, str(SCRIPT), "--projects-root", str(self.projects), "--repo-root", str(self.repo), *args],
            capture_output=True, text=True, cwd=self.tmp, env=environment, timeout=60)
        shown = done.stdout + done.stderr
        kept = self.saved_path.read_text(encoding="utf-8") if self.saved_path.is_file() else ""
        assert SECRET not in shown + kept
        assert str(self.tmp) not in shown + kept and "-project-" not in shown + kept
        assert "Traceback" not in shown
        assert "limit" not in shown
        return done


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


# ---------------------------------------------------------------------------
# Size and comparison
# ---------------------------------------------------------------------------

def test_size_next_to_the_smallest_automatic_compaction_of_the_model(env):
    env.transcript(S1, reply("msg_a", 5000), reply("msg_b", 61234), reply("msg_side", 99999, isSidechain=True),
                   synthetic())
    env.transcript(S2, reply("msg_a", 1), *compaction(300000), reply("msg_b", 2),
                   *compaction(200000, ts="2026-12-01T11:00:00.000Z"),
                   *compaction(150, ts="2026-12-01T12:00:00.000Z", trigger="manual"))
    env.transcript(S3, reply("msg_a", 1, model="model-b"), *compaction(100))
    done = env.call("--session-id", S1)
    assert done.returncode == 0, done.stderr
    assert f"session: {S1}\nmodel: model-a\ncontext size at the last reply: 61234 tokens\n" in done.stdout
    assert "smallest automatic compaction of this model: at 200000 tokens" in done.stdout


def test_no_compaction_known_for_the_model(env):
    env.transcript(S1, reply("msg_a", 5000))
    env.transcript(S3, reply("msg_a", 1, model="model-b"), *compaction(100))
    done = env.call("--session-id", S1)
    assert done.returncode == 0
    assert "smallest automatic compaction of this model: none known" in done.stdout


def test_the_running_session_is_the_default_and_the_option_wins(env):
    env.transcript(S1, reply("msg_a", 5000))
    env.transcript(S2, reply("msg_a", 6000))
    assert "last reply: 5000 tokens" in env.call(variable=S1).stdout
    assert "last reply: 6000 tokens" in env.call("--session-id", S2, variable=S1).stdout


def test_size_after_a_compaction_is_that_of_the_next_reply(env):
    env.transcript(S1, reply("msg_a", 200000), *compaction(201000), reply("msg_b", 52000))
    assert "last reply: 52000 tokens" in env.call("--session-id", S1).stdout


def test_session_in_two_folders_is_saved_once_and_read_from_the_newest(env):
    old = env.transcript(S1, reply("msg_a", 5000), *compaction(6000), reply("msg_b", 1000))
    new = env.transcript(S1, reply("msg_a", 5000), *compaction(6000), reply("msg_b", 1000), reply("msg_c", 2000),
                         folder="-project-a")
    os.utime(old, ns=(10**18, 10**18))
    os.utime(new, ns=(2 * 10**18, 2 * 10**18))
    assert "last reply: 2000 tokens" in env.call("--session-id", S1).stdout
    assert env.saved() == [saved_entry(S1, 6000)]


# ---------------------------------------------------------------------------
# No size is printed that was not read
# ---------------------------------------------------------------------------

NO_USAGE = reply("msg_b", 5000)
del NO_USAGE["message"]["usage"]


@pytest.mark.parametrize("rows, reason", [
    (None, "no transcript found"),
    ([synthetic()], "no model reply yet"),
    ([reply("msg_a", 5000), NO_USAGE], "reports no size"),
    ([reply("msg_a", 5000), *compaction(5100)], "compacted after its last reply"),
])
def test_unknown_size_exits_3_without_a_size(env, rows, reason):
    if rows is not None:
        env.transcript(S1, *rows)
    done = env.call("--session-id", S1)
    assert done.returncode == 3
    assert reason in done.stderr
    assert "context size" not in done.stdout and "5000" not in done.stdout + done.stderr


@pytest.mark.parametrize("variable", [None, "", "../x y"])
def test_without_a_usable_session_id_exits_3_but_saves(env, variable):
    env.transcript(S2, reply("msg_a", 1), *compaction(300))
    done = env.call(variable=variable)
    assert done.returncode == 3 and VARIABLE in done.stderr
    assert "../x y" not in done.stderr
    assert env.saved() == [saved_entry(S2, 300)]


def test_unreadable_transcript_of_the_session_exits_3(env):
    env.transcript(S1).write_bytes(b"\xff\xfe" + SECRET.encode("utf-8"))
    done = env.call("--session-id", S1)
    assert done.returncode == 3
    assert "1 transcript(s) could not be read" in done.stderr


def test_missing_projects_folder_exits_3(env):
    env.projects.rmdir()
    assert env.call("--session-id", S1).returncode == 3


def test_bad_session_option_exits_2_and_saves_nothing(env):
    env.transcript(S2, reply("msg_a", 1), *compaction(300))
    assert env.call("--session-id", "../x").returncode == 2
    assert env.saved() == []


# ---------------------------------------------------------------------------
# Saving
# ---------------------------------------------------------------------------

def test_compactions_are_saved_once_and_outlive_their_transcript(env):
    env.transcript(S1, reply("msg_a", 5000))
    gone = env.transcript(S2, reply("msg_a", 1), *compaction(400, ts="2026-12-01T12:00:00.000Z"),
                          *compaction(300, after=20))
    expected = [saved_entry(S2, 300, after=20), saved_entry(S2, 400, ts="2026-12-01T12:00:00.000Z")]
    assert "2 newly saved, 2 saved in total" in env.call("--session-id", S1).stdout
    assert env.saved() == expected
    gone.unlink()
    env.transcript(S3, reply("msg_a", 1), *compaction(700))
    done = env.call("--session-id", S1)
    assert "1 newly saved, 3 saved in total" in done.stdout
    assert env.saved() == [*expected, saved_entry(S3, 700)]
    assert "at 300 tokens" in done.stdout


def test_subagent_transcripts_are_left_out(env):
    env.transcript(S1, reply("msg_a", 5000))
    env.transcript("agent-1", reply("msg_a", 1), *compaction(300), folder=f"-project-one/{S1}/subagents")
    assert env.call("--session-id", S1).returncode == 0
    assert env.saved() == []


def test_an_unreadable_transcript_does_not_stop_the_others(env):
    env.transcript(S1, reply("msg_a", 5000))
    env.transcript(S2).write_bytes(b"\xff\xfe")
    env.transcript(S3, reply("msg_a", 1), *compaction(300))
    done = env.call("--session-id", S1)
    assert done.returncode == 0
    assert env.saved() == [saved_entry(S3, 300)]


def test_an_unfinished_saved_line_does_not_swallow_a_new_one(env):
    env.saved_path.write_text('{"ts": "2026', encoding="utf-8")
    env.transcript(S1, reply("msg_a", 5000), *compaction(5100), reply("msg_b", 100))
    done = env.call("--session-id", S1)
    assert done.returncode == 0 and "1 saved line(s) not a JSON object" in done.stderr
    lines = env.saved_path.read_text(encoding="utf-8").split("\n")
    assert lines[0] == '{"ts": "2026' and json.loads(lines[1]) == saved_entry(S1, 5100)
    assert "0 newly saved, 1 saved in total" in env.call("--session-id", S1).stdout


def test_failed_saving_still_prints_the_size_and_exits_4(env):
    env.saved_path.parent.rmdir()
    env.transcript(S1, reply("msg_a", 5000), *compaction(5100), reply("msg_b", 100))
    done = env.call("--session-id", S1)
    assert done.returncode == 4
    assert "last reply: 100 tokens" in done.stdout and "not looked up" in done.stdout
    assert "could not be read or written (FileNotFoundError)" in done.stderr
