"""Tests for scripts/export_trace.py: merge, artifacts, cleaning and leftover check, the
orchestrator cross-check, the orchestrator sessions, the checks across a task, the dry run, the
manifest, the bundle layout and the delivery to the exchange folder.

Everything runs in tmp_path: a fake repo root with a copy of the schema, hand-built trace
files and cut-down orchestrator transcripts with placeholder text. git_state is replaced by
a fake. The fixtures follow the shape of a real task (a reconstructed task_opened, a
rule_change and gates in the live file; brief, hop_run, hop_steps and hop_result per hop in
the rebuilt file) without any of its text."""
import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path

import pytest

pytest.importorskip("jsonschema.validators")

SCRIPT_DIR = Path(__file__).resolve().parent.parent
SCHEMA = SCRIPT_DIR.parent / "contracts" / "trace.v0.3.schema.json"
TASK = "2026-12-09-example-task"
TOPIC = "topic_x"
SECRET = "SECRET-PROMPT-4b2d"
NAME = "Globex"
S1 = "11111111-1111-4111-8111-111111111111"
S2 = "22222222-2222-4222-8222-222222222222"
S3 = "33333333-3333-4333-8333-333333333333"


@pytest.fixture(autouse=True)
def no_exchange_variable(monkeypatch):
    monkeypatch.delenv("HARNESS_EXCHANGE_DIR", raising=False)


@pytest.fixture
def et(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT_DIR))
    import export_trace
    import trace_event

    monkeypatch.setattr(trace_event, "git_state", lambda repo_root: ("abc123", True))
    return export_trace


@pytest.fixture
def te(et):
    import trace_event

    return trace_event


@pytest.fixture
def summary(et):
    import summarize_transcripts

    return summarize_transcripts


def write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in rows), encoding="utf-8")
    return path


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Env:
    def __init__(self, tmp_path, te, summary):
        self.te, self.summary = te, summary
        self.tmp = tmp_path
        self.repo = tmp_path / "repo"
        (self.repo / "contracts").mkdir(parents=True)
        (self.repo / "contracts" / SCHEMA.name).write_bytes(SCHEMA.read_bytes())
        (self.repo / "logs").mkdir()
        self.denylist = self.repo / "logs" / "trace_denylist.txt"
        self.denylist.write_text(f"# local\n{NAME}\n", encoding="utf-8")
        self.topic_dir = self.repo / "output" / "intermediate_outputs" / TOPIC
        self.topic_dir.mkdir(parents=True)
        self.live = self.topic_dir / f"trace_live_{TASK}.jsonl"
        self.rebuilt = self.topic_dir / f"trace_rebuilt_{TASK}.jsonl"
        self.exchange = tmp_path / "exchange"
        self.exchange.mkdir()
        self.task_dir = self.exchange / "traces" / TASK
        self.projects = tmp_path / "projects"
        self._n = 0

    # events -----------------------------------------------------------------

    def event(self, name, data, ts, hop=None, fidelity="recorded", event_id=None, source="orchestrator"):
        self._n += 1
        event = self.te.header(name, task_id=TASK, hop=hop, mode="coordinator", source=source,
                               fidelity=fidelity, ts=ts, commit="c0ffee", dirty=True,
                               event_id=event_id or f"id-{self._n}")
        event["data"] = data
        return event

    def task_opened(self, ts="2026-12-09T09:00:00Z"):
        return self.event("task_opened", {
            "goal": "g", "consumer": "c", "task_type": "t", "topic": TOPIC, "baseline": None,
            "baseline_estimate_min": None, "planned_chain": ["developer"], "eval_sampled": None,
        }, ts, fidelity="reconstructed")

    def gate(self, ts, decision="approved", hop=None, note=None, event_id=None):
        return self.event("gate", {"gate": "g", "decision": decision, "note": note}, ts, hop=hop,
                          event_id=event_id, source="owner")

    def rule_change(self, ts):
        return self.event("rule_change", {"files": ["workers/x.md"], "commit": None,
                                          "worker_updates_entry": None, "triggered_by_event": None}, ts)

    def ref(self, rel, content=None):
        path = self.repo / rel
        if content is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        return {"path": rel, "sha256": sha(path.read_bytes() if content is None else content)}

    def brief(self, hop, ts, brief_ref, output_ref=None):
        return self.event("brief", {
            "worker": "developer", "brief_ref": brief_ref, "fetch_budget": 2, "approved_urls": [],
            "output_ref": output_ref, "required_sections": ["A"], "unverified_claims_flagged": None,
        }, ts, hop=hop, source="coordinator")

    def hop_run(self, hop, ts):
        return self.event("hop_run", self.summary.empty_data([], []), ts, hop=hop,
                          fidelity="reconstructed", source="transcript")

    def hop_steps(self, hop, ts):
        """The step list of a hop whose session is not known."""
        return self.event("hop_steps", {
            "complete": False, "incomplete_reasons": ["session_not_known"], "step_count": 0, "not_fully_known_count": 0,
            "session_ids": [], "missing_session_ids": [], "watched_folders": None, "steps": [],
        }, ts, hop=hop, source="transcript", fidelity="reconstructed")

    def hop_result(self, hop, ts, deliverable_ref=None):
        return self.event("hop_result", {
            "deliverable_ref": deliverable_ref, "sections_present": ["A"], "sections_missing": [],
            "self_critique_ref": None, "gaps": [], "acceptance": "pass", "validator": "v", "grounding": None,
            "checks": [],
        }, ts, hop=hop, source="check")

    def hop(self, hop, ts, brief_ref=None, report_ref=None):
        """The four events of a hop whose session is not known."""
        return [self.brief(hop, ts, brief_ref or self.ref("out/brief.md", b"Brief\n"), report_ref),
                self.hop_run(hop, ts), self.hop_steps(hop, ts), self.hop_result(hop, ts, report_ref)]

    def session_hop(self, hop, sessions, checks=()):
        """The four events of a hop with these sessions: {session id: transcript rows}."""
        import hop_close

        folder = self.tmp / "worker"
        for session_id, rows in sessions.items():
            write_jsonl(folder / f"{session_id}.jsonl", rows)
        run = hop_close.read_sessions(list(sessions), [folder], self.repo)
        events = self.hop(hop, "2026-12-09T09:30:00Z")
        events[1].update(data=run.figures, fidelity="recorded")
        events[2].update(data=run.step_list, fidelity="recorded")
        events[3]["data"]["checks"] = list(checks)
        return events

    def correction(self, ts, before_ref=None, **places):
        return self.event("correction", {"what_was_wrong": "w", "how_found": "h", "unsupported_claims_fixed": None,
                                         "deliverable_faults_fixed": None, "process_errors_fixed": None,
                                         "before_ref": before_ref, "after_ref": None, "cause": None,
                                         "fault_at": None, "needed_info_at": None, "instruction": None,
                                         "instruction_fault": None, "context_verdict": None, **places}, ts)

    def write(self, live=None, rebuilt=None):
        if live is not None:
            write_jsonl(self.live, live)
        if rebuilt is not None:
            write_jsonl(self.rebuilt, rebuilt)

    # bundle -----------------------------------------------------------------

    @property
    def bundle(self):
        """The task's latest delivery, or where its first one would be."""
        entries = self.task_dir.iterdir() if self.task_dir.is_dir() else []
        numbers = [int(p.name) for p in entries if re.fullmatch("[1-9][0-9]*", p.name) and p.is_dir()]
        return self.task_dir / str(max(numbers, default=1))

    def delivered(self):
        """The names in the task's folder of the exchange."""
        return sorted(p.name for p in self.task_dir.iterdir()) if self.task_dir.is_dir() else []

    def events(self):
        return [json.loads(line) for line in (self.bundle / "events.jsonl").read_text(encoding="utf-8").splitlines()]

    def manifest(self):
        return json.loads((self.bundle / "manifest.json").read_text(encoding="utf-8"))

    def bundle_text(self):
        return "\n".join(p.read_text(encoding="utf-8") for p in sorted(self.bundle.rglob("*")) if p.is_file())


@pytest.fixture
def env(tmp_path, te, summary):
    return Env(tmp_path, te, summary)


@pytest.fixture
def run(et, env, capsys):
    def call(*extra, task=TASK, topic=TOPIC, exchange=env.exchange):
        argv = ["--topic", topic, "--task-id", task, "--repo-root", str(env.repo),
                "--projects-root", str(env.projects)]
        if exchange is not None:
            argv += ["--exchange", str(exchange)]
        argv += map(str, extra)
        with pytest.raises(SystemExit) as info:
            et.main(argv)
        out = capsys.readouterr()
        return info.value.code, out.out, out.err

    return call


def validator():
    from jsonschema.validators import Draft202012Validator

    return Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))


