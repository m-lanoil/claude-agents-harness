"""Every log that the repo names can come into being on a fresh clone, every template is used, and the
tool log template knows every server and worker. Reads tracked files only, no local ones."""
import re
from pathlib import Path

import pytest

from test_templates import ROOT, server_tool_names, workers_table

# One path segment after logs/. It may hold a placeholder: [server], <topic>, {name} or *.
PLACEHOLDER = r"\[\w+\]|<[^>\n]+>|\{\w+\}|\*+"
NAME = rf"((?:{PLACEHOLDER}|[\w.-])+)"
NAMED = [
    re.compile(rf"(?<![\w-])logs/{NAME}"),
    re.compile(rf"""["']logs["']\)?(?:\s*/\s*|\.glob\()f?["']{NAME}"""),
]
SCANNED = (".py", ".md", ".json", ".yml", ".cfg")
# Made by hand for each task, from TASK_LOG_TEMPLATE.md.
TASK_LOGS = {"active_task_log.md", "active_task_log_topic.md"}
# Templates in logs/ that the setup does not use: {template: the log it shows}.
EXAMPLES_ONLY = {
    "KB_STALENESS_LOG_TEMPLATE.md": "KB_STALENESS_LOG.md",
    "MARKDOWN_LENGTH_ALERTS.TEMPLATE.md": "MARKDOWN_LENGTH_ALERTS.md",
    "SERVER_FRESHNESS_ALERTS_TEMPLATE.md": "SERVER_FRESHNESS_ALERTS.md",
}
NOT_LOCAL = {".github/PULL_REQUEST_TEMPLATE.md", "output/archive/ARCHIVED_TEMPLATE.md"}


@pytest.fixture
def script(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import setup_clone

    return setup_clone


@pytest.fixture
def tracked(script):
    """The tracked files that are not deleted on disk."""
    return [name for name in script.tracked_files(ROOT) if (ROOT / name).is_file()]


def names_in(text):
    """The names of files in logs/ that a text holds."""
    names = {name.rstrip(".") for pattern in NAMED for name in pattern.findall(text)}
    return names - {""}


def is_covered(name, known):
    pattern = ".*".join(re.escape(part) for part in re.split(PLACEHOLDER, name))
    return any(re.fullmatch(pattern, log) for log in known)


def known_logs(script, tracked):
    in_git = {Path(name).name for name in tracked if name.startswith("logs/")}
    made = set(script.log_sources(script.server_names(tracked)))
    return in_git | made | set(script.LOG_TEMPLATES) | set(script.MADE_BY_SCRIPTS) | TASK_LOGS


@pytest.mark.parametrize("text, names", [
    ("see `logs/NEW_LOG.md`.", {"NEW_LOG.md"}),
    ("It is in logs/NEW_LOG.md.", {"NEW_LOG.md"}),
    ('ROOT / "logs/new.jsonl"', {"new.jsonl"}),
    ('ROOT / "logs" / "new.jsonl"', {"new.jsonl"}),
    ("Path('logs') / 'new.jsonl'", {"new.jsonl"}),
    ('(ROOT / "logs").glob("new*.md")', {"new*.md"}),
    ("[logs/a.md](logs/b.md), `logs/[server].md`", {"a.md", "b.md", "[server].md"}),
    ("`../../logs/new_<topic name>.md`", {"new_<topic name>.md"}),
    ("logs/steps/open/x.json", {"steps"}),
    ("`logs/`, ~/.npm/_logs/x and my-logs/x", set()),
    ("all in logs/. Or logs/...", set()),
])
def test_names_are_found_in_code_and_text(text, names):
    assert names_in(text) == names


@pytest.mark.parametrize("name, covered", [
    ("a.md", True), ("b.md", False), ("a.mdx", False), ("[server].md", True), ("task_<topic>.md", True), ("*.txt", False),
])
def test_a_name_is_covered_by_a_known_log(name, covered):
    assert is_covered(name, {"a.md", "task_x.md"}) is covered


def test_every_log_that_a_tracked_file_names_can_be_made(script, tracked):
    known = known_logs(script, tracked)
    missing = {}
    for path in tracked:
        if path.endswith(SCANNED) and "tests" not in Path(path).parts:
            for name in names_in((ROOT / path).read_text(encoding="utf-8")):
                if not is_covered(name, known):
                    missing.setdefault(name, []).append(path)
    assert not missing, "add a template to LOG_TEMPLATES or the script that makes it to MADE_BY_SCRIPTS in setup_clone.py"


def test_a_log_without_a_template_is_made_by_the_named_script(script):
    for log, maker in script.MADE_BY_SCRIPTS.items():
        assert log in names_in((ROOT / "scripts" / maker).read_text(encoding="utf-8")), (log, maker)


def test_every_tracked_template_is_used_or_known(script, tracked):
    """A new kind of template fails here: use it in setup_clone.py, or add it above."""
    templates = {name for name in tracked if "template" in name.lower() and not name.startswith("tests/")}
    logs = {f"logs/{name}" for name in [*script.LOG_TEMPLATES, *EXAMPLES_ONLY, "TASK_LOG_TEMPLATE.md"]}
    assert {name for name in templates if not name.endswith(script.JSON_TEMPLATE)} - logs == NOT_LOCAL
    assert all((ROOT / name).is_file() for name in logs)
    assert set(EXAMPLES_ONLY.values()) <= set(script.MADE_BY_SCRIPTS)


# ---------------------------------------------------------------- tool log template


def tool_log_rows(section):
    """{first name in backticks of the second or first cell: the cells} of a table in the template."""
    text = (ROOT / "logs" / "TOOL_LOG_TEMPLATE.md").read_text(encoding="utf-8")
    (part,) = [part for part in text.split("\n## ") if part.startswith(f"{section}\n")]
    rows = {}
    for line in part.splitlines():
        name = re.search(r"`((?:servers|workers)/\w+)`", line)
        if line.startswith("|") and name:
            rows[name.group(1)] = [cell.strip() for cell in line.strip("|").split("|")]
    return rows


def test_the_tool_log_template_has_every_worker_with_its_tools():
    found = {name: set(re.findall(r"`(\w+)`", cells[2])) for name, cells in tool_log_rows("Workers").items()}
    assert found == {f"workers/{worker}": set(tools) for worker, tools in workers_table().items()}


def test_the_tool_log_template_has_every_server_with_its_tools(script, tracked):
    servers = script.server_names(tracked)
    assert servers
    created = tool_log_rows("Created")
    assert set(created) == set(tool_log_rows("Servers")) == {f"servers/{server}" for server in servers}
    for server in servers:
        tools = set(re.findall(r"`(\w+)`", created[f"servers/{server}"][2]))
        assert tools and tools <= server_tool_names(server)


def test_the_tool_log_template_names_no_local_report():
    assert "output/" not in (ROOT / "logs" / "TOOL_LOG_TEMPLATE.md").read_text(encoding="utf-8")
