# Operator guide

> Moved from the repo [`README.md`](../README.md). Links point from `docs/`; paths in backticks are relative to the repo root, as in the original text.

## Who it's for

**Human operator.** You describe tasks, approve each task brief, and in manual mode open the worker session yourself. At each brief you also give a baseline, the end goal and who will use the output; some tasks are sampled for a baseline eval; and you approve the recorded outcome of each task. When the check at task start names a rule or instruction that needs a review, you choose to review it now, later or not at all (`workers/orchestrator/REVISIT_PROTOCOL.md`). The Track-record rows of tasks traced with contract v0.3 are built from the eval results, after the task's export. You also review deliverables and each worker's self-critique (`workers/orchestrator/CLAUDE.md` Worker Routing Protocol, `workers/orchestrator/MODE_SELECTION_PROTOCOL.md`).

**Agent.** The Orchestrator follows the Task Start Checklist in `workers/orchestrator/CLAUDE.md`. A worker follows `workers/WORKER_STANDARDS.md` plus its own `workers/<name>/CLAUDE.md`. The Orchestrator does not write application code and does not call worker tools. Workers do not write routing prompts for other workers (`workers/orchestrator/CLAUDE.md`, `workers/WORKER_STANDARDS.md` Handoff Rule).

## Fit for purpose

This section is derived from the rules in the tracked files. It is not a claim about observed results (see Evidence and track record). Grounding and staleness limits are instructions to the model; write paths and worker Bash are partly enforced by settings (`docs/STATUS.md`).

### Good fit
- Work where claims must trace to sources. Developer, Architect, Content and Researcher all require deliverables to trace to fetched kb files, and failed fetches must be reported (`workers/WORKER_STANDARDS.md`, `workers/{developer,architect,content,researcher,scout}/CLAUDE.md`).
- Work you want gated by a human. Briefs need explicit approval; destructive or system-level commands need confirmation (`workers/orchestrator/CLAUDE.md`, `CLAUDE.md`). The pipeline is designed to refuse publishing until `Human Verdict: APPROVED`; it has not been run in this repo, only in harness-evals (`pipeline/PIPELINE.md`).
- Multi-step features that benefit from file-based phase handoffs and a held-back test spec. This is the pipeline's design; it is unused in this repo, and a copy in harness-evals built four features there, without the research phase (`pipeline/PIPELINE.md`).
- A reusable rule set you can copy into another repo: the pipeline and `pipeline/TASTE.md` are described as portable; a copy of the pipeline has been used in one other repo, harness-evals (`pipeline/PIPELINE.md`, Bootstrapping).

### Not a good fit
- Quick one-off edits. Every task starts with a seven-step checklist, and code needs a kb file per import and shell command (<=30 days old) before any code is written (`workers/orchestrator/CLAUDE.md`, `workers/developer/CLAUDE.md`). That is the process-overhead cost.
- Fully unattended runs. Prompt approval, gap acknowledgment and correction-retry gates always pause for a human (`coordinator/README.md`), and the coordinator has run live only on 61 single-hop runs since 2026-11-09 (58 internal Developer runs, one Scout run, one Architect context probe, one Researcher subagent test); one two-hop chain (Researcher, Architect) ran on 2026-06-30, before the November fixes and with every fetch refused, and none since (`docs/STATUS.md`).
- Work that needs unregistered URLs on the fly. Workers may fetch only registered or briefed URLs and must flag others (`workers/WORKER_STANDARDS.md`).
- Anyone who needs results on day one. Only a small owner-reported log exists (see `docs/STATUS.md`).

## How it works

