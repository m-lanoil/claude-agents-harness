"""Tests for scripts/trace_steps.py: the step list, the context, the self-check and the command line.

Transcripts and capture records are made up. Every run of Env.build and Env.call checks that the
marker text, which stands in every command, query, pattern, result and prompt, is in no output."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
SCHEMA_PATH = SCRIPT_DIR.parent / "contracts" / "trace.v0.3.schema.json"
SECRET = "SECRET-TEXT-8d21"
S1 = "11111111-1111-4111-8111-111111111111"
S2 = "22222222-2222-4222-8222-222222222222"
S3 = "33333333-3333-4333-8333-333333333333"
DOCS = "mcp__docs_fetcher__"
EMPTY = {"added": [], "changed": [], "deleted": [], "generated": [], "uncredited": []}
SHA = "a" * 64
END = {"type": "cost-state", "totalCostUSD": 0.5, "totalDuration": 1000}


def copied(value):
    return json.loads(json.dumps(value))


# ---------------------------------------------------------------------------
# Transcript lines and capture records
# ---------------------------------------------------------------------------

def at(second):
    return f"2026-12-01T10:{second // 60:02d}:{second % 60:02d}.000Z"


def use(call_id, name="Read", **given):
    return {"type": "tool_use", "id": call_id, "name": name, "input": given}


def reply(message_id, *calls, context=1000, output=10, second=0, **extra):
    return {"type": "assistant", "isSidechain": False, "timestamp": at(second), "cwd": "/nowhere",
            "message": {"id": message_id, "model": "model-a", "content": list(calls) or [{"type": "text", "text": SECRET}],
                        "usage": {"input_tokens": 0, "cache_read_input_tokens": context,
                                  "cache_creation_input_tokens": 0, "output_tokens": output}}, **extra}


def result(call_id, content=SECRET, error=None, second=1, **extra):
    block = {"type": "tool_result", "tool_use_id": call_id, "content": content}
    if error is not None:
        block["is_error"] = error
    return {"type": "user", "isSidechain": False, "timestamp": at(second),
            "message": {"role": "user", "content": [block]}, "permissionDecision": {"decision": "accept"}, **extra}


def refused(call_id, kind=None, decision="reject"):
    extra = {} if kind is None else {"toolDenialKind": kind}
    return result(call_id, error=True, **{**extra, "permissionDecision": {"decision": decision}})


def prompt(length=len(SECRET)):
    return {"type": "user", "isSidechain": False, "timestamp": at(0),
            "message": {"role": "user", "content": (SECRET * length)[:length]}}


def compaction(second=30):
    return {"type": "system", "subtype": "compact_boundary", "isSidechain": False, "timestamp": at(second),
            "content": SECRET, "compactMetadata": {"trigger": "auto", "preTokens": 5000, "postTokens": 100}}


def side(*rows):
    return [{**row, "isSidechain": True, "agentId": "a1"} for row in rows]


def record(call_id, **fields):
    return {"tool_use_id": call_id, "session_id": S1, "agent_id": None, "result": "succeeded", "capture": "complete",
            "errors": [], "overlaps": [], **copied(EMPTY), "outside_sandbox": False,
            "watched_folders": ["workers/developer", "output", "lab"], **fields}


def changed_file(path="output/a.txt"):
    return {"path": path, "type": "file", "size": 3, "sha256": SHA}


class Env:
    def __init__(self, tmp_path, ts):
        self.ts = ts
        self.tmp = tmp_path
        self.repo = tmp_path / "repo"
        self.lab = tmp_path / "lab"
        self.transcripts = tmp_path / "projects" / "-one"
        for folder in (self.repo / "logs" / "steps", self.repo / "output", self.lab, self.transcripts):
            folder.mkdir(parents=True)

    @staticmethod
    def write(path, rows):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join((row if isinstance(row, str) else json.dumps(row)) + "\n" for row in rows), encoding="utf-8")
        return path

    def transcript(self, *rows, session=S1, ended=True):
        """Write a session's transcript. Unless it is empty, the line that ends a session is added."""
        return self.write(self.transcripts / f"{session}.jsonl", [*rows, END] if rows and ended else rows)

    def subagent(self, *rows, name="a1", tool_use_id=None, session=S1):
        path = self.write(self.transcripts / session / "subagents" / f"agent-{name}.jsonl", side(*rows))
        meta = {"agentType": "x"} if tool_use_id is None else {"agentType": "x", "toolUseId": tool_use_id}
        path.with_name(f"agent-{name}.meta.json").write_text(json.dumps(meta), encoding="utf-8")
        return path

    def records(self, *records, session=S1):
        self.write(self.repo / "logs" / "steps" / f"{session}.jsonl", records)

    def build(self, *sessions, **options):
        run = self.ts.build(list(sessions or [S1]), [self.transcripts], self.repo, **options)
        assert SECRET not in json.dumps([run.step_list, run.context])
        assert SECRET not in "\n".join(self.ts.summary_lines(run.step_list, run.context))
        assert self.ts.self_check(run.step_list, run.context) == []
        return run

    def step(self, *rows, **options):
        """The only step of a one-session transcript."""
        self.transcript(*rows)
        (step,) = self.build(**options).step_list["steps"]
        return step

    def call(self, *args):
        done = subprocess.run([sys.executable, str(SCRIPT_DIR / "trace_steps.py"), "--repo-root", str(self.repo), *args],
                              capture_output=True, text=True, cwd=self.tmp, timeout=60)
        assert SECRET not in done.stdout + done.stderr
        assert "Traceback" not in done.stderr
        return done


@pytest.fixture
def ts(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT_DIR))
    import trace_steps

    return trace_steps


@pytest.fixture
def env(tmp_path, ts):
    return Env(tmp_path, ts)


# ---------------------------------------------------------------------------
# Which steps there are
# ---------------------------------------------------------------------------

def test_one_step_per_call_in_session_then_time_order(env):
    env.transcript(
        reply("m1", use("t1"), second=0), reply("m1", use("t1"), second=0), result("t1", second=1),
        reply("m1", use("t2", "Agent", prompt=SECRET), second=2),
        {"type": "api-request-blob", "message": {"content": [use("blob")]}},
        {"type": "user", "message": {"content": [use("not_a_call")]}},
        result("t2", second=9), reply("m2", use("t5"), second=10), result("t5", second=11))
    env.subagent(reply("s1", use("t3"), second=4), result("t3", second=5), reply("s2", use("t4"), second=6),
                 result("t4", second=7), tool_use_id="t2")
    env.transcript(reply("m1", use("t0"), second=0), result("t0"), session=S2)
    steps = env.build(S2, S1).step_list["steps"]
    assert [(s["n"], s["session_id"], s["tool_use_id"], s["sidechain"], s["reply"]) for s in steps] == [
        (1, S2, "t0", False, 1), (2, S1, "t1", False, 1), (3, S1, "t2", False, 1),
        (4, S1, "t3", True, None), (5, S1, "t4", True, None), (6, S1, "t5", False, 2)]


