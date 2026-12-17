"""Tests for scripts/trace_event.py: live trace events, header filling, schema validation
and the track-record row parser. No git, no network: git_state is replaced by a fake,
except in the tests of git_state itself, which replace subprocess.run."""
import json
import re
import subprocess
from pathlib import Path

import pytest

pytest.importorskip("jsonschema.validators")

SCRIPT_DIR = Path(__file__).resolve().parent.parent
REPO = SCRIPT_DIR.parent
SCHEMA = REPO / "contracts" / "trace.v0.2.schema.json"
TEMPLATE = REPO / "logs" / "TRACK_RECORD_TEMPLATE.md"
SECRET = "SECRET-CELL-7f3a"
TASK = "2026-12-09-example-task"
SESSION = "11111111-1111-4111-8111-111111111111"
COUNT_COLUMNS = ("Unsupported claims fixed", "Deliverable faults fixed", "Process errors fixed")
UUID_RE = r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"


@pytest.fixture
def te(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT_DIR))
    import trace_event

    return trace_event


@pytest.fixture
def repo(tmp_path, te, monkeypatch):
    """A repo root holding a copy of the schema and the track-record template."""
    root = tmp_path / "repo"
    (root / "contracts").mkdir(parents=True)
    (root / "logs").mkdir()
    (root / "contracts" / SCHEMA.name).write_bytes(SCHEMA.read_bytes())
    (root / "logs" / TEMPLATE.name).write_bytes(TEMPLATE.read_bytes())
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
    assert event["schema_version"] == "0.2"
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
])
def test_bad_correction_options_exit_2(run, repo, extra):
    assert run("correction", "--what-was-wrong", "w", "--how-found", "h", *extra)[0] == 2
    assert live_events(repo) == []


@pytest.mark.parametrize("version", ["0.1", None])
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


def test_rule_change(run, repo):
    code, _, _ = run("rule_change", "--file", "workers/developer/CLAUDE.md", "--file", "workers/WORKER_STANDARDS.md",
                     "--commit", "def456")
    assert code == 0
    (event,) = live_events(repo)
    assert event["data"] == {"files": ["workers/developer/CLAUDE.md", "workers/WORKER_STANDARDS.md"],
                             "commit": "def456", "worker_updates_entry": None, "triggered_by_event": None}


def test_every_written_event_validates(run, repo):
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
# outcome from a track-record row
# ---------------------------------------------------------------------------

def row(**overrides):
    cells = {
        "Date": "2026-12-09", "Task type": "tool extension (trace capture)", "Worker chain": "developer",
        "Baseline": "by hand", "Baseline estimate": "60-120 (as of 2026-12-01)", "Claims fixed": "see split",
        "How found": "own reading", "Used as deliverable": "yes", "Human touchpoints": "acceptance 1",
        "Handed off": "most", "Extension needed": "no", "Recurrence": "no", "Error cost": "low",
        "Owner time": "15 (estimate)", "Eval result": "n/a (eligible, not due)", "Harness issues": "none",
        "Unsupported claims fixed": "2", "Deliverable faults fixed": "0", "Process errors fixed": "not recorded",
    }
    cells.update(overrides)
    return "| " + " | ".join(cells.values()) + " |"


def write_log(repo, *rows, header="| Date | Renamed by owner |" + " x |" * 17):
    lines = ["# My log", "", header, "|" + "---|" * 19, *rows]
    path = repo / "TRACK_RECORD.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_outcome_from_row(run, repo):
    log = write_log(repo, row())
    code, _, _ = run("outcome", "--track-record", str(log), "--line", "5")
    assert code == 0
    (event,) = live_events(repo)
    assert event["source"] == "owner" and event["hop"] is None
    assert event["data"] == {
        "date": "2026-12-09", "task_type": "tool extension (trace capture)", "worker_chain": "developer",
        "baseline": "by hand", "baseline_estimate": "60-120", "baseline_estimate_note": "as of 2026-12-01",
        "unsupported_claims_fixed": 2, "deliverable_faults_fixed": 0, "process_errors_fixed": None,
        "how_found": "own reading", "used_as_deliverable": "yes",
        "human_touchpoints": "acceptance 1", "handed_off": "most", "extension_needed": "no",
        "recurrence": "no", "error_cost": "low", "owner_time_min_estimate": 15,
        "owner_time_note": "estimate", "eval_result": "n/a (eligible, not due)", "harness_issues": "none",
    }
    assert list(validator().iter_errors(event)) == []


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
    assert te.parse_estimate(cell, "Owner time") == (value, note)


@pytest.mark.parametrize("cell", [
    "", "about 30", "30 - 60", "N/A", "1.5", "-5", "15 (estimate) more", "15 estimate", "(15)", SECRET,
])
def test_bad_estimate_names_the_column_not_the_cell(te, cell):
    with pytest.raises(te.Stop) as info:
        te.parse_estimate(cell, "Owner time")
    message = str(info.value)
    assert "'Owner time'" in message
    assert not cell or cell not in message


@pytest.mark.parametrize("cell, value", [("0", 0), ("2", 2), ("12", 12), ("not recorded", None), ("Not recorded", None)])
def test_count_forms(te, cell, value):
    assert te.parse_count(cell, COUNT_COLUMNS[0]) == value


