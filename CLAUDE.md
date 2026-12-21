# Repo Rules

## Orientation
This repo is a Claude Code harness: an Orchestrator routes tasks to five workers backed by four MCP servers. Only a session started in `workers/orchestrator/` acts as the Orchestrator; its rules are in `workers/orchestrator/CLAUDE.md`. Any other session does not brief, route, accept hops or work a task log's steps: asked to, it names its working directory and gives the owner a resume line for an Orchestrator session. Exception: live tests that start Claude or an SDK session run in a session at the repo root, because the Orchestrator's shell is locked. That session runs only the commands the Orchestrator wrote to a file, and reports the results.
- `README.md` (visitor overview) and `docs/OPERATOR_GUIDE.md` (setup, fit, design rationale): read only when editing them or answering a setup or fit question. To refresh README, the guide or STATUS, follow `docs/protocols/DOCS_REFRESH_PROTOCOL.md`.
- `docs/STATUS.md` (component maturity, evidence, known limits): read before stating any capability, outcome or success rate, and before proposing or editing a Track-record entry. State nothing beyond what it evidences.
- At brief time, ask the owner for the baseline (what they would have done otherwise: by hand, plain Claude, or not at all) and keep it for the log entry; do not ask for a time estimate. With no worker planned, brief time is when the plan is stated, before any work starts. For tasks the owner samples for an eval (due check per main worker), follow `docs/protocols/BASELINE_EVAL_PROTOCOL.md`.
- Before the first hop, ask the owner for the end goal (what the output is for) and who will use it, and check each source's scope against both: a brief built from a source's scope alone can answer the wrong question.
- When a task outcome is recorded (hop close or acceptance), propose a Track-record entry in the `logs/TRACK_RECORD_TEMPLATE.md` column format and add it to the owner's local `logs/TRACK_RECORD.md` once the owner approves. Ask only for fields the owner alone knows (unsupported claims, deliverable faults and process errors fixed, how found, used as deliverable). Propose owner time in minutes as an estimate of the owner's active time in the session (decisions, reviews, runs, approvals; not waiting), labelled as an estimate, for the owner to confirm or change. Edit `README.md`, `docs/STATUS.md` and the Track-record log only with the owner's explicit approval; sanitize client details in every entry. At hop close, note any context pressure in the entry's Harness issues and tell the owner: a summarized session, or signs (a rule followed early but dropped late, re-reads, thinner later sections, early-late contradictions). First occurrence: split that task. Second in any worker or the orchestrator: start a design task (sizing rule or sub-agent design) via the Worker Gap Protocol, without waiting for a revisit.
- Open-ended fields (task type, topic, category) take free text with examples, not closed lists or per-value definitions, unless code or a count depends on the values (`pipeline/TASTE.md`).
- Rule/instruction markdown stays ≤100 non-empty lines (`scripts/check_markdown_length.py`).

## Ephemeral Task Log Protocol
See `logs/EPHEMERAL_TASK_LOG_PROTOCOL.md`. Create `logs/active_task_log.md` when a session involves 3+ sequential or dependent tasks (including non-worker batches, e.g. running the same folder protocol across multiple pending inputs) — not just single tasks or ad hoc questions. Update it after each task closes; once every task is closed and no owner items are outstanding, copy it to `output/intermediate_outputs/<topic>/closed_task_log_<short-name>.md` with an Outcome note, then remove it from `logs/` (never delete it without that copy). Never commit it.

## Infrastructure Rules
- Use `uv` for all Python environments (no bare `pip install`, no `venv` manually).
- Store all autonomous tools in `./servers/`.
- Use the standalone `fastmcp` package (v3) with `FastMCP`.

## Output Conventions
- `output/intermediate_outputs/` — coordinator hop files, planning docs, implementation reports. Gitignored; not committed.
- `output/final_outputs/` — permanent local deliverables for the user (presentations, briefs, architecture docs). Gitignored; not committed.
- **Topic folders are required**: every artifact under `final_outputs/` or `intermediate_outputs/` goes in a topic subfolder (e.g. `<client-name>/`, `<project-name>/`) — never loose at the top level. Before creating a new topic folder, check for an existing one that fits (`ls output/final_outputs/`); reuse it instead of fragmenting by task or file name. Topic = client/project/subject, not task type — infra/tooling reports about the coordinator itself go in `intermediate_outputs/coordinator-dev/`.
- Routing prompts must include the topic subfolder in `--output`: `../../output/final_outputs/<topic>/report.md`. If the topic is unclear, ask the user before routing.
- Code files stay in the worker's directory. Specify the correct subdir in routing prompts using worker-relative paths (e.g. `../../output/final_outputs/report.md`).
- **Archive**: only when the owner says a topic is closed, after confirmation, move (never delete) its `final_outputs/<topic>` and `intermediate_outputs/<topic>` to `output/archive/<topic>/{final_outputs,intermediate_outputs}/` and add an `ARCHIVED.md` (date, reason, contents, original paths).
- Do not read or write `output/archive/` unless the owner asks; it is excluded from the topic-reuse check.

## Security & Safety Constraints
- **Human-in-the-Loop**: Confirm before any delete, format, or system-level command.
- **Sandboxing**: Autonomous tool writes restricted to project root. Worker sandboxes scoped to their own directories.
- **Dependency Check**: Verify packages are well-known before approving `uv add` or `pip install`.
- **Server changes**: Get explicit approval before editing `server.py` or running `claude mcp add`.

## Verification Protocol
- **Dry Run**: Explain system impact before changing or registering a tool.
- **Audit Trail**: Log server creation/audits in `logs/TOOL_LOG.md` (Created, Audited) and the full change history in `logs/[server].md` (Created, Updated, Audited). Log worker gap fixes in `logs/worker_updates.md`. Update the Servers table in `logs/TOOL_LOG.md` when registering or auditing a server. Use full timestamps (`YYYY-MM-DD HH:MM:SS`).
