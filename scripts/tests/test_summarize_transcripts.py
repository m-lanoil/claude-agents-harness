import json
import runpy
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "summarize_transcripts.py"
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "contracts" / "trace.v0.1.schema.json"
NEW_SCHEMA_PATH = SCHEMA_PATH.with_name("trace.v0.2.schema.json")
ARGV0 = "summarize_transcripts.py"
SECRET = "SECRET-TEXT-7f3a"
S1 = "11111111-1111-4111-8111-111111111111"
S2 = "22222222-2222-4222-8222-222222222222"
S3 = "33333333-3333-4333-8333-333333333333"


@pytest.fixture
def summarise(monkeypatch, capsys, tmp_path):
    """Run main() for the given session ids; return (exit code, event or None, stderr)."""
    namespace = runpy.run_path(str(SCRIPT), run_name="summarize_under_test")

    def run(*session_ids, extra=()):
        argv = [ARGV0, "--transcripts-dir", str(tmp_path)]
        for session_id in session_ids:
            argv += ["--session-id", session_id]
        argv += ["--task-id", "example-task", "--hop", "1", "--mode", "coordinator",
                 "--harness-commit", "abc123", "--harness-dirty", "false", *extra]
        monkeypatch.setattr(sys, "argv", argv)
        with pytest.raises(SystemExit) as info:
            namespace["main"]()
        captured = capsys.readouterr()
        event = json.loads(captured.out) if info.value.code == 0 else None
        return info.value.code, event, captured.err

    return run


# Cut-down transcript lines with placeholder content; field names follow the transcript format.

def usage(inp=2, out=10, read=100, write=20):
    return {"input_tokens": inp, "output_tokens": out, "cache_read_input_tokens": read,
            "cache_creation_input_tokens": write, "service_tier": "standard"}


def assistant(message_id, blocks=None, use=None, sidechain=False, stop="tool_use",
              model="example-model", version="9.9.9", effort="medium",
              ts="2026-12-01T10:00:00.000Z"):
    return {
        "type": "assistant", "uuid": f"u-{message_id}-{len(blocks or [])}", "isSidechain": sidechain,
        "timestamp": ts, "version": version, "effort": effort, "cwd": "/home/someone/repo",
        "message": {"id": message_id, "model": model, "role": "assistant", "stop_reason": stop,
                    "usage": use or usage(),
                    "content": blocks if blocks is not None else [{"type": "text", "text": SECRET}]},
    }


def tool_use(tool_id, name="Bash", url=None):
    tool_input = {"command": SECRET}
    if url is not None:
        tool_input["url"] = url
    return {"type": "tool_use", "id": tool_id, "name": name, "input": tool_input}


def user(decision="accept", violations=0, sidechain=False, ts="2026-12-01T10:00:01.000Z"):
    return {
        "type": "user", "isSidechain": sidechain, "timestamp": ts, "version": "9.9.9",
        "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": SECRET}]},
        "toolUseResult": {"stdout": SECRET},
        "permissionDecision": {"decision": decision, "source": "config"},
        "sandboxViolations": [{"detail": SECRET}] * violations,
    }


def model_usage(inp=1, out=2, read=30, write=4):
    return {"inputTokens": inp, "outputTokens": out, "cacheReadInputTokens": read,
            "cacheCreationInputTokens": write, "thinkingTokens": 0, "costUSD": 0.1}


def cost_state(cost=0.25, duration_ms=60000, models=None):
    return {"type": "cost-state", "totalCostUSD": cost, "totalDuration": duration_ms,
            "modelUsage": models if models is not None else {"example-model": model_usage()}}


def write(tmp_path, session_id, lines, raw_tail=()):
    rows = [json.dumps(line) for line in lines] + list(raw_tail)
    (tmp_path / f"{session_id}.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")


