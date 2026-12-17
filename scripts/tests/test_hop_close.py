"""Tests for scripts/hop_close.py: rebuilt brief, hop_run, hop_steps and hop_result events, rerun
replacement, the hop-record parser and the candidate listing for manual hops.

Everything runs in tmp_path: a fake repo root with a copy of the schema, cut-down
transcripts with placeholder text, and a hand-built hop record in the coordinator's
format. git_state is replaced by a fake."""
import hashlib
import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

pytest.importorskip("jsonschema.validators")

SCRIPT_DIR = Path(__file__).resolve().parent.parent
SCHEMA = SCRIPT_DIR.parent / "contracts" / "trace.v0.2.schema.json"
SECRET = "SECRET-TEXT-9c1e"
TASK = "2026-12-09-example-task"
S1 = "11111111-1111-4111-8111-111111111111"
S2 = "22222222-2222-4222-8222-222222222222"
S9 = "99999999-9999-4999-8999-999999999999"
STAMP = "2026-12-09 10:00:00"
TRACE_LABEL = "Trace fields (JSON):"
SECTIONS = ("Files staged", "Test plan", "Self-critique")
SITE = "https://example.org"
FETCH = "mcp__docs_fetcher__fetch_url"
NOTHING_FETCHED = {"rule": "source registration", "result": "not_applicable",
                   "reason": "No page was fetched that needs an entry.", "steps": [], "items": []}


@pytest.fixture
def hc(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT_DIR))
    import hop_close
    import trace_event

    monkeypatch.setattr(trace_event, "git_state", lambda repo_root: ("abc123", False))
    return hop_close


# Cut-down transcript lines with placeholder content; field names follow the transcript format.

def transcript_lines(users=3, ts="2026-12-09T10:05:00.000Z"):
    lines = []
    for i in range(users):
        lines.append({"type": "user", "isSidechain": False, "timestamp": ts,
                      "message": {"role": "user", "content": SECRET}})
        lines.append({"type": "assistant", "isSidechain": False, "timestamp": ts, "version": "9.9.9",
                      "message": {"id": f"m{i}", "model": "example-model", "stop_reason": "end_turn",
                                  "usage": {"input_tokens": 1, "output_tokens": 2,
                                            "cache_read_input_tokens": 3, "cache_creation_input_tokens": 4},
                                  "content": [{"type": "text", "text": SECRET}]}})
    lines.append({"type": "cost-state", "totalCostUSD": 0.5, "totalDuration": 1000,
                  "modelUsage": {"example-model": {"inputTokens": 1, "outputTokens": 2,
                                                   "cacheReadInputTokens": 3, "cacheCreationInputTokens": 4}}})
    return lines


def at(second):
    return f"2026-12-09T10:05:{second:02d}.000Z"


def call_lines(tool_id, name="Read", second=1, model="example-model", sidechain=False, **given):
    """A reply with one tool call, and the line with its result."""
    usage = {"input_tokens": 1, "output_tokens": 2, "cache_read_input_tokens": 3, "cache_creation_input_tokens": 4}
    use = {"type": "tool_use", "id": tool_id, "name": name, "input": given}
    result = {"type": "tool_result", "tool_use_id": tool_id, "content": SECRET}
    return [{"type": "assistant", "isSidechain": sidechain, "timestamp": at(second), "version": "9.9.9",
             "message": {"id": f"m-{tool_id}", "model": model, "stop_reason": "tool_use", "usage": usage, "content": [use]}},
            {"type": "user", "isSidechain": sidechain, "timestamp": at(second),
             "message": {"role": "user", "content": [result]}}]


def write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def record_text(entries, prompt="Do the thing."):
    """A hop record in the coordinator's format. entries: [(trace dict or None, gaps list)], with the
    status as a third value if it is not "complete"; None leaves the line out."""
    parts = ["# Brief record: hop 1, developer worker (run 20261209-100000)\n"]
    for n, (trace, gaps, *status) in enumerate(entries, start=1):
        status = status[0] if status else "complete"
        parts.append(f"\n## {n}. routing prompt — {STAMP}\n\n````text\n{prompt}\n````\n")
        body = ["", "Returned:", "", *([] if status is None else [f"- status: {status}"]),
                "- deliverable_path: report.md",
                "- self_critique (verbatim):", "", "```text", "ok", "```", "", "- gaps:", "",
                "```json", json.dumps(gaps), "```", "", "Context use:", "",
                "- Result totals (last ResultMessage): not reported"]
        if trace is not None:
            body += ["", TRACE_LABEL, "", "```json", json.dumps(trace), "```"]
        parts.append(f"\n## Result {n}: routing prompt — {STAMP}\n" + "\n".join(body) + "\n")
    return "".join(parts)


def trace(session_id=S1, num_turns=3, precompact_count=0):
    return {"session_id": session_id, "num_turns": num_turns, "precompact_count": precompact_count}


