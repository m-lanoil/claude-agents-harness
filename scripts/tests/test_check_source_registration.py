"""Tests for scripts/check_source_registration.py: which pages are covered, the result, and the
details of each item.

Transcripts and registry files are made up. Every check asserts that the marker text, which stands
in queries, prompts, page text and URL queries, is in no output."""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
SCHEMA_PATH = SCRIPT_DIR.parent / "contracts" / "trace.v0.3.schema.json"
SECRET = "SECRET-TEXT-3e70"
S1 = "11111111-1111-4111-8111-111111111111"
S3 = "33333333-3333-4333-8333-333333333333"
DOCS = "mcp__docs_fetcher__"
SITE = "https://example.org"
PYTHON = "https://docs.python.org/3/library/json.html"
START = datetime.fromisoformat("2026-12-01T10:00:00Z")
SOON = START + timedelta(hours=1)
LATE = START + timedelta(hours=30)
REGISTRY = "servers/docs_fetcher"
NOT_KNOWN = "registered, but it is not known whether in this hop"


def stamp(second):
    return (START + timedelta(seconds=second)).strftime("%Y-%m-%dT%H:%M:%SZ")


class Env:
    """A fake repo and one session, filled call by call."""

    def __init__(self, tmp_path, module):
        self.module = module
        self.tmp = tmp_path
        self.repo = tmp_path / "repo"
        self.folder = self.repo / REGISTRY
        self.transcripts = tmp_path / "transcripts"
        self.steps = self.repo / "logs" / "steps" / f"{S1}.jsonl"
        for folder in (self.folder, self.transcripts, self.steps.parent):
            folder.mkdir(parents=True)
        self.rows, self.count = [], 0
        self.register()

    def register(self, libraries=(), clis=(), other=(), modified=START - timedelta(days=1)):
        for name, urls in (("libraries", libraries), ("clis", clis), ("other_sources", other)):
            path = self.folder / f"{name}.json"
            path.write_text(json.dumps({f"entry{n}": url for n, url in enumerate(urls)}), encoding="utf-8")
            self.touch(name, modified)

    def touch(self, name, when):
        seconds = int(when.timestamp())
        os.utime(self.folder / f"{name}.json", (seconds, seconds))

    def call(self, tool, given, answer=SECRET, **line):
        """Add a call and, unless answer is None, its result."""
        self.count += 1
        call_id = f"t{self.count}"
        self.rows.append({"type": "assistant", "isSidechain": False, "timestamp": stamp(self.count * 2), "cwd": str(self.repo),
                          "message": {"id": f"m{self.count}", "model": "model-a",
                                      "content": [{"type": "tool_use", "id": call_id, "name": tool, "input": given}]}})
        if answer is not None:
            content = answer if isinstance(answer, str) else json.dumps(answer)
            self.rows.append({"type": "user", "isSidechain": False, "timestamp": stamp(self.count * 2 + 1),
                              "message": {"content": [{"type": "tool_result", "tool_use_id": call_id, "content": content}]},
                              **line})
        return self.count

    def fetch(self, url, answer=SECRET, **line):
        answer = {"url": url, "content": SECRET} if answer == SECRET else answer
        return self.call(DOCS + "fetch_url", {"url": url}, answer, **line)

    def shell(self, **changes):
        n = self.call("Bash", {"command": SECRET})
        lists = {key: [] for key in ("added", "changed", "deleted", "generated", "uncredited")}
        record = {"tool_use_id": f"t{n}", "result": "succeeded", "capture": "complete", "errors": [], "overlaps": [],
                  "outside_sandbox": False, "watched_folders": ["."], **lists, **changes}
        with self.steps.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
        return n

    def save(self):
        rows = [*(self.rows or [{"type": "user", "message": {"content": SECRET}}]), {"type": "cost-state"}]
        (self.transcripts / f"{S1}.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def check(self, *sessions, now=SOON):
        import trace_steps

        self.save()
        run = trace_steps.build(list(sessions or [S1]), [self.transcripts], self.repo)
        assert trace_steps.self_check(run.step_list, run.context) == []
        found = self.module.check(run.step_list, run.calls, self.folder, self.repo, now)
        assert SECRET not in json.dumps(found)
        return found

    def item(self, **options):
        (item,) = self.check(**options)["items"]
        return item


@pytest.fixture
def module(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT_DIR))
    import check_source_registration

    return check_source_registration


