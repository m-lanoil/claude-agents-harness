# contracts/

Pinned copies of the trace data contract. Since 2026-12-12 the main copy lives in the separate `harness-lab` repo, which reads the export bundles this repo writes.

| Version | Schema | Fixtures |
|---|---|---|
| 0.1 | `trace.v0.1.schema.json` | `fixtures/valid/`, `fixtures/invalid/` |
| 0.2 | `trace.v0.2.schema.json` | `fixtures/v0.2/valid/`, `fixtures/v0.2/invalid/` |

v0.2 adds the steps of a hop (`hop_steps`), orchestrator sessions (`orchestrator_run`), what filled the context (`context`) and rule checks (`checks`). It replaces `claims_fixed` with three counts. The descriptions in the schema say what each field means.

To change the contract: change it in `harness-lab` first, with a `schema_version` bump, then copy the new schema file and its fixtures here. Do not edit these files in place.
