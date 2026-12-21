---
name: model-router
description: Recommend solo vs split planner/executor model architecture and subagent tiers for a spec, repo, or session using break-even cache math.
---

# Model Router

1. Classify scope (`h-brief` or target spec): `--task` (`build|refactor|debug|edit|review|mechanical`), `--complexity` (`low|med|high`), `--files`, and `--ctx` (`0` for fresh session, `auto` for active).
2. Run `utils/h-route --task <t> --complexity <c> [--files N | --spec PATH] --ctx <C>` (add `--ratio <R>` / `--cr-mult <M>` for unlisted models).
3. Map returned tier (`FAST_SOLO`, `BALANCED_SOLO`, `SPLIT_ORCH`, `DEEP_SOLO`) to models available in the active harness.
4. Never advise mid-session model swaps on deep context (`>=120k`); recommend a fresh session before `SPLIT_ORCH`.
5. Route isolated reads/slices to the fast tier via subagents; follow `rules/core.md` log level.
