# coordinator/

Automated orchestration loop for the `claude-agents-harness` multi-agent harness.
Behaviour and design decisions are documented below.

## How to run

From the repo root:

```bash
# Pre-specify all routing values (Orchestrator form — skips three interactive prompts):
uv run --with claude-agent-sdk python -m coordinator "Your task description here" \
  --workers developer \
  --output ../../output/final_outputs/<topic>/report.md \
  --sections "Section 1,Section 2"

# Multi-hop chain example:
uv run --with claude-agent-sdk python -m coordinator "Your task description here" \
  --workers architect,developer \
  --output ../../output/final_outputs/<topic>/report.md \
  --sections "Summary,Tradeoffs,Implementation Plan"

# Interactive fallback — omit any or all of --workers/--output/--sections to be prompted:
uv run --with claude-agent-sdk python -m coordinator "Your task description here"

# Interactive task prompt (all args omitted):
uv run --with claude-agent-sdk python -m coordinator
```

When `--workers`, `--output`, and `--sections` are provided, the coordinator skips the
three interactive routing prompts (worker chain, output path, required sections).
When any of those flags are omitted, the coordinator falls back to the interactive `input()`
prompt for that value — backward-compatible with the original interactive workflow.

## Fetch cap

Before each hop the coordinator reads the `Suggested fetch budget: N` line of the approved prompt, prints
the cap and sets it as `DOCS_FETCHER_MAX_URLS` for every worker session of that hop, retries and resumed
sessions included. Each session counts from zero. Without such a line there is no cap.

## Pre-registering approved URLs (`--approved-urls`)

The `--approved-urls` flag lets the Orchestrator inject URLs into the Source Registry
**before** any worker is invoked, so workers can fetch them without needing mid-task approval.

**Format** — a JSON string with up to three optional keys:

```json
{"libraries": {"name": "url"}, "clis": {"name": "url"}, "other": {"name": "url"}}
```

Each key maps to the corresponding registry file in `servers/docs_fetcher/`:

| JSON key | Registry file |
|---|---|
| `libraries` | `libraries.json` |
| `clis` | `clis.json` |
| `other` | `other_sources.json` |

Any key may be omitted. Each entry is checked against all three registry files (URLs are
compared as exact strings) and has one of four outcomes:

| Outcome | When | What is printed |
|---|---|---|
| **Written** | Neither the name nor the URL is registered yet | `Registered N <key> URL(s): [...]` |
| **Skipped, already registered** | The URL is already in any registry file under another name, or in another file | `Skipped <key> '<name>': <url> is already registered in <file> as '<held name>'.` |
| **Name clash, kept** | The name is already in the target file with a different URL. The old entry is kept and the new URL is not registered | `WARNING: ... kept <old>, did not register <new>.` |
| **Unchanged** | The name and URL are already in the target file | Nothing for that entry. If every entry is unchanged: `No new <key> URLs to register (all already present).` |

No aliases are written: a URL that is already registered keeps its existing name. The
operation is **idempotent** — re-running with the same JSON changes nothing.

**Unreadable registry file.** If a registry file cannot be read or parsed, or does not hold
a JSON object (an empty file, invalid JSON, a JSON array), a `WARNING` naming it is printed.
It then counts as `{}` for the duplicate check and is never written. Entries whose target
file is unreadable are not registered, unless their URL is already held in a readable file,
which is reported as "Skipped, already registered". The run carries on with the other
entries. The same applies when a replacement URL is registered at the blocked-source prompt.

**Source Registry notes for the worker.** After pre-registration, the coordinator builds one
note for each approved entry that did not end up under the requested name in the requested
key's file:
- registered under another name or in another file: the note gives that file and name and
  tells the worker to use that name.
- not registered (name clash or unreadable file): the note says the URL is not in the
  Source Registry but the owner approved it for this task.

The notes are appended to the task text under a `## Source Registry notes` heading, so every
hop's prompt includes them, and they are printed to the console. When every entry is
registered as requested, the task text is unchanged.

**Example** — register a new library and an "other" reference before running a task:

```bash
uv run --with claude-agent-sdk python -m coordinator "Fetch and summarise the httpx changelog" \
  --workers developer \
  --output ../../output/final_outputs/<topic>/httpx_summary.md \
  --sections "Summary,Key Changes" \
  --approved-urls '{"libraries": {"httpx-changelog": "https://www.python-httpx.org/changelog/"}}'
```

If neither the name `httpx-changelog` nor its URL is registered yet, the coordinator writes
it into `servers/docs_fetcher/libraries.json` before invoking the Developer worker, so the
worker can fetch it under that name without an interactive pause. If the URL is already
registered under another name, or the name is taken by a different URL, nothing is written
and the worker gets a Source Registry note that names the entry to use, or says that the
URL is approved for this task without being registered.

## Output path conventions

**`--output` paths are worker-relative.** The coordinator resolves them against the final
worker's directory (`workers/<worker>/`) before passing them to the acceptance check.
Use `../../output/...` notation so the path resolves correctly from the worker cwd:

| Path type | Location | Example |
|---|---|---|
| Final deliverable | `output/final_outputs/<topic>/` | `../../output/final_outputs/<topic>/report.md` |
| Intermediate hop files and brief records (auto-managed) | `output/intermediate_outputs/<topic>/` | *(set by coordinator)* |

The required-section scan reads `.docx`, `.pptx`, `.xlsx` and `.pdf` deliverables through
`scripts/doc_text.py` (`.pdf` needs `pdftotext`). The Validator does not use it yet, and workers are
not granted the tools to produce these formats in coordinator mode.

Final deliverables must include a **topic subfolder** (e.g. `<client-name>/`, `<project-name>/`)
— reuse an existing one under `output/final_outputs/` where it fits rather than writing loose
to the top level. See `CLAUDE.md` → Output Conventions.

Intermediate hop files are written automatically by the coordinator for each non-final hop
in a multi-hop chain. They are named `coordinator_hop_{N}_{worker}.md` and placed in
`output/intermediate_outputs/<topic>/`, where `<topic>` is parsed from the final hop's
`--output` path (`orchestrator.py::_topic_from_output_path`). If `--output` omits a topic
subfolder, hop files fall back to `output/intermediate_outputs/misc/` and a warning is
printed — always pass a topic-qualified `--output` to avoid this. These are gitignored
and not committed.

**Brief record.** For every hop of every run (single-hop runs included) the coordinator also
writes `coordinator_hop_{N}_{worker}_brief_{YYYYMMDD-HHMMSS}.md` into the same
`output/intermediate_outputs/<topic>/` folder. It holds every prompt sent to that hop's worker,
in send order, each under a numbered heading with its kind and a `YYYY-MM-DD HH:MM:SS`
timestamp, so you can audit the hop and write Track-record entries afterwards. The kinds are
the routing prompt (the text you approved, so your edits are kept), the acceptance correction
prompt, the semantic correction prompt, and the blocked-fetch resume prompt (which has no
approval gate). Each prompt is written verbatim inside a code fence longer than any backtick
run in it, so prompts that contain fences stay recoverable, and it is written before the worker
is invoked with it. Validator prompts and prompts you abort at the approval gate are not
recorded. The `YYYYMMDD-HHMMSS` part is taken once at the start of the run and shared by all
its hops; a rerun gets a new stamp and never overwrites an earlier file (if a name is already
taken, `_2`, `_3`, ... is appended). `<topic>` comes from `--output` as above, and this applies
to a `--output` under `intermediate_outputs/<topic>/` too. If a record cannot be written
(for example an `OSError`), the coordinator prints a `[brief record] WARNING`, adds a line to
`logs/coordinator_runs.md`, and continues the hop; the next successful write of that hop's
record includes the entry that failed.

**Result entries.** After each worker invocation returns (routing, acceptance correction,
semantic correction, blocked-fetch resume), the same file gets a result entry under
`## Result N: <kind> — YYYY-MM-DD HH:MM:SS`, where `N` is the number of the prompt it answers.
The file therefore reads prompt, result, prompt, result in send order. Prompt headings keep their
`## N. <kind> — ...` form; result headings start with `Result`, so a parser that reads only
prompt entries skips them. Validator invocations are still not recorded. A result entry has two
parts:
- **Returned**: `status`, `deliverable_path`, `self_critique` (verbatim, in a fence longer than any
  backtick run in it), `gaps` (JSON), and `blocked_sources` (JSON) when the status is `blocked`.
  A malformed return, or an SDK error result, is recorded as status `malformed` with its gap line.
