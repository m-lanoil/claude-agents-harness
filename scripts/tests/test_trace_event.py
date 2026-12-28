"""Tests for scripts/trace_event.py: live trace events, header filling, schema validation,
instruction paths and headings, and the table-row and estimate parsers. No git, no network: git_state is replaced by a fake,
except in the tests of git_state itself, which replace subprocess.run."""
import json
import re
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

pytest.importorskip("jsonschema.validators")

SCRIPT_DIR = Path(__file__).resolve().parent.parent
REPO = SCRIPT_DIR.parent
SCHEMA = REPO / "contracts" / "trace.v0.3.schema.json"
SECRET = "SECRET-CELL-7f3a"
TASK = "2026-12-09-example-task"
SESSION = "11111111-1111-4111-8111-111111111111"
UUID_RE = r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"


@pytest.fixture
def te(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT_DIR))
    import trace_event

    return trace_event


@pytest.fixture
def repo(tmp_path, te, monkeypatch):
    """A repo root holding a copy of the schema."""
    root = tmp_path / "repo"
    (root / "contracts").mkdir(parents=True)
    (root / "contracts" / SCHEMA.name).write_bytes(SCHEMA.read_bytes())
    monkeypatch.setattr(te, "git_state", lambda repo_root: ("abc123", True))
    return root


@pytest.fixture
def run(te, repo, capsys):
    """Run main() with the common options; return (exit code, stdout, stderr)."""

    def call(event, *extra, mode="manual", topic="topic_x"):
        argv = [event, "--topic", topic, "--task-id", TASK, "--mode", mode,
                "--repo-root", str(repo), *extra]
        with pytest.raises(SystemExit) as info:
            te.main(argv)
        out = capsys.readouterr()
        return info.value.code, out.out, out.err

    return call


def live_events(repo, topic="topic_x"):
    path = repo / "output" / "intermediate_outputs" / topic / f"trace_live_{TASK}.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def write(repo, rel, text="x\n"):
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def validator():
    from jsonschema.validators import Draft202012Validator

    return Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))


# ---------------------------------------------------------------------------
# Events and header
# ---------------------------------------------------------------------------

def test_gate_event_header_is_filled_and_appended(run, repo):
    code, out, _ = run("gate", "--gate", "routing prompt", "--decision", "approved", "--hop", "2")
    assert code == 0 and "appended gate" in out
    (event,) = live_events(repo)
    assert event["schema_version"] == "0.3"
    assert re.fullmatch(UUID_RE, event["event_id"])
    assert event["harness_commit"] == "abc123" and event["harness_dirty"] is True
    assert event["event"] == "gate" and event["hop"] == 2 and event["source"] == "owner"
    assert event["fidelity"] == "recorded" and event["mode"] == "manual"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", event["ts"])
    assert event["data"] == {"gate": "routing prompt", "decision": "approved", "note": None}


def test_each_call_appends_a_new_event(run, repo):
    for decision in ("approved", "revised"):
        assert run("gate", "--gate", "g", "--decision", decision)[0] == 0
    events = live_events(repo)
    assert [e["data"]["decision"] for e in events] == ["approved", "revised"]
    assert events[0]["event_id"] != events[1]["event_id"]


def test_task_opened(run, repo):
    code, _, _ = run("task_opened", "--goal", "g", "--consumer", "owner", "--task-type", "tool extension",
                     "--baseline", "by hand", "--baseline-estimate", "60-120",
                     "--planned-chain", "developer", "--planned-chain", "architect",
                     "--eval-sampled", "false", "--ts", "2026-12-09T10:00:00Z")
    assert code == 0
    (event,) = live_events(repo)
    assert event["hop"] is None and event["source"] == "orchestrator" and event["ts"] == "2026-12-09T10:00:00Z"
    assert event["data"] == {
        "goal": "g", "consumer": "owner", "task_type": "tool extension", "topic": "topic_x",
        "baseline": "by hand", "baseline_estimate_min": "60-120",
        "planned_chain": ["developer", "architect"], "eval_sampled": False,
    }


def test_task_opened_estimate_with_a_note_is_refused(run, repo):
    code, _, err = run("task_opened", "--goal", "g", "--consumer", "c", "--task-type", "t",
                       "--baseline-estimate", "30 (rough)")
    assert code == 2 and "no note field" in err
    assert live_events(repo) == []


