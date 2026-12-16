"""Tests for scripts/check_live_gates.py: the Stop hook's check of the ending turn, its
activation, its error handling and the dismissals.

The script runs as a separate process, as Claude Code runs it, from a working directory
outside the repo, against a fake repo root and cut-down transcripts with placeholder text."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
SCRIPT = SCRIPT_DIR / "check_live_gates.py"
SECRET = "SECRET-PROMPT-7e1c"
S1 = "11111111-1111-4111-8111-111111111111"
TASK = "2026-12-09-example-task"
TOPIC = "topic_x"


# Transcript lines. Times are minutes after 10:00 on 2026-12-09.

def at(minute, second="00.000"):
    return f"2026-12-09T10:{minute:02d}:{second}Z"


def owner(text, ts):
    return {"type": "user", "isSidechain": False, "timestamp": ts, "origin": {"kind": "human"},
            "message": {"role": "user", "content": f"{text} {SECRET}"}}


def notification(ts):
    return {"type": "user", "isSidechain": False, "timestamp": ts, "origin": {"kind": "task-notification"},
            "message": {"role": "user", "content": f"<task-notification>wrong {SECRET}</task-notification>"}}


def assistant(text, ts, stop_reason="end_turn"):
    return {"type": "assistant", "isSidechain": False, "timestamp": ts,
            "message": {"role": "assistant", "stop_reason": stop_reason,
                        "content": [{"type": "text", "text": f"{SECRET} {text}"}]}}


def dialog(tool_id, ts):
    return {"type": "assistant", "isSidechain": False, "timestamp": ts,
            "message": {"role": "assistant", "stop_reason": "tool_use",
                        "content": [{"type": "tool_use", "id": tool_id, "name": "AskUserQuestion", "input": {}}]}}


def answer(tool_id, ts):
    return {"type": "user", "isSidechain": False, "timestamp": ts,
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_id,
                                                     "content": SECRET}]}}


def compaction(ts):
    """The marker and the summary that Claude Code writes when it compacts the context."""
    return [{"type": "system", "subtype": "compact_boundary", "isSidechain": False, "timestamp": ts,
             "compactMetadata": {"trigger": "auto"}},
            {"type": "user", "isSidechain": False, "isCompactSummary": True, "timestamp": ts,
             "message": {"role": "user", "content": f"The owner said: wrong, fix it {SECRET}"}}]


def approval_rows():
    """Line 3 is an owner answer to a question, in the turn that is ending."""
    return [owner("Start.", at(0)), assistant("Approve the brief?", at(1)),
            owner("yes", at(2, "00.500")), assistant("Done.", at(3))]


def event(name, ts, decision=None):
    return {"event": name, "ts": ts, "data": {"decision": decision}}


class Env:
    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.repo = tmp_path / "repo"
        self.logs = self.repo / "logs"
        self.logs.mkdir(parents=True)
        self.outputs = self.repo / "output" / "intermediate_outputs"
        self.transcript = tmp_path / f"{S1}.jsonl"
        self.log = self.logs / "active_task_log_example.md"
        self.log.write_text("# log\n", encoding="utf-8")

    def rows(self, rows):
        self.transcript.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    def live(self, *events, topic=TOPIC):
        folder = self.outputs / topic
        folder.mkdir(parents=True, exist_ok=True)
        text = "".join(json.dumps(e) + "\n" for e in events)
        (folder / f"trace_live_{TASK}.jsonl").write_text(text, encoding="utf-8")

    def call(self, *args, stdin=""):
        done = subprocess.run([sys.executable, str(SCRIPT), "--repo-root", str(self.repo), *args],
                              input=stdin, capture_output=True, text=True, cwd=self.tmp, timeout=60)
        assert SECRET not in done.stdout + done.stderr
        return done

    def stop(self, **fields):
        """The hook's JSON output for a stop of this session, or None if it printed nothing."""
        payload = {"session_id": S1, "transcript_path": str(self.transcript), "hook_event_name": "Stop",
                   "stop_hook_active": False, "last_assistant_message": SECRET, **fields}
        done = self.call(stdin=json.dumps(payload))
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout) if done.stdout.strip() else None

    def dismiss(self, flag_id, reason="not a decision", topic=TOPIC, task=TASK):
        return self.call("--dismiss", flag_id, "--topic", topic, "--task-id", task, "--reason", reason)


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def flagged(output):
    """The line numbers of the flags in a block decision; [] if the turn may end."""
    if output is None:
        return []
    assert output["decision"] == "block"
    return [int(line.split(" ")[1].split(":")[1]) for line in output["reason"].split("\n")
            if line.startswith(f"- {S1}:")]


