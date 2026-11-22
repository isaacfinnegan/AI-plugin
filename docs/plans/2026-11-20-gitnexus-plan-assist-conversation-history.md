# GitNexus Engineering Plan: Assist conversation history
Standard · feature, privacy and concurrent state · full form · HEAD `4f5d77c8c6e08b3ec6cb3a5ef950ddc1bea593b3`. Index matches HEAD; stale analyzer provenance — source-weighted limitation. No PDG or taint layer.

## 1. Objective
Let an authorized HA administrator browse recent Assist sessions by integration entry, inspect each prompt, delivered reply or interrupted fragment, understand the sequence and duration of processing steps, and clear the collection. This is an operator view, not model memory.

## 2. Current Behaviour
[verified, source-derived] `custom_components/ai_plugin/conversation.py:875–895,1029–1062,1148–1153`: the HA session ID returned to the caller differs potentially from the follow-up/language-aware history ID. Echoes bypass processing; errors can become spoken replies; stream cleanup runs in finally. The info log currently includes an input excerpt and identifiers.

## 3. Relevant Architecture
[verified, source-derived] `custom_components/ai_plugin/__init__.py:69–70,91–93` owns entry-specific runtime state. `custom_components/ai_plugin/orchestrator/core.py:1005–1016,1609–1618,1652,1706,2120–2127` selects completion modes, calls tools, and can recover via an alternative action. Collect events at actual decisions, not by parsing logs or inferring calls from final prose.

## 4. GitNexus Findings
[graph] UID-scoped upstream impact on Orchestrator.async_process, depth 3: zero resolved direct callers, risk UNKNOWN. Source contradicts any conclusion of isolation (conversation.py:1033). Keep existing call shapes valid. No graph finding is load-bearing.

## 5. Statement-Level PDG Findings
[graph] `pdg_query(controls)` and `explain` report missing layers, not clean data flow. [verified, source-derived] conversation.py:980–1048 sends a transient filler separately from response deltas and may stream a buffered final reply. Capture only presentation-approved content, never provider draft tokens. Do not replay callbacks or change stream capability detection.

## 6. Proposed Changes
1. Create an entry-owned, event-loop-only store, separate from model history. Group by effective history ID internally; expose opaque group and turn IDs. Start after false-wake/echo suppression. Allocate a unique handle per turn; record UTC start and monotonic elapsed time. States: active → completed, failed or cancelled exactly once. Keep released partial text separate from the authoritative final (do not concatenate both); cap and mark truncation. Preserve partials on exceptions; re-raise cancellation unchanged.
2. Proposed defaults: 32 groups per entry, 16 turns/group, 64 events/turn, 4096 UTF-8 bytes each for prompt, partial and final. Evict least recently active group and oldest turn deterministically, even if active; invalid handles become no-ops. Bound identifiers and event fields; after overflow count dropped events without allocating. Clear atomically increments a generation, drops all references, and invalidates stale writers. Handles must not retain evicted records. Unload discards the store. Never clear model history, diary or HA ChatLog.
3. Use a turn-scoped observer, not a mutable current-turn field on the orchestrator. A task-local handle with token reset in finally avoids changing provider interfaces; closed handles ignore inherited background writes. Synchronous bounded recording only, no I/O or tasks on the response path. Guard observer errors locally, not the observed operation. Emit routing choice, provider attempt start/end, tool dispatch start/end, retries/fallbacks and terminal errors at points of execution. Pair attempts with local span IDs; use per-turn sequence numbers for ties and monotonic milliseconds for elapsed/duration. Allowlist event kinds, stable branch labels, known provider/tool categories, outcome and error codes. Unknown names map to other. Never store payloads, URLs, headers, raw exceptions, credentials or tool arguments/results as diagnostics. Replace the touched raw input log with content-free metadata. Map errors containing raw exception interpolation to a safe display label in history.
4. Register authenticated HA WebSocket commands once: entry-scoped `ai_plugin/history/list` (bounded summaries without transcript), `/get` (one opaque group and bounded turn snapshots), `/clear` (entry-wide, idempotent). Require HA admin on **every** command before resolving entry or group; voice identity is not authorization. Reject unknown fields, enforce page cap, return not-found for absent/unloaded entries. Copy snapshots, never hand out live lists. No transcript in entity state, recorder, diagnostics export, bus or client storage.
5. Add an admin-only HA sidebar panel with entry selector, recent conversations, chronological turns, partial/error/truncation labels and expandable event timeline. Use HA-authenticated connection, render strings as text, refresh on demand (including active turns), confirm scoped clear, discard stale async results on clear/switch/unmount. Show empty, evicted, denied and disconnected states. Register panel once across entries and remove after last unload. Prefer pull over live subscriptions: bounded work and no per-token fanout, at cost of manual refresh.

