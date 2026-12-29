"""Tests for scripts/build_track_record.py: the two built files, their order and cells, when nothing
is written, and that check_revisit_due.py reads what is built.

Both scripts run as separate processes against a fake repo root and a made-up exchange in tmp_path.
The events are those of the v0.3 contract fixture with some fields replaced. Env.write() checks that
the results and every delivery pass their schemas; a test that needs a broken one edits it after."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

validators = pytest.importorskip("jsonschema.validators")

SCRIPT_DIR = Path(__file__).resolve().parent.parent
SCRIPT = SCRIPT_DIR / "build_track_record.py"
CHECK = SCRIPT_DIR / "check_revisit_due.py"
CONTRACTS = SCRIPT_DIR.parent / "contracts"
RESULTS_SCHEMA = CONTRACTS / "results.v0.1.schema.json"
TRACE_SCHEMA = CONTRACTS / "trace.v0.3.schema.json"
FIXTURE = CONTRACTS / "fixtures" / "v0.3" / "valid" / "one_of_each_event.jsonl"
TEMPLATES = {event["event"]: event for event in
             (json.loads(line) for line in FIXTURE.read_text(encoding="utf-8").split("\n") if line.strip())}

SECRET = "SECRET-TEXT-81ad"
TASK = "2026-12-01-first-task"
OTHER = "2026-12-02-second-task"
THIRD = "2026-12-03-third-task"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
RULES = ("staleness_log", "fetch_checkpoint", "fetch_budget", "source_registration", "standards_read")
COLUMNS = ["Date", "Task ID", "Task type", "Baseline", "Worker chain", "Subagent turns", "Touchpoints",
           "Unsupported claims fixed", "Deliverable faults fixed", "Process errors fixed", "Cost (USD)",
           "Peak context", "Rule misses", "Steps not fully known", "How found", "Error cost",
           "Used as deliverable", "Eval result", "Harness issues"]
CLAIM_COLUMNS = ["Date", "Task ID", "Claims", "What was wrong", "How found", "Cause", "Verdict on context",
                 "Instruction", "Event ID"]


@pytest.fixture
def split_row(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT_DIR))
    import trace_event

    return trace_event.split_row


def remove_tree(folder):
    for path in sorted(folder.rglob("*"), reverse=True):
        if path.is_dir():
            path.rmdir()
        else:
            path.unlink()
    folder.rmdir()


def steps(not_known=0, reasons=None, complete=None):
    complete = not not_known if complete is None else complete
    return {"complete": complete, "incomplete_reasons": [] if complete else ["steps_not_known"], "step_count": 4,
            "not_fully_known_count": not_known, "unknown_reasons": reasons or {}}


def hop(worker="developer", cost=0.5, peak=40.0, compacted=False, subagents=0, step_list=None, missed=(),
        checked=True):
    rules = {name: {"result": "miss" if name in missed else "pass", "reason": "r", "steps": []} for name in RULES}
    return {"worker": worker, "cost_usd": cost, "peak_context_pct": peak, "compacted": compacted,
            "subagent_turns": subagents, "step_list": step_list or steps(), "rules": rules if checked else None}


def session(cost=0.4, peak=80.0, compacted=False, subagents=0, step_list=None):
    return {"cost_usd": cost, "peak_context_pct": peak, "compacted": compacted, "subagent_turns": subagents,
            "step_list": step_list or steps()}


def correction(unsupported=0, deliverable=0, process=0, how="own reading", what="a count was off",
               cause="haste", fault="none", heading=None, verdict=None, ts="2026-12-02"):
    return {"unsupported_claims_fixed": unsupported, "deliverable_faults_fixed": deliverable,
            "process_errors_fixed": process, "how_found": how, "what_was_wrong": what, "cause": cause,
            "instruction_fault": fault, "instruction": {"path": "rules/a.md", "heading": heading} if heading else None,
            "context_verdict": verdict, "day": ts}


def outcome(date="2026-12-05", error_cost="low", used="yes", result="n/a (eligible, not due)", issues="none"):
    return {"date": date, "error_cost": error_cost, "used_as_deliverable": used, "eval_result": result,
            "harness_issues": issues}


def total(values, ids):
    known = [value for value in values if value is not None]
    return {"value": sum(known) if known else None, "known": len(known), "null": len(values) - len(known),
            "event_ids": ids}


def event(name, task_id, event_id, hop_number=None, **data):
    made = json.loads(json.dumps(TEMPLATES[name]))
    made.update(task_id=task_id, event_id=event_id, hop=hop_number)
    made["data"].update(data)
    return made


class Env:
    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.repo = tmp_path / "repo"
        (self.repo / "contracts").mkdir(parents=True)
        for schema in (RESULTS_SCHEMA, TRACE_SCHEMA):
            (self.repo / "contracts" / schema.name).write_bytes(schema.read_bytes())
        (self.repo / "logs").mkdir()
        self.track = self.repo / "logs" / "TRACK_RECORD_BUILT.md"
        self.claims = self.repo / "logs" / "CAUGHT_CLAIMS_BUILT.md"
        self.exchange = tmp_path / "exchange"
        self.results_path = self.exchange / "results" / "eval_results.json"
        self.results_path.parent.mkdir(parents=True)
        self.tasks, self.coverage = {}, {}
        self.commit = COMMIT

    def delivery(self, task_id, number=1):
        return self.exchange / "traces" / task_id / str(number)

    def deliver(self, task_id, number, events, exported_at):
        """Write one delivery and return the sha256 of its manifest."""
        folder = self.delivery(task_id, number)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "events.jsonl").write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events),
                                             encoding="utf-8")
        manifest = json.dumps({"task_id": task_id, "exported_at": exported_at}).encode("utf-8")
        (folder / "manifest.json").write_bytes(manifest)
        return hashlib.sha256(manifest).hexdigest()

    def task(self, task_id=TASK, hops=(), sessions=(), corrections=(), outcomes=(outcome(),), gates=("approved",),
             exported_at="2026-12-06T10:00:00Z", number=1, task_type="code from docs", baseline="by hand"):
        """One evaluated v0.3 task: its delivery, its results entry and its coverage."""
        events = [event("task_opened", task_id, f"{task_id}-opened", task_type=task_type, baseline=baseline)]
        result_hops = []
        for index, found in enumerate(hops, start=1):
            ids = {name: f"{task_id}-{name}-{index}" for name in ("brief", "hop_run", "hop_steps", "hop_result")}
            events += [event(name, task_id, event_id, index) for name, event_id in ids.items()]
            result_hops.append({"hop": index, "time": "2026-12-01T10:00:00.000000Z", "harness_commit": COMMIT,
                                "harness_dirty": False, "events": ids, **found})
        result_sessions = []
        for index, found in enumerate(sessions, start=1):
            event_id = f"{task_id}-session-{index}"
            events.append(event("orchestrator_run", task_id, event_id))
            result_sessions.append({"event_id": event_id, "time": "2026-12-01T10:00:00.000000Z", **found})
        decided = {name: [] for name in ("approved", "revised", "rejected")}
        for index, decision in enumerate(gates, start=1):
            event_id = f"{task_id}-gate-{index}"
            events.append(event("gate", task_id, event_id, decision=decision))
            decided[decision].append(event_id)
        result_corrections = []
        for index, found in enumerate(corrections, start=1):
            event_id = f"{task_id}-correction-{index}"
            data = {key: value for key, value in found.items() if key != "day"}
            events.append(event("correction", task_id, event_id, **data))
            result_corrections.append({"event_id": event_id, "time": f"{found['day']}T09:00:00.000000Z",
                                       **{key: found[key] for key in
                                          ("instruction", "instruction_fault", "context_verdict")}})
        for index, data in enumerate(outcomes, start=1):
            events.append(event("outcome", task_id, f"{task_id}-outcome-{index}", **data))

        ids = [entry["event_id"] for entry in result_corrections]
        fixes = {field: total([found[field] for found in corrections], ids) for field in
                 ("unsupported_claims_fixed", "deliverable_faults_fixed", "process_errors_fixed")}
        fixes["claims_fixed"] = total([], [])
        workers = sorted({found["worker"] for found in hops if found["worker"] is not None})
        self.tasks[task_id] = {
            "task_id": task_id,
            "schema_version": "0.3",
            "date": {"value": outcomes[-1]["date"] if outcomes else None,
                     "event_ids": [f"{task_id}-outcome-{len(outcomes)}"] if outcomes else []},
            "workers": [{"worker": name, "event_ids": []} for name in workers],
            "gates": {"count": len(gates), "by_decision": {name: {"count": len(found), "event_ids": found}
                                                           for name, found in decided.items()}},
            "corrections": result_corrections,
            "fix_counts": fixes,
            "worker_cost_usd": total([found["cost_usd"] for found in hops],
                                     [hop_found["events"]["hop_run"] for hop_found in result_hops]),
            "orchestrator_cost_usd": total([found["cost_usd"] for found in sessions],
                                           [found["event_id"] for found in result_sessions]),
            "hops": result_hops,
            "orchestrator_sessions": result_sessions,
        }
        if number > 1 and not (self.delivery(task_id, 1) / "manifest.json").exists():
            self.deliver(task_id, 1, events, exported_at)
        digest = self.deliver(task_id, number, events, exported_at if number == 1 else "2026-12-28T10:00:00Z")
        self.coverage[task_id] = {"task_id": task_id, "delivery": number, "manifest_sha256": digest,
                                  "status": "evaluated", "reason": None}

    def old_task(self, task_id, version):
        self.task(task_id)
        remove_tree(self.exchange / "traces" / task_id)
        self.tasks[task_id]["schema_version"] = version

    def refused(self, task_id, reason="a hop has no brief", number=1):
        self.coverage[task_id] = {"task_id": task_id, "delivery": number, "manifest_sha256": None,
                                  "status": "refused", "reason": reason}

    def results(self):
        return {"results_version": "0.1", "made_at": "2026-12-28T12:00:00.000000Z",
                "harness_evals_commit": self.commit,
                "harness_evals_dirty": None if self.commit is None else False,
                "coverage": [self.coverage[name] for name in sorted(self.coverage)],
                "tasks": [self.tasks[name] for name in sorted(self.tasks)]}

    def write(self):
        results = self.results()
        schema = json.loads(RESULTS_SCHEMA.read_text(encoding="utf-8"))
        validators.Draft202012Validator(schema).validate(results)
        trace = validators.Draft202012Validator(json.loads(TRACE_SCHEMA.read_text(encoding="utf-8")))
        for path in self.exchange.glob("traces/*/*/events.jsonl"):
            for line in path.read_text(encoding="utf-8").split("\n"):
                if line.strip():
                    trace.validate(json.loads(line))
        self.results_path.write_text(json.dumps(results), encoding="utf-8")

    def run(self, script=SCRIPT):
        done = subprocess.run([sys.executable, str(script), "--exchange", str(self.exchange),
                               "--repo-root", str(self.repo)],
                              capture_output=True, text=True, cwd=self.tmp, timeout=60)
        assert "Traceback" not in done.stderr, done.stderr
        return done

    def build(self, code=0):
        self.write()
        done = self.run()
        assert done.returncode == code, done.stderr
        return done


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def table(path, split_row, columns):
    """The rows of a built file's table as {column: cell}."""
    lines = path.read_text(encoding="utf-8").split("\n")
    header = next(i for i, line in enumerate(lines) if split_row(line) and split_row(line)[0] == "Date")
    assert split_row(lines[header]) == columns
    rows = []
    for line in lines[header + 2:]:
        if not line:
            break
        cells = split_row(line)
        assert len(cells) == len(columns)
        rows.append(dict(zip(columns, cells)))
    return rows


