"""Tests for scripts/summarize_transcripts.py: the counting rules, the model replies and the
compactions. The functions are called directly on made-up transcripts."""
import json
import runpy
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "summarize_transcripts.py"
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "contracts" / "trace.v0.3.schema.json"
SECRET = "SECRET-TEXT-7f3a"
S1 = "11111111-1111-4111-8111-111111111111"
S2 = "22222222-2222-4222-8222-222222222222"


@pytest.fixture
def reader():
    return runpy.run_path(str(SCRIPT), run_name="summarize_under_test")


@pytest.fixture
def summarise(reader, tmp_path):
    """Add up the transcripts of the given sessions; return (hop_run data, the notes as one text).
    subagents: the rows of subagent transcripts."""

    def run(*session_ids, window=None, subagents=()):
        tally = reader["Tally"]()
        for session_id in session_ids:
            rows, _ = reader["read_jsonl"](tmp_path / f"{session_id}.jsonl")
            tally.add_file(rows)
        for rows in subagents:
            tally.add_subagent_file(rows)
        data, notes = reader["summarise"](tally, list(session_ids), [], window)
        return data, "\n".join(notes)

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
    data, _ = summarise(S1)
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
    data, _ = summarise(S1, window=1000)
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
    data, _ = summarise(S1)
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
    data, _ = summarise(S1)
    assert data["permission_denials"] == 2
    assert data["sandbox_violations"] == 2


def test_tokens_per_model_from_cost_state_not_assistant_lines(summarise, tmp_path):
    basic_session(tmp_path)
    data, _ = summarise(S1)
    assert data["tokens"] == {
        "example-model": {"input": 1, "output": 2, "cache_read": 30, "cache_creation": 4},
    }


def test_cost_duration_and_tokens_summed_across_files(summarise, tmp_path):
    basic_session(tmp_path, S1)
    write(tmp_path, S2, [
        assistant("msg_z"),
        cost_state(models={"example-model": model_usage(), "background-model": model_usage(inp=5, out=1, read=0, write=0)}),
    ])
    data, _ = summarise(S1, S2)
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
    data, _ = summarise(S1)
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
    data, notes = summarise(S1, S2)
    assert data["cost_usd"] is None
    assert data["duration_s"] is None
    assert data["tokens"] is None
    assert "no cost-state line after the last model reply" in notes


def test_tokens_null_when_cost_state_has_no_model_usage(summarise, tmp_path):
    write(tmp_path, S1, [assistant("msg_a"), {"type": "cost-state", "totalCostUSD": 0.25, "totalDuration": 1000}])
    data, notes = summarise(S1)
    assert data["tokens"] is None
    assert data["cost_usd"] == 0.25
    assert "no modelUsage" in notes


def test_peak_context_pct_needs_context_window(summarise, tmp_path):
    basic_session(tmp_path)
    without, notes = summarise(S1)
    assert without["peak_context_pct"] is None and "--context-window" in notes
    assert summarise(S1, window=1000)[0]["peak_context_pct"] == 30.1
    too_small, notes = summarise(S1, window=100)
    assert too_small["peak_context_pct"] is None and "exceeds" in notes


def test_stop_reasons_versions_models_effort(summarise, tmp_path):
    write(tmp_path, S1, [
        assistant("msg_a", version="9.9.9", effort="medium"),
        assistant("msg_b", version="9.9.10", model="other-model", effort="high", stop="end_turn"),
        cost_state(),
    ])
    data, _ = summarise(S1)
    assert data["stop_reasons"] == {"end_turn": 1, "tool_use": 1}
    assert data["cc_versions"] == ["9.9.10", "9.9.9"]
    assert data["models"] == ["example-model", "other-model"]
    assert data["effort"] == "high,medium"


def test_values_that_are_not_identifiers_are_masked(summarise, tmp_path):
    odd = "/home/someone/model dir"
    write(tmp_path, S1, [assistant("msg_a", model=odd), cost_state(models={odd: model_usage()})])
    data, _ = summarise(S1)
    assert data["models"] == ["<unrecognised>"]
    assert list(data["tokens"]) == ["<unrecognised>"]


def test_output_holds_no_text_inputs_results_or_identity(summarise, tmp_path):
    basic_session(tmp_path)
    data, notes = summarise(S1)
    dumped = json.dumps(data) + notes
    assert SECRET not in dumped and "someone" not in dumped


