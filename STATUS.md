# STATUS

> Orientation: [`README.md`](README.md). Only signals visible in tracked files and commits appear here.

## Components and maturity

| Component | Path | What it is | Maturity signal |
|---|---|---|---|
| Meta-Orchestrator rules | `CLAUDE.md` | Routing, checklist, output and security rules for the main session | Edited across the history (`git log`); length-checked by `scripts/check_markdown_length.py`; no tracked check that its rules are followed |
| Shared worker standards | `workers/WORKER_STANDARDS.md`, `workers/*_PROTOCOL.md`, `workers/WORKER_BUILDING_LOOP.md` | Security baseline and process rules every worker reads | Extracted into one file in 3da531f (per commit message); gap-fix procedure defined in `WORKER_GAP_PROTOCOL.md` |
| Developer worker | `workers/developer/` | Grounded code, sandbox scripts, ML, system checks, technical docs | Has `CLAUDE.md` plus bug-fix protocol and ML output convention; settings template with write-path denies and sandboxed Bash (verified live 2026-11-07) |
| Architect worker | `workers/architect/CLAUDE.md` | Technology and architecture proposals, no code | `CLAUDE.md` only; settings template with write-path denies and sandboxed Bash (verified live 2026-11-07) |
| Content worker | `workers/content/CLAUDE.md` | Research-grounded written deliverables, review | `CLAUDE.md` only; `.gitignore` reserves `workers/content/memory/`; settings template with write-path denies and sandboxed Bash (verified live 2026-11-07) |
| Researcher worker | `workers/researcher/CLAUDE.md`, `workers/RESEARCH_REPORT_PROTOCOL.md` | Pre-task planning docs; research reports from owner-approved sources (report mode) | `CLAUDE.md` plus report protocol; report mode has never run on a real task; settings template with write-path denies and sandboxed Bash (verified live 2026-11-07) |
| Scout worker | `workers/scout/CLAUDE.md` | Source discovery by web search for owner approval; no fetching | `CLAUDE.md` only; ran live in the 2026-10-22 Track-record task; whole-tool denies (WebFetch, WebSearch, Bash) and protected-path write denies verified live 2026-11-07 |
| docs_fetcher server | `servers/docs_fetcher/` | 11 MCP tools: source registries, fetch, search, crawl, stats | 538-line `server.py`, `pyproject.toml`, `uv.lock`; 9 offline test files in `tests/` (174 passed on 2026-11-07); fetch cap via `DOCS_FETCHER_MAX_URLS` (06e33f9) and the Markdown/plain-text fix (24b9a39); fix commits 3d96d6b, 5247a95 (per commit messages) |
| system_monitor server | `servers/system_monitor/` | 5 read-only MCP tools plus 2 SessionStart hook scripts | 146-line `server.py`, `pyproject.toml`, `uv.lock`; no tracked tests |
| web_search server | `servers/web_search/` | 1 read-only MCP tool (Brave Search API), scout only | 94-line `server.py`, `pyproject.toml`, `uv.lock` (`fastmcp>=3.2.0,<4`); 29 offline checks and stdio startup without a key (per build log); no live Brave call; no tracked tests |
| Coordinator | `coordinator/` | Agent SDK loop: hop sequencing, 3-part acceptance check, Validator, HITL gates | Five modules, README with flags; **disabled by standing override** in `workers/MODE_SELECTION_PROTOCOL.md`; no tracked tests |
| Pipeline | `pipeline/` | Five phase files and a run-contract spec | Phase files and `scripts/check_pipeline_run.py` exist; backfill rule added in 71b9b42 (per commit message) |
| Maintenance scripts | `scripts/` | KB staleness, server freshness, markdown length, pipeline run checks, grounding quote checker, import-versus-kb checker | Six scripts; tests for the grounding and import checkers in `scripts/tests/`; weekly schedule stated in `CLAUDE.md`, cron entry not tracked |
| Onboarding templates | `*_TEMPLATE.*`, `*.template.json`, `logs/*TEMPLATE*` | Blank versions of gitignored runtime files | Present; the only tracked onboarding path (`.gitignore`) |
| Taste config | `TASTE.md` | Standing preferences read by every pipeline phase | Some items marked *(default)* = unconfirmed assumptions |

## Proven (evidence)