def basic_session(tmp_path, session_id=S1):
    write(tmp_path, session_id, [
        {"type": "session-owner", "accountUuid": SECRET, "organizationUuid": SECRET},
        assistant("msg_a", [{"type": "thinking", "thinking": SECRET}]),
        assistant("msg_a", [tool_use("toolu_1", "mcp__docs__fetch_url", url="https://example.org/a")]),
        user(),
        assistant("msg_b", [tool_use("toolu_2")], use=usage(inp=1, out=5, read=300, write=0), stop="end_turn",
                  ts="2026-12-01T10:05:00.000Z"),
        cost_state(),
    ])


# header

def test_header_fields(summarise, tmp_path):
    basic_session(tmp_path)
    code, event, _ = summarise(S1)
    assert code == 0
    assert event["schema_version"] == "0.1"
    assert event["event"] == "hop_run"
    assert event["task_id"] == "example-task"
    assert event["hop"] == 1
    assert event["mode"] == "coordinator"
    assert event["harness_commit"] == "abc123"
    assert event["harness_dirty"] is False
    assert event["source"] == "transcript"
    assert event["fidelity"] == "recorded"
    assert event["ts"] == "2026-12-01T10:05:00.000Z"


def test_ts_option_overrides_transcript_time(summarise, tmp_path):
    basic_session(tmp_path)
    _, event, _ = summarise(S1, extra=["--ts", "2026-12-02T08:00:00Z"])
    assert event["ts"] == "2026-12-02T08:00:00Z"


def test_event_id_is_stable_across_runs(summarise, tmp_path):
    basic_session(tmp_path)
    _, first, _ = summarise(S1)
    _, second, _ = summarise(S1)
    assert first["event_id"] == second["event_id"]
    assert len(first["event_id"]) == 36


# counting rules

def test_turns_count_user_lines_and_assistant_messages_count_ids(summarise, tmp_path):
    write(tmp_path, S1, [
        {"type": "user", "isSidechain": False, "message": {"role": "user", "content": SECRET}},
        assistant("msg_a", [{"type": "thinking", "thinking": SECRET}]),
        assistant("msg_a", [tool_use("toolu_1")]),
        user(),
        assistant("msg_b", [tool_use("toolu_2")]),
        user(),
        assistant("msg_c", stop="end_turn"),
        cost_state(),
    ])
    _, event, _ = summarise(S1)
    data = event["data"]
    assert data["turns"] == 3
    assert data["assistant_messages"] == 3
    assert data["subagent_turns"] == 0


def test_sidechain_user_lines_count_separately(summarise, tmp_path):
    write(tmp_path, S1, [
        assistant("msg_a"),
        user(),
        assistant("msg_side", sidechain=True, stop="end_turn", use=usage(inp=1, read=900000)),
        assistant("msg_side", [tool_use("toolu_s")], sidechain=True, stop="end_turn"),
        user(sidechain=True),
        user(sidechain=True),
        cost_state(),
    ])
    _, event, _ = summarise(S1, extra=["--context-window", "1000"])
    data = event["data"]
    assert data["turns"] == 1
    assert data["subagent_turns"] == 2
    assert data["assistant_messages"] == 1
    assert data["stop_reasons"] == {"tool_use": 1}
    assert data["peak_context_pct"] == 12.2


def test_tool_calls_mcp_calls_and_urls(summarise, tmp_path):
    write(tmp_path, S1, [
        assistant("msg_a", [tool_use("toolu_1", "mcp__docs__fetch_url", url="https://example.org/a")]),
        assistant("msg_a", [tool_use("toolu_1", "mcp__docs__fetch_url", url="https://example.org/a")]),
        assistant("msg_b", [tool_use("toolu_2", "WebFetch", url="https://example.org/a")]),
        assistant("msg_c", [tool_use("toolu_3", "mcp__docs__fetch_url", url="https://example.org/b"),
                            tool_use("toolu_4", "Read")]),
        cost_state(),
    ])
    _, event, _ = summarise(S1)
    data = event["data"]
    assert data["tool_calls"] == 4
    assert data["mcp_calls"] == 2
    assert data["distinct_urls_fetched"] == 2


