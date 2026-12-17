import json
import runpy
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "clean_trace.py"
ARGV0 = "clean_trace.py"
SECRET = "SECRET-TEXT-7f3a"


@pytest.fixture(scope="module")
def ns():
    return runpy.run_path(str(SCRIPT), run_name="clean_trace_under_test")


@pytest.fixture
def run_cli(ns, monkeypatch, capsys):
    """Run main() on an argv list; return (exit code, stdout lines, stderr)."""

    def run(*args):
        monkeypatch.setattr(sys, "argv", [ARGV0, *map(str, args)])
        with pytest.raises(SystemExit) as info:
            ns["main"]()
        captured = capsys.readouterr()
        return info.value.code, captured.out.splitlines(), captured.err

    return run


# Cut-down transcript lines with placeholder content; field names follow the transcript format.

def assistant_line():
    return {
        "type": "assistant", "uuid": "u-1", "parentUuid": None, "sessionId": "s-1",
        "timestamp": "2026-12-01T10:00:00.000Z", "version": "9.9.9", "entrypoint": "cli",
        "isSidechain": False, "cwd": "/home/someone/repo", "requestedModel": "example-model",
        "effort": "medium", "wireToolInputs": SECRET,
        "message": {
            "id": "msg_1", "model": "example-model", "role": "assistant", "type": "message",
            "stop_reason": "tool_use",
            "usage": {"input_tokens": 3, "output_tokens": 5, "cache_read_input_tokens": 100,
                      "cache_creation_input_tokens": 10, "service_tier": SECRET},
            "content": [
                {"type": "thinking", "thinking": SECRET, "signature": SECRET},
                {"type": "text", "text": SECRET},
                {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": SECRET}},
            ],
        },
    }


def user_line():
    return {
        "type": "user", "uuid": "u-2", "sessionId": "s-1", "timestamp": "2026-12-01T10:00:01.000Z",
        "version": "9.9.9", "isSidechain": False, "cwd": "/home/someone/repo",
        "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_1", "content": SECRET, "is_error": False},
        ]},
        "toolUseResult": {"stdout": SECRET},
        "permissionDecision": {"decision": "accept", "source": "config", "reasonType": "rule",
                               "ruleSource": SECRET},
        "sandboxViolations": [{"detail": SECRET}],
    }


def prompt_line():
    return {"type": "user", "uuid": "u-0", "sessionId": "s-1", "message": {"role": "user", "content": SECRET}}


def owner_line():
    return {"type": "session-owner", "accountUuid": SECRET, "organizationUuid": SECRET, "sessionId": "s-1"}


def cost_line():
    return {"type": "cost-state", "sessionId": "s-1", "totalCostUSD": 0.5, "totalDuration": 1000,
            "startTime": 1, "modelUsage": {"example-model": {"inputTokens": 3, "outputTokens": 5,
                                                             "costUSD": 0.5, "note": SECRET}}}


def other_lines():
    return [
        {"type": "last-prompt", "lastPrompt": SECRET, "sessionId": "s-1"},
        {"type": "ai-title", "aiTitle": SECRET, "sessionId": "s-1"},
        {"type": "attachment", "attachment": {"type": "date", "content": SECRET}, "sessionId": "s-1"},
        {"type": "api-request-blob", "message": SECRET, "sessionId": "s-1"},
        {"type": "assistant", "brandNewField": SECRET, "sessionId": "s-1"},
    ]


ALL_LINES = [assistant_line, user_line, prompt_line, owner_line, cost_line]


# transcript allowlist

@pytest.mark.parametrize("builder", ALL_LINES)
def test_transcript_line_keeps_no_text_ids_or_tool_data(ns, builder):
    cleaned = ns["clean_transcript_line"](builder())
    assert SECRET not in json.dumps(cleaned)


def test_other_transcript_lines_keep_no_text(ns):
    for line in other_lines():
        assert SECRET not in json.dumps(ns["clean_transcript_line"](line))