def not_built(env):
    listed = env.track.read_text(encoding="utf-8").split("## Not built\n\n")[1]
    return listed.strip("\n").split("\n")


def files(env):
    return {path.name: path.read_bytes() for path in (env.repo / "logs").iterdir()}


def full_task(env):
    env.task(
        hops=[hop(cost=0.5, peak=40.0),
              hop(cost=0.75, peak=62.5, compacted=True, subagents=3, missed=("fetch_budget",),
                  step_list=steps(2, {"no_record": 2})),
              hop("researcher", cost=1.0, peak=20.0, checked=False, step_list=steps(complete=False))],
        sessions=[session(cost=0.4, peak=80.0, subagents=1, step_list=steps(1, {"overlapping": 1}))],
        gates=("approved", "approved", "revised"),
        corrections=[correction(2, 1, 0, fault="not_followed", heading="Counting", verdict="possible"),
                     correction(0, 0, 1, how="source check"), correction()],
    )


# ---------------------------------------------------------------------------
# Rows and cells
# ---------------------------------------------------------------------------

def test_a_task_with_every_column_filled(env, split_row):
    full_task(env)
    env.build()
    assert table(env.track, split_row, COLUMNS) == [dict(zip(COLUMNS, [
        "2026-12-05", TASK, "code from docs", "by hand",
        "developer (2 hops, with subagents), researcher (1 hop)",
        "workers 3; orchestrator 1",
        "3 gates: 2 approved, 1 revised, 0 rejected",
        "2", "1", "1",
        "workers 2.25; orchestrator 0.40",
        "hops 62.5%; orchestrator 80%; compacted: yes",
        "fetch_budget (hop 2)",
        "hop steps 2 in 3 hops; orchestrator steps 1 in 1 session (no_record 2, overlapping 1); incomplete lists: 3",
        "own reading; source check",
        "low", "yes", "n/a (eligible, not due)", "none",
    ]))]
    assert table(env.claims, split_row, CLAIM_COLUMNS) == [dict(zip(CLAIM_COLUMNS, [
        "2026-12-02", TASK, "2", "a count was off", "own reading", "haste", "possible",
        "rules/a.md, Counting: not_followed", f"{TASK}-correction-1",
    ]))]