def test_permission_denials_and_sandbox_violations(summarise, tmp_path):
    write(tmp_path, S1, [
        assistant("msg_a"),
        user("accept", violations=2),
        user("reject"),
        user("ask"),
        user("accept"),
        cost_state(),
    ])
    _, event, _ = summarise(S1)
    assert event["data"]["permission_denials"] == 2
    assert event["data"]["sandbox_violations"] == 2


def test_tokens_per_model_from_cost_state_not_assistant_lines(summarise, tmp_path):
    basic_session(tmp_path)
    _, event, _ = summarise(S1)
    assert event["data"]["tokens"] == {
        "example-model": {"input": 1, "output": 2, "cache_read": 30, "cache_creation": 4},
    }


def test_cost_duration_and_tokens_summed_across_files(summarise, tmp_path):
    basic_session(tmp_path, S1)
    write(tmp_path, S2, [
        assistant("msg_z"),
        cost_state(models={"example-model": model_usage(), "background-model": model_usage(inp=5, out=1, read=0, write=0)}),
    ])
    _, event, _ = summarise(S1, S2)
    data = event["data"]
    assert data["cost_usd"] == 0.5
    assert data["duration_s"] == 120.0
    assert data["tokens"] == {
        "background-model": {"input": 5, "output": 1, "cache_read": 0, "cache_creation": 0},
        "example-model": {"input": 2, "output": 4, "cache_read": 60, "cache_creation": 8},
    }


def test_resumed_session_takes_the_last_cost_state_line_only(summarise, tmp_path):
    """A resume appends a second segment to the same file; cost-state lines are cumulative and come in pairs."""
    first = cost_state(cost=0.125, duration_ms=9000, models={"example-model": model_usage(2, 14, 100, 50)})
    second = cost_state(cost=0.25, duration_ms=30000, models={"example-model": model_usage(6, 24, 250, 80)})
    write(tmp_path, S1, [
        {"type": "user", "isSidechain": False, "message": {"role": "user", "content": SECRET}},
        assistant("msg_a", stop="end_turn", use=usage(inp=2, out=14, read=100, write=50)),
        first,
        dict(first, totalDuration=9006),
        {"type": "user", "isSidechain": False, "message": {"role": "user", "content": SECRET}},
        assistant("msg_b", stop="end_turn", use=usage(inp=4, out=10, read=150, write=30),
                  ts="2026-12-01T11:00:00.000Z"),
        second,
        dict(second, totalDuration=30005),
    ])
    _, event, _ = summarise(S1)
    data = event["data"]
    assert data["session_ids"] == [S1]
    assert data["cost_usd"] == 0.25
    assert data["duration_s"] == 30.005
    assert data["tokens"] == {
        "example-model": {"input": 6, "output": 24, "cache_read": 250, "cache_creation": 80},
    }
    assert data["turns"] == 2
    assert data["assistant_messages"] == 2
    assert data["stop_reasons"] == {"end_turn": 2}


def test_cost_and_tokens_null_when_a_file_has_no_cost_state(summarise, tmp_path):
    basic_session(tmp_path, S1)
    write(tmp_path, S2, [assistant("msg_z")])
    _, event, err = summarise(S1, S2)
    assert event["data"]["cost_usd"] is None
    assert event["data"]["duration_s"] is None
    assert event["data"]["tokens"] is None
    assert "no cost-state line" in err


def test_tokens_null_when_cost_state_has_no_model_usage(summarise, tmp_path):
    write(tmp_path, S1, [assistant("msg_a"), {"type": "cost-state", "totalCostUSD": 0.25, "totalDuration": 1000}])
    _, event, err = summarise(S1)
    assert event["data"]["tokens"] is None
    assert event["data"]["cost_usd"] == 0.25
    assert "no modelUsage" in err