def test_a_call_without_a_time_stays_behind_the_one_before_it(env):
    env.transcript(reply("m1", use("t1"), second=5), reply("m2", use("t2"), timestamp="yesterday"),
                   reply("m3", use("t3"), second=6))
    steps = env.build().step_list["steps"]
    assert [(s["tool_use_id"], s["ts"]) for s in steps] == [("t1", at(5)), ("t2", None), ("t3", at(6))]


def test_a_reply_written_by_claude_code_itself_has_no_number(env):
    line = reply("m1", use("t1"))
    line["message"]["model"] = "<synthetic>"
    assert env.step(line, result("t1"))["reply"] is None


def test_an_odd_tool_name_is_masked(env):
    step = env.step(reply("m1", use("t1", f"no such tool {SECRET}")), result("t1", error=True))
    assert step["tool"] == "<unrecognised>" and step["unknown_reasons"] == ["unlisted_tool"]


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("rows, expected", [
    ([result("t1")], "succeeded"),
    ([result("t1", error=False)], "succeeded"),
    ([result("t1", error=True)], "failed"),
    ([refused("t1", "permission-rule")], "refused"),
    ([refused("t1")], "refused"),
    ([refused("t1", "user-rejected", decision=None)], "refused"),
    ([], "unknown"),
    ([{**result("t1"), "type": "api-request-blob"}], "unknown"),
])
def test_results(env, rows, expected):
    assert env.step(reply("m1", use("t1", "Read", file_path="/x")), *rows)["result"] == expected


@pytest.mark.parametrize("content, tool, expected", [
    (json.dumps({"error": SECRET}), DOCS + "fetch_url", "failed"),
    ([{"type": "text", "text": json.dumps({"error": SECRET})}], DOCS + "fetch_url", "failed"),
    (json.dumps({"url": "https://example.org", "content": "error"}), DOCS + "fetch_url", "succeeded"),
    (json.dumps(["error"]), DOCS + "fetch_url", "succeeded"),
    (json.dumps({"error": SECRET}), "Read", "succeeded"),
])
def test_an_error_of_docs_fetcher_is_a_failure(env, content, tool, expected):
    assert env.step(reply("m1", use("t1", tool)), result("t1", content))["result"] == expected


# ---------------------------------------------------------------------------
# Targets
# ---------------------------------------------------------------------------

def test_paths_are_relative_or_redacted(env):
    (env.repo / "a").mkdir()
    (env.tmp / "link").symlink_to(env.repo)
    env.records(record("b1"))
    env.transcript(
        reply("m1", use("b1", "Bash", command=SECRET), use("t1", "Read", file_path=str(env.repo / "a" / "x.md")),
              use("t2", "Edit", file_path=str(env.tmp / "link" / "new" / "x.md"), old_string=SECRET, new_string=SECRET),
              use("t3", "Write", file_path=str(env.lab / "x.md"), content=SECRET),
              use("t4", "Read", file_path=str(env.repo / ".." / "other" / SECRET)),
              use("t5", "Grep", pattern=SECRET, path="a"), use("t6", "Glob", pattern=SECRET),
              use("t7", "NotebookEdit", notebook_path=str(env.repo / "n.ipynb"), new_source=SECRET),
              use("t8", "Grep", pattern=SECRET, path=str(env.lab)), use("t9", "Read", file_path="\0" + SECRET),
              cwd=str(env.repo)),
        *[result(call_id) for call_id in ("b1", "t1", "t2", "t3", "t4", "t5", "t6", "t7", "t8", "t9")])
    steps = env.build(watched={"lab": env.lab}).step_list["steps"]
    assert [s["target"] for s in steps] == [None, "a/x.md", "new/x.md", "lab/x.md", "<redacted-path>", "a", None,
                                            "n.ipynb", "lab", "<redacted-path>"]


def test_a_folder_that_no_record_names_is_redacted(env):
    rows = [reply("m1", use("t1", "Read", file_path=str(env.lab / "x.md"))), result("t1")]
    assert env.step(*rows, watched={"lab": env.lab})["target"] == "<redacted-path>"


def test_the_repo_is_recognised_in_another_letter_case(env):
    other = Path(str(env.repo).replace("repo", "REPO"))
    if not other.is_dir():
        pytest.skip("the file system tells letter case apart")
    assert env.step(reply("m1", use("t1", "Read", file_path=str(other / "x.md"))), result("t1"))["target"] == "x.md"


@pytest.mark.parametrize("url, expected", [
    ("https://example.org/a/b", "https://example.org/a/b"),
    (f"https://{SECRET}:{SECRET}@example.org:8080/a?q={SECRET}#{SECRET}", "https://example.org:8080/a?<redacted-query>"),
    (f"file:///{SECRET}", "<redacted-url>"),
    (SECRET, "<redacted-url>"),
    (f"https://[{SECRET}", "<redacted-url>"),
])
def test_urls_are_cleaned(env, url, expected):
    step = env.step(reply("m1", use("t1", "WebFetch", url=url, prompt=SECRET)), result("t1"))
    assert step["target"] == expected


def test_the_url_of_a_library_fetch_comes_from_its_result(env):
    answer = json.dumps({"url": "https://example.org/lib/page", "query": SECRET, "snippets": [SECRET]})
    rows = [reply("m1", use("t1", DOCS + "search_docs", library="lib", query=SECRET))]
    assert env.step(*rows, result("t1", answer))["target"] == "https://example.org/lib/page"
    assert env.step(*rows, result("t1", "not JSON"))["target"] is None


# ---------------------------------------------------------------------------
# What is known about changes
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("tool, rows, reasons", [
    ("Read", [], []),
    ("mcp__web_search__web_search", [result("t1")], []),
    ("Write", [result("t1")], []),
    ("Write", [result("t1", error=True)], []),
    ("Write", [], ["no_result"]),
    ("Edit", [], ["no_result"]),
    ("NotebookEdit", [], ["no_result"]),
    (DOCS + "add_library", [], ["no_result"]),
    (DOCS + "add_library", [result("t1", "{}")], []),
    ("Skill", [result("t1")], ["unlisted_tool"]),
    ("mcp__other__tool", [result("t1")], ["unlisted_tool"]),
])
def test_other_tools_are_known_only_from_the_table(env, tool, rows, reasons):
    step = env.step(reply("m1", use("t1", tool)), *rows)
    assert (step["unknown_reasons"], step["fully_known"]) == (reasons, not reasons)
    assert step["changes"] is None and step["outside_sandbox"] is None and step["reads_recorded"] is True


BASH = reply("m1", use("t1", "Bash", command=SECRET, description=SECRET))


def test_a_shell_step_takes_its_changes_from_the_record(env):
    counts = {"path": "output/.git", "added": 1, "changed": 2, "deleted": 0}
    env.records(record("t1", added=[changed_file()], changed=[{**changed_file("lab/l"), "type": "link", "sha256": None}],
                       deleted=[{"path": "output/b"}], generated=[counts], uncredited=[counts], outside_sandbox=True))
    step = env.step(BASH, result("t1"))
    assert step["changes"] == {"added": [{"path": "output/a.txt", "sha256": SHA}],
                               "changed": [{"path": "lab/l", "sha256": None}], "deleted": ["output/b"],
                               "generated": [counts], "uncredited": [counts]}
    assert (step["target"], step["reads_recorded"], step["outside_sandbox"]) == (None, False, True)
    assert step["fully_known"] is True