def test_each_file_starts_with_what_made_it(env):
    env.task()
    env.build()
    for path in (env.track, env.claims):
        lines = path.read_text(encoding="utf-8").split("\n")
        assert lines[0] == "Generated by scripts/build_track_record.py; do not edit, edits are lost."
        assert lines[2] == f"Results made 2026-12-28T12:00:00.000000Z by harness-evals commit {COMMIT}."
    assert not_built(env) == ["None."]


def test_an_unknown_harness_evals_commit(env):
    env.task()
    env.commit = None
    env.build()
    assert "by harness-evals commit unknown." in env.track.read_text(encoding="utf-8")


def test_a_task_without_hops(env, split_row):
    env.task(outcomes=[outcome(error_cost=None, used=None)], baseline=None, gates=())
    env.build()
    row = table(env.track, split_row, COLUMNS)[0]
    assert row["Baseline"] == row["Error cost"] == row["Used as deliverable"] == "unknown"
    assert row["Worker chain"] == "none (orchestrator)"
    assert row["Subagent turns"] == "workers none; orchestrator unknown"
    assert row["Touchpoints"] == "0 gates: 0 approved, 0 revised, 0 rejected"
    assert row["Cost (USD)"] == "workers none; orchestrator unknown"
    assert row["Peak context"] == "hops none; orchestrator unknown; compacted: unknown"
    assert row["Rule misses"] == "not checked"
    assert row["Steps not fully known"] == ("hop steps 0 in 0 hops; orchestrator steps unknown in 0 sessions; "
                                            "incomplete lists: unknown")
    assert row["How found"] == "none"