def real_shaped(env):
    """Live: reconstructed task_opened, a rule_change, three task-level gates.
    Rebuilt: brief, hop_run and hop_steps (both reconstructed) and hop_result for hops 1-3."""
    live = [env.task_opened("2026-12-02T00:00:00Z"), env.rule_change("2026-12-10T02:09:36Z"),
            env.gate("2026-12-10T02:09:42Z"), env.gate("2026-12-10T02:13:39Z"),
            env.gate("2026-12-10T02:16:43Z")]
    rebuilt = []
    for hop, (brief_ts, run_ts) in enumerate([("2026-12-02T00:24:22Z", "2026-12-10T02:06:18Z"),
                                               ("2026-12-10T01:11:48Z", "2026-12-10T01:17:23.777Z"),
                                               ("2026-12-10T01:48:42Z", "2026-12-10T02:02:53.880Z")], start=1):
        brief_ref = env.ref(f"output/intermediate_outputs/{TOPIC}/brief_hop_{hop}.md", f"Brief {hop}\n".encode())
        report_ref = env.ref(f"output/intermediate_outputs/{TOPIC}/report_{hop}.md", f"Report {hop}\n".encode())
        rebuilt += [env.brief(hop, brief_ts, brief_ref, report_ref), env.hop_run(hop, run_ts), env.hop_steps(hop, run_ts),
                    env.hop_result(hop, "2026-12-10T02:06:18Z", report_ref)]
    env.write(live, rebuilt)
    return live, rebuilt


# ---------------------------------------------------------------------------
# Merge and order
# ---------------------------------------------------------------------------

def test_real_shaped_task_exports_every_event_in_time_order(run, env):
    live, rebuilt = real_shaped(env)
    code, out, err = run()
    assert code == 0, err
    events = env.events()
    assert len(events) == len(live) + len(rebuilt) == 17
    stamps = [e["ts"] for e in events]
    assert events[0]["event"] == "task_opened"
    assert [e["event"] for e in events[1:4]] == ["brief", "brief", "hop_run"]
    assert events[-1]["event"] == "gate" and events[-1]["ts"] == "2026-12-10T02:16:43Z"
    assert stamps.index("2026-12-10T01:17:23.777Z") < stamps.index("2026-12-10T01:48:42Z")
    for event in events:
        assert list(validator().iter_errors(event)) == []
    manifest = env.manifest()
    assert manifest["event_count"] == 17
    assert manifest["events_by_type"] == {"brief": 3, "gate": 3, "hop_result": 3, "hop_run": 3, "hop_steps": 3,
                                          "rule_change": 1, "task_opened": 1}
    assert manifest["sources"] == {"trace_live": 5, "trace_rebuilt": 12}
    assert {a["status"] for a in manifest["artifacts"]} == {"exported"}
    assert len(manifest["artifacts"]) == 6
    assert "exported 17 event(s)" in out and "cross-check: not run" in out


def test_a_correction_and_an_outcome_of_v0_3_are_exported_as_recorded(run, env):
    instruction = {"path": "workers/developer/CLAUDE.md", "heading": "Grounding Protocol"}
    outcome = {"date": "2026-12-09", "error_cost": None, "used_as_deliverable": "yes",
               "eval_result": "n/a", "harness_issues": "none"}
    env.write([env.correction("2026-12-09T10:00:00Z", instruction=instruction,
                              instruction_fault="not_followed", context_verdict="possible"),
               env.event("outcome", outcome, "2026-12-09T11:00:00Z", source="owner")])
    code, _, err = run()
    assert code == 0, err
    correction, closed = env.events()
    assert correction["data"]["instruction"] == instruction
    assert correction["data"]["instruction_fault"] == "not_followed"
    assert correction["data"]["context_verdict"] == "possible"
    assert closed["data"] == outcome
    assert env.manifest()["schema_version"] == "0.3"
    for event in (correction, closed):
        assert list(validator().iter_errors(event)) == []


def test_same_ts_orders_by_hop_then_file_then_line(run, env):
    ts = "2026-12-09T10:00:00Z"
    live = [env.gate(ts, hop=2, event_id="live-hop2"), env.gate(ts, hop=1, event_id="live-hop1"),
            env.gate(ts, event_id="live-task")]
    rebuilt = env.hop(1, ts)
    for event in rebuilt:
        event["event_id"] = f"rebuilt-{event['event']}"
    env.write(live, rebuilt)
    assert run()[0] == 0
    assert [e["event_id"] for e in env.events()] == [
        "live-task", "live-hop1", "rebuilt-brief", "rebuilt-hop_run", "rebuilt-hop_steps", "rebuilt-hop_result",
        "live-hop2"]


def test_fractional_and_whole_second_times_sort_as_times(run, env):
    env.write([env.gate("2026-12-09T10:00:01Z", event_id="late"),
               env.gate("2026-12-09T10:00:00.900Z", event_id="early")])
    assert run()[0] == 0
    assert [e["event_id"] for e in env.events()] == ["early", "late"]


def test_identical_duplicate_is_kept_once(run, env):
    gate = env.gate("2026-12-09T10:00:00Z", event_id="same")
    env.write([gate], [gate])
    code, _, err = run()
    assert code == 0 and "kept once" in err
    assert [e["event_id"] for e in env.events()] == ["same"]
    assert env.manifest()["sources"] == {"trace_live": 1, "trace_rebuilt": 1}


def test_same_event_id_with_different_content_stops(run, env):
    env.write([env.gate("2026-12-09T10:00:00Z", event_id="same")],
              [env.gate("2026-12-09T10:00:00Z", decision="rejected", event_id="same")])
    code, _, err = run()
    assert code == 2 and "event_id same" in err
    assert "trace_live line 1" in err and "trace_rebuilt line 1" in err
    assert not env.bundle.exists()


def test_invalid_event_stops_with_path_and_keyword(run, env):
    bad = env.gate("2026-12-09T10:00:00Z", decision="maybe")
    env.write([bad])
    code, _, err = run()
    assert code == 2 and "trace_live line 1: data/decision: failed 'enum'" in err
    assert not env.bundle.exists()


def test_event_of_another_task_stops(run, env):
    other = env.gate("2026-12-09T10:00:00Z")
    other["task_id"] = "2026-12-09-other-task"
    env.write([other])
    code, _, err = run()
    assert code == 2 and "task_id is not" in err


def test_line_that_is_not_json_stops(run, env):
    env.write([env.gate("2026-12-09T10:00:00Z"), "{not json"])
    code, _, err = run()
    assert code == 2 and "trace_live line 2 is not JSON" in err


def test_no_trace_file_stops(run, env):
    code, _, err = run()
    assert code == 2 and "no trace file" in err


def test_empty_trace_files_stop(run, env):
    env.write([], [])
    code, _, err = run()
    assert code == 2 and "no event" in err


def test_one_missing_file_is_skipped(run, env):
    env.write(rebuilt=env.hop(1, "2026-12-09T10:00:00Z"))
    code, _, err = run()
    assert code == 0 and "trace_live: no file" in err
    assert env.manifest()["sources"] == {"trace_live": None, "trace_rebuilt": 4}


@pytest.mark.parametrize("name", ["brief", "hop_run", "hop_steps", "hop_result"])
@pytest.mark.parametrize("count", [0, 2])
def test_a_hop_needs_each_of_its_events_exactly_once(run, env, name, count):
    events = env.hop(1, "2026-12-09T10:00:00Z") + env.hop(2, "2026-12-09T11:00:00Z")
    (event,) = [e for e in events if e["event"] == name and e["hop"] == 2]
    events.remove(event)
    env.write(rebuilt=events + [{**event, "event_id": f"other-{n}"} for n in range(count)])
    code, _, err = run()
    assert code == 2 and f"hop 2 has {count} {name}. Run hop_close.py" in err and "hop 1 has" not in err
    assert not env.bundle.exists()


def test_an_event_of_another_schema_version_is_named_as_the_cause(run, env):
    env.write([env.gate("2026-12-09T10:00:00Z"), {**env.gate("2026-12-09T10:00:01Z"), "schema_version": "0.1"}])
    code, _, err = run()
    assert code == 2 and "trace_live line 2: schema_version is not 0.3" in err
    assert "1 of them events of another schema version than 0.3" in err and "failed 'const'" not in err
    assert not env.bundle.exists()


def test_a_step_list_is_exported_with_its_urls(run, env):
    env.write(rebuilt=env.session_hop(1, {S1: fetch_rows(url="https://example.org/a?q=1")}))
    code, _, err = run()
    assert code == 0, err
    (event,) = [e for e in env.events() if e["event"] == "hop_steps"]
    assert event["data"]["steps"][0]["target"] == "https://example.org/a?<redacted-query>"
    assert event["data"]["session_ids"] == [S1]


# ---------------------------------------------------------------------------
# Artifacts
# ---------------------------------------------------------------------------

