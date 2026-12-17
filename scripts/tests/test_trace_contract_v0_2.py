import json
from pathlib import Path

import pytest

validators = pytest.importorskip("jsonschema.validators")

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / "contracts"
SCHEMA_PATH = CONTRACTS / "trace.v0.2.schema.json"
OLD_SCHEMA_PATH = CONTRACTS / "trace.v0.1.schema.json"
VALID_DIR = CONTRACTS / "fixtures" / "v0.2" / "valid"
INVALID_DIR = CONTRACTS / "fixtures" / "v0.2" / "invalid"
VALID = sorted(p.name for p in VALID_DIR.glob("*.jsonl"))
INVALID = sorted(p.name for p in INVALID_DIR.glob("*.jsonl"))

OLD_EVENTS = ["task_opened", "brief", "hop_run", "hop_result", "gate", "correction", "rule_change",
              "outcome", "archived"]
NEW_EVENTS = ["hop_steps", "orchestrator_run"]
FIX_COUNTS = ["unsupported_claims_fixed", "deliverable_faults_fixed", "process_errors_fixed"]
PLACES = ["fault_at", "needed_info_at"]
# Tools whose steps have changes.
DOC_TOOLS = ("mcp__doc_render__render_document", "mcp__doc_render__recalculate_spreadsheet")
# What each v0.1 event gains and loses; events not listed are unchanged.
ADDED = {"hop_run": ["context"], "hop_result": ["checks"], "correction": FIX_COUNTS + PLACES,
         "outcome": FIX_COUNTS}
REMOVED = {"correction": ["claims_fixed"], "outcome": ["claims_fixed"]}
NEW_OBJECTS = {
    "context": ["sessions"],
    "context_session": ["session_id", "window_tokens", "points", "compactions", "start_tokens",
                        "own_output_tokens", "other_tokens_estimate", "tools"],
    "context_point": ["n", "ts", "context_tokens", "output_tokens"],
    "compaction": ["after_reply", "ts", "trigger", "tokens_before", "tokens_after"],
    "context_tool": ["tool", "mcp_server", "calls", "tokens_estimate"],
    "step_list": ["complete", "incomplete_reasons", "step_count", "not_fully_known_count", "session_ids",
                  "missing_session_ids", "watched_folders", "steps"],
    "step": ["n", "session_id", "tool_use_id", "reply", "sidechain", "ts", "tool", "target", "result",
             "changes", "reads_recorded", "outside_sandbox", "fully_known", "unknown_reasons",
             "context_tokens_estimate"],
    "changes": ["added", "changed", "deleted", "generated", "uncredited"],
    "changed_file": ["path", "sha256"],
    "folder_counts": ["path", "added", "changed", "deleted"],
    "check": ["rule", "result", "reason", "steps", "items"],
    "check_item": ["item", "result", "detail", "steps"],
    "place_or_null": ["session_id", "reply", "step"],
}
# The keyword each invalid fixture must fail on, and nothing else.
EXPECTED_FAILURE = {
    "bad_acceptance.jsonl": "enum",
    "bad_fidelity.jsonl": "enum",
    "bad_gate_decision.jsonl": "enum",
    "bad_mode.jsonl": "enum",
    "bad_source.jsonl": "enum",
    "changed_file_bad_sha256.jsonl": "pattern",
    "changed_file_carries_contents.jsonl": "additionalProperties",
    "changes_missing_list.jsonl": "required",
    "check_bad_result.jsonl": "enum",
    "check_item_bad_result.jsonl": "enum",
    "check_item_carries_output.jsonl": "additionalProperties",
    "check_pass_with_failed_item.jsonl": "not",
    "check_pass_with_unknown_item.jsonl": "not",
    "check_step_number_zero.jsonl": "minimum",
    "compaction_after_reply_zero.jsonl": "minimum",
    "compaction_bad_ts.jsonl": "pattern",
    "compaction_carries_summary.jsonl": "additionalProperties",
    "compaction_missing_field.jsonl": "required",
    "compaction_negative_tokens.jsonl": "minimum",
    "context_carries_text.jsonl": "additionalProperties",
    "context_point_missing_tokens.jsonl": "required",
    "context_session_missing_compactions.jsonl": "required",
    "context_tool_negative_calls.jsonl": "minimum",
    "context_window_zero.jsonl": "minimum",
    "correction_fix_count_negative.jsonl": "minimum",
    "correction_missing_fault_at.jsonl": "required",
    "correction_missing_fix_count.jsonl": "required",
    "correction_missing_needed_info_at.jsonl": "required",
    "extra_data_field.jsonl": "additionalProperties",
    "extra_header_field.jsonl": "additionalProperties",
    "fault_at_missing_session.jsonl": "required",
    "fault_at_step_zero.jsonl": "minimum",
    "folder_count_negative.jsonl": "minimum",
    "grounding_missing_key.jsonl": "required",
    "harness_dirty_not_boolean.jsonl": "type",
    "hop_not_integer.jsonl": "type",
    "hop_result_missing_checks.jsonl": "required",
    "hop_run_missing_context.jsonl": "required",
    "hop_steps_without_hop.jsonl": "type",
    "list_complete_with_missing_session.jsonl": "maxItems",
    "list_complete_with_reason.jsonl": "maxItems",
    "list_complete_with_unknown_count.jsonl": "maximum",
    "list_complete_with_unknown_step.jsonl": "const",
    "list_incomplete_without_reason.jsonl": "minItems",
    "missing_data_field.jsonl": "required",
    "missing_schema_version.jsonl": "required",
    "needed_info_at_carries_text.jsonl": "additionalProperties",
    "negative_count.jsonl": "minimum",
    "orchestrator_run_extra_field.jsonl": "additionalProperties",
    "orchestrator_run_incomplete_without_reason.jsonl": "minItems",
    "orchestrator_run_with_hop.jsonl": "type",
    "outcome_bad_date.jsonl": "pattern",
    "outcome_estimate_free_text.jsonl": "pattern",
    "outcome_fix_count_band.jsonl": "type",
    "outcome_old_claims_fixed.jsonl": "additionalProperties",
    "peak_context_pct_over_100.jsonl": "maximum",
    "ref_bad_sha256.jsonl": "pattern",
    "ref_carries_contents.jsonl": "additionalProperties",
    "shell_step_known_without_changes.jsonl": "const",
    "shell_step_reads_recorded.jsonl": "const",
    "shell_step_with_target.jsonl": "type",
    "step_bad_result.jsonl": "enum",
    "step_bad_ts.jsonl": "pattern",
    "step_carries_command.jsonl": "additionalProperties",
    "step_known_with_reason.jsonl": "maxItems",
    "step_missing_field.jsonl": "required",
    "step_missing_reply.jsonl": "required",
    "step_number_zero.jsonl": "minimum",
    "step_reply_zero.jsonl": "minimum",
    "step_unknown_without_reason.jsonl": "minItems",
    "stop_reason_count_not_integer.jsonl": "type",
    "subagent_step_with_reply.jsonl": "type",
    "tokens_extra_field.jsonl": "additionalProperties",
    "ts_not_utc.jsonl": "pattern",
    "unknown_event.jsonl": "enum",
    "wrong_schema_version.jsonl": "const",
}