| Claim | Evidence |
|---|---|
| The three MCP servers exist with the tools named in the docs | `servers/docs_fetcher/server.py` (11 tools), `servers/system_monitor/server.py` (5 tools), `servers/web_search/server.py` (1 tool) |
| Servers are reproducibly pinned | `servers/*/uv.lock`, `servers/*/pyproject.toml` (`fastmcp>=3.2.0`; `web_search`: `>=3.2.0,<4`) |
| A coordinator implementation exists with an automated acceptance check (file exists, required sections, self-critique present) and a read-only Validator | `coordinator/acceptance.py`, `coordinator/orchestrator.py`, `coordinator/worker_registry.py` |
| Coordinator mode is currently disabled | `workers/MODE_SELECTION_PROTOCOL.md` ("Standing override (active since 2026-09-28)") |
| All five pipeline phase files exist and define their outputs | `pipeline/phases/01_research.md` to `05_publicize.md` |
| A checker can verify a pipeline run's artifacts, ordering and the human gate | `scripts/check_pipeline_run.py` |
| Five workers are defined | `workers/{developer,architect,content,researcher,scout}/CLAUDE.md` |
| Runtime state is excluded from version control; templates are tracked | `.gitignore`, `*_TEMPLATE.*`, `*.template.json` |
| Build-out history: 99 commits, 2026-03-30 to 2026-11-07 | `git log` (e1ed54c to 6b9261d) |
| `docs_fetcher` has offline tests | 174 passed, `servers/docs_fetcher/tests/` |
| Quote and import checkers exist with tests | `scripts/check_grounding.py`, `scripts/check_imports.py`, `scripts/tests/` |
| Write denies and sandboxed Bash blocked test writes from the worker folders | Track-record entries dated 2026-11-07 |
| Fetch cap refuses over-budget fetches | Owner-run live check, Track-record entry dated 2026-11-07 |
| 16 owner-reported, sanitized task outcomes | Track-record log |

## Not yet evidenced

- Outcomes beyond the 16 owner-reported Track-record entries; no outputs, logs or run artifacts are tracked, so entries cannot be re-checked from the repo.
- Success, rejection or correction-retry rates for any worker or mode.
- Cost, token use or elapsed time per task, and the overhead of the checklist and grounding rules. Owner minutes are recorded only from 2026-11-07.
- Any end-to-end pipeline run (phases 1 to 5) completing with `Human Verdict: APPROVED`.
- That the coordinator or its Validator work on a real task (the code exists; no tracked tests or results).
- That grounding and staleness rules are followed on every task: `check_grounding.py` and `check_imports.py` run only when invoked at acceptance. Write denies, the sandbox and the fetch cap are enforced; see Known limits.
- That the weekly cron jobs are installed and running.
- Fresh-clone setup success: the setup steps in `README.md` have not been run on a fresh clone.

## Known limits

- Coordinator mode is disabled; every routed task needs a manual session in the worker directory (`workers/MODE_SELECTION_PROTOCOL.md`, `CLAUDE.md`).
- The five-phase pipeline is built but unused: `pipeline/runs/` has no runs, so its phases, run-contract checker and human-verdict gate have no evidence from real use. Kept for future buildouts (`pipeline/PIPELINE.md`, `scripts/check_pipeline_run.py`).
- Enforcement is mostly instruction-level. Three exceptions: write denials for protected repo paths in each worker's settings (templates tracked, live files local; verified from all five worker folders on 2026-11-07); sandboxed Bash for the four workers that have Bash (same files; verified from all four folders on 2026-11-07); and the fetch cap in `docs_fetcher`, which applies only to sessions launched with `DOCS_FETCHER_MAX_URLS`. Test isolation in the pipeline is a rule unless the owner adds a `Read(pipeline/runs/**/holdback/**)` deny rule (`pipeline/PIPELINE.md`).
- The write denials alone do not cover a Python or other subprocess write; the sandbox does (sessions in all four folders had such writes blocked with `Operation not permitted`). The sandbox does not cover the built-in file tools, MCP tools or hooks. `uv run` and network access from worker Bash are blocked unless a task adds them (the `uv` cache is outside the working folder). The escape-hatch setting (`allowUnsandboxedCommands: false`) is unproven, because the auto-mode classifier refused the retry first. `blockWritesOutsideWorkingDirectories` is not used: under Claude Code 2.1.319 it was not reopened by `additionalDirectories`.
- Workers can fetch only registered or briefed URLs; a failed fetch stops the task for a human decision (`workers/WORKER_STANDARDS.md`).
- `docs_fetcher` returns cleaned text without link targets (Track-record entries dated 2026-10-19, 2026-10-26 and 2026-11-02). A live comparison on 2026-11-07 (Claude Code 2.1.319, one fetch per URL, owner-run, local notes not tracked) found built-in WebFetch kept link URLs on a Markdown-serving page; HTML-only pages were not tested. The owner kept `docs_fetcher` as is.
- Developer does not self-execute scripts unless the brief says so, and writes only under `sandbox/`, `kb/`, `human-retrieved-sources/` and `../../output/` (`workers/developer/CLAUDE.md`).
- The scout and `web_search` chain ran live on 2026-10-22 (the search key failed first and was then fixed), and the scout's deny rules on built-in tools were verified live on 2026-11-07; key delivery in coordinator mode is unverified, and the Researcher's report mode has no real run (`workers/scout/CLAUDE.md`, `workers/RESEARCH_REPORT_PROTOCOL.md`).
- Runtime state is local-only: a fresh clone has no kb, logs, outputs, registries, MCP config or hooks until set up from templates (`.gitignore`).
- Rule markdown is capped at 100 non-empty lines per file (`TASTE.md`, `scripts/check_markdown_length.py`).
- `coordinator/README.md` refers to `output/intermediate_outputs/coordinator-dev/coordinator_loop_architecture.md`, a local gitignored design doc that a fresh clone does not have (the README now says so).