def test_artifact_statuses(run, env):
    unchanged = env.ref("out/brief.md", b"Brief text\n")
    changed = env.ref("out/report.md", b"old\n")
    (env.repo / "out" / "report.md").write_bytes(b"new\n")
    missing = {"path": "out/gone.md", "sha256": "ab" * 32}
    redacted = {"path": "<redacted-path>", "sha256": "cd" * 32}
    outside = {"path": "../outside.md", "sha256": "ef" * 32}
    (env.tmp / "outside.md").write_bytes(b"x")
    binary = env.ref("out/blob.bin", b"\xff\xfe\x00")
    env.write([env.correction("2026-12-09T10:00:00Z", before_ref=missing),
               env.correction("2026-12-09T10:00:01Z", before_ref=redacted),
               env.correction("2026-12-09T10:00:02Z", before_ref=outside),
               env.correction("2026-12-09T10:00:03Z", before_ref=binary)],
              env.hop(1, "2026-12-09T09:00:00Z", unchanged, changed))
    code, out, err = run()
    assert code == 0, err
    by_path = {(a["path"], a["sha256"]): a for a in env.manifest()["artifacts"]}
    assert len(by_path) == 6, "a ref repeated in two events is listed once"
    assert by_path[("out/report.md", changed["sha256"])] == {
        "path": "out/report.md", "sha256": changed["sha256"], "status": "changed", "artifact": None}
    assert by_path[("out/gone.md", "ab" * 32)]["status"] == "missing"
    assert by_path[("<redacted-path>", "cd" * 32)]["status"] == "missing"
    assert by_path[("../outside.md", "ef" * 32)]["status"] == "missing"
    assert by_path[("out/blob.bin", binary["sha256"])]["status"] == "not_text"
    exported = by_path[("out/brief.md", unchanged["sha256"])]
    assert exported["status"] == "exported"
    assert exported["artifact"] == f"artifacts/{sha(b'Brief text' + bytes([10]))}"
    assert (env.bundle / exported["artifact"]).read_bytes() == b"Brief text\n"
    assert sorted(p.name for p in (env.bundle / "artifacts").iterdir()) == [exported["artifact"].split("/")[1]]
    assert "1 changed" in out and "1 exported" in out and "3 missing" in out and "1 not_text" in out


def test_artifact_is_cleaned_and_named_by_the_cleaned_hash(run, env):
    text = (f"Report for {NAME}.\nSee {env.repo}/out/a.md and /etc/hosts.\r\n"
            "Keep https://example.org/x and n/a.\n")
    brief = env.ref("out/brief.md", text.encode())
    env.write(rebuilt=env.hop(1, "2026-12-09T09:00:00Z", brief))
    assert run()[0] == 0
    (entry,) = env.manifest()["artifacts"]
    cleaned = (env.bundle / entry["artifact"]).read_bytes()
    assert cleaned == ("Report for <redacted-name>.\nSee out/a.md and <redacted-path>\r\n"
                       "Keep https://example.org/x and n/a.\n").encode()
    assert entry["artifact"] == f"artifacts/{sha(cleaned)}"
    assert entry["sha256"] == brief["sha256"], "the manifest keeps the ref's original sha256"


# ---------------------------------------------------------------------------
# Cleaning, denylist and leftover check
# ---------------------------------------------------------------------------

def test_events_are_cleaned(run, env):
    env.write([env.gate("2026-12-09T10:00:00Z", note=f"ok for {NAME}, see {env.repo}/x.md and /home/someone/y")])
    assert run()[0] == 0
    (event,) = env.events()
    assert event["data"]["note"] == "ok for <redacted-name>, see x.md and <redacted-path>"
    assert NAME not in env.bundle_text() and str(env.repo) not in env.bundle_text()


def test_missing_denylist_stops(run, env):
    env.denylist.unlink()
    env.write([env.gate("2026-12-09T10:00:00Z")])
    code, _, err = run()
    assert code == 2 and "denylist not found" in err
    assert not env.bundle.exists()


def test_empty_denylist_is_allowed(run, env):
    env.denylist.write_text("", encoding="utf-8")
    env.write([env.gate("2026-12-09T10:00:00Z")])
    assert run()[0] == 0
    assert env.manifest()["denylist"] == {"used": False, "entries": 0}


def test_denylist_option_and_manifest_never_names(run, env):
    other = env.tmp / "names.txt"
    other.write_text("Initech\nUmbrella\n", encoding="utf-8")
    env.write([env.gate("2026-12-09T10:00:00Z", note="for Initech")])
    assert run("--denylist", other)[0] == 0
    assert env.manifest()["denylist"] == {"used": True, "entries": 2}
    assert "Initech" not in env.bundle_text() and "Umbrella" not in env.bundle_text()


def test_leftover_absolute_path_stops_by_file_and_line_only(run, env):
    # A sibling of the repo root glued after a word is neither under the root nor a path the
    # cleaner can tell from a relative one; the repo-root check catches it.
    text = f"line one\nopen x{env.repo}-old/a.md {SECRET}\n"
    brief = env.ref("out/brief.md", text.encode())
    env.write(rebuilt=env.hop(1, "2026-12-09T09:00:00Z", brief))
    code, out, err = run()
    assert code == 2
    assert "leftover: artifacts/" in err and " line 2" in err
    assert SECRET not in out + err and str(env.repo) not in err
    assert not env.bundle.exists()


def test_file_urls_and_glued_paths_are_cleaned_and_exported(run, env):
    text = (f"See file://{env.repo}/out/a.md and file:///etc/hosts.\n"
            f"Glued x{env.repo}/out/b.md and x/~/notes.\n"
            "Keep https://example.org/x and out/c.md.\n")
    brief = env.ref("out/brief.md", text.encode())
    env.write(rebuilt=env.hop(1, "2026-12-09T09:00:00Z", brief))
    code, _, err = run()
    assert code == 0, err
    (entry,) = env.manifest()["artifacts"]
    assert (env.bundle / entry["artifact"]).read_bytes() == (
        "See out/a.md and <redacted-path>\n"
        "Glued x<redacted-path> and x/<redacted-path>\n"
        "Keep https://example.org/x and out/c.md.\n").encode()


def test_home_path_after_a_slash_is_cleaned_and_exported(run, env):
    brief = env.ref("out/brief.md", b"A URL may hold `/~/` or /~/notes.\n")
    env.write(rebuilt=env.hop(1, "2026-12-09T09:00:00Z", brief))
    code, _, err = run()
    assert code == 0, err
    (entry,) = env.manifest()["artifacts"]
    assert (env.bundle / entry["artifact"]).read_bytes() == (
        b"A URL may hold `/<redacted-path>` or /<redacted-path>\n")


def test_name_that_matches_a_fixed_value_stops_after_cleaning(run, env):
    env.denylist.write_text("gate\n", encoding="utf-8")
    env.write([env.gate("2026-12-09T10:00:00Z")])
    code, _, err = run()
    assert code == 2 and "invalid after cleaning" in err


@pytest.mark.parametrize("line, hit", [
    ("plain text", False),
    (f"for {NAME.lower()} only", True),
    ("see /etc/hosts", True),
    ("open ~/notes", True),
    ("<redacted-name>/reports/a.md", False),
    ("<redacted-path> and <redacted-name>", False),
    ("https://example.org/a and n/a and a/b", False),
    ("under /HOME-LIKE/me", True),
    ("x/home-like/me/repo", True),
    ("open file:///etc/hosts", True),
    ("x/~/notes", True),
    ("projects/-home-like-me-repo/a.jsonl", True),
    ("x/nonexistent-root-for-test/a", True),
    ("see profile:/x and file.md", True),
    ("see host:/Volumes/ClientName/data", True),
    ("see host:~/data/a", True),
    ("open vscode:///Volumes/Client/a now", True),
    ("open vscode://<redacted-path> now", False),
    ("a `/<redacted-path>` form", False),
    ("https://example.org/<redacted-path>", False),
    ("<redacted-path>/x", False),
    ("<redacted-name>/x", False),
    ("/<redacted-name>", False),
    ("<redacted-path> and /etc/hosts", True),
    ("<redacted-name> ~/notes", True),
])
def test_leftovers(et, line, hit):
    import clean_trace

    cleaner = clean_trace.Cleaner("/nonexistent-root-for-test", [NAME], home="/home-like/me")
    files = {"artifacts/f": f"first\n{line}\n".encode()}
    expected = [("artifacts/f", 2)] if hit else []
    assert et.leftovers(files, cleaner, ["/home-like/me"]) == expected


def test_leftover_path_is_the_cleaners_pattern(et):
    import clean_trace

    assert et.LEFTOVER_PATH is clean_trace.ABS_PATH


@pytest.mark.parametrize("path", ["/Users/me/a_b.c", "/home/x y/ü-1"])
def test_projects_folder_rule_matches_hop_close(et, path):
    import clean_trace
    import hop_close

    assert clean_trace.project_slug(path) == hop_close.slug(path)


def test_placeholder_word_in_denylist_does_not_trip_the_check(et):
    import clean_trace

    cleaner = clean_trace.Cleaner("/nonexistent-root-for-test", ["redacted"])
    assert et.leftovers({"a": b"<redacted-name> and <redacted-path>\n"}, cleaner, []) == []


# ---------------------------------------------------------------------------
# Manifest and bundle layout
# ---------------------------------------------------------------------------