class Env:
    def __init__(self, tmp_path, hc):
        self.repo = tmp_path / "repo"
        (self.repo / "contracts").mkdir(parents=True)
        (self.repo / "contracts" / SCHEMA.name).write_bytes(SCHEMA.read_bytes())
        self.topic_dir = self.repo / "output" / "intermediate_outputs" / "topic_x"
        self.topic_dir.mkdir(parents=True)
        self.brief = self.topic_dir / "brief.md"
        self.brief.write_text("## Task\nBuild it.\n\nSuggested fetch budget: 3 sources.\n", encoding="utf-8")
        self.deliverable = self.topic_dir / "report.md"
        self.deliverable.write_text("# Report\n## Files staged\nx\n## Self-critique\ny\n", encoding="utf-8")
        self.record = self.topic_dir / "coordinator_hop_1_developer_brief_20261209-100000.md"
        self.record.write_text(record_text([(trace(), ["gap one"])]), encoding="utf-8")
        worker_dir = self.repo / "workers" / "developer"
        worker_dir.mkdir(parents=True)
        self.projects = tmp_path / "projects"
        self.folder = self.projects / hc.slug(worker_dir.resolve())
        write_jsonl(self.folder / f"{S1}.jsonl", transcript_lines())
        self.target = self.topic_dir / f"trace_rebuilt_{TASK}.jsonl"
        self.worker_dir = worker_dir
        self.registry = self.repo / "servers" / "docs_fetcher"
        self.registry.mkdir(parents=True)
        self.register()

    def register(self, *urls):
        """The registry files, last modified before the sessions."""
        for name in ("libraries", "clis", "other_sources"):
            path = self.registry / f"{name}.json"
            path.write_text(json.dumps({url: url for url in urls} if name == "other_sources" else {}), encoding="utf-8")
            set_mtime(path, "2026-12-01T00:00:00+00:00")

    def transcript(self, *rows, session=S1, ended=True):
        write_jsonl(self.folder / f"{session}.jsonl", [*rows, *(transcript_lines(users=0) if ended else [])])

    def settings(self, *options, name="settings.local.json"):
        """Settings of the worker's folder with the capture hook on two events."""
        hook = {"type": "command", "command": "python3",
                "args": ["${CLAUDE_PROJECT_DIR}/../../scripts/capture_steps.py", *options], "timeout": 120}
        groups = [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo"}, hook]}]
        path = self.worker_dir / ".claude" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({"permissions": {}, "hooks": {"PreToolUse": groups, "PostToolUse": groups}}),
                        encoding="utf-8")
        return path

    def events(self):
        return [json.loads(line) for line in self.target.read_text(encoding="utf-8").splitlines()]

    def by_event(self):
        return {e["event"]: e for e in self.events()}


@pytest.fixture
def env(tmp_path, hc):
    return Env(tmp_path, hc)


@pytest.fixture
def close(hc, env, capsys):
    """Run main(); return (exit code, stdout, stderr)."""

    def run(*extra, mode="coordinator", record=True, sections=SECTIONS):
        argv = ["--topic", "topic_x", "--task-id", TASK, "--hop", "1", "--mode", mode,
                "--worker", "developer", "--brief", str(env.brief), "--deliverable", str(env.deliverable),
                "--projects-root", str(env.projects), "--repo-root", str(env.repo)]
        for section in sections:
            argv += ["--section", section]
        if mode == "coordinator" and record:
            argv += ["--hop-record", str(env.record)]
        with pytest.raises(SystemExit) as info:
            hc.main(argv + list(extra))
        out = capsys.readouterr()
        return info.value.code, out.out, out.err

    return run


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def assert_valid(events):
    from jsonschema.validators import Draft202012Validator

    validator = Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))
    for event in events:
        assert list(validator.iter_errors(event)) == [], event["event"]


# ---------------------------------------------------------------------------
# Coordinator mode
# ---------------------------------------------------------------------------

def test_coordinator_close_writes_four_valid_events(close, env):
    code, out, err = close()
    assert code == 0 and "wrote brief, hop_run, hop_steps and hop_result (0 replaced)" in out
    events = env.events()
    assert [e["event"] for e in events] == ["brief", "hop_run", "hop_steps", "hop_result"]
    assert_valid(events)
    for event in events:
        assert event["event_id"] == str(uuid.uuid5(uuid.NAMESPACE_URL, f"trace-event:{TASK}:1:{event['event']}"))
        assert (event["task_id"], event["hop"], event["mode"]) == (TASK, 1, "coordinator")
        assert (event["harness_commit"], event["harness_dirty"]) == ("abc123", False)
    brief, hop_run, hop_steps, hop_result = events

    assert brief["source"] == "coordinator" and brief["fidelity"] == "recorded"
    assert brief["ts"] == datetime(2026, 12, 9, 10, 0, 0).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert brief["data"] == {
        "worker": "developer",
        "brief_ref": {"path": "output/intermediate_outputs/topic_x/brief.md", "sha256": sha(env.brief)},
        "fetch_budget": 3,
        "approved_urls": [],
        "output_ref": {"path": "output/intermediate_outputs/topic_x/report.md", "sha256": sha(env.deliverable)},
        "required_sections": list(SECTIONS),
        "unverified_claims_flagged": None,
    }

    assert hop_run["source"] == "transcript" and hop_run["fidelity"] == "recorded"
    assert hop_run["ts"] == "2026-12-09T10:05:00.000Z"
    data = hop_run["data"]
    assert data["session_ids"] == [S1] and data["missing_session_ids"] == []
    assert (data["turns"], data["assistant_messages"], data["compacted"]) == (3, 3, False)
    assert data["tokens"] == {"example-model": {"input": 1, "output": 2, "cache_read": 3, "cache_creation": 4}}
    assert "warning" not in err
    assert [session["session_id"] for session in data["context"]["sessions"]] == [S1]

    assert {**hop_steps, "event": None, "event_id": None, "data": None} == {
        **hop_run, "event": None, "event_id": None, "data": None}
    assert hop_steps["data"] == {"complete": True, "incomplete_reasons": [], "step_count": 0,
                                 "not_fully_known_count": 0, "session_ids": [S1], "missing_session_ids": [],
                                 "watched_folders": None, "steps": []}

    assert hop_result["source"] == "check"
    assert hop_result["data"] == {
        "deliverable_ref": brief["data"]["output_ref"],
        "sections_present": ["Files staged", "Self-critique"],
        "sections_missing": ["Test plan"],
        "self_critique_ref": {"path": f"output/intermediate_outputs/topic_x/{env.record.name}",
                              "sha256": sha(env.record)},
        "gaps": ["gap one"],
        "acceptance": "fail",
        "validator": "section scan (hop_close.py)",
        "grounding": None,
        "checks": [NOTHING_FETCHED],
    }
    assert SECRET not in env.target.read_text(encoding="utf-8") + out + err


