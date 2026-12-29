"""Tests for scripts/check_revisit_due.py: what is due, what is counted, and the cases where
nothing may be said about it.

The script runs as a separate process from a working directory outside the repo, against a made-up
log in a fake repo root. Every call checks that no cell text and no path shows up, and that the
script changed no file."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "check_revisit_due.py"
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

    def log(self, rows, records=(REVISIT,), columns=COLUMNS):
        self.log_path.write_text(build_log(rows, records, columns), encoding="utf-8")

    def compactions(self, *entries):
        self.compactions_path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")

    def files(self):
        return {path: path.read_bytes() for path in self.repo.rglob("*") if path.is_file()}

    def call(self):
        before = self.files()
        done = subprocess.run([sys.executable, str(SCRIPT), "--repo-root", str(self.repo)],
                              capture_output=True, text=True, cwd=self.tmp, timeout=60)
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
    return f"revisit due: {count} entries with subagents since the last revisit, due at 3"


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
