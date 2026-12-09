import re
from pathlib import Path

import pytest

WORKERS = Path(__file__).resolve().parent.parent / "workers"

SHARED = sorted(WORKERS.glob("*.md")) + sorted((WORKERS.parent / "docs" / "protocols").glob("*.md"))
# CLAUDE.md loads automatically; routing prompts are temporary and gitignored.
OWNED = sorted(
    p for p in WORKERS.glob("*/*.md") if p.name != "CLAUDE.md" and not p.name.startswith("routing_prompt_")
)


def frontmatter(path):
    match = re.match(r"---\n(.*?)\n---\n", path.read_text(encoding="utf-8"), re.DOTALL)
    assert match, f"{path.name}: no frontmatter"
    return dict(line.split(": ", 1) for line in match.group(1).splitlines())


def test_both_groups_are_found():
    assert SHARED and OWNED


@pytest.mark.parametrize("path", SHARED, ids=lambda p: p.name)
def test_shared_rule_file_declares_users_and_trigger(path):
    fields = frontmatter(path)
    assert set(fields) == {"used_by", "triggered_when"}
    assert re.fullmatch(r"\[.+\]", fields["used_by"])
    assert fields["triggered_when"].strip('" ')


@pytest.mark.parametrize("path", OWNED, ids=lambda p: p.name)
def test_worker_owned_rule_file_declares_only_a_trigger(path):
    fields = frontmatter(path)
    assert set(fields) == {"triggered_when"}
    assert fields["triggered_when"].strip('" ')