def test_rerun_replaces_events_in_place_and_keeps_other_lines(close, env):
    other = {"schema_version": "0.2", "event_id": "kept", "event": "gate"}
    write_jsonl(env.target, [other])
    assert close()[0] == 0
    env.deliverable.write_text("# Report\n## Files staged\n## Test plan\n## Self-critique\n", encoding="utf-8")
    code, out, _ = close()
    assert code == 0 and "(4 replaced)" in out
    events = env.events()
    assert len(events) == 5 and events[0] == other
    assert [e["event"] for e in events[1:]] == ["brief", "hop_run", "hop_steps", "hop_result"]
    result = env.by_event()["hop_result"]["data"]
    assert result["deliverable_ref"]["sha256"] == sha(env.deliverable)
    assert result["sections_missing"] == [] and result["acceptance"] == "pass"


def test_unparseable_trace_file_stops_without_writing(close, env):
    env.target.write_text("not json\n", encoding="utf-8")
    code, _, err = close()
    assert code == 2 and "line 1" in err and "nothing written" in err
    assert env.target.read_text(encoding="utf-8") == "not json\n"


def test_turns_differing_from_num_turns_warns(close, env):
    env.record.write_text(record_text([(trace(num_turns=9), [])]), encoding="utf-8")
    code, _, err = close()
    assert code == 0
    assert "warning: transcript turns 3 differs from num_turns 9" in err
    assert env.by_event()["hop_run"]["data"]["turns"] == 3


def test_num_turns_of_resumed_entries_are_summed(close, env):
    env.record.write_text(record_text([(trace(num_turns=1), []), (trace(num_turns=2), ["later"])]),
                          encoding="utf-8")
    code, _, err = close()
    assert code == 0 and "warning" not in err
    events = env.by_event()
    assert events["hop_run"]["data"]["session_ids"] == [S1]
    assert events["hop_result"]["data"]["gaps"] == ["later"]


def compacted_lines():
    """A session with one compaction: the marker, the summary as a user line, and one more reply."""
    return [*transcript_lines()[:-1],
            {"type": "system", "subtype": "compact_boundary", "isSidechain": False, "timestamp": at(1), "content": SECRET,
             "compactMetadata": {"trigger": "auto", "preTokens": 900, "postTokens": 50}},
            {"type": "user", "isSidechain": False, "isCompactSummary": True, "timestamp": at(1),
             "message": {"role": "user", "content": SECRET}},
            *call_lines("t1", second=2, file_path="/x")]


@pytest.mark.parametrize("counts, warned", [((1,), False), ((0, 1), False), ((None,), False), ((0,), True),
                                            ((2,), True), ((2, None), True)])
def test_compacted_comes_from_the_transcripts(close, env, counts, warned):
    env.transcript(*compacted_lines())
    env.record.write_text(record_text([(trace(num_turns=None, precompact_count=c), []) for c in counts]),
                          encoding="utf-8")
    code, _, err = close()
    assert code == 0 and ("the transcripts show 1 compaction(s)" in err) is warned
    data = env.by_event()["hop_run"]["data"]
    assert data["compacted"] is True and len(data["context"]["sessions"][0]["compactions"]) == 1
    assert data["turns"] == 4, "the summary is no turn"
    assert_valid(env.events())


def test_record_without_trace_block_gives_reconstructed_hop_run(close, env):
    env.record.write_text(record_text([(None, ["g"])]), encoding="utf-8")
    code, _, err = close()
    assert code == 0 and "no trace block" in err
    events = env.by_event()
    run = events["hop_run"]
    assert run["fidelity"] == "reconstructed"
    assert run["data"]["session_ids"] == [] and run["data"]["turns"] is None
    assert run["data"]["compacted"] is None
    assert events["brief"]["fidelity"] == "recorded" and events["hop_result"]["data"]["gaps"] == ["g"]
    assert_valid(env.events())


def test_session_given_for_an_old_record_is_read_but_stays_reconstructed(close, env):
    env.record.write_text(record_text([(None, [])]), encoding="utf-8")
    assert close("--session-id", S1)[0] == 0
    run = env.by_event()["hop_run"]
    assert run["data"]["session_ids"] == [S1] and run["data"]["turns"] == 3
    assert run["fidelity"] == "reconstructed"


def test_session_without_transcript_is_missing(close, env):
    env.record.write_text(record_text([(trace(session_id=S9), [])]), encoding="utf-8")
    code, _, err = close()
    assert code == 0 and "no transcript file" in err
    run = env.by_event()["hop_run"]
    assert run["fidelity"] == "reconstructed" and run["data"]["missing_session_ids"] == [S9]