FAULTY = [
    ([], ["no_record"]),
    ([record("t1"), record("t1")], ["several_records"]),
    ([record("t1", capture="failed", errors=[{"code": "left_process"}, {"code": "unreadable", "path": "x"}])],
     ["left_process", "unreadable"]),
    ([record("t1", capture="failed")], ["capture_failed"]),
    ([record("t1", capture="failed", errors=[{"code": f"odd {SECRET}"}])], ["capture_failed"]),
    ([record("t1", overlaps=[{"tool_use_id": "x"}])], ["overlapping"]),
]


@pytest.mark.parametrize("records, reasons", FAULTY)
def test_a_shell_step_without_a_faultless_record_is_not_known(env, records, reasons):
    env.records(*records)
    step = env.step(BASH, result("t1"))
    assert step["unknown_reasons"] == reasons and step["fully_known"] is False
    assert (step["changes"] is None) == (not records)


def test_the_reasons_agree_with_the_coverage_check_of_the_hook(ts):
    import capture_steps

    for records in [found for found, _ in FAULTY] + [[record("t1")]]:
        assert bool(ts.record_reasons(records)) == bool(capture_steps.problems(records))


def test_a_malformed_record_is_not_known(env):
    env.records(record("t1", added=[{"name": "x"}]))
    step = env.step(BASH, result("t1"))
    assert step["changes"] is None and step["unknown_reasons"] == ["malformed_record"]


@pytest.mark.parametrize("line, records, reasons, changes", [
    (refused("t1", "permission-rule"), [], [], EMPTY),
    (refused("t1", "automode-blocked"), [record("t1", result="unknown", capture="failed", errors=[{"code": "not_closed"}])],
     [], EMPTY),
    (result("t1", error=True), [record("t1", result="refused", watched_folders=None)], [], EMPTY),
    (refused("t1", "user-rejected"), [], ["no_record"], None),
    (refused("t1", "user-rejected"), [record("t1", result="unknown")], [], EMPTY),
    (refused("t1", "user-rejected"), [record("t1", result="unknown", capture="failed", errors=[{"code": "not_closed"}])],
     ["not_closed"], EMPTY),
    (refused("t1", "permission-rule"), [record("t1", added=[changed_file()])], ["refused_with_changes"],
     {**EMPTY, "added": [{"path": "output/a.txt", "sha256": SHA}]}),
])
def test_refused_commands(env, line, records, reasons, changes):
    env.records(*records)
    step = env.step(BASH, line)
    assert (step["result"], step["unknown_reasons"], step["changes"]) == ("refused", reasons, changes)


# ---------------------------------------------------------------------------
# Whether the list is complete
# ---------------------------------------------------------------------------

READ = [reply("m1", use("t1")), result("t1")]


def test_a_complete_list(env):
    env.transcript(*READ)
    found = env.build().step_list
    assert found["complete"] is True and found["incomplete_reasons"] == [] and found["step_count"] == 1


def test_a_missing_transcript(env):
    env.transcript(*READ)
    run = env.build(S3, S1)
    assert run.step_list["incomplete_reasons"] == ["missing_transcript"]
    assert run.step_list["session_ids"] == [S3, S1] and run.step_list["missing_session_ids"] == [S3]
    assert [session["session_id"] for session in run.context["sessions"]] == [S1]
    assert env.build(S3).context is None


@pytest.mark.parametrize("rows, reasons", [
    ([*READ, "{broken " + SECRET], ["unreadable_line"]),
    ([], ["unreadable_transcript"]),
    ([*READ, reply("m2", {"type": "tool_use", "name": "Read", "input": {}})], ["malformed_call"]),
    ([*READ, reply("m2", use("t2", "Skill"))], ["step_not_fully_known"]),
])
def test_other_causes_in_the_main_transcript(env, rows, reasons):
    env.transcript(*rows)
    found = env.build().step_list
    assert found["complete"] is False and found["incomplete_reasons"] == reasons


def test_without_a_session_the_list_is_not_complete(env, ts):
    run = ts.build([], [env.transcripts], env.repo)
    assert (run.step_list["complete"], run.step_list["incomplete_reasons"]) == (False, ["session_not_known"])
    assert run.context is None and ts.self_check(run.step_list, run.context) == []


def test_a_session_that_the_caller_misses_makes_the_list_not_complete(env):
    env.transcript(*READ)
    found = env.build(sessions_known=False).step_list
    assert found["incomplete_reasons"] == ["session_not_known"] and found["step_count"] == 1


@pytest.mark.parametrize("rows, is_open", [
    (READ, True),
    ([*READ, END], False),
    ([*READ, END, END], False),
    ([*READ, END, reply("m2")], True),
    ([*READ, END, *side(reply("m2"))], False),
    ([*READ, END, reply("m2"), END], False),
    ([prompt()], True),
    ([prompt(), END], False),
])
def test_a_session_is_open_until_a_cost_line_follows_its_last_reply(env, rows, is_open):
    env.transcript(*rows, ended=False)
    assert env.build().step_list["incomplete_reasons"] == (["session_open"] if is_open else [])


def test_a_reply_that_claude_code_wrote_does_not_open_a_session(env):
    line = reply("m2")
    line["message"]["model"] = "<synthetic>"
    env.transcript(*READ, END, line, ended=False)
    assert env.build().step_list["complete"] is True


def test_the_run_keeps_the_rows_that_were_read(env):
    env.transcript(*READ)
    env.subagent(reply("s1"))
    rows, subagents = env.build(S1, S3).transcripts[S1]
    assert rows == [*READ, END] and subagents == [side(reply("s1"))]


def test_an_undecodable_transcript(env):
    env.transcript().write_bytes(b"\xff\xfe" + SECRET.encode("utf-8"))
    assert env.build().step_list["incomplete_reasons"] == ["unreadable_transcript"]


def test_an_unreadable_line_of_a_subagent(env):
    env.transcript(*READ)
    env.subagent(*READ).write_text("[1]\n" + json.dumps(reply("s1", isSidechain=True)) + "\n", encoding="utf-8")
    assert env.build().step_list["incomplete_reasons"] == ["unreadable_line"]


@pytest.mark.parametrize("line, extra, subagent, reasons", [
    (result("t1"), {}, {"tool_use_id": "t1"}, []),
    (result("t1", toolUseResult={"agentId": "a1"}), {}, {}, []),
    (result("t1"), {}, {}, ["missing_subagent_transcript"]),
    (result("t1", toolUseResult={"agentId": "a2"}), {}, {}, ["missing_subagent_transcript"]),
    (result("t1"), {}, None, ["missing_subagent_transcript"]),
    (refused("t1", "permission-rule"), {}, None, []),
    (result("t1"), {"isolation": "worktree"}, {"tool_use_id": "t1"}, ["step_not_fully_known"]),
])
def test_an_agent_call_needs_its_transcript(env, line, extra, subagent, reasons):
    env.transcript(reply("m1", use("t1", "Agent", prompt=SECRET, **extra)), line)
    if subagent is not None:
        env.subagent(reply("s1", use("t2")), result("t2"), **subagent)
    assert env.build().step_list["incomplete_reasons"] == reasons


