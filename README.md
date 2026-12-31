# claude-agents-harness

A Claude Code harness for knowledge work (research briefs, technology and vendor comparisons, presentations, code written from library docs) that keeps output grounded in fetched sources rather than training data. A session started in `workers/orchestrator/` is an Orchestrator: it classifies each task, drafts a task brief for human approval and routes it to one of five single-mandate workers, backed by four local MCP servers. Workers fetch only approved sources, report what they could not fetch, and end each deliverable with a self-critique that lists unsupported claims. The aim is to make ungrounded claims visible, not to prevent them; the operator stays the main safeguard. Grounding is an instruction to the model; writes to protected repo paths and worker Bash are enforced by settings, and the fetch cap by code for sessions launched with one and for coordinator runs whose brief sets a fetch budget. To measure whether it beats a plain Claude session, the repo includes a blinded baseline-eval protocol: the same task runs through the harness and through plain Claude, and the owner scores both outputs without knowing which is which. No result is stated for a worker until it has 5 evals ([`docs/protocols/BASELINE_EVAL_PROTOCOL.md`](docs/protocols/BASELINE_EVAL_PROTOCOL.md)).

## How it works

```mermaid
flowchart TD
    U[User request] --> M[Orchestrator: workers/orchestrator]
    M --> C[Task Start Checklist: classify, mode, rules, plan]
    C --> B[Draft task brief: worker chain, output path, sections]
    B --> A{User approves?}
    A -- revise --> B
    A -- yes --> R[Routing prompt]
    R --> W[Worker runs in workers/name/]
    W --> D[Deliverable + self-critique]
    D --> K[Acceptance: user review in manual mode]
    K --> H[Hop record in output/intermediate_outputs/topic/]
```

| Worker | Directory | Does | Tools |
|---|---|---|---|
| Developer | `workers/developer/` | Grounded code, sandbox scripts, ML tasks, system checks, technical docs | `docs_fetcher`, `system_monitor` |
| Architect | `workers/architect/` | Technology selection, architecture proposals, tradeoffs; no code | `docs_fetcher` |
| Content | `workers/content/` | Research-grounded written deliverables and document review; no code, no technical docs | `docs_fetcher`, `doc_render` |
| Researcher | `workers/researcher/` | Pre-task planning docs, and research reports from owner-approved sources (report mode); no code, no architecture | `docs_fetcher` |
| Scout | `workers/scout/` | Source discovery by web search for owner approval; no fetching, no findings | `web_search` |

## What this demonstrates

