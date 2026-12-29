---
triggered_when: "check_revisit_due.py names a trigger at task start"
---
# Revisit Protocol

1. **Tell the owner** the trigger, its count and its evidence (tasks, hops, event IDs). The owner chooses:
   - *Review now*: it becomes its own Orchestrator task, in its own session.
   - *Later*: write nothing; the trigger shows again at the next task start.
   - *No*: write the line with `declined`.
2. **Read the evidence first.** Open each miss or correction in its trace. Check that they share one cause, and whether something has already changed since. A miss does not prove that the worker was wrong.
3. **Propose one result**: fix the worker or instruction, change the rule, drop the rule, or keep it as it is. Give the evidence and the cost. The owner decides.
4. **Make the change** through the Worker Gap Protocol if a worker rule is involved. Record a `rule_change` with `--triggered-by-event`.
5. **Close**: once the change is merged, write the `Last trigger review` line in `logs/TRACK_RECORD.md` with the owner's approval.
6. **If the trigger fires again after `fixed`**, the fix did not work. Do not repeat the same kind of fix; consider a check in code or dropping the rule.

## The closing line
`Last trigger review: <trigger>, <UTC time>, <result>`, below the `Last revisit` line. Only hops and corrections after that time count.
- `fixed`: something was changed.
- `kept`: reviewed, no change needed.
- `declined`: the owner chose not to review.
- `dropped`: stop counting this trigger.

## What each trigger reviews
| Trigger | Review |
|---|---|
| A rule missed in 3 of its last 5 scorable hops | That rule |
| The same instruction in 2 corrections | That instruction |
| A second context-pressure event | Task sizing |
| 3 entries with subagents | Subagent use, and the trace gaps listed under "Revisit" in `docs/STATUS.md` |
| 20 entries since the last full revisit | Everything, including the thresholds and whether earlier fixes held; closed with the `Last revisit` line |

A narrow review does not restart the 20-entry count. A full revisit does not clear the rule, instruction or context triggers: write a `Last trigger review` line for each one it covered.