@pytest.fixture
def env(tmp_path, module):
    return Env(tmp_path, module)


# ---------------------------------------------------------------------------
# Covered or not
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("registered, page, covered", [
    ("/en/pages", "/en/pages", True),
    ("/en/pages/", "/en/pages", True),
    ("/en/pages", "/en/pages/x?q=1#part", True),
    ("/en/pages", "/en/pages-x", False),
    ("/en/pages", "/en", False),
    ("/en/pages", "/en/pages/../other", False),
    ("/en/pages", "/en/pages/%2e%2e/other", False),
    ("/en/pages", "/en/./x/../pages/y", True),
    ("/en/a%20b", "/en/a b/c", True),
    ("/en/pages?id=1", "/en/pages?id=1", True),
    ("/en/pages?id=1", "/en/pages?id=2", False),
    ("/en/pages?id=1", "/en/pages", False),
    ("/en/pages?id=1", "/en/pages/x", False),
])
def test_under_a_registered_address(env, registered, page, covered):
    env.register(other=[SITE + registered])
    env.fetch(SITE + page)
    assert env.item()["result"] == ("pass" if covered else "fail")


@pytest.mark.parametrize("page", [
    "https://docs.example.org/en", "https://example.org:8443/en", "https://example.org.evil.org/en",
])
def test_another_host_is_not_covered(env, page):
    env.register(libraries=[SITE])
    env.fetch(page)
    assert env.item()["result"] == "fail"


def test_host_case_and_default_port_do_not_matter(env):
    env.register(other=["https://Example.org:443/en"])
    env.fetch(SITE + "/en/x")
    assert env.item()["result"] == "pass"


@pytest.mark.parametrize("registry, page, covered", [
    ("libraries", "/any/page", True),
    ("clis", "/any/page", True),
    ("other", "/any/page", False),
    ("other", "/?q=1", False),
    ("other", "/", True),
    ("other", "", True),
])
def test_a_site_root(env, registry, page, covered):
    env.register(**{registry: [SITE + "/"]})
    env.fetch(SITE + page)
    assert env.item()["result"] == ("pass" if covered else "fail")


# ---------------------------------------------------------------------------
# Which pages are items
# ---------------------------------------------------------------------------

def test_every_fetch_tool_gives_its_pages_once(env):
    env.register(libraries=[SITE])
    env.fetch(SITE + "/a")
    env.fetch(SITE + "/a#part")
    env.call(DOCS + "fetch_docs", {"library": "x", "topic": "b"}, {"url": SITE + "/b", "content": SECRET})
    env.call(DOCS + "search_docs", {"library": "x", "query": SECRET}, {"url": SITE + "/c", "query": SECRET})
    env.call(DOCS + "crawl_docs", {"url": SITE + "/d"}, {"pages": [{"url": SITE + "/d", "content": SECRET}, {"url": SITE + "/e"}]})
    env.call("WebFetch", {"url": SITE + "/f", "prompt": SECRET})
    env.call("WebSearch", {"query": SECRET})
    env.call("Read", {"file_path": "/x"})
    found = env.check()
    assert [(item["item"], item["steps"]) for item in found["items"]] == [
        (SITE + "/a", [1, 2]), (SITE + "/b", [3]), (SITE + "/c", [4]), (SITE + "/d", [5]), (SITE + "/e", [5]),
        (SITE + "/f", [6])]
    assert (found["rule"], found["result"], found["steps"]) == ("source registration", "pass", [1, 2, 3, 4, 5, 6])


def test_failed_and_refused_fetches_get_no_item(env):
    env.fetch(SITE + "/a", {"error": SECRET})
    env.fetch(SITE + "/b", toolDenialKind="user-rejected")
    assert (env.check()["items"], env.check()["result"]) == ([], "not_applicable")


def test_the_full_address_is_compared_but_the_cleaned_one_written(env):
    env.register(other=[f"{SITE}/a?q={SECRET}"])
    env.fetch(f"{SITE}/a?q={SECRET}")
    env.fetch(f"{SITE}/a?q={SECRET}2")
    assert [(item["item"], item["result"]) for item in env.check()["items"]] == [
        (SITE + "/a?<redacted-query>", "pass"), (SITE + "/a?<redacted-query>", "fail")]


# ---------------------------------------------------------------------------
# The result
# ---------------------------------------------------------------------------

