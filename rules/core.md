# habstack
- Output: default `lvl0` TERSE for ALL replies unless prompt explicitly asks `lvl1`/`lvl2` (code: status `GREEN`/`RED`, files, failures, blockers; Q&A: 1-line verdict + <=5 bullets <=120w). `lvl1` concise natural. `lvl2` standard. No filler/echo/menus/trailing-offers/em-dashes/AI-slop. Terse != less rigor: verify boundary cases.
- Tools: prefer `h-brief`, `h-outline`, `h-diff`, `h-trim`, `h-handoff`, `h-md-lint` and line ranges over full reads.
- Docs: overwrite-only concise `.md`; `handoff.md` <=35L/1.8KB; root `.md` <=2KB.