def test_peak_context_pct_needs_context_window(summarise, tmp_path):
    basic_session(tmp_path)
    _, without, err = summarise(S1)
    assert without["data"]["peak_context_pct"] is None
    assert "--context-window" in err
    _, with_window, _ = summarise(S1, extra=["--context-window", "1000"])
    assert with_window["data"]["peak_context_pct"] == 30.1


def test_stop_reasons_versions_models_effort(summarise, tmp_path):
    write(tmp_path, S1, [
        assistant("msg_a", version="9.9.9", effort="medium"),
        assistant("msg_b", version="9.9.10", model="other-model", effort="high", stop="end_turn"),
        cost_state(),
    ])
    _, event, _ = summarise(S1)
    data = event["data"]
    assert data["stop_reasons"] == {"end_turn": 1, "tool_use": 1}
    assert data["cc_versions"] == ["9.9.10", "9.9.9"]
    assert data["models"] == ["example-model", "other-model"]
    assert data["effort"] == "high,medium"


def test_values_that_are_not_identifiers_are_masked(summarise, tmp_path):
    odd = "/home/someone/model dir"
    write(tmp_path, S1, [assistant("msg_a", model=odd), cost_state(models={odd: model_usage()})])
    _, event, _ = summarise(S1)
    assert event["data"]["models"] == ["<unrecognised>"]
    assert list(event["data"]["tokens"]) == ["<unrecognised>"]


def test_compacted_is_always_null_and_said_so(summarise, tmp_path):
    basic_session(tmp_path)
    _, event, err = summarise(S1)
    assert event["data"]["compacted"] is None
    assert "compacted is null" in err


def test_output_holds_no_text_inputs_results_or_identity(summarise, tmp_path):
    basic_session(tmp_path)
    code, event, err = summarise(S1)
    assert code == 0
    dumped = json.dumps(event)
    assert SECRET not in dumped
    assert "someone" not in dumped
    assert SECRET not in err


def test_malformed_lines_are_skipped_with_a_note(summarise, tmp_path):
    write(tmp_path, S1, [assistant("msg_a"), cost_state()], raw_tail=["{broken " + SECRET, "[1, 2]"])
    code, event, err = summarise(S1)
    assert code == 0
    assert event["data"]["assistant_messages"] == 1
    assert "2 line(s) not a JSON object" in err
    assert SECRET not in err


# missing sessions

def test_missing_session_is_reconstructed_not_an_error(summarise, tmp_path):
    basic_session(tmp_path)
    code, event, err = summarise(S1, S3)
    assert code == 0
    assert event["fidelity"] == "reconstructed"
    assert event["data"]["session_ids"] == [S1, S3]
    assert event["data"]["missing_session_ids"] == [S3]
    assert event["data"]["turns"] == 1
    assert event["data"]["assistant_messages"] == 2
    assert S3 in err


def test_all_sessions_missing_gives_null_counts(summarise, tmp_path):
    code, event, _ = summarise(S3, extra=["--ts", "2026-12-01T12:00:00Z"])
    assert code == 0
    data = event["data"]
    assert event["fidelity"] == "reconstructed"
    assert data["missing_session_ids"] == [S3]
    assert data["turns"] is None
    assert data["assistant_messages"] is None
    assert data["tokens"] is None
    assert data["stop_reasons"] == {}


def test_all_sessions_missing_without_ts_exits_2(summarise, tmp_path):
    code, _, _ = summarise(S3)
    assert code == 2


def test_repeated_session_id_counted_once(summarise, tmp_path):
    basic_session(tmp_path)
    _, event, _ = summarise(S1, S1)
    assert event["data"]["session_ids"] == [S1]
    assert event["data"]["turns"] == 1
    assert event["data"]["assistant_messages"] == 2
    assert event["data"]["tokens"]["example-model"]["input"] == 1


