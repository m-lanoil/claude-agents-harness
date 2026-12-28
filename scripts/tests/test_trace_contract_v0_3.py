import json
from pathlib import Path

import pytest

validators = pytest.importorskip("jsonschema.validators")

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / "contracts"
SCHEMA_PATH = CONTRACTS / "trace.v0.3.schema.json"
OLD_SCHEMA_PATH = CONTRACTS / "trace.v0.2.schema.json"
VALID_DIR = CONTRACTS / "fixtures" / "v0.3" / "valid"
INVALID_DIR = CONTRACTS / "fixtures" / "v0.3" / "invalid"
VALID = sorted(p.name for p in VALID_DIR.glob("*.jsonl"))
INVALID = sorted(p.name for p in INVALID_DIR.glob("*.jsonl"))

CHANGED = ["correction", "outcome"]
ADDED_DEFS = ["instruction_or_null"]
ADDED_CORRECTION = ["instruction", "instruction_fault", "context_verdict"]
OUTCOME_FIELDS = ["date", "error_cost", "used_as_deliverable", "eval_result", "harness_issues"]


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


def without(mapping, *keys):
    return {key: value for key, value in mapping.items() if key not in keys}


# the schema itself

def test_schema_is_a_valid_draft_2020_12_schema(schema):
    validators.Draft202012Validator.check_schema(schema)


def test_only_the_version_correction_and_outcome_differ_from_v0_2(schema, old_schema):
    assert without(schema, "title", "properties", "$defs") == without(old_schema, "title", "properties", "$defs")
    assert schema["title"] == old_schema["title"].replace("0.2", "0.3")
    assert schema["properties"]["schema_version"] == {"const": "0.3"}
    assert without(schema["properties"], "schema_version") == without(old_schema["properties"], "schema_version")
    assert sorted(schema["$defs"]) == sorted([*old_schema["$defs"], *ADDED_DEFS])
    assert without(schema["$defs"], *CHANGED, *ADDED_DEFS) == without(old_schema["$defs"], *CHANGED)


def test_correction_keeps_the_v0_2_fields_and_adds_three(schema, old_schema):
    new, old = schema["$defs"]["correction"], old_schema["$defs"]["correction"]
    assert without(new["properties"], *ADDED_CORRECTION) == old["properties"]
    assert sorted(new["required"]) == sorted(new["properties"]) == sorted([*old["properties"], *ADDED_CORRECTION])
    assert new["additionalProperties"] is False


def test_outcome_has_five_fields(schema):
    outcome = schema["$defs"]["outcome"]
    assert sorted(outcome["properties"]) == sorted(outcome["required"]) == sorted(OUTCOME_FIELDS)
    assert outcome["additionalProperties"] is False


# fixtures

def test_there_are_fixtures():
    assert VALID and INVALID


@pytest.mark.parametrize("name", VALID)
def test_valid_fixture_lines_pass(validator, name):
    events = read_events(VALID_DIR / name)
    assert events
    for number, event in enumerate(events, start=1):
        errors = [error.message for error in validator.iter_errors(event)]
        assert errors == [], f"{name} line {number}: {errors}"


@pytest.mark.parametrize("name", INVALID)
def test_invalid_fixture_fails(validator, name):
    events = read_events(INVALID_DIR / name)
    assert len(events) == 1, f"{name} should hold one event"
    assert list(validator.iter_errors(events[0]))