def test_two_workers_in_hop_order(env, split_row):
    env.task(hops=[hop("researcher"), hop("developer")])
    env.build()
    assert table(env.track, split_row, COLUMNS)[0]["Worker chain"] == "researcher (1 hop), developer (1 hop)"


@pytest.mark.parametrize("turns, chain, cell", [
    ((0, 4), "developer (2 hops, with subagents)", "workers 4; orchestrator 0"),
    ((0, 0), "developer (2 hops)", "workers 0; orchestrator 0"),
    ((None, None), "developer (2 hops)", "workers unknown; orchestrator 0"),
    ((2, None), "developer (2 hops, with subagents)", "workers 2 known, 1 unknown; orchestrator 0"),
])
def test_subagent_turns(env, split_row, turns, chain, cell):
    env.task(hops=[hop(subagents=count) for count in turns], sessions=[session()])
    env.build()
    row = table(env.track, split_row, COLUMNS)[0]
    assert (row["Worker chain"], row["Subagent turns"]) == (chain, cell)


@pytest.mark.parametrize("counts, cell", [
    ((), "0"), ((2, 0), "2"), ((0, 0), "0"), ((2, None), "2 known, 1 unknown"), ((None, None), "unknown"),
])
def test_fix_counts(env, split_row, counts, cell):
    env.task(corrections=[correction(count, count, count) for count in counts])
    env.build()
    row = table(env.track, split_row, COLUMNS)[0]
    assert [row["Unsupported claims fixed"], row["Deliverable faults fixed"], row["Process errors fixed"]] == [cell] * 3


