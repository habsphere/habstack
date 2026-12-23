# habstack

Harness-agnostic hooks, deterministic CLI helpers, lean rules, and EWU telemetry/benchmarking for AI coding CLIs. Built to maximize **quality-per-token** and **5-hour rate-limit window survival**.

First vertical target is Antigravity CLI (`agy`), with adapters and log parsers for Claude Code (`claude`) and MiniMax Code (`mcode`).

## Design Hierarchy

Implement every capability at the lowest-token tier possible:

1. **Hooks (`hooks/`, 0 tokens):** deterministic lifecycle guards and transparent command rewrites.
2. **Scripts (`utils/`, near-0 tokens):** local `h-` prefixed CLIs that strip noise before it enters context.
3. **Rules & Skills (`rules/`, `skills/active/`):** strict token budgets (`rules/core.md` <=300, each skill <=250; tracked in `docs/context-bill.md`). Skills that regress A/B `EWU-to-Green` move to `skills/quarantine/`.

## Quickstart

Enable habstack for a single project (non-destructive):

```bash
./utils/h-install /path/to/project             # Antigravity CLI (agy): installs stub plugin dir (no external symlinks)
./utils/h-install /path/to/project --uninstall # Remove stub plugin dir (or legacy symlink)
./utils/h-install --harness claude             # Claude Code settings snippet
./utils/h-install --harness mcode              # MiniMax Code hook command
```

## Components

### Hooks (`hooks/agy/`, `hooks/claude/`, `hooks/mcode/`)
- `session_brief` (`SessionStart`): injects a compact `h-brief` repo sit-rep (skips tiny clean repos).
- `cache_guard` (`PreInvocation`): blocks dead-TTL (`>=5m` idle) or model-switch resumes on `>=50k` ctx, auto-extracts `.habstack/handoff.md`, skips auto-wakeups, and supports `[force]` bypass.
- `drift_guard` (`PreInvocation`): 0-token, non-blocking drag guard (warn at `ctx>=80k & turns>=20`; silent handoff snapshot at `ctx>=80k & turns>=35` or `drag>=1.5M EWU`; no fixed raw-ctx ceiling).
- `dup_read_guard` (`PreToolUse:read_file`): denies redundant same-epoch reads of unchanged line ranges.
- `cmd_rewrite` (`PreToolUse:run_command` / `Bash`): rewrites noisy test/diff/status/log commands to `h-test`, `h-diff`, `git status -s`, and `git log -n 10 --oneline`.
- `usage_meter` (`PreInvocation`/`PostInvocation`): tracks per-prompt 5h quota and EWU usage.

### Deterministic CLI Helpers (`utils/`)
- **Context & diff:** `h-brief`, `h-outline`, `h-diff`, `h-test`, `h-trim`
- **Session & docs hygiene:** `h-handoff`, `h-md-lint`, `h-status`, `h-statusline`, `h-usage`
- **Telemetry & routing:** `h-audit-tools`, `h-digest-logs`, `h-route`, `h-install`

### Rules & Active Skills
- `rules/core.md` (`136/300` est_tokens): default `lvl0` TERSE for all replies unless prompt asks `lvl1`/`lvl2`, no trailing offers, terse != less rigor, tool-first routing, overwrite-only docs.
- `skills/active/`: `det-map`, `glossary`, `handoff`, `model-router`, `pattern-mine` (`899` est_tokens total; `1035` passive bill in `docs/context-bill.md`).

## Telemetry & Benchmarks

Metric: **Effective Window Units (EWU)** = `uncached + cw*cache_write + 0.1*cache_read + 5.0*(output + thinking)`.

```bash
python3 -m telemetry.parsers.agy_log          # Ingest agy transcripts into telemetry/ledger.sqlite
python3 -m telemetry.report                   # Session, context-bucket, model, and tool EWU report
./utils/h-audit-tools --by-command            # Rank commands/reads by realized EWU
python3 -m telemetry.context_bill --write     # Regenerate docs/context-bill.md

python3 bench/run_ab.py --dry-run             # Verify A/B runner offline
python3 bench/run_ab.py --driver agy --tasks t07-multiturn-noisy-repo --trials 2
python3 bench/run_ab.py --driver claude --tasks t01-debug-off-by-one t07-multiturn-noisy-repo --trials 2
python3 bench/run_ab.py --driver mcode --tasks t01-debug-off-by-one --trials 1
python3 bench/run_ab.py --driver agy --tasks t07-multiturn-noisy-repo --no-skills  # or --exclude-skill <name>
```

### Measured Results (`bench/results/`)
- **`agy`:** `-9.0%` EWU-to-Green on `t07` (`241.7k` -> `219.9k`, 100% pass); `-11.7%` on `t01`-`t06` with `--auto-route`. Ablations (`n=1`, `t07`): `--no-skills` `+2.5%`, `--exclude-skill det-map` `+9.9%`.
- **`claude`:** `-44.6%` on `t01`-`t07` (`16.8k` -> `9.3k`, `12/14` vs `14/14`); re-run on `t01`/`t07` `-25.7%` (`22.5k` -> `16.7k`, `4/4` vs `3/4`).
- **`mcode`:** `-12.8%` on `t01` (`67.2k` -> `58.6k`, `1/1`, single run).
- **Ledger counterfactual (`30` sessions, `3,205` turns, `130.74M` EWU):** `drift_guard` + `cache_guard` reduce total EWU by `~61%` (`~57%` list-price USD; `~2.3x-2.5x` 5h-quota stretch).

## Testing

```bash
./utils/h-test -- python3 -m unittest discover -s tests
./utils/h-md-lint README.md
```