- **Context use**, read from that invocation's message stream. A field the SDK did not report is
  written as "not reported", never as 0:
  1. *Result totals* from the last `ResultMessage`: `total_cost_usd`, `num_turns`, `subtype`,
     `terminal_reason`, and per model in `model_usage` the input + cache-read + cache-creation
     tokens, the output tokens and `contextWindow`.
  2. *Peak context estimate*: the largest input + cache tokens of one top-level step
     (`AssistantMessage`s deduplicated by `message_id`, with those that have `parent_tool_use_id`
     set skipped), divided by that model's `contextWindow`. Labelled "inferred, not a documented
     formula".
  3. *Compaction flag*: the count and triggers seen by a `PreCompact` hook callback that
     `build_options` registers (`worker_registry.PreCompactCounter`). The callback only counts and
     returns `{}`, which is no decision. Labelled "not yet seen live".
  4. *Stream side*: `build_options` sets `include_hook_events=True`. The entry lists any
     `HookEventMessage` for `PreCompact` and every `SystemMessage` subtype the coordinator does not
     handle itself (raw subtype string, with a count). Labelled "unverified live".
  5. *Subagent tokens*: the sum of `TaskNotificationMessage.usage.total_tokens`, skipping `None`.
     Labelled "unverified live".
  6. *Guards*: "usage may be zeroed" when the result subtype is `error_during_execution`, and
     whether a `ConversationResetMessage` arrived.

  Collecting signals never fails a hop. An error while reading a message is caught and listed under
  "Signal-collection errors" in the entry. A result entry that cannot be written is handled like a
  prompt entry: a warning, a `coordinator_runs.md` line, and the hop continues. Source of the signals:
  `output/intermediate_outputs/coordinator-dev/sdk_usage_compaction_report.md`.

Final deliverables should be directed to `output/final_outputs/<topic>/` via `--output`. These
are also gitignored (local-only) but are the permanent output for the user.

**Interactive HITL checks that always fire regardless of pre-specified args:**
1. **Prompt approval gate** — shown before each worker invocation; you can approve, edit, or abort.
2. **Gap acknowledgment** — pauses if the worker reports any gaps; must be acknowledged before continuing.
3. **Correction retry gate** — if acceptance fails, you approve or abort before the retry attempt.

## Q2 — MCP Server Path Resolution

MCP server paths are resolved at import time from `__file__` in `worker_registry.py`:

```python
_REPO_ROOT = Path(__file__).parent.parent   # coordinator/ → repo root
_SERVERS = _REPO_ROOT / "servers"

def _uv_server(name: str) -> dict:
    server_dir = _SERVERS / name
    return {
        "command": "uv",
        "args": ["--project", str(server_dir), "run", str(server_dir / "server.py")],
    }
```

This makes the coordinator portable — no hardcoded absolute paths, no env vars required, no config file.
The `__file__`-relative approach matches how the worker `CLAUDE.md` files are scoped.

## Q3 — Gap Severity Threshold

**Decision: all gaps surface to user, no silent close.**

When a worker's JSON return block includes a non-empty `gaps` list, the coordinator prints each gap and pauses for user acknowledgment before continuing. There is no severity filter. Rationale: the coordinator's job is to surface worker judgment to the human, not to make editorial calls about what is "low-severity."

## Q5 — Session Persistence for Correction Loops

**Decision: session resumption enabled.**

When an acceptance check fails and the user approves a retry, the coordinator passes the original `session_id` (captured from the SDK `init` message) into the correction `query()` call via `ClaudeAgentOptions(resume=session_id)`. This preserves the worker's prior context, improving correction quality on the retry.

One retry is allowed per hop. If the retry also fails, the coordinator escalates to the user and does not auto-close the task.

## Blocked fetch (stop, report, resume)