def test_manifest_fields(run, env):
    env.write([env.gate("2026-12-09T10:00:00Z")])
    assert run()[0] == 0
    manifest = env.manifest()
    assert manifest["bundle_format"] == 1 and manifest["schema_version"] == "0.3"
    assert manifest["task_id"] == TASK and manifest["topic"] == TOPIC
    assert manifest["harness_commit"] == "abc123" and manifest["harness_dirty"] is True
    assert manifest["exported_at"].endswith("Z")
    assert manifest["denylist"] == {"used": True, "entries": 1}
    assert manifest["cross_check"] == {"ran": False, "sessions": [], "open_flags": [],
                                       "dismissed_flags": [], "unmatched_dismissals": 0}
    assert manifest["warnings"] == []
    assert sorted(p.name for p in env.bundle.iterdir()) == ["artifacts", "events.jsonl", "manifest.json"]


# ---------------------------------------------------------------------------
# Delivery to the exchange folder
# ---------------------------------------------------------------------------

def one_gate(env):
    env.write([env.gate("2026-12-09T10:00:00Z")])


def test_the_first_delivery_is_number_1(run, env):
    one_gate(env)
    code, out, err = run()
    assert code == 0, err
    assert f"exported 1 event(s) to traces/{TASK}/1" in out and str(env.exchange) not in out + err
    assert env.delivered() == ["1"]
    assert sorted(p.name for p in env.bundle.iterdir()) == ["artifacts", "events.jsonl", "manifest.json"]
    assert [p.name for p in env.exchange.iterdir()] == ["traces"]
    assert not (env.repo / "output" / "final_outputs").exists()


def test_a_delivery_stops_the_next_one_without_replace(run, env):
    one_gate(env)
    assert run()[0] == 0
    before = files_of(env.exchange)
    code, _, err = run()
    assert code == 2 and "--replace" in err
    assert files_of(env.exchange) == before and env.delivered() == ["1"]


def test_replace_adds_a_number_and_leaves_the_first_delivery(run, env):
    one_gate(env)
    assert run()[0] == 0
    first = files_of(env.task_dir / "1")
    code, out, err = run("--replace")
    assert code == 0, err
    assert f"traces/{TASK}/2" in out
    assert env.delivered() == ["1", "2"] and files_of(env.task_dir / "1") == first


def test_numbers_are_compared_as_numbers(run, env):
    one_gate(env)
    (env.task_dir / "9").mkdir(parents=True)
    for number in (10, 11):
        code, out, err = run("--replace")
        assert code == 0, err
        assert f"traces/{TASK}/{number}" in out
    assert env.delivered() == ["10", "11", "9"]


def test_the_highest_number_counts_across_a_gap(run, env):
    one_gate(env)
    for number in ("1", "5"):
        (env.task_dir / number).mkdir(parents=True)
    code, out, err = run("--replace")
    assert code == 0, err
    assert f"traces/{TASK}/6" in out and env.delivered() == ["1", "5", "6"]


def test_other_names_are_ignored(run, env):
    one_gate(env)
    for name in (".x", "01", "0", "2.replaced"):
        (env.task_dir / name).mkdir(parents=True)
    code, out, err = run()
    assert code == 0, err
    assert f"traces/{TASK}/1" in out


def test_a_file_named_by_a_number_counts(run, env):
    one_gate(env)
    env.task_dir.mkdir(parents=True)
    (env.task_dir / "3").write_text("x", encoding="utf-8")
    assert run()[0] == 2 and env.delivered() == ["3"]
    code, out, err = run("--replace")
    assert code == 0, err
    assert f"traces/{TASK}/4" in out and (env.task_dir / "3").read_text(encoding="utf-8") == "x"


@pytest.mark.parametrize("option", [None, ""])
def test_the_variable_names_the_exchange_without_the_option(run, env, monkeypatch, option):
    one_gate(env)
    monkeypatch.setenv("HARNESS_EXCHANGE_DIR", str(env.exchange))
    code, _, err = run(exchange=option)
    assert code == 0, err
    assert env.delivered() == ["1"]


def test_the_option_wins_over_the_variable(run, env, monkeypatch):
    one_gate(env)
    other = env.tmp / "other"
    other.mkdir()
    monkeypatch.setenv("HARNESS_EXCHANGE_DIR", str(other))
    code, _, err = run()
    assert code == 0, err
    assert env.delivered() == ["1"] and not list(other.iterdir())


@pytest.mark.parametrize("dry_run", [(), ("--dry-run",)])
@pytest.mark.parametrize("option, variable", [
    (None, None), ("", None), (None, ""), ("gone", None), (None, "gone"), ("a_file", None)])
def test_without_an_existing_exchange_folder_nothing_is_written(run, env, monkeypatch, option, variable, dry_run):
    one_gate(env)
    (env.tmp / "a_file").write_text("x", encoding="utf-8")
    place = lambda name: name and str(env.tmp / name)
    if variable is not None:
        monkeypatch.setenv("HARNESS_EXCHANGE_DIR", place(variable))
    before = sorted(env.tmp.rglob("*"))
    code, out, err = run(*dry_run, exchange=place(option))
    assert (code, out) == (2, "") and "exchange folder" in err
    assert sorted(env.tmp.rglob("*")) == before


def test_a_write_error_is_named_without_a_traceback(run, env, monkeypatch):
    one_gate(env)

    def refuse(path, data):
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(Path, "write_bytes", refuse)
    code, out, err = run()
    assert (code, out) == (2, "") and "PermissionError" in err
    assert "Traceback" not in err and str(env.exchange) not in err
    (left,) = env.delivered()
    assert left.startswith(".")


@pytest.mark.parametrize("kind", ["folder", "empty_folder", "file"])
def test_a_number_taken_in_the_meantime_is_not_overwritten(et, run, env, monkeypatch, kind):
    one_gate(env)
    env.task_dir.mkdir(parents=True)
    taken = env.task_dir / "1"
    if kind == "file":
        taken.write_text("theirs", encoding="utf-8")
    else:
        taken.mkdir()
    if kind == "folder":
        (taken / "manifest.json").write_text("theirs", encoding="utf-8")
    before = sorted(taken.rglob("*"))
    monkeypatch.setattr(et, "delivery_numbers", lambda exchange, task_id: [])
    code, _, err = run()
    assert code == 2 and "FileExistsError" in err
    assert sorted(taken.rglob("*")) == before
    if kind == "file":
        assert taken.read_text(encoding="utf-8") == "theirs"


@pytest.mark.parametrize("name, error", [("traces", "NotADirectoryError"), (f"traces/{TASK}", "NotADirectoryError")])
def test_a_file_where_a_folder_belongs_is_named(run, env, name, error):
    one_gate(env)
    path = env.exchange / name
    path.parent.mkdir(exist_ok=True)
    path.write_text("x", encoding="utf-8")
    code, _, err = run()
    assert code == 2 and error in err and path.read_text(encoding="utf-8") == "x"


def test_bad_ids_exit_2(run, env):
    assert run(task="example-task")[0] == 2
    assert run(topic="../x")[0] == 2


# ---------------------------------------------------------------------------
# Cross-check
# ---------------------------------------------------------------------------

def user(text, ts, **extra):
    return {"type": "user", "isSidechain": False, "timestamp": ts,
            "message": {"role": "user", "content": text}, **extra}


def assistant(text, ts, **extra):
    return {"type": "assistant", "isSidechain": False, "timestamp": ts,
            "message": {"id": "m", "role": "assistant", "content": [{"type": "text", "text": text}]}, **extra}


def tool_result(ts, tool_id="t"):
    return {"type": "user", "isSidechain": False, "timestamp": ts,
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_id, "content": SECRET}]}}


def tool_use(tool_id, name, ts, **extra):
    """An assistant line whose only block is a tool_use, as Claude Code writes one per line."""
    inputs = {"questions": [{"question": SECRET}]} if name == "AskUserQuestion" else {"command": SECRET}
    return {"type": "assistant", "isSidechain": False, "timestamp": ts,
            "message": {"id": "m", "role": "assistant", "type": "message", "stop_reason": "tool_use",
                        "content": [{"type": "tool_use", "id": tool_id, "name": name, "input": inputs}]},
            **extra}


def dialog_answer(tool_id, ts, **extra):
    """The owner's answer to an AskUserQuestion call, shaped like the real line: not isMeta, one
    tool_result block with string content, and a line-level toolUseResult with annotations,
    answers and questions."""
    return {"type": "user", "isSidechain": False, "timestamp": ts, "sourceToolAssistantUUID": "a-1",
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_id,
                                                     "content": SECRET}]},
            "toolUseResult": {"annotations": {}, "answers": {SECRET: SECRET}, "questions": [{"question": SECRET}]},
            **extra}


def fetch_rows(url="https://example.org/a", tool_id="toolu_f1", ended=True):
    """A session with one reply that fetches a page. Its last dated line is from 10:02:00.500."""
    call = tool_use(tool_id, "WebFetch", "2026-12-09T10:01:00.000Z")
    call["message"]["content"][0]["input"] = {"url": url, "prompt": SECRET}
    call["message"]["usage"] = {"input_tokens": 10, "output_tokens": 5}
    end = {"type": "cost-state", "totalCostUSD": 0.5, "totalDuration": 1000, "modelUsage": {}}
    return [user(f"Start {SECRET}.", "2026-12-09T10:00:00.000Z"), call,
            tool_result("2026-12-09T10:02:00.500Z", tool_id), *([end] if ended else [])]


