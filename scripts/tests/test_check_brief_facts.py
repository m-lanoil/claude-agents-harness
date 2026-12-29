"""Tests for scripts/check_brief_facts.py: what matches, what differs, what is refused without being
run, and the cases where nothing may be checked.

The script runs as a separate process from a working directory outside the repo, against a brief and
a made-up repo under tmp_path. A small driver records every command the script starts, which is how a
refused command is shown not to have run. Every call checks that no file changed."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "check_brief_facts.py"
HEADER = "| Fact | Value | Source |"
SEPARATOR = "|---|---|---|"
# build_brief puts the first row of the table on this line.
FIRST_ROW_LINE = 5
NOTES = "alpha one\n- item\nbeta|two\nalpha three\n"
STATUSES = ("match", "differs", "could not run", "check by hand", "prediction", "unverified")

# Runs the script like a plain command, and writes each command it starts to a file first.
DRIVER = """
import json, runpy, subprocess, sys
from pathlib import Path
script, calls = sys.argv[1:3]
real_run = subprocess.run
def run(argv, **options):
    with open(calls, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"argv": argv, "shell": bool(options.get("shell"))}) + "\\n")
    return real_run(argv, **options)
subprocess.run = run
sys.argv = [script, *sys.argv[3:]]
sys.path.insert(0, str(Path(script).parent))
runpy.run_path(script, run_name="__main__")
"""

# Runs main() with a time limit of one second.
SHORT_LIMIT = """
import sys
sys.path.insert(0, sys.argv[1])
import check_brief_facts
check_brief_facts.TIMEOUT_SECONDS = 1
check_brief_facts.main(sys.argv[2:])
"""

# Stands in for the listed scripts. The import would leave a bytecode file if that were allowed.
FAKE_SCRIPT = """
import sys
import helper
args = sys.argv[1:]
if "quiet" not in args:
    print("first line")
    print("second line")
    print("args: " + " ".join(args))
if "crash" in args:
    raise KeyError("made up")
while "loop" in args:
    pass