def test_a_skill_that_ran_as_a_subagent_needs_its_transcript(env):
    env.transcript(reply("m1", use("t1", "Skill", skill="x")), result("t1", toolUseResult={"agentId": "gone"}))
    assert env.build().step_list["incomplete_reasons"] == ["step_not_fully_known", "missing_subagent_transcript"]


def test_capture_records_that_do_not_fit(env):
    env.transcript(*READ)
    env.records(record("other"))
    assert env.build().step_list["incomplete_reasons"] == ["record_without_call"]
    env.records("{broken")
    assert env.build().step_list["incomplete_reasons"] == ["unreadable_records"]


def test_copies_of_a_transcript(env, ts):
    first = env.transcript(*READ)
    second = env.write(env.tmp / "projects" / "-two" / first.name, [*READ, END])
    folders = [first.parent, second.parent]
    assert ts.build([S1], folders, env.repo).step_list["complete"] is True
    env.write(second, [*READ, reply("m2", use("t2")), result("t2"), END])
    os.utime(first, ns=(10**18, 10**18))
    found = ts.build([S1], folders, env.repo).step_list
    assert found["step_count"] == 2 and found["incomplete_reasons"] == ["copies_differ"]


OLD = record("t2")
del OLD["watched_folders"]


@pytest.mark.parametrize("second, expected", [
    (record("t2", watched_folders=["output", "x", "workers/developer"]), ["workers/developer", "output"]),
    (record("t2", result="refused", watched_folders=None), ["workers/developer", "output", "lab"]),
    (OLD, None),
])
def test_watched_folders_are_those_of_every_captured_command(env, second, expected):
    env.records(record("t1"), second)
    env.transcript(BASH, result("t1"), reply("m2", use("t2", "Bash", command=SECRET)), result("t2"))
    assert env.build().step_list["watched_folders"] == expected


def test_no_capture_gives_no_watched_folders(env):
    env.transcript(*READ)
    assert env.build().step_list["watched_folders"] is None


# ---------------------------------------------------------------------------
# Context
# ---------------------------------------------------------------------------

def context_of(env, *rows, **options):
    env.transcript(*rows)
    run = env.build(**options)
    (session,) = run.context["sessions"]
    return session, {step["tool_use_id"]: step["context_tokens_estimate"] for step in run.step_list["steps"]}


def test_growth_is_split_by_length_and_prompts_go_to_other(env):
    session, tokens = context_of(
        env, prompt(), reply("m1", use("t1"), use("t2", "mcp__docs_fetcher__fetch_url"), context=1000, output=50),
        result("t1", "x" * 100), result("t2", "x" * 300), prompt(100),
        reply("m2", context=1550, output=20, second=5), window_tokens=200000)
    assert tokens == {"t1": 100, "t2": 300}
    assert session == {
        "session_id": S1, "window_tokens": 200000,
        "points": [{"n": 1, "ts": at(0), "context_tokens": 1000, "output_tokens": 50},
                   {"n": 2, "ts": at(5), "context_tokens": 1550, "output_tokens": 20}],
        "compactions": [], "start_tokens": 1000, "own_output_tokens": 70, "other_tokens_estimate": 100,
        "tools": [{"tool": "Read", "mcp_server": None, "calls": 1, "tokens_estimate": 100},
                  {"tool": "mcp__docs_fetcher__fetch_url", "mcp_server": "docs_fetcher", "calls": 1,
                   "tokens_estimate": 300}]}


# A gap with 200 characters and 100 tokens: two characters per token.
MEASURED = [reply("m1", use("t1"), context=1000, output=0), result("t1", "x" * 200),
            reply("m2", use("t2"), use("t3"), context=1100, output=0)]
IMAGE = [{"type": "image", "source": {"data": SECRET}}]


def test_a_result_after_the_last_reply_is_estimated_from_its_length(env):
    session, tokens = context_of(env, *MEASURED, result("t2", "x" * 50))
    assert tokens == {"t1": 100, "t2": 25, "t3": None}
    assert session["other_tokens_estimate"] == -25


def test_a_result_before_a_compaction_is_estimated_from_its_length(env):
    session, tokens = context_of(env, *MEASURED, result("t2", "x" * 50), result("t3", "x" * 10), compaction(),
                                 reply("m3", context=400, output=0))
    assert tokens == {"t1": 100, "t2": 25, "t3": 5}
    assert session["other_tokens_estimate"] is None
    assert session["compactions"] == [{"after_reply": 2, "ts": at(30), "trigger": "auto", "tokens_before": 5000,
                                       "tokens_after": 100}]


@pytest.mark.parametrize("image", [IMAGE, [*IMAGE, {"type": "text", "text": "x"}], [{"type": "tool_reference"}]])
def test_a_result_without_measurable_text_gets_the_rest(env, image):
    session, tokens = context_of(env, *MEASURED, result("t2", "x" * 50), result("t3", image), prompt(20),
                                 reply("m3", context=2000, output=0))
    assert tokens == {"t1": 100, "t2": 25, "t3": 900 - 25 - 10}
    assert session["other_tokens_estimate"] == 10


def test_an_image_alone_gets_the_whole_growth(env):
    _, tokens = context_of(env, reply("m1", use("t1"), output=0), result("t1", IMAGE), reply("m2", context=1500))
    assert tokens == {"t1": 500}


def test_nothing_is_estimated_without_a_measured_gap(env):
    session, tokens = context_of(env, reply("m1", use("t1")), result("t1"))
    assert tokens == {"t1": None}
    assert session["tools"][0]["tokens_estimate"] is None and session["other_tokens_estimate"] is None


def test_a_smaller_context_without_a_marker_gives_no_other(env):
    session, tokens = context_of(env, *MEASURED, result("t2", "x" * 50), reply("m3", context=300, output=0))
    assert tokens["t2"] == 25 and session["other_tokens_estimate"] is None and session["compactions"] == []


def test_a_reply_without_usage_is_a_missing_part(env):
    line = reply("m2")
    del line["message"]["usage"]
    session, tokens = context_of(env, reply("m1", use("t1")), result("t1"), line)
    assert tokens == {"t1": None}
    assert session["own_output_tokens"] is None and session["other_tokens_estimate"] is None


def test_a_subagents_steps_are_estimated_from_its_own_transcript(env):
    env.subagent(reply("s1", use("u1"), context=100, output=0), result("u1", "x" * 40), reply("s2", context=110),
                 tool_use_id="t1")
    session, tokens = context_of(env, reply("m1", use("t1", "Agent"), output=0), result("t1", "x" * 10),
                                 reply("m2", context=1005))
    assert tokens == {"t1": 5, "u1": 10}
    assert [tool["tool"] for tool in session["tools"]] == ["Agent"] and len(session["points"]) == 2


# ---------------------------------------------------------------------------
# Contract and self-check
# ---------------------------------------------------------------------------

def rich_run(env):
    env.records(record("t1", added=[changed_file()]), record("t2", capture="failed", errors=[{"code": "background"}]))
    env.transcript(
        prompt(), reply("m1", use("t1", "Bash", command=SECRET), use("t3", "Agent", prompt=SECRET)), result("t1"),
        result("t3"), compaction(), reply("m2", use("t2", "Bash", command=SECRET), context=300, second=40),
        result("t2"), reply("m3", context=400, second=50))
    env.subagent(reply("s1", use("u1", "Grep", pattern=SECRET)), result("u1"), tool_use_id="t3")
    env.transcript(reply("m1", use("t9")), result("t9"), session=S2)
    return env.build(S1, S3, S2)