## 7. Implementation Sequence
Land store invariants and fake-clock tests first; wire entry lifecycle and authorized API second. Add conversation boundary capture and verify streaming parity before adding orchestrator events. Build panel against stable API last; smoke test with two entries and an unprivileged account. Each stage must work without an active UI.

## 8. Test Strategy
Interleave two turns with identical timestamps; verify ordering, grouping after follow-up, isolation, cap/eviction, UTF-8 truncation and clear during an active request. Compare recorder absent/working/throwing: same response, tool counts, delta ordering, exceptions and cancellation. Exercise buffered, interrupted, filler-only, silent echo, retry, direct route, tool failure then fallback. Insert diagnostic canaries in headers, tool args/results and exception text; assert absent from logs/events/API metadata. Test all commands denied before lookup, cross-entry selection and unload/reload. In HA verify literal markup in transcript, no browser persistence, confirmation/cancel and result races. CI commands in §11; planning did not run tests.

## 9. Risk and Impact Analysis
Raw transcript visibility is intentionally privileged, unlike sanitized diagnostics. Extending access to ordinary users requires a separate reliable ownership policy. A global current-turn pointer corrupts concurrent traces; generation checks prevent late completion resurrecting cleared transcripts. Existing system logs and HA history have independent retention: do not advertise clear as global erasure.

## 10. Files Expected to Change
Integration entry setup, conversation handler and orchestrator core; new history store/API modules and static panel under the integration, new history tests. Add localized UI labels and operator documentation. Avoid provider API changes unless an actual fallback occurs inside an adapter and is otherwise invisible.