sys.exit({"1": 1, "2": 2}.get(args[0] if args else "", 0))
"""


def row(value, source, fact="A fact"):
    return f"| {fact} | {value} | {source} |"


def build_brief(rows):
    return "\n".join(["# Brief", "", HEADER, SEPARATOR, *rows, "", "Text below the table.", ""])


class Env:
    def __init__(self, tmp_path):
        self.tmp = tmp_path.resolve()
        self.repo = self.tmp / "repo"
        self.brief_path = self.tmp / "brief.md"
        self.calls_path = self.tmp / "calls.jsonl"
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.put("notes.md", NOTES)
        self.put("count.md", "hit\n" * 49)
        self.put("scripts/helper.py", "")
        for name in ("check_revisit_due", "check_docs_state", "check_imports", "other"):
            self.put(f"scripts/{name}.py", FAKE_SCRIPT)
        self.put("elsewhere/check_imports.py", FAKE_SCRIPT)
        (self.tmp / "outside.md").write_text(NOTES, encoding="utf-8")

    def put(self, name, text):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def environ(self, **extra):
        return {**os.environ, "HOME": str(self.home), **extra}

    def git(self, *args):
        names = {f"GIT_{who}_{what}": value for who in ("AUTHOR", "COMMITTER")
                 for what, value in (("NAME", "Test"), ("EMAIL", "test@example.invalid"))}
        done = subprocess.run(["git", *args], cwd=self.repo, env=self.environ(**names), capture_output=True,
                              text=True, check=True)
        return done.stdout.rstrip("\n")

    def commit(self):
        self.git("init", "-q")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "maintenance.auto", "false")  # its lock file can vanish between two files() calls
        self.git("add", ".")
        self.git("commit", "-q", "-m", "one")

    def files(self):
        return {path: path.read_bytes() for path in self.tmp.rglob("*") if path.is_file() and path != self.calls_path}

    def brief(self, *rows):
        self.brief_path.write_text(build_brief(rows), encoding="utf-8")

    def call(self, *args, **extra):
        """Run the script on the brief, or with args; done.ran lists the commands it started."""
        before = self.files()
        self.calls_path.write_text("", encoding="utf-8")
        args = args or (str(self.brief_path), "--repo-root", str(self.repo))
        done = subprocess.run([sys.executable, "-c", DRIVER, str(SCRIPT), str(self.calls_path), *args],
                              capture_output=True, text=True, cwd=self.tmp, env=self.environ(**extra), timeout=60)
        assert self.files() == before
        assert "Traceback" not in done.stderr
        calls = [json.loads(line) for line in self.calls_path.read_text(encoding="utf-8").splitlines()]
        assert not any(call["shell"] for call in calls)
        done.ran = [call["argv"] for call in calls]
        return done

    def check(self, value, source, status, **extra):
        """A brief with one row gives this status, with the exit code that belongs to it."""
        self.brief(row(value, source))
        done = self.call(**extra)
        assert done.stdout.startswith(f"line {FIRST_ROW_LINE}: {status}: A fact"), done.stdout + done.stderr
        assert done.stdout.splitlines()[1:] == [", ".join(f"{int(name == status)} {name}" for name in STATUSES)]
        assert done.returncode == (1 if status in ("differs", "could not run") else 0)
        return done

    def refused(self, source, reason):
        done = self.check("`1`", source, "check by hand")
        assert reason in done.stdout
        assert done.ran == []

    def fails(self, reason, *args, line=None):
        """The call exits 2, names the reason and the line, and checks and runs nothing."""
        done = self.call(*args)
        assert done.returncode == 2
        assert done.stdout == ""
        assert reason in done.stderr
        if line is not None:
            assert f"  line {line}: " in done.stderr
        assert done.ran == []


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


# ---------------------------------------------------------------------------
# grep
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value, command", [
    ("`2`", "grep -c alpha notes.md"),
    ("`2`", "grep -c 'alpha' ./notes.md"),
    ("`3`", "grep -cE 'alpha\\|beta' notes.md"),
    ("`3`", "grep -Ec 'alpha\\|beta' notes.md"),
    ("`3`", "grep -c -E 'alpha\\|beta' notes.md"),
    ("`3`", "grep -E -c 'alpha\\|beta' notes.md"),
    ("`1`", "grep -cF 'a\\|t' notes.md"),
    ("`1`", "grep -c 'a\\|t' notes.md"),
    ("`1`", "grep -cE 'a[\\|]t' notes.md"),
    ("`0`", "grep -c gamma notes.md"),
    ("`49`", "grep -c hit count.md"),
    ("`1` `4`", "grep -n alpha notes.md"),
    ("`1:alpha one` `4:alpha three`", "grep -n alpha notes.md"),
    ("`1`, `4:alpha three`", "grep -n alpha notes.md"),
    ("`3:beta\\|two`", "grep -nF 'beta\\|two' notes.md"),
    ("`3`", "grep -n -E '^beta' notes.md"),
    ("`(no output)`", "grep -n gamma notes.md"),
])
def test_grep_that_matches(env, value, command):
    done = env.check(value, f"`{command}`", "match")
    assert [argv[0] for argv in done.ran] == ["/usr/bin/grep"]


@pytest.mark.parametrize("value, command, shown", [
    ("`4`", "grep -c hit count.md", "stated `4`, actual `49`"),
    ("`49`", "grep -c alpha notes.md", "stated `49`, actual `2`"),
    ("`2` `2`", "grep -c alpha notes.md", "after 1 matching: stated `2`, actual nothing more"),
    ("`(no output)`", "grep -c gamma notes.md", "stated `(no output)`, actual `0`"),
    ("`1`", "grep -n alpha notes.md", "after 1 matching: stated nothing more, actual `4:alpha three`"),
    ("`4` `1`", "grep -n alpha notes.md", "stated `4` `1`, actual `1:alpha one` `4:alpha three`"),
    ("`1:alpha`", "grep -n one notes.md", "stated `1:alpha`, actual `1:alpha one`"),
    ("`alpha one`", "grep -n one notes.md", "stated `alpha one`, actual `1:alpha one`"),
    ("`1`", "grep -n gamma notes.md", "stated `1`, actual `(no output)`"),
    ("`(no output)`", "grep -n one notes.md", "stated `(no output)`, actual `1:alpha one`"),
])
def test_grep_that_differs(env, value, command, shown):
    assert f"({shown})" in env.check(value, f"`{command}`", "differs").stdout


def test_an_absolute_path_inside_the_repo_may_be_read(env):
    env.check("`2`", f"`grep -c alpha {env.repo}/notes.md`", "match")


def test_a_pattern_that_starts_with_a_hyphen_is_passed_as_a_pattern(env):
    done = env.check("`1`", "`grep -c '- item' notes.md`", "match")
    assert done.ran == [["/usr/bin/grep", "-c", "-e", "- item", str(env.repo / "notes.md")]]
    env.check("`2`", "`grep -n '[-] item' notes.md`", "match")


def test_long_lines_are_cut_where_they_differ(env):
    env.put("long.md", "a" * 300 + "X" + "b" * 300 + "\n")
    done = env.check(f"`1:{'a' * 300}Y{'b' * 300}`", "`grep -n a long.md`", "differs")
    detail = done.stdout.splitlines()[0]
    assert len(detail) < 400
    assert "aYb" in detail and "aXb" in detail


def test_many_lines_are_not_all_shown(env):
    done = env.check("`1`", "`grep -n hit count.md`", "differs")
    assert "actual `2:hit` `3:hit` `4:hit` and 45 more" in done.stdout


def test_control_characters_in_the_output_are_written_out(env):
    env.put("escape.md", "red \x1b[31m\n")
    done = env.check("`1:red`", "`grep -n red escape.md`", "differs")
    assert "`1:red \\x1b[31m`" in done.stdout


def test_a_missing_file_could_not_run(env):
    assert "the file is missing" in env.check("`0`", "`grep -c alpha gone.md`", "could not run").stdout


def test_an_invalid_pattern_could_not_run(env):
    assert "exit code 2" in env.check("`0`", "`grep -cE '(' notes.md`", "could not run").stdout


# ---------------------------------------------------------------------------
# git
# ---------------------------------------------------------------------------

def test_git_rev_parse(env):
    env.commit()
    commit = env.git("rev-parse", "--short", "HEAD")
    env.check(f"`{commit}`", "`git rev-parse --short HEAD`", "match")
    done = env.check("`0000000`", "`git rev-parse --short HEAD`", "differs")
    assert f"actual `{commit}`" in done.stdout


def test_more_backticked_values_than_output_lines_differ(env):
    env.commit()
    commit = env.git("rev-parse", "--short", "HEAD")
    done = env.check(f"`{commit}` on `main`", "`git rev-parse --short HEAD`", "differs")
    assert "after 1 matching: stated `main`, actual nothing more" in done.stdout


def test_git_status(env):
    env.commit()
    env.check("`(no output)`", "`git status --short`", "match")
    env.put("notes.md", "changed\n")
    env.put("new.md", "new\n")
    env.check("` M notes.md` `?? new.md`", "`git status --short`", "match")
    env.check("`M notes.md` `?? new.md`", "`git status --short`", "match")
    env.check("`M notes.md`", "`git status --short`", "differs")
    env.check("`(no output)`", "`git status --short`", "differs")
    branch = env.git("status", "--short", "--branch").splitlines()[0]
    for command in ("git status --short --branch", "git status --branch --short"):
        env.check(f"`{branch}` `M notes.md` `?? new.md`", f"`{command}`", "match")


def test_git_status_does_not_write_the_index(env):
    env.commit()
    path = env.repo / "notes.md"
    os.utime(path, (1, 1))  # the index now holds an old time for this file; call() compares the index
    env.check("`(no output)`", "`git status --short`", "match")


def test_git_status_does_not_start_the_program_of_the_repo_config(env):
    env.commit()
    hook = env.tmp / "hook.sh"
    hook.write_text(f'#!/bin/sh\ntouch "{env.tmp}/made"\n', encoding="utf-8")
    hook.chmod(0o755)
    env.git("config", "core.fsmonitor", str(hook))
    env.check("`(no output)`", "`git status --short`", "match")
    assert not (env.tmp / "made").exists()


def test_git_without_a_repo_could_not_run(env):
    assert "exit code 128" in env.check("`abc1234`", "`git rev-parse --short HEAD`", "could not run").stdout


def test_variables_that_change_a_result_are_not_passed_on(env):
    env.commit()
    commit = env.git("rev-parse", "--short", "HEAD")
    env.check(f"`{commit}`", "`git rev-parse --short HEAD`", "match", GIT_DIR=str(env.tmp / "gone"))
    env.check("`2`", "`grep -c alpha notes.md`", "match", GREP_OPTIONS="-v")


# ---------------------------------------------------------------------------
# Listed scripts
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["check_revisit_due", "check_docs_state", "check_imports"])
@pytest.mark.parametrize("value, arguments, status", [
    ("`first line`", "", "match"),
    ("`second line`", "", "match"),
    ("`first line` `second line`", "", "match"),
    ("`args: docs/a.md --kb=some/kb 'x'`", "docs/a.md --kb=some/kb \"'x'\"", "match"),
    ("`first line`", "1", "match"),
    ("`(no output)`", "quiet", "match"),
    ("`first`", "", "differs"),
    ("`second line` `first line`", "", "differs"),
    ("`first line` `first line`", "", "differs"),
    ("`(no output)`", "", "differs"),
    ("`first line`", "quiet", "differs"),
    ("`first line`", "2", "could not run"),
    ("`first line`", "crash", "could not run"),
    ("`(no output)`", "quiet crash", "could not run"),
])
def test_listed_scripts(env, name, value, arguments, status):
    done = env.check(value, f"`python3 scripts/{name}.py {arguments}`", status)
    assert len(done.ran) == 1
    assert done.ran[0][:3] == [sys.executable, "-B", f"scripts/{name}.py"]


def test_a_missing_script_could_not_run(env):
    (env.repo / "scripts" / "check_imports.py").unlink()
    done = env.check("`first line`", "`python3 scripts/check_imports.py`", "could not run")
    assert "the script is missing" in done.stdout


def test_a_script_that_does_not_end_could_not_run(env):
    env.brief(row("`first line`", "`python3 scripts/check_imports.py loop`"))
    done = subprocess.run([sys.executable, "-B", "-c", SHORT_LIMIT, str(SCRIPT.parent), str(env.brief_path),
                           "--repo-root", str(env.repo)],
                          capture_output=True, text=True, cwd=env.tmp, timeout=60)
    assert done.returncode == 1, done.stderr
    assert "could not run: A fact (no result after 1 seconds)" in done.stdout


# ---------------------------------------------------------------------------
# Refused and not run
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("command, reason", [
    # shell syntax
    ("grep -c alpha notes.md \\| wc -l", "shell syntax"),
    ("grep -c alpha notes.md; touch made", "shell syntax"),
    ("grep -c alpha notes.md && touch made", "shell syntax"),
    ("grep -c alpha notes.md & touch made", "shell syntax"),
    ("grep -c $(touch made) notes.md", "shell syntax"),
    ("grep -c \"$(touch made)\" notes.md", "shell syntax"),
    ("grep -c \"$HOME\" notes.md", "shell syntax"),
    ("grep -c alpha notes.md > made", "shell syntax"),
    ("grep -c alpha notes.md>made", "shell syntax"),
    ("grep -c alpha < notes.md", "shell syntax"),
    ("grep -c alpha *.md", "shell syntax"),
    ("grep -c alpha notes.md # comment", "shell syntax"),
    ("grep -c 'alpha notes.md", "not balanced"),
    ("grep -c \"alpha notes.md", "not balanced"),
    ("grep -c alpha notes.md\\", "not balanced"),
    # grep
    ("grep -r alpha .", "as an option"),
    ("grep -c -r alpha notes.md", "as an option"),
    ("grep -cr alpha notes.md", "as an option"),
    ("grep -f notes.md notes.md", "as an option"),
    ("grep -c -f notes.md notes.md", "as an option"),
    ("grep -c -fnotes.md notes.md", "as an option"),
    ("grep -c -ealpha notes.md", "as an option"),
    ("grep -c --file=notes.md notes.md", "as an option"),
    ("grep -c -- alpha notes.md", "as an option"),
    ("grep -c alpha -v", "as an option or as standard input"),
    ("grep -c alpha -", "as an option or as standard input"),
    ("grep alpha notes.md", "exactly one of -c and -n"),
    ("grep -E alpha notes.md", "exactly one of -c and -n"),
    ("grep -cn alpha notes.md", "exactly one of -c and -n"),
    ("grep -c -c alpha notes.md", "exactly one of -c and -n"),
    ("grep -cEF alpha notes.md", "at most one of -E and -F"),
    ("grep -c alpha", "one pattern and one file"),
    ("grep -c alpha notes.md count.md", "one pattern and one file"),
    ("grep -c alpha notes.md -v", "one pattern and one file"),
    ("grep -c alpha scripts", "not a regular file"),
    ("grep -c alpha ../outside.md", "outside the repo"),
    ("grep -c alpha scripts/../../outside.md", "outside the repo"),
    ("grep -c alpha ../gone.md", "outside the repo"),
    ("grep -c alpha /etc/hosts", "outside the repo"),
    # git
    ("git log -1", "are on the list"),
    ("git status", "are on the list"),
    ("git status --short notes.md", "are on the list"),
    ("git status --short --short", "are on the list"),
    ("git rev-parse HEAD", "are on the list"),
    ("git -c core.pager=true status --short", "are on the list"),
    ("git -C . status --short", "are on the list"),
    # scripts
    ("python3 scripts/other.py", "may only run"),
    ("python3 elsewhere/check_imports.py", "may only run"),
    ("python3 check_imports.py", "may only run"),
    ("python3 ./scripts/check_imports.py", "may only run"),
    ("python3 scripts/../elsewhere/check_imports.py", "may only run"),
    ("python3 -c pass", "may only run"),
    ("python3", "may only run"),
    ("python3 scripts/check_imports.py ../x", "holds '..' or an absolute path"),
    ("python3 scripts/check_imports.py --kb=a/../../x", "holds '..' or an absolute path"),
    ("python3 scripts/check_imports.py /etc", "holds '..' or an absolute path"),
    ("python3 scripts/check_imports.py --kb=/etc", "holds '..' or an absolute path"),
    ("python3 scripts/check_imports.py -k/etc", "holds '..' or an absolute path"),
    # anything else
    ("ls scripts", "'ls' is not on the list"),
    ("/usr/bin/grep -c alpha notes.md", "'/usr/bin/grep' is not on the list"),
    ("python scripts/check_imports.py", "'python' is not on the list"),
    ("LC_ALL=C grep -c alpha notes.md", "'LC_ALL=C' is not on the list"),
    ("''", "'' is not on the list"),
])
def test_refused_commands_are_not_run(env, command, reason):
    env.refused(f"`{command}`", reason)


def test_a_file_outside_the_repo_is_refused_by_absolute_path_and_by_link(env):
    env.refused(f"`grep -c alpha {env.tmp}/outside.md`", "outside the repo")
    (env.repo / "link.md").symlink_to(env.tmp / "outside.md")
    env.refused("`grep -c alpha link.md`", "outside the repo")


def test_a_listed_script_that_is_a_link_is_refused(env):
    path = env.repo / "scripts" / "check_imports.py"
    path.unlink()
    path.symlink_to(env.repo / "scripts" / "other.py")
    env.refused("`python3 scripts/check_imports.py`", "the script is a link")


@pytest.mark.parametrize("source", [
    "`grep -c `touch made` notes.md`",
    "`grep -c alpha notes.md` `grep -c beta notes.md`",
    "`grep -c alpha notes.md` and `grep -c beta notes.md`",
    "`grep -c alpha notes.md` run today",
    "``grep -c alpha notes.md``",
    "grep -c alpha notes.md",
    "counted by eye",
    "",
])
def test_a_source_that_is_not_one_backticked_command_is_refused(env, source):
    env.refused(source, "the source is not exactly one backticked command")


# ---------------------------------------------------------------------------
# Value cells, predictions and the count
# ---------------------------------------------------------------------------

def test_a_comment_after_a_value_is_reported_as_not_checked(env):
    done = env.check("`2` counted on Monday", "`grep -c alpha notes.md`", "match")
    assert done.stdout.startswith("line 5: match: A fact; not checked: counted on Monday\n")
    done = env.check("about `3`, not more", "`grep -c alpha notes.md`", "differs")
    assert "; not checked: about ... , not more\n" in done.stdout


@pytest.mark.parametrize("value, reason", [
    ("2", "the value has no backticks"),
    ("", "the value has no backticks"),
    ("`2", "not in single pairs"),
    ("``2``", "not in single pairs"),
    ("`2` `(no output)`", "next to other values"),
])
def test_a_value_that_cannot_be_compared_is_not_run(env, value, reason):
    done = env.check(value, "`grep -c alpha notes.md`", "check by hand")
    assert reason in done.stdout
    assert done.ran == []


@pytest.mark.parametrize("status", ["prediction", "unverified"])
def test_predictions_and_unverified_rows_are_not_run(env, status):
    done = env.check("`2`", f"{status}: `grep -c alpha notes.md`", status)
    assert done.ran == []


def test_every_row_is_listed_and_counted(env):
    env.brief(row("`2`", "`grep -c alpha notes.md`", "one"), row("`4`", "`grep -c hit count.md`", "two"),
              row("`1`", "`grep -c alpha gone.md`", "three"), row("none", "`ls`", "four"),
              row("`9`", "prediction, worked out", "five"), row("`9`", "unverified", "six"))
    done = env.call()
    assert done.returncode == 1
    assert done.stdout.splitlines() == [
        "line 5: match: one",
        "line 6: differs: two (stated `4`, actual `49`)",
        "line 7: could not run: three (the file is missing)",
        "line 8: check by hand: four (the value has no backticks)",
        "line 9: prediction: five",
        "line 10: unverified: six",
        "1 match, 1 differs, 1 could not run, 1 check by hand, 1 prediction, 1 unverified",
    ]
    assert len(done.ran) == 2


def test_rows_left_to_check_by_hand_keep_exit_0(env):
    env.brief(row("`2`", "`grep -c alpha notes.md`"), row("none", "`ls`"), row("`9`", "prediction"))
    assert env.call().returncode == 0


def test_all_fact_tables_are_read_and_other_tables_are_not(env):
    env.brief(row("`2`", "`grep -c alpha notes.md`"), "", "| URL | Target | Scope |", SEPARATOR,
              row("`7`", "`grep -c alpha notes.md`"), "", HEADER, SEPARATOR, row("`1`", "`grep -c beta notes.md`"))
    done = env.call()
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.splitlines()[-1].startswith("2 match, 0 differs")
    assert len(done.ran) == 2


def test_the_plain_command_gives_the_same_result(env):
    env.brief(row("`2`", "`grep -c alpha notes.md`"))
    plain = subprocess.run([sys.executable, str(SCRIPT), str(env.brief_path), "--repo-root", str(env.repo)],
                           capture_output=True, text=True, cwd=env.tmp, timeout=60)
    assert (plain.returncode, plain.stdout) == (0, env.call().stdout)


def test_the_usage_text_explains_pipes(env):
    done = env.call("--help")
    assert done.returncode == 0
    assert "written \\|" in done.stdout and "[|]" in done.stdout


# ---------------------------------------------------------------------------
# Exit 2: nothing is checked and nothing is run
# ---------------------------------------------------------------------------

GOOD_ROW = row("`2`", "`grep -c alpha notes.md`")


def test_missing_brief(env):
    env.fails("brief: missing or unreadable (FileNotFoundError)")


def test_brief_that_is_not_utf8(env):
    env.brief_path.write_bytes(b"\xff\xfe")
    env.fails("missing or unreadable (UnicodeDecodeError)")


def test_brief_that_is_a_folder(env):
    env.brief_path.mkdir()
    env.fails("missing or unreadable")


def test_bad_invocation(env):
    env.brief(GOOD_ROW)
    env.fails("--repo-root is not a folder", str(env.brief_path), "--repo-root", str(env.tmp / "gone"))
    env.fails("unrecognized arguments", str(env.brief_path), "--allow", "ls")


@pytest.mark.parametrize("text", ["", "# Brief\n\nNo table.\n", "| Fact | Source |\n|---|---|\n| a | b |\n"])
def test_brief_without_a_fact_table(env, text):
    env.brief_path.write_text(text, encoding="utf-8")
    env.fails("no fact table")


def test_fact_table_without_rows(env):
    env.brief()
    env.fails("the fact table has no rows")


@pytest.mark.parametrize("bad_row, reason", [
    (row("`1`", "`grep -cE 'a|b' notes.md`"), "the row has 4 cells, expected 3"),
    ("| A fact | `2` |", "the row has 2 cells, expected 3"),
    (GOOD_ROW[:-2], "not a readable table row"),
    ("Text right below the table", "not a readable table row"),
])
def test_a_row_that_cannot_be_read(env, bad_row, reason):
    env.brief(GOOD_ROW, bad_row)
    env.fails(reason, line=FIRST_ROW_LINE + 1)


def test_a_row_cut_off_by_a_blank_line(env):
    env.brief(GOOD_ROW, "", GOOD_ROW)
    env.fails("a row outside any table", line=FIRST_ROW_LINE + 2)


@pytest.mark.parametrize("header", ["| fact | value | source |", "| Fact | Value | Source | Note |",
                                    "| **Fact** | **Value** | **Source** |", HEADER[:-2]])
def test_a_second_table_with_almost_the_right_header(env, header):
    env.brief(GOOD_ROW, "", header, SEPARATOR, GOOD_ROW)
    env.fails("almost a fact table header", line=FIRST_ROW_LINE + 2)


def test_header_without_a_separator_row(env):
    env.brief_path.write_text(f"{HEADER}\n{GOOD_ROW}\n", encoding="utf-8")
    env.fails("no separator row", line=1)


def test_only_the_first_problems_are_listed(env):
    env.brief(*["| one cell |"] * 8)
    env.fails("and 3 more")
