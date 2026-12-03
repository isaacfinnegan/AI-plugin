# Gremkos/AI-plugin fork review — 2026-12-02

Read-only research. Clone: `/private/tmp/opencode/gremkos-ai-plugin` (scratch merges were reset; nothing pushed; no Home Assistant contact).
Verified = run or read directly. Inferred = reasoned from evidence, not tested.

## Verdict

**(c) Stay on Isaac's fork.** Do not switch to Gremkos. There is no Gremkos feature worth cherry-picking right now (see §5).

Main reasons:
1. Gremkos has **none** of Isaac's two headline features: no wait filler, no conversation-history module, no strict action authorization (`authorization.py`, `ha_policy.py`, `action_denied.py` do not exist in `main`).
2. Its base is upstream v1.2.0 with ~53 commits of its own, and it has **removed** follow-up listening (`8df7ec2`, which deletes ~2000 lines from `conversation.py` and `orchestrator/core.py`). Isaac's live deployment depends on follow-ups being "auto".
3. Rebasing Isaac's commits on it conflicts on 5 files for the filler commit and 9 files for the history/authorization commit (see §3).
4. Its test suite does not collect in the harness used here (see §4), while Isaac's head and v1.2.0 both pass.
5. Upstream has moved on to **v1.4.1**. Gremkos is not tracking it (it is 4 upstream commits, plus the v1.3.0 bump, behind), so it is not the path to newer upstream features.

## 1. Fork relationship (verified)

| Item | Gremkos/AI-plugin | Upstream bigbabol1/AI-plugin |
|---|---|---|
| Parent | bigbabol1/AI-plugin (GitHub fork, `parent` confirmed via API) | — |
| Merge base with upstream | `0306954` (v1.2.0) | — |
| Gremkos-only commits | 53 | — |
| Upstream-only commits | — | 4 (`9df9cb2` v1.3.0, `ee5ed7c` v1.4.0, `eb0aad7`, `d1bf637` v1.4.1) |
| Latest version | `manifest.json` 1.5.7; latest commit 2026-12-01 | v1.4.1 release, 2026-11-29 |
| Version/tag story | No git tags, no GitHub releases. Manifest reads 1.5.7 while the upstream line is at 1.4.1, so the numbering is independent. | Tagged releases v0.x → v1.4.1 |
| Commits by | Gremkos 53, Arndt G 9 (upstream history) | — |
| Activity | last push 2026-12-01; 46 commits since 2026-11-14 | last push 2026-11-29; 2 stars |
| Stars / forks | 0 / 0 | 2 stars |
| Issues / PRs | Issues disabled; no PRs | 0 open issues; 5 PRs (incl. two from isaacfinnegan, both CLOSED) |
| License | PolyForm Noncommercial 1.0.0 (`LICENSE` unchanged; README links it). Same as upstream and Isaac's fork. Noncommercial terms; no relicensing found. | Same |
| Brand | Repo is "AI Plugin (Slim)" in manifest, README "Gremkos Fork" / "Gremkos Slim" (`49516a4`). |  |

Note: `gh` reports the Gremkos repo as a fork (parent `bigbabol1/AI-plugin`). Gremkos's own 2026-11-14 commits begin at `8df7ec2`, after the v1.2.0 base.

## 2. What Gremkos changes vs upstream (verified from the diff, not the README)

`git diff --stat 0306954 main`: 36 files, +12,437 / −2,806. Main areas:

- **Removed:** follow-up listening and the "double LLM verifier loops" (`8df7ec2`). `conversation.py` −1014 lines, `orchestrator/core.py` −1221 lines in that commit. Upstream's `follow_up_mode`/`FOLLOW_UP_AUTO` constants and config option are still present, but the follow-up loop code they drove was removed.
- **Added:** an AI Studio sidebar panel (`panel/` incl. `api.py` ~2000 lines, `frontend/ai-studio-panel.js` ~4000 lines), an `activity.py` live feed, `binary_sensor.py`, `sensor.py`, `timer_entities.py`, Admin-MCP access mode (`dcaa2b2`), camera vision tool (`tools/vision.py`, `5f526ad`), Jinja2 to-do prompt injection, offline fallback to HA Assist (`b382cac`), voice-ID on Companion App devices (`45cfc7c`), self-echo filter (`99f6646`, `f79a99a`), German translation, and a fix for assist status stuck on listening (`c051496`).
- **Panel access:** `panel/__init__.py:85` registers the sidebar panel with `require_admin=True`. Admin-only websocket commands carry `@websocket_api.require_admin` (`panel/api.py`, ~10 occurrences). Upstream v1.4.1 instead opens the panel to all users with per-user filtering; Gremkos did not take that change.
- **Missing relative to upstream v1.3–1.4 (verified via `git log`):** Gremkos has none of the v1.3.0 "radio stations / speaker groups / Assist when model is down" or v1.4.0 "control center" changes as shipped upstream. Its Assist fallback (`b382cac`) is a different implementation.
- Gremkos's `CONF_LANGUAGE_PERSONA` is absent, which is fine for Isaac's English-only persona since that option was never in v1.2.0 either (inferred: Isaac's persona is set in prompts or in the fork's own options).