## 11. Reusable Implementation Context
```json
{
  "implementation_context": {
    "task_summary": "Entry-scoped bounded Assist history and admin panel",
    "acceptance_criteria": [
      "Grouped prompt/final/partial turns",
      "Ordered timed sanitized events",
      "Authorized browse and clear",
      "No changes to Assist outcomes"
    ],
    "evidence_provenance": {
      "schema_version": 2,
      "head_commit": "4f5d77c8c6e08b3ec6cb3a5ef950ddc1bea593b3",
      "generated_plan_path": "docs/plans/2026-11-20-gitnexus-plan-assist-conversation-history.md",
      "global_dirty_digest": {
        "algorithm": "sha256",
        "canonicalization": "gitnexus-evidence-provenance-v2 NUL-framed UTF-8 records",
        "value": "4f1900ef29066661c1755b5b3f26af3c14d88cc81df714dca39c20b18e29a9ee"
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
          "path": "custom_components/ai_plugin/__init__.py",
          "object_kind": {
            "head": "regular",
            "index": "regular",
            "worktree": "regular",
            "untracked": "absent"
          },
          "state": "clean",
          "rename_from": null,
          "rename_to": null,
          "head_digest": "sha256:9ae6d7d95e34ea8ef73d8a939903095b6758eca3a42c323b1ea52597dd4672b4",
          "index_digest": "sha256:9ae6d7d95e34ea8ef73d8a939903095b6758eca3a42c323b1ea52597dd4672b4",
          "worktree_digest": "sha256:9ae6d7d95e34ea8ef73d8a939903095b6758eca3a42c323b1ea52597dd4672b4",
          "untracked_digest": "absent"
        },
        {
          "path": "custom_components/ai_plugin/conversation.py",
          "object_kind": {
            "head": "regular",
            "index": "regular",
            "worktree": "regular",
            "untracked": "absent"
          },
          "state": "unstaged",
          "rename_from": null,
          "rename_to": null,
          "head_digest": "sha256:9cbcf32d96e033176df56a63c81cf7808a5aacaa0436848526e89d0d17b1ffb4",
          "index_digest": "sha256:9cbcf32d96e033176df56a63c81cf7808a5aacaa0436848526e89d0d17b1ffb4",
          "worktree_digest": "sha256:53aeb647e102abe7bd66e7422a29180c5492cd63b4ea3fe5160581f9c24450ae",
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
          "state": "clean",
          "rename_from": null,
          "rename_to": null,
          "head_digest": "sha256:37aff2ceec5f6ce9c1c763806b5b16ab818042cb12212ccfbd66b5b833526780",
          "index_digest": "sha256:37aff2ceec5f6ce9c1c763806b5b16ab818042cb12212ccfbd66b5b833526780",
          "worktree_digest": "sha256:37aff2ceec5f6ce9c1c763806b5b16ab818042cb12212ccfbd66b5b833526780",
          "untracked_digest": "absent"
        }
      ]
    },
    "primary_symbols": [
      {
        "symbol": "_async_handle_message",
        "file": "custom_components/ai_plugin/conversation.py",
        "lines": "857\u20131153",
        "role": "turn boundary"
      },
      {
        "symbol": "async_process",
        "file": "custom_components/ai_plugin/orchestrator/core.py",
        "lines": "589,1005\u20131016",
        "role": "routing"
      }
    ],
    "related_symbols": [
      {
        "symbol": "async_unload_entry",
        "relationship": "lifecycle",
        "relevance": "invalidate handles"
      }
    ],
    "execution_path": [
      "resolve history ID",
      "filter echo",
      "process route/provider/tools",
      "release deltas",
      "finalize reply"
    ],
    "pdg_constraints": [],
    "architectural_patterns": [
      {
        "pattern": "entry-scoped runtime data",
        "example_location": "custom_components/ai_plugin/__init__.py:70",
        "usage_guidance": "store ownership"
      }
    ],
    "files_to_modify": [
      {
        "file": "custom_components/ai_plugin/__init__.py",
        "symbols": [],
        "intended_change": "entry lifecycle"
      },
      {
        "file": "custom_components/ai_plugin/conversation.py",
        "symbols": [],
        "intended_change": "turn boundary and privacy"
      },
      {
        "file": "custom_components/ai_plugin/orchestrator/core.py",
        "symbols": [],
        "intended_change": "safe event emission"
      },
      {
        "file": "custom_components/ai_plugin/history.py",
        "symbols": [],
        "intended_change": "new store"
      },
      {
        "file": "custom_components/ai_plugin/history_api.py",
        "symbols": [],
        "intended_change": "new commands"
      },
      {
        "file": "custom_components/ai_plugin/frontend/history-panel.js",
        "symbols": [],
        "intended_change": "new HA panel"
      }
    ],
    "tests": [
      {
        "file": "tests/components/ai_plugin/test_history.py",
        "scenarios": [
          "clear mid-stream",
          "bounded concurrent turns",
          "denied list/get/clear",
          "sanitized diagnostics",
          "stream parity"
        ]
      }
    ],
    "verification_commands": [
      "ruff check custom_components tests",
      "pytest tests/ -v"
    ],
    "risks": [
      "cross-entry disclosure",
      "partial/final duplication",
      "stale writes"
    ],
    "assumptions": [
      "Verify admin-only policy and cap defaults before release"
    ],
    "open_questions": [
      "Verify panel registration lifecycle on supported HA versions"
    ],
    "avoid": [
      "No log scraping, persistence, provider replay or token fanout"
    ]
  }
}
```

## 12. Assumptions and Open Questions
[assumed] Admin-only access and proposed caps are conservative defaults; confirm with owner. Validate panel registration APIs on minimum supported HA; defer durable storage, export and per-user sharing. Index refresh skipped: runner `node .gitnexus/run.cjs` has unknown index build identity. Once verified current, `analyze --index-only --pdg` can strengthen control/taint evidence.

## 13. Definition of Done
An admin can browse two independent sessions, inspect one interrupted response and distinguish a failed attempt from its successful fallback, then clear one entry while it streams without resurrection. Non-admin calls fail, canaries are absent from diagnostic fields, restart leaves history empty, limits hold and regression tests and HA panel smoke checks pass.
