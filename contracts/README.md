# contracts/

A pinned copy of the trace data contract v0.1 (`trace.v0.1.schema.json`) and its valid and invalid fixtures. Since 2026-12-12 the main copy lives in the separate `harness-lab` repo, which reads the export bundles this repo writes.

To change the contract: change it in `harness-lab` first, with a `schema_version` bump, then copy the new schema file and its fixtures here. Do not edit these files in place.