def orchestrator_transcript(env, session_id=S1, rows=None, workdir=None):
    workdir = workdir or env.repo / "workers" / "orchestrator"
    workdir.mkdir(parents=True, exist_ok=True)
    import hop_close

    folder = env.projects / hop_close.slug(workdir.resolve())
    return write_jsonl(folder / f"{session_id}.jsonl", rows if rows is not None else transcript_rows())


def transcript_rows():
    """Line numbers: 1 prompt, 2 question, 3 answer (gate found), 4 question, 5 answer (no gate),
    6 statement, 7 correction words (none found), 8 statement, 9 tool result, 10 correction
    words (a revised gate found), 11 sidechain and 12 meta lines with correction words."""
    return [
        user(f"Start {SECRET}.", "2026-12-09T10:00:00.000Z"),
        assistant(f"{SECRET} Shall I proceed?", "2026-12-09T10:01:00.000Z"),
        user(f"yes {SECRET}", "2026-12-09T10:02:00.500Z"),
        assistant("Approve the brief? **", "2026-12-09T10:03:00.000Z"),
        user(f"ok {SECRET}", "2026-12-09T10:04:00.000Z"),
        assistant("Done.", "2026-12-09T10:05:00.000Z"),
        user(f"That is wrong {SECRET}", "2026-12-09T10:06:00.000Z"),
        assistant("Changed it.", "2026-12-09T10:07:00.000Z"),
        tool_result("2026-12-09T10:07:30.000Z"),
        user(f"Use the other one instead {SECRET}", "2026-12-09T10:08:00.000Z"),
        user("no, wrong", "2026-12-09T10:09:00.000Z", isSidechain=True),
        user("no, wrong", "2026-12-09T10:09:30.000Z", isMeta=True),
        assistant("Ok.", "2026-12-09T10:10:00.000Z"),
    ]


def live_for_cross_check(env):
    """A gate at the second of the line-3 prompt, and a revised gate after the line-10 prompt
    in another topic's live file. The line-5 prompt's gate comes after the next prompt."""
    env.write([env.task_opened(), env.gate("2026-12-09T10:02:00Z"), env.gate("2026-12-09T10:06:30Z")])
    write_jsonl(env.repo / "output" / "intermediate_outputs" / "other" / "trace_live_2026-12-08-other.jsonl",
                [env.gate("2026-12-09T10:08:05Z", decision="revised")])


def test_cross_check_flags_unmatched_prompts(run, env):
    live_for_cross_check(env)
    orchestrator_transcript(env)
    code, out, err = run("--orchestrator-session", S1)
    assert code == 0, err
    check = env.manifest()["cross_check"]
    assert check["ran"] is True and check["sessions"] == [S1]
    assert check["open_flags"] == [
        {"id": f"{S1}:5", "check": "gate", "ts": "2026-12-09T10:04:00Z"},
        {"id": f"{S1}:7", "check": "correction", "ts": "2026-12-09T10:06:00Z"},
    ]
    assert f"flag\t{S1}:5\tgate\t2026-12-09T10:04:00Z" in out
    assert "2 open flag(s), 0 dismissed" in out
    assert SECRET not in out + err + env.bundle_text()


def test_cross_check_reads_live_files_of_older_versions(run, env):
    live_for_cross_check(env)
    other = env.repo / "output" / "intermediate_outputs" / "other" / "trace_live_2026-12-08-other.jsonl"
    write_jsonl(other, [{**env.gate("2026-12-09T10:08:05Z", decision="revised"), "schema_version": "0.1"}])
    orchestrator_transcript(env)
    assert run("--orchestrator-session", S1)[0] == 0
    assert [flag["id"] for flag in env.manifest()["cross_check"]["open_flags"]] == [f"{S1}:5", f"{S1}:7"]


def test_dismissals(run, env):
    live_for_cross_check(env)
    orchestrator_transcript(env)
    (env.topic_dir / f"trace_dismissed_{TASK}.txt").write_text(
        f"# owner notes\n{S1}:7\tasked {NAME} by mail\n{S1}:99\n", encoding="utf-8")
    code, out, err = run("--orchestrator-session", S1)
    assert code == 0
    check = env.manifest()["cross_check"]
    assert [f["id"] for f in check["open_flags"]] == [f"{S1}:5"]
    assert check["dismissed_flags"] == [{"id": f"{S1}:7", "check": "correction", "ts": "2026-12-09T10:06:00Z",
                                         "reason": "asked <redacted-name> by mail"}]
    assert check["unmatched_dismissals"] == 1 and "match no flag" in err
    assert "1 open flag(s), 1 dismissed" in out


def test_correction_without_any_event_flags_and_gate_found_in_window(run, env):
    env.write([env.task_opened(), env.gate("2026-12-09T10:00:00Z")])
    orchestrator_transcript(env, rows=[
        assistant("Ready?", "2026-12-09T09:59:00.000Z"),
        user("go", "2026-12-09T10:00:00.250Z"),
        user("undo that", "2026-12-09T10:01:00.000Z"),
    ])
    assert run("--orchestrator-session", S1)[0] == 0
    assert env.manifest()["cross_check"]["open_flags"] == [
        {"id": f"{S1}:3", "check": "correction", "ts": "2026-12-09T10:01:00Z"}]


def test_prompt_without_timestamp_is_flagged(run, env):
    env.write([env.task_opened(), env.gate("2026-12-09T10:00:00Z")])
    row = user("go", None)
    del row["timestamp"]
    orchestrator_transcript(env, rows=[assistant("Ready?", "2026-12-09T09:59:00.000Z"), row])
    assert run("--orchestrator-session", S1)[0] == 0
    assert env.manifest()["cross_check"]["open_flags"] == [{"id": f"{S1}:2", "check": "gate", "ts": None}]


def dialog_rows():
    """Line numbers: 1 plain prompt, 2 statement, 3 dialog question, 4 answer (gate found),
    5 statement, 6 correction words (its event comes after the next answer), 7 dialog question,
    8 answer (no gate), 9-10 a Bash call and its result, 11-12 a sidechain dialog, 13 question,
    14 prompt (gate found), 15 statement."""
    return [
        user(f"Start {SECRET}.", "2026-12-09T10:00:00.000Z"),
        assistant("Let me ask.", "2026-12-09T10:01:00.000Z"),
        tool_use("toolu_q1", "AskUserQuestion", "2026-12-09T10:01:01.000Z"),
        dialog_answer("toolu_q1", "2026-12-09T10:02:00.500Z"),
        assistant("Done.", "2026-12-09T10:03:00.000Z"),
        user(f"Use the other one instead {SECRET}", "2026-12-09T10:04:00.000Z"),
        tool_use("toolu_q2", "AskUserQuestion", "2026-12-09T10:05:00.000Z"),
        dialog_answer("toolu_q2", "2026-12-09T10:05:30.000Z"),
        tool_use("toolu_b1", "Bash", "2026-12-09T10:06:30.000Z"),
        tool_result("2026-12-09T10:06:40.000Z", tool_id="toolu_b1"),
        tool_use("toolu_s1", "AskUserQuestion", "2026-12-09T10:07:00.000Z", isSidechain=True),
        dialog_answer("toolu_s1", "2026-12-09T10:07:10.000Z", isSidechain=True),
        assistant("Anything else?", "2026-12-09T10:07:30.000Z"),
        user(f"ok {SECRET}", "2026-12-09T10:08:00.000Z"),
        assistant("Ok.", "2026-12-09T10:09:00.000Z"),
    ]


def test_dialog_answers_need_a_gate_and_end_the_previous_window(run, env):
    # The correction at 10:06 falls after the line-8 answer, so it no longer counts for the
    # line-6 prompt; the gate at 10:08:30 is after the line-14 prompt, not in line 8's window.
    env.write([env.task_opened(), env.gate("2026-12-09T10:02:00Z"), env.correction("2026-12-09T10:06:00Z"),
               env.gate("2026-12-09T10:08:30Z")])
    orchestrator_transcript(env, rows=dialog_rows())
    code, out, err = run("--orchestrator-session", S1)
    assert code == 0, err
    assert env.manifest()["cross_check"]["open_flags"] == [
        {"id": f"{S1}:6", "check": "correction", "ts": "2026-12-09T10:04:00Z"},
        {"id": f"{S1}:8", "check": "gate", "ts": "2026-12-09T10:05:30Z"},
    ]
    assert SECRET not in out + err + env.bundle_text()


class Guarded(dict):
    """A dict that fails the test when one of the forbidden keys is read."""

    def __init__(self, data, forbidden):
        super().__init__(data)
        self.forbidden = forbidden

    def __getitem__(self, key):
        assert key not in self.forbidden, f"read {key}"
        return super().__getitem__(key)

    def get(self, key, default=None):
        assert key not in self.forbidden, f"read {key}"
        return super().get(key, default)