def test_correction_refs_are_path_and_sha256(run, repo):
    import hashlib

    before = repo / "output" / "draft_v1.md"
    after = repo / "output" / "draft_v2.md"
    before.parent.mkdir(parents=True)
    before.write_text("old\n", encoding="utf-8")
    after.write_text("new\n", encoding="utf-8")
    code, _, _ = run("correction", "--what-was-wrong", "w", "--how-found", "own reading",
                     "--unsupported-claims-fixed", "2", "--process-errors-fixed", "0",
                     "--before", str(before), "--after", str(after), "--hop", "1")
    assert code == 0
    (event,) = live_events(repo)
    assert event["data"]["before_ref"] == {
        "path": "output/draft_v1.md", "sha256": hashlib.sha256(b"old\n").hexdigest()}
    assert event["data"]["after_ref"]["path"] == "output/draft_v2.md"
    assert "claims_fixed" not in event["data"] and event["data"]["cause"] is None
    assert [event["data"][field] for field in ("unsupported_claims_fixed", "deliverable_faults_fixed",
                                               "process_errors_fixed")] == [2, None, 0]
    assert event["data"]["fault_at"] is None and event["data"]["needed_info_at"] is None
    assert [event["data"][field] for field in ("instruction", "instruction_fault", "context_verdict")] == [None] * 3
    assert list(validator().iter_errors(event)) == []


def test_correction_names_places(run, repo):
    code, _, err = run("correction", "--what-was-wrong", "w", "--how-found", "h", "--fault-at", f"{SESSION},reply=4,step=7",
                       "--needed-info-at", SESSION)
    assert code == 0, err
    (event,) = live_events(repo)
    assert event["data"]["fault_at"] == {"session_id": SESSION, "reply": 4, "step": 7}
    assert event["data"]["needed_info_at"] == {"session_id": SESSION, "reply": None, "step": None}
    assert list(validator().iter_errors(event)) == []


def test_a_place_can_have_a_step_without_a_reply(te):
    assert te.place(f"{SESSION},step=3") == {"session_id": SESSION, "reply": None, "step": 3}


@pytest.mark.parametrize("extra", [
    ("--claims-fixed", "2"),
    ("--unsupported-claims-fixed", "1-3"),
    ("--unsupported-claims-fixed", "-1"),
    ("--fault-at", "a b"),
    ("--fault-at", f"{SESSION},reply=0"),
    ("--fault-at", f"{SESSION},step=2,reply=1"),
    ("--needed-info-at", f"{SESSION},4"),
    ("--instruction-fault", "ignored"),
    ("--context-verdict", "yes"),
])
def test_bad_correction_options_exit_2(run, repo, extra):
    assert run("correction", "--what-was-wrong", "w", "--how-found", "h", *extra)[0] == 2
    assert live_events(repo) == []


@pytest.mark.parametrize("version", ["0.1", "0.2", None])
def test_a_live_file_of_another_version_is_left_alone(run, repo, version):
    path = repo / "output" / "intermediate_outputs" / "topic_x" / f"trace_live_{TASK}.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"schema_version": version, "event": "gate"}) + "\n", encoding="utf-8")
    before = path.read_bytes()
    code, _, err = run("gate", "--gate", "g", "--decision", "approved")
    assert code == 2 and "another schema version" in err and "nothing written" in err
    assert path.read_bytes() == before


def test_correction_missing_file_exits_2(run, repo):
    code, _, err = run("correction", "--what-was-wrong", "w", "--how-found", "h", "--before", str(repo / "nope.md"))
    assert code == 2 and "--before is not a file" in err
    assert live_events(repo) == []


def test_rule_change(run, repo, monkeypatch):
    write(repo, "workers/developer/CLAUDE.md")
    write(repo, "workers/WORKER_STANDARDS.md")
    monkeypatch.chdir(repo)
    code, out, err = run("rule_change", "--file", "workers/developer/CLAUDE.md", "--file", "workers/WORKER_STANDARDS.md",
                     "--commit", "def456")
    assert code == 0 and err == ""
    assert "stored file: workers/developer/CLAUDE.md" in out
    (event,) = live_events(repo)
    assert event["data"] == {"files": ["workers/developer/CLAUDE.md", "workers/WORKER_STANDARDS.md"],
                             "commit": "def456", "worker_updates_entry": None, "triggered_by_event": None}