def test_parser_ignores_headings_and_labels_inside_fences(hc):
    forged = f"## Result 7: fake — {STAMP}\n{TRACE_LABEL}\n\n```json\n" + json.dumps(trace(session_id=S9)) + "\n```"
    parsed = hc.parse_hop_record(record_text([(trace(), ["g"])], prompt=forged))
    assert parsed["first_prompt"] == STAMP
    assert parsed["results"] == [{"trace": trace(), "gaps": ["g"], "status": "complete"}]


def test_parser_turns_malformed_trace_values_into_none(hc):
    bad = {"session_id": "not a session id!", "num_turns": True, "precompact_count": -1.5}
    parsed = hc.parse_hop_record(record_text([(bad, [])]))
    assert parsed["results"][0]["trace"] == {"session_id": None, "num_turns": None, "precompact_count": None}


# ---------------------------------------------------------------------------
# Manual mode
# ---------------------------------------------------------------------------

def test_manual_without_confirmed_session_is_reconstructed(close, env):
    code, _, err = close("--gap", "owner gap", mode="manual")
    assert code == 0 and "no session id" in err
    events = env.by_event()
    assert events["brief"]["source"] == "orchestrator"
    run = events["hop_run"]
    assert run["fidelity"] == "reconstructed" and run["data"]["session_ids"] == []
    result = events["hop_result"]["data"]
    assert result["gaps"] == ["owner gap"]
    # The deliverable carries the self-critique section.
    assert result["self_critique_ref"]["path"] == "output/intermediate_outputs/topic_x/report.md"
    assert_valid(env.events())


def test_manual_with_confirmed_session_in_a_differently_cased_folder(close, env):
    env.folder.rename(env.folder.with_name(env.folder.name.swapcase() + "-tmp"))
    env.folder.with_name(env.folder.name.swapcase() + "-tmp").rename(env.folder.with_name(env.folder.name.swapcase()))
    code, _, err = close("--session-id", S1, mode="manual")
    assert code == 0
    run = env.by_event()["hop_run"]
    assert run["fidelity"] == "recorded" and run["data"]["turns"] == 3
    assert run["data"]["compacted"] is False and "warning" not in err


def test_transcripts_dir_replaces_the_folder_lookup(close, env, tmp_path):
    other = tmp_path / "copied"
    write_jsonl(other / f"{S2}.jsonl", transcript_lines(users=2))
    assert close("--session-id", S2, "--transcripts-dir", str(other), mode="manual")[0] == 0
    assert env.by_event()["hop_run"]["data"]["turns"] == 2


def test_manual_mode_refuses_a_hop_record(close, env):
    code, _, err = close("--hop-record", str(env.record), mode="manual")
    assert code == 2 and "manual hops have no hop record" in err


# ---------------------------------------------------------------------------
# hop_result and brief options
# ---------------------------------------------------------------------------

def test_grounding_counts_and_acceptance_override(close, env):
    assert close("--grounding", "5", "1", "0", "--acceptance", "escalated", "--validator", "Validator worker")[0] == 0
    result = env.by_event()["hop_result"]["data"]
    assert result["grounding"] == {"quotes": 5, "unmatched": 1, "case_differs": 0}
    assert result["acceptance"] == "escalated" and result["validator"] == "Validator worker"


def test_grounding_needs_three_counts(close):
    assert close("--grounding", "5", "1")[0] == 2


def test_missing_deliverable(close, env):
    env.deliverable.unlink()
    code, _, err = close()
    assert code == 0 and "does not exist" in err
    events = env.by_event()
    assert events["brief"]["data"]["output_ref"] is None
    result = events["hop_result"]["data"]
    assert result["deliverable_ref"] is None and result["sections_missing"] == list(SECTIONS)
    assert result["sections_present"] == [] and result["acceptance"] == "fail"


def test_fetch_budget_option_wins_and_absence_gives_null(close, env):
    assert close("--fetch-budget", "7", "--approved-url", "https://example.org/a",
                 "--unverified-claims-flagged", "true")[0] == 0
    data = env.by_event()["brief"]["data"]
    assert data["fetch_budget"] == 7 and data["approved_urls"] == ["https://example.org/a"]
    assert data["unverified_claims_flagged"] is True
    env.brief.write_text("No budget here.\n", encoding="utf-8")
    assert close()[0] == 0
    assert env.by_event()["brief"]["data"]["fetch_budget"] is None


def test_self_critique_option(close, env):
    other = env.topic_dir / "critique.md"
    other.write_text("c\n", encoding="utf-8")
    assert close("--self-critique", str(other))[0] == 0
    assert env.by_event()["hop_result"]["data"]["self_critique_ref"]["sha256"] == sha(other)


def test_invalid_event_is_reported_and_nothing_written(close, env):
    code, _, err = close("--brief-ts", "yesterday")
    assert code == 2 and "invalid event" in err and "ts:" in err
    assert not env.target.exists()


@pytest.mark.parametrize("extra, mode, record, expected", [
    ((), "coordinator", False, "--hop-record is required"),
    (("--session-id", "bad id!"), "coordinator", True, "--session-id"),
    (("--context-window", "0"), "coordinator", True, "--context-window"),
])
def test_bad_invocations_exit_2(close, extra, mode, record, expected):
    code, _, err = close(*extra, mode=mode, record=record)
    assert code == 2 and expected in err