@pytest.mark.parametrize("cell", ["", "some", "1-3", "4+", "2 (approx)", "-1", "see split", SECRET])
@pytest.mark.parametrize("column", COUNT_COLUMNS)
def test_a_bad_count_exits_2_without_the_cell(run, repo, column, cell):
    log = write_log(repo, row(**{column: cell}))
    code, out, err = run("outcome", "--track-record", str(log), "--line", "5")
    assert code == 2 and f"'{column}'" in err
    assert SECRET not in err + out
    assert live_events(repo) == []


@pytest.mark.parametrize("cell", ["1-3", "4+", "2", "", SECRET])
def test_the_old_claims_fixed_cell_is_not_read(run, repo, cell):
    log = write_log(repo, row(**{"Claims fixed": cell}))
    code, out, err = run("outcome", "--track-record", str(log), "--line", "5")
    assert code == 0, err
    (event,) = live_events(repo)
    assert "claims_fixed" not in event["data"] and SECRET not in json.dumps(event) + out + err


def test_bad_estimate_in_row_exits_2_without_any_cell_text(run, repo):
    log = write_log(repo, row(**{"Owner time": SECRET, "Harness issues": SECRET + "-other"}))
    code, out, err = run("outcome", "--track-record", str(log), "--line", "5")
    assert code == 2 and "'Owner time'" in err
    assert SECRET not in err + out


@pytest.mark.parametrize("line", ["| a | b |", row() + " extra |", "| " + SECRET + " |"])
def test_wrong_column_count_exits_2(run, repo, line):
    log = write_log(repo, line)
    code, out, err = run("outcome", "--track-record", str(log), "--line", "5")
    assert code == 2 and "columns" in err and "19" in err
    assert SECRET not in err + out


def test_escaped_pipe_stays_in_its_cell(run, repo):
    log = write_log(repo, row(**{"Harness issues": r"a \| b"}))
    assert run("outcome", "--track-record", str(log), "--line", "5")[0] == 0
    assert live_events(repo)[0]["data"]["harness_issues"] == "a | b"


@pytest.mark.parametrize("line_number, expected", [
    (1, "not a table row"), (4, "separator row"), (99, "outside the file"), (0, "outside the file"),
])
def test_rows_that_are_not_entries_exit_2(run, repo, line_number, expected):
    log = write_log(repo, row())
    code, _, err = run("outcome", "--track-record", str(log), "--line", str(line_number))
    assert code == 2 and expected in err


def test_header_row_copied_from_template_is_refused(run, repo):
    header = next(l for l in TEMPLATE.read_text(encoding="utf-8").splitlines() if l.startswith("| Date |"))
    log = write_log(repo, row(), header=header)
    code, _, err = run("outcome", "--track-record", str(log), "--line", "3")
    assert code == 2 and "header row" in err


def test_columns_come_from_the_template_not_the_log(run, repo):
    # write_log's header row has the wrong names on purpose; the row still parses.
    log = write_log(repo, row())
    assert run("outcome", "--track-record", str(log), "--line", "5")[0] == 0


def test_template_with_an_unknown_column_exits_2(run, repo):
    template = repo / "logs" / TEMPLATE.name
    template.write_text(template.read_text(encoding="utf-8").replace("| Recurrence |", "| Repeats |"), encoding="utf-8")
    log = write_log(repo, row())
    code, _, err = run("outcome", "--track-record", str(log), "--line", "5")
    assert code == 2 and "Repeats" in err


def test_template_has_the_nineteen_known_columns_with_the_new_ones_last(te):
    columns = te.template_columns(TEMPLATE)
    assert columns == list(te.OUTCOME_COLUMNS) and len(columns) == 19
    assert columns[5] == "Claims fixed" and tuple(columns[16:]) == COUNT_COLUMNS


def test_a_row_from_before_the_split_needs_the_new_cells(te, run, repo):
    old = row().rsplit(" | ", 3)[0] + " |"
    log = write_log(repo, old, old + " not recorded | not recorded | not recorded |")
    code, _, err = run("outcome", "--track-record", str(log), "--line", "5")
    assert code == 2 and "16 columns" in err
    assert run("outcome", "--track-record", str(log), "--line", "6")[0] == 0
    (event,) = live_events(repo)
    assert [event["data"][field] for field in te.COUNT_FIELDS] == [None, None, None]


def test_invalid_outcome_event_withholds_values(run, repo):
    log = write_log(repo, row(Date="09/12/2026", **{"Task type": SECRET}))
    code, out, err = run("outcome", "--track-record", str(log), "--line", "5")
    assert code == 2 and "data/date: failed 'pattern'" in err
    assert SECRET not in err + out and "09/12/2026" not in err
    assert live_events(repo) == []


# ---------------------------------------------------------------------------
# Review fixes (2026-12-10)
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


def test_outcome_row_with_a_raw_line_separator_in_a_cell(run, repo):
    log = write_log(repo, row(**{"Harness issues": "a\u2028b"}), row())
    code, _, err = run("outcome", "--track-record", str(log), "--line", "5")
    assert code == 0, err
    code, _, err = run("outcome", "--track-record", str(log), "--line", "6")
    assert code == 0, err
    first, second = live_events(repo)
    assert first["data"]["harness_issues"] == "a\u2028b" and second["data"]["harness_issues"] == "none"