def test_every_written_event_validates(run, repo, monkeypatch):
    monkeypatch.chdir(repo)
    run("gate", "--gate", "g", "--decision", "rejected", "--note", "n")
    run("rule_change", "--file", "a")
    run("task_opened", "--goal", "g", "--consumer", "c", "--task-type", "t")
    events = live_events(repo)
    assert len(events) == 3
    for event in events:
        assert list(validator().iter_errors(event)) == []


@pytest.mark.parametrize("extra, field", [
    (("--decision", "maybe"), "data/decision"),
    (("--decision", "approved", "--ts", "2026-12-09 10:00"), "ts"),
    (("--decision", "approved", "--ts", "2026-12-10T24:30:00Z"), "ts"),
    (("--decision", "approved", "--ts", "2026-02-30T10:00:00Z"), "ts"),
])
def test_invalid_event_is_printed_with_errors_and_not_written(run, repo, extra, field):
    code, out, err = run("gate", "--gate", "g", *extra)
    assert code == 2 and out == ""
    assert "invalid event" in err and f"{field}:" in err
    assert '"event": "gate"' in err
    assert live_events(repo) == []


@pytest.mark.parametrize("task_id", ["trace-contract", "2026-12-09", "2026-12-09-Upper", "2026-12-09-a/b"])
def test_bad_task_id_exits_2(te, repo, capsys, task_id):
    with pytest.raises(SystemExit) as info:
        te.main(["gate", "--topic", "t", "--task-id", task_id, "--mode", "manual",
                 "--repo-root", str(repo), "--gate", "g", "--decision", "approved"])
    assert info.value.code == 2 and "--task-id" in capsys.readouterr().err


@pytest.mark.parametrize("topic", ["..", "a/b", ".hidden", ""])
def test_bad_topic_exits_2(run, repo, topic):
    code, _, err = run("gate", "--gate", "g", "--decision", "approved", topic=topic)
    assert code == 2 and "--topic" in err


def test_unknown_subcommand_exits_2(te, capsys):
    with pytest.raises(SystemExit) as info:
        te.main(["unarchived", "--topic", "t", "--task-id", TASK, "--mode", "manual"])
    assert info.value.code == 2


def test_archived(run, repo):
    code, out, _ = run("archived", "--archive-path", "output/archive/developer-sandbox/sandbox/x",
                       "--reason", "task closed", "--ts", "2026-12-09T10:00:00Z")
    assert code == 0 and "appended archived" in out
    (event,) = live_events(repo)
    assert event["event"] == "archived" and event["source"] == "orchestrator" and event["hop"] is None
    assert event["data"] == {"archive_path": "output/archive/developer-sandbox/sandbox/x", "reason": "task closed"}
    assert list(validator().iter_errors(event)) == []


def test_archived_absolute_path_is_made_repo_relative_or_redacted(run, repo, tmp_path):
    assert run("archived", "--archive-path", str(repo / "output" / "archive" / "x"), "--reason", "r")[0] == 0
    assert run("archived", "--archive-path", str(tmp_path / "elsewhere"), "--reason", "r")[0] == 0
    assert [e["data"]["archive_path"] for e in live_events(repo)] == ["output/archive/x", "<redacted-path>"]


@pytest.mark.parametrize("extra", [("--reason", "r"), ("--archive-path", "a")])
def test_archived_needs_path_and_reason(run, repo, extra):
    code, _, _ = run("archived", *extra)
    assert code == 2
    assert live_events(repo) == []


# ---------------------------------------------------------------------------
# git_state
# ---------------------------------------------------------------------------

class _Done:
    def __init__(self, stdout):
        self.stdout = stdout


def fake_git(outputs, calls):
    def run(args, **kwargs):
        calls.append((args, kwargs))
        result = outputs[tuple(args[1:2])]
        if isinstance(result, Exception):
            raise result
        return _Done(result)

    return run


