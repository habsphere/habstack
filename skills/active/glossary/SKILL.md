---
name: glossary
description: Maintain a concise overwrite-only .habstack/glossary.md mapping repo jargon, acronyms, and key symbols to exact file paths.
---

# Glossary

1. Check `.habstack/glossary.md` first before asking the user what a domain term or acronym means.
2. Add only recurring, repo-specific terms (skip standard language/framework terms).
3. Format one line per entry: `- \`term\`: crisp definition (\`path/to/file\`)`.
4. Keep `.habstack/glossary.md` overwrite-only, deduplicated, and <=40 lines; prune obsolete terms instead of appending history.
5. Run `utils/h-md-lint .habstack/glossary.md` after edits.
