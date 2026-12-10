import json
from pathlib import Path

import pytest

validators = pytest.importorskip("jsonschema.validators")

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / "contracts"
SCHEMA_PATH = CONTRACTS / "trace.v0.1.schema.json"
VALID_DIR = CONTRACTS / "fixtures" / "valid"
INVALID_DIR = CONTRACTS / "fixtures" / "invalid"
VALID = sorted(p.name for p in VALID_DIR.glob("*.jsonl"))
INVALID = sorted(p.name for p in INVALID_DIR.glob("*.jsonl"))

HEADER = [
    "schema_version", "event_id", "event", "task_id", "hop", "ts", "harness_commit",
    "harness_dirty", "mode", "source", "fidelity", "data",
]
DATA_FIELDS = {
    "task_opened": ["goal", "consumer", "task_type", "topic", "baseline",
                    "baseline_estimate_min", "planned_chain", "eval_sampled"],
    "brief": ["worker", "brief_ref", "fetch_budget", "approved_urls", "output_ref",
              "required_sections", "unverified_claims_flagged"],
    "hop_run": ["session_ids", "missing_session_ids", "cc_versions", "models", "effort", "turns",
                "assistant_messages", "tool_calls", "mcp_calls", "distinct_urls_fetched", "tokens", "cost_usd",
                "duration_s", "sandbox_violations", "permission_denials", "subagent_turns",
                "compacted", "peak_context_pct", "stop_reasons"],
    "hop_result": ["deliverable_ref", "sections_present", "sections_missing", "self_critique_ref",
                   "gaps", "acceptance", "validator", "grounding"],
    "gate": ["gate", "decision", "note"],
    "correction": ["what_was_wrong", "how_found", "claims_fixed", "before_ref", "after_ref", "cause"],
    "rule_change": ["files", "commit", "worker_updates_entry", "triggered_by_event"],
    "outcome": ["date", "task_type", "worker_chain", "baseline", "baseline_estimate",
                "baseline_estimate_note", "claims_fixed", "how_found", "used_as_deliverable",
                "human_touchpoints", "handed_off", "extension_needed", "recurrence", "error_cost",
                "owner_time_min_estimate", "owner_time_note", "eval_result", "harness_issues"],
    "archived": ["archive_path", "reason"],
}
HEADER_ENUMS = {
    "mode": {"manual", "coordinator"},
    "source": {"orchestrator", "coordinator", "transcript", "owner", "check"},
    "fidelity": {"recorded", "reconstructed"},
}
# The keyword each invalid fixture must fail on, and nothing else.
EXPECTED_FAILURE = {
    "bad_acceptance.jsonl": "enum",
    "bad_fidelity.jsonl": "enum",
    "bad_gate_decision.jsonl": "enum",
    "bad_mode.jsonl": "enum",
    "bad_source.jsonl": "enum",
    "extra_data_field.jsonl": "additionalProperties",
    "extra_header_field.jsonl": "additionalProperties",
    "grounding_missing_key.jsonl": "required",
    "harness_dirty_not_boolean.jsonl": "type",
    "hop_not_integer.jsonl": "type",
    "missing_data_field.jsonl": "required",
    "missing_schema_version.jsonl": "required",
    "negative_count.jsonl": "minimum",
    "outcome_bad_claims_fixed.jsonl": "pattern",
    "outcome_bad_date.jsonl": "pattern",
    "outcome_estimate_free_text.jsonl": "pattern",
    "peak_context_pct_over_100.jsonl": "maximum",
    "ref_bad_sha256.jsonl": "pattern",
    "ref_carries_contents.jsonl": "additionalProperties",
    "stop_reason_count_not_integer.jsonl": "type",
    "tokens_extra_field.jsonl": "additionalProperties",
    "ts_not_utc.jsonl": "pattern",
    "unknown_event.jsonl": "enum",
    "wrong_schema_version.jsonl": "const",
}


@pytest.fixture(scope="module")
def schema():
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def validator(schema):
    return validators.Draft202012Validator(schema)