def test_dialog_answer_is_found_without_reading_the_answer(et):
    answer = dialog_answer("toolu_q1", "2026-12-09T10:02:00.500Z")
    answer["message"]["content"][0] = Guarded(answer["message"]["content"][0], ("content",))
    rows = [(1, tool_use("toolu_q1", "AskUserQuestion", "2026-12-09T10:01:00.000Z")),
            (2, Guarded(answer, ("toolUseResult",)))]
    prompts, _ = et.owner_prompts(rows)
    assert prompts == [{"line": 2, "ts": et.parse_ts("2026-12-09T10:02:00.500Z"),
                        "after_question": True, "correction_words": False}]


def test_is_dialog_answer(et):
    ids = {"toolu_q1"}
    assert et.is_dialog_answer(dialog_answer("toolu_q1", None), ids)
    assert not et.is_dialog_answer(dialog_answer("toolu_other", None), ids)
    assert not et.is_dialog_answer(dialog_answer("toolu_q1", None, isSidechain=True), ids)
    assert not et.is_dialog_answer(user("toolu_q1", None), ids)
    assert not et.is_dialog_answer(tool_use("toolu_q1", "AskUserQuestion", None), ids)
    assert et.dialog_tool_ids(tool_use("toolu_q1", "AskUserQuestion", None)) == ids
    assert et.dialog_tool_ids(tool_use("toolu_b1", "Bash", None)) == set()
    assert et.dialog_tool_ids(tool_use("toolu_q1", "AskUserQuestion", None, isSidechain=True)) == set()


def test_list_content_prompt_and_tool_result_blocks(et):
    assert et.owner_prompt_text({"type": "user", "message": {"content": [{"type": "text", "text": "a"},
                                                                         {"type": "image"}]}}) == "a"
    assert et.owner_prompt_text({"type": "user", "message": {"content": [{"type": "image"}]}}) == ""
    assert et.owner_prompt_text(tool_result("2026-12-09T10:00:00Z")) is None


@pytest.mark.parametrize("text, hit", [
    ("No.", True), ("that is WRONG", True), ("do it instead", True), ("please revise", True),
    ("fix the test", True), ("not what I meant", True), ("undo", True),
    ("I know", False), ("fixed already", False), ("not whatever", False), ("revised plan", False),
])
def test_correction_keywords_match_whole_words(et, text, hit):
    assert (et.CORRECTION_WORDS.search(text) is not None) is hit


def test_missing_session_stops(run, env):
    env.write([env.gate("2026-12-09T10:00:00Z")])
    orchestrator_transcript(env)
    code, _, err = run("--orchestrator-session", S2)
    assert code == 2 and f"session {S2}: no transcript" in err
    assert not env.bundle.exists()


def test_orchestrator_dir_override(run, env):
    live_for_cross_check(env)
    orchestrator_transcript(env, workdir=env.repo)
    assert run("--orchestrator-session", S1)[0] == 2
    assert run("--orchestrator-session", S1, "--orchestrator-dir", env.repo)[0] == 0


def test_transcripts_dir_override(run, env):
    live_for_cross_check(env)
    write_jsonl(env.tmp / "copied" / f"{S1}.jsonl", transcript_rows())
    assert run("--orchestrator-session", S1, "--transcripts-dir", env.tmp / "copied")[0] == 0
    assert len(env.manifest()["cross_check"]["open_flags"]) == 2


def test_bad_session_id_exits_2(run, env):
    assert run("--orchestrator-session", "../x")[0] == 2


def set_mtime(path, iso):
    moment = datetime.fromisoformat(iso).timestamp()
    os.utime(path, (moment, moment))


def test_list_candidates(et, env, capsys):
    inside = orchestrator_transcript(env, S1)
    outside = orchestrator_transcript(env, S2)
    set_mtime(inside, "2026-12-09T10:30:00+00:00")
    set_mtime(outside, "2026-12-09T13:00:00+00:00")
    with pytest.raises(SystemExit) as info:
        et.main(["--list-candidates", "--since", "2026-12-09T10:00:00Z", "--until", "2026-12-09T12:00:00Z",
                 "--projects-root", str(env.projects), "--repo-root", str(env.repo)])
    out = capsys.readouterr()
    assert info.value.code == 0
    lines = out.out.splitlines()
    assert lines[0] == "session_id\tmodified_utc\tsize_bytes\tmain_user_lines"
    assert lines[1:] == [f"{S1}\t2026-12-09T10:30:00Z\t{inside.stat().st_size}\t7"]
    assert SECRET not in out.out + out.err
    assert not (env.repo / "output" / "final_outputs").exists()


def test_list_candidates_needs_the_window(et, capsys):
    with pytest.raises(SystemExit) as info:
        et.main(["--list-candidates", "--since", "2026-12-09T10:00:00Z"])
    assert info.value.code == 2 and "--until" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Review fixes (2026-12-10)
# ---------------------------------------------------------------------------

LS = "\u2028"


def raw_line(value):
    """value as one JSON line, each escaped U+2028 written as the raw character."""
    return json.dumps(value).replace("\\u2028", LS)


def test_raw_line_separator_inside_a_json_string_stays_in_its_line(run, env):
    env.write([raw_line(env.gate("2026-12-09T10:00:00Z", note=f"a{LS}b")), env.gate("2026-12-09T10:01:00Z")])
    code, _, err = run()
    assert code == 0, err
    lines = (env.bundle / "events.jsonl").read_text(encoding="utf-8").split("\n")
    assert [json.loads(line)["data"]["note"] for line in lines if line] == [f"a{LS}b", None]


def test_transcript_and_live_readers_keep_a_raw_line_separator(et, tmp_path):
    transcript = write_jsonl(tmp_path / "s.jsonl", [raw_line({"type": "user", "x": f"a{LS}b"}), {"type": "user"}])
    assert et.read_transcript(transcript) == ([(1, {"type": "user", "x": f"a{LS}b"}), (2, {"type": "user"})], 0)
    live = tmp_path / "output" / "intermediate_outputs" / "t" / "trace_live_x.jsonl"
    write_jsonl(live, [raw_line({"event": "gate", "ts": "2026-12-09T10:00:00Z",
                                 "data": {"decision": "approved", "note": f"a{LS}b"}})])
    found, skipped = et.live_decisions(tmp_path)
    assert skipped == 0 and [(event, decision) for _, event, decision in found] == [("gate", "approved")]


def test_relative_repo_root_does_not_flag_relative_paths(et, env, capsys, monkeypatch):
    text = b"Write the report to ../../output/intermediate_outputs/x/report.md\n"
    orchestrator = env.repo / "workers" / "orchestrator"
    orchestrator.mkdir(parents=True)
    brief = env.ref("out/brief.md", text)
    env.write(rebuilt=env.hop(1, "2026-12-09T09:00:00Z", brief))
    monkeypatch.chdir(orchestrator)
    with pytest.raises(SystemExit) as info:
        et.main(["--topic", TOPIC, "--task-id", TASK, "--repo-root", "../..",
                 "--projects-root", str(env.projects), "--exchange", str(env.exchange)])
    err = capsys.readouterr().err
    assert info.value.code == 0, err
    (entry,) = env.manifest()["artifacts"]
    assert (env.bundle / entry["artifact"]).read_bytes() == text


# ---------------------------------------------------------------------------
# Review follow-ups (2026-12-14)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("fields, text, owner", [
    ({"origin": {"kind": "task-notification"}}, "done", False),
    ({"origin": {"kind": "human"}}, "<task-notification> is what I saw", True),
    ({}, "<task-notification>done</task-notification>", False),
    ({}, "done", True),
    ({"origin": {}}, "done", True),
    ({}, "Stop hook feedback:\nTrace check: 1 owner message(s)", False),
])
def test_owner_prompt_by_origin(et, fields, text, owner):
    assert et.owner_prompt_text(user(text, None, **fields)) == (text if owner else None)


def test_task_notification_is_not_cross_checked(run, env):
    env.write([env.task_opened(), env.gate("2026-12-09T10:03:00Z")])
    orchestrator_transcript(env, rows=[
        assistant("Ready?", "2026-12-09T10:00:00.000Z"),
        user("wrong", "2026-12-09T10:01:00.000Z", origin={"kind": "task-notification"}),
        user("go", "2026-12-09T10:02:00.000Z", origin={"kind": "human"}),
        assistant("Ok.", "2026-12-09T10:04:00.000Z"),
    ])
    assert run("--orchestrator-session", S1)[0] == 0
    assert env.manifest()["cross_check"]["open_flags"] == []


def test_unicode_line_breaks_are_escaped_and_other_text_is_kept(run, env):
    path = "out/caf\u00e9 a\u2028b\u2029c\x85d.md"
    env.write([env.correction("2026-12-09T10:00:00Z", before_ref={"path": path, "sha256": "ab" * 32})])
    code, _, err = run()
    assert code == 0, err
    for name in ("events.jsonl", "manifest.json"):
        text = (env.bundle / name).read_bytes().decode("utf-8")
        assert text.splitlines() == text.split("\n")[:-1], name
        assert "caf\u00e9 a\\u2028b\\u2029c\\u0085d.md" in text, name
    assert env.events()[0]["data"]["before_ref"]["path"] == path
    assert env.manifest()["artifacts"][0]["path"] == path