def test_assistant_line_keeps_metadata(ns):
    cleaned = ns["clean_transcript_line"](assistant_line())
    assert cleaned["message"]["id"] == "msg_1"
    assert cleaned["message"]["usage"] == {"input_tokens": 3, "output_tokens": 5,
                                           "cache_read_input_tokens": 100,
                                           "cache_creation_input_tokens": 10}
    assert cleaned["message"]["content"] == [
        {"type": "thinking"}, {"type": "text"}, {"type": "tool_use", "id": "toolu_1", "name": "Bash"},
    ]
    assert cleaned["effort"] == "medium"
    assert cleaned["isSidechain"] is False
    assert "cwd" not in cleaned


def test_user_line_keeps_counts_and_decision(ns):
    cleaned = ns["clean_transcript_line"](user_line())
    assert cleaned["message"]["content"] == [{"type": "tool_result", "tool_use_id": "toolu_1", "is_error": False}]
    assert cleaned["permissionDecision"] == {"decision": "accept", "source": "config", "reasonType": "rule"}
    assert cleaned["sandboxViolationCount"] == 1
    assert "toolUseResult" not in cleaned


def test_string_prompt_becomes_a_typed_placeholder(ns):
    cleaned = ns["clean_transcript_line"](prompt_line())
    assert cleaned["message"]["content"] == [{"type": "text"}]


def test_cost_state_keeps_numbers_only(ns):
    cleaned = ns["clean_transcript_line"](cost_line())
    assert cleaned["totalCostUSD"] == 0.5
    assert cleaned["totalDuration"] == 1000
    assert cleaned["modelUsage"] == {"example-model": {"inputTokens": 3, "outputTokens": 5, "costUSD": 0.5}}


def test_unknown_field_is_dropped(ns):
    cleaned = ns["clean_transcript_line"]({"type": "assistant", "brandNewField": "x"})
    assert cleaned == {"type": "assistant"}


# identifying keys, paths and names

def test_account_org_and_cwd_dropped_at_any_depth(ns, tmp_path):
    cleaner = ns["Cleaner"](tmp_path)
    value = {"a": [{"cwd": "x", "accountUuid": "y", "organizationUuid": "z", "keep": 1}], "cwd": "x"}
    assert cleaner.value(value) == {"a": [{"keep": 1}]}


def test_paths_under_repo_root_become_relative(ns, tmp_path):
    cleaner = ns["Cleaner"](tmp_path)
    assert cleaner.text(f"{tmp_path}/output/report.md") == "output/report.md"
    assert cleaner.text(f"wrote {tmp_path}/a/b.md and {tmp_path}") == "wrote a/b.md and ."


def test_resolved_repo_root_also_becomes_relative(ns, tmp_path):
    cleaner = ns["Cleaner"](tmp_path)
    assert cleaner.text(f"{tmp_path.resolve()}/x.md") == "x.md"


@pytest.mark.parametrize("text", [
    "see /etc/hosts now",
    "open ~/notes/plan.md",
    "/home/someone/other/file.py",
])
def test_other_absolute_paths_are_redacted(ns, tmp_path, text):
    cleaned = ns["Cleaner"](tmp_path).text(text)
    assert "<redacted-path>" in cleaned
    assert "hosts" not in cleaned and "notes" not in cleaned and "someone" not in cleaned


def test_sibling_of_repo_root_is_redacted_not_relativised(ns, tmp_path):
    cleaned = ns["Cleaner"](tmp_path).text(f"{tmp_path}-other/x.md")
    assert cleaned == "<redacted-path>"


@pytest.mark.parametrize("text", [
    "https://example.org/docs/page.html",
    "output/intermediate/report.md",
    "n/a",
    "1-3 claims",
])
def test_urls_relative_paths_and_plain_text_unchanged(ns, tmp_path, text):
    assert ns["Cleaner"](tmp_path).text(text) == text


# file URLs, glued paths and projects-folder names

HOME = "/home-like/some.one"


@pytest.fixture
def home_cleaner(ns, tmp_path):
    return ns["Cleaner"](tmp_path, home=HOME)


def test_file_url_under_repo_root_becomes_relative(home_cleaner, tmp_path):
    assert home_cleaner.text(f"open file://{tmp_path}/out/a.md now") == "open out/a.md now"
    assert home_cleaner.text(f"[r](file://localhost{tmp_path}/out/a.md)") == "[r](out/a.md)"
    assert home_cleaner.text(f"FILE://{tmp_path}") == "."
    assert home_cleaner.text(f"file:{tmp_path.resolve()}/x.md") == "x.md"