def test_malformed_lines_are_skipped_and_counted(reader, summarise, tmp_path):
    write(tmp_path, S1, [assistant("msg_a"), cost_state()], raw_tail=["{broken " + SECRET, "[1, 2]"])
    rows, bad = reader["read_jsonl"](tmp_path / f"{S1}.jsonl")
    assert (len(rows), bad) == (2, 2)
    assert summarise(S1)[0]["assistant_messages"] == 1


def test_the_latest_time_is_that_of_the_own_transcript(reader, tmp_path):
    basic_session(tmp_path)
    tally = reader["Tally"]()
    tally.add_file(reader["read_jsonl"](tmp_path / f"{S1}.jsonl")[0])
    tally.add_subagent_file([assistant("msg_s", ts="2026-12-01T12:00:00.000Z")])
    assert tally.latest_ts == "2026-12-01T10:05:00.000Z"


# subagent files and open sessions

def test_a_subagent_file_adds_tool_calls_turns_and_models_only(summarise, tmp_path):
    basic_session(tmp_path)
    side = [
        user(sidechain=True, violations=3, decision="reject"),
        assistant("msg_s", [tool_use("toolu_s1", "mcp__docs__fetch_url", url="https://example.org/b")],
                  use=usage(read=900), sidechain=True, model="side-model", effort="high", version="1.0.0"),
        user(sidechain=True),
        assistant("msg_t", [tool_use("toolu_1")], use=usage(read=900), model="side-model"),
        cost_state(cost=9),
    ]
    alone, _ = summarise(S1, window=1000)
    data, _ = summarise(S1, window=1000, subagents=[side])
    assert (alone["tool_calls"], alone["mcp_calls"], alone["distinct_urls_fetched"]) == (2, 1, 1)
    assert alone["subagent_turns"] == 0
    assert data == {**alone, "tool_calls": 3, "mcp_calls": 2, "distinct_urls_fetched": 2, "subagent_turns": 2,
                    "models": ["example-model", "side-model"]}


def test_a_compaction_summary_is_no_turn(summarise, tmp_path):
    write(tmp_path, S1, [user(), assistant("msg_a"), marker(), summary(), user(), assistant("msg_b"), cost_state()])
    data, _ = summarise(S1, subagents=[[{**summary(), "isSidechain": True}, user(sidechain=True)]])
    assert (data["turns"], data["subagent_turns"], data["assistant_messages"]) == (2, 1, 2)


def test_a_cost_line_before_the_last_reply_does_not_count(summarise, tmp_path):
    write(tmp_path, S1, [assistant("msg_a"), cost_state(), assistant("msg_b")])
    data, notes = summarise(S1)
    assert (data["cost_usd"], data["duration_s"], data["tokens"]) == (None, None, None)
    assert "1 transcript(s) have no cost-state line after the last model reply" in notes


def test_is_open(reader):
    side, own = assistant("msg_s", sidechain=True), assistant("msg_x", model="<synthetic>")
    for rows, expected in [([], True), ([assistant("msg_a")], True), ([assistant("msg_a"), cost_state()], False),
                           ([cost_state(), assistant("msg_a")], True), ([assistant("msg_a"), cost_state(), side, own], False),
                           ([cost_state()], False)]:
        assert reader["is_open"](rows) is expected


# contract

def test_figures_fit_the_contract(reader, summarise, tmp_path):
    validators = pytest.importorskip("jsonschema.validators")
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = validators.Draft202012Validator({"$defs": schema["$defs"], "$ref": "#/$defs/hop_run"})
    basic_session(tmp_path)
    write(tmp_path, S2, [assistant("msg_z")])
    for data in (summarise(S1, window=1000)[0], summarise(S1, S2)[0], reader["empty_data"]([S1], [S1])):
        assert [error.message for error in validator.iter_errors(data)] == []


def test_read_jsonl_keeps_a_raw_line_separator_inside_a_json_string(reader, tmp_path):
    path = tmp_path / "s.jsonl"
    path.write_text('{"type": "user", "note": "a\u2028b"}\n{"type": "assistant"}\n', encoding="utf-8")
    assert reader["read_jsonl"](path) == ([{"type": "user", "note": "a\u2028b"}, {"type": "assistant"}], 0)


# compactions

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


def test_compactions_fit_contract_v0_3(reader):
    validators = pytest.importorskip("jsonschema.validators")
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = validators.Draft202012Validator({"$defs": schema["$defs"], "$ref": "#/$defs/compaction"})
    rows = [marker(ts=None, trigger=None, preTokens=None, postTokens=None), assistant("msg_a"), marker()]
    found = reader["compactions"](rows)
    assert len(found) == 2
    for compaction in found:
        del compaction["model"]
        assert [error.message for error in validator.iter_errors(compaction)] == []