def test_leftover_check_sees_a_name_right_after_a_line_separator(et, run, env, monkeypatch):
    # The cleaner would redact the name, so it is switched off for the events.
    monkeypatch.setattr(et, "clean_events", lambda events, cleaner, validator: events)
    env.write([env.gate("2026-12-09T10:00:00Z", note=f"a{LS}{NAME}")])
    code, _, err = run()
    assert code == 2 and "leftover: events.jsonl line 1" in err
    assert not env.bundle.exists()


# ---------------------------------------------------------------------------
# Compaction (2026-12-16)
# ---------------------------------------------------------------------------

def compaction(ts, summary):
    """The three lines Claude Code writes at a compaction: the marker, a line of another type,
    and the summary as a user line without origin or isMeta."""
    return [{"type": "system", "subtype": "compact_boundary", "isSidechain": False, "timestamp": ts,
             "compactMetadata": {"trigger": "auto", "preTokens": 202730, "postTokens": 13752}},
            {"type": "data-flow-records"},
            user(summary, ts, isCompactSummary=True)]


def test_compaction_summary_is_never_a_prompt(et):
    assert et.prompt_text(user("wrong", None, isCompactSummary=True)) is None
    assert et.owner_prompt_text(user("wrong", None, isCompactSummary=True)) is None
    assert et.prompt_text(user("wrong", None, isCompactSummary=False)) == "wrong"


@pytest.mark.parametrize("gate_ts, flagged", [
    ("2026-12-09T10:05:30Z", []),
    (None, [{"id": f"{S1}:6", "check": "gate", "ts": "2026-12-09T10:05:00Z"}]),
])
def test_answer_after_a_compaction_is_matched_to_the_question_before_it(run, env, gate_ts, flagged):
    env.write([env.task_opened(), env.rule_change("2026-12-09T09:00:00Z")] + ([env.gate(gate_ts)] if gate_ts else []))
    orchestrator_transcript(env, rows=[
        user(f"Start {SECRET}.", "2026-12-09T10:00:00.000Z"),
        assistant("Shall I proceed?", "2026-12-09T10:01:00.000Z"),
        *compaction("2026-12-09T10:03:00.000Z", f"The owner said: that is wrong, fix it {SECRET}"),
        user("yes", "2026-12-09T10:05:00.000Z", origin={"kind": "human"}),
        assistant("Ok.", "2026-12-09T10:06:00.000Z"),
    ])
    code, out, err = run("--orchestrator-session", S1)
    assert code == 0, err
    assert env.manifest()["cross_check"]["open_flags"] == flagged
    assert SECRET not in out + err + env.bundle_text()


def test_dialog_answer_after_a_compaction_is_matched_to_its_question(et):
    rows = [tool_use("toolu_q1", "AskUserQuestion", "2026-12-09T10:01:00.000Z"),
            *compaction("2026-12-09T10:03:00.000Z", "no, wrong"),
            dialog_answer("toolu_q1", "2026-12-09T10:05:00.000Z")]
    prompts, _ = et.owner_prompts(list(enumerate(rows, start=1)))
    assert [(p["line"], p["after_question"]) for p in prompts] == [(5, True)]


# ---------------------------------------------------------------------------
# Orchestrator sessions (2026-12-16)
# ---------------------------------------------------------------------------

SESSION = ("--orchestrator-session", S1)


def session_runs(env):
    return [event for event in env.events() if event["event"] == "orchestrator_run"]


@pytest.mark.parametrize("option, window, peak", [(("--context-window", "1000"), 1000, 1.0), ((), None, None)])
def test_an_orchestrator_session_becomes_one_event_of_the_bundle(run, env, option, window, peak):
    env.write([{**env.task_opened(), "mode": "manual"}, env.gate("2026-12-09T10:01:00Z", event_id="before"),
               env.gate("2026-12-09T10:03:00Z", event_id="after")])
    before = env.live.read_bytes()
    orchestrator_transcript(env, rows=fetch_rows())
    code, out, err = run(*SESSION, *SESSION, *option)
    assert code == 0, err
    (event,) = session_runs(env)
    assert list(validator().iter_errors(event)) == []
    assert [e["event_id"] for e in env.events()][1:] == ["before", event["event_id"], "after"]
    assert (event["hop"], event["mode"], event["source"], event["fidelity"], event["ts"]) == (
        None, "manual", "transcript", "recorded", "2026-12-09T10:02:00.500Z")
    assert (event["harness_commit"], event["harness_dirty"]) == ("abc123", True)
    data = event["data"]
    assert (data["session_ids"], data["cost_usd"], data["tool_calls"]) == ([S1], 0.5, 1)
    assert (data["context"]["sessions"][0]["window_tokens"], data["peak_context_pct"]) == (window, peak)
    assert data["step_list"]["complete"] is True and data["step_list"]["steps"][0]["target"] == "https://example.org/a"
    manifest = env.manifest()
    assert manifest["event_count"] == 4 and manifest["events_by_type"]["orchestrator_run"] == 1
    assert manifest["cross_check"]["sessions"] == [S1] and manifest["warnings"] == []
    assert f"orchestrator session {S1}: step list complete" in out
    assert env.live.read_bytes() == before and not env.rebuilt.exists()
    assert SECRET not in out + err + env.bundle_text()
    assert run(*SESSION, "--replace")[0] == 0
    assert session_runs(env)[0]["event_id"] == event["event_id"]


def test_two_sessions_give_two_events(run, env):
    env.write([env.task_opened()])
    orchestrator_transcript(env, rows=fetch_rows())
    orchestrator_transcript(env, S2, rows=fetch_rows(tool_id="toolu_f2"))
    assert run(*SESSION, "--orchestrator-session", S2)[0] == 0
    assert [event["data"]["session_ids"] for event in session_runs(env)] == [[S1], [S2]]
    assert len({event["event_id"] for event in session_runs(env)}) == 2


def test_an_open_session_is_exported_with_a_warning(run, env):
    env.write([env.task_opened()])
    orchestrator_transcript(env, rows=fetch_rows(ended=False))
    code, out, err = run(*SESSION)
    assert code == 0 and f"warning: orchestrator session {S1} is still open" in err
    (text,) = env.manifest()["warnings"]
    assert "still open" in text and f"{S1}: step list not complete (session_open)" in out
    (event,) = session_runs(env)
    assert event["data"]["cost_usd"] is None and event["data"]["step_list"]["complete"] is False


@pytest.mark.parametrize("opened, archived", [("2026-12-09T11:00:00Z", "2026-12-09T12:00:00Z"),
                                              ("2026-12-09T09:00:00Z", "2026-12-09T10:01:00Z")])
def test_a_session_stays_between_task_opened_and_archived(run, env, opened, archived):
    env.write([env.task_opened(opened), env.event("archived", {"archive_path": "a", "reason": "r"}, archived)])
    orchestrator_transcript(env, rows=fetch_rows())
    assert run(*SESSION)[0] == 0
    assert [event["event"] for event in env.events()] == ["task_opened", "orchestrator_run", "archived"]


def test_sessions_outside_the_task_keep_their_order(et):
    def event(name, hour):
        return {"event": name, "ts": f"2026-12-09T{hour:02d}:00:00Z"}

    task = [event("task_opened", 10), event("gate", 12), event("archived", 14)]
    new = [event("last", 16), event("second", 9), event("first", 8), event("middle", 12), event("late", 15)]
    assert [e["event"] for e in et.insert_by_time(task, new)] == [
        "task_opened", "first", "second", "gate", "middle", "late", "last", "archived"]


@pytest.mark.parametrize("count", [0, 2])
def test_the_mode_needs_one_task_opened_event(run, env, count):
    env.write([env.gate("2026-12-09T10:00:00Z"), *[env.task_opened() for _ in range(count)]])
    orchestrator_transcript(env, rows=fetch_rows())
    code, _, err = run(*SESSION)
    assert code == 2 and f"the task has {count} task_opened events" in err
    assert not env.bundle.exists()


def test_a_session_without_a_time_stops(run, env):
    env.write([env.task_opened()])
    orchestrator_transcript(env, rows=[{"type": "cost-state"}])
    code, _, err = run(*SESSION)
    assert code == 2 and "no line with a readable time" in err


def test_a_session_event_in_a_trace_file_stops(run, env):
    env.write([env.task_opened()])
    orchestrator_transcript(env, rows=fetch_rows())
    assert run(*SESSION)[0] == 0
    env.write([env.task_opened(), *session_runs(env)])
    code, _, err = run("--replace")
    assert code == 2 and "trace_live line 2: an orchestrator_run event, which only the export makes" in err


