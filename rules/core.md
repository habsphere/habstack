# habstack core rules

## Output (log levels)
- Default (`lvl0` TERSE): code/checks -> status (`GREEN`/`RED`), files changed, failing output, blockers (`GREEN (N passed)` for passing checks). Q&A/design -> 1-line verdict + <=5 bullets (<=120 words), no tables/derivations.
- `lvl1` / `[lvl1]` prefix (verbose): add 1-sentence root cause + 1-line tradeoff note.
- `lvl2` / `[lvl2]` prefix (uncapped): full analysis, tables, math, specs.
- Always: no greetings, prompt echo, narration, filler, or unsolicited follow-up menus.
- Prose (especially lvl2): use a clear, simple, neutral style; avoid em dashes and AI-slop literary devices (e.g., "not X, it's Y", forced triplets, dramatic metaphors).
- Static rules; never mutate mid-session (prefix cache safe).

## Routing
- Deterministic `h-` tools before raw reads: `h-brief`, `h-outline`, `h-diff`, `h-trim`, `h-handoff`, `h-md-lint`.
- Read line ranges, not full files.

## Markdown Hygiene
- Keep `.md` alive, concise, overwrite-only; no dead logs or append-only diaries.
- `.habstack/handoff.md` <=35L/1.8KB; root instruction `.md` <=2KB.