def test_the_output_fits_the_contract(env):
    validators = pytest.importorskip("jsonschema.validators")
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    run = rich_run(env)
    env.transcript(*READ)
    env.records()
    complete = env.build()
    assert run.step_list["complete"] is False and complete.step_list["complete"] is True
    for found in (run, complete):
        for name, value in (("step_list", found.step_list), ("context", found.context)):
            validator = validators.Draft202012Validator({"$defs": schema["$defs"], "$ref": f"#/$defs/{name}"})
            assert [error.message for error in validator.iter_errors(value)] == []


def broken_step(**fields):
    return lambda step_list, context: step_list["steps"][0].update(fields)


def broken_list(**fields):
    return lambda step_list, context: step_list.update(fields)


def broken_session(**fields):
    return lambda step_list, context: context["sessions"][0].update(fields)


def swapped_compactions(step_list, context):
    session = context["sessions"][0]
    session["compactions"] = [{**session["compactions"][0], "after_reply": n} for n in (2, 1)]


@pytest.mark.parametrize("damage, text", [
    (broken_list(step_count=9), "step_count"),
    (broken_list(not_fully_known_count=0), "not_fully_known_count"),
    (broken_step(n=2), "not numbered"),
    (broken_step(tool_use_id="t2"), "appears twice"),
    (broken_list(missing_session_ids=["x"]), "not in session_ids"),
    (broken_step(session_id=S3), "not read"),
    (broken_list(complete=True), "complete does not agree"),
    (broken_list(incomplete_reasons=["missing_transcript"]), "agree with the steps"),
    (broken_list(incomplete_reasons=["step_not_fully_known"]), "agree with the sessions"),
    (broken_list(incomplete_reasons=["step_not_fully_known", "missing_transcript", "odd"]), "no known code"),
    (broken_list(session_ids=[]), "no session is named"),
    (broken_step(fully_known=False), "agree with unknown_reasons"),
    (broken_step(unknown_reasons=["two words"]), "is no code"),
    (broken_step(target="/home/x"), "cleaned form"),
    (broken_step(target="https://example.org/?q=x"), "cleaned form"),
    (broken_step(reply=9), "reply that is no point"),
    (broken_step(sidechain=True), "subagent's step"),
    (broken_session(session_id="x"), "cover the sessions"),
    (broken_session(points=[]), "start_tokens"),
    (broken_session(start_tokens=1), "start_tokens"),
    (broken_session(own_output_tokens=1), "own_output_tokens"),
    (broken_session(other_tokens_estimate=1), "after a compaction"),
    (broken_session(tools=[]), "calls per tool"),
    (swapped_compactions, "not in order"),
    (lambda s, c: c["sessions"][0]["compactions"][0].update(after_reply=9), "compaction names a reply"),
    (lambda s, c: c["sessions"][0]["tools"][0].update(tokens_estimate=10**9), "sum over its steps"),
    (lambda s, c: c["sessions"][1].update(start_tokens=5, other_tokens_estimate=5), "do not add up"),
])
def test_the_self_check_finds_a_broken_rule(env, ts, damage, text):
    run = rich_run(env)
    step_list, context = copied(run.step_list), copied(run.context)
    damage(step_list, context)
    assert any(text in found for found in ts.self_check(step_list, context))


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

def test_exit_codes_and_output(env):
    env.transcript(*READ)
    done = env.call("--session-id", S1, "--transcripts-dir", str(env.transcripts))
    assert done.returncode == 0, done.stderr
    assert "step list: complete" in done.stdout and "  Read  succeeded: 1" in done.stdout
    env.transcript(BASH, result("t1"))
    done = env.call("--session-id", S1, "--projects-root", str(env.transcripts.parent))
    assert done.returncode == 1
    assert "step 1  Bash  succeeded: no_record" in done.stdout
    done = env.call("--session-id", S1, "--projects-root", str(env.transcripts.parent), "--json")
    assert done.returncode == 1 and sorted(json.loads(done.stdout)) == ["context", "step_list"]
    assert [path for path in env.repo.rglob("*") if path.is_file()] == []


def test_a_failed_self_check_exits_3_and_prints_no_result(env, ts, monkeypatch, capsys):
    env.transcript(*READ)
    monkeypatch.setattr(ts, "self_check", lambda step_list, context: ["a broken rule"])
    with pytest.raises(SystemExit) as info:
        ts.main(["--session-id", S1, "--transcripts-dir", str(env.transcripts), "--repo-root", str(env.repo), "--json"])
    captured = capsys.readouterr()
    assert info.value.code == 3 and captured.out == "" and "a broken rule" in captured.err


@pytest.mark.parametrize("args", [
    [],
    ["--session-id", "../x"],
    ["--session-id", S1, "--transcripts-dir", "gone"],
    ["--session-id", S1, "--window-tokens", "0"],
    ["--session-id", S1, "--watched-folder", "gone"],
])
def test_bad_input_exits_2(env, args):
    place = [] if "--transcripts-dir" in args else ["--projects-root", str(env.transcripts.parent)]
    assert env.call(*args, *place).returncode == 2


# ---------------------------------------------------------------------------
# pytest's temporary folders
# ---------------------------------------------------------------------------

TESTS = "lab/pytest-of-someone"


def counts(path, added=0, changed=0, deleted=0):
    return {"path": path, "added": added, "changed": changed, "deleted": deleted}


def test_what_lies_below_a_test_folder_is_one_generated_entry(env):
    env.records(record(
        "t1", added=[changed_file(), changed_file(f"{TESTS}/pytest-1/a"), {**changed_file(f"{TESTS}/b"), "sha256": None}],
        changed=[changed_file(f"{TESTS}/pytest-1/c"), changed_file("output/c")],
        deleted=[{"path": "output/d"}, {"path": f"{TESTS}/pytest-0/d"}],
        generated=[counts("output/.git", 1, 2, 3), counts(f"{TESTS}/pytest-1/repo/.git", 10, 20, 30)],
        uncredited=[counts(f"{TESTS}/shared", 5)]))
    step = env.step(BASH, result("t1"))
    assert step["changes"] == {
        "added": [{"path": "output/a.txt", "sha256": SHA}], "changed": [{"path": "output/c", "sha256": SHA}],
        "deleted": ["output/d"], "generated": [counts("output/.git", 1, 2, 3), counts(TESTS, 12, 21, 31)],
        "uncredited": [counts(f"{TESTS}/shared", 5)]}
    assert step["fully_known"] is True


def test_each_test_folder_has_its_own_entry(env):
    env.records(record("t1", added=[changed_file(f"{folder}/a") for folder in (TESTS, "output/pytest-of-x", TESTS)]))
    assert env.step(BASH, result("t1"))["changes"] == {
        **EMPTY, "generated": [counts(TESTS, 2), counts("output/pytest-of-x", 1)]}


