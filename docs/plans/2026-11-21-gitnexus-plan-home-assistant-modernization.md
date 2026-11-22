# GitNexus Engineering Plan

> Task: Modernize AI-plugin for real Home Assistant 2026.11.2, with provisional 2025.7 compatibility.
> Evidence at working tree anchored to HEAD 4f5d77c8c6e08b3ec6cb3a5ef950ddc1bea593b3; refreshed `node .gitnexus/run.cjs analyze --index-only --pdg`, GitNexus 1.6.12; status up-to-date, current runner identity. Process extraction truncated; missing edges are not proof of absence.
> Evidence provenance schema 2; global dirty digest `c61670d88aa79c55ab4b4fcfdd20ba16d56d87e365e685c307d4bd749973ee4e`; 19 sorted cited-path entries; only this plan path excluded. Refreshed current-runner index with `node .gitnexus/run.cjs analyze --index-only --pdg`; process extraction truncated. No runtime tests performed.

## 1. Objective
Build a personal assistant, not merely native chat: preserve personalized memory, voice, local models, external MCP, safeguards and the existing dirty observability implementation while making HA the native boundary and establishing tested, least-privilege authorization, lifecycle and diagnostics. Target the user's exact 2026.11.2; do not assert older support without evidence.

## 2. Current Behaviour
- [verified] `tools/ha_llm.py:104-119,151-176,184-223` reads the first MCP entry's settings, defaults to Assist, falls back to Assist on selected API errors, filters `api.tools` on declared read-only, builds discovery with no user/device and executes with caller context. Execution passes a fresh API to `async_call_tool`; whether this alone enforces permission and changed settings is not established. Debug logging includes arguments and user/device IDs.
- [verified] `history_api.py:50-75,104-158,164-235` guards WebSocket operations and registers an admin panel; `__init__.py:70-113` creates/discards entry history and tears down resources before platform unload success is known.
- [verified] `tests/conftest.py:1-19` globally injects stubs; `.github/workflows/test.yml:25-46` runs stub pytest only; `manifest.json:9` declares 2025.7.0. Existing frontend tests use a minimal fake DOM (`tests/frontend/history-panel.test.cjs:1-22`).