@pytest.mark.parametrize("porcelain, dirty", [("", False), (" M scripts/x.py\n", True), ("?? new\n", True)])
def test_git_state_reads_head_and_porcelain(te, monkeypatch, porcelain, dirty):
    calls = []
    monkeypatch.setattr(te.subprocess, "run", fake_git({("rev-parse",): "f00d\n", ("status",): porcelain}, calls))
    assert te.git_state("/repo") == ("f00d", dirty)
    assert [args for args, _ in calls] == [["git", "rev-parse", "--verify", "HEAD"], ["git", "status", "--porcelain"]]
    assert all(kw["cwd"] == "/repo" and kw["check"] is True for _, kw in calls)


@pytest.mark.parametrize("error", [OSError("no git"), subprocess.CalledProcessError(128, ["git"])])
def test_git_failure_is_a_stop(te, monkeypatch, error):
    monkeypatch.setattr(te.subprocess, "run", fake_git({("rev-parse",): error, ("status",): ""}, []))
    with pytest.raises(te.Stop):
        te.git_state("/repo")


# ---------------------------------------------------------------------------
# correction: the instruction behind the fault
# ---------------------------------------------------------------------------

ROOT_RULES = "# Root\n\n## Root only\n"
ORCHESTRATOR_RULES = """# Orchestrator

## Routing
```bash
## In backticks
```
~~~~
# In tildes
~~~
## Still in tildes
~~~~
- ```
  ## In a list item
  ```
## Closed ##
  ### Indented
## C#
#No space
####### Seven marks
    # Indented code
"""
HEADINGS = ["Orchestrator", "Routing", "Closed", "Indented", "C#"]
NESTED = "workers/orchestrator/CLAUDE.md"


@pytest.fixture
def rules(repo, monkeypatch):
    """Two different CLAUDE.md files, with the current folder at the repo root."""
    write(repo, "CLAUDE.md", ROOT_RULES)
    write(repo, NESTED, ORCHESTRATOR_RULES)
    monkeypatch.chdir(repo)
    return repo


def correct(run, *extra):
    return run("correction", "--what-was-wrong", "w", "--how-found", "h", *extra)


def cite(run, path, heading, fault="wrong"):
    return correct(run, "--instruction-path", path, "--instruction-heading", heading, "--instruction-fault", fault)


def test_markdown_headings(te):
    assert te.markdown_headings(ORCHESTRATOR_RULES) == HEADINGS
    assert te.markdown_headings("\ufeff# A\r\n## B  \r\n``` `x` ```\n# C\n```\n# unclosed") == ["A", "B", "C"]


@pytest.mark.parametrize("fault", ["not_followed", "wrong", "missing"])
def test_a_fault_with_its_instruction_is_stored(run, rules, fault):
    code, out, err = cite(run, NESTED, "Routing", fault)
    assert code == 0, err
    (event,) = live_events(rules)
    assert event["data"]["instruction"] == {"path": NESTED, "heading": "Routing"}
    assert event["data"]["instruction_fault"] == fault
    assert f"stored instruction: {NESTED}, heading: Routing" in out
    assert list(validator().iter_errors(event)) == []


@pytest.mark.parametrize("fault", ["not_followed", "wrong", "missing"])
@pytest.mark.parametrize("given", [
    (), ("--instruction-path", "CLAUDE.md"), ("--instruction-heading", "Root"),
])
def test_a_fault_needs_path_and_heading(run, rules, fault, given):
    code, _, err = correct(run, "--instruction-fault", fault, *given)
    assert code == 2 and "--instruction-path" in err and "--instruction-heading" in err
    assert live_events(rules) == []


@pytest.mark.parametrize("fault", [(), ("--instruction-fault", "none")])
def test_no_fault_and_none_take_no_instruction(run, rules, fault):
    code, _, err = correct(run, *fault)
    assert code == 0, err
    (event,) = live_events(rules)
    assert event["data"]["instruction"] is None
    assert event["data"]["instruction_fault"] == (fault[1] if fault else None)


@pytest.mark.parametrize("fault", [(), ("--instruction-fault", "none")])
@pytest.mark.parametrize("given", [
    ("--instruction-path", "CLAUDE.md"),
    ("--instruction-heading", "Root"),
    ("--instruction-path", "CLAUDE.md", "--instruction-heading", "Root"),
])
def test_an_instruction_without_a_fault_is_refused(run, rules, fault, given):
    code, _, err = correct(run, *fault, *given)
    assert code == 2 and "--instruction-path" in err and "--instruction-fault" in err
    assert live_events(rules) == []