## 3. Overlap and conflicts with Isaac's fork (verified by scratch cherry-pick / merge-tree)

Isaac's HEAD `a8fff3d` is based on `0306954`; `git diff --stat 0306954 a8fff3d` = 110 files, +9094/−588.

Files both sides changed vs v1.2.0 (overlap set, 11 files): `__init__.py`, `config_flow/options.py`, `config_flow/schemas.py`, `const.py`, `conversation.py`, `orchestrator/core.py`, `satellite_speech.py`, `strings.json`, `tools/ha_local/timers.py`, `translations/en.json`, `README.md`.

Scratch results (branch created in the clone, then reset; no push):

- **`4f5d77c` (wait filler):** `git cherry-pick -n` conflicts in **5 files**: `README.md`, `config_flow/schemas.py`, `conversation.py`, `orchestrator/core.py`, `strings.json`. Auto-merges `const.py` and adds `test_llm_wait_filler.py`.
- **`a8fff3d` (history UI + authorization):** `git merge-tree` shows conflicts in **9 files** (`README.md`, `__init__.py`, `config_flow/options.py`, `config_flow/schemas.py`, `conversation.py`, `orchestrator/core.py`, `satellite_speech.py`, `strings.json`, `translations/en.json`). Isaac-only files (`history.py`, `history_api.py`, `frontend/history-panel.js`, `authorization.py`, `delivery_authorization.py`, `calendar_authorization.py`, `action_denied.py`, `ha_policy.py`, `diagnostics.py`, `shortcuts/*`, `real_ha_tests/*`, `tests/browser/*`) would apply cleanly as new files, but they depend on the conflicted core modules.
- Feature equivalents in Gremkos: **none** for the wait filler (grep for `filler`/"One moment"/`delta_listener` finds only textproc "filler closing" stripping, which is different). **None** for history UI (`history` appears only in unrelated context such as `binary_sensor.py`). **None** for strict authorization (`authorization`/`ha_policy`/`delivery_authorization` absent; exposure checks exist only in `shortcuts/actions.py` via `registry.is_exposed`).

Conclusion: Isaac's commits would not rebase cleanly. A rebase would be a hand-merge of the conversation/orchestrator core, which was rewritten on both sides.

## 4. Quality, tests, and risk

### Tests (verified, scratch worktrees with a uv venv on Python 3.13)
- **Isaac head `a8fff3d`:** `2044 passed, 1 skipped` (pytest -q, from the `requirements_test.txt` install).
- **Upstream baseline `0306954` (v1.2.0):** `1821 passed, 1 skipped`.
- **Gremkos `main`:** collection **fails** with `ImportError: cannot import name 'EVENT_HOMEASSISTANT_STARTED' from 'homeassistant.const'`, raised from `custom_components/ai_plugin/timer_entities.py:18`. The test stub (`tests/conftest.py:70`) does not define that name. I added the constant in the scratch copy only, and the next failure was `ServiceCall` from `homeassistant.core` (`timer_entities.py:19`). The stub gap is wider than one constant. I stopped there per the no-fight instruction.
- Interpretation (inferred): the stub-based suite cannot exercise Gremkos's new `timer_entities.py` as written. Real HA exports both names, so this is probably a harness gap. But Gremkos's own CI (`.github/workflows/test.yml`) is in the repo and the test suite was never shown green here, so the claim "its tests pass" is unverified. Gremkos's `tests/` tree is the same 66 files as v1.2.0, so it added no tests for its ~12k new lines.

### Code quality and AI-generated signs (inferred)
- Commit history is partly unhelpful: 17 of the 53 Gremkos commits are the bare message "Update AI Plugin" (`git log --format=%s 0306954..main`), plus several large rewrites in single commits (`8df7ec2`, `dcaa2b2`). Hard to audit.
- Gremkos `main` does ship a root `CLAUDE.md` (`git ls-files`), so there is at least some tool-driven workflow documentation. Code style (long prompt-string constants in `const.py`) is consistent with heavy assisted generation; this is inference, not proof.
- `README.md` is 702 lines changed; the scrambled README header is marketing-heavy ("Gremkos Slim").
- `CHANGELOG.md` at `main` still reads "v1.2.0" at its top even though the manifest says 1.5.7. The changelog does not track the fork's releases.