@pytest.mark.parametrize("text, cleaned", [
    ("see file:///etc/hosts now", "see <redacted-path> now"),
    ("[r](file:///home-like/some.one/a.md)", "[r](<redacted-path>)"),
    ("file://localhost/srv/x", "<redacted-path>"),
])
def test_other_file_urls_are_redacted(home_cleaner, text, cleaned):
    assert home_cleaner.text(text) == cleaned


def test_file_url_next_to_repo_root_is_redacted(home_cleaner, tmp_path):
    assert home_cleaner.text(f"file://{tmp_path}-other/x.md") == "<redacted-path>"


@pytest.mark.parametrize("text, cleaned", [
    ("x/home-like/some.one/notes.md", "x<redacted-path>"),
    ("src//home-like/some.one/a b", "src/<redacted-path> b"),
    ("x:/home-like/some.one/a", "x:<redacted-path>"),
    ("x/HOME-LIKE/Some.One/a", "x<redacted-path>"),
    ("word/home-like/some.one", "word<redacted-path>"),
    ("x/~/notes/plan.md", "x/<redacted-path>"),
    ("notes~/plan.md", "notes<redacted-path>"),
    ("see host:/Volumes/ClientName/data", "see host:<redacted-path>"),
    ("see profile:/x and file.md: done", "see profile:<redacted-path> and file.md: done"),
])
def test_paths_glued_after_a_word_or_slash_are_redacted(home_cleaner, text, cleaned):
    assert home_cleaner.text(text) == cleaned


def test_repo_root_glued_after_a_word_is_redacted(home_cleaner, tmp_path):
    assert home_cleaner.text(f"x{tmp_path}/out/a.md") == "x<redacted-path>"


def test_longer_name_than_the_home_is_not_the_home(home_cleaner):
    # Not the home directory, and after a word it reads as a relative path: kept.
    assert home_cleaner.text("x/home-like/some.onex/a") == "x/home-like/some.onex/a"


@pytest.mark.parametrize("text, cleaned", [
    ("projects/-home-like-some-one-repo-x/abc.jsonl", "projects/<redacted-path>/abc.jsonl"),
    ("folder -HOME-LIKE-SOME-ONE here", "folder <redacted-path> here"),
    ("-home-like-some-onex stays", "-home-like-some-onex stays"),
])
def test_projects_folder_names_of_the_home_are_redacted(home_cleaner, text, cleaned):
    assert home_cleaner.text(text) == cleaned


def test_project_slug_rule(ns):
    assert ns["project_slug"]("/Users/me/a_b.c") == "-Users-me-a-b-c"


@pytest.mark.parametrize("text", [
    "https://example.org/docs/page.html",
    "http://localhost:8000/a/b",
    "output/intermediate/report.md",
    "n/a and 1-3 claims",
])
def test_urls_and_relative_paths_unchanged_with_a_home(home_cleaner, text):
    assert home_cleaner.text(text) == text


def test_has_other_path(home_cleaner, tmp_path):
    assert home_cleaner.has_other_path("file:///etc/hosts")
    assert home_cleaner.has_other_path("x/home-like/some.one/a")
    assert home_cleaner.has_other_path(f"x{tmp_path}")
    assert home_cleaner.has_other_path("-home-like-some-one-repo")
    assert not home_cleaner.has_other_path("/etc/hosts and https://example.org/a and n/a")


def test_denylist_file_ignores_blanks_and_comments(ns, tmp_path):
    denylist = tmp_path / "names.txt"
    denylist.write_text("# local only\n\nAcme Corp\n  globex  \n", encoding="utf-8")
    assert ns["load_denylist"](denylist) == ["Acme Corp", "globex"]


def test_denylisted_names_redacted_whole_word_any_case(ns, tmp_path):
    cleaner = ns["Cleaner"](tmp_path, ["Acme Corp", "globex"])
    assert cleaner.text("Report for ACME corp and Globex, not globexian") == (
        "Report for <redacted-name> and <redacted-name>, not globexian"
    )


def test_no_denylist_leaves_names(ns, tmp_path):
    assert ns["Cleaner"](tmp_path).text("Report for Acme Corp") == "Report for Acme Corp"


