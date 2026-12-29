# Caught hallucinations (template)

Copy this file to `logs/caught_hallucinations.md` (gitignored).

Since trace contract v0.3 no rows are typed here: a caught claim is recorded as a `correction`, and `scripts/build_track_record.py` builds `logs/CAUGHT_CLAIMS_BUILT.md` from the corrections. This format is for rows from before that.

One row per unsupported claim that the owner or the orchestrator caught, whatever its cause. Each is also a `correction` event in its task's trace. Verdict on context: likely, possible or ruled out. Evidence is written here because transcripts disappear after about 30 days.

| Date | Session, model | Context when made | Claim | What was true | Needed information in context? | Compacted, or how far back | Fresh-session test | Verdict on context | Evidence |
|---|---|---|---|---|---|---|---|---|---|