def test_partly_unknown_cost_peak_and_compaction(env, split_row):
    env.task(hops=[hop(cost=0.5, peak=10.0, compacted=None), hop(cost=None, peak=None)],
             sessions=[session(cost=None, peak=None)])
    env.build()
    row = table(env.track, split_row, COLUMNS)[0]
    assert row["Cost (USD)"] == "workers 0.50 known, 1 unknown; orchestrator unknown"
    assert row["Peak context"] == "hops 10% known, 1 unknown; orchestrator unknown; compacted: unknown"


def test_an_incomplete_list_with_a_count_of_0(env, split_row):
    env.task(hops=[hop(step_list=steps(complete=False))], sessions=[session()])
    env.build()
    assert table(env.track, split_row, COLUMNS)[0]["Steps not fully known"] == (
        "hop steps 0 in 1 hop; orchestrator steps 0 in 1 session; incomplete lists: 1")


def test_rules_checked_and_not_missed(env, split_row):
    env.task(hops=[hop(), hop(checked=False)])
    env.build()
    assert table(env.track, split_row, COLUMNS)[0]["Rule misses"] == "none"


@pytest.mark.parametrize("text", [
    "a | b", "a \\| b", "ends with a backslash\\", "\\", "|", "one\ntwo\r\n\tthree", "x\u2028y\x85z", "  spaced   out ",
    "",
])
def test_a_cell_keeps_typed_text(env, split_row, text):
    env.task(task_type=text, baseline=text, outcomes=[outcome(result=text, issues=text)],
             corrections=[correction(1, what=text, how=text, cause=text)])
    env.build()
    shown = " ".join(text.split())
    row = table(env.track, split_row, COLUMNS)[0]
    assert [row[name] for name in ("Task type", "Baseline", "How found", "Eval result", "Harness issues")] == [shown] * 5
    claim = table(env.claims, split_row, CLAIM_COLUMNS)[0]
    assert [claim[name] for name in ("What was wrong", "How found", "Cause")] == [shown] * 3


@pytest.mark.parametrize("found, cell", [
    ({"fault": "none"}, "none"),
    ({"fault": None}, "unknown"),
    ({"fault": "wrong", "heading": "A | B"}, "rules/a.md, A | B: wrong"),
])
def test_the_instruction_of_a_claim(env, split_row, found, cell):
    env.task(corrections=[correction(1, cause=None, **found)])
    env.build()
    claim = table(env.claims, split_row, CLAIM_COLUMNS)[0]
    assert (claim["Instruction"], claim["Cause"], claim["Verdict on context"]) == (cell, "unknown", "unknown")


def test_only_corrections_with_an_unsupported_claim_are_caught_claims(env, split_row):
    env.task(corrections=[correction(0), correction(None), correction(1), correction(3)])
    env.build()
    assert [row["Claims"] for row in table(env.claims, split_row, CLAIM_COLUMNS)] == ["1", "3"]


def test_the_last_outcome_counts(env, split_row):
    env.task(outcomes=[outcome(date="2026-12-04", issues="first"), outcome(date="2026-12-07", issues="second")])
    env.build()
    row = table(env.track, split_row, COLUMNS)[0]
    assert (row["Date"], row["Harness issues"]) == ("2026-12-07", "second")


@pytest.mark.parametrize("version", ["0.1", "0.2"])
def test_older_tasks_are_left_out(env, split_row, version):
    env.old_task(OTHER, version)
    env.task()
    env.build()
    assert [row["Task ID"] for row in table(env.track, split_row, COLUMNS)] == [TASK]
    assert OTHER not in env.track.read_text(encoding="utf-8")


def test_a_refused_task_and_a_task_without_an_outcome(env, split_row):
    env.task()
    env.task(OTHER, outcomes=[], corrections=[correction(1)])
    env.refused(THIRD, "bad | bundle", number=2)
    done = env.build(code=1)
    assert [row["Task ID"] for row in table(env.track, split_row, COLUMNS)] == [TASK]
    assert [row["Task ID"] for row in table(env.claims, split_row, CLAIM_COLUMNS)] == [OTHER]
    assert not_built(env) == [f"- {OTHER}, delivery 1: no outcome in this delivery",
                              f"- {THIRD}, delivery 2: bad | bundle"]
    assert "1 refused task" in done.stdout


def test_a_task_without_an_outcome_alone_exits_0(env):
    env.task(outcomes=[])
    env.build()