def test_names_in_keys_are_redacted(ns, tmp_path):
    cleaner = ns["Cleaner"](tmp_path, ["globex"])
    assert cleaner.value({"globex model": 1}) == {"<redacted-name> model": 1}


def test_event_kind_keeps_descriptive_fields_and_relativises_refs(ns, tmp_path):
    cleaner = ns["Cleaner"](tmp_path, ["globex"])
    event = {"event": "gate", "data": {"note": "approved for Globex",
                                       "ref": {"path": f"{tmp_path}/out/a.md", "sha256": "ab" * 32}}}
    cleaned = cleaner.value(event)
    assert cleaned["data"]["note"] == "approved for <redacted-name>"
    assert cleaned["data"]["ref"] == {"path": "out/a.md", "sha256": "ab" * 32}


# command line

def test_cli_cleans_a_transcript_file(run_cli, tmp_path):
    source = tmp_path / "t.jsonl"
    rows = [json.dumps(b()) for b in ALL_LINES] + ["{not json " + SECRET]
    source.write_text("\n".join(rows) + "\n", encoding="utf-8")
    code, out, err = run_cli(source, "--kind", "transcript", "--repo-root", tmp_path)
    assert code == 0
    assert len(out) == len(ALL_LINES)
    assert all(isinstance(json.loads(line), dict) for line in out)
    assert SECRET not in "\n".join(out)
    assert f"line {len(rows)}: not valid JSON, dropped" in err
    assert SECRET not in err


def test_cli_applies_denylist_to_events(run_cli, tmp_path):
    source = tmp_path / "e.jsonl"
    source.write_text(json.dumps({"data": {"note": "for Globex", "cwd": "/x"}}) + "\n", encoding="utf-8")
    denylist = tmp_path / "names.txt"
    denylist.write_text("globex\n", encoding="utf-8")
    code, out, _ = run_cli(source, "--kind", "event", "--repo-root", tmp_path, "--denylist", denylist)
    assert code == 0
    assert json.loads(out[0]) == {"data": {"note": "for <redacted-name>"}}


def test_has_name(ns, tmp_path):
    cleaner = ns["Cleaner"](tmp_path, ["globex"])
    assert cleaner.has_name("for GLOBEX now") and not cleaner.has_name("globexian")
    assert not ns["Cleaner"](tmp_path).has_name("globex")


def test_clean_text_keeps_the_text_otherwise(ns, tmp_path):
    cleaner = ns["Cleaner"](tmp_path, ["globex"])
    text = f"# Brief\r\n\nFor Globex: see {tmp_path}/out/a.md, /etc/hosts and https://example.org/x.\n  indented n/a\n"
    assert ns["clean_text"](text, cleaner) == (
        "# Brief\r\n\nFor <redacted-name>: see out/a.md, <redacted-path> and https://example.org/x.\n  indented n/a\n"
    )


def test_cli_cleans_a_text_file(run_cli, tmp_path):
    source = tmp_path / "report.md"
    source.write_bytes(f"Report for Globex\nat {tmp_path}/x.md\n".encode())
    denylist = tmp_path / "names.txt"
    denylist.write_text("globex\n", encoding="utf-8")
    code, out, _ = run_cli(source, "--kind", "text", "--repo-root", tmp_path, "--denylist", denylist)
    assert code == 0
    assert out == ["Report for <redacted-name>", "at x.md"]


def test_cli_text_kind_refuses_non_utf8(run_cli, tmp_path):
    source = tmp_path / "blob.bin"
    source.write_bytes(b"\xff\xfe\x00")
    code, _, err = run_cli(source, "--kind", "text", "--repo-root", tmp_path)
    assert code == 2 and "not UTF-8" in err