- [verified] Voice recognition replaces `user_id` with a linked HA user or `person_` memory key (`custom_components/ai_plugin/orchestrator/core.py:908-918`; `custom_components/ai_plugin/voice_id/__init__.py:234-240`); the HA adapter constructs its context from that user ID (`custom_components/ai_plugin/tools/ha_llm.py:184-203`). The resulting end-to-end authorization effect is not runtime proven.
- [verified] Local exposure accepts model-provided `exposed_only` and fails open when unavailable or exceptional (`custom_components/ai_plugin/tools/ha_local/core.py:82-89,113-115,190-198`); area service calls omit context (`custom_components/ai_plugin/tools/ha_local/lights.py:460-468`) and shortcuts create an empty one (`custom_components/ai_plugin/shortcuts/actions.py:155-161`).
- [verified] In [pinned HA 2026.11.2](https://github.com/home-assistant/core/blob/ff5d56b825a0fb66b03d01bc297d49e206cdaba3/homeassistant/helpers/llm.py#L98-L143), `async_get_api` checks `requires_admin` at instance construction; this does not ensure later cache freshness. The earlier question about whether that construction checks admin is resolved for this exact core only.

## 3. Relevant Architecture
[verified] `__init__.py:32-41` places the in-process HA source into the MCP registry; the HA source is a consumer, not automatically an HA `llm.Tool` provider. History is entry-scoped; frontend uses authenticated WS (`frontend/history-panel.js:14-43`). HA's [LLM guidance](https://contributors.home-assistant.io/core/internals/llm-api/) differentiates exposed-entity Assist and admin-only Home Assistant APIs. [MCP documentation](https://www.home-assistant.io/integrations/mcp_server/#configuration-options) scopes settings to the main endpoint, not individual API URLs; in-process behavior must not claim transport parity.

## 4. GitNexus Findings
- [graph] `query` for HA LLM discovery/execution located `mcp_server_settings` → `_api` → refresh/call; `impact(mcp_server_settings, upstream, depth=3)` LOW, d1 `_api`; `impact(_api, upstream, depth=3)` LOW, d1 `async_refresh_tools` and `call_tool`. Both consumers and startup must be tested; graph risk is not an authorization verdict.
- [graph] `impact(async_unload_entry, upstream, depth=3)` UNKNOWN, zero resolved callers; HA framework dispatch is external, not evidence of safety. `detect_changes(all)` reports CRITICAL existing tracked change scope; it does not capture all untracked files. Preserve and review existing work, not revert it.
- [graph] `explain(ha_llm.py)` found no taint results; closure, field and implicit flows are not modeled, so this is not proof of safety.

- [graph] Fresh impact for `_dispatch_tool` is **HIGH**, two d1 dependents: `_message_answer_turn` and `_run_tool_loop`; four affected process groups include `async_process` and `_async_handle_message`. Warn before editing; test both direct callers and scheduled/voice entry paths. Impact is not a security verdict.

## 5. Statement-Level PDG Findings
[graph] `pdg_query(_api, controls)` returns fallback on the non-Assist exception branch and a true `read_only` guard around `api.tools` mutation. [verified] Source confirms the fresh API request, fallback, and filter (`ha_llm.py:151-162`). [inferred] A discovery snapshot alone cannot authorize a later execution: settings, identity, exposure, and API availability may change between them. Explicitly check the current allowed tool and user at execution, without assuming annotations enforce access.

[graph] Local exposure controls show unavailable API and exception branches returning true; the file-anchored slice was truncated (15 of 321 edges), so it is not a full audit. Source confirms the predicates. [inferred] Userless HA Context is not a privilege restriction: define policy independently, including non-entity services.

## 6. Proposed Changes
0. **Priority zero:** carry the original HA Context unchanged end-to-end, and keep a separate speaker/memory identity and separate HA session versus satellite/history IDs. Never derive authority from voice recognition. Inventory all local actions, shortcuts, timers, phone, broadcast, scheduler and external paths, including reads and indirect side effects. Default userless actions to deny unless an explicit narrowly scoped policy, with independently enforced exposure and service authorization, permits them. Expand area/group targets before checking every entity; fail closed on unavailable exposure for writes and prevent model arguments overriding policy. Define read disclosure separately. No claim that context propagation alone secures non-entity services.
0a. **Native simplification without feature loss:** use a thin HA conversation adapter and a turn context with language, agent and device; retain personalized memory, local-model prompt stability, deterministic shortcuts, ordered bounded tool loop, grounding, duplicate/chain/echo limits, streaming buffers, voice enrollment, follow-up overrides and delayed satellite re-arm. Retain external MCP stdio and persistent transport; native URL MCP is optional, not an equivalent replacement. Stage ChatLog as authoritative only after provider projection proves token budgets, summaries, call/result pairing, interruptions, locking, same-log busy behavior, expiry and satellite continuation; never replay actions for logging. Isolate the internal audio filler as fragile optional behavior pending a supported progress interface.
0b. Standard selected APIs can integrate with ChatLog, but cached tool/prompt data is not fresh authorization: revalidate identity, API, membership, exposure and policy at dispatch; serialize changes or recheck immediately before call. Preserve ordered exactly-once semantics instead of adopting concurrent native execution blindly. In-flight actions may not be revocable.

1. `tools/ha_llm.py`, `HassToolSource._api`, `async_refresh_tools`, `call_tool`, `mcp_server_settings`: define explicit per-entry, least-privilege policy; default Assist only, require authenticated admin for administrative/requires-admin APIs, deny missing/unknown user for privileged operations, no implicit privilege-broadening fallback. Determine selected-API combination using each real HA version's API. Exclude absent/false read-only annotations in read-only mode. Rebuild current authorization for both per-request discovery and immediately before execution, verify requested tool remains in the authorized set and enforce context; deny on lookup/policy errors. Avoid mutating shared HA API instances; never trust a tool name alone. Preserve existing action capability only where explicitly authorized and documented; review compatibility/migration with user before changing defaults.
2. `__init__.py` and `history_api.py`: validate setup rollback, multiple entries, panel/asset idempotence, unload failure and pending work under real HA; fix confirmed defects transactionally. In particular avoid discarding entry state/resources if platform unload fails; handle partial setup and overlapping registration/teardown. Preserve transcript, timeline, limits and admin-only server guard; avoid redesign.
3. New `custom_components/ai_plugin/diagnostics.py`: `async_get_config_entry_diagnostics` returns explicit fixed allowlist of version, safe feature booleans, component health and bounded aggregate counts only, using no raw options, free text, IDs, URLs, model/tool data or errors. Use HA redaction as defense in depth and snapshot/canary tests, not as a substitute for allowlisting. Follow [official diagnostics](https://contributors.home-assistant.io/core/integrations/diagnostics/).
4. `.github/workflows/test.yml`, isolated new real-HA suite outside `tests/`, and existing frontend test: retain fast stubs, add real HA contract jobs and `node --test tests/frontend/history-panel.test.cjs`; add browser/component coverage where minimal DOM cannot prove browser behavior. Keep beta advisory; explicitly pin supported HA/Python/dependency combinations after checking releases.
5. `README.md`, `manifest.json` only as justified by measured matrix: document policy, fallback/denials, histories and separate HA logs/action traces, diagnostics privacy, version support and manual smoke steps; retain 2025.7 provisionally until evidence mandates a communicated change. Audit actual HA tool provider implementations and apply 2027.3 namespacing, 2027.10 integration metadata and 2027.11 ToolResult deadlines only where applicable, not to unrelated consumer dictionaries or internal MCP tools.

## 7. Implementation Sequence
0. No implementation steps are known landed at the pinned HEAD; pre-existing dirty changes are user work, not completed plan steps. Preserve and inspect them. Secure original identity, exposure and userless actions before native migration; build negative tests first.
1. Re-anchor schema-2 provenance and dirty changes; isolate/preserve existing observability changes. Executor must run upstream impact before each symbol edit, warn on HIGH/CRITICAL, and run detect_changes before commits per `AGENTS.md`.
2. Establish isolated HA harness in a separate test root/process; assert imported `homeassistant.__file__` comes from the real installed distribution and no stub conftest loads. Resolve exact supported Python/HA pairs and dependency constraints, pin 2026.11.2 and a valid 2025.7 patch plus intermediate. Start exact-version contract tests before changing behavior.
3. Implement versioned migration: capture existing effective selected APIs and read-only settings, disclose discovery/fallback ambiguity, never silently select admin or broader access, require explicit admin approval for expansion, preserve bare-name compatibility until tested, and communicate newly denied actions. Implement policy and per-request discovery/execution guards, with explicit operator-visible sanitized failures; test API selection/fallback and both paths. Do not enable administrative access by default.
4. Test lifecycle first; fix confirmed setup/unload failure and concurrent entry races without changing history guarantees. Run frontend tests and add real-browser coverage of panel flow.
5. Add allowlisted diagnostics and adversarial canaries; update documentation and real-version CI, record tested matrix and actual results. Regenerate any affected baselines once at the end.

## 8. Test Strategy
- Existing `tests/components/ai_plugin/test_ha_llm.py:84-144,187-205`: expand unit assertions for null/non-admin/admin, Assist/admin/custom/multiple/missing APIs, expose-all, missing annotations, read-only true/false, discovery→permission/config/exposure change→execution, direct forged call, failing refresh and API fallback; assert no forbidden side effects and no silent escalation. Simulate duplicate names and API conflicts.
- New isolated real HA tests: actual 2026.11.2, validated 2025.7.x and intermediate; setup/import, call schemas (`probatio` vs voluptuous), actual `ToolResult`/legacy results, authenticated contexts, exposure, dynamic policy, and authorization of discovery AND execution. Stub external model services only, never HA core; no credentials or real household actions.
- Existing `tests/components/ai_plugin/test_history.py:8-77` and frontend suite: admin/non-admin denial before lookup, two entries, unknown/evicted data, stream-clear invalidation, unload/reload including failed platform unload, simultaneous setup, partial registration, stale WS results, disconnect, literal markup, panel assets; real-browser and manual two-entry admin/non-admin smoke on exact target.
- New diagnostics tests: nested secret, prompt, response, URL, ID and exception canaries across entry data/options/runtime; serialized output and snapshot must contain none, including keys outside expected nesting. Check JSON serializability and loaded/unloaded/partial states.
- Existing CI commands: `ruff check custom_components tests`; `pytest tests/ -v` after `pip install -r requirements_test.txt` and matrix MCP install. Frontend runnable command `node --test tests/frontend/history-panel.test.cjs`; real-HA command/dependency lock must be created and proven per matrix rather than invented here. Beta nonblocking; exact target and supported minimum blocking.

- Priority-zero real-core cases: admin/restricted/unknown/userless contexts; linked/unlinked recognized speakers; hidden entities, model overrides, exposure failures, area/group expansion; local shortcuts, timers and non-entity actions, asserting zero forbidden side effects. Test direct and discovery-to-execution API/policy changes.
- Product parity: personal memory isolation and personalized recall; voice enrollment and punctuation/always/never follow-up, interrupted streaming and grounded replacements, delayed satellite continuation and expiration; local model prompt/token stability; external MCP persistent and stdio transport; ordered tools and duplicate suppression. Browser tests exercise stale requests, injection as literal text and admin WebSocket authorization.

## 9. Risk and Impact Analysis
[inferred] Security is high risk despite graph LOW: a user-less discovery cache, admin API, identity change, or fallback could expose capabilities. Local registry and external MCP fallback must not bypass the same policy. Model-generated tool names are untrusted. Settings changing during an awaited authorization/execution window require a defined immutable policy snapshot plus immediate recheck or equivalent safe serialization; acknowledge in-flight operations cannot always be undone. Lifecycle rollback and overlapping setup affect user-owned dirty work. Real HA package/test dependencies may not support a simple pip matrix; use per-version environments or HA containers, and fail visibly rather than substituting stubs. Logs may already contain sensitive tool arguments; ensure new logs omit them and document existing log retention.

## 10. Files Expected to Change
| File | Responsibility |
| --- | --- |
| `custom_components/ai_plugin/tools/ha_llm.py` | Policy, discovery, execution, safe errors/logs |
| `custom_components/ai_plugin/__init__.py`, `custom_components/ai_plugin/history_api.py` | Confirmed lifecycle/registration fixes |
| `custom_components/ai_plugin/diagnostics.py` (new) | Allowlisted diagnostics |
| `tests/components/ai_plugin/test_ha_llm.py`, `tests/components/ai_plugin/test_history.py`, `tests/frontend/history-panel.test.cjs` | Regression tests |
| New isolated real-HA and browser suites; `.github/workflows/test.yml` | Real compatibility/security and frontend gates |
| `README.md`, optionally `custom_components/ai_plugin/manifest.json` | Accurately measured support and operator guidance |

## 11. Reusable Implementation Context
```json
{
  "implementation_context": {
    "task_summary": "Modernize HA boundaries without losing personal assistant capabilities, secure identity and exposure first",
    "acceptance_criteria": [
      "real HA 2026.11.2",
      "authorization discovery and execution",
      "private diagnostics",
      "lifecycle and frontend CI",
      "original authenticated context separate from speaker personalization",
      "fail-closed exposure and explicit userless policy",
      "preserve memory, voice, local models and external MCP"
    ],
    "evidence_provenance": {
      "schema_version": 2,
      "head_commit": "4f5d77c8c6e08b3ec6cb3a5ef950ddc1bea593b3",
      "generated_plan_path": "docs/plans/2026-11-21-gitnexus-plan-home-assistant-modernization.md",
      "global_dirty_digest": {
        "algorithm": "sha256",
        "canonicalization": "gitnexus-evidence-provenance-v2 NUL-framed UTF-8 records",
        "value": "c61670d88aa79c55ab4b4fcfdd20ba16d56d87e365e685c307d4bd749973ee4e"
      },
      "cited_path_manifest": [
        {
          "path": ".github/workflows/test.yml",
          "object_kind": {
            "head": "regular",
            "index": "regular",
            "worktree": "regular",
            "untracked": "absent"
          },
          "state": "clean",
          "rename_from": null,
          "rename_to": null,
          "head_digest": "sha256:3ba2a949a187b09cc1b397b274cad6347d296ce482227a59efbc3f8d39b798a6",
          "index_digest": "sha256:3ba2a949a187b09cc1b397b274cad6347d296ce482227a59efbc3f8d39b798a6",
          "worktree_digest": "sha256:3ba2a949a187b09cc1b397b274cad6347d296ce482227a59efbc3f8d39b798a6",
          "untracked_digest": "absent"
        },
        {
          "path": "AGENTS.md",
          "object_kind": {
            "head": "absent",
            "index": "absent",
            "worktree": "absent",
            "untracked": "regular"
          },
          "state": "untracked",
          "rename_from": null,
          "rename_to": null,
          "head_digest": "absent",
          "index_digest": "absent",
          "worktree_digest": "absent",
          "untracked_digest": "sha256:68da1af4ec54d65bd28cf182f29ca2c1e84f313309ef4e0b3b4f7117888142b8"
        },
        {
          "path": "custom_components/ai_plugin/__init__.py",
          "object_kind": {
            "head": "regular",
            "index": "regular",
            "worktree": "regular",
            "untracked": "absent"
          },
          "state": "unstaged",
          "rename_from": null,
          "rename_to": null,
          "head_digest": "sha256:9ae6d7d95e34ea8ef73d8a939903095b6758eca3a42c323b1ea52597dd4672b4",
          "index_digest": "sha256:9ae6d7d95e34ea8ef73d8a939903095b6758eca3a42c323b1ea52597dd4672b4",
          "worktree_digest": "sha256:3614d06b14697936cee04155d9ba931b0ab10d8e06d879d5ade16259c3cc79c8",
          "untracked_digest": "absent"
        },
        {
          "path": "custom_components/ai_plugin/frontend/history-panel.js",
          "object_kind": {
            "head": "absent",
            "index": "absent",
            "worktree": "absent",
            "untracked": "regular"
          },
          "state": "untracked",
          "rename_from": null,
          "rename_to": null,
          "head_digest": "absent",
          "index_digest": "absent",
          "worktree_digest": "absent",
          "untracked_digest": "sha256:46bffaef4a906b302cdbd2eb947062d12a920824e2bc25f4d2b59792311bf403"
        },
        {
          "path": "custom_components/ai_plugin/history_api.py",
          "object_kind": {
            "head": "absent",
            "index": "absent",
            "worktree": "absent",
            "untracked": "regular"
          },
          "state": "untracked",
          "rename_from": null,
          "rename_to": null,
          "head_digest": "absent",
          "index_digest": "absent",
          "worktree_digest": "absent",
          "untracked_digest": "sha256:0e9a215c8ec34b8102bc6b54a4d199a30cf9fc595a632c9a7a6f54ef440eeb99"
        },
        {
          "path": "custom_components/ai_plugin/manifest.json",
          "object_kind": {
            "head": "regular",
            "index": "regular",
            "worktree": "regular",
            "untracked": "absent"
          },
          "state": "clean",
          "rename_from": null,
          "rename_to": null,
          "head_digest": "sha256:c36cea72d192a3f2c7450437642b645751771b929266cd6ec824260e038efc7b",
          "index_digest": "sha256:c36cea72d192a3f2c7450437642b645751771b929266cd6ec824260e038efc7b",
          "worktree_digest": "sha256:c36cea72d192a3f2c7450437642b645751771b929266cd6ec824260e038efc7b",
          "untracked_digest": "absent"
        },
        {
          "path": "custom_components/ai_plugin/orchestrator/core.py",
          "object_kind": {
            "head": "regular",
            "index": "regular",
            "worktree": "regular",
            "untracked": "absent"
          },
          "state": "unstaged",
          "rename_from": null,
          "rename_to": null,
          "head_digest": "sha256:37aff2ceec5f6ce9c1c763806b5b16ab818042cb12212ccfbd66b5b833526780",
          "index_digest": "sha256:37aff2ceec5f6ce9c1c763806b5b16ab818042cb12212ccfbd66b5b833526780",
          "worktree_digest": "sha256:26917f4d55153959509109462ccf5b7b30fd839a89952305383cea9dcbcc2d69",
          "untracked_digest": "absent"
        },
        {
          "path": "custom_components/ai_plugin/shortcuts/actions.py",
          "object_kind": {
            "head": "regular",
            "index": "regular",
            "worktree": "regular",
            "untracked": "absent"
          },
          "state": "clean",
          "rename_from": null,
          "rename_to": null,
          "head_digest": "sha256:ad30703e52daa8ea3ae188e08c00cb1fc30a562a752ee7e1f371c7473753eb57",
          "index_digest": "sha256:ad30703e52daa8ea3ae188e08c00cb1fc30a562a752ee7e1f371c7473753eb57",
          "worktree_digest": "sha256:ad30703e52daa8ea3ae188e08c00cb1fc30a562a752ee7e1f371c7473753eb57",
          "untracked_digest": "absent"
        },
        {
          "path": "custom_components/ai_plugin/tools/ha_llm.py",
          "object_kind": {
            "head": "regular",
            "index": "regular",
            "worktree": "regular",
            "untracked": "absent"
          },
          "state": "clean",
          "rename_from": null,
          "rename_to": null,
          "head_digest": "sha256:7a5998afac3f08e912328453d9feb63adab9642e50926a96f066930b03a4faf8",
          "index_digest": "sha256:7a5998afac3f08e912328453d9feb63adab9642e50926a96f066930b03a4faf8",
          "worktree_digest": "sha256:7a5998afac3f08e912328453d9feb63adab9642e50926a96f066930b03a4faf8",
          "untracked_digest": "absent"
        },
        {
          "path": "custom_components/ai_plugin/tools/ha_local/core.py",
          "object_kind": {
            "head": "regular",
            "index": "regular",
            "worktree": "regular",
            "untracked": "absent"
          },
          "state": "clean",
          "rename_from": null,
          "rename_to": null,
          "head_digest": "sha256:4d07d76dabcb1bba51e88d688f61527e14f1455d43eb8fb4a4e32cab5e9794aa",
          "index_digest": "sha256:4d07d76dabcb1bba51e88d688f61527e14f1455d43eb8fb4a4e32cab5e9794aa",
          "worktree_digest": "sha256:4d07d76dabcb1bba51e88d688f61527e14f1455d43eb8fb4a4e32cab5e9794aa",
          "untracked_digest": "absent"
        },
        {
          "path": "custom_components/ai_plugin/tools/ha_local/lights.py",
          "object_kind": {
            "head": "regular",
            "index": "regular",
            "worktree": "regular",
            "untracked": "absent"
          },
          "state": "clean",
          "rename_from": null,
          "rename_to": null,
          "head_digest": "sha256:548db2438c1a864a4ea43ed2f5c6e77bd9ac7633acd39d19115d4e42ae1feea4",
          "index_digest": "sha256:548db2438c1a864a4ea43ed2f5c6e77bd9ac7633acd39d19115d4e42ae1feea4",
          "worktree_digest": "sha256:548db2438c1a864a4ea43ed2f5c6e77bd9ac7633acd39d19115d4e42ae1feea4",
          "untracked_digest": "absent"
        },
        {
          "path": "custom_components/ai_plugin/voice_id/__init__.py",
          "object_kind": {
            "head": "regular",
            "index": "regular",
            "worktree": "regular",
            "untracked": "absent"
          },
          "state": "clean",
          "rename_from": null,
          "rename_to": null,
          "head_digest": "sha256:837ba1a805f38b112bfb5d41bc979c6c09d2cf8b09efd2c37859f0a94de05e3b",
          "index_digest": "sha256:837ba1a805f38b112bfb5d41bc979c6c09d2cf8b09efd2c37859f0a94de05e3b",
          "worktree_digest": "sha256:837ba1a805f38b112bfb5d41bc979c6c09d2cf8b09efd2c37859f0a94de05e3b",
          "untracked_digest": "absent"
        },
        {
          "path": "reports/Home Assistant design simplification.md",
          "object_kind": {
            "head": "absent",
            "index": "absent",
            "worktree": "absent",
            "untracked": "regular"
          },
          "state": "untracked",
          "rename_from": null,
          "rename_to": null,
          "head_digest": "absent",
          "index_digest": "absent",
          "worktree_digest": "absent",
          "untracked_digest": "sha256:b66a9dc1062ed58f28be2023169f2b69e52b55343d16217879cdf67cf0d5ca16"
        },
        {
          "path": "reports/Home Assistant integration practices.md",
          "object_kind": {
            "head": "absent",
            "index": "absent",
            "worktree": "absent",
            "untracked": "regular"
          },
          "state": "untracked",
          "rename_from": null,
          "rename_to": null,
          "head_digest": "absent",
          "index_digest": "absent",
          "worktree_digest": "absent",
          "untracked_digest": "sha256:82d8e36256f72884f3a46c16b3d693aa79aff3f00cdc95b6447163750e29d5e2"
        },
        {
          "path": "requirements_test.txt",
          "object_kind": {
            "head": "regular",
            "index": "regular",
            "worktree": "regular",
            "untracked": "absent"
          },
          "state": "clean",
          "rename_from": null,
          "rename_to": null,
          "head_digest": "sha256:42941b41eab70975bf751ba3d66d814cbb9ec4559216ffa9acacef8717251dea",
          "index_digest": "sha256:42941b41eab70975bf751ba3d66d814cbb9ec4559216ffa9acacef8717251dea",
          "worktree_digest": "sha256:42941b41eab70975bf751ba3d66d814cbb9ec4559216ffa9acacef8717251dea",
          "untracked_digest": "absent"
        },
        {
          "path": "tests/components/ai_plugin/test_ha_llm.py",
          "object_kind": {
            "head": "regular",
            "index": "regular",
            "worktree": "regular",
            "untracked": "absent"
          },
          "state": "clean",
          "rename_from": null,
          "rename_to": null,
          "head_digest": "sha256:187be403794b24ac63b89b4e33a88397e76f9f9493580e8899adf21a14315c19",
          "index_digest": "sha256:187be403794b24ac63b89b4e33a88397e76f9f9493580e8899adf21a14315c19",
          "worktree_digest": "sha256:187be403794b24ac63b89b4e33a88397e76f9f9493580e8899adf21a14315c19",
          "untracked_digest": "absent"
        },
        {
          "path": "tests/components/ai_plugin/test_history.py",
          "object_kind": {
            "head": "absent",
            "index": "absent",
            "worktree": "absent",
            "untracked": "regular"
          },
          "state": "untracked",
          "rename_from": null,
          "rename_to": null,
          "head_digest": "absent",
          "index_digest": "absent",
          "worktree_digest": "absent",
          "untracked_digest": "sha256:f7707789e8a9c406f2643ca73d2b79e3c59a12214d64dbea40adb3312a252f5c"
        },
        {
          "path": "tests/conftest.py",
          "object_kind": {
            "head": "regular",
            "index": "regular",
            "worktree": "regular",
            "untracked": "absent"
          },
          "state": "unstaged",
          "rename_from": null,
          "rename_to": null,
          "head_digest": "sha256:7ec116629b29e14e4505be1b876d72e554c040dbd930ba173406fa330675f332",
          "index_digest": "sha256:7ec116629b29e14e4505be1b876d72e554c040dbd930ba173406fa330675f332",
          "worktree_digest": "sha256:f58a3fa6a871c8028e02aba8726da1a316ed79ab8e2779317648e5bcb1c9e8d9",
          "untracked_digest": "absent"
        },
        {
          "path": "tests/frontend/history-panel.test.cjs",
          "object_kind": {
            "head": "absent",
            "index": "absent",
            "worktree": "absent",
            "untracked": "regular"
          },
          "state": "untracked",
          "rename_from": null,
          "rename_to": null,
          "head_digest": "absent",
          "index_digest": "absent",
          "worktree_digest": "absent",
          "untracked_digest": "sha256:4433fa5245e502109918c9e2692268b57e8b403397dae694c309b16f8e2f95dc"
        }
      ]
    },
    "primary_symbols": [
      {
        "symbol": "HassToolSource._api",
        "file": "custom_components/ai_plugin/tools/ha_llm.py",
        "lines": "151-162",
        "role": "policy and API acquisition"
      },
      {
        "symbol": "HassToolSource.call_tool",
        "file": "custom_components/ai_plugin/tools/ha_llm.py",
        "lines": "184-223",
        "role": "execution"
      },
      {
        "symbol": "async_unload_entry",
        "file": "custom_components/ai_plugin/__init__.py",
        "lines": "96-113",
        "role": "entry lifecycle"
      },
      {
        "symbol": "Orchestrator._dispatch_tool",
        "file": "custom_components/ai_plugin/orchestrator/core.py",
        "lines": "see current source",
        "role": "ordered dispatch; HIGH impact"
      }
    ],
    "related_symbols": [],
    "execution_path": [
      "Capture original HA Context and separately determine speaker memory key",
      "authorize discovery and each dispatch under explicit selected API and userless policy",
      "expand and validate action targets and exposure",
      "execute exactly once in ordered bounded loop",
      "project results to HA transcript without replay"
    ],
    "pdg_constraints": [
      {
        "description": "read-only branch guards tool filtering; non-Assist error permits Assist fallback",
        "affected_statements": [
          "custom_components/ai_plugin/tools/ha_llm.py:151-162"
        ],
        "implementation_consequence": "test both paths without privilege broadening"
      },
      {
        "description": "Exposure unavailable or exception returns true in local _is_exposed; truncated basic-block PDG slice",
        "affected_statements": [
          "custom_components/ai_plugin/tools/ha_local/core.py:82-89"
        ],
        "implementation_consequence": "fail closed for action targets independently of model parameters"
      }
    ],
    "architectural_patterns": [
      {
        "pattern": "admin-guarded entry-scoped WS",
        "example_location": "custom_components/ai_plugin/history_api.py:104-158",
        "usage_guidance": "preserve server-side checks"
      }
    ],
    "files_to_modify": [
      {
        "file": "custom_components/ai_plugin/tools/ha_llm.py",
        "symbols": [
          "HassToolSource._api",
          "HassToolSource.async_refresh_tools",
          "HassToolSource.call_tool"
        ],
        "intended_change": "least privilege at discovery and execution"
      },
      {
        "file": "custom_components/ai_plugin/diagnostics.py",
        "symbols": [],
        "intended_change": "new privacy allowlist"
      },
      {
        "file": ".github/workflows/test.yml",
        "symbols": [],
        "intended_change": "real HA and frontend CI"
      },
      {
        "file": "custom_components/ai_plugin/orchestrator/core.py",
        "symbols": [
          "Orchestrator._dispatch_tool"
        ],
        "intended_change": "propagate authenticated turn context and separate speaker personalization"
      },
      {
        "file": "custom_components/ai_plugin/tools/ha_local/core.py",
        "symbols": [],
        "intended_change": "fail-closed exposure and action authorization"
      }
    ],
    "tests": [
      {
        "file": "tests/components/ai_plugin/test_ha_llm.py",
        "scenarios": [
          "identity and settings changes deny execution",
          "read-only and absent annotations",
          "fallback does not escalate"
        ]
      },
      {
        "file": "tests/components/ai_plugin/test_history.py",
        "scenarios": [
          "entry isolation and lifecycle"
        ]
      },
      {
        "file": "tests/frontend/history-panel.test.cjs",
        "scenarios": [
          "stale responses and disconnect"
        ]
      },
      {
        "file": "new isolated real-HA suite",
        "scenarios": [
          "linked and unlinked speakers cannot change caller authority",
          "userless writes denied unless explicitly allowed",
          "hidden expanded targets and model exposure override denied",
          "ordered tool calls execute exactly once"
        ]
      }
    ],
    "verification_commands": [
      "ruff check custom_components tests",
      "pytest tests/ -v",
      "node --test tests/frontend/history-panel.test.cjs"
    ],
    "risks": [
      "Graph LOW does not establish security",
      "Dirty observability work must survive",
      "real HA dependencies may conflict",
      "HIGH impact _dispatch_tool: direct callers _message_answer_turn and _run_tool_loop",
      "Userless service context is not inherently least privilege"
    ],
    "assumptions": [
      "Verify 2025.7 patch and interpreter compatibility before retaining minimum"
    ],
    "open_questions": [
      "Choose narrowly allowed userless operations or deny userless actions by default",
      "Verify real-version ChatLog projection and optional progress mechanism",
      "Verify 2025.7 support with isolated real core"
    ],
    "avoid": [
      "Do not repeat full repository discovery",
      "Do not replace established patterns without evidence",
      "Do not replace or discard dirty observability work",
      "Do not treat read-only annotations as authorization",
      "Do not substitute recognized speaker for HA authority",
      "Do not allow model exposure override or replay actions for logging",
      "Do not delete memory, voice, local models, external MCP or admin timeline"
    ]
  }
}
```

## 12. Assumptions and Open Questions
- [assumed] Exact semantics of safe ChatLog projection, concurrency and policy revalidation require tests against pinned core; retain existing history until equivalence is proven. Userless allowlist beyond deny-by-default needs an explicit product decision.
- [verified] Review evidence and migration recommendations are in `reports/Home Assistant design simplification.md`; source observations are not proof of an exploit or runtime behavior.
- [assumed] 2025.7.0 minimum can be retained: verify a real 2025.7 patch with supported interpreter and dependencies; if impossible report evidence and seek agreement before raising minimum. 2026.11.2 is a specified target, not a passed test.
- [assumed] Existing users may depend on inherited MCP API settings; decide explicit migration and whether to offer an opt-in main-URL-like mode only after real-version behavior tests; never silently broaden existing access.
- Discovery for contexts with no user/device and admin-required APIs requires a concrete product policy and per-turn identity propagation; default to fail-closed. Pinned 2026.11.2 `async_get_api` enforces `requires_admin` at instance construction; verify earlier versions and dispatch-time policy changes separately.
- Validate whether configured own-server fallback (`test_ha_llm.py:187-195`) can broaden access, including external token authority, before preserving or replacing fallback.
- HA source/docs are living: recheck deadlines, exact API signatures, release/Python pins, endpoint policy and distribution flow at execution. Source review identifies no runtime validation. Defer unrelated refactors and Marketplace changes.

## 13. Definition of Done
Exact HA 2026.11.2 real-core and browser/frontend CI pass; priority-zero identity, userless and exposure tests prove forbidden actions have no side effects; personalization, memory, voice, local models, MCP and ordered safeguards have parity; tested supported minimum/intermediate are disclosed accurately; beta is advisory. Discovery and execution both deny unauthorized or stale-policy operations across matrix. Diagnostics contain no sensitive canaries. Setup/unload failures and multi-entry UI have regression coverage. Existing dirty history behavior remains intact and admin-protected. Documentation describes operational boundaries and migration; all impact and precommit gates pass.