def read_events(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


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


def test_header_fields_are_required_and_closed(schema):
    assert sorted(schema["required"]) == sorted(HEADER)
    assert sorted(schema["properties"]) == sorted(HEADER)
    assert schema["additionalProperties"] is False
    assert schema["properties"]["schema_version"] == {"const": "0.1"}


def test_event_enum_lists_exactly_the_spec_events(schema):
    assert set(schema["properties"]["event"]["enum"]) == set(DATA_FIELDS)


@pytest.mark.parametrize("field", sorted(HEADER_ENUMS))
def test_header_enum_values_match_spec(schema, field):
    assert set(schema["properties"][field]["enum"]) == HEADER_ENUMS[field]


def test_outcome_enums_match_spec(schema):
    assert set(schema["$defs"]["hop_result"]["properties"]["acceptance"]["enum"]) == {"pass", "fail", "escalated"}
    assert set(schema["$defs"]["gate"]["properties"]["decision"]["enum"]) == {"approved", "revised", "rejected"}


def test_only_the_spec_fields_are_closed_lists(schema):
    found = set(enum_locations(schema))
    assert found == {
        ("properties", "schema_version"),
        ("properties", "event"),
        ("properties", "mode"),
        ("properties", "source"),
        ("properties", "fidelity"),
        ("$defs", "hop_result", "properties", "acceptance"),
        ("$defs", "gate", "properties", "decision"),
    }


@pytest.mark.parametrize("event", sorted(DATA_FIELDS))
def test_each_event_data_is_closed_and_lists_the_spec_fields(schema, event):
    definition = schema["$defs"][event]
    assert definition["additionalProperties"] is False
    assert sorted(definition["properties"]) == sorted(DATA_FIELDS[event])
    assert sorted(definition["required"]) == sorted(DATA_FIELDS[event])


@pytest.mark.parametrize("event", sorted(DATA_FIELDS))
def test_each_event_selects_its_own_data_definition(schema, event):
    branches = [
        branch for branch in schema["allOf"]
        if branch["if"]["properties"]["event"] == {"const": event}
    ]
    assert len(branches) == 1
    assert branches[0]["then"]["properties"]["data"] == {"$ref": f"#/$defs/{event}"}


def test_hop_run_tokens_is_a_per_model_map_of_closed_counts(schema):
    tokens = schema["$defs"]["hop_run"]["properties"]["tokens"]
    assert tokens["type"] == ["object", "null"]
    assert tokens["additionalProperties"] == {"$ref": "#/$defs/model_tokens"}
    per_model = schema["$defs"]["model_tokens"]
    assert per_model["additionalProperties"] is False
    assert sorted(per_model["required"]) == ["cache_creation", "cache_read", "input", "output"]
    assert sorted(per_model["properties"]) == ["cache_creation", "cache_read", "input", "output"]


@pytest.mark.parametrize("value,ok", [
    (0, True), (45, True), ("30-60", True), ("n/a", True), (None, True),
    (-1, False), (1.5, False), ("45", False), ("20 (estimate)", False), ("about 30", False),
    ("N/A", False), ("30 - 60", False),
])
def test_estimate_forms(schema, value, ok):
    estimate = validators.Draft202012Validator({"$defs": schema["$defs"], "$ref": "#/$defs/estimate"})
    assert estimate.is_valid(value) is ok


@pytest.mark.parametrize("value,ok", [
    (0, True), (7, True), ("0", True), ("1-3", True), ("4+", True),
    (-1, False), (None, False), ("2", False), ("4", False), ("1-3 (approx)", False),
])
def test_claims_fixed_forms(schema, value, ok):
    claims = validators.Draft202012Validator(schema["$defs"]["outcome"]["properties"]["claims_fixed"])
    assert claims.is_valid(value) is ok


def test_estimates_share_one_definition(schema):
    ref = {"$ref": "#/$defs/estimate"}
    outcome = schema["$defs"]["outcome"]["properties"]
    assert outcome["baseline_estimate"] == ref
    assert outcome["owner_time_min_estimate"] == ref
    assert schema["$defs"]["task_opened"]["properties"]["baseline_estimate_min"] == ref
    assert "number_or_text" not in schema["$defs"]


def test_refs_hold_only_path_and_sha256(schema):
    for name in ("ref", "ref_or_null"):
        ref = schema["$defs"][name]
        assert ref["additionalProperties"] is False
        assert sorted(ref["required"]) == ["path", "sha256"]
        assert sorted(ref["properties"]) == ["path", "sha256"]


# fixtures

def test_fixture_folders_are_populated():
    assert VALID, "no valid fixtures found"
    assert INVALID, "no invalid fixtures found"


def test_valid_fixtures_cover_every_event():
    events = {event["event"] for name in VALID for event in read_events(VALID_DIR / name)}
    assert events == set(DATA_FIELDS)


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