def test_bad_task_id_exits_2(hc, env, capsys):
    with pytest.raises(SystemExit) as info:
        hc.main(["--topic", "topic_x", "--task-id", "example", "--hop", "1", "--mode", "manual",
                 "--worker", "developer", "--brief", str(env.brief), "--deliverable", str(env.deliverable),
                 "--repo-root", str(env.repo)])
    assert info.value.code == 2 and "--task-id" in capsys.readouterr().err


def test_missing_brief_exits_2(hc, env, capsys):
    with pytest.raises(SystemExit) as info:
        hc.main(["--topic", "topic_x", "--task-id", TASK, "--hop", "1", "--mode", "manual",
                 "--worker", "developer", "--brief", str(env.topic_dir / "nope.md"),
                 "--deliverable", str(env.deliverable), "--repo-root", str(env.repo)])
    assert info.value.code == 2 and "--brief" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Candidate listing and folder slug
# ---------------------------------------------------------------------------

def set_mtime(path, iso):
    moment = datetime.fromisoformat(iso).timestamp()
    os.utime(path, (moment, moment))


def test_list_candidates_shows_metadata_of_files_in_the_window(hc, env, capsys):
    inside = env.folder / f"{S1}.jsonl"
    before = write_jsonl(env.folder / f"{S2}.jsonl", transcript_lines(users=1))
    after = write_jsonl(env.folder / f"{S9}.jsonl", transcript_lines(users=1))
    set_mtime(before, "2026-12-09T08:00:00+00:00")
    set_mtime(inside, "2026-12-09T10:30:00+00:00")
    set_mtime(after, "2026-12-09T13:00:00+00:00")
    with pytest.raises(SystemExit) as info:
        hc.main(["--list-candidates", "--worker", "developer", "--since", "2026-12-09T10:00:00Z",
                 "--until", "2026-12-09T12:00:00Z", "--projects-root", str(env.projects),
                 "--repo-root", str(env.repo)])
    out = capsys.readouterr()
    assert info.value.code == 0
    lines = out.out.splitlines()
    assert lines[0] == "session_id\tmodified_utc\tsize_bytes\tmain_user_lines"
    assert lines[1:] == [f"{S1}\t2026-12-09T10:30:00Z\t{inside.stat().st_size}\t3"]
    assert SECRET not in out.out + out.err
    assert not env.target.exists()


def test_list_candidates_needs_the_window(hc, env, capsys):
    with pytest.raises(SystemExit) as info:
        hc.main(["--list-candidates", "--worker", "developer", "--since", "2026-12-09T10:00:00Z"])
    assert info.value.code == 2 and "--until" in capsys.readouterr().err


def test_list_candidates_rejects_a_reversed_window(hc, env, capsys):
    with pytest.raises(SystemExit) as info:
        hc.main(["--list-candidates", "--worker", "developer", "--since", "2026-12-09T12:00:00Z",
                 "--until", "2026-12-09T10:00:00Z", "--projects-root", str(env.projects)])
    assert info.value.code == 2


@pytest.mark.parametrize("path, expected", [
    ("/Users/someone/resume-test", "-Users-someone-resume-test"),
    ("/Users/someone/Desktop/personal/repo-claude-agents/claude_agents",
     "-Users-someone-Desktop-personal-repo-claude-agents-claude-agents"),
    ("/a b/c.d", "-a-b-c-d"),
])
def test_slug(hc, path, expected):
    assert hc.slug(path) == expected


def test_project_folders_match_case_insensitively(hc, tmp_path):
    root = tmp_path / "projects"
    (root / "-Users-x-Desktop-Personal-repo").mkdir(parents=True)
    (root / "-Users-x-Desktop-other").mkdir()
    found = hc.project_folders(root, "/Users/x/Desktop/personal/repo")
    assert [p.name for p in found] == ["-Users-x-Desktop-Personal-repo"]
    assert hc.project_folders(tmp_path / "absent", "/x") == []


# ---------------------------------------------------------------------------
# Review fixes (2026-12-10)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text, budget", [
    ("- **Fetch budget:** 7 distinct URLs\n", 7),
    ("**Fetch budget**: 4 sources\n", 4),
    ("_Fetch budget:_ 2\n", 2),
])
def test_fetch_budget_with_markdown_emphasis(close, env, text, budget):
    env.brief.write_text(text, encoding="utf-8")
    assert close()[0] == 0
    assert env.by_event()["brief"]["data"]["fetch_budget"] == budget


@pytest.mark.parametrize("ts", ["2026-12-10T24:30:00Z", "2026-02-30T10:00:00Z"])
def test_unreadable_brief_ts_is_refused_before_writing(close, env, ts):
    code, _, err = close("--brief-ts", ts)
    assert code == 2 and "invalid event" in err and "ts: format:" in err
    assert not env.target.exists()


def test_upsert_keeps_a_raw_line_separator_inside_a_json_string(hc, tmp_path):
    path = tmp_path / "trace_rebuilt_x.jsonl"
    first = '{"schema_version": "0.2", "event_id": "e1", "note": "a\u2028b"}\n'
    path.write_text(first + '{"schema_version": "0.2", "event_id": "e2"}\n', encoding="utf-8")
    assert hc.upsert(path, [{"event_id": "e2", "note": "new"}]) == 1
    lines = path.read_text(encoding="utf-8").split("\n")
    assert [json.loads(line) for line in lines if line] == [
        {"schema_version": "0.2", "event_id": "e1", "note": "a\u2028b"}, {"event_id": "e2", "note": "new"}]


