---
name: pattern-mine
description: Mine recent agy transcripts with h-digest-logs and h-audit-tools to turn repeated token waste into hooks or deterministic scripts.
---

# Pattern Mine

1. Digest recent sessions: `utils/h-digest-logs --limit 5` (or pass explicit `transcript.jsonl` paths).
2. Rank top EWU burners: `utils/h-audit-tools` (duplicate reads, bloated test/diff logs, cold-cache resumes, drift).
3. Identify patterns appearing >=2 times across sessions.
4. Fix in strict priority order: `Hook > Script > Skill > Rule`. Prefer deterministic `h-` scripts or `hooks/agy/` guards over prose instructions.
5. Verify any new skill stays <250 `est_tokens` via `python3 -m telemetry.context_bill --write`, and quarantine regressions after A/B eval.