- **Orchestrator and worker rule design.** One routing session that writes no application code (`workers/orchestrator/CLAUDE.md`); a shared security baseline and hand-off rule every worker reads (`workers/WORKER_STANDARDS.md`, `workers/*_PROTOCOL.md`); one short rule file per mandate (`workers/{developer,architect,content,researcher,scout}/CLAUDE.md`).
- **Four MCP servers.** `servers/docs_fetcher/` (11 tools: source registries, fetch, search, crawl, stats, with a fetch cap set by `DOCS_FETCHER_MAX_URLS`, by hand at launch or by the coordinator from the brief), `servers/system_monitor/` (5 read-only tools plus 2 SessionStart hook scripts), `servers/web_search/` (1 read-only Brave Search tool, scout only), `servers/doc_render/` (2 tools: render Office files to page images and recalculate spreadsheets, content only; runs outside the worker sandbox and checks each file first, which lowers but does not remove the risk); all pinned with `uv.lock` and `fastmcp>=3.2.0,<4`.
- **Write denies and sandboxed Bash.** Per-worker settings templates deny writes to protected repo paths and sandbox Bash for Developer and Content, the two workers with a shell (`workers/*/.claude/settings.local.template.json`, verified live 2026-11-07); Architect, Researcher and Scout have none. The orchestrator's shell is sandboxed to this repo, harness-evals and the exchange folder they share, and a hook records the file changes of each shell command (live-tested 2026-12-15 and 2026-12-17).
- **Agent SDK coordinator.** Hop sequencing, a 3-part acceptance check (file exists, required sections, self-critique present; Word, PowerPoint, Excel and PDF files are read for the section scan), a read-only Validator and human gates (`coordinator/`).
- **Test suite and CI.** One command runs seven offline suites, each in its own `uv` environment (`scripts/run_tests.py`); a workflow runs it on push and pull request (`.github/workflows/tests.yml`); template tests check that config templates parse and agree with the Workers table (`tests/test_templates.py`).
- **Document files.** The Content worker uses the `document-skills` plugin for PDF, Word, PowerPoint and Excel (`workers/content/`, manual mode); `doc_render` renders and recalculates the Office files, because LibreOffice does not run inside the worker sandbox.
- **Trace contract.** A JSON Schema contract with valid and invalid fixtures for task trace events (`contracts/`); live event capture at each owner gate, a hop-close rebuild of each hop from its coordinator record or session transcripts, and a cleaned export bundle with sha256-hashed artifacts and a transcript cross-check for missed gates, delivered to a folder shared with the separate [harness-evals](https://github.com/m-lanoil/agent-harness-evals) repo, which writes eval results back; the Track-record rows of v0.3 tasks are built from those results (`scripts/build_track_record.py`); since v0.2 a step list per hop with the file changes of each shell command, a checks list and context use per reply with compactions (`scripts/trace_event.py`, `scripts/hop_close.py`, `scripts/export_trace.py`, `scripts/capture_steps.py`). Since v0.3 each correction also names the instruction behind the fault. v0.1 used on four tasks, v0.2 on seven, v0.3 on eight (`docs/STATUS.md`).
- **Grounding, import, docs state, revisit and brief checkers.** A grounding quote checker (`scripts/check_grounding.py`) and an import-versus-kb checker (`scripts/check_imports.py`), run by hand at acceptance; a read-only docs state checker (`scripts/check_docs_state.py`) that starts each docs refresh; a check at task start for a due Track-record revisit or worker review, and for each rule or instruction that the eval results show needs a review (`scripts/check_revisit_due.py`); and a check of a brief's stated facts before the owner sees it (`scripts/check_brief_facts.py`).

## Evidence

From "Proven (evidence)" in [`docs/STATUS.md`](docs/STATUS.md), last reviewed 2026-12-29. A dash means the row carries no date there.

| Claim | Evidence | Date |
|---|---|---|
| The MCP servers exist with the tools named in the docs | `servers/*/server.py` (11, 5, 1 and 2 tools) | — |
| Servers are reproducibly pinned | `servers/*/uv.lock`, `servers/*/pyproject.toml` | — |
| A coordinator exists with an automated acceptance check and a read-only Validator | `coordinator/acceptance.py`, `coordinator/orchestrator.py`, `coordinator/worker_registry.py` | — |
| Coordinator mode is available per task but lightly proven: 339 offline tests; 4 opt-in live tests passed (2 smoke tests, 2 with the real Developer and Scout options); 61 live single-hop runs since 2026-11-09: 58 Developer on internal tasks (one wrongly failed by a path-base defect, since fixed; two stopped mid-run), one Scout, one Architect (a context probe) and one Researcher (a subagent test, not a real task); one two-hop chain (Researcher, Architect) ran on 2026-06-30, before the November fixes and with every fetch refused, and none since; the blocked-fetch resume has not run live | `workers/orchestrator/MODE_SELECTION_PROTOCOL.md`, `coordinator/tests/`, owner's Track-record entries | Override lifted 2026-11-09; Developer runs 2026-11-12 to 2026-12-29; Scout run 2026-11-13; Architect run 2026-11-15; Researcher run 2026-12-21; live tests 2026-11-20 and 2026-11-26 |
| All five pipeline phase files exist and define their outputs | `pipeline/phases/01_research.md` to `05_publicize.md` | — |
| A checker can verify a pipeline run's artifacts, ordering and the human gate | `scripts/check_pipeline_run.py` | — |
| Five workers are defined | `workers/{developer,architect,content,researcher,scout}/CLAUDE.md` | — |
| Runtime state is excluded from version control; templates are tracked | `.gitignore`, `*_TEMPLATE.*`, `*.template.json` | — |
| Build-out history: 170 commits | `git rev-list --count b917e4e` (36187dc to b917e4e; a snapshot) | 2026-03-30 to 2026-12-08 |
| `doc_render` rendered and recalculated Office files from a sandboxed Content session (one test, before the code-review fixes) | `docs/STATUS.md` | 2026-12-08 |
| `docs_fetcher` has offline tests | 174 passed, `servers/docs_fetcher/tests/` | — |
| All nine maintenance checkers, twelve trace and capture scripts and the setup script have offline tests; servers, hooks, config templates and coordinator are covered by 3198 passing tests | `scripts/tests/`, `servers/*/tests/`, `tests/`, `coordinator/tests/` | Run 2026-12-29 |
| Write denies and sandboxed Bash blocked test writes from the worker folders (Architect and Researcher have had no shell since 2026-12-17) | Owner's Track-record entries | 2026-11-07 |
| Shell commands of the orchestrator, Developer and Content are recorded with the files they change | Live tests in clones; complete step lists for hops 5-10 of the trace v0.2 task (local trace) | 2026-12-15 and 2026-12-17 |
| Fetch cap refuses over-budget fetches | Owner-run live check, Track-record entry; the coordinator setting the cap from the brief (e083219) is tested offline only | 2026-11-07 |
| Owner-reported, sanitized task outcomes | Owner's local Track-record log (not tracked) | — |

What is not shown, including success rates, cost per task and a pipeline run through all five phases: "Not yet evidenced" in [`docs/STATUS.md`](docs/STATUS.md).

## Repo map

- `.claude/`: settings templates for the root session (hooks, enabled servers).
- `.github/`: CI workflow and pull request template.
- `coordinator/`: Agent SDK coordinator, its README and offline tests.
- `contracts/`: pinned copies of the trace data contract (JSON Schema) with its fixtures and of the eval results schema; the main copies live in the separate [harness-evals](https://github.com/m-lanoil/agent-harness-evals) repo.
- `docs/`: operator guide, status and the protocols run from a root session.
- `logs/`: blank templates of the gitignored runtime logs, plus the ephemeral task-log protocol.
- `output/`: placeholder folders for gitignored deliverables, plus an archive template.
- `pipeline/`: five-phase pipeline spec, phase files and taste preferences; unused in this repo; a copy in harness-evals built four features there, from planning to publicizing, without the research phase.
- `scripts/`: maintenance checks, the import and grounding checkers, trace capture and export, the track-record build, fresh-clone setup, the test runner and their tests.
- `servers/`: the four MCP servers, their tests and the tool-building loop.
- `tests/`: config-template, rule-frontmatter and log-coverage tests.
- `workers/`: shared worker standards and protocols, the orchestrator folder and the five worker folders.

## Getting started

Setup, operating modes, current state, the build-out timeline and design rationale are in [`docs/OPERATOR_GUIDE.md`](docs/OPERATOR_GUIDE.md).

## Credits

5-phase pipeline contributed by Bao Nguyen (@BaoTNguyen) (01aa773, 0060e23, 2a4f77f).

## Licence

MIT, see [LICENSE](LICENSE).

## Author

Built by Magnus Lanoil · [Personal Website](https://m-lanoil.github.io/)
