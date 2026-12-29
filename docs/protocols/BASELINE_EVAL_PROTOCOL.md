---
used_by: [root]
triggered_when: "at brief time, for tasks sampled for an eval"
---
# Baseline Eval Protocol

## Purpose
Compare the harness against a plain Claude session on the same task, so "is the harness worth it" has data. A single eval proves nothing; do not state a result for a worker from fewer than 5 of its own evals. Report results per main worker (the first worker in the chain; orchestrator-only work is its own group), never pooled. Evals do not trigger a Track-record revisit; each revisit reviews their coverage and bias, not whether the harness wins.

## Eligible tasks
Low error cost, bounded scope (one worker, or at most 3 hops), all inputs known at brief time, not client-facing. The owner chooses at brief time. The harness run always happens as normal; the eval only adds a plain run.

## Due check
At brief time the orchestrator checks eligibility. An eval is due for a main worker when none of its 3 most recent Track-record entries, typed or built, has an Eval result other than "n/a" (a run or a decline); `scripts/check_revisit_due.py` names these workers in the line "eval offer due". If the task is eligible and one is due, the orchestrator asks one line: "This task is eligible for a baseline eval and one is due. Run one?" The owner answers yes or no; the orchestrator never starts an eval on its own. A decline is recorded as Eval result "declined" and defers the next offer by 3 entries for that worker.

## Procedure
1. **Brief time**: the owner says "eval" (or answers yes to the due check). The orchestrator creates the eval's own folder, `output/intermediate_outputs/<topic>/eval_<task_slug>/`; if that folder exists, pick a new slug, never reuse or overwrite it. Every eval file below lives in that folder (`<eval>/`). It writes the plain brief to `<eval>/eval_plain_brief.md`: the brief's task paragraph, state-at-brief facts, same approved sources and same output format, including a closing self-critique and gaps section so both outputs carry one, with the harness-only lines removed (fetch budget, kb, sandbox, worker rules).
2. **Plain run**: the owner opens a plain Claude Code session outside the repo, built-in tools only, pastes the plain brief, and saves the output to `<eval>/eval_plain_output.md`. Note active minutes for each run.
3. **Blind**: the orchestrator builds both outputs the same way: the deliverable, its code diff if any, and its self-critique and gaps (in coordinator mode these sit in the hop record, not the deliverable). It removes harness-identifying terms from both (protocol, worker and server names, staging, kb, grounding, hop and orchestrator mentions), greps both to confirm none are left, then copies them to `<eval>/eval_A.md` and `<eval>/eval_B.md` in random order and keeps the mapping in `<eval>/eval_mapping.md`, which the owner does not open until scoring.
4. **Score** (per run): blind preference (A, B or neither); claims fixed (unsupported claims found and corrected; for the harness run, `scripts/check_grounding.py` gives a first pass, the plain run is checked by reading); owner minutes.
5. **Record**: `--eval-result` of the task's `outcome` event, which becomes the Track-record field "Eval result": `preferred: harness|plain|neither; claims fixed h/p; minutes h/p`; "n/a (<reason>)" when no eval ran, per `logs/TRACK_RECORD_TEMPLATE.md`, so eligible-but-not-offered tasks can be counted.
6. **Archive**: after Record, write `<eval>/eval_record.md` (date, task, harness brief path, Track-record date and Eval result as recorded). The folder is then closed: no further writes. It stays in its topic and moves with it if the topic is archived. Evals before 2026-11-27 sit loose in their topic folder (`eval_*.md`); leave them as they are.

## Review per worker
When a main worker reaches 5 scored evals, and again after every 5 more, the orchestrator reviews that worker with the owner, without waiting for a revisit or a second worker. It shows the preferences with the owner's reasons, claims fixed and owner minutes, then proposes one of: keep the worker as it is, fix a specific weakness, or use plain Claude for that kind of task. The owner decides. A review is a reason to adjust, not proof, and covers only the kinds of task that were eligible. Voided evals do not count.

## Limits
The checker cannot verify the plain run's quotes (no saved sources). Both runs share one owner, so familiarity biases later runs. Minutes are self-reported. Eligibility (low error cost, at most 3 hops, not client-facing) excludes long research chains, so evals say nothing about them.
