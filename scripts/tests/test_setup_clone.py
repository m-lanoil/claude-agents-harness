"""Tests for scripts/setup_clone.py: what it makes, what it leaves alone, when it stops, and that the
capture hooks of the settings it makes record complete steps.

Each test works on a copy of the real templates in a temporary folder that stands for a fresh clone.
The list of tracked files comes from the real repo, because the copy is no git repo."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
ROOT = SCRIPT_DIR.parent
S1 = "11111111-1111-4111-8111-111111111111"
ORCHESTRATOR = "workers/orchestrator/.claude/settings.json"
EVALS_NAME = "my_lab"
EXCHANGE_NAME = "my_exchange"
PYTHON = "3.15.2 /usr/bin/python3"


@pytest.fixture
def script(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT_DIR))
    import setup_clone

    return setup_clone


class Clone:
    def __init__(self, script, monkeypatch, capsys, tmp_path):
        self.script, self.monkeypatch, self.capsys, self.tmp = script, monkeypatch, capsys, tmp_path
        self.root = tmp_path.resolve() / "repo"
        self.evals = tmp_path.resolve() / EVALS_NAME
        self.evals.mkdir()
        self.exchange = tmp_path.resolve() / EXCHANGE_NAME
        # A template that is new and not committed yet is in LOG_TEMPLATES only.
        names = {*script.tracked_files(ROOT), *(f"logs/{name}" for name in script.LOG_TEMPLATES)}
        self.tracked = sorted(
            name for name in names if (ROOT / name).is_file()
            and ("template" in name.lower() or script.SERVER_FILE.fullmatch(name) or re.fullmatch(r"scripts/\w+\.py", name)))
        for name in self.tracked:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((ROOT / name).read_bytes())
        monkeypatch.setattr(script, "tracked_files", lambda repo_root: self.tracked)
        self.programs(PYTHON)

    def programs(self, python, others="1.0"):
        found = {"python3": python, "uv": others, "claude": others}
        self.monkeypatch.setattr(self.script, "first_line", lambda command, path: found[command[0]])

    def run(self, *args, folders=True):
        """(exit code, printed text, error text). folders: pass both folders; args after them win."""
        both = ["--harness-evals", str(self.evals), "--exchange", str(self.exchange)] if folders else []
        with pytest.raises(SystemExit) as info:
            self.script.main(["--repo-root", str(self.root), *both, *args])
        return (info.value.code, *self.capsys.readouterr())

    def files(self):
        return {path.relative_to(self.root).as_posix(): path.read_bytes() for path in self.root.rglob("*") if path.is_file()}

    def load(self, local):
        return json.loads((self.root / local).read_text(encoding="utf-8"))


@pytest.fixture
def clone(script, monkeypatch, capsys, tmp_path):
    return Clone(script, monkeypatch, capsys, tmp_path)


# ---------------------------------------------------------------------------
# What it makes
# ---------------------------------------------------------------------------

def test_every_local_file_is_made_from_its_template(clone):
    before = clone.files()
    code, out, _ = clone.run()
    assert code == 0, out
    after = clone.files()
    made = set(after) - set(before)
    settings = {name.replace(".template.json", ".json") for name in clone.tracked if name.endswith(".template.json")}
    servers = {"doc_render.md", "docs_fetcher.md", "system_monitor.md", "web_search.md"}
    logs = {"TOOL_LOG.md", "TRACK_RECORD.md", "worker_updates.md", "coordinator_runs.md", "caught_hallucinations.md",
            "trace_denylist.txt"} | servers
    assert made == settings | {f"logs/{log}" for log in logs}
    assert {".mcp.json", ORCHESTRATOR, "workers/scout/.mcp.json", "servers/docs_fetcher/clis.json"} <= settings
    assert all(after[name] == text for name, text in before.items())
    assert not [name for name in made if b"<YOUR_" in after[name]]
    assert all(isinstance(clone.load(name), dict) for name in settings)
    assert sorted(line[6:] for line in out.splitlines() if line.startswith("made  ")) == sorted(made | {"servers/kb/", f"{clone.exchange}/"})
    assert (clone.root / "servers" / "kb").is_dir() and clone.exchange.is_dir()


def test_the_paths_and_the_user_id_are_filled_in(clone):
    clone.run()
    args = clone.load(".mcp.json")["mcpServers"]["docs_fetcher"]["args"]
    assert args[1] == f"{clone.root}/servers/docs_fetcher"
    settings = clone.load("workers/developer/.claude/settings.local.json")
    assert f"Edit(/{clone.root}/docs/**)" in settings["permissions"]["deny"]
    assert f"/tmp/claude-{os.getuid()}/s" in settings["sandbox"]["filesystem"]["denyWrite"]
    assert clone.load("workers/scout/.mcp.json")["mcpServers"]["web_search"]["env"] == {
        "BRAVE_SEARCH_API_KEY": "${BRAVE_SEARCH_API_KEY}"}


def test_the_registries_start_without_the_example_address(clone):
    clone.run()
    assert [clone.load(f"servers/docs_fetcher/{name}.json") for name in ("libraries", "clis", "other_sources")] == [{}, {}, {}]


def test_both_folders_are_filled_in(clone, script):
    clone.run()
    settings = clone.load(ORCHESTRATOR)
    hooks = list(script.capture_hooks(settings, clone.root / "workers" / "orchestrator"))
    assert len(hooks) == 4
    for hook in hooks:
        after_evals = hook.root[hook.root.index(str(clone.evals)) + 1]
        assert after_evals == str(clone.exchange)
    assert settings["sandbox"]["filesystem"]["allowWrite"] == [
        str(clone.root), str(clone.evals), str(clone.exchange), "~/.cache/uv"]
    assert settings["env"] == {"HARNESS_EXCHANGE_DIR": str(clone.exchange)}


def test_the_logs_have_no_example_rows_and_their_readers_accept_them(clone, script):
    clone.run()
    logs = {path.name: path.read_text(encoding="utf-8") for path in (clone.root / "logs").iterdir()
            if "TEMPLATE" not in path.name}
    assert not [name for name, text in logs.items() if "YYYY-MM-DD" in text or "[server_name]" in text]
    assert logs["web_search.md"].startswith("# web_search Log\n") and "## Audited" in logs["web_search.md"]
    assert logs["worker_updates.md"].endswith("|-----------|\n")
    assert logs["coordinator_runs.md"].endswith("|--------|\n")

    import check_server_freshness
    import clean_trace

    audited, created = check_server_freshness.parse_server_dates(check_server_freshness.parse_sections(logs["TOOL_LOG.md"]))
    assert set(created) == {f"servers/{name}" for name in script.server_names(clone.tracked)}
    assert audited and set(audited) <= set(created)
    assert clean_trace.load_denylist(clone.root / "logs" / "trace_denylist.txt") == []


# ---------------------------------------------------------------------------
# What it leaves alone
# ---------------------------------------------------------------------------

def test_a_second_run_changes_nothing(clone):
    clone.run()
    before = {path: (path.stat().st_mtime_ns, path.is_dir()) for path in clone.root.rglob("*")}
    files = clone.files()
    code, out, _ = clone.run()
    assert (code, clone.files()) == (0, files) and "made  " not in out and "kept  .mcp.json" in out
    assert f"kept  {clone.exchange}/" in out
    assert {path: (path.stat().st_mtime_ns, path.is_dir()) for path in clone.root.rglob("*")} == before


def test_a_dry_run_writes_nothing(clone):
    before = sorted(clone.root.rglob("*"))
    code, out, _ = clone.run("--dry-run")
    assert code == 0 and sorted(clone.root.rglob("*")) == before
    assert "would make  .mcp.json" in out and "would make  servers/kb/" in out and "made  " not in out
    assert f"would make  {clone.exchange}/" in out and not clone.exchange.exists()
    assert f"Not there yet: {clone.exchange}" not in out


def test_an_existing_exchange_folder_is_kept_as_it_is(clone):
    (clone.exchange / "results").mkdir(parents=True)
    code, out, _ = clone.run()
    assert code == 0 and f"kept  {clone.exchange}/" in out
    assert [p.name for p in clone.exchange.iterdir()] == ["results"]


def test_the_exchange_folder_that_is_made_is_not_reported_as_missing(clone):
    _, out, _ = clone.run()
    assert f"made  {clone.exchange}/" in out and f"Not there yet: {clone.exchange}" not in out


def test_an_existing_file_is_kept_and_its_placeholder_is_named(clone):
    own = '{"mine": "<YOUR_PROJECT_ROOT>/x"}'
    (clone.root / ".mcp.json").write_text(own, encoding="utf-8")
    (clone.root / "logs" / "worker_updates.md").write_text("fixed <YOUR_UID>\n", encoding="utf-8")
    code, out, _ = clone.run()
    assert code == 1 and (clone.root / ".mcp.json").read_text(encoding="utf-8") == own
    assert [line for line in out.splitlines() if line.startswith("!")] == ["! .mcp.json still has <YOUR_PROJECT_ROOT>"]
    assert "kept  .mcp.json" in out and "made  .claude/settings.json" in out


def test_a_link_to_nowhere_is_kept(clone):
    link = clone.root / ".mcp.json"
    link.symlink_to(clone.tmp / "gone")
    code, out, _ = clone.run()
    assert code == 1 and "! .mcp.json cannot be read" in out
    assert link.is_symlink() and not (clone.tmp / "gone").exists()


@pytest.mark.parametrize("option", ["--harness-evals", "--exchange"])
def test_a_kept_file_without_one_of_the_folders_is_named(clone, option):
    clone.run()
    other = clone.tmp / "other"
    other.mkdir()
    code, out, _ = clone.run(option, str(other))
    assert code == 1
    (line,) = [line for line in out.splitlines() if line.startswith("!")]
    assert line.startswith(f"! {ORCHESTRATOR} does not name the {option} folder")


def test_a_folder_whose_path_starts_another_is_not_taken_as_named(script, tmp_path):
    evals, exchange = tmp_path / "lab", tmp_path / "lab-exchange"
    path = tmp_path / "settings.json"
    path.write_text(json.dumps([str(exchange)]), encoding="utf-8")
    (fault,) = script.faults_of_kept(path, [("--harness-evals", evals), ("--exchange", exchange)])
    assert fault.startswith("does not name the --harness-evals folder")


def test_a_failed_write_is_reported_and_the_rest_is_made(clone, script, monkeypatch):
    create = script.create

    def full_disk(path, text):
        if path.name == ".mcp.json":
            raise OSError(28, "No space left on device")
        create(path, text)

    monkeypatch.setattr(script, "create", full_disk)
    code, out, _ = clone.run()
    assert code == 1 and "! .mcp.json could not be made (OSError)" in out and "made  .claude/settings.json" in out


def test_create_never_overwrites_and_leaves_no_half_written_file(script, tmp_path):
    path = tmp_path / "a.txt"
    with pytest.raises(UnicodeEncodeError):
        script.create(path, "half \ud800")
    assert not path.exists()
    script.create(path, "one")
    with pytest.raises(FileExistsError):
        script.create(path, "two")
    assert path.read_text(encoding="utf-8") == "one"


# ---------------------------------------------------------------------------
# When it stops
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("dry_run", [(), ("--dry-run",)])
@pytest.mark.parametrize("given", [(), ("--harness-evals",), ("--exchange",)])
def test_without_both_folders_nothing_is_written(clone, given, dry_run):
    values = {"--harness-evals": clone.evals, "--exchange": clone.exchange}
    before = sorted(clone.tmp.rglob("*"))
    code, out, err = clone.run(*[word for option in given for word in (option, str(values[option]))], *dry_run,
                               folders=False)
    assert (code, out) == (2, "") and "required" in err
    assert sorted(clone.tmp.rglob("*")) == before


@pytest.mark.parametrize("option", ["--harness-evals", "--exchange"])
def test_an_empty_folder_option_stops_it(clone, option):
    before = sorted(clone.tmp.rglob("*"))
    code, out, err = clone.run(option, "")
    assert (code, out) == (2, "") and "must not be empty" in err
    assert sorted(clone.tmp.rglob("*")) == before


def test_the_help_says_that_the_loop_needs_both(clone):
    code, out, _ = clone.run("--help", folders=False)
    assert code == 0 and "feedback loop needs both" in " ".join(out.split())


def test_an_exchange_folder_that_cannot_work_stops_it(clone):
    (clone.tmp / "a_file").write_text("x", encoding="utf-8")
    (clone.tmp / "x" / "scripts").mkdir(parents=True)
    assert "the path of the --exchange folder" in stops(clone, "--exchange", str(clone.tmp / "my exchange"))
    assert "--exchange is not a folder" in stops(clone, "--exchange", str(clone.tmp / "a_file"))
    assert "should hold --exchange" in stops(clone, "--exchange", str(clone.tmp / "gone" / "exchange"))
    assert not (clone.tmp / "gone").exists()
    for folder in (clone.root, clone.root / "scripts", clone.root / "new", clone.tmp,
                   clone.evals, clone.evals / "new"):
        assert "must not lie in each other" in stops(clone, "--exchange", str(folder))
    # capture_steps.py refuses two folders of one name, and the name of something in the repo.
    for folder in (clone.tmp / "x" / EVALS_NAME, clone.tmp / "x" / "scripts"):
        assert "would not work" in stops(clone, "--exchange", str(folder))


def test_a_harness_evals_folder_inside_the_exchange_stops_it(clone):
    inner = clone.tmp / "outer" / "lab"
    inner.mkdir(parents=True)
    err = stops(clone, "--harness-evals", str(inner), "--exchange", str(inner.parent))
    assert "--harness-evals and --exchange must not lie in each other" in err


def stops(clone, *args):
    before = sorted(clone.tmp.rglob("*")), sorted(clone.root.rglob("*"))
    code, out, err = clone.run(*args)
    assert (code, out) == (2, "") and err.startswith("stopped, nothing was written: ")
    assert (sorted(clone.tmp.rglob("*")), sorted(clone.root.rglob("*"))) == before
    return err


@pytest.mark.parametrize("name", ["my repo", "it's", 'a"b', "a$b", "a;b", "a*", "a(b)", "a\\b", "a&b", "r\u00e9po", "a\nb"])
def test_a_path_that_the_settings_cannot_hold_stops_it(clone, name):
    moved = clone.tmp / name
    clone.root.rename(moved)
    clone.root = moved
    assert "the path of the repo folder" in stops(clone)


def test_a_harness_evals_folder_that_cannot_work_stops_it(clone):
    (clone.tmp / "my evals").mkdir()
    (clone.tmp / "x" / "scripts").mkdir(parents=True)
    assert "the path of the --harness-evals folder" in stops(clone, "--harness-evals", str(clone.tmp / "my evals"))
    assert "is not a folder" in stops(clone, "--harness-evals", str(clone.tmp / "gone"))
    for folder in (clone.root, clone.root / "scripts", clone.tmp):
        assert "must not lie in each other" in stops(clone, "--harness-evals", str(folder))
    # capture_steps.py refuses a folder with the name of something in the repo.
    assert "would not work" in stops(clone, "--harness-evals", str(clone.tmp / "x" / "scripts"))


@pytest.mark.parametrize("text, message", [
    ('{"a": "<YOUR_NEW_THING>"}', "<YOUR_NEW_THING>"), ("{broken", "is not valid JSON"), (None, "cannot be read")])
def test_a_template_that_cannot_be_used_stops_it(clone, text, message):
    path = clone.root / "workers" / "scout" / ".mcp.template.json"
    if text is None:
        path.unlink()
    else:
        path.write_text(text, encoding="utf-8")
    assert message in stops(clone)


def test_the_tracked_files_come_from_git(script, tmp_path):
    assert {"CLAUDE.md", ".mcp.template.json"} <= set(script.tracked_files(ROOT))
    with pytest.raises(script.Stop):
        script.tracked_files(tmp_path)


# ---------------------------------------------------------------------------
# Programs
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("python, others, code, text", [
    (PYTHON, "1.0", 0, f"python3: {PYTHON}"),
    ("3.11.0 /x", "1.0", 0, "python3: 3.11.0 /x"),
    ("3.9.6 /x", "1.0", 0, "Older than 3.11"),
    (None, "1.0", 1, "! python3 was not found"),
    (PYTHON, None, 1, "! claude was not found"),
])
def test_programs(clone, python, others, code, text):
    clone.programs(python, others)
    found, out, _ = clone.run()
    assert found == code and text in out
    assert ("Older than 3.11" in out) == (python is not None and python.startswith("3.9"))


def test_the_folder_that_uv_puts_first_on_the_path_is_not_searched(script, monkeypatch):
    monkeypatch.setenv("PATH", "/uv/bin:/a:/b")
    monkeypatch.setenv("UV", "/a/uv")
    assert script.search_path() == "/a:/b"
    monkeypatch.delenv("UV")
    assert script.search_path() == "/uv/bin:/a:/b"


def test_the_first_line_of_a_program(script):
    path = os.environ["PATH"]
    assert script.first_line([sys.executable, "-c", "print('one'); print('two')"], path) == "one"
    assert script.first_line([sys.executable, "-c", "raise SystemExit(1)"], path) is None
    assert script.first_line(["no-such-program-8d21"], path) is None


# ---------------------------------------------------------------------------
# The capture hooks
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("local", [
    ORCHESTRATOR, "workers/content/.claude/settings.local.json", "workers/developer/.claude/settings.local.json",
])
def test_the_hooks_of_the_made_settings_record_a_complete_step(clone, local):
    """The hook runs as Claude Code starts it, but with other temporary folders than the real ones."""
    clone.run()
    temp = clone.tmp / "temp"
    (temp / f"claude-{os.getuid()}").mkdir(parents=True)
    project = (clone.root / local).parent.parent
    for event in ("PreToolUse", "PostToolUse"):
        (entry,) = clone.load(local)["hooks"][event]
        (hook,) = entry["hooks"]
        # Only whole words: a test's own folder can lie below /tmp/claude-<uid> too.
        words = [f"{temp}{word[len('/tmp'):]}" if re.fullmatch(r"/tmp/claude(-\d+)?(/(s|-\*|bash-edit-diff))?", word)
                 else word.replace("${CLAUDE_PROJECT_DIR}", str(project)).replace("~/", f"{temp}/") for word in hook["args"]]
        payload = {"session_id": S1, "prompt_id": "p1", "hook_event_name": event, "tool_name": "Bash",
                   "tool_use_id": "toolu_1", "tool_input": {"command": "touch a.txt"},
                   **({"tool_response": {"stdout": "", "stderr": "", "interrupted": False}} if event == "PostToolUse" else {})}
        done = subprocess.run([sys.executable, *words], input=json.dumps(payload), capture_output=True, text=True,
                              cwd=project, timeout=60)
        assert (done.returncode, done.stdout) == (0, ""), done.stderr
        if event == "PreToolUse":
            (clone.root / "output" / "a.txt").write_text("x", encoding="utf-8")
    (line,) = (clone.root / "logs" / "steps" / f"{S1}.jsonl").read_text(encoding="utf-8").splitlines()
    record = json.loads(line)
    assert (record["capture"], record["errors"], record["overlaps"]) == ("complete", [], [])
    assert [entry["path"] for entry in record["added"]] == ["output/a.txt"]
    for name in (EVALS_NAME, EXCHANGE_NAME):
        assert (name in record["watched_folders"]) is (local == ORCHESTRATOR)