The flow diagram and worker table are in the [`README`](../README.md#how-it-works).

**Tools.** `docs_fetcher` has 11 tools (list/add for libraries, CLIs and other sources; `fetch_docs`, `fetch_url`, `search_docs`, `crawl_docs`, `get_fetch_stats`). `system_monitor` has 5 (CPU, memory, disk, directory size, large-file scan). `web_search` has 1 (read-only web search). `doc_render` has 2 (`render_document`, `recalculate_spreadsheet`) (`servers/*/server.py`).

**Manual vs coordinator mode.** Manual: the Orchestrator writes a self-contained routing prompt to `workers/<worker>/routing_prompt_<slug>.md` (gitignored), and you open a Claude Code session in that worker directory and have it read the file. Before the prompt is deleted, a copy goes to `output/intermediate_outputs/<topic>/hop_N_<worker>_<name>.md` with an outcome note (`workers/orchestrator/CLAUDE.md`). Coordinator: `python -m coordinator` runs the chain through the Claude Agent SDK, with automated acceptance checks (file exists, required sections present, self-critique present) and an internal read-only Validator (`coordinator/README.md`, `coordinator/acceptance.py`, `coordinator/worker_registry.py`). After approval the Orchestrator watches the run and starts its acceptance check itself once the run is accepted (`workers/orchestrator/CLAUDE.md`, Worker Routing Protocol step 4). Manual is the default; the owner chooses the coordinator per task. A standing override that disabled coordinator selection ran from 2026-09-28 and was lifted on 2026-11-09 (`workers/orchestrator/MODE_SELECTION_PROTOCOL.md`).

**Pipeline.** Built but not used in this repo: no runs exist here, and it is kept for future buildouts. A copy in harness-evals ran research and planning on 2026-12-20, for a task shelved before coding, and built four features there from 2026-12-27 to 2026-12-29, from planning to publicizing. For end-to-end feature work, `pipeline/PIPELINE.md` defines five phases (research, planning, coding, validation, publicizing) as standalone files in `pipeline/phases/`. Phases communicate only through artifacts in `pipeline/runs/<task_slug>/`. The test spec is written in planning and withheld from coding, and publicizing is blocked until a human verdict of APPROVED. See [`pipeline/PIPELINE.md`](../pipeline/PIPELINE.md).

## Getting started

1. **Install** `uv` and the `claude` CLI, and log in to `claude`. The servers need Python 3.11 or later, which `uv` selects itself. The hooks use the `python3` on your `PATH`: step capture worked with 3.9.6, but the end-of-turn check for unrecorded decisions needs 3.11 or later. macOS brings 3.9.6.
2. **Clone** the repo into a folder whose path has no spaces, accents or quotes. The setup stops if it has.
3. **Run the setup** from the repo root:

   ```bash
   uv run python scripts/setup_clone.py --harness-evals <folder> --exchange <folder>
   ```

   - It makes the settings, the `.mcp.json` files, the source registries and the logs from the tracked templates, fills in your paths and user ID, and lists what is left to do.
   - It installs nothing and never changes a file that exists, so you can run it again at any time. `--dry-run` only shows what it would do.
   - Both folders are required. Clone harness-evals first: `git clone https://github.com/m-lanoil/agent-harness-evals.git`. `--exchange` is the folder the two repos share; the setup makes it if its parent exists. Neither may lie inside the other or inside this repo.
   - A line that starts with `!` needs your attention, and the exit code is then 1. Exit code 2 means that nothing was written.
4. **Add your sources.** Put the documentation addresses that workers may fetch into `libraries.json`, `clis.json` and `other_sources.json` in `servers/docs_fetcher/`. They start empty.
5. **Add names to `logs/trace_denylist.txt`** that must not be in a trace export, such as clients and people. The file says what belongs in it.
6. **Scout (optional):** export `BRAVE_SEARCH_API_KEY` where an interactive shell reads it. A login-only export failed the first run.
7. **Content (optional):**
   - Run `uv sync --project workers/content/doc_env`.
   - Install LibreOffice, Poppler and pandoc.
   - Run `npm install -g docx pptxgenjs react react-dom react-icons sharp`.
   - Accept the `document-skills` plugin when the Content session offers it.
   - `doc_render` runs LibreOffice outside the worker sandbox, with your user's file and network access, on files that Content wrote. It accepts only `.docx`, `.pptx` and `.xlsx` in an `output/` topic folder and refuses macros, external references other than hyperlinks, and network formulas. This lowers the risk of a hostile file, it does not remove it. Recalculation saves the whole workbook again and keeps the original under the topic's `build/backup/`.
8. **Start Claude Code** in `workers/orchestrator/` to orchestrate, or in a worker's folder. If a brief sets a fetch budget, start the worker with `DOCS_FETCHER_MAX_URLS=<N> claude`.
9. **Check step capture once.** After the first session with a shell command, run `python3 scripts/capture_steps.py --check <transcript>`. It must say that every call is fully known, otherwise the runs cannot be scored.
10. **Weekly checks:** schedule `scripts/check_kb_staleness.py` and `scripts/check_server_freshness.py`, or run them by hand. The markdown length check has no schedule either.

**What the settings do.** Each worker gets only the servers that the Workers table assigns to it. Worker sessions do not load the root `CLAUDE.md` or your auto-memory, and cannot write to protected repo paths. Architect, Researcher and Scout have no shell. The shells of Developer and Content are sandboxed and have no network. Limits are in `docs/STATUS.md`.

## Current state

Components and what each is (details and maturity signals in [`docs/STATUS.md`](STATUS.md)):
- Orchestrator rules and protocols: `workers/orchestrator/CLAUDE.md`, `CLAUDE.md` (repo-wide), `workers/orchestrator/*.md`, `docs/protocols/*.md`, `workers/*_PROTOCOL.md`, `workers/WORKER_STANDARDS.md`, `logs/EPHEMERAL_TASK_LOG_PROTOCOL.md`, `servers/TOOL_BUILDING_LOOP.md`.
- Five workers: `workers/{developer,architect,content,researcher,scout}/CLAUDE.md`.
- Four MCP servers with lockfiles: `servers/docs_fetcher/`, `servers/system_monitor/`, `servers/web_search/`, `servers/doc_render/` (plus two SessionStart hook scripts).
- Research report format: `workers/researcher/RESEARCH_REPORT_PROTOCOL.md`.
- Coordinator program (five modules, used only when the owner chooses it per task): `coordinator/`.
- Pipeline (five phase files and a run-contract checker; unused in this repo, kept for future buildouts): `pipeline/`, `scripts/check_pipeline_run.py`.
- Maintenance scripts: KB staleness, server freshness, markdown length (<=100 non-empty lines for rule files), pipeline run check, grounding quote checker, import-versus-kb checker, docs state checker, due check for revisits, rules and instructions (task start; reads the eval results in the exchange folder, `--exchange` or `HARNESS_EXCHANGE_DIR`), brief fact checker (before a brief is shown) (all nine have tests), a shared document text reader (`scripts/doc_text.py`), `scripts/setup_clone.py` (fresh-clone setup, tested), plus the test runner `scripts/run_tests.py`: `scripts/`.
- Trace contract and capture (all have tests; v0.1 used on four tasks, v0.2 on seven, v0.3 on eight): pinned copies of the v0.1, v0.2 and v0.3 schemas and fixtures in `contracts/` and of the eval results schema (main copies in harness-evals); `scripts/trace_event.py` (live events), `scripts/hop_close.py` (hop-close rebuild), `scripts/export_trace.py` (cleaned export bundle, delivered to the exchange folder, and transcript cross-check), `scripts/capture_steps.py` (hook that records each shell command's file changes), `scripts/trace_steps.py` (step lists), `scripts/context_size.py` (session size against known compactions), `scripts/check_live_gates.py` (end-of-turn gate check), `scripts/check_source_registration.py`, `scripts/wait_for_run.py` (watch a coordinator run), `scripts/build_track_record.py` (Track-record rows and caught claims from the eval results), with `scripts/clean_trace.py` and `scripts/summarize_transcripts.py`; when to run them: Trace Capture in `workers/orchestrator/CLAUDE.md`.
- Tests: offline pytest suites for the four servers (`servers/*/tests/`, including the `system_monitor` hooks), the maintenance scripts (`scripts/tests/`), config templates and log coverage (`tests/`) and the coordinator (`coordinator/tests/`, stubbed `query` plus offline SDK contract tests; the live runs and the opt-in live SDK smoke test are not part of the default suite). Run all of them with `uv run python scripts/run_tests.py` (3198 passed, 5 skipped on 2026-12-29, the suites run in parallel); `.github/workflows/tests.yml` runs the same command on push and pull request, and `.github/PULL_REQUEST_TEMPLATE.md` lists what a PR must report.
- Baseline eval protocol: `docs/protocols/BASELINE_EVAL_PROTOCOL.md`.
- `pipeline/TASTE.md`: standing preferences read by pipeline phases.

## Evidence and track record

What the tracked repo can show: the build-out timeline in `git log`, 185 commits from 2026-03-30 (e4f93d5) to 2026-12-08 (c5ef8e7), a snapshot at that commit (`git rev-list --count c5ef8e7` reproduces it); later commits, including the refresh that wrote this line, are not counted. Hashes are those on `main` today; the older ones changed in a history rewrite (inferred: the earlier hashes no longer exist on `main`, and each has a commit with the same subject).
- 2026-03-30 to 2026-04-06: initial structure with the `docs_fetcher` server, then `system_monitor` and the CLI/other-sources registries (1ba3a97, 5720b58, 682b4cd, per commit messages).
- 2026-05-11 to 2026-05-15: worker standards extracted into a shared file (98a0582), a template-only branch initialized (b08f2c7), and runtime logs untracked (fc2f818, 705660d), all per commit messages.
- 2026-06-16 to 2026-06-29: bug-fix, documentation and context-intake protocols (df8a044); Agent SDK coordinator and two-mode architecture (10d7405, ec16c6c), per commit messages.
- 2026-07-08 to 2026-07-23: five-phase pipeline, taste config and run checker (f203d78, e1d54b4, cb9688b), per commit messages.
- 2026-08-28 to 2026-09-28: ephemeral task log (d362cfb), human-retrieved-sources protocol (b25fa5b), coordinator mode disabled and manual-mode handoff archiving required (bb55a71), `docs_fetcher` fixes (14cf8d6), per commit messages.
- 2026-10-06 to 2026-10-14: README and STATUS added (5a1f97e), read-only annotations on MCP tools (120c6fe), track-record fields and owner-triggered archive protocol (734f345, b832daa), per commit messages.
- 2026-10-22 to 2026-11-07: scout and `web_search` (b93706e), routing prompt standard (6ff189f), per-worker settings templates (0a94a9c), `logs/` reorganized (4b936d7), then `docs_fetcher` tests (927480d), `check_grounding.py` (329cac9), baseline eval protocol (42e4d64), `check_imports.py` (b67de1b), fetch-cap gate (e171612), write-path deny rules (4b588b2), Markdown fix (dbf9ebc), sandboxed Bash (1324b1e), per commit messages.
- 2026-11-09 to 2026-11-15: coordinator override lifted (70e16c2) and a failed-fetch path added (4cfdf19); tracked tests for the coordinator, hooks, servers, scripts and templates with a runner and CI workflow (46191c3, 9baacf8); bug fixes found by those tests (6b26b0a, 7c5d3f4, 962b5f8); offline SDK contract tests and the fixes they drove (af4d4b7, 1d3eaae, 8e0b975, daca593); a pull request template (b1d9d2f); root `CLAUDE.md` and auto-memory excluded from worker sessions (67adc98), per commit messages.
- 2026-11-16 to 2026-11-20: the 20-entry Track-record revisit's rule fixes (b97a361), eval due check stratified by main worker (f2410f9) and an "n/a" eval reason with a 5-eval threshold (3437e38), and a per-hop coordinator brief record (da55eb3), per commit messages; the two live SDK smoke tests were run once by the owner (2 passed).
- 2026-11-21 to 2026-11-26: README split into a visitor README and this guide (ea02017); hop results with the worker's self-critique and context-use signals in the coordinator brief record (549e863); `get_fetch_stats` allowed for Developer and Architect (4406a3c); a read-only docs state checker (c6475f4); an opt-in live test with the real worker options (e1e017f); a registry check before registering a URL (b5610c5); kb sections refreshed within 30 days listed next to STALE files (573da5b), per commit messages; the two new live tests were run once by the owner (2 passed).
- 2026-11-27 to 2026-12-08: a Python pin for the servers (1a5a06a); clearer Source Registry rules (4ef757a) and approved-URL dedup in the coordinator (e400dd3); the orchestrator moved to its own folder with rule files reorganized (5926e6d); worker read and fetch tools pre-approved (a780700); document skills for Content (378521e) and document reading in the quote checker and acceptance check (c5ef8e7), per commit messages.
- 2026-12-09: only a session in `workers/orchestrator/` acts as the Orchestrator (db9c8dc); a multi-hop walkthrough step in the docs refresh protocol (4619174); the trace data contract with capture, hop-close rebuild and export scripts, a machine-readable block in the coordinator hop record and the Trace Capture rule (66a0c03, PR #29), per commit messages.
- 2026-12-10: code-review fixes to the trace scripts (efa99f2); the baseline eval's Blind step now builds both outputs the same way and strips harness terms (65c5843), per commit messages.
- 2026-12-12 to 2026-12-14: the contract's main copy moved to the harness-evals repo, then named harness-lab (PR #31); a fetch budget that counts CLI tools, config formats and earlier grounding gaps (d54499c) and one routed task per orchestrator session (98ba23e), per commit messages.
- 2026-12-14 to 2026-12-17, merged as PR #33: trace contract v0.2 with an end-of-turn check for unrecorded gates (07b3e9a); shell-step capture for Developer (db4ac22) and for the orchestrator, whose shell is locked (9919c90); the orchestrator watches coordinator runs (b0532e8); compaction records and a session-size rule (86ce471); v0.2 writers and the Claims fixed split (67a630f); orchestrator sessions in the export (1786176); step lists for the other four workers (e7490e0); fresh-clone setup (b72519c), per commit messages.
- 2026-12-17 to 2026-12-18: each owner answer is recorded as a gate before the next question (ed7c511, PR #34), and the Track record notes steps not fully known at export (0d4f393, PR #35), per commit messages.
- 2026-12-20 to 2026-12-21: the third Track-record revisit's rule changes and two new checkers (f71f2e5, PR #36); a revisit trigger for subagent use (ef57546) and the rule that the task breakdown is agreed before the brief (ccd29a8), per commit messages.
- 2026-12-26 to 2026-12-28: harness-lab renamed to harness-evals (6d77944, PR #38); coordinator run records in their own log (9300eb1, PR #39); numbered trace deliveries to the exchange folder shared with harness-evals, which the setup now requires (8f60f81, PR #40); trace contract v0.3 (eada909, PR #42), per commit messages.
- 2026-12-29: Track-record rows and caught claims of v0.3 tasks built from the eval results, and counted by the due check (6643371, PR #44); the due check also names rules and instructions that need a review from the eval results, with a protocol for running one (8e64270); the first three such reviews reworded one rule and dropped two (feb19b4, PR #47; 794cc71, PR #48; 01dddc1, PR #49), per commit messages.

What it cannot show: early history held a full working-state archive, later reset to a template-only branch (b08f2c7); the published history omits that archive, and the current tracked tree contains no outputs, logs, kb files or run artifacts. The owner keeps a local, gitignored Track-record log (53 owner-reported, sanitized entries, and seven built from the eval results, as of 2026-12-29; the tracked tree holds only `logs/TRACK_RECORD_TEMPLATE.md`), so the entries cannot be re-checked from the repo. Success rates and cost per task are not evidenced; owner time is recorded only from 2026-11-07, and for v0.3 tasks only in a baseline eval. Nothing here should be read as a claim that the harness works well on real tasks; see "Not yet evidenced" in [`docs/STATUS.md`](STATUS.md).

## Design rationale


### Why an orchestrator with specialized workers

`workers/orchestrator/CLAUDE.md` gives the orchestrator session one job: classify, route and build infrastructure. It does not write application code, architecture proposals or research deliverables (`workers/orchestrator/CLAUDE.md`, Role). Each worker has one mandate and a short rule file: Developer for code and technical docs, Architect for technology selection with no code, Content for written deliverables, Researcher for pre-task planning and research reports, Scout for source discovery (`workers/{developer,architect,content,researcher,scout}/CLAUDE.md`). The routing rules also fix who owns ambiguous work, for example technical docs go to Developer and Content must refuse them (`workers/orchestrator/CLAUDE.md` Task Start Checklist; `workers/content/CLAUDE.md`; a007b35).

What the split buys:
- **Narrow tool surface.** Only Developer gets `system_monitor`; only Scout gets `web_search`; only Content gets `doc_render`, in manual mode only (`workers/content/.mcp.template.json`; the coordinator does not give it); Architect and Researcher get `docs_fetcher` only (`workers/orchestrator/CLAUDE.md` Workers table; `coordinator/worker_registry.py`, `_WORKER_MCP_NAMES`). The building loop says to "err toward fewer tools" (`workers/orchestrator/WORKER_BUILDING_LOOP.md`, step 3).
- **Scoped writes (instruction plus settings).** Each worker is instructed to write only to its own `kb/`, `human-retrieved-sources/` and `../../output/`; Developer also has `sandbox/` (`workers/WORKER_STANDARDS.md` item 5). Settings templates also deny writes to protected repo paths (`docs/STATUS.md`). The coordinator runs each worker with its own directory as `cwd` so that worker's `CLAUDE.md` loads, and passes inline settings that exclude the root `CLAUDE.md` and auto-memory (`coordinator/README.md`, CLAUDE.md loading; `coordinator/worker_registry.py`, 67adc98).
- **One place for shared rules.** Common rules live in `workers/WORKER_STANDARDS.md`; worker files hold only mandate-specific content. Commit 98a0582 describes this refactor, and `workers/orchestrator/WORKER_GAP_PROTOCOL.md` routes fixes to the shared file first.
- **No cross-worker prompt writing.** Workers state the next hand-off and stop; only the orchestrator drafts routing prompts (`workers/WORKER_STANDARDS.md`, Handoff Rule). Inferred from that rule: this keeps classification and the audit trail in one place.

Scoping is mostly a rule, with exceptions. Each worker's settings template denies writes to protected repo paths and enables sandboxed Bash for Developer and Content, the two workers that keep a shell (verified live 2026-11-07); Architect, Researcher and Scout have none, and the orchestrator's shell is sandboxed to this repo, harness-evals (9919c90) and the exchange folder. The built-in file tools, MCP tools and hooks are outside the sandbox. The coordinator gives workers `Write` with `permission_mode="acceptEdits"` (`coordinator/worker_registry.py`); its directory limits come from `cwd` and the worker's `CLAUDE.md` text.

### Why human gates

The gates sit where an error is expensive or hard to see:
- **Brief approval.** The orchestrator and the owner agree the breakdown before the brief: steps, who does each, subagents and models (`workers/orchestrator/ROUTING_PROMPT_PROTOCOL.md`). The orchestrator then drafts the brief and waits for explicit approval before giving the run command (`workers/orchestrator/CLAUDE.md`, Worker Routing Protocol). The brief states its facts in a table with a source for each, and `scripts/check_brief_facts.py` checks them before the owner sees it. In coordinator mode workers cannot ask mid-task, and URL approval always happens before the task, so the brief must be complete but carry only the task-specific delta (`workers/orchestrator/CLAUDE.md`, Routing Prompt Quality Standard; full rules in `workers/orchestrator/ROUTING_PROMPT_PROTOCOL.md`).
- **URL approval up front.** Workers fetch only registered or briefed URLs and flag the rest instead of fetching (`workers/WORKER_STANDARDS.md` item 1). Approval happens before the task, not during it (items 1 and 6). Inferred from `workers/WORKER_STANDARDS.md`: this bounds what external content reaches a deliverable.
- **Failed fetch stops the task.** A failed or thin fetch must be reported and the worker asks how to proceed; there is no silent fall back to training data (item 2). When the user supplies a replacement, the substitution is disclosed (Human-Retrieved Source Protocol; b25fa5b).
- **Acceptance and gaps.** The coordinator checks file existence, required sections and a self-critique, and every reported gap pauses for acknowledgment with no severity filter (`coordinator/README.md`, Q3; `coordinator/acceptance.py`). The README gives the reason: surface worker judgment to the human rather than make editorial calls.
- **Destructive and outward-facing actions.** Confirm before delete, format or system-level commands (`CLAUDE.md`, Security); `pipeline/TASTE.md` extends this to push, PR and publish. The pipeline will not publish until `validation_report.md` records `Human Verdict: APPROVED` (`pipeline/PIPELINE.md`), and `scripts/check_pipeline_run.py` can verify that gate.

### Why two modes (manual and coordinator)

`workers/orchestrator/MODE_SELECTION_PROTOCOL.md` assigns tasks by whether they can run unattended. Coordinator mode fits a complete spec, a defined output format, no mid-task clarification and pre-approvable URLs. Manual mode fits bug fixes, exploratory or iterative work, context-dependent work and unknown URLs, where the user must steer mid-task. Eligibility is not enough: the owner also confirms error cost at brief time. If an eligible task has high error cost (it could reach a client or third party, be used without review, or be hard to reverse), only earlier hops run in the coordinator and the final hop and its acceptance are manual (`workers/orchestrator/MODE_SELECTION_PROTOCOL.md`, Error cost). The history shows the coordinator was built on the Agent SDK (10d7405) and the two-mode split came in ec16c6c.

Coordinator mode is available per task, but manual is the default. A standing override from 2026-09-28 told the orchestrator to always recommend manual mode; the stated reason was that the tasks run so far needed owner judgment on sources and acceptance that a hop chain could not give (owner, 2026-10-06). The owner lifted it on 2026-11-09, judging the override and its per-brief record-keeping to be overhead. The six exit criteria no longer gate use, and known limits remain: `coordinator/` has 328 offline tests (stubbed `query`, plus SDK contract tests) and four opt-in live tests that passed when run (two smoke tests on 2026-11-20, init-message session ID and the real error path only; two with the real Developer and Scout options on 2026-11-26), 61 live single-hop runs since the override was lifted (58 Developer from 2026-11-12 to 2026-12-29, one with a false acceptance failure, since fixed, and two stopped mid-run; one Scout on 2026-11-13; one Architect context probe on 2026-11-15; one Researcher subagent test on 2026-12-21, not a real task), no multi-hop chain since a two-hop one on 2026-06-30 whose fetches were all refused, and an untested live blocked-fetch resume. Commit bb55a71 paired the override with a requirement to archive manual-mode hand-offs (per its message), and `workers/orchestrator/CLAUDE.md` still requires a copy of each consumed routing prompt in `output/intermediate_outputs/`.

### Why template-plus-local-state

The tracked repo holds rules, code and blank templates. Runtime state is gitignored: `kb/`, `sandbox/`, `output/*`, `logs/*`, `.mcp.json`, `.claude/*`, `pipeline/runs/`, the docs_fetcher registries, routing prompts and `human-retrieved-sources/` (`.gitignore`). Templates (`*_TEMPLATE.*`, `*.template.json`) are tracked as the onboarding path.

The history shows this was a deliberate reset: a full working-state archive (omitted from the published history), then a "template branch: architecture only" (b08f2c7), then untracking of logs (fc2f818, 705660d). Inferred from `.gitignore` and those messages: the state holds per-user paths, fetched third-party documentation and personal source lists that should not be published, so the structure is shared and the content is not. `pipeline/TASTE.md` and `pipeline/PIPELINE.md` (Bootstrapping) also treat the rule set as copyable into another repo.

### Tradeoffs and costs

- **Process overhead.** Every task runs a seven-step checklist, and Developer may not write code until each import and shell command has a kb file at most 30 days old (`workers/orchestrator/CLAUDE.md`; `workers/developer/CLAUDE.md`). Small edits pay the same cost as large ones. Each brief also asks the owner for a baseline, the end goal and who will use the output; an eval is offered for an eligible task when none of the last 3 entries for its main worker has one; and each task's recorded outcome needs the owner's approval (`CLAUDE.md` Orientation).
- **KB maintenance.** Each kb file carries a 30-day staleness rule, and a weekly launchd job reports it (`workers/WORKER_STANDARDS.md`, KB staleness check). Server freshness is also scheduled; the markdown-length check is not, so a flagged file can go unnoticed until someone runs it (`workers/orchestrator/CLAUDE.md` steps 4-5). The cache is gitignored, so it must be rebuilt on a new machine.
- **Instruction-level enforcement.** Grounding and staleness are rules the model follows; `check_grounding.py` and `check_imports.py` check quotes and imports only when run at acceptance. Write denies, sandboxed Bash, the orchestrator's shell lock, shell-step capture and the fetch cap are enforced (`docs/STATUS.md`). `pipeline/PIPELINE.md` says test isolation is instruction-level unless the owner adds a deny rule.
- **Single-operator assumption.** The approval gates, local-only logs and manual session hand-off assume one person doing the routing. Inferred from `.gitignore`, `workers/orchestrator/CLAUDE.md` and `coordinator/README.md`: nothing covers concurrent operators or shared state.
- **Manual mode cost.** Manual is the default, and the coordinator is lightly proven: 61 live single-hop runs since 2026-11-09, no multi-hop chain since one on 2026-06-30, and four live opt-in tests (`docs/STATUS.md`), so each hop usually needs the user to open a worker session and read a prompt file, and the hop record is created by hand (`workers/orchestrator/CLAUDE.md`).
- **Markdown cap.** Rule files are limited to 100 non-empty lines (`CLAUDE.md`; `scripts/check_markdown_length.py`). This keeps rules readable but forces detail into separate protocol files, which adds the cost of finding them.
- **Instruction drift.** Rules live in prose across about 40 tracked markdown files, and the same rule is sometimes repeated. The history includes trims (2d5db57) and a cleanup of agent artifacts (a284adb).
- **Local-only evidence.** The Track-record log is gitignored, so no reader of the repo can re-check an entry. This is a cost of keeping client details out of the tracked tree.
- **Open decisions the design does not settle.** Whether to add a hard deny rule for pipeline test isolation (worker write paths already have one); whether the grounding checks should run automatically instead of by hand.

### What the design does not establish

This section explains why the repo is built this way. It is not evidence that the design works: no run artifacts are tracked and the Track-record log is owner-reported, and several rationales above are inferred. See [`docs/STATUS.md`](STATUS.md) for what is and is not evidenced.

## Last reviewed

2026-12-29