A worker that cannot fetch a required source ends its run with `"status": "blocked"` and a `blocked_sources` list (`source`, `reason`, optional `candidates`), per the Human-Retrieved Source Protocol in `workers/WORKER_STANDARDS.md`. The coordinator then skips the acceptance check and Validator for that run and asks you, per source: (1) a local file path, (2) a replacement `https://` URL or candidate number, (3) continue without it, (4) abort.

- A local file is **copied** (never moved, never overwriting; `_2`, `_3` on a name clash) into `workers/<worker>/human-retrieved-sources/`.
- A replacement URL is registered under `<source>_replacement` in `other_sources.json`.
- The same worker session is resumed with your answers, then the normal acceptance and Validator path runs.
- At most 2 block-resume cycles per hop (shared with the correction retry). A third block, a missing session ID, or a block during a Validator correction retry stops the hop and prints the manual-mode fallback.
- Tests: `coordinator/tests/` (328 passed, 4 skipped on 2026-12-21; stubbed `query` plus SDK contract tests, no network). The skips are live SDK smoke tests in `test_sdk_contract.py`, enabled with `COORDINATOR_LIVE_SDK=1` (one real call each). Two replace `build_options` with minimal options (a few-token reply, and a bad model name); both passed in one owner run on 2026-11-20. `test_live_invoke_worker_with_the_real_worker_options` runs once for `developer` and once for `scout` with the real `build_options` (MCP servers, settings, `PreCompact` hook, `include_hook_events`) and checks the reply, session ID, the registered `PreCompactCounter` and no signal-collection errors; added 2026-11-26, and both passed in one owner run that day (4 skips without the variable). Run from the repo root: `uv run --with claude-agent-sdk --with pytest python -m pytest coordinator/tests`. Live tests only: `COORDINATOR_LIVE_SDK=1 uv run --with claude-agent-sdk --with pytest python -m pytest coordinator/tests/test_sdk_contract.py -k live -rs`. Live runs are counted in `docs/STATUS.md`; the blocked-fetch resume has not run live.

## Module structure

| File | Responsibility |
|---|---|
| `orchestrator.py` | `run(task)` async — main loop, multi-hop sequencing, logging, brief record (`_BriefRecord`) with result entries and context-use signals (`_ContextSignals`) |
| `worker_registry.py` | Per-worker `ClaudeAgentOptions` (incl. the counting-only `PreCompact` hook and `include_hook_events`); MCP paths resolved from `__file__` |
| `acceptance.py` | `parse_worker_result()`, `acceptance_check()` |
| `schemas.py` | `RoutingPrompt`, `WorkerResult` (incl. `blocked_sources`), `AcceptanceResult` dataclasses |
| `__main__.py` | Thin CLI wrapper (`python -m coordinator`) |
| `tests/` | Offline pytest suite (stubbed `query`, SDK contract tests, opt-in live smoke tests) |

## CLAUDE.md loading

Workers' `CLAUDE.md` files are loaded automatically. The SDK subprocess runs with `cwd` set to the worker's directory (`workers/developer/`, etc.), and `setting_sources` is left at its default (`None`), which loads all settings sources including `CLAUDE.md`. This is confirmed by `kb/kb_claude_agent_sdk.md`.

The root `CLAUDE.md` (repo-wide orientation and orchestration-session rules) is an ancestor of every worker directory, so `build_options` passes inline `settings` with `claudeMdExcludes` for it and `autoMemoryEnabled: false`; a worker sees only its own rules. Covered by offline contract tests; in live probes on 2026-11-15 a Developer and a Scout session saw neither. Rechecked on 2026-12-21 for the Researcher, manual and coordinator, subagents included: neither was present. Developer, Architect, Content and Scout not rechecked since. The Validator runs from the repo root with `setting_sources=[]`.

## Prerequisites

- `uv` available on PATH
- `claude` CLI authenticated (existing Claude Code session is sufficient — no separate `ANTHROPIC_API_KEY` needed)
- MCP servers present at `servers/docs_fetcher/`, `servers/system_monitor/` and `servers/web_search/` (the Scout gets `web_search` only; it needs `BRAVE_SEARCH_API_KEY` exported in the shell that runs the coordinator)