@pytest.mark.parametrize("text, budget", [
    ("**Fetch budget:** 7\n\nSuggested fetch budget: 1 source.\n", 1),
    ("The old one had **Fetch budget:** 7.\n- **Suggested fetch budget:** 2 sources\n", 2),
    ("> Suggested fetch budget: 7\n1. _Suggested fetch budget:_ 3\nSuggested fetch budget: 9\n", 3),
    ("Keep to the fetch budget: 5 pages.\n", 5),
])
def test_the_briefs_own_budget_line_wins_over_a_quoted_one(close, env, text, budget):
    env.brief.write_text(text, encoding="utf-8")
    assert close()[0] == 0
    assert env.by_event()["brief"]["data"]["fetch_budget"] == budget


# ---------------------------------------------------------------------------
# Contract v0.2 (2026-12-16)
# ---------------------------------------------------------------------------

def test_figures_steps_and_check_cover_the_subagent(close, env):
    env.register(SITE + "/x")
    env.transcript(*call_lines("t1", file_path=str(env.repo / "a.md")), *call_lines("t2", FETCH, 2, url=SITE + "/x"),
                   *call_lines("t3", "Agent", 3, prompt=SECRET))
    subagents = env.folder / S1 / "subagents"
    write_jsonl(subagents / "agent-a1.jsonl",
                call_lines("u1", FETCH, 4, model="side-model", sidechain=True, url=SITE + "/y"))
    (subagents / "agent-a1.meta.json").write_text(json.dumps({"toolUseId": "t3"}), encoding="utf-8")
    code, out, err = close("--context-window", "1000")
    assert code == 0, err
    events = env.by_event()
    assert_valid(env.events())
    data = events["hop_run"]["data"]
    assert {key: data[key] for key in ("tool_calls", "mcp_calls", "distinct_urls_fetched", "subagent_turns", "models",
                                       "turns", "assistant_messages", "stop_reasons", "cost_usd", "peak_context_pct")} == {
        "tool_calls": 4, "mcp_calls": 2, "distinct_urls_fetched": 2, "subagent_turns": 1,
        "models": ["example-model", "side-model"], "turns": 3, "assistant_messages": 3,
        "stop_reasons": {"tool_use": 3}, "cost_usd": 0.5, "peak_context_pct": 0.8}
    assert data["context"]["sessions"][0]["window_tokens"] == 1000
    assert events["hop_run"]["ts"] == at(3), "the time of the session's own last line"
    steps = events["hop_steps"]["data"]
    assert steps["complete"] is True
    assert [(step["tool_use_id"], step["target"], step["sidechain"]) for step in steps["steps"]] == [
        ("t1", "a.md", False), ("t2", SITE + "/x", False), ("t3", None, False), ("u1", SITE + "/y", True)]
    (check,) = events["hop_result"]["data"]["checks"]
    assert (check["result"], check["steps"]) == ("fail", [2, 4])
    assert "warning: source registration: fail." in err and SITE + "/y (in no registry file)" in err
    assert SECRET not in env.target.read_text(encoding="utf-8") + out + err


def test_a_session_named_twice_counts_once(close, env):
    assert close("--session-id", S1)[0] == 0
    data = env.by_event()["hop_run"]["data"]
    assert data["session_ids"] == [S1] and data["turns"] == 3


@pytest.mark.parametrize("entries, extra, read", [
    (None, (), []),
    ([], ("--session-id", S1), [S1]),
    ([(None, [])], (), []),
    ([(None, [])], ("--session-id", S1), [S1]),
    ([(trace(), []), (trace(session_id=None), [])], (), [S1]),
])
def test_a_session_that_is_not_known_makes_the_list_not_complete(close, env, entries, extra, read):
    if entries is not None:
        env.record.write_text(record_text(entries), encoding="utf-8")
    code, _, err = close(*extra, mode="manual" if entries is None else "coordinator")
    assert code == 0 and "warning: the step list is not complete (session_not_known)" in err
    events = env.by_event()
    steps = events["hop_steps"]["data"]
    assert steps["complete"] is False and steps["incomplete_reasons"] == ["session_not_known"]
    assert steps["session_ids"] == read and events["hop_steps"]["fidelity"] == "reconstructed"
    assert events["hop_run"]["data"]["compacted"] is None
    assert events["hop_result"]["data"]["checks"][0]["result"] == "unknown"
    assert "warning: source registration: unknown." in err
    assert_valid(env.events())


@pytest.mark.parametrize("rows", [transcript_lines()[:-1], [*transcript_lines(), *call_lines("t1", file_path="/x")]])
def test_an_open_session_has_no_cost_and_no_complete_list(close, env, rows):
    env.transcript(*rows, ended=False)
    code, _, err = close()
    assert code == 0 and "not complete (session_open)" in err
    events = env.by_event()
    data = events["hop_run"]["data"]
    assert (data["cost_usd"], data["duration_s"], data["tokens"]) == (None, None, None)
    assert data["assistant_messages"] >= 3 and data["compacted"] is False
    assert events["hop_steps"]["data"]["incomplete_reasons"] == ["session_open"]
    assert events["hop_result"]["data"]["checks"][0]["result"] == "unknown"
    assert_valid(env.events())