## Track-record log

| Date | Task type | Worker chain | Baseline | Baseline estimate | Claims fixed | How found | Used as deliverable | Human touchpoints | Handed off | Extension needed | Recurrence | Coordinator-eligible | Error cost | Owner time | Eval result | Harness issues |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|

Field values: Task type is research brief, comparison, presentation or case study, code from docs, multi-source investigation (scout and researcher chains with gap rounds, ending in a report or analysis), structured document (content deliverables that are not a presentation, brief or case study), tool extension (adding behaviour to an existing harness server or script under the Tool-Building Loop: grounding, Dry Run, tests, log entry), enforcement change (adding a rule-enforcing setting or check to the harness and verifying it live), bug fix (a defect found in use, then reproduced, isolated, fixed and tested; the fix and its tests are committed), or other. Baseline is by hand, plain Claude, or not done. Claims fixed is the number of unsupported or training-data claims corrected (0, 1-3, 4+). How found is harness flag, own reading, or source check. Used as deliverable is yes, partly, or no. Human touchpoints is where the owner intervened: source evaluation, scope or framing, acceptance, or other, with a rough count per category (for example "source 2, acceptance 1"). Handed off is how much of the task the owner did not touch: none, some, or most. Extension needed is whether the task needed a new tool or worker: no, yes (loop followed), or yes (loop skipped). Recurrence is whether a correction repeats a gap already fixed through the Worker Gap Protocol: no, yes, or unsure. Coordinator-eligible is whether the task met every "Coordinator mode — use when all of these hold" criterion in `workers/MODE_SELECTION_PROTOCOL.md` at brief time: yes, no, or unsure; only "yes" entries count toward its exit criteria 1 and 2. Error cost is the brief-time rating from `workers/MODE_SELECTION_PROTOCOL.md` (Error cost section), confirmed by the owner: low or high; use "not recorded" if not rated. Harness issues is free text with no client detail. Baseline estimate is the owner's estimate, in minutes, of how long the baseline would take, given at brief time; "n/a" when the baseline is not done. Owner time is the owner's rough active minutes across the whole task (briefing, running sessions, reviewing, deciding; not waiting), given at hop close. Both are "not recorded" for entries before 2026-11-07. Eval result is the outcome of a sampled baseline eval, as `preferred: harness|plain|neither; claims fixed h/p; minutes h/p` (see `workers/BASELINE_EVAL_PROTOCOL.md`); "declined" when an eval was offered and the owner declined; "n/a" when the task was not sampled or no eval was due.

Entries are added by the repo owner, or by the Meta-Orchestrator with the owner's explicit approval, and must be sanitized of client details. A hop-close step should propose an entry.

Revisit trigger: the 10-entry revisit ran on 2026-11-07. It compared `docs_fetcher` with built-in fetching (kept, after a live comparison), added tracked tests for `servers/docs_fetcher/`, added the Baseline estimate and Owner time fields, built `scripts/check_grounding.py`, and defined the baseline eval protocol (`workers/BASELINE_EVAL_PROTOCOL.md`, first eval run 2026-11-07). Done since: write-path deny rules in worker settings, a fetch-cap gate in `docs_fetcher`, an import-versus-kb checker, and a rule to run the grounding checker at acceptance. Nothing from that list is open. Next revisit: when 5 baseline evals have run or the log reaches 20 entries, whichever comes first (1 eval and 16 entries as of 2026-11-07).

## Last reviewed

2026-11-07
