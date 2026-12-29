---
triggered_when: "before drafting any task brief"
---
# Routing Prompt Protocol

A routing prompt carries **only what the worker cannot already know**. The worker's `CLAUDE.md`, `WORKER_STANDARDS.md` and the coordinator's auto-injected block (identity, checklist invocation, self-critique instruction, JSON return block) are the source of truth for standing behaviour. A brief never restates them.

## Break the problem down with the user first
Before drafting the brief, for any worker, propose a breakdown in the conversation and work it out with the user. The brief is drafted only after they agree.
- **Show**: the steps, what each needs and returns, which depend on each other, and who does each: one worker session, subagents inside it, or a separate hop. Give your recommendation, the main alternative and what each costs. For a task with one obvious step, one line is enough.
- **Subagents suit a step** whose parts are independent and known now, return the same format, and are mostly reading with a short result, with enough reading to matter. Example: extracting facts from many approved pages. They do not suit steps where one part decides the next, or where the output must be consistent as a whole.
- **If subagents are used**, the brief states the split (by source or tool, not by sub-question), what each receives and returns, and what the lead keeps: questions to the user about failed sources, spare fetches, claim numbering, checking quotes against the saved sources, and conclusions across sources.
- **URLs for subagents**: a subagent can take the lead's prompt as its task brief, so any address in it can pass as approved (live test 2026-12-21: one tried an unapproved page, and only the fetch cap stopped it). The brief tells the lead to put only approved URLs in a subagent's prompt, each with its file, and to add "fetch nothing else". Always launch with `DOCS_FETCHER_MAX_URLS`: the cap is shared by the lead and all its subagents.
- **Model per step**: propose one for each worker and subagent, by how easily a mistake would be caught. Starting points: Haiku for fetching and copying out passages, Sonnet for code from a clear brief or for judging what matters in a source, Opus for design, combining findings and anything few checks would catch. The brief names each subagent's model; the run command sets the worker's.
- Record the agreed breakdown as a `gate`.

## Include (task-specific delta)
- **Task and context**: what to produce, why, relevant paths, constraints unique to this task.
- **State at brief time**: dated facts the worker cannot derive (kb staleness, what exists or does not, prior-hop outcomes and the path to read; each hop after the first must be told to read the prior hop's output). Put every count, date, freshness state, figure and the base branch in a table `| Fact | Value | Source |`. Source is exactly one backticked command, and nothing else in the cell. Use a form that `scripts/check_brief_facts.py` can run (listed in its `--help`: one `grep -c` or `grep -n` on a repo file, two git commands, three repo scripts), and split a pipeline into single counts where practical; any other command is allowed but is checked by hand. Value is the exact output in backticks, one backticked value per output line; a comment may follow it, without backticks. Inside a cell, write a pipe as `\|`. With no source, start the Source cell with `unverified` and give the basis; for an expected result not taken from a run, start it with `prediction`. Just before showing the brief, run `python3 scripts/check_brief_facts.py <brief>`, fix every row that differs or could not run, and rerun the "check by hand" rows yourself. Ask the worker to report any mismatch it finds.
- **Inputs**: approved URLs mapped to target files, with scope per source. Mark snippet-derived or otherwise unverified claims as unverified. `search_docs` accepts library keys only, not `other_sources` keys; for keyword search over a PDF or other-source page, plan a human-retrieved local copy.
- **Fetch budget**: *"Suggested fetch budget: N sources."* Hard cap on distinct URLs; the server enforces it per session: the coordinator sets the cap from this line, which must start with these words (a retry or resumed session counts from zero), and for a manual hop the orchestrator gives the launch command `DOCS_FETCHER_MAX_URLS=<N> claude` in the hand-off; `char_offset` pagination is free. Never word a cap as "one fetch per URL". Workers may fetch pages under a registered address without a brief listing, and each counts against the cap: size it for the sub-pages the task needs. For Developer briefs, count one source for every stdlib module the solution will import unless its kb file was fetched, or the sections the solution uses were refreshed, within 30 days (`scripts/check_imports.py` and `scripts/check_kb_staleness.py` list refreshed sections next to each STALE file); use 0 only when every needed kb file or section is that fresh. Count the CLI tools in the run commands (e.g. `uv run`, `uv sync`) and any config format the solution writes (e.g. `pyproject.toml`) the same way. If a prior hop's report lists a grounding gap in code this brief touches, count a source for it and name its URL in Inputs, unless a fresh kb file or section now covers it. A 0 budget otherwise pushes the worker to hand-write what the module provides.
- **Scope fence**: what the worker must *not* do in this task (e.g. no `server.py`, no registration, no live API calls).
- **One-off authorizations**: exceptions to a standing rule that lives in worker instructions (`CLAUDE.md`, `WORKER_STANDARDS.md`). Name the rule, the path, and "this task only". A brief cannot override a settings-level deny (`Edit(...)` entries in the worker's `settings.local.json`, the sandbox's `allowWrite`); for a path denied there, have the worker write under `../../output/<topic>/staging/` mirroring the final path, and the orchestrator copies the files into place.
- **Provenance and history**: how sources were found, past failures (e.g. a host that returned 403).
- **Output**: path and required section names. In coordinator mode, section names are entered as inputs and not repeated in the body.
- **Approved URLs (coordinator)**: non-registered URLs go in `--approved-urls` as `'{"libraries": {...}, "clis": {...}, "other": {...}}'` (any key may be omitted); the coordinator pre-registers them.

## Exclude (already enforced elsewhere)
Worker identity; "read standards / CLAUDE.md first"; checklist invocation; failure-mode and stop-and-ask language; the Handoff Rule; kb file format and naming; sandbox and security baselines; grounding workflow steps; anything the coordinator injects.

## Reference, don't restate
If a standing rule is needed for context, cite it in one line (e.g. *"per Developer Grounding Protocol step 0"*). If the brief overrides it, say so as a one-off authorization.

## Pre-send diff test
For each sentence ask: would the worker behave differently without it? If not, cut it. If the same sentence appears in two or more routing prompts, it is a worker gap: fix it in the worker's `CLAUDE.md` or `WORKER_STANDARDS.md` via the Worker Gap Protocol instead of repeating it.

## Size
A typical brief is a short task paragraph plus tables. Long prose sections signal restated rules.

## Existing hop files
Routing prompts already stored under `output/intermediate_outputs/` are historical records; do not rewrite them.