@pytest.mark.parametrize("args", [
    [],
    ["missing.jsonl", "--kind", "event", "--repo-root", "."],
    ["{src}", "--repo-root", "."],
    ["{src}", "--kind", "other", "--repo-root", "."],
    ["{src}", "--kind", "event", "--repo-root", ".", "--denylist", "missing.txt"],
])
def test_bad_invocation_exits_2(run_cli, tmp_path, monkeypatch, args):
    source = tmp_path / "e.jsonl"
    source.write_text("{}\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    code, _, _ = run_cli(*[a.replace("{src}", str(source)) for a in args])
    assert code == 2


# a path after ":" (review 2026-12-10)

@pytest.mark.parametrize("text, found", [
    ("see host:/Volumes/ClientName/data", ["/Volumes/ClientName/data"]),
    ("PATH=/a:/b", ["/a:/b"]),
    ("https://example.org/a and http://localhost:8000/a/b", []),
])
def test_abs_path_after_a_colon_but_not_in_a_url(ns, text, found):
    assert [m.group(0) for m in ns["ABS_PATH"].finditer(text)] == found


# JSONL line ends (review 2026-12-10)

@pytest.mark.parametrize("text, lines", [
    ("", []),
    ("a", ["a"]),
    ("a\n", ["a"]),
    ("a\n\nb\r\nc\rd", ["a", "", "b", "c", "d"]),
    ("a\u2028b\u2029c\x85d\x0be\x0cf\x1cg\n", ["a\u2028b\u2029c\x85d\x0be\x0cf\x1cg"]),
])
def test_split_lines_breaks_at_universal_newlines_only(ns, text, lines):
    assert ns["split_lines"](text) == lines


def test_cli_keeps_a_raw_line_separator_inside_a_json_string(run_cli, tmp_path):
    source = tmp_path / "e.jsonl"
    source.write_text('{"data": {"note": "a\u2028b"}}\n{"data": {"note": "c"}}\n', encoding="utf-8")
    code, out, err = run_cli(source, "--kind", "event", "--repo-root", tmp_path)
    assert code == 0 and err == ""
    assert [json.loads(line) for line in out] == [{"data": {"note": "a\u2028b"}}, {"data": {"note": "c"}}]


# "~/" after ":" and the third "/" of a URL without a host (2026-12-14)

@pytest.mark.parametrize("text, found", [
    ("see host:~/data/a", ["~/data/a"]),
    ("open vscode:///Volumes/Client/a now", ["/Volumes/Client/a"]),
    ("https://code.claude.com/docs/en/hooks", []),
    ("http://localhost:8000/a/b", []),
])
def test_abs_path_after_a_colon_or_an_empty_url_host(ns, text, found):
    assert [m.group(0) for m in ns["ABS_PATH"].finditer(text)] == found


@pytest.mark.parametrize("text, cleaned", [
    ("see host:~/data/a", "see host:<redacted-path>"),
    ("open vscode:///Volumes/Client/a now", "open vscode://<redacted-path> now"),
])
def test_paths_after_a_colon_or_an_empty_url_host_are_redacted(home_cleaner, text, cleaned):
    assert home_cleaner.text(text) == cleaned


# the user name (2026-12-16)

@pytest.mark.parametrize("text, cleaned", [
    ("claude-501/pytest-of-some.one/pytest-3/a.json", "claude-501/pytest-of-<redacted-name>/pytest-3/a.json"),
    ("claude-501/pytest-of-some.one", "claude-501/pytest-of-<redacted-name>"),
    ("written by Some.One, not by some.onex or awesome.one",
     "written by <redacted-name>, not by some.onex or awesome.one"),
    ("claude-501/-home-like-some-one-repo/x", "claude-501/<redacted-path>/x"),
    ("/home-like/some.one/a and x/home-like/some.one/b", "<redacted-path> and x<redacted-path>"),
])
def test_the_user_name_is_redacted_without_a_denylist(home_cleaner, text, cleaned):
    assert home_cleaner.text(text) == cleaned
    assert not home_cleaner.has_name(cleaned)


def test_has_name_finds_the_user_name(ns, home_cleaner, tmp_path):
    assert home_cleaner.has_name("pytest-of-SOME.ONE/x") and not home_cleaner.has_name("awesome.one")
    both = ns["Cleaner"](tmp_path, ["globex"], home=HOME)
    assert both.has_name("globex") and both.text("globex and some.one") == "<redacted-name> and <redacted-name>"


def test_a_home_without_a_last_part_gives_no_name(ns, tmp_path):
    cleaner = ns["Cleaner"](tmp_path, home="/")
    assert cleaner.text("a b") == "a b" and not cleaner.has_name("a b")