# ---------------------------------------------------------------------------
# Order
# ---------------------------------------------------------------------------

def ids(env, split_row):
    return [row["Task ID"] for row in table(env.track, split_row, COLUMNS)]


def test_rows_are_ordered_by_the_export_time_then_the_task_id(env, split_row):
    env.task(THIRD, exported_at="2026-12-10T10:00:00Z", corrections=[correction(1)])
    env.task(OTHER, exported_at="2026-12-10T10:00:00Z", corrections=[correction(1)])
    env.task(TASK, exported_at="2026-12-11T10:00:00Z", corrections=[correction(1)])
    env.build()
    assert ids(env, split_row) == [OTHER, THIRD, TASK]
    assert [row["Task ID"] for row in table(env.claims, split_row, CLAIM_COLUMNS)] == [OTHER, THIRD, TASK]


def test_a_task_exported_late_comes_last(env, split_row):
    env.task(OTHER, exported_at="2026-12-08T10:00:00Z")
    env.build()
    env.task(TASK, exported_at="2026-12-20T10:00:00Z")
    env.build()
    assert ids(env, split_row) == [OTHER, TASK]


def test_a_corrected_delivery_keeps_the_place_of_delivery_1(env, split_row):
    env.task(TASK, exported_at="2026-12-07T10:00:00Z")
    env.task(OTHER, exported_at="2026-12-08T10:00:00Z")
    env.build()
    env.task(TASK, number=2, outcomes=[outcome(issues="corrected")])
    env.build()
    assert ids(env, split_row) == [TASK, OTHER]
    assert table(env.track, split_row, COLUMNS)[0]["Harness issues"] == "corrected"


# ---------------------------------------------------------------------------
# Stops: exit 2, both files unchanged
# ---------------------------------------------------------------------------

def edit_events(env, change, task_id=TASK, number=1):
    path = env.delivery(task_id, number) / "events.jsonl"
    events = [json.loads(line) for line in path.read_text(encoding="utf-8").split("\n") if line]
    path.write_text("".join(json.dumps(e) + "\n" for e in change(events)), encoding="utf-8")


def drop(event_id):
    return lambda events: [e for e in events if e["event_id"] != event_id]


def spoil(event_id):
    def change(events):
        for found in events:
            if found["event_id"] == event_id:
                found["data"]["extra"] = SECRET
        return events
    return change


def edit_results(env, change):
    results = json.loads(env.results_path.read_text(encoding="utf-8"))
    change(results)
    env.results_path.write_text(json.dumps(results), encoding="utf-8")


STOPS = {
    "no results": (lambda env: env.results_path.unlink(), "is missing or cannot be read"),
    "not JSON": (lambda env: env.results_path.write_text(SECRET, encoding="utf-8"), "is not valid JSON"),
    "NaN": (lambda env: env.results_path.write_text("NaN", encoding="utf-8"), "is not valid JSON"),
    "schema": (lambda env: edit_results(env, lambda r: r["tasks"][0].update(extra=SECRET)),
               f"{TASK}: tasks/0: failed 'additionalProperties'"),
    "no delivery": (lambda env: remove_tree(env.delivery(TASK)), f"{TASK}: manifest.json of delivery 1 is missing"),
    "no events": (lambda env: (env.delivery(TASK) / "events.jsonl").unlink(), f"{TASK}: events.jsonl of delivery 1"),
    "manifest": (lambda env: (env.delivery(TASK) / "manifest.json").write_text("{}", encoding="utf-8"),
                 f"{TASK}: manifest.json of delivery 1 does not have the sha256"),
    "gate gone": (lambda env: edit_events(env, drop(f"{TASK}-gate-1")),
                  f"{TASK}: an event_id of the results is not in delivery 1"),
    "bad correction": (lambda env: edit_events(env, spoil(f"{TASK}-correction-1")),
                       f"{TASK}: the correction event is not valid trace 0.3"),
    "bad outcome": (lambda env: edit_events(env, spoil(f"{TASK}-outcome-1")),
                    f"{TASK}: the outcome event is not valid trace 0.3"),
    "bad task_opened": (lambda env: edit_events(env, spoil(f"{TASK}-opened")),
                        f"{TASK}: the task_opened event is not valid trace 0.3"),
    "no task_opened": (lambda env: edit_events(env, drop(f"{TASK}-opened")), "has no task_opened event"),
}