@pytest.mark.parametrize("path, folder", [
    ("lab/pytest-of-a/pytest-of-b/x", "lab/pytest-of-a"),
    ("pytest-of-a/x", "pytest-of-a"),
    ("lab/pytest-of-a", None),
    ("lab/my-pytest-of-a/x", None),
    ("lab/pytest/x", None),
    (None, None),
])
def test_test_folder(ts, path, folder):
    assert ts.test_folder(path) == folder


@pytest.mark.parametrize("line, fields, reasons", [
    (refused("t1", "permission-rule"), {}, ["refused_with_changes"]),
    (result("t1"), {"overlaps": [{"tool_use_id": "x"}]}, ["overlapping"]),
])
def test_folding_changes_no_reason(env, line, fields, reasons):
    env.records(record("t1", deleted=[{"path": f"{TESTS}/a"}], **fields))
    step = env.step(BASH, line)
    assert (step["unknown_reasons"], step["fully_known"]) == (reasons, False)
    assert step["changes"] == {**EMPTY, "generated": [counts(TESTS, deleted=1)]}


def test_an_entry_without_usable_counts_stays_as_it_is(ts):
    odd = {**copied(EMPTY), "generated": [{**counts(f"{TESTS}/.git"), "added": None}]}
    assert ts.fold_test_folders(odd) == odd
    assert ts.fold_test_folders(None) is None


# ---------------------------------------------------------------------------
# doc_render
# ---------------------------------------------------------------------------

RENDER = "mcp__doc_render__render_document"
RECALCULATE = "mcp__doc_render__recalculate_spreadsheet"
PAGES = json.dumps({"pages": [f"/x/{SECRET}.png"], "truncated": False})
FORMULAS = json.dumps({"formulas": 2, "error_count": 1, "errors": [{"cell": SECRET}], "backup": f"/x/{SECRET}"})


def failed(text):
    return [result("t1", text, error=True)]


@pytest.mark.parametrize("tool, rows, reasons", [
    (RENDER, [result("t1", PAGES)], ["no_record"]),
    (RENDER, [result("t1", [{"type": "text", "text": PAGES}])], ["no_record"]),
    (RECALCULATE, [result("t1", FORMULAS)], ["no_record"]),
    (RENDER, [result("t1", f"Error: {PAGES}")], ["unclear_result"]),
    (RENDER, [result("t1", FORMULAS)], ["unclear_result"]),
    (RENDER, [result("t1", f"still running {SECRET}")], ["unclear_result"]),
    (RENDER, [], ["no_result"]),
    (RECALCULATE, [], ["no_result"]),
    (RENDER, failed(f"Refused: file not found: {SECRET}"), []),
    (RENDER, failed("Refused: the file is too large"), []),
    (RECALCULATE, failed("Refused: only .xlsx can be recalculated"), []),
    (RECALCULATE, failed("Refused: the file is too large"), ["unclear_result"]),
    (RECALCULATE, failed("The file changed while it was being recalculated; run the tool again"), ["unclear_result"]),
    (RECALCULATE, failed("soffice is not installed or not on PATH"), []),
    (RECALCULATE, failed("soffice exceeded 120 seconds and was stopped"), []),
    (RENDER, failed(f"pdftoppm failed: {SECRET}"), []),
    (RENDER, failed("LibreOffice produced no output; the file may be damaged"), []),
    (RENDER, failed(f"Error calling tool 'render_document': [Errno 28] Refused: {SECRET}"), ["unclear_result"]),
    (RECALCULATE, failed("The request timed out"), ["unclear_result"]),
    (RENDER, [refused("t1", "permission-rule")], []),
    (RENDER, [refused("t1", "user-rejected")], ["may_have_run"]),
])
def test_what_a_doc_render_call_wrote_follows_from_its_result(env, tool, rows, reasons):
    step = env.step(reply("m1", use("t1", tool, file_path="output/final_outputs/t/a.xlsx")), *rows)
    assert (step["unknown_reasons"], step["fully_known"]) == (reasons, not reasons)
    assert step["changes"] == (None if reasons else EMPTY)
    assert step["outside_sandbox"] is None and step["reads_recorded"] is True


def doc_record(call_id, tool=RENDER, **fields):
    return record(call_id, tool=tool, outside_sandbox=None, watched_folders=None, **fields)


@pytest.mark.parametrize("tool, content, lists", [
    (RENDER, PAGES, {"added": [changed_file()]}),
    (RECALCULATE, FORMULAS, {"added": [changed_file("output/b")], "changed": [changed_file("output/c")]}),
])
def test_a_doc_render_step_takes_its_files_from_the_record(env, tool, content, lists):
    env.records(doc_record("t1", tool, **lists))
    step = env.step(reply("m1", use("t1", tool, file_path="output/final_outputs/t/a.xlsx")), result("t1", content))
    files = {key: [{"path": entry["path"], "sha256": SHA} for entry in entries] for key, entries in lists.items()}
    assert (step["changes"], step["fully_known"], step["outside_sandbox"]) == ({**EMPTY, **files}, True, None)


@pytest.mark.parametrize("records, reasons", [
    ([doc_record("t1", capture="failed", errors=[{"code": "no_such_file", "path": "x"}],
                 added=[{**changed_file(), "type": None, "sha256": None}])], ["no_such_file"]),
    ([doc_record("t1", capture="failed", errors=[{"code": "unexpected_path"}])], ["unexpected_path"]),
    ([doc_record("t1"), doc_record("t1")], ["several_records"]),
    ([doc_record("t1", added=[{"name": "x"}])], ["malformed_record"]),
])
def test_a_doc_render_step_without_a_faultless_record_is_not_known(env, records, reasons):
    env.records(*records)
    step = env.step(reply("m1", use("t1", RENDER, file_path="output/final_outputs/t/a.xlsx")), result("t1", PAGES))
    assert (step["unknown_reasons"], step["fully_known"]) == (reasons, False)


@pytest.mark.parametrize("with_command", [True, False])
def test_a_doc_render_record_does_not_change_the_watched_folders(env, with_command):
    rows = [reply("m0", use("d1", RENDER, file_path="output/final_outputs/t/a.docx")), result("d1", PAGES)]
    env.records(doc_record("d1"), *([record("t1")] if with_command else []))
    env.transcript(*rows, *([BASH, result("t1")] if with_command else []))
    found = env.build().step_list
    assert found["complete"] is True
    assert found["watched_folders"] == (["workers/developer", "output", "lab"] if with_command else None)


def test_the_errors_of_the_doc_render_server_are_the_ones_known_here():
    """If this fails, the server has a new error: find out what it can have written by then, and
    compare DOC_STOPPED, DOC_TOO_LARGE and doc_writes() in capture_steps.py with server.py."""
    source = (SCRIPT_DIR.parent / "servers" / "doc_render" / "server.py").read_text(encoding="utf-8")
    assert [text[:28] for text in re.findall(r"raise ToolError\(f?\"(.*)\"\)", source)] == [
        "Refused: {reason}", "{name} is not installed or n", "{Path(command[0]).name} exce",
        "{Path(command[0]).name} fail", "LibreOffice produced no outp", "The file changed while it wa"]
    assert len(re.findall(r"raise ToolError", source)) == 6
    assert re.findall(r"read_limited\((\w+)\)", source) == ["real", "real", "result", "real"]


