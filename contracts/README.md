# contracts/

Pinned copies of the two data formats shared with the separate `harness-evals` repo, which has held the main copy since 2026-12-12: the trace contract (this repo to harness-evals) and the eval results (harness-evals to this repo). Both pass through the exchange folder; its rules are in `contracts/EXCHANGE.md` in harness-evals.

## Trace contract

| Version | Schema | Fixtures |
|---|---|---|
| 0.1 | `trace.v0.1.schema.json` | `fixtures/valid/`, `fixtures/invalid/` |
| 0.2 | `trace.v0.2.schema.json` | `fixtures/v0.2/valid/`, `fixtures/v0.2/invalid/` |
| 0.3 | `trace.v0.3.schema.json` | `fixtures/v0.3/valid/`, `fixtures/v0.3/invalid/` |

v0.2 adds the steps of a hop (`hop_steps`), orchestrator sessions (`orchestrator_run`), what filled the context and when it was compacted (`context`), rule checks (`checks`), and where a fault was made (`fault_at`, `needed_info_at`). It replaces `claims_fixed` with three counts. The descriptions in the schema say what each field means.

v0.3 adds the instruction behind a fault (`instruction`, `instruction_fault`) and the verdict on context (`context_verdict`) to `correction`, and cuts `outcome` to five fields; what another event already holds is no longer repeated there.

To change the contract: change it in `harness-evals` first, with a `schema_version` bump, then copy the new schema file and its fixtures here. Do not edit these files in place.

The scripts now write v0.3 (`trace_event.py`, `hop_close.py`, `export_trace.py`). v0.3 has been frozen since 2026-12-28, when the first v0.3 events were recorded; a change now needs a version bump. v0.1 and v0.2 stay for older traces. A trace file holds events of one version only, and the scripts stop on a file that holds another.

## Eval results

`results.v0.1.schema.json` is the format of `results/eval_results.json` in the exchange folder. It is a draft: no script here reads it yet, and it may change without a new version until one does. Copy it again from harness-evals before building on it. Its fixtures stay in harness-evals.