def test_one_open_session_of_two_leaves_the_cost_null(close, env):
    env.transcript(*transcript_lines()[:-1], session=S2, ended=False)
    assert close("--session-id", S2)[0] == 0
    events = env.by_event()
    assert events["hop_run"]["data"]["cost_usd"] is None
    assert events["hop_steps"]["data"]["incomplete_reasons"] == ["session_open"]


def test_a_missing_transcript_next_to_one_that_was_read(close, env):
    assert close("--session-id", S9)[0] == 0
    events = env.by_event()
    run, steps = events["hop_run"]["data"], events["hop_steps"]["data"]
    assert run["session_ids"] == steps["session_ids"] == [S1, S9]
    assert run["missing_session_ids"] == steps["missing_session_ids"] == [S9]
    assert run["compacted"] is None and [s["session_id"] for s in run["context"]["sessions"]] == [S1]
    assert steps["incomplete_reasons"] == ["missing_transcript"]
    assert_valid(env.events())


def test_repeated_gaps_are_dropped(close, env):
    env.record.write_text(record_text([(trace(), ["b", "a", "b"])]), encoding="utf-8")
    assert close("--gap", "a", "--gap", "c")[0] == 0
    assert env.by_event()["hop_result"]["data"]["gaps"] == ["b", "a", "c"]


def test_a_malformed_call_explains_a_different_number_of_calls(close, env):
    lines = call_lines("t1", file_path="/x")
    del lines[0]["message"]["content"][0]["name"]
    env.transcript(*lines)
    assert close()[0] == 0
    events = env.by_event()
    assert events["hop_run"]["data"]["tool_calls"] == 1 and events["hop_steps"]["data"]["step_count"] == 0
    assert events["hop_steps"]["data"]["incomplete_reasons"] == ["malformed_call"]


@pytest.mark.parametrize("owner, name, broken", [
    ("trace_steps", "self_check", ["a broken rule"]),
    (None, "broken_rules", ["a broken rule"]),
    (None, "call_difference", "a broken rule"),
])
def test_a_broken_rule_stops_the_hop_close(close, env, hc, monkeypatch, owner, name, broken):
    monkeypatch.setattr(getattr(hc, owner) if owner else hc, name, lambda *args: broken)
    code, _, err = close()
    assert code == 2 and "a broken rule" in err and "nothing written" in err
    assert not env.target.exists()


@pytest.mark.parametrize("damage, checks, text", [
    ({}, [NOTHING_FETCHED], None),
    ({"session_ids": [S2]}, [], "session_ids differs"),
    ({"missing_session_ids": [S1]}, [], "missing_session_ids differs"),
    ({"compacted": True}, [], "compacted"),
    ({"compacted": None}, [], "compacted"),
    ({"context": None}, [], "context does not cover"),
    ({}, [{"steps": [2], "items": []}], "names a step"),
    ({}, [{"steps": [1], "items": [{"steps": [2]}]}], "names a step"),
])
def test_broken_rules(hc, env, damage, checks, text):
    env.transcript(*call_lines("t1", file_path="/x"))
    run = hc.read_sessions([S1], [env.folder], env.repo)
    found = hc.broken_rules({**run.figures, **damage}, run.step_list, checks)
    assert found == [] if text is None else any(text in line for line in found)


@pytest.mark.parametrize("calls, steps, same", [(None, 0, True), (3, 3, True), (3, 4, False), (None, 1, False)])
def test_call_difference(hc, calls, steps, same):
    assert (hc.call_difference({"tool_calls": calls}, {"step_count": steps}) is None) is same


def test_a_trace_file_of_another_version_is_left_alone(close, env):
    write_jsonl(env.target, [{"schema_version": "0.1", "event_id": "old", "event": "gate"}])
    before = env.target.read_bytes()
    code, _, err = close()
    assert code == 2 and "another schema version" in err and "nothing written" in err
    assert env.target.read_bytes() == before


def test_watched_folders_are_those_of_the_capture_hook(hc, env, tmp_path, capsys):
    lab, gone = tmp_path / "lab", tmp_path / "gone"
    lab.mkdir()
    env.settings("--root", "${CLAUDE_PROJECT_DIR}", "--root", "${CLAUDE_PROJECT_DIR}/../../output", "--root", str(lab),
                 "--optional-root", str(gone), "--optional-root", "~/no-such-folder-x1",
                 "--shared", str(lab / "s"), "--excluded-commands", "uv run *")
    env.settings("--root", str(lab), name="settings.json")
    assert hc.watched_folders(env.worker_dir.resolve(), env.repo.resolve()) == {
        "lab": lab.resolve(), "gone": gone.resolve(),
        "no-such-folder-x1": (Path.home() / "no-such-folder-x1").resolve()}
    assert "warning" not in capsys.readouterr().err


@pytest.mark.parametrize("text, message", [
    (None, "note: no capture hook"),
    ('{"hooks": {"PreToolUse": [{"hooks": [{"command": "x"}, {"args": [1]}, 2]}, 3], "Stop": 4}}', "note: no capture hook"),
    ("{broken", "warning: settings.json in the session's folder cannot be read"),
])
def test_settings_without_a_usable_hook_name_no_folder(hc, env, capsys, text, message):
    if text is not None:
        env.settings(name="settings.json").write_text(text, encoding="utf-8")
    assert hc.watched_folders(env.worker_dir, env.repo) == {}
    assert message in capsys.readouterr().err


