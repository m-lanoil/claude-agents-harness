"""Tests for scripts/check_revisit_due.py: what is due, what is counted, and the cases where
nothing may be said about it.

The script runs as a separate process from a working directory outside the repo, against a made-up
log in a fake repo root and a made-up exchange. HARNESS_EXCHANGE_DIR of the shell is never passed
on, so the real exchange is not read. Made-up results pass the results schema; a test that needs a
broken file edits it after. Every call checks that no cell text and no path shows up, and that the
script changed no file."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "check_revisit_due.py"
RESULTS_SCHEMA = SCRIPT.parent.parent / "contracts" / "results.v0.1.schema.json"
EXCHANGE_VARIABLE = "HARNESS_EXCHANGE_DIR"
SECRET = "SECRET-TEXT-5c9e"
COLUMNS = ["Date", "Task type", "Worker chain", "Baseline", "Baseline estimate", "Claims fixed", "How found",
           "Used as deliverable", "Human touchpoints", "Handed off", "Extension needed", "Recurrence", "Error cost",
           "Owner time", "Eval result", "Harness issues", "Unsupported claims fixed", "Deliverable faults fixed",
           "Process errors fixed"]
SCORED = "preferred: harness; claims fixed 0/0; minutes 10/10"
VOIDED = "n/a (eval run, blind broken)"
REVISIT = "Last revisit: 2026-12-01, at 0 entries"
# With one record line, build_log puts it on line 3 and the first entry on line 7.
RECORD_LINE, FIRST_ENTRY_LINE = 3, 7


def table_row(cells):
    return "| " + " | ".join(cells) + " |"


def entry(chain="developer (1 hop)", result="n/a", cells=19, date="2026-12-02", columns=COLUMNS):
    known = {"Date": date, "Worker chain": chain, "Eval result": result}
    return table_row([known.get(name, SECRET) for name in columns][:cells] + [SECRET] * (cells - len(columns)))


def build_log(rows, records=(REVISIT,), columns=COLUMNS):
    return "\n".join(["# Track-record log", "", *records, "", table_row(columns), "|" + "---|" * len(columns), *rows,
                      "", "## Revisit history", "", f"Revisit trigger: {SECRET}", ""])


def compaction(ts, session_id="abcdef12-3456-4789-8abc-def012345678", tokens=1234):
    return {"ts": ts, "session_id": session_id, "model": "model-a", "trigger": "auto",
            "tokens_before": tokens, "tokens_after": 77}


class Env:
    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.repo = tmp_path / "repo"
        self.log_path = self.repo / "logs" / "TRACK_RECORD.md"
        self.compactions_path = self.repo / "logs" / "compactions.jsonl"
        self.log_path.parent.mkdir(parents=True)
        self.exchange = tmp_path / "exchange"
        self.exchange.mkdir()
        self.results_path = self.exchange / "results" / "eval_results.json"

    def results(self, *tasks, refused=()):
        """Write the results of the made-up tasks, after checking them against the schema."""
        validators = pytest.importorskip("jsonschema.validators")
        made = results_of(tasks, refused)
        schema = json.loads(RESULTS_SCHEMA.read_text(encoding="utf-8"))
        validators.Draft202012Validator(schema).validate(made)
        self.write_results(json.dumps(made))
        return made

    def write_results(self, text):
        self.results_path.parent.mkdir(exist_ok=True)
        self.results_path.write_text(text, encoding="utf-8")

    def log(self, rows, records=(REVISIT,), columns=COLUMNS):
        self.log_path.write_text(build_log(rows, records, columns), encoding="utf-8")

    def compactions(self, *entries):
        self.compactions_path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")

    def files(self):
        return {path: path.read_bytes() for path in self.tmp.rglob("*") if path.is_file()}

    def call(self, option=True, variable=None):
        """option: the folder for --exchange, True for the made-up exchange, None for no option.
        variable: the value of HARNESS_EXCHANGE_DIR, None for unset."""
        before = self.files()
        environ = {name: value for name, value in os.environ.items() if name != EXCHANGE_VARIABLE}
        if variable is not None:
            environ[EXCHANGE_VARIABLE] = str(variable)
        extra = [] if option is None else ["--exchange", str(self.exchange if option is True else option)]
        done = subprocess.run([sys.executable, str(SCRIPT), "--repo-root", str(self.repo), *extra],
                              capture_output=True, text=True, cwd=self.tmp, timeout=60, env=environ)
        shown = done.stdout + done.stderr
        assert self.files() == before
        assert SECRET not in shown and str(self.tmp) not in shown
        assert "Traceback" not in shown
        return done

    def fails(self, reason, line=None):
        """The call exits 2, names the reason and the line, and says nothing about what is due."""
        done = self.call()
        assert done.returncode == 2
        assert done.stdout == ""
        assert reason in done.stderr
        if line is not None:
            assert f"logs/TRACK_RECORD.md line {line}: " in done.stderr
        return done


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


# ---------------------------------------------------------------------------
# Revisit
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("since, code, line", [
    (19, 0, "revisit: 1 entries left, due at entry 23 (22 now; last revisit 2026-12-01 at 3)\n"),
    (20, 1, "revisit due: 23 entries, due at entry 23 (last revisit 2026-12-01 at 3)\n"),
    (21, 1, "revisit due: 24 entries, due at entry 23 (last revisit 2026-12-01 at 3)\n"),
])
def test_revisit_is_due_20_entries_after_the_last(env, since, code, line):
    env.log([entry()] * (3 + since), records=["Last revisit: 2026-12-01, at 3 entries"])
    done = env.call()
    assert done.returncode == code, done.stderr
    assert done.stdout.startswith(line)


@pytest.mark.parametrize("count, code, start", [(19, 0, "revisit: 1 entries left"), (20, 1, "revisit due: ")])
def test_without_a_revisit_line_the_count_starts_at_0_and_says_so(env, count, code, start):
    env.log([entry()] * count, records=[])
    done = env.call()
    assert done.returncode == code
    assert done.stdout.startswith(start)
    assert "no revisit is recorded" in done.stdout


def test_an_entry_below_the_table_still_counts(env):
    env.log([entry()] * 19)
    with env.log_path.open("a", encoding="utf-8") as handle:
        handle.write(entry() + "\n")
    assert env.call().returncode == 1


def test_rows_of_another_table_are_no_entries(env):
    env.log([entry()] * 19)
    with env.log_path.open("a", encoding="utf-8") as handle:
        handle.write("\n| Topic | Note |\n|---|---|\n| one | two |\n")
    assert env.call().returncode == 0


# ---------------------------------------------------------------------------
# Revisit: entries that used subagents
# ---------------------------------------------------------------------------

USED = "developer (1 hop, with subagents)"
NEAR_MISS_NOTE = "'Worker chain' mentions subagents without the words 'with subagents', not counted"


def under(count):
    return f"subagent entries since the last revisit: {count} of 3"


def due(count):
    return (f"review due: subagents: {count} entries with subagents since the last revisit, due at 3; "
            "it reviews subagent use only")


def chains(marks):
    """One entry for each letter of marks: "s" used subagents, "-" did not."""
    return [entry(chain=USED) if mark == "s" else entry() for mark in marks]


@pytest.mark.parametrize("count, code, line", [(2, 0, under(2)), (3, 1, due(3)), (4, 1, due(4))])
def test_revisit_is_due_at_3_entries_with_subagents(env, count, code, line):
    env.log([entry(chain=USED)] * count + [entry()])
    done = env.call()
    assert done.returncode == code, done.stderr
    assert done.stdout.startswith(f"revisit: {19 - count} entries left, due at entry 20 "
                                  f"({count + 1} now; last revisit 2026-12-01 at 0)\n{line}\n")
    assert "note:" not in done.stdout


@pytest.mark.parametrize("marks, at, code, line", [
    ("sss--", 3, 0, under(0)),
    ("ssss-s", 3, 0, under(2)),
    ("sssss-s", 3, 1, due(3)),
    ("-sss-", 2, 0, under(2)),
    ("-ssss", 2, 1, due(3)),
    ("sss", 3, 0, under(0)),
])
def test_only_entries_after_the_nth_count(env, marks, at, code, line):
    env.log(chains(marks), records=[f"Last revisit: 2026-12-01, at {at} entries"])
    done = env.call()
    assert done.returncode == code, done.stderr
    assert done.stdout.splitlines()[1] == line


@pytest.mark.parametrize("count, code, line", [(2, 0, under(2)), (3, 1, due(3))])
def test_without_a_revisit_line_every_entry_with_subagents_counts(env, count, code, line):
    env.log([entry(chain=USED)] * count, records=[])
    done = env.call()
    assert done.returncode == code, done.stderr
    assert done.stdout.splitlines()[1] == line


@pytest.mark.parametrize("marks, code, line", [("ssss", 0, under(2)), ("sssss", 1, due(3))])
def test_a_revisit_line_below_the_table_is_applied_to_the_rows_above(env, marks, code, line):
    env.log(chains(marks), records=[])
    with env.log_path.open("a", encoding="utf-8") as handle:
        handle.write("Last revisit: 2026-12-01, at 2 entries\n")
    done = env.call()
    assert done.returncode == code, done.stderr
    assert done.stdout.splitlines()[1] == line


def test_an_entry_with_subagents_below_the_table_counts(env):
    env.log([entry(chain=USED)] * 2)
    with env.log_path.open("a", encoding="utf-8") as handle:
        handle.write(entry(chain=USED) + "\n")
    done = env.call()
    assert done.returncode == 1
    assert done.stdout.splitlines()[1] == due(3)


@pytest.mark.parametrize("used, line", [(2, under(2)), (3, due(3))])
def test_20_entries_stay_due_whatever_the_subagent_count(env, used, line):
    env.log([entry(chain=USED)] * used + [entry()] * (20 - used))
    done = env.call()
    assert done.returncode == 1
    assert done.stdout.startswith("revisit due: 20 entries, due at entry 20 (last revisit 2026-12-01 at 0)\n"
                                  f"{line}\n")


@pytest.mark.parametrize("words", ["with subagents", "With Subagents", "WITH SUBAGENTS", "with subAgents"])
def test_the_counted_words_match_in_any_letter_case(env, words):
    env.log([entry(chain=f"developer (1 hop, {words})")] * 3)
    done = env.call()
    assert done.returncode == 1
    assert done.stdout.splitlines()[1] == due(3)
    assert "note:" not in done.stdout


def test_an_entry_counts_once_however_many_workers_used_subagents(env):
    env.log([entry(chain="developer (with subagents), researcher (with subagents), scout (with subagents)")] * 2)
    done = env.call()
    assert done.returncode == 0
    assert done.stdout.splitlines()[1] == under(2)


@pytest.mark.parametrize("chain", [
    "developer (without subagents)",
    "developer (Without Subagents)",
    "developer (without sub-agents)",
    "developer (without subagent)",
])
def test_without_subagents_is_neither_counted_nor_noted(env, chain):
    env.log([entry(chain=chain)] * 3)
    done = env.call()
    assert done.returncode == 0
    assert done.stdout.splitlines()[1] == under(0)
    assert "note:" not in done.stdout


@pytest.mark.parametrize("chain", [
    "developer (subagents)",
    "developer (with sub-agents)",
    "developer (with subagent)",
    "developer (1 Sub-Agent)",
    "developer (with  subagents)",
    "developer (without subagents), scout (used subagents)",
])
def test_subagents_in_other_words_are_noted_and_not_counted(env, chain):
    env.log([entry(chain=chain)] * 3)
    done = env.call()
    assert done.returncode == 0
    assert done.stdout.splitlines()[1] == under(0)
    for number in range(FIRST_ENTRY_LINE, FIRST_ENTRY_LINE + 3):
        assert f"note: line {number}: {NEAR_MISS_NOTE}\n" in done.stdout
    assert chain not in done.stdout


def test_near_misses_before_the_last_revisit_are_not_noted(env):
    env.log([entry(chain="developer (subagents)")] * 2, records=["Last revisit: 2026-12-01, at 1 entries"])
    done = env.call()
    assert done.returncode == 0
    assert done.stdout.count("note:") == 1
    assert f"note: line {FIRST_ENTRY_LINE + 1}: {NEAR_MISS_NOTE}\n" in done.stdout


def test_a_counted_entry_gets_no_note_for_its_other_words(env):
    env.log([entry(chain="developer (with subagents; 2 sub-agents)")])
    done = env.call()
    assert done.stdout.splitlines()[1] == under(1)
    assert "note:" not in done.stdout


def test_the_words_in_another_cell_do_not_count(env):
    # The first filler cell is the task type.
    env.log([entry().replace(SECRET, f"{SECRET} with subagents", 1)] * 3)
    done = env.call()
    assert done.returncode == 0
    assert done.stdout.splitlines()[1] == under(0)
    assert "note:" not in done.stdout


def test_16_and_19_cell_rows_count_alike_for_subagents(env):
    env.log([entry(chain=USED, cells=16)] * 2 + [entry(chain=USED)])
    done = env.call()
    assert done.returncode == 1
    assert done.stdout.splitlines()[1] == due(3)


@pytest.mark.parametrize("row, reason", [
    (entry(chain=USED, cells=15), "the row has 15 cells"),
    (entry(chain=USED)[:-2], "not a readable table row"),
    (entry(chain=USED, date="2026-12-2"), "first cell is not a YYYY-MM-DD date"),
])
def test_an_unreadable_row_beside_3_entries_with_subagents_says_nothing_about_what_is_due(env, row, reason):
    env.log([entry(chain=USED)] * 3 + [row])
    done = env.fails(reason, line=FIRST_ENTRY_LINE + 3)
    assert "revisit due" not in done.stderr and "subagent" not in done.stderr


# ---------------------------------------------------------------------------
# Eval reviews
# ---------------------------------------------------------------------------

def review(count, worker="developer", date="2026-12-02"):
    return f"Last eval review: {worker}, {date}, at {count} evals"


@pytest.mark.parametrize("scored, reviews, due", [
    (4, [], False),
    (5, [], True),
    (6, [], True),
    (10, [], True),
    (4, [review(0)], False),
    (5, [review(4)], True),
    (5, [review(5)], False),
    (6, [review(5)], False),
    (6, [review(6)], False),
    (10, [review(5)], True),
    (10, [review(6)], True),
    (10, [review(10)], False),
    (5, [review(5, worker="researcher")], True),
])
def test_eval_review_is_due_at_every_fifth_scored_eval(env, scored, reviews, due):
    env.log([entry(result=SCORED)] * scored, records=[REVISIT, *reviews])
    done = env.call()
    assert done.returncode == (1 if due else 0), done.stderr
    assert f"evals scored: developer {scored}\n" in done.stdout
    assert ("eval review due: developer" in done.stdout) == due
    assert ("eval review: none due" in done.stdout) == (not due)


@pytest.mark.parametrize("reviews", [
    [review(5, date="2026-12-01"), review(10, date="2026-12-05")],
    [review(10, date="2026-12-05"), review(5, date="2026-12-01")],
    [review(5), review(10)],
])
def test_the_latest_review_line_of_a_worker_counts(env, reviews):
    env.log([entry(result=SCORED)] * 10, records=[REVISIT, *reviews])
    assert env.call().returncode == 0


def test_a_review_line_above_the_scored_count_is_noted(env):
    env.log([entry(result=SCORED)] * 4, records=[REVISIT, review(5)])
    done = env.call()
    assert done.returncode == 0
    assert "note: the last eval review of developer counts 5 evals, but 4 are scored now" in done.stdout


def test_voided_declined_and_not_run_evals_are_not_scored(env):
    results = [SCORED] * 4 + [VOIDED, "declined", "n/a", "n/a (eligible, not due)"]
    env.log([entry(result=result) for result in results])
    done = env.call()
    assert done.returncode == 0
    assert "evals scored: developer 4\n" in done.stdout
    assert "note:" not in done.stdout


@pytest.mark.parametrize("result", ["", "Preferred: harness", f"voided {SECRET}"])
def test_an_eval_result_in_no_known_form_is_noted(env, result):
    env.log([entry(result=result)])
    done = env.call()
    assert done.returncode == 0
    assert "evals scored: none\n" in done.stdout
    assert f"note: line {FIRST_ENTRY_LINE}: 'Eval result' is in no known form" in done.stdout


def test_the_main_worker_is_the_first_of_the_chain(env):
    chains = ["scout, researcher, developer (3 hops)", "researcher (1 hop), developer", "none (orchestrator)",
              "orchestrator build; developer (2 hops)", "content", "architect", "developer"]
    env.log([entry(chain=chain, result=SCORED) for chain in chains])
    done = env.call()
    assert done.returncode == 0, done.stderr
    assert ("evals scored: developer 1, architect 1, content 1, researcher 1, scout 1, orchestrator 2\n"
            in done.stdout)


def test_16_and_19_cell_rows_count_alike(env):
    env.log([entry(result=SCORED, cells=16)] * 3 + [entry(result=SCORED)] * 2)
    done = env.call()
    assert done.returncode == 1
    assert "revisit: 15 entries left" in done.stdout
    assert "eval review due: developer (5 scored; no review is recorded)" in done.stdout


def test_columns_are_found_by_name(env):
    columns = [COLUMNS[0], *COLUMNS[:0:-1]]
    env.log([entry(chain="scout", result=SCORED, columns=columns)], columns=columns)
    assert "evals scored: scout 1\n" in env.call().stdout


def test_an_escaped_pipe_does_not_split_a_cell(env):
    env.log([entry(chain="developer \\| scout", result=SCORED)])
    assert "evals scored: developer 1\n" in env.call().stdout


# ---------------------------------------------------------------------------
# Compactions
# ---------------------------------------------------------------------------

def test_compactions_from_the_revisit_date_on_are_listed_and_make_nothing_due(env):
    env.log([entry()])
    env.compactions(compaction("2026-11-30T23:59:59.000Z", tokens=111), compaction("2026-12-03T08:00:00.000Z"),
                    compaction("2026-12-01T00:00:00.000Z", tokens=222))
    done = env.call()
    assert done.returncode == 0
    assert ("compactions since 2026-12-01: 2\n"
            "  2026-12-01T00:00:00.000Z abcdef12 model-a auto tokens_before=222\n"
            "  2026-12-03T08:00:00.000Z abcdef12 model-a auto tokens_before=1234\n") in done.stdout
    assert "abcdef12-" not in done.stdout and "=111" not in done.stdout
    assert "a person must judge" in done.stdout and "scripts/context_size.py" in done.stdout


def test_without_a_revisit_every_compaction_is_listed(env):
    env.log([entry()], records=[])
    env.compactions(compaction("2026-01-01T00:00:00.000Z"))
    assert "compactions saved (no revisit is recorded): 1\n" in env.call().stdout


def test_a_missing_compaction_file_is_not_reported_as_0(env):
    env.log([entry()])
    done = env.call()
    assert done.returncode == 0
    assert "no compaction file" in done.stdout
    assert "compactions since" not in done.stdout


def test_an_unreadable_compaction_file_is_reported_and_keeps_the_exit_code(env):
    env.log([entry()] * 20)
    env.compactions_path.write_bytes(b"\xff\xfe")
    done = env.call()
    assert done.returncode == 1
    assert "compactions: not checked, the file could not be read (UnicodeDecodeError)" in done.stdout


def test_saved_lines_that_cannot_be_read_are_counted(env):
    env.log([entry()])
    env.compactions(compaction("2026-12-03T08:00:00.000Z"), compaction(None), compaction("yesterday"), [1])
    with env.compactions_path.open("a", encoding="utf-8") as handle:
        handle.write('{"ts": "2026')
    done = env.call()
    assert "compactions since 2026-12-01: 1\n" in done.stdout
    assert "4 saved line(s) could not be read" in done.stdout


# ---------------------------------------------------------------------------
# Exit 2: nothing is said about what is due
# ---------------------------------------------------------------------------

def test_missing_log(env):
    env.fails("logs/TRACK_RECORD.md: missing or unreadable (FileNotFoundError)")


def test_log_that_is_not_utf8(env):
    env.log_path.write_bytes(b"\xff\xfe" + SECRET.encode("utf-8"))
    env.fails("missing or unreadable (UnicodeDecodeError)")


def test_log_that_is_a_folder(env):
    env.log_path.mkdir()
    env.fails("missing or unreadable")


@pytest.mark.parametrize("text", ["", f"# Track-record log\n\n{SECRET}\n"])
def test_log_without_a_header_row(env, text):
    env.log_path.write_text(text, encoding="utf-8")
    env.fails("no header row")


@pytest.mark.parametrize("name", ["Worker chain", "Eval result"])
def test_header_without_a_needed_column(env, name):
    columns = [SECRET if column == name else column for column in COLUMNS]
    env.log([entry()], columns=columns)
    env.fails(f"the header row has no column {name}", line=5)


@pytest.mark.parametrize("record", [
    f"Last revisit: {SECRET}",
    "Last revisit: 2026-12-01 at 0 entries",
    "Last revisit: 2026-12-01, at 0",
    "Last revisit: 2026-12-01, at many entries",
    "Last revisit: 2026-02-30, at 0 entries",
    "last revisit: 2026-12-01, at 0 entries",
    "- Last revisit: 2026-12-01, at 0 entries",
])
def test_malformed_revisit_line(env, record):
    env.log([entry()], records=[record])
    env.fails('malformed "Last revisit" line', line=RECORD_LINE)


@pytest.mark.parametrize("record", [
    f"Last eval review: {SECRET}",
    "Last eval review: developer, 2026-12-01",
    "Last eval review: tester, 2026-12-01, at 5 evals",
    "Last eval review: developer, 2026-13-01, at 5 evals",
    "Last eval review: developer, 2026-12-01, at 5 entries",
])
def test_malformed_eval_review_line(env, record):
    env.log([entry()], records=[record])
    env.fails('malformed "Last eval review" line', line=RECORD_LINE)


def test_second_revisit_line(env):
    env.log([entry()], records=[REVISIT, "Last revisit: 2026-12-05, at 1 entries"])
    env.fails('a second "Last revisit" line', line=RECORD_LINE + 1)


def test_revisit_count_above_the_entries_in_the_log(env):
    env.log([entry()] * 2, records=["Last revisit: 2026-12-01, at 3 entries"])
    env.fails("counts 3 entries, but the log holds 2", line=RECORD_LINE)


@pytest.mark.parametrize("cells", [15, 17, 18, 20])
def test_row_with_another_cell_count(env, cells):
    env.log([entry(), entry(cells=cells)])
    env.fails(f"the row has {cells} cells; expected 16 or 19", line=FIRST_ENTRY_LINE + 1)


@pytest.mark.parametrize("chain", ["", f"{SECRET}, developer", "developers", "2 hops: developer"])
def test_chain_whose_main_worker_cannot_be_told(env, chain):
    env.log([entry(chain=chain)])
    env.fails("'Worker chain' does not start with a known worker", line=FIRST_ENTRY_LINE)


@pytest.mark.parametrize("row, reason", [
    (entry(date="2026-12-2"), "first cell is not a YYYY-MM-DD date"),
    (entry()[:-2], "not a readable table row"),
    (entry()[2:], "not a readable table row"),
])
def test_line_in_the_table_that_is_not_a_readable_entry(env, row, reason):
    env.log([entry(), row])
    env.fails(reason, line=FIRST_ENTRY_LINE + 1)


def test_only_the_first_problems_are_listed(env):
    env.log([entry(cells=15)] * 8)
    done = env.fails("and 3 more")
    assert len(done.stderr.splitlines()) == 7


# ---------------------------------------------------------------------------
# The built log
# ---------------------------------------------------------------------------

BUILT_COLUMNS = ["Date", "Task ID", "Worker chain", "Eval result", "Harness issues"]
# With build_built's layout the header is on line 3 and the first row on line 5.
FIRST_BUILT_LINE = 5


def built_row(task_id="2026-12-03-built-task", chain="developer (1 hop)", result="n/a", date="2026-12-03"):
    return table_row([date, task_id, chain, result, SECRET])


def build_built(rows, listed=("None.",), columns=BUILT_COLUMNS):
    return "\n".join(["Generated by a script.", "", table_row(columns), "|" + "---|" * len(columns), *rows,
                      "", "## Not built", "", *listed, ""])


def write_built(env, rows, listed=("None.",), columns=BUILT_COLUMNS):
    (env.log_path.parent / "TRACK_RECORD_BUILT.md").write_text(build_built(rows, listed, columns), encoding="utf-8")


def write_trace(env, task_id, events=("task_opened", "outcome"), version="0.3", extra=""):
    path = env.repo / "output" / "intermediate_outputs" / "topic_x" / f"trace_live_{task_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"schema_version": version, "event": name, "task_id": task_id, "data": {"note": SECRET}})
             for name in events]
    path.write_text("".join(line + "\n" for line in lines) + extra, encoding="utf-8")


def test_built_rows_continue_the_count(env):
    env.log([entry()] * 10)
    write_built(env, [built_row()] * 5)
    done = env.call()
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("revisit: 5 entries left, due at entry 20 (15 now; ")
    assert "no built log" not in done.stdout


def test_a_built_row_makes_a_revisit_due(env):
    env.log([entry()] * 19)
    write_built(env, [built_row()])
    done = env.call()
    assert done.returncode == 1
    assert done.stdout.startswith("revisit due: 20 entries, due at entry 20 ")


def test_the_revisit_line_may_count_built_rows(env):
    env.log([entry()] * 2, records=["Last revisit: 2026-12-01, at 4 entries"])
    write_built(env, [built_row()] * 3)
    done = env.call()
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("revisit: 19 entries left, due at entry 24 (5 now; ")


def test_revisit_count_above_both_logs(env):
    env.log([entry()] * 2, records=["Last revisit: 2026-12-01, at 9 entries"])
    write_built(env, [built_row()] * 3)
    env.fails("counts 9 entries, but the logs hold 5", line=RECORD_LINE)


@pytest.mark.parametrize("at, code, line", [(3, 0, under(2)), (2, 1, due(3))])
def test_a_built_subagent_row_before_and_after_the_revisit_position(env, at, code, line):
    env.log([entry()] * 2, records=[f"Last revisit: 2026-12-01, at {at} entries"])
    write_built(env, [built_row(chain=USED)] * 3)
    done = env.call()
    assert done.returncode == code, done.stderr
    assert done.stdout.splitlines()[1] == line


def test_a_scored_eval_in_a_built_row(env):
    env.log([entry(result=SCORED)] * 4)
    write_built(env, [built_row(result=SCORED)])
    done = env.call()
    assert done.returncode == 1
    assert "eval review due: developer (5 scored; " in done.stdout


def test_notes_on_a_built_row_name_the_built_file(env):
    env.log([entry()])
    write_built(env, [built_row(chain="developer (subagents)", result=SECRET)])
    done = env.call()
    place = f"logs/TRACK_RECORD_BUILT.md line {FIRST_BUILT_LINE}"
    assert f"note: {place}: {NEAR_MISS_NOTE}\n" in done.stdout
    assert f"note: {place}: 'Eval result' is in no known form" in done.stdout


# ---------------------------------------------------------------------------
# Closed tasks without a row
# ---------------------------------------------------------------------------

def test_a_closed_task_without_a_row_is_listed_with_its_reason(env):
    env.log([entry()])
    write_built(env, [built_row(task_id="2026-12-03-has-row")],
                listed=["- 2026-12-04-refused, delivery 2: a hop has no brief"])
    for task_id in ("2026-12-03-has-row", "2026-12-04-refused", "2026-12-05-not-there"):
        write_trace(env, task_id)
    write_trace(env, "2026-12-06-open", events=("task_opened",))
    write_trace(env, "2026-12-07-old", version="0.2")
    write_trace(env, "2026-12-08-older", version="0.1", extra="{broken\n")
    done = env.call()
    assert done.returncode == 0, done.stderr
    listed = [line for line in done.stdout.splitlines() if line.startswith("closed task")]
    assert listed == [
        "closed task without a row: 2026-12-04-refused: a hop has no brief",
        "closed task without a row: 2026-12-05-not-there: not exported, or exchange or the build has not run since",
    ]
    assert "2026-12-07-old" not in done.stdout and "2026-12-08-older" not in done.stdout


@pytest.mark.parametrize("content, words", [
    (b"\xff\xfe", "could not be read (UnicodeDecodeError)"),
    (b'{"schema_version": "0.3', "1 line(s) could not be read"),
])
def test_a_trace_file_that_cannot_be_read_is_noted(env, content, words):
    env.log([entry()])
    write_trace(env, "2026-12-05-broken")
    path = env.repo / "output" / "intermediate_outputs" / "topic_x" / "trace_live_2026-12-05-broken.jsonl"
    path.write_bytes(content)
    done = env.call()
    assert done.returncode == 0
    assert "note: output/intermediate_outputs/topic_x/trace_live_2026-12-05-broken.jsonl" in done.stdout
    assert words in done.stdout


# ---------------------------------------------------------------------------
# Eval offers
# ---------------------------------------------------------------------------

def offer(env):
    done = env.call()
    assert done.returncode == 0, done.stderr
    return [line for line in done.stdout.splitlines() if line.startswith("eval offer")]


@pytest.mark.parametrize("results, names", [
    (["n/a", "n/a (eligible, not due)", "n/a"], "developer"),
    ([SCORED, "n/a", "n/a", "n/a"], "developer"),
    (["n/a", "declined", "n/a", "n/a"], "none"),
    (["n/a", SCORED, "n/a"], "none"),
])
def test_an_eval_offer_is_due_after_3_entries_without_one(env, results, names):
    env.log([entry(result=result) for result in results])
    assert offer(env) == [f"eval offer due for an eligible task: {names}"]


def test_the_eval_offer_reads_both_logs_and_names_each_main_worker(env):
    env.log([entry(result="declined"), entry(chain="scout", result="n/a")])
    write_built(env, [built_row()] * 3 + [built_row(chain="content (1 hop)", result="declined")])
    assert offer(env) == ["eval offer due for an eligible task: developer, scout"]


# ---------------------------------------------------------------------------
# A missing or malformed built log
# ---------------------------------------------------------------------------

def test_a_missing_built_log_is_noted(env):
    env.log([entry()])
    done = env.call()
    assert done.returncode == 0
    assert "no built log (logs/TRACK_RECORD_BUILT.md): only the typed rows are counted\n" in done.stdout


def test_an_empty_built_table_is_read(env):
    env.log([entry()])
    write_built(env, [])
    done = env.call()
    assert done.returncode == 0, done.stderr
    assert "(1 now; " in done.stdout


@pytest.mark.parametrize("row, reason", [
    (built_row()[:-2], "not a readable table row"),
    (built_row(date="2026-12-3"), "first cell is not a YYYY-MM-DD date"),
    (table_row(["2026-12-03", SECRET, "developer"]), "the row has 3 cells; expected 5"),
    (built_row(chain=SECRET), "does not start with a known worker"),
])
def test_a_malformed_built_row(env, row, reason):
    env.log([entry()])
    write_built(env, [built_row(), row])
    done = env.fails(reason)
    assert f"logs/TRACK_RECORD_BUILT.md line {FIRST_BUILT_LINE + 1}: " in done.stderr


@pytest.mark.parametrize("name", ["Task ID", "Worker chain", "Eval result"])
def test_a_built_header_without_a_needed_column(env, name):
    env.log([entry()])
    write_built(env, [], columns=[SECRET if column == name else column for column in BUILT_COLUMNS])
    done = env.fails(f"the header row has no column {name}")
    assert "logs/TRACK_RECORD_BUILT.md line 3: " in done.stderr


@pytest.mark.parametrize("content, reason", [
    (b"", "no header row"),
    (b"\xff\xfe", "unreadable (UnicodeDecodeError)"),
    (None, "unreadable"),
])
def test_an_unreadable_built_log(env, content, reason):
    env.log([entry()])
    path = env.log_path.parent / "TRACK_RECORD_BUILT.md"
    if content is None:
        path.mkdir()
    else:
        path.write_bytes(content)
    done = env.fails(reason)
    assert "logs/TRACK_RECORD_BUILT.md: " in done.stderr


# ---------------------------------------------------------------------------
# Made-up eval results
# ---------------------------------------------------------------------------

RULES = ("staleness_log", "fetch_checkpoint", "fetch_budget", "source_registration", "standards_read")
RULE = "fetch_checkpoint"
MARKS = {"m": "miss", "p": "pass", "u": "unknown", "n": "not_applicable"}
TASK_A, TASK_B = "2025-03-01-first-task", "2025-03-02-second-task"
NAMED = "rules/a.md, Counting"
NO_RESULTS = "no results yet: the exchange has no results file and no delivery"


def at(minute):
    return f"2025-03-01T10:{minute:02d}:00.000000Z"


def hop(minute, mark="m", number=1, worker="developer", steps="steps-1", time=True):
    """A hop whose RULE has the result of mark; every other rule does not apply."""
    rules = {name: {"result": MARKS[mark] if name == RULE else "not_applicable", "reason": SECRET, "steps": []}
             for name in RULES}
    return {"hop": number, "worker": worker, "time": at(minute) if time else None, "harness_commit": None,
            "harness_dirty": None, "cost_usd": None, "peak_context_pct": None, "compacted": None,
            "subagent_turns": None, "step_list": None, "rules": rules,
            "events": {"brief": "brief-1", "hop_run": None, "hop_steps": steps, "hop_result": None}}


def hops(marks, start=1):
    """One hop for each letter of marks, a minute apart."""
    return [hop(start + index, mark, number=index + 1) for index, mark in enumerate(marks)]


def correction(minute, name=NAMED, fault="not_followed", verdict=None, event_id=None):
    """name: "<path>, <heading>", or None for a correction without an instruction."""
    instruction = None
    if name is None:
        fault = "none"
    else:
        path, heading = name.split(", ", 1)
        instruction = {"path": path, "heading": heading}
    return {"event_id": event_id or f"correction-{minute}", "time": at(minute), "instruction": instruction,
            "instruction_fault": fault, "context_verdict": verdict}


def task(task_id=TASK_A, hops=(), corrections=()):
    nothing = {"value": None, "known": 0, "null": 0, "event_ids": []}
    decided = {"count": 0, "event_ids": []}
    return {"task_id": task_id, "schema_version": "0.3", "date": {"value": None, "event_ids": []}, "workers": [],
            "gates": {"count": 0, "by_decision": {"approved": decided, "revised": decided, "rejected": decided}},
            "corrections": list(corrections),
            "fix_counts": {name: nothing for name in ("claims_fixed", "unsupported_claims_fixed",
                                                      "deliverable_faults_fixed", "process_errors_fixed")},
            "worker_cost_usd": nothing, "orchestrator_cost_usd": nothing, "hops": list(hops),
            "orchestrator_sessions": []}


def results_of(tasks, refused=()):
    coverage = [{"task_id": made["task_id"], "delivery": 1, "manifest_sha256": "0" * 64, "status": "evaluated",
                 "reason": None} for made in tasks]
    coverage += [{"task_id": task_id, "delivery": 1, "manifest_sha256": None, "status": "refused",
                  "reason": SECRET} for task_id in refused]
    return {"results_version": "0.1", "made_at": at(59), "harness_evals_commit": None, "harness_evals_dirty": None,
            "coverage": sorted(coverage, key=lambda entry: entry["task_id"]), "tasks": list(tasks)}


def closed(name, time, result="fixed"):
    return f"Last trigger review: {name}, {time}, {result}"


def run(env, code, *records, rows=()):
    env.log(list(rows), records=[REVISIT, *records])
    done = env.call()
    assert done.returncode == code, done.stdout + done.stderr
    return done.stdout.splitlines()


def line_of(lines, start):
    found = [line for line in lines if line.startswith(start)]
    assert len(found) == 1, lines
    return found[0]


# ---------------------------------------------------------------------------
# Rule triggers
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("marks, code, words", [
    ("pp", 0, "0 misses in 2 scorable hops"),
    ("mp", 0, "1 miss in 2 scorable hops"),
    ("mmpp", 0, "2 misses in 4 scorable hops"),
    ("mmm", 1, "3 misses in 3 scorable hops"),
    ("mmmpp", 1, "3 misses in 5 scorable hops"),
    ("mmmppp", 0, "2 misses in the last 5 of 6 scorable hops"),
    ("mmmpppp", 0, "1 miss in the last 5 of 7 scorable hops"),
    ("muunmnm", 1, "3 misses in 3 scorable hops"),
    ("mmuunn", 0, "2 misses in 2 scorable hops"),
    ("mmmppuunnu", 1, "3 misses in 5 scorable hops"),
])
def test_a_rule_is_due_at_3_misses_in_the_last_5_scorable_hops(env, marks, code, words):
    env.results(task(hops=hops(marks)))
    lines = run(env, code)
    if code:
        assert f"review due: {RULE}: {words}, due at 3 misses in 5" in lines
    else:
        assert f"{RULE}: {words}" in lines


def test_every_rule_has_a_line_when_nothing_is_due(env):
    env.results(task(hops=hops("m")))
    lines = run(env, 0)
    for rule in RULES:
        count = "1 miss in 1 scorable hop" if rule == RULE else "0 misses in 0 scorable hops"
        assert f"{rule}: {count}" in lines
    assert NO_RESULTS not in lines


@pytest.mark.parametrize("first, second, code, words", [
    # Taken task by task, the second case of each pair would give the other answer.
    ([hop(2, "p"), hop(4, "p"), hop(6, "p")], [hop(1), hop(3), hop(5)], 0, f"{RULE}: 2 misses in the last 5"),
    ([hop(4), hop(5), hop(6)], [hop(1, "p"), hop(2, "p"), hop(7, "p")], 1, f"review due: {RULE}: 3 misses"),
])
def test_hops_of_two_tasks_are_ordered_by_time(env, first, second, code, words):
    env.results(task(TASK_A, hops=first), task(TASK_B, hops=second))
    assert line_of(run(env, code), words)


def test_the_evidence_of_a_rule_is_each_miss_of_the_last_5(env):
    env.results(task(TASK_A, hops=[hop(1, number=1), hop(3, number=2, worker="scout", steps="steps-a")]),
                task(TASK_B, hops=[hop(2, "p"), hop(4, number=2, steps=None), hop(5, "p"), hop(6, "p")]))
    lines = run(env, 0)
    assert f"{RULE}: 2 misses in the last 5 of 6 scorable hops" in lines
    env.results(task(TASK_A, hops=[hop(2, number=1), hop(3, number=2, worker="scout", steps="steps-a")]),
                task(TASK_B, hops=[hop(1), hop(4, number=2, steps=None), hop(5, "p"), hop(6, "p")]))
    lines = run(env, 1)
    at_line = lines.index(f"review due: {RULE}: 3 misses in the last 5 of 6 scorable hops, due at 3 misses in 5")
    assert lines[at_line + 1:at_line + 4] == [
        f"  miss: {TASK_A}, hop 1, developer, hop_steps steps-1",
        f"  miss: {TASK_A}, hop 2, scout, hop_steps steps-a",
        f"  miss: {TASK_B}, hop 2, developer, hop_steps unknown",
    ]
    assert not lines[at_line + 4].startswith("  miss")


def test_a_hop_without_a_time_is_noted_and_not_counted(env):
    env.results(task(hops=[hop(1), hop(2, number=2), hop(3, number=3, time=False)]))
    lines = run(env, 0)
    assert f"{RULE}: 2 misses in 2 scorable hops" in lines
    assert f"note: {TASK_A} hop 3: rule results but no time, not counted" in lines


def test_a_hop_without_rules_is_neither_counted_nor_noted(env):
    env.results(task(hops=[{**hop(1, time=False), "rules": None}]))
    lines = run(env, 0)
    assert f"{RULE}: 0 misses in 0 scorable hops" in lines
    assert not [line for line in lines if line.startswith("note:")]


# ---------------------------------------------------------------------------
# Instruction and context triggers
# ---------------------------------------------------------------------------

def test_one_correction_of_an_instruction_is_not_due(env):
    env.results(task(corrections=[correction(1)]))
    lines = run(env, 0)
    assert f"{NAMED}: 1 correction" in lines
    assert "context_pressure: 0 corrections with the verdict likely" in lines


@pytest.mark.parametrize("second", [TASK_A, TASK_B])
def test_two_corrections_of_an_instruction_are_due_in_one_task_or_two(env, second):
    if second == TASK_A:
        env.results(task(corrections=[correction(1), correction(2, fault="wrong")]))
    else:
        env.results(task(TASK_A, corrections=[correction(1)]),
                    task(TASK_B, corrections=[correction(2, fault="wrong")]))
    lines = run(env, 1)
    at_line = lines.index(f"review due: {NAMED}: 2 corrections, due at 2")
    assert lines[at_line + 1:at_line + 3] == [
        f"  correction: {TASK_A}, correction-1, {at(1)}, fault not_followed",
        f"  correction: {second}, correction-2, {at(2)}, fault wrong",
    ]


def test_the_same_heading_in_two_files_is_two_instructions(env):
    env.results(task(corrections=[correction(1), correction(2, "rules/b.md, Counting")]))
    lines = run(env, 0)
    assert f"{NAMED}: 1 correction" in lines
    assert "rules/b.md, Counting: 1 correction" in lines


def test_a_heading_with_commas_is_counted_and_can_be_closed(env):
    name = "rules/a.md, Read, count, and report"
    env.results(task(corrections=[correction(1, name), correction(2, name)]))
    assert f"review due: {name}: 2 corrections, due at 2" in run(env, 1)
    assert (f"{name}: dropped by the review of 2025-03-01T11:00Z, never due"
            in run(env, 0, closed(name, "2025-03-01T11:00Z", "dropped")))


def test_corrections_without_an_instruction_and_refused_tasks_are_counted(env):
    env.results(task(corrections=[correction(1, None), correction(2, None), correction(3)]),
                refused=["2025-03-03-refused-task", "2025-03-04-refused-task"])
    lines = run(env, 0)
    assert "corrections that name no instruction, counted for none: 2" in lines
    assert "tasks the results refused, not counted: 2" in lines


@pytest.mark.parametrize("verdicts, code, words", [
    (["likely"], 0, "context_pressure: 1 correction with the verdict likely"),
    (["likely", "possible", "ruled_out", None], 0, "context_pressure: 1 correction with the verdict likely"),
    (["likely", "likely"], 1, "review due: context_pressure: 2 corrections with the verdict likely, due at 2"),
])
def test_context_pressure_is_due_at_2_likely_verdicts(env, verdicts, code, words):
    env.results(task(corrections=[correction(n, None, verdict=verdict) for n, verdict in enumerate(verdicts, 1)]))
    lines = run(env, code)
    assert words in lines
    if code:
        assert f"  correction: {TASK_A}, correction-1, {at(1)}, fault none" in lines


# ---------------------------------------------------------------------------
# Closing a review
# ---------------------------------------------------------------------------

# trigger -> (task with evidence at minutes 10 and on, the start of its due line)
KINDS = {
    RULE: (task(hops=hops("mmm", start=10)), f"review due: {RULE}: "),
    NAMED: (task(corrections=[correction(10), correction(11)]), f"review due: {NAMED}: "),
    "context_pressure": (task(corrections=[correction(10, None, verdict="likely"),
                                           correction(11, None, verdict="likely")]),
                         "review due: context_pressure: "),
}


@pytest.mark.parametrize("name", KINDS)
@pytest.mark.parametrize("result", ["fixed", "kept", "declined", "dropped"])
def test_a_review_line_closes_each_kind_of_trigger(env, name, result):
    made, due_start = KINDS[name]
    env.results(made)
    assert line_of(run(env, 1), due_start)
    lines = run(env, 0, closed(name, "2025-03-01T11:00Z", result))
    if result == "dropped":
        assert f"{name}: dropped by the review of 2025-03-01T11:00Z, never due" in lines
    elif name == NAMED:
        # An instruction without a counted correction has no line.
        assert not [found for found in lines if found.startswith(f"{NAMED}: ")]
    else:
        assert line_of(lines, f"{name}: ").endswith("since the review of 2025-03-01T11:00Z")


@pytest.mark.parametrize("name", KINDS)
@pytest.mark.parametrize("time, code", [
    ("2025-03-01T10:09:59.999999Z", 1),  # the first evidence is after it
    ("2025-03-01T10:10Z", 0),            # the first evidence is at it
    ("2025-03-01T10:10:00.000001Z", 0),  # the first evidence is before it
])
def test_only_evidence_after_the_review_time_counts(env, name, time, code):
    env.results(KINDS[name][0])
    run(env, code, closed(name, time))


@pytest.mark.parametrize("name", KINDS)
def test_a_trigger_can_be_due_again_after_fixed(env, name):
    env.results(KINDS[name][0])
    lines = run(env, 1, closed(name, "2025-03-01T09:00Z"))
    assert "since the review of 2025-03-01T09:00Z, due at" in line_of(lines, KINDS[name][1])


@pytest.mark.parametrize("records, code", [
    ([closed(RULE, "2025-03-01T11:00Z"), closed(RULE, "2025-03-01T09:00Z")], 0),
    ([closed(RULE, "2025-03-01T09:00Z"), closed(RULE, "2025-03-01T11:00Z")], 0),
    ([closed(RULE, "2025-03-01T11:00Z", "dropped"), closed(RULE, "2025-03-01T09:00Z", "kept")], 0),
    # kept after dropped starts the trigger again.
    ([closed(RULE, "2025-03-01T09:00Z", "dropped"), closed(RULE, "2025-03-01T09:30Z", "kept")], 1),
    # Of two lines with one time, the later one counts.
    ([closed(RULE, "2025-03-01T09:00Z", "dropped"), closed(RULE, "2025-03-01T09:00:00Z", "kept")], 1),
])
def test_the_latest_review_line_of_a_trigger_counts(env, records, code):
    env.results(KINDS[RULE][0])
    run(env, code, *records)


def test_a_review_of_one_trigger_leaves_the_others(env):
    env.results(task(hops=hops("mmm"), corrections=[correction(1), correction(2)]))
    lines = run(env, 1, closed(RULE, "2025-03-01T11:00Z"))
    assert line_of(lines, f"review due: {NAMED}: ")


def test_a_revisit_line_does_not_clear_a_rule_trigger(env):
    env.results(KINDS[RULE][0])
    env.log([], records=["Last revisit: 2026-12-01, at 0 entries"])
    assert env.call().returncode == 1


def test_a_trigger_review_does_not_restart_the_20_entry_count(env):
    lines = run(env, 1, closed("subagents", "2025-03-01T11:00Z"), rows=[entry()] * 20)
    assert lines[0].startswith("revisit due: 20 entries")


def test_an_instruction_that_no_correction_names_is_only_noted(env):
    env.results(task(corrections=[correction(1)]))
    lines = run(env, 0, closed("rules/a.md, Countin", "2025-03-01T11:00Z"))
    assert ("note: the trigger review of 'rules/a.md, Countin' matches no correction in the results; "
            "check the path and heading") in lines
    assert f"{NAMED}: 1 correction" in lines


@pytest.mark.parametrize("result", ["fixed", "kept", "declined"])
@pytest.mark.parametrize("dates, code, count", [
    (["2025-03-09", "2025-03-10", "2025-03-11"], 0, 2),
    (["2025-03-09", "2025-03-09", "2025-03-09"], 0, 0),
    (["2025-03-10", "2025-03-10", "2025-03-10"], 1, 3),
    (["2025-03-11", "2025-03-11", "2025-03-11"], 1, 3),
])
def test_subagent_entries_count_from_the_day_of_the_review(env, result, dates, code, count):
    rows = [entry(chain=USED, date=date) for date in dates]
    lines = run(env, code, closed("subagents", "2025-03-10T15:00Z", result), rows=rows)
    since = "since the last revisit and the review of 2025-03-10T15:00Z"
    if code:
        assert lines[1] == (f"review due: subagents: {count} entries with subagents {since}, due at 3; "
                            "it reviews subagent use only")
    else:
        assert lines[1] == f"subagent entries {since}: {count} of 3"


def test_subagent_entries_still_need_a_position_after_the_revisit(env):
    env.log([entry(chain=USED)] * 4,
            records=["Last revisit: 2026-12-01, at 2 entries", closed("subagents", "2025-03-10T15:00Z")])
    done = env.call()
    assert done.returncode == 0
    assert done.stdout.splitlines()[1].endswith(": 2 of 3")


def test_dropped_subagents_are_never_due(env):
    lines = run(env, 0, closed("subagents", "2025-03-10T15:00Z", "dropped"), rows=[entry(chain=USED)] * 5)
    assert lines[1] == "subagents: dropped by the review of 2025-03-10T15:00Z, never due"


@pytest.mark.parametrize("record, reason", [
    (f"Last trigger review: {SECRET}", "malformed"),
    ("Last trigger review: fetch_budget, 2025-03-01T10:00Z", "malformed"),
    ("Last trigger review: fetch_budget, 2025-03-01T10:00Z, done", "malformed"),
    ("Last trigger review: fetch_budget, 2025-03-01, fixed", "malformed"),
    ("Last trigger review: fetch_budget, 2025-03-01T10:00, fixed", "malformed"),
    ("Last trigger review: fetch_budget, 2025-03-01T10:00+00:00, fixed", "malformed"),
    ("Last trigger review: fetch_budget, 2025-02-30T10:00Z, fixed", "malformed"),
    ("Last trigger review: fetch_budget 2025-03-01T10:00Z, fixed", "malformed"),
    ("last trigger review: fetch_budget, 2025-03-01T10:00Z, fixed", "malformed"),
    ("- Last trigger review: fetch_budget, 2025-03-01T10:00Z, fixed", "malformed"),
    ("Last trigger review: fetch_budget, 2999-01-01T00:00Z, fixed", "holds a time in the future"),
    (f"Last trigger review: {SECRET}, 2025-03-01T10:00Z, fixed", "names no known trigger"),
    ("Last trigger review: rules/a.md, 2025-03-01T10:00Z, fixed", "names no known trigger"),
    ("Last trigger review: rules/a.txt, Counting, 2025-03-01T10:00Z, fixed", "names no known trigger"),
])
def test_a_malformed_trigger_review_line(env, record, reason):
    env.log([entry()], records=[record])
    env.fails(reason, line=RECORD_LINE)


# ---------------------------------------------------------------------------
# The exchange folder and the results
# ---------------------------------------------------------------------------

def test_the_variable_names_the_exchange_and_the_option_wins(env):
    env.results(KINDS[RULE][0])
    env.log([])
    assert env.call(option=None, variable=env.exchange).returncode == 1
    assert env.call(option=True, variable=env.tmp / "not-there").returncode == 1


@pytest.mark.parametrize("option, variable, reason", [
    (None, None, "no exchange folder"),
    (None, "", "no exchange folder"),
    ("not-there", None, "not an existing folder"),
    (None, "not-there", "not an existing folder"),
])
def test_without_an_exchange_folder_nothing_is_said(env, option, variable, reason):
    env.log([entry()] * 20)
    done = env.call(option=env.tmp / option if option else None,
                    variable=env.tmp / variable if variable else variable)
    assert done.returncode == 2 and done.stdout == ""
    assert reason in done.stderr


@pytest.mark.parametrize("folders", [[], ["traces"], [f"traces/{TASK_A}"], [f"traces/{TASK_A}/.partial-x"]])
def test_a_new_clone_has_no_results_yet(env, folders):
    for folder in folders:
        (env.exchange / folder).mkdir(parents=True)
    lines = run(env, 0)
    assert NO_RESULTS in lines
    assert f"{RULE}: 0 misses in 0 scorable hops" in lines


def cannot_use(env, reason):
    env.log([entry()] * 20)
    done = env.fails(reason)
    assert "exchange: " in done.stderr
    return done


def test_missing_results_beside_a_delivery(env):
    (env.exchange / "traces" / TASK_A / "1").mkdir(parents=True)
    cannot_use(env, "results/eval_results.json: is missing, but the exchange holds a delivery")


def test_traces_that_cannot_be_listed(env):
    (env.exchange / "traces").write_text("", encoding="utf-8")
    cannot_use(env, "traces/ of the exchange cannot be read")


def test_results_that_cannot_be_read(env):
    env.results_path.mkdir(parents=True)
    cannot_use(env, "results/eval_results.json: cannot be read")


@pytest.mark.parametrize("text", ["", SECRET, "NaN", "[" * 100000], ids=["empty", "word", "nan", "deep"])
def test_results_that_are_not_json(env, text):
    env.write_results(text)
    cannot_use(env, "results/eval_results.json: is not valid JSON")


def change(path, value=None, remove=False):
    """An edit of the results: set or remove the value at path, keys and indexes split by "/"."""
    def edit(made):
        *parents, last = [0 if part == "0" else part for part in path.split("/")]
        for part in parents:
            made = made[part]
        if remove:
            del made[last]
        else:
            made[last] = value
    return edit


HOP, CORRECTION = "tasks/0/hops/0", "tasks/0/corrections/0"
USED_FIELDS = ["results_version", "coverage", "coverage/0/status", "tasks", "tasks/0/task_id", "tasks/0/hops",
               "tasks/0/corrections", *(f"{HOP}/{key}" for key in ("hop", "worker", "time", "rules", "events")),
               f"{HOP}/events/hop_steps", *(f"{HOP}/rules/{rule}" for rule in RULES),
               f"{HOP}/rules/{RULE}/result",
               *(f"{CORRECTION}/{key}" for key in ("event_id", "time", "instruction", "instruction_fault",
                                                   "context_verdict")),
               f"{CORRECTION}/instruction/path", f"{CORRECTION}/instruction/heading"]


def broken(env, edit):
    made = env.results(task(hops=hops("mmm"), corrections=[correction(1), correction(2)]))
    # One object is used for several keys above, so copy it before one of them is edited.
    made = json.loads(json.dumps(made))
    edit(made)
    env.write_results(json.dumps(made))


@pytest.mark.parametrize("path", USED_FIELDS)
def test_a_missing_field_is_named(env, path):
    broken(env, change(path, remove=True))
    cannot_use(env, f"{path} is missing")


@pytest.mark.parametrize("path", USED_FIELDS)
def test_a_field_of_the_wrong_type_is_named(env, path):
    broken(env, change(path, 1.5))
    cannot_use(env, f"{path} has the wrong type or value")


@pytest.mark.parametrize("path, value", [
    ("results_version", "0.2"),
    (f"{HOP}/time", "2025-03-01T10:00:00Z"),
    (f"{HOP}/hop", True),
    (f"{HOP}/rules/{RULE}/result", "failed"),
    (f"{CORRECTION}/time", None),
    (f"{CORRECTION}/context_verdict", "maybe"),
    (f"{CORRECTION}/instruction/heading", "two\nlines"),
    ("tasks/0/task_id", ""),
])
def test_a_wrong_value_is_named(env, path, value):
    broken(env, change(path, value))
    cannot_use(env, f"{path} has the wrong type or value")


def test_an_unknown_rule_is_not_passed_over(env):
    broken(env, change(f"{HOP}/rules/new_rule", {"result": "miss", "reason": SECRET, "steps": []}))
    cannot_use(env, f"{HOP}/rules holds a rule that this script does not know")


@pytest.mark.parametrize("text", ["[]", "1", "null"])
def test_results_that_are_not_an_object(env, text):
    env.write_results(text)
    cannot_use(env, "the top value is not an object")