### Security (verified by grep, not by audit)
- Panel admin gating present (`require_admin`). Upstream 1.4.1 explicitly moved to per-user gating; Gremkos has not.
- No `shell=True`, `os.system`, or raw shell tools in `tools/` (grep). MCP stdio servers are spawned by user config (`tools/mcp_client.py`), same as upstream.
- No hardcoded secret-shaped literals found (pattern scan for `sk-`, `hf_`, `ghp_`).
- **No strict action authorization**: no equivalent of Isaac's `authorization.py`/`ha_policy.py`/`delivery_authorization.py`. Voice-ID is used for signed-in devices (`45cfc7c`, `9339c3e`) and admin-MCP is a mode toggle, which is weaker than per-action policy.

### HA 2026.11 compatibility
- Gremkos `manifest.json` declares `"homeassistant": "2025.7.0"` (minimum). No 2026-specific modernization commit found; Isaac's `a8fff3d` explicitly contains "HA 2026.11 modernizations". Inferred: Gremkos has not been validated on 2026.11 and has a known test-harness import gap against current HA names.

### Compatibility with the live deployment (inferred from code, not run)
- Gremkos keeps `CONF_VOICE_MODE`, `CONF_FOLLOW_UP`, `CONF_MAX_TOKENS`, `CONF_CONTEXT_WINDOW`, `CONF_RESPONSE_TIMEOUT`, and `CONF_WEB_SEARCH` as option keys, but the follow-up loop they controlled was removed (`8df7ec2`). Setting "follow-ups auto" would at best reuse HA's `continue_conversation` path. Isaac's deployment would change behaviour silently.
- No `llm_wait_filler` option exists in Gremkos.
- The OpenAI-compatible backend path (`providers/openai_compat.py`, +91/−47 vs v1.2.0) was changed but I did not test it against `http://192.168.1.156:8081/v1`. Unverified.

### Config-entry migration (verified)
- Config-entry `VERSION = 1` in `config_flow/config_steps.py:77` is unchanged vs v1.2.0. No `async_migrate_entry` exists in either tree, so there is no migration function to break. Options not known to Gremkos are carried through; dropped follow-up behaviour is the only real semantic change.
- Switching the live integration to Gremkos would replace the panel (`require_admin` sidebar), the activity store (`.storage/ai_plugin_activity.<entry>` is upstream 1.4.1 only, so not present in Gremkos), and the history store Isaac added (not in Gremkos). Those are data-loss/UI-loss risks for the history data Isaac already keeps.

## 5. Recommendation

**(c) Stay on the current fork.**

Reasons, with evidence:
- Equivalent features are absent (§3). A base switch would mean re-implementing the filler, history UI, and authorization on a conflicting core. That cost is larger than the benefit.
- The Gremkos base removed follow-up listening (`8df7ec2`), which Isaac's live "follow-ups auto" setup relies on.
- Test status is unverified on Gremkos and red at collection here, while Isaac's fork is green at 2044.
- Gremkos is not tracking upstream v1.3–1.4 (4 commits behind, no tags), so it does not give a route to newer upstream work either.

**Ideas worth a look instead of switching (not cherry-picks):**
- Gremkos's admin-only sidebar registration (`panel/__init__.py:85`) is simpler than upstream 1.4.1's per-user model, but Isaac already has his own authorization work, so there is nothing to take from it.
- Gremkos's Assist fallback (`b382cac`) for when the LLM is down may be relevant to Isaac's live model outages (inferred; untested here). It is a feature, not a fix, and would conflict in `orchestrator/core.py`.
- Upstream's v1.3.0/v1.4.0 features (`9df9cb2`, `ee5ed7c`) are a better source of future merges than Gremkos. Consider rebasing Isaac's fork onto **upstream v1.4.1** instead, which is a separate decision and not evaluated here.

**If Isaac still wants a Gremkos feature (b):** none is recommended as a cherry-pick from this review; the offline-Assist fallback (`b382cac`) is the only candidate, and only after an isolated test.

## Migration steps and risks (only if Isaac chooses to switch anyway; not recommended)

1. Do not switch the live HA (192.168.1.158). Stay on the current fork.
2. If evaluated later: install Gremkos into a separate HA test instance, not the primary pipeline "AI Plugin (test)".
3. Export the history store and `.storage/` AI Plugin files first; the history data is not in Gremkos.
4. Re-create "follow-ups auto" and `llm_wait_filler` manually; the latter does not exist in Gremkos.
5. Risks: loss of the strict authorization and history UI, the follow-up behaviour change, untested 2026.11 compatibility, and an unverified test suite.

## Open questions / not done
- Did not run the Gremkos suite green (harness stubs lack `EVENT_HOMEASSISTANT_STARTED` and `ServiceCall`); fixing the stubs was out of scope.
- Did not exercise the OpenAI-compatible backend or the live HA.
- Did not verify whether Gremkos's CI workflow passes on GitHub (no Actions data was fetched).
- Upstream v1.4.1 vs Isaac's fork was not compared; that is the more useful follow-up.