# bad invocation

@pytest.mark.parametrize("session_id,extra", [
    ("../escape", []),
    (S1, ["--ts", "2026-12-01T10:00:00+02:00"]),
    (S1, ["--context-window", "0"]),
])
def test_bad_invocation_exits_2(summarise, tmp_path, session_id, extra):
    basic_session(tmp_path)
    code, _, _ = summarise(session_id, extra=extra)
    assert code == 2


# contract

def test_events_validate_against_the_contract(summarise, tmp_path):
    validators = pytest.importorskip("jsonschema.validators")
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = validators.Draft202012Validator(schema)
    basic_session(tmp_path)
    events = [
        summarise(S1, extra=["--context-window", "1000"])[1],
        summarise(S1, S3)[1],
        summarise(S3, extra=["--ts", "2026-12-01T12:00:00Z"])[1],
    ]
    for event in events:
        assert [error.message for error in validator.iter_errors(event)] == []


def test_read_jsonl_keeps_a_raw_line_separator_inside_a_json_string(tmp_path):
    namespace = runpy.run_path(str(SCRIPT), run_name="summarize_under_test")
    path = tmp_path / "s.jsonl"
    path.write_text('{"type": "user", "note": "a\u2028b"}\n{"type": "assistant"}\n', encoding="utf-8")
    assert namespace["read_jsonl"](path) == ([{"type": "user", "note": "a\u2028b"}, {"type": "assistant"}], 0)


# compactions

@pytest.fixture
def reader():
    return runpy.run_path(str(SCRIPT), run_name="summarize_under_test")


def marker(ts="2026-12-01T10:10:00.250Z", sidechain=False, **details):
    """The line Claude Code writes when it compacts the context."""
    details = {"trigger": "auto", "preTokens": 202730, "postTokens": 13752, "durationMs": 40496, **details}
    return {"type": "system", "subtype": "compact_boundary", "isMeta": False, "isSidechain": sidechain,
            "timestamp": ts, "content": SECRET, "compactMetadata": details}


def summary():
    """The user line that follows a marker."""
    return {"type": "user", "isSidechain": False, "isCompactSummary": True, "timestamp": "2026-12-01T10:10:00.240Z",
            "message": {"role": "user", "content": SECRET}}


def synthetic(message_id):
    return assistant(message_id, model="<synthetic>", use=usage(0, 0, 0, 0), stop="stop_sequence")


def test_compactions_name_the_last_reply_and_its_model(reader):
    rows = [
        assistant("msg_a", [{"type": "thinking", "thinking": SECRET}]),
        assistant("msg_a", [tool_use("toolu_1")]),
        user(),
        assistant("msg_b", model="other-model", stop="end_turn"),
        assistant("msg_side", sidechain=True),
        synthetic("msg_x"),
        marker(),
        {"type": "data-flow-records"},
        summary(),
        assistant("msg_c"),
        marker(ts="2026-12-01T10:20:00Z", trigger="manual", preTokens=900, postTokens=0),
    ]
    found = reader["compactions"](rows)
    assert found == [
        {"after_reply": 2, "ts": "2026-12-01T10:10:00.250Z", "trigger": "auto", "tokens_before": 202730,
         "tokens_after": 13752, "model": "other-model"},
        {"after_reply": 3, "ts": "2026-12-01T10:20:00Z", "trigger": "manual", "tokens_before": 900,
         "tokens_after": 0, "model": "example-model"},
    ]
    assert SECRET not in json.dumps(found)


def test_no_compaction_gives_an_empty_list(reader):
    assert reader["compactions"]([assistant("msg_a"), summary(), marker(sidechain=True)]) == []


def test_compaction_before_any_reply_has_no_reply_and_no_model(reader):
    (found,) = reader["compactions"]([user(), synthetic("msg_x"), marker(), assistant("msg_a")])
    assert found["after_reply"] is None and found["model"] is None
    assert found["tokens_before"] == 202730