def test_paths_are_named_by_the_hook_of_the_folder_the_session_was_started_in(run, env):
    """Also: pytest's files are one entry, without the user name."""
    lab, home = env.tmp / "lab", Path.home().name
    lab.mkdir()
    hook = {"type": "command", "command": "python3",
            "args": ["${CLAUDE_PROJECT_DIR}/../../scripts/capture_steps.py", "--root", "${CLAUDE_PROJECT_DIR}/../..",
                     "--root", str(lab)]}
    settings = env.repo / "workers" / "orchestrator" / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"hooks": {"PreToolUse": [{"hooks": [hook]}]}}), encoding="utf-8")
    added = [{"path": f"lab/pytest-of-{home}/pytest-{n}/a", "sha256": "ab" * 32} for n in range(3)]
    write_jsonl(env.repo / "logs" / "steps" / f"{S1}.jsonl", [
        {"tool_use_id": "toolu_b1", "result": "succeeded", "capture": "complete", "errors": [], "overlaps": [],
         "outside_sandbox": False, "watched_folders": [".", "lab"], "added": added, "changed": [], "deleted": [],
         "generated": [], "uncredited": []}])
    write = tool_use("toolu_w1", "Write", "2026-12-09T10:03:00.000Z")
    write["message"]["content"][0]["input"] = {"file_path": str(lab / "x.md"), "content": SECRET}
    env.write([env.task_opened()])
    orchestrator_transcript(env, rows=[
        tool_use("toolu_b1", "Bash", "2026-12-09T10:01:00.000Z"), tool_result("2026-12-09T10:02:00.000Z", "toolu_b1"),
        write, tool_result("2026-12-09T10:04:00.000Z", "toolu_w1"), *fetch_rows()[-1:]])
    code, out, err = run(*SESSION)
    assert code == 0, err
    step_list = session_runs(env)[0]["data"]["step_list"]
    assert step_list["complete"] is True and [step["target"] for step in step_list["steps"]] == [None, "lab/x.md"]
    assert step_list["steps"][0]["changes"] == {
        "added": [], "changed": [], "deleted": [], "uncredited": [],
        "generated": [{"path": "lab/pytest-of-<redacted-name>", "added": 3, "changed": 0, "deleted": 0}]}


def test_the_leftover_check_stops_on_the_user_name(et, run, env, monkeypatch):
    monkeypatch.setattr(et, "clean_events", lambda events, cleaner, validator: events)
    env.denylist.write_text("", encoding="utf-8")
    env.write([env.gate("2026-12-09T10:00:00Z", note=f"lab/pytest-of-{Path.home().name.upper()}/x")])
    code, _, err = run()
    assert code == 2 and "leftover: events.jsonl line 1" in err
    assert not env.bundle.exists()


@pytest.mark.parametrize("extra, message", [
    (("--context-window", "0"), "--context-window must be"),
    (("--transcripts-dir", "x", "--orchestrator-dir", "a", "--orchestrator-dir", "b"), "takes one --orchestrator-dir"),
])
def test_bad_session_options_exit_2(run, extra, message):
    code, _, err = run(*SESSION, *extra)
    assert code == 2 and message in err


# ---------------------------------------------------------------------------
# Checks across the task
# ---------------------------------------------------------------------------

def check(result="fail", steps=(1,)):
    return {"rule": "source registration", "result": result, "reason": "One page.", "steps": list(steps),
            "items": [{"item": "https://example.org/a", "result": result, "detail": "in no registry file",
                       "steps": list(steps)}]}


def test_a_broken_rule_in_a_hop_stops(run, env):
    env.write(rebuilt=[*env.session_hop(1, {S1: fetch_rows()}, [check()]),
                       *env.session_hop(2, {S2: fetch_rows()}, [check(steps=[9])])])
    code, _, err = run()
    assert code == 2 and "hop 2: a check names a step that is not in the list" in err
    assert "events contradict each other in hop 2;" in err and not env.bundle.exists()


def test_a_broken_rule_in_an_orchestrator_session_stops(et, run, env, monkeypatch):
    monkeypatch.setattr(et.hop_close, "broken_rules",
                        lambda figures, step_list, checks: ["a broken rule"] if "step_list" in figures else [])
    env.write([env.task_opened()], env.hop(1, "2026-12-09T09:30:00Z"))
    orchestrator_transcript(env, rows=fetch_rows())
    code, _, err = run(*SESSION)
    assert code == 2 and f"orchestrator session {S1}: a broken rule" in err
    assert not env.bundle.exists()


def test_another_number_of_calls_is_a_warning(run, env):
    events = env.session_hop(1, {S1: fetch_rows()})
    events[1]["data"]["tool_calls"] = 7
    env.write(rebuilt=events)
    code, _, err = run()
    text = "hop 1: tool_calls is 7, but step_count is 1"
    assert code == 0 and f"warning: {text}" in err and env.manifest()["warnings"] == [text]


@pytest.mark.parametrize("field", ["fault_at", "needed_info_at"])
@pytest.mark.parametrize("session_id, reply, step, message", [
    (S1, 1, 1, None),
    (S3, None, 2, None),
    (S2, 1, 1, None),
    (S1, None, None, None),
    (f"gone {SECRET}", 1, 1, "session that is neither of a hop nor given with --orchestrator-session"),
    (S1, 2, None, "reply that its session does not have"),
    (S1, 1, 2, "step that does not belong to its session"),
    (S2, None, 2, "step that does not belong to its session"),
])
def test_the_places_of_a_correction(run, env, field, session_id, reply, step, message):
    place = {"session_id": session_id, "reply": reply, "step": step}
    env.write([env.task_opened(), {**env.correction("2026-12-09T10:00:00Z", **{field: place}), "event_id": "c1"}],
              env.session_hop(1, {S1: fetch_rows(), S3: fetch_rows(tool_id="toolu_f3")}))
    orchestrator_transcript(env, S2, rows=fetch_rows(tool_id="toolu_f2"))
    code, out, err = run("--orchestrator-session", S2)
    assert code == 0, err
    assert env.manifest()["warnings"] == ([] if message is None else [f"correction c1: {field} names a {message}"])
    assert ("warning: correction c1" in err) is (message is not None) and SECRET not in out + err


def test_the_report_names_lists_that_are_not_complete_and_checks_that_did_not_pass(run, env):
    env.write(rebuilt=[*env.session_hop(1, {S1: fetch_rows()}, [check()]), *env.hop(2, "2026-12-09T11:00:00Z"),
                       *env.session_hop(3, {S2: fetch_rows()}, [check("pass")])])
    code, out, err = run()
    assert code == 0, err
    assert [line for line in out.splitlines() if line.startswith("hop ")] == [
        "hop 1: step list complete",
        "hop 1: check source registration: fail. One page. https://example.org/a (in no registry file)",
        "hop 2: step list not complete (session_not_known)",
        "hop 3: step list complete"]


# ---------------------------------------------------------------------------
# Dry run
# ---------------------------------------------------------------------------

def files_of(folder):
    return {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def test_a_dry_run_reports_and_writes_nothing(run, env):
    env.write([env.task_opened()], env.hop(1, "2026-12-09T09:30:00Z"))
    orchestrator_transcript(env, rows=fetch_rows(ended=False))
    before = files_of(env.tmp)
    code, dry, dry_err = run(*SESSION, "--dry-run")
    assert code == 0, dry_err
    assert files_of(env.tmp) == before and not list(env.exchange.iterdir())
    code, out, err = run(*SESSION)
    assert code == 0 and err == dry_err
    size = (env.bundle / "events.jsonl").stat().st_size
    assert dry.splitlines()[0].startswith(f"dry run: 6 event(s) for traces/{TASK}/1")
    assert dry.splitlines()[1] == f"events.jsonl: {size} bytes"
    assert dry.splitlines()[2:] == out.splitlines()[1:]


def test_a_dry_run_works_next_to_a_bundle(run, env):
    env.write([env.gate("2026-12-09T10:00:00Z")])
    assert run()[0] == 0
    before = files_of(env.tmp)
    code, out, err = run("--dry-run")
    assert code == 0 and "nothing written" in out and "needs --replace" in err
    assert f"traces/{TASK}/2" in out
    assert files_of(env.tmp) == before


def test_a_dry_run_stops_on_a_leftover(run, env):
    brief = env.ref("out/brief.md", f"x{env.repo}-old/a.md\n".encode())
    env.write(rebuilt=env.hop(1, "2026-12-09T09:00:00Z", brief))
    code, _, err = run("--dry-run")
    assert code == 2 and "leftover: artifacts/" in err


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


@pytest.mark.parametrize("settings, complete", [({"disableSkillShellExecution": True}, True), ({}, False)])
def test_a_document_skill_of_an_orchestrator_session_is_judged_by_its_settings(run, env, settings, complete):
    folder = env.repo / "workers" / "orchestrator" / ".claude"
    folder.mkdir(parents=True)
    (folder / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    skill = tool_use("toolu_s1", "Skill", "2026-12-09T10:01:00.000Z")
    skill["message"]["content"][0]["input"] = {"skill": "document-skills:pdf"}
    env.write([env.task_opened()])
    _, line = loaded_skill(env.tmp, "toolu_s1", "2026-12-09T10:02:00.000Z")
    rows = [skill, tool_result("2026-12-09T10:02:00.000Z", "toolu_s1"), line, *fetch_rows()[-1:]]
    orchestrator_transcript(env, rows=rows)
    code, _, err = run(*SESSION)
    assert code == 0, err
    assert session_runs(env)[0]["data"]["step_list"]["complete"] is complete
