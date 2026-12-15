"""Tests for scripts/hop_close.py: rebuilt brief, hop_run and hop_result events, rerun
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
SCHEMA = SCRIPT_DIR.parent / "contracts" / "trace.v0.1.schema.json"
SECRET = "SECRET-TEXT-9c1e"
TASK = "2026-12-09-example-task"
S1 = "11111111-1111-4111-8111-111111111111"
S2 = "22222222-2222-4222-8222-222222222222"
S9 = "99999999-9999-4999-8999-999999999999"
STAMP = "2026-12-09 10:00:00"
TRACE_LABEL = "Trace fields (JSON):"
SECTIONS = ("Files staged", "Test plan", "Self-critique")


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


def write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def record_text(entries, prompt="Do the thing."):
    """A hop record in the coordinator's format. entries: [(trace dict or None, gaps list)]."""
    parts = ["# Brief record: hop 1, developer worker (run 20261209-100000)\n"]
    for n, (trace, gaps) in enumerate(entries, start=1):
        parts.append(f"\n## {n}. routing prompt — {STAMP}\n\n````text\n{prompt}\n````\n")
        body = ["", "Returned:", "", "- status: complete", "- deliverable_path: report.md",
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

def test_coordinator_close_writes_three_valid_events(close, env):
    code, out, err = close()
    assert code == 0 and "wrote brief, hop_run and hop_result (0 replaced)" in out
    events = env.events()
    assert [e["event"] for e in events] == ["brief", "hop_run", "hop_result"]
    assert_valid(events)
    for event in events:
        assert event["event_id"] == str(uuid.uuid5(uuid.NAMESPACE_URL, f"trace-event:{TASK}:1:{event['event']}"))
        assert (event["task_id"], event["hop"], event["mode"]) == (TASK, 1, "coordinator")
        assert (event["harness_commit"], event["harness_dirty"]) == ("abc123", False)
    brief, hop_run, hop_result = events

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
    }
    assert SECRET not in env.target.read_text(encoding="utf-8") + out + err


def test_rerun_replaces_events_in_place_and_keeps_other_lines(close, env):
    other = {"event_id": "kept", "event": "gate"}
    write_jsonl(env.target, [other])
    assert close()[0] == 0
    env.deliverable.write_text("# Report\n## Files staged\n## Test plan\n## Self-critique\n", encoding="utf-8")
    code, out, _ = close()
    assert code == 0 and "(3 replaced)" in out
    events = env.events()
    assert len(events) == 4 and events[0] == other
    assert [e["event"] for e in events[1:]] == ["brief", "hop_run", "hop_result"]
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


@pytest.mark.parametrize("counts, compacted", [((0, 2), True), ((0, 0), False), ((0, None), None), ((1, None), True)])
def test_compacted_from_precompact_counts(close, env, counts, compacted):
    env.record.write_text(record_text([(trace(num_turns=None, precompact_count=c), []) for c in counts]),
                          encoding="utf-8")
    code, _, err = close()
    assert code == 0
    assert env.by_event()["hop_run"]["data"]["compacted"] is compacted
    if compacted is None:
        assert "compacted is null" in err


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
    assert parsed["results"] == [{"trace": trace(), "gaps": ["g"]}]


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
    assert run["data"]["compacted"] is None and "manual hops have no PreCompact count" in err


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
    path.write_text('{"event_id": "e1", "note": "a\u2028b"}\n{"event_id": "e2"}\n', encoding="utf-8")
    assert hc.upsert(path, [{"event_id": "e2", "note": "new"}]) == 1
    lines = path.read_text(encoding="utf-8").split("\n")
    assert [json.loads(line) for line in lines if line] == [
        {"event_id": "e1", "note": "a\u2028b"}, {"event_id": "e2", "note": "new"}]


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