@pytest.mark.parametrize("heading", [
    "In backticks", "In tildes", "Still in tildes", "In a list item", "routing", "## Routing", "Routing ", "Nowhere",
])
def test_a_text_that_is_not_a_heading_is_refused_with_the_headings(run, rules, heading):
    code, _, err = cite(run, NESTED, heading)
    assert code == 2 and "--instruction-heading" in err
    assert err.split("its headings:\n")[1].splitlines() == [f"  {title}" for title in HEADINGS]
    assert live_events(rules) == []


@pytest.mark.parametrize("path", [
    "claude.md", "CLAUDE.MD", "Workers/orchestrator/CLAUDE.md", "workers/Orchestrator/CLAUDE.md",
    "workers/orchestrator/Claude.md", "missing.md",
])
def test_a_path_in_another_spelling_is_refused(run, rules, path):
    code, _, err = cite(run, path, "Root")
    assert code == 2 and "exact spelling" in err
    assert live_events(rules) == []


def test_the_path_is_resolved_against_the_current_folder(run, rules, monkeypatch):
    monkeypatch.chdir(rules / "workers" / "orchestrator")
    assert cite(run, "../../CLAUDE.md", "Root only")[0] == 0
    assert cite(run, "CLAUDE.md", "Routing")[0] == 0
    code, _, err = cite(run, "CLAUDE.md", "Root only")
    assert code == 2 and NESTED in err
    assert [e["data"]["instruction"]["path"] for e in live_events(rules)] == ["CLAUDE.md", NESTED]


def test_the_repo_root_may_be_typed_in_another_case(run, rules):
    typed = rules.parent / "REPO" / "CLAUDE.md"
    same_folder = typed.exists()  # only on a case-insensitive file system
    code, _, err = cite(run, str(typed), "Root")
    if same_folder:
        assert code == 0, err
        assert live_events(rules)[0]["data"]["instruction"]["path"] == "CLAUDE.md"
    else:
        assert code == 2 and "inside the repo" in err


@pytest.mark.parametrize("path, expected", [
    ("../outside.md", "inside the repo"),
    ("notes.txt", "not a Markdown file"),
    ("folder.md", "not a Markdown file"),
    (".", "inside the repo"),
])
def test_only_a_markdown_file_in_the_repo_is_taken(run, rules, path, expected):
    write(rules.parent, "outside.md", "# Root\n")
    write(rules, "notes.txt", "# Root\n")
    (rules / "folder.md").mkdir()
    code, _, err = cite(run, path, "Root")
    assert code == 2 and expected in err
    assert live_events(rules) == []


@pytest.mark.parametrize("extra, warned", [
    (("--unsupported-claims-fixed", "1"), True),
    (("--unsupported-claims-fixed", "3"), True),
    (("--unsupported-claims-fixed", "0"), False),
    ((), False),
    (("--unsupported-claims-fixed", "2", "--context-verdict", "likely"), False),
    (("--unsupported-claims-fixed", "2", "--context-verdict", "possible"), False),
    (("--unsupported-claims-fixed", "2", "--context-verdict", "ruled_out"), False),
])
def test_claims_fixed_without_a_verdict_warns_and_records(run, repo, extra, warned):
    code, _, err = correct(run, *extra)
    assert code == 0
    assert ("warning" in err and "--context-verdict" in err) if warned else err == ""
    assert len(live_events(repo)) == 1


# ---------------------------------------------------------------------------
# rule_change paths
# ---------------------------------------------------------------------------

def test_rule_change_paths_are_relative_to_the_repo_root(run, rules, monkeypatch):
    monkeypatch.chdir(rules / "workers" / "orchestrator")
    code, _, err = run("rule_change", "--file", "../../CLAUDE.md", "--file", "CLAUDE.md")
    assert code == 0 and err == ""
    assert live_events(rules)[0]["data"]["files"] == ["CLAUDE.md", NESTED]


@pytest.mark.parametrize("path", ["workers/gone.md", "claude.md"])
def test_rule_change_records_a_file_that_is_not_there_with_a_warning(run, rules, path):
    code, out, err = run("rule_change", "--file", path)
    assert code == 0
    assert "warning" in err and path in err and f"stored file: {path}" in out
    assert live_events(rules)[0]["data"]["files"] == [path]