@pytest.mark.parametrize("name", STOPS)
def test_a_stop_changes_neither_file(env, name):
    change, reason = STOPS[name]
    env.task(corrections=[correction(1, what=SECRET)], outcomes=[outcome(issues=SECRET)])
    env.build()
    before = files(env)
    change(env)
    done = env.run()
    assert done.returncode == 2, done.stdout
    assert reason in done.stderr
    assert SECRET not in done.stderr
    assert files(env) == before


def test_a_stop_for_the_second_task_writes_nothing(env):
    env.task()
    env.task(OTHER)
    env.write()
    remove_tree(env.delivery(OTHER))
    done = env.run()
    assert done.returncode == 2
    assert OTHER in done.stderr
    assert files(env) == {}


def test_a_missing_delivery_1_stops(env):
    env.task(number=2)
    env.write()
    remove_tree(env.delivery(TASK, 1))
    done = env.run()
    assert done.returncode == 2
    assert "manifest.json of delivery 1 is missing" in done.stderr


def test_no_exchange(env, monkeypatch):
    monkeypatch.delenv("HARNESS_EXCHANGE_DIR", raising=False)
    remove_tree(env.exchange)
    done = env.run()
    assert done.returncode == 2
    assert "exchange folder" in done.stderr


# ---------------------------------------------------------------------------
# Warnings and reruns
# ---------------------------------------------------------------------------

def test_a_newer_delivery_and_an_uncovered_task_are_warned_about(env):
    env.task()
    (env.exchange / "traces" / TASK / "2").mkdir()
    (env.exchange / "traces" / OTHER / "1").mkdir(parents=True)
    (env.exchange / "traces" / THIRD / ".partial-x").mkdir(parents=True)
    done = env.build()
    assert f"warning: {TASK}: delivery 2 is newer than delivery 1" in done.stderr
    assert f"warning: {OTHER}: has a delivery but is not in the results" in done.stderr
    assert done.stderr.count("run `exchange` in harness-evals again") == 2
    assert THIRD not in done.stderr


def test_a_rerun_changes_nothing(env):
    full_task(env)
    env.build()
    before = files(env)
    assert env.run().returncode == 0
    assert files(env) == before
    assert sorted(before) == ["CAUGHT_CLAIMS_BUILT.md", "TRACK_RECORD_BUILT.md"]


# ---------------------------------------------------------------------------
# Read by check_revisit_due.py
# ---------------------------------------------------------------------------

def test_the_due_check_reads_what_is_built(env):
    env.task(hops=[hop(subagents=2)], outcomes=[outcome(result="preferred: harness | x", issues="a \\| b")],
             corrections=[correction(1)])
    env.task(OTHER, outcomes=[outcome(result="declined")])
    env.task(THIRD, outcomes=[])
    env.refused("2026-12-04-refused-task", "a hop has no brief")
    env.build(code=1)
    (env.repo / "logs" / "TRACK_RECORD.md").write_text(
        "| Date | Worker chain | Eval result |\n|---|---|---|\n| 2026-12-01 | content | n/a |\n", encoding="utf-8")
    topic = env.repo / "output" / "intermediate_outputs" / "topic_x"
    topic.mkdir(parents=True)
    for task_id in (TASK, THIRD, "2026-12-04-refused-task"):
        line = json.dumps(event("outcome", task_id, f"{task_id}-live"))
        (topic / f"trace_live_{task_id}.jsonl").write_text(line + "\n", encoding="utf-8")

    done = env.run(CHECK)
    assert done.returncode == 0, done.stderr
    assert "(3 now; " in done.stdout
    assert "subagent entries since the last revisit: 1 of 3\n" in done.stdout
    assert "evals scored: developer 1\n" in done.stdout
    assert "fetch_budget: 0 misses in 1 scorable hop\n" in done.stdout
    assert "corrections that name no instruction, counted for none: 1\n" in done.stdout
    assert "tasks the results refused, not counted: 1\n" in done.stdout
    assert "eval offer due for an eligible task: content\n" in done.stdout
    assert f"closed task without a row: {THIRD}: no outcome in this delivery\n" in done.stdout
    assert "closed task without a row: 2026-12-04-refused-task: a hop has no brief\n" in done.stdout
    assert f"row: {TASK}" not in done.stdout
    assert "no built log" not in done.stdout