# ---------------------------------------------------------------------------
# Check
# ---------------------------------------------------------------------------

def test_unrecorded_answer_sends_claude_back(env):
    env.rows(approval_rows())
    output = env.stop()
    assert flagged(output) == [3]
    reason = output["reason"]
    assert f"- {S1}:3 at 2026-12-09T10:02:00Z: needs a gate event" in reason
    assert "scripts/trace_event.py" in reason and "check_live_gates.py --dismiss" in reason


def test_recorded_gate_lets_the_turn_end(env):
    env.rows(approval_rows())
    env.live(event("gate", "2026-12-09T10:02:30Z", "approved"))
    assert env.stop() is None


def test_a_stop_after_a_reminder_lets_the_turn_end(env):
    env.rows(approval_rows())
    assert env.stop(stop_hook_active=True) is None


@pytest.mark.parametrize("events, lines", [
    ([], [3]),
    ([event("gate", at(3), "approved")], [3]),
    ([event("gate", at(3), "revised")], []),
    ([event("correction", at(3))], []),
])
def test_correction_words_need_a_correction_or_a_revising_gate(env, events, lines):
    env.rows([owner("Start.", at(0)), assistant("Done.", at(1)),
              owner("that is wrong", at(2)), assistant("Changed.", at(4))])
    env.live(*events)
    output = env.stop()
    assert flagged(output) == lines
    if lines:
        assert "needs a correction event, or a gate event with decision revised or rejected" in output["reason"]


def test_dialog_answer_needs_a_gate(env):
    env.rows([owner("Start.", at(0)), dialog("toolu_q1", at(1)), answer("toolu_q1", at(2)),
              assistant("Done.", at(3))])
    assert flagged(env.stop()) == [3]


def test_answers_of_earlier_turns_are_not_checked(env):
    env.rows(approval_rows() + [owner("Go on.", at(4)), assistant("Ok.", at(5))])
    assert env.stop() is None


def test_prompt_of_an_interrupted_turn_is_checked_with_the_next(env):
    # No assistant message ended the turn of line 3, so no Stop hook ran for it.
    env.rows(approval_rows()[:3] + [assistant("Working.", at(3), stop_reason="tool_use"),
                                    owner("Go on.", at(4)), assistant("Ok.", at(5))])
    assert flagged(env.stop()) == [3]


def test_turn_started_by_a_notification_does_not_repeat_a_reminder(env):
    env.rows(approval_rows() + [notification(at(4)), assistant("Noted.", at(5))])
    assert env.stop() is None


def test_notification_inside_the_turn_does_not_hide_an_answer(env):
    env.rows(approval_rows()[:3] + [assistant("Working.", at(3), stop_reason="tool_use"),
                                    notification(at(4)), assistant("Done.", at(5))])
    assert flagged(env.stop()) == [3]


def test_compaction_summary_raises_no_flag(env):
    # One compaction inside the turn and one between two turns, after a question.
    env.rows([owner("Start.", at(0)), assistant("Working.", at(1), stop_reason="tool_use"), *compaction(at(2)),
              assistant("Which one?", at(3))])
    assert env.stop() is None
    env.rows(approval_rows()[:2] + compaction(at(2)) + [assistant("Noted.", at(3))])
    assert env.stop() is None


def test_answer_after_a_compaction_is_matched_to_the_question_before_it(env):
    env.rows(approval_rows()[:2] + compaction(at(2)) + [owner("yes", at(3)), assistant("Done.", at(4))])
    assert flagged(env.stop()) == [5]
    env.live(event("gate", at(3), "approved"))
    assert env.stop() is None


def test_gate_dated_after_the_last_transcript_line_counts(env):
    env.rows(approval_rows()[:3])
    env.live(event("gate", at(9), "approved"))
    assert env.stop() is None