@pytest.mark.parametrize("path, expected", [
    ("output/final_outputs/t/a.docx", "output/final_outputs/t/a.docx"),
    ("output/x/../y/a.docx", "output/y/a.docx"),
    ("../a.docx", "<redacted-path>"),
    ("~/a.docx", "<redacted-path>"),
    (f"/nowhere/{SECRET}.docx", "<redacted-path>"),
    (5, None),
])
def test_a_doc_render_path_starts_at_the_repo_root(env, path, expected):
    folder = str(env.repo / "workers" / "content")
    step = env.step(reply("m1", use("t1", RENDER, file_path=path), cwd=folder), result("t1", PAGES))
    assert step["target"] == expected


def test_an_absolute_doc_render_path_is_relative_to_the_repo(env):
    rows = [reply("m1", use("t1", RECALCULATE, file_path=str(env.repo / "output" / "a.xlsx"))), result("t1", FORMULAS)]
    assert env.step(*rows)["target"] == "output/a.xlsx"


# ---------------------------------------------------------------------------
# The document skills
# ---------------------------------------------------------------------------

FIELDS = 'name: x\ndescription: "hooks: none"\nlicense: see LICENSE.txt\n'
ENTRY = {"name": "document-skills", "description": "x", "source": "./", "strict": False, "skills": ["./skills/pdf"]}


def put_plugin(env, skill="pdf", fields=FIELDS, entry=ENTRY, **more):
    """A version of the plugin with one skill, in a folder whose path must not be in any output. more:
    further keys of its marketplace.json. Returns the folder of the version."""
    version = env.tmp / SECRET / "document-skills" / "v1"
    folder = version / "skills" / skill
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(f"---\n{fields}---\n\n# {SECRET}\n", encoding="utf-8")
    for name in ("README.md", ".gitignore", ".orphaned_at"):
        (version / name).write_text("x", encoding="utf-8")
    (version / ".claude-plugin").mkdir(exist_ok=True)
    marketplace = {"name": "m", "owner": {"name": "x"}, "metadata": {}, "plugins": [{"name": "other", "hooks": {}}, entry], **more}
    (version / ".claude-plugin" / "marketplace.json").write_text(json.dumps(marketplace), encoding="utf-8")
    return version


def loaded(folder, call_id="t1", **extra):
    """The line with which Claude Code passes the text of a skill on."""
    text = f"Base directory for this skill: {folder}\n\n# {SECRET}"
    return {"type": "user", "isSidechain": False, "isMeta": True, "sourceToolUseID": call_id, "timestamp": at(1),
            "message": {"role": "user", "content": [{"type": "text", "text": text}]}, **extra}


def skill_step(env, *rows, skill="pdf"):
    return env.step(reply("m1", use("t1", "Skill", skill=f"document-skills:{skill}")), *rows, skill_shell_off=True)


def skill_reasons(env, version):
    return skill_step(env, result("t1"), loaded(version / "skills" / "pdf"))["unknown_reasons"]


@pytest.mark.parametrize("skill", ["pdf", "docx", "pptx", "xlsx"])
def test_a_document_skill_that_starts_nothing_is_known(env, skill):
    version = put_plugin(env, skill)
    step = skill_step(env, result("t1"), loaded(version / "skills" / skill), skill=skill)
    assert (step["unknown_reasons"], step["fully_known"], step["changes"], step["target"]) == ([], True, None, None)


@pytest.mark.parametrize("fields, reasons", [
    ("description: >\n  hooks: in a text\n\n  more\nname: x\n", []),
    ("metadata:\n  hooks: x\n", []),
    ("# a comment\nname: x\n", ["skill_may_run_something"]),
    ("name: x\nhooks:\n  PreToolUse: []\n", ["skill_may_run_something"]),
    ("name: x\nhooks: {}\n", ["skill_may_run_something"]),
    ('name: x\n"hooks":\n  PreToolUse: []\n', ["skill_may_run_something"]),
    ("  name: x\n  hooks: {}\n", ["skill_may_run_something"]),
    ("{name: x, hooks: {}}\n", ["skill_may_run_something"]),
    ("name: x\ncontext: fork\n", ["skill_may_run_something"]),
    ("name: x\nnew-field: y\n", ["skill_may_run_something"]),
    ("name: x\u2028hooks: {}\n", ["skill_may_run_something"]),
])
def test_the_fields_of_a_skill(env, fields, reasons):
    assert skill_reasons(env, put_plugin(env, fields=fields)) == reasons


@pytest.mark.parametrize("text", ["# no fields\n", "\n---\nname: x\n---\n", "---\nname: x\n"])
def test_a_skill_file_without_plain_fields_is_not_known(env, text):
    version = put_plugin(env)
    (version / "skills" / "pdf" / "SKILL.md").write_text(text, encoding="utf-8")
    assert skill_reasons(env, version) == ["skill_may_run_something"]


@pytest.mark.parametrize("part", ["hooks/hooks.json", "Hooks/x.js", "monitors/monitors.json", ".mcp.json", ".lsp.json",
                                  "bin/python3", "agents/a.md", "settings.json", "new_part/x"])
def test_another_part_of_the_plugin_makes_the_step_not_known(env, part):
    version = put_plugin(env)
    (version / part).parent.mkdir(exist_ok=True)
    (version / part).write_text("{}", encoding="utf-8")
    assert skill_reasons(env, version) == ["skill_may_run_something"]


@pytest.mark.parametrize("change", [
    {"entry": {**ENTRY, "hooks": {}}},
    {"entry": {**ENTRY, "mcpServers": {}}},
    {"entry": {**ENTRY, "experimental": {"monitors": []}}},
    {"entry": {**ENTRY, "dependencies": ["x"]}},
    {"entry": {**ENTRY, "source": "./plugins/x"}},
    {"entry": {**ENTRY, "name": "x"}},
    {"plugins": [ENTRY, ENTRY]},
    {"plugins": {}},
    {"hooks": {}},
])
def test_the_marketplace_entry_of_the_plugin(env, change):
    assert skill_reasons(env, put_plugin(env, **change)) == ["skill_may_run_something"]


@pytest.mark.parametrize("manifest, reasons", [
    ('{"name": "document-skills", "version": "1"}', []),
    ('{"name": "document-skills", "hooks": "./x.json"}', ["skill_may_run_something"]),
    ('{"name": "document-skills", "types": "./x.d.ts"}', ["skill_may_run_something"]),
    ("[]", ["skill_may_run_something"]),
    ("{broken", ["skill_not_readable"]),
])
def test_the_manifest_of_the_plugin(env, manifest, reasons):
    version = put_plugin(env)
    (version / ".claude-plugin" / "plugin.json").write_text(manifest, encoding="utf-8")
    assert skill_reasons(env, version) == reasons


@pytest.mark.parametrize("gone", ["", "skills/pdf/SKILL.md", ".claude-plugin/marketplace.json"])
def test_a_file_of_the_plugin_that_is_gone(env, gone):
    version = put_plugin(env)
    (version / gone).rename(env.tmp / "moved")
    assert skill_reasons(env, version) == ["skill_not_readable"]