@pytest.fixture(scope="module")
def schema():
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def old_schema():
    return json.loads(OLD_SCHEMA_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def validator(schema):
    return validators.Draft202012Validator(schema)


def read_events(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").split("\n") if line.strip()]


def valid_events(*names):
    return [event for name in VALID for event in read_events(VALID_DIR / name) if event["event"] in names]


def step_lists():
    """Every step list in the valid fixtures."""
    return [event["data"] if event["event"] == "hop_steps" else event["data"]["step_list"]
            for event in valid_events(*NEW_EVENTS)]


def enum_locations(node, path=()):
    """Yield the schema path of every enum keyword, and of every const outside if-clauses."""
    if isinstance(node, dict):
        if "enum" in node:
            yield path
        if "const" in node and "if" not in path:
            yield path
        for key, value in node.items():
            yield from enum_locations(value, path + (key,))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from enum_locations(value, path + (index,))


# the schema itself

def test_schema_is_a_valid_draft_2020_12_schema(schema):
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    validators.Draft202012Validator.check_schema(schema)


def test_header_differs_from_v0_1_only_in_version_and_events(schema, old_schema):
    assert schema["required"] == old_schema["required"]
    assert sorted(schema["properties"]) == sorted(old_schema["properties"])
    assert schema["additionalProperties"] is False
    assert schema["properties"]["schema_version"] == {"const": "0.2"}
    assert schema["properties"]["hop"]["type"] == old_schema["properties"]["hop"]["type"]
    for field in ("event_id", "task_id", "harness_commit", "harness_dirty", "mode", "source", "fidelity", "data"):
        assert schema["properties"][field] == old_schema["properties"][field]


def test_times_keep_the_v0_1_form(schema, old_schema):
    old = old_schema["properties"]["ts"]
    ref = {"$ref": "#/$defs/utc_time"}
    assert schema["properties"]["ts"] == {"type": "string", **ref}
    assert {key: schema["$defs"]["utc_time"][key] for key in ("format", "pattern")} == {
        key: old[key] for key in ("format", "pattern")}
    for name in ("step", "context_point", "compaction"):
        assert schema["$defs"][name]["properties"]["ts"] == {"type": ["string", "null"], **ref}


def test_event_enum_lists_the_v0_1_events_and_the_two_new_ones(schema):
    assert sorted(schema["properties"]["event"]["enum"]) == sorted(OLD_EVENTS + NEW_EVENTS)


def test_only_the_spec_fields_are_closed_lists(schema):
    complete, shell = ("$defs", "step_list", "allOf", 0), ("$defs", "step", "allOf", 2)
    no_record, passed = ("$defs", "step", "allOf", 3), ("$defs", "check", "allOf", 0)
    assert set(enum_locations(schema)) == {
        ("properties", "schema_version"),
        ("properties", "event"),
        ("properties", "mode"),
        ("properties", "source"),
        ("properties", "fidelity"),
        ("$defs", "hop_result", "properties", "acceptance"),
        ("$defs", "gate", "properties", "decision"),
        ("$defs", "step", "properties", "result"),
        ("$defs", "check_result"),
        (*complete, "then", "properties", "steps", "items", "properties", "fully_known"),
        (*shell, "then", "properties", "reads_recorded"),
        (*no_record, "then", "properties", "fully_known"),
        (*passed, "then", "properties", "items", "items", "properties", "result", "not"),
    }


def test_new_enum_values_match_spec(schema):
    defs = schema["$defs"]
    assert set(defs["step"]["properties"]["result"]["enum"]) == {"succeeded", "failed", "refused", "unknown"}
    assert set(defs["check_result"]["enum"]) == {"pass", "fail", "not_applicable", "unknown"}


@pytest.mark.parametrize("event", OLD_EVENTS)
def test_v0_1_event_data_changes_only_as_declared(schema, old_schema, event):
    new, old = schema["$defs"][event], old_schema["$defs"][event]
    kept = {name: value for name, value in old["properties"].items() if name not in REMOVED.get(event, [])}
    assert {name: new["properties"].get(name) for name in kept} == kept
    assert sorted(new["properties"]) == sorted([*kept, *ADDED.get(event, [])])
    assert sorted(new["required"]) == sorted(new["properties"])
    assert new["additionalProperties"] is False


@pytest.mark.parametrize("name", ["text", "text_or_null", "text_list", "count_or_null", "estimate", "ref",
                                  "ref_or_null", "model_tokens"])
def test_shared_v0_1_definitions_are_unchanged(schema, old_schema, name):
    assert schema["$defs"][name] == old_schema["$defs"][name]


@pytest.mark.parametrize("name", sorted(NEW_OBJECTS))
def test_each_new_object_is_closed_and_lists_the_spec_fields(schema, name):
    definition = schema["$defs"][name]
    assert definition["additionalProperties"] is False
    assert sorted(definition["properties"]) == sorted(NEW_OBJECTS[name])
    assert sorted(definition["required"]) == sorted(NEW_OBJECTS[name])


@pytest.mark.parametrize("event", sorted(OLD_EVENTS + NEW_EVENTS))
def test_each_event_selects_its_own_data_definition(schema, event):
    branches = [branch for branch in schema["allOf"] if branch["if"]["properties"]["event"] == {"const": event}]
    assert len(branches) == 1
    name = "step_list" if event == "hop_steps" else event
    assert branches[0]["then"]["properties"]["data"] == {"$ref": f"#/$defs/{name}"}


def test_orchestrator_run_shares_every_definition_with_hop_run(schema):
    hop_run, orchestrator_run = schema["$defs"]["hop_run"], schema["$defs"]["orchestrator_run"]
    refs = {name: value["$ref"] for name, value in orchestrator_run["properties"].items()}
    assert refs.pop("step_list") == "#/$defs/step_list"
    assert refs == {name: f"#/$defs/hop_run/properties/{name}" for name in hop_run["properties"]}
    assert sorted(orchestrator_run["required"]) == sorted(orchestrator_run["properties"])
    assert orchestrator_run["additionalProperties"] is False


@pytest.mark.parametrize("field", FIX_COUNTS)
def test_fix_counts_are_shared_and_take_a_count_or_null(schema, field):
    ref = {"$ref": f"#/$defs/{field}"}
    for event in ("correction", "outcome"):
        assert schema["$defs"][event]["properties"][field] == ref
    count = validators.Draft202012Validator({"$defs": schema["$defs"], **ref})
    assert [value for value in (0, 7, None) if not count.is_valid(value)] == []
    assert [value for value in (-1, 1.5, "0", "1-3", "4+", True) if count.is_valid(value)] == []


# fixtures

def test_valid_fixtures_cover_every_event():
    events = {event["event"] for name in VALID for event in read_events(VALID_DIR / name)}
    assert events == set(OLD_EVENTS + NEW_EVENTS)


def test_valid_fixtures_cover_the_step_variants():
    lists = step_lists()
    assert {data["complete"] for data in lists} == {True, False}
    steps = [step for data in lists for step in data["steps"]]
    assert {step["result"] for step in steps} == {"succeeded", "failed", "refused", "unknown"}
    assert {step["fully_known"] for step in steps} == {True, False}


@pytest.mark.parametrize("name", VALID)
def test_valid_fixture_lines_pass(validator, name):
    events = read_events(VALID_DIR / name)
    assert events
    for number, event in enumerate(events, start=1):
        errors = [error.message for error in validator.iter_errors(event)]
        assert errors == [], f"{name} line {number}: {errors}"


def test_every_invalid_fixture_names_its_expected_failure():
    assert set(INVALID) == set(EXPECTED_FAILURE)


@pytest.mark.parametrize("name", INVALID)
def test_invalid_fixture_fails_for_exactly_its_one_reason(validator, name):
    events = read_events(INVALID_DIR / name)
    assert len(events) == 1, f"{name} should hold one event"
    errors = list(validator.iter_errors(events[0]))
    assert [error.validator for error in errors] == [EXPECTED_FAILURE[name]], [e.message for e in errors]


# Rules a schema cannot express: the valid fixtures must still be right examples of them.

def test_valid_step_lists_agree_with_themselves():
    lists = step_lists()
    assert lists
    for data in lists:
        steps = data["steps"]
        unknown = [step for step in steps if not step["fully_known"]]
        assert [step["n"] for step in steps] == list(range(1, len(steps) + 1))
        assert data["step_count"] == len(steps)
        assert data["not_fully_known_count"] == len(unknown)
        assert data["complete"] == (not unknown and not data["missing_session_ids"])
        assert set(data["missing_session_ids"]) <= set(data["session_ids"])
        read = set(data["session_ids"]) - set(data["missing_session_ids"])
        assert {step["session_id"] for step in steps} <= read
        for step in steps:
            if step["tool"] not in ("Bash", *DOC_TOOLS):
                assert step["changes"] is None
            elif step["changes"] is None:
                assert step["fully_known"] is False


def test_valid_doc_render_steps_show_each_case():
    steps = [step for data in step_lists() for step in data["steps"] if step["tool"] in DOC_TOOLS]
    cases = {(step["fully_known"], None if step["changes"] is None else bool(step["changes"]["added"])) for step in steps}
    assert cases == {(True, True), (True, False), (False, True), (False, None)}


def test_valid_context_figures_add_up():
    runs = [event["data"] for event in valid_events("hop_run", "orchestrator_run")]
    sessions = [session for run in runs if run["context"] for session in run["context"]["sessions"]]
    checked = 0
    for session in sessions:
        if session["other_tokens_estimate"] is None:
            continue
        points, tools = session["points"], session["tools"]
        assert [point["n"] for point in points] == list(range(1, len(points) + 1))
        assert session["start_tokens"] == points[0]["context_tokens"]
        assert session["own_output_tokens"] == sum(point["output_tokens"] for point in points)
        parts = session["start_tokens"] + session["own_output_tokens"] + session["other_tokens_estimate"]
        parts += sum(tool["tokens_estimate"] for tool in tools)
        assert parts == points[-1]["context_tokens"] + points[-1]["output_tokens"]
        checked += 1
    assert checked == 3


def test_valid_fixtures_name_replies_that_exist():
    points, compacted = {}, 0
    for event in valid_events("hop_run", "orchestrator_run"):
        for session in (event["data"]["context"] or {"sessions": []})["sessions"]:
            count = len(session["points"])
            points[session["session_id"]] = count
            places = [entry["after_reply"] for entry in session["compactions"]]
            known = [place for place in places if place is not None]
            assert known == sorted(known) and all(place <= count for place in known)
            if places:
                compacted += 1
                assert session["other_tokens_estimate"] is None
                assert event["data"]["compacted"] is True
    assert compacted == 1
    corrections = [event["data"] for event in valid_events("correction")]
    named = [step for data in step_lists() for step in data["steps"]]
    named += [data[field] for data in corrections for field in PLACES if data[field]]
    checked = [place for place in named if place["reply"] is not None and place["session_id"] in points]
    assert checked
    assert all(place["reply"] <= points[place["session_id"]] for place in checked)