def test_event_recorded_at_the_flag_time_clears_an_earlier_answer(env):
    env.rows([owner("Start.", at(0)), dialog("toolu_q1", at(1)), answer("toolu_q1", at(2, "00.700")),
              dialog("toolu_q2", at(3)), answer("toolu_q2", at(4)), assistant("Done.", at(5))])
    second = event("gate", at(4, "30.000"), "approved")
    env.live(second)
    output = env.stop()
    assert flagged(output) == [3]
    flag_time = output["reason"].split(f"- {S1}:3 at ")[1].split("Z")[0] + "Z"
    env.live(second, event("gate", flag_time, "approved"))
    assert env.stop() is None


def test_reminder_cannot_raise_a_flag_itself(env, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT_DIR))
    import export_trace

    env.rows([owner("Start.", at(0)), assistant("Approve?", at(1)), owner("yes", at(2)),
              owner("that is wrong", at(3)), assistant("Done.", at(4))])
    output = env.stop()
    assert flagged(output) == [3, 4]
    assert export_trace.CORRECTION_WORDS.search(output["reason"]) is None
    assert not export_trace.ends_with_question(output["reason"])


# ---------------------------------------------------------------------------
# Active only while a task is open
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("live_ts, lines", [
    (None, []),
    ("2026-12-09T09:59:59Z", []),
    ("2026-12-09T10:00:01Z", [3]),
])
def test_without_a_task_log_a_live_event_of_this_session_activates_the_check(env, live_ts, lines):
    env.log.unlink()
    env.rows(approval_rows())
    if live_ts is not None:
        env.live(event("rule_change", live_ts), topic="another_topic")
    assert flagged(env.stop()) == lines


# ---------------------------------------------------------------------------
# Errors never keep a turn open
# ---------------------------------------------------------------------------

def hook_input(**fields):
    return json.dumps({"session_id": S1, **fields})


@pytest.mark.parametrize("stdin", [
    "",
    "{not json",
    "[]",
    "{}",
    hook_input(transcript_path="/nonexistent-dir-for-test/t.jsonl"),
])
def test_bad_input_lets_the_turn_end_with_a_note(env, stdin):
    done = env.call(stdin=stdin)
    assert done.returncode == 0
    assert list(json.loads(done.stdout)) == ["systemMessage"]


def test_unreadable_transcript_lets_the_turn_end_with_a_note(env):
    env.transcript.write_bytes(b"\xff\xfe" + SECRET.encode("utf-8"))
    assert list(env.stop()) == ["systemMessage"]


def test_unexpected_argument_lets_the_turn_end_with_a_note(env):
    done = env.call("--bogus")
    assert done.returncode == 0
    assert list(json.loads(done.stdout)) == ["systemMessage"]


# ---------------------------------------------------------------------------
# Dismiss
# ---------------------------------------------------------------------------

def test_dismissal_in_any_topic_clears_the_flag(env, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT_DIR))
    import export_trace

    env.rows(approval_rows())
    (env.outputs / "another_topic").mkdir(parents=True)
    done = env.dismiss(f"{S1}:3", reason="small talk", topic="another_topic")
    assert done.returncode == 0, done.stderr
    path = env.outputs / "another_topic" / f"trace_dismissed_{TASK}.txt"
    assert export_trace.read_dismissals(path) == {f"{S1}:3": "small talk"}
    assert env.stop() is None


def test_dismissal_is_one_line_after_the_existing_ones(env):
    env.live()
    path = env.outputs / TOPIC / f"trace_dismissed_{TASK}.txt"
    path.write_text(f"# notes\n{S1}:9\told", encoding="utf-8")
    assert env.dismiss(f"{S1}:3", reason=" a\n\tb c ").returncode == 0
    assert path.read_text(encoding="utf-8") == f"# notes\n{S1}:9\told\n{S1}:3\ta b c\n"


@pytest.mark.parametrize("fields", [
    {"flag_id": "no-line-number"},
    {"flag_id": f"{S1}:0"},
    {"reason": " \n"},
    {"topic": "absent_topic"},
    {"topic": "../x"},
    {"task": "example"},
])
def test_bad_dismissals_exit_2_and_write_nothing(env, fields):
    env.live()
    assert env.dismiss(**{"flag_id": f"{S1}:3", **fields}).returncode == 2
    assert list(env.repo.rglob("trace_dismissed_*")) == []


def test_dismiss_needs_every_option(env):
    env.live()
    done = env.call("--dismiss", f"{S1}:3", "--topic", TOPIC)
    assert done.returncode == 2 and "--reason" in done.stderr