def test_a_skill_file_that_is_no_text(env):
    version = put_plugin(env)
    (version / "skills" / "pdf" / "SKILL.md").write_bytes(b"---\nname: \xff\n---\n")
    assert skill_reasons(env, version) == ["skill_not_readable"]


def test_the_version_must_be_named_once_and_by_claude_code(env):
    folder = put_plugin(env) / "skills" / "pdf"
    done, good = result("t1"), loaded(folder)
    assert skill_step(env, done, good, good)["fully_known"] is True
    for rows in ([], [loaded(folder, "t2")], [loaded(folder, isMeta=False)], [{**good, "type": "api-request-blob"}],
                 [good, loaded(folder.parents[2] / "v2" / "skills" / "pdf")], [loaded("skills/pdf")],
                 [loaded(folder.with_name("docx"))], [loaded(folder.parent)]):
        assert skill_step(env, done, *rows)["unknown_reasons"] == ["skill_version_not_named"]


@pytest.mark.parametrize("line, reasons", [
    (refused("t1", "permission-rule"), []),
    (refused("t1", "user-rejected"), ["skill_version_not_named"]),
    (result("t1", error=True), ["skill_version_not_named"]),
])
def test_a_skill_call_that_loaded_nothing(env, line, reasons):
    assert skill_step(env, line)["unknown_reasons"] == reasons


@pytest.mark.parametrize("skill, off, rows, reasons", [
    ("document-skills:pdf", True, [], ["no_result"]),
    ("document-skills:pdf", False, [result("t1")], ["unlisted_tool"]),
    ("document-skills:skill-creator", True, [result("t1")], ["unlisted_tool"]),
    ("pdf", True, [result("t1")], ["unlisted_tool"]),
    (["document-skills:pdf"], True, [result("t1")], ["unlisted_tool"]),
])
def test_a_document_skill_is_known_only_without_shell_commands(env, skill, off, rows, reasons):
    line = loaded(put_plugin(env) / "skills" / "pdf")
    step = env.step(reply("m1", use("t1", "Skill", skill=skill)), *rows, line, skill_shell_off=off)
    assert (step["unknown_reasons"], step["changes"], step["target"]) == (reasons, None, None)


# A call of a skill that the session has already.

def skill_call(call_id, skill="document-skills:pdf"):
    return [reply(f"m-{call_id}", use(call_id, "Skill", skill=skill)), result(call_id)]


def again(call_id="t9", skill="document-skills:pdf", text="Skill /{} is already loaded above; instructions unchanged.",
          **extra):
    line = loaded("", call_id, **extra)
    line["message"]["content"][0]["text"] = text.format(skill)
    return line


def last_reasons(env, *rows):
    env.transcript(*rows)
    return env.build(skill_shell_off=True).step_list["steps"][-1]["unknown_reasons"]


def test_a_repeated_skill_call_is_checked_in_the_folder_of_the_load(env):
    version = put_plugin(env)
    first = [*skill_call("t1"), loaded(version / "skills" / "pdf")]
    env.transcript(*first, *skill_call("t2"), again("t2"), *skill_call("t3"), again("t3"))
    found = env.build(skill_shell_off=True).step_list
    assert [step["unknown_reasons"] for step in found["steps"]] == [[], [], []] and found["complete"] is True
    assert env.build().step_list["not_fully_known_count"] == 3
    (version / "hooks").mkdir()
    assert last_reasons(env, *first, *skill_call("t9"), again()) == ["skill_may_run_something"]


def test_a_repeated_skill_call_takes_the_last_earlier_load(env):
    good = put_plugin(env) / "skills" / "pdf"
    gone = good.parents[2] / "v0" / "skills" / "pdf"
    second = [*skill_call("t9"), again()]
    assert last_reasons(env, *skill_call("t1"), loaded(gone), *skill_call("t2"), loaded(good, "t2"), *second) == []
    assert last_reasons(env, *skill_call("t1"), loaded(good), *skill_call("t2"), loaded(gone, "t2"),
                        *second) == ["skill_not_readable"]


@pytest.mark.parametrize("case", [
    "no load", "later load", "another skill", "load without a call", "two folders", "other version without a call",
    "other version by its short name", "more than one line", "other text", "other name", "not by Claude Code",
])
def test_a_repeated_skill_call_without_a_fitting_load_is_not_known(env, case):
    folder = put_plugin(env) / "skills" / "pdf"
    other = folder.parents[2] / "v0" / "skills" / "pdf"
    load, call = [*skill_call("t1"), loaded(folder)], skill_call("t9")
    rows = {
        "no load": [*call, again()],
        "later load": [*call, again(), *load],
        "another skill": [*skill_call("t1", "document-skills:docx"), loaded(folder.with_name("docx")), *call, again()],
        "load without a call": [loaded(folder, None), *call, again()],
        "two folders": [*load, loaded(other), *call, again()],
        "other version without a call": [*load, loaded(other, None), *call, again()],
        "other version by its short name": [*load, *skill_call("t2", "pdf"), loaded(other, "t2"), *call, again()],
        "more than one line": [*load, *call, again(), again(text="something else")],
        "other text": [*load, *call, again(text="Skill /{} is already loaded above; instructions changed.")],
        "other name": [*load, *call, again(skill="document-skills:docx")],
        "not by Claude Code": [*load, *call, again(isMeta=False)],
    }[case]
    env.transcript(*rows)
    (step,) = [s for s in env.build(skill_shell_off=True).step_list["steps"] if s["tool_use_id"] == "t9"]
    assert step["unknown_reasons"] == ["skill_version_not_named"]


@pytest.mark.parametrize("load_in_subagent", [True, False])
def test_a_load_in_another_transcript_file_does_not_count(env, load_in_subagent):
    load = [*skill_call("t1"), loaded(put_plugin(env) / "skills" / "pdf")]
    repeated = [*skill_call("t9"), again()]
    start, inner = (repeated, load) if load_in_subagent else (load, repeated)
    env.transcript(reply("m0", use("t0", "Agent", prompt=SECRET)), result("t0", toolUseResult={"agentId": "a1"}), *start)
    env.subagent(*inner, tool_use_id="t0")
    steps = env.build(skill_shell_off=True).step_list["steps"]
    assert {step["tool_use_id"]: step["unknown_reasons"] for step in steps} == {
        "t0": [], "t1": [], "t9": ["skill_version_not_named"]}


def test_the_option_for_skills_on_the_command_line(env):
    env.transcript(*skill_call("t1"), loaded(put_plugin(env) / "skills" / "pdf"))
    options = ["--session-id", S1, "--transcripts-dir", str(env.transcripts)]
    without = env.call(*options)
    assert without.returncode == 1 and "step 1  Skill  succeeded: unlisted_tool" in without.stdout
    assert env.call(*options, "--skill-shell-off").returncode == 0


def test_a_document_skill_that_ran_as_a_subagent_still_needs_its_transcript(env):
    env.transcript(reply("m1", use("t1", "Skill", skill="document-skills:pdf")),
                   result("t1", toolUseResult={"agentId": "gone"}), loaded(put_plugin(env) / "skills" / "pdf"))
    assert env.build(skill_shell_off=True).step_list["incomplete_reasons"] == ["missing_subagent_transcript"]