def test_rule_change_redacts_a_file_outside_the_repo(run, rules):
    code, _, err = run("rule_change", "--file", "../outside.md")
    assert code == 0 and "outside the repo" in err
    assert live_events(rules)[0]["data"]["files"] == ["<redacted-path>"]


# ---------------------------------------------------------------------------
# outcome
# ---------------------------------------------------------------------------

CLOSE = ("--eval-result", "n/a (not due)", "--harness-issues", "none")


def test_outcome(run, repo):
    code, _, err = run("outcome", "--date", "2026-12-09", "--error-cost", "low",
                       "--used-as-deliverable", "yes", *CLOSE)
    assert code == 0, err
    (event,) = live_events(repo)
    assert event["source"] == "owner" and event["hop"] is None
    assert event["data"] == {"date": "2026-12-09", "error_cost": "low", "used_as_deliverable": "yes",
                             "eval_result": "n/a (not due)", "harness_issues": "none"}
    assert list(validator().iter_errors(event)) == []


def test_outcome_defaults_to_today_in_local_time(te, run, repo, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 31, 23, 30) if tz is None else datetime(2027, 1, 1, 4, 30, tzinfo=tz)

    monkeypatch.setattr(te, "datetime", Clock)
    code, _, err = run("outcome", *CLOSE)
    assert code == 0, err
    data = live_events(repo)[0]["data"]
    assert data["date"] == "2026-12-31"
    assert data["error_cost"] is None and data["used_as_deliverable"] is None


@pytest.mark.parametrize("extra", [
    ("--harness-issues", "none"),
    ("--eval-result", "n/a"),
    (*CLOSE, "--date", "09/12/2026"),
    (*CLOSE, "--track-record", "x.md"),
    (*CLOSE, "--line", "5"),
    (*CLOSE, "--template", "x.md"),
])
def test_bad_outcome_options_exit_2(run, repo, extra):
    assert run("outcome", *extra)[0] == 2
    assert live_events(repo) == []


# ---------------------------------------------------------------------------
# estimates and table rows
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("cell, value, note", [
    ("not recorded", None, None),
    ("Not recorded", None, None),
    ("n/a", "n/a", None),
    ("2", 2, None),
    ("15", 15, None),
    ("20-30", "20-30", None),
    ("15 (estimate)", 15, "estimate"),
    ("25 (owner: 20-30)", 25, "owner: 20-30"),
    ("60-120 (as of 2026-12-01)", "60-120", "as of 2026-12-01"),
    ("60 (orchestrator estimate at owner's request; owner to confirm (later))", 60,
     "orchestrator estimate at owner's request; owner to confirm (later)"),
    ("n/a (baseline not done)", "n/a", "baseline not done"),
])
def test_estimate_forms(te, cell, value, note):
    assert te.parse_estimate(cell, "--baseline-estimate") == (value, note)


@pytest.mark.parametrize("cell", [
    "", "about 30", "30 - 60", "N/A", "1.5", "-5", "15 (estimate) more", "15 estimate", "(15)", SECRET,
])
def test_bad_estimate_names_the_column_not_the_cell(te, cell):
    with pytest.raises(te.Stop) as info:
        te.parse_estimate(cell, "--baseline-estimate")
    message = str(info.value)
    assert "'--baseline-estimate'" in message
    assert not cell or cell not in message


@pytest.mark.parametrize("line, cells", [
    ("| a | b |", ["a", "b"]),
    ("  |a|  |  ", ["a", ""]),
    (r"| a \| b | c |", ["a | b", "c"]),
    ("| a\u2028b |", ["a\u2028b"]),
    ("|---|:-:|", ["---", ":-:"]),
    ("a | b", None),
    ("| a | b", None),
    ("|", None),
    ("", None),
])
def test_split_row(te, line, cells):
    assert te.split_row(line) == cells


# ---------------------------------------------------------------------------
# ts
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("ts, count", [
    ("2026-12-10T10:30:00Z", 0),
    ("2026-12-10T10:30:00.123+00:00", 0),
    ("2026-12-10T24:30:00Z", 1),
    ("2026-12-10 10:30", 1),
    (None, 0),
])
def test_ts_errors(te, ts, count):
    errors = te.ts_errors({"ts": ts})
    assert len(errors) == count and all(path == "ts" and keyword == "format" for path, keyword, _ in errors)
