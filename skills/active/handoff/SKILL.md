---
name: handoff
description: Write, validate, or extract a compact overwrite-only .habstack/handoff.md (<=35L, <=1.8KB) before resetting or switching chats.
---

# Handoff

1. Check existing state: `utils/h-handoff --show`.
2. Write compact state: `utils/h-handoff --write --goal "<g>" --status "<s>" --files f1 f2 --decisions d1 --failing c1 --next n1`.
3. Auto-extract from a transcript when ending abruptly: `utils/h-handoff --from-transcript <transcript.jsonl>`.
4. Validate budget before finishing: `utils/h-handoff --validate` (must stay <=35 lines and <=1.8KB, overwrite-only, no append logs).
5. In the final reply, point to `.habstack/handoff.md` and tell the user to start a fresh session.