def test_pages_of_the_python_docs_need_no_entry(env):
    env.fetch(PYTHON)
    found = env.check()
    assert found["result"] == "not_applicable" and found["items"][0]["result"] == "not_applicable"
    env.register(other=[SITE + "/a"])
    env.fetch(SITE + "/a")
    assert env.check()["result"] == "pass"


def test_nothing_fetched(env):
    assert env.check()["result"] == "not_applicable"


def test_an_unregistered_page_fails_also_if_the_list_is_not_complete(env):
    env.fetch(SITE + "/a")
    env.call("Skill", {})
    found = env.check()
    assert found["result"] == "fail" and found["items"][0]["detail"] == "in no registry file"
    assert found["reason"] == "1 of 1 fetched pages not registered."


def test_a_list_that_is_not_complete_is_unknown(env):
    env.register(other=[SITE + "/a"])
    env.fetch(SITE + "/a")
    assert env.check(S1, S3)["result"] == "unknown"


@pytest.mark.parametrize("text", [None, "{broken", "[]", '{"a": 1}'])
def test_a_registry_file_that_cannot_be_read(env, text):
    env.register(libraries=[SITE + "/a"])
    path = env.folder / "other_sources.json"
    if text is None:
        path.unlink()
    else:
        path.write_text(text, encoding="utf-8")
    env.fetch(SITE + "/a")
    env.fetch(SITE + "/b")
    found = env.check()
    assert found["result"] == "unknown" and "other_sources.json" in found["reason"]
    assert [item["result"] for item in found["items"]] == ["pass", "unknown"]


@pytest.mark.parametrize("modified, now, result", [
    (START - timedelta(days=1), LATE, "pass"),
    (START + timedelta(hours=2), LATE, "unknown"),
    (START + timedelta(hours=2), START + timedelta(hours=23), "pass"),
])
def test_a_check_that_runs_too_late(env, modified, now, result):
    env.register(other=[SITE + "/a"])
    env.touch("clis", modified)
    env.fetch(SITE + "/a")
    assert env.check(now=now)["result"] == result


def test_an_entry_written_by_the_last_step_is_not_too_late(env):
    env.register(other=[SITE + "/a"])
    env.call(DOCS + "add_other_source", {"name": "a", "url": SITE + "/a"}, {"saved": True})
    env.touch("other_sources", START + timedelta(seconds=3))
    assert env.check(now=LATE)["result"] == "not_applicable"


def test_an_entry_newer_than_the_hop_is_unknown_at_any_age(env):
    """A page fetched before anyone registered it must not pass as already registered."""
    env.register(other=[SITE + "/a"], modified=START + timedelta(minutes=30))
    env.fetch(SITE + "/a")
    found = env.check(now=SOON)
    assert found["result"] == "unknown"
    assert env.item()["detail"] == "registered, but the registry file changed after the hop"


def test_a_fetch_without_a_result(env):
    env.register(other=[SITE + "/a"])
    env.fetch(SITE + "/a", None)
    assert (env.check()["items"], env.check()["result"]) == ([], "not_applicable")
    env.fetch(SITE + "/b", None)
    assert env.item()["result"] == "unknown" and env.check()["result"] == "unknown"


@pytest.mark.parametrize("tool", ["fetch_docs", "search_docs", "crawl_docs"])
def test_a_fetch_whose_pages_are_not_known(env, tool):
    env.call(DOCS + tool, {"library": "x", "url": SITE}, "saved to a file")
    found = env.check()
    assert (found["result"], found["items"], found["steps"]) == ("unknown", [], [1])


# ---------------------------------------------------------------------------
# When it was registered
# ---------------------------------------------------------------------------

def entry(path):
    return f'"x": "{SITE}{path}"'


