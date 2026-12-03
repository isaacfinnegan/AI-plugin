<!-- gitnexus:start -->
# GitNexus — Code Intelligence

This project is indexed by GitNexus as **AI-plugin** (4795 symbols, 13275 relationships, 260 execution flows).

> Index stale? Run `node .gitnexus/run.cjs analyze --index-only` from the project root — it auto-selects an available runner. No `.gitnexus/run.cjs` yet? Bootstrap with `npx`, `bunx`, or `pnpm dlx` — e.g. `bunx gitnexus@latest analyze` (npm 11 npx crash; #1939).

## Always Do

- **MUST run impact before editing.** Use `impact({target: "symbolName", direction: "upstream"})` or `node .gitnexus/run.cjs impact "symbolName" --direction upstream --repo .`; report callers, processes, and risk. Never substitute grep for graph analysis.
- **MUST analyze graph changes before committing.** Use `detect_changes({scope: "all"})` (MCP) or `node .gitnexus/run.cjs detect-changes --scope all --repo .` (CLI fallback). `partial: true` or `truncated: true` is not a clean check — a zero means unseen, not unaffected; re-run it. For regression review: `detect_changes({scope: "compare", base_ref: "main"})` or `node .gitnexus/run.cjs detect-changes --scope compare --base-ref "main" --repo .`.
- MUST warn on HIGH/CRITICAL `risk` pre-edit; never use `riskSharedAxes` to waive a HIGH/CRITICAL `risk` warning. Compare File/symbol: MCP File omits axes; Graph-RAG expands File.
- **MUST treat `risk: UNKNOWN` as unresolved, not as low.** An empty caller set is not evidence the symbol is unused — it can also mean the callers are not resolvable by the index (plain-object property access, dynamic dispatch, cross-language calls). `impact` pairs `UNKNOWN` with a `riskNote` saying so. Confirm with a text search before treating the symbol as safe to change or delete; do not proceed on the strength of a zero.
- **MUST use `query({search_query: "concept"})` for concepts/flows, `context({name: "symbolName"})` for a named symbol, or `impact` for blast radius, on read-only callers, dependencies, imports, or execution flow.** Graph first; text search only for empty/`UNKNOWN`/literals.
- For security review, `explain({target: "fileOrSymbol"})` lists taint findings (source→sink flows; needs `analyze --pdg`).

## Never Do

- NEVER edit a function, class, or method before MCP/CLI impact analysis.
- NEVER ignore HIGH or CRITICAL risk warnings from impact analysis, and never read `UNKNOWN` as an all-clear — it means the walk could not answer, which is the one verdict that requires confirming by other means.
- NEVER rename symbols with find-and-replace — use `rename` which understands the call graph.
- NEVER commit before MCP/CLI graph change analysis.

## Resources

| Resource | Use for |
| --- | --- |
| `gitnexus://repo/AI-plugin/context` | Codebase overview, check index freshness |
| `gitnexus://repo/AI-plugin/clusters` | All functional areas |
| `gitnexus://repo/AI-plugin/processes` | All execution flows |
| `gitnexus://repo/AI-plugin/process/{name}` | Step-by-step execution trace |

## CLI

| Task | Read this skill file |
| --- | --- |
| Understand architecture / "How does X work?" | `.claude/skills/gitnexus-exploring/SKILL.md` |
| Blast radius / "What breaks if I change X?" | `.claude/skills/gitnexus-impact-analysis/SKILL.md` |
| Trace bugs / "Why is X failing?" | `.claude/skills/gitnexus-debugging/SKILL.md` |
| Rename / extract / split / refactor | `.claude/skills/gitnexus-refactoring/SKILL.md` |
| Tools, resources, schema reference | `.claude/skills/gitnexus-guide/SKILL.md` |
| Index, status, clean, wiki CLI commands | `.claude/skills/gitnexus-cli/SKILL.md` |

<!-- gitnexus:end -->

## GitNexus runner compatibility

As of 2026-11-20, one durable global install is used everywhere: GitNexus 1.6.12 at `/Users/worker/.local/bin/gitnexus` (npm global prefix `~/.local`). The OpenCode MCP (`~/.config/opencode/opencode.json`), the Hermes MCP (`~/.hermes/config.yaml`) and `.gitnexus/run.cjs` (which picks the global `gitnexus` on PATH) all resolve to it. The older ephemeral npx cache (`~/.npm/_npx/e46929201c1128dd`) is no longer referenced. The index was rebuilt with `analyze --index-only`, and `status --json` reports `runnerIdentityStatus: current`.

Before trusting graph evidence, check that `gitnexus --version` matches the MCP's version and that `status --json` reports `status: up-to-date` with the current runner identity. If the runner identity is stale (for example, after a GitNexus upgrade), re-run `gitnexus analyze --index-only`. When upgrading, use `npm i -g gitnexus@<version>` so the CLI and both MCP configs stay on the same install. Don't point the MCP at an npx cache path. Do not relax the impact, provenance, or pre-commit gates above.

## Fork and deployment state

- `main` is upstream `bigbabol1/AI-plugin` v1.4.1 (`d1bf637`) plus local commits; remote `upstream` is the original. Keep the fork small: prefer upstream features, and send generic changes upstream as PRs.
- Local commits on 1.4.1 (2026-12-02): wait filler with offline-fallback fixes (`34235ea`), configurable filler wording `llm_wait_filler_text` (`82b4e71`), cache metrics (`4c75f41`, upstream PR #4, due in the next release), GMLX prompt warm-up and refresh (`7bf55d7`), spoken temperatures without the scale plus toggle (`bf69d6d`..`505a5e4`; upstream will ship a broader fix, see PR #5). 2026-12-03: calendar read tool `get_calendar_events` (`d20bb50`), a candidate upstream PR.
- At the next upstream release: rebase onto it, drop the cache-metrics and temperature commits once upstream's versions are confirmed, keep the filler and warm-up, and re-test on an Echo Dot.
- Live on Home Assistant (192.168.1.158) since 2026-12-03 08:15 HST: commit `d20bb50` (adds `get_calendar_events`, which replaces HA's `get_events` for the model). Rollback to `505a5e4`: `/homeassistant/ai_plugin-d20bb50-backup-20261203T0815-1000/ai_plugin-full-integration.tar`; older: `/homeassistant/ai_plugin-1.4.1-505a5e4-backup-20261202T2036-1000/` (contains credentials). Before deploying, compare the live `custom_components/ai_plugin` with the commit you think is live: on 2026-12-01 another machine deployed untracked builds (see `docs/ha-deployment-summary-2026-12-02.md`).
- Reference branches: `backup/main-a8fff3d` and `rebase-1.4.1-full` (dropped history panel and strict authorization work), `live-snapshot-20261202` (code live before the 1.4.1 deploy).