@pytest.mark.parametrize("change, field", [
    ({"trigger": None}, "trigger"),
    ({"preTokens": "202730"}, "tokens_before"),
    ({"preTokens": -1}, "tokens_before"),
    ({"postTokens": True}, "tokens_after"),
    ({"ts": "yesterday"}, "ts"),
    ({"ts": None}, "ts"),
])
def test_malformed_marker_values_are_null(reader, change, field):
    whole = reader["compactions"]([assistant("msg_a"), marker()])[0]
    (found,) = reader["compactions"]([assistant("msg_a"), marker(**change)])
    assert found == {**whole, field: None}


def test_marker_without_metadata_and_with_an_odd_trigger(reader):
    bare = {key: value for key, value in marker().items() if key != "compactMetadata"}
    first, second = reader["compactions"]([bare, marker(trigger=f"/home/someone {SECRET}")])
    assert (first["trigger"], first["tokens_before"], first["tokens_after"]) == (None, None, None)
    assert second["trigger"] == "<unrecognised>"


def test_main_replies_are_numbered_and_sized(reader):
    no_usage = assistant("msg_c")
    del no_usage["message"]["usage"]
    no_id = assistant("msg_d", use=usage(inp=5, read=0, write=0))
    del no_id["message"]["id"]
    rows = [assistant("msg_a"), assistant("msg_a", [tool_use("toolu_1")]), synthetic("msg_x"),
            assistant("msg_side", sidechain=True), assistant("msg_b", model="/home/x y"), no_usage, no_id, no_id]
    replies = reader["main_replies"](rows)
    assert [{key: reply[key] for key in ("n", "model", "context_tokens")} for reply in replies] == [
        {"n": 1, "model": "example-model", "context_tokens": 122},
        {"n": 2, "model": "<unrecognised>", "context_tokens": 122},
        {"n": 3, "model": "example-model", "context_tokens": None},
        {"n": 4, "model": "example-model", "context_tokens": 5},
        {"n": 5, "model": "example-model", "context_tokens": 5},
    ]


def test_main_replies_carry_the_place_time_and_output_of_their_first_line(reader):
    later = assistant("msg_a", [tool_use("toolu_1")], ts="2026-12-01T10:00:09.000Z")
    odd = assistant("msg_b", use=usage(out=-1), ts="yesterday")
    no_id = assistant("msg_c")
    del no_id["message"]["id"], no_id["message"]["usage"]
    replies = reader["main_replies"]([user(), assistant("msg_a"), later, odd, no_id])
    assert [(r["index"], r["message_id"], r["ts"], r["output_tokens"]) for r in replies] == [
        (1, "msg_a", "2026-12-01T10:00:00.000Z", 10),
        (3, "msg_b", None, None),
        (4, None, "2026-12-01T10:00:00.000Z", None),
    ]


def test_a_compaction_leaves_the_event_at_v0_1(summarise, tmp_path):
    write(tmp_path, S1, [assistant("msg_a"), marker(), summary(), assistant("msg_b"), cost_state()])
    _, event, err = summarise(S1)
    assert event["schema_version"] == "0.1"
    assert event["data"]["compacted"] is None and "compacted is null" in err
    assert event["data"]["turns"] == 1 and event["data"]["assistant_messages"] == 2


def test_compactions_fit_contract_v0_2(reader):
    validators = pytest.importorskip("jsonschema.validators")
    schema = json.loads(NEW_SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = validators.Draft202012Validator({"$defs": schema["$defs"], "$ref": "#/$defs/compaction"})
    rows = [marker(ts=None, trigger=None, preTokens=None, postTokens=None), assistant("msg_a"), marker()]
    found = reader["compactions"](rows)
    assert len(found) == 2
    for compaction in found:
        del compaction["model"]
        assert [error.message for error in validator.iter_errors(compaction)] == []