def test_two_watched_folders_of_one_name_are_not_used(hc, env, tmp_path, capsys):
    for name in ("a", "b"):
        (tmp_path / name / "lab").mkdir(parents=True)
    env.settings("--root", str(tmp_path / "a" / "lab"), "--root", str(tmp_path / "b" / "lab"))
    assert hc.watched_folders(env.worker_dir, env.repo) == {}
    assert "warning: the capture hook's folders cannot be used" in capsys.readouterr().err


def test_a_path_in_a_watched_folder_is_named_in_the_steps(close, env, tmp_path):
    lab = tmp_path / "lab"
    lab.mkdir()
    env.settings("--root", "${CLAUDE_PROJECT_DIR}", "--root", str(lab))
    lists = {key: [] for key in ("added", "changed", "deleted", "generated", "uncredited")}
    write_jsonl(env.repo / "logs" / "steps" / f"{S1}.jsonl", [
        {"tool_use_id": "b1", "result": "succeeded", "capture": "complete", "errors": [], "overlaps": [],
         "outside_sandbox": False, "watched_folders": ["workers/developer", "lab"], **lists}])
    env.transcript(*call_lines("b1", "Bash", command=SECRET), *call_lines("t1", "Write", 2, file_path=str(lab / "x.md")))
    assert close()[0] == 0
    steps = env.by_event()["hop_steps"]["data"]
    assert steps["complete"] is True and steps["watched_folders"] == ["workers/developer", "lab"]
    assert [step["target"] for step in steps["steps"]] == [None, "lab/x.md"]


# ---------------------------------------------------------------------------
# Gaps of a failed result entry (2026-12-16)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("entries, gaps", [
    ([("a", "complete"), ("error", "malformed")], ["a"]),
    ([("a", None), ("error", "malformed")], ["a"]),
    ([("a", "complete"), ("b", "complete"), ("error", "malformed")], ["b"]),
    ([("error", "malformed"), ("b", "blocked")], ["b"]),
    ([("a", "complete"), ("b", None)], ["b"]),
    ([("error", "malformed"), ("error", "malformed")], []),
])
def test_gaps_come_from_the_last_entry_that_is_not_malformed(close, env, entries, gaps):
    env.record.write_text(record_text([(trace(), [gap], status) for gap, status in entries]), encoding="utf-8")
    code, _, err = close("--gap", "own")
    assert code == 0 and env.by_event()["hop_result"]["data"]["gaps"] == [*gaps, "own"]
    assert ("note: every result entry with gaps in the hop record is malformed" in err) is (not gaps)


def test_a_status_inside_a_fence_is_not_the_entrys_own(hc):
    text = record_text([(trace(), ["g"], None)]).replace("\nok\n", "\n- status: malformed\n")
    assert "- status: malformed" in text
    assert hc.parse_hop_record(text)["results"][0]["status"] is None


# ---------------------------------------------------------------------------
# Shell commands in skills
# ---------------------------------------------------------------------------

OFF = {"disableSkillShellExecution": True}


def put_settings(env, local, project=None):
    folder = env.worker_dir / ".claude"
    folder.mkdir(exist_ok=True)
    for name, value in (("settings.local.json", local), ("settings.json", project)):
        if value is not None:
            (folder / name).write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")


@pytest.mark.parametrize("local, project, expected", [
    (None, None, False),
    ({}, None, False),
    (OFF, None, True),
    (OFF, {}, True),
    ({}, OFF, True),
    (OFF, {"disableSkillShellExecution": False}, False),
    ({"disableSkillShellExecution": False}, OFF, False),
    ({"disableSkillShellExecution": "true"}, None, False),
    ({"disableSkillShellExecution": 1}, None, False),
    ("{broken", OFF, False),
    ([], OFF, False),
])
def test_skill_shell_off(hc, env, local, project, expected):
    put_settings(env, local, project)
    assert hc.skill_shell_off(env.worker_dir) is expected


def loaded_skill(tmp_path, call_id, ts):
    """A version of the document plugin whose skill starts nothing, and the line that names its folder."""
    version = tmp_path / "plugins" / "document-skills" / "v1"
    folder = version / "skills" / "pdf"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("---\nname: pdf\n---\n", encoding="utf-8")
    (version / ".claude-plugin").mkdir()
    marketplace = {"name": "m", "plugins": [{"name": "document-skills", "source": "./"}]}
    (version / ".claude-plugin" / "marketplace.json").write_text(json.dumps(marketplace), encoding="utf-8")
    return version, {"type": "user", "isSidechain": False, "isMeta": True, "sourceToolUseID": call_id, "timestamp": ts,
                     "message": {"role": "user", "content": [
                         {"type": "text", "text": f"Base directory for this skill: {folder}\n\n{SECRET}"}]}}


@pytest.mark.parametrize("settings, hooks, reasons", [
    (OFF, False, []),
    (OFF, True, ["skill_may_run_something"]),
    ({}, False, ["unlisted_tool"]),
])
def test_a_document_skill_is_judged_by_the_settings_and_its_plugin(close, env, tmp_path, settings, hooks, reasons):
    put_settings(env, settings)
    version, line = loaded_skill(tmp_path, "t1", at(2))
    if hooks:
        (version / "hooks").mkdir()
    env.transcript(*call_lines("t1", "Skill", skill="document-skills:pdf"), line)
    assert close()[0] == 0
    steps = env.by_event()["hop_steps"]["data"]
    assert steps["steps"][0]["unknown_reasons"] == reasons and steps["complete"] is (not reasons)
    assert str(version) not in json.dumps(env.events())
    assert_valid(env.events())
