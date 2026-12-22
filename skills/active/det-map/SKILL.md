---
name: det-map
description: Build a zero-LLM-token repo map using h-brief and h-outline before reading full source files.
---

# Deterministic Map

1. Orient once with `utils/h-brief` (repo, branch, dirty files, commands, top tree, handoff summary).
2. Inspect candidate files structurally with `utils/h-outline [--max-lines N] <files...>`.
3. Read only the targeted line ranges (`StartLine`/`EndLine`) needed for the edit; avoid full-file reads on large files.
4. Use `utils/h-diff` to verify edits and `utils/h-test -- <cmd>` to compress test output.
5. Keep findings terse; do not echo full outlines or trees into prose.