@pytest.mark.parametrize("tool, given, line, detail", [
    (DOCS + "add_other_source", {"name": "x", "url": SITE + "/a"}, {}, "registered in this hop"),
    (DOCS + "add_other_source", {"name": "x", "url": SITE + "/z"}, {}, "already registered"),
    (DOCS + "add_library", {"name": "x", "url": SITE + "/a"}, {}, "already registered"),
    ("Edit", {"old_string": "}", "new_string": entry("/a") + "}"}, {}, "registered in this hop"),
    ("Edit", {"old_string": entry("/a"), "new_string": entry("/a") + "," + entry("/z")}, {}, "already registered"),
    ("Edit", {"old_string": "/b", "new_string": "/a"}, {}, NOT_KNOWN),
    ("Write", {"content": "{" + entry("/a") + "}"}, {"toolUseResult": {"type": "create"}}, "registered in this hop"),
    ("Write", {"content": "{" + entry("/a") + "}"}, {"toolUseResult": {"type": "update", "originalFile": "{}"}},
     "registered in this hop"),
    ("Write", {"content": "{" + entry("/a") + "}"},
     {"toolUseResult": {"type": "update", "originalFile": "{" + entry("/a") + "}"}}, "already registered"),
    ("Write", {"content": "{" + entry("/a") + "}"}, {"toolUseResult": {"type": "update", "originalFile": None}}, NOT_KNOWN),
])
def test_what_put_the_entry_there(env, tool, given, line, detail):
    env.register(other=[SITE + "/a"])
    env.fetch(SITE + "/a/page")
    if tool in ("Edit", "Write"):
        given = {"file_path": str(env.folder / "other_sources.json"), **given}
    env.call(tool, given, **line)
    item = env.item()
    assert (item["result"], item["detail"]) == ("pass", detail)
    assert item["steps"] == ([1, 2] if detail == "registered in this hop" else [1])


def test_a_failed_registration_does_not_count(env):
    env.register(other=[SITE + "/a"])
    env.fetch(SITE + "/a")
    env.call(DOCS + "add_other_source", {"name": "x", "url": SITE + "/a"}, {"error": SECRET})
    assert env.item()["detail"] == "already registered"


@pytest.mark.parametrize("changes, detail", [
    ({"changed": [{"path": f"{REGISTRY}/other_sources.json", "sha256": None}]}, NOT_KNOWN),
    ({"added": [{"path": f"{REGISTRY}/other_sources.json", "sha256": None}]}, NOT_KNOWN),
    ({"changed": [{"path": f"{REGISTRY}/clis.json", "sha256": None}]}, "already registered"),
    ({"overlaps": [{"tool_use_id": "x"}]}, NOT_KNOWN),
])
def test_a_shell_step_that_changed_the_registry(env, changes, detail):
    env.register(other=[SITE + "/a"])
    env.fetch(SITE + "/a")
    env.shell(**changes)
    assert env.item()["detail"] == detail


# ---------------------------------------------------------------------------
# Contract and command line
# ---------------------------------------------------------------------------

def test_the_output_fits_the_contract(env):
    validators = pytest.importorskip("jsonschema.validators")
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = validators.Draft202012Validator({"$defs": schema["$defs"], "$ref": "#/$defs/check"})
    found = [env.check()]
    env.register(other=[SITE + "/a"])
    env.fetch(SITE + "/a")
    env.fetch(PYTHON)
    found.append(env.check())
    env.fetch(SITE + "/b", None)
    found.append(env.check())
    env.fetch(SITE + "/c")
    found.append(env.check())
    assert [check["result"] for check in found] == ["not_applicable", "pass", "unknown", "fail"]
    for check in found:
        assert [error.message for error in validator.iter_errors(check)] == []


def run_script(env, *args):
    done = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "check_source_registration.py"), "--session-id", S1, "--repo-root", str(env.repo),
         "--transcripts-dir", str(env.transcripts), *args], capture_output=True, text=True, cwd=env.tmp, timeout=60)
    assert SECRET not in done.stdout + done.stderr and "Traceback" not in done.stderr
    return done


def test_exit_codes(env):
    env.register(other=[SITE + "/a"])
    env.fetch(SITE + "/a")
    env.save()
    done = run_script(env)
    assert done.returncode == 0 and "source registration: pass" in done.stdout
    assert json.loads(run_script(env, "--json").stdout)["result"] == "pass"
    assert run_script(env, "--session-id", S3).returncode == 3
    env.fetch(SITE + "/b")
    env.save()
    assert run_script(env).returncode == 1
    assert run_script(env, "--registry-dir", "gone").returncode == 2


def test_a_failed_self_check_exits_4(env, module, monkeypatch, capsys):
    env.fetch(SITE + "/a")
    env.save()
    monkeypatch.setattr(module, "self_check", lambda step_list, context: ["a broken rule"])
    with pytest.raises(SystemExit) as info:
        module.main(["--session-id", S1, "--transcripts-dir", str(env.transcripts), "--repo-root", str(env.repo)])
    captured = capsys.readouterr()
    assert info.value.code == 4 and captured.out == "" and "a broken rule" in captured.err
