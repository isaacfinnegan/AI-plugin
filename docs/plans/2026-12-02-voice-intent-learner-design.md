# Voice intent learner, adapted for AI-plugin: design (2026-12-02)

Supersedes the deployment assumptions in `~/Projects/echodots/docs/2026-11-16-voice-intent-learner-design.md`. That design assumed the **Qwen** pipeline: HA's default agent first, then the Local OpenAI LLM agent, with a nightly job on isaacstudio and review in Slack. The Echo devices now use the **AI Plugin (test)** pipeline (`01m7ktn7sypbpc67003r9zq1hq`), with AI-plugin as the conversation agent. Since 2026-12-02 the deployed fork is upstream v1.4.1 plus a few local commits (see `AGENTS.md`), which brings upstream's control center (sidebar page, live feed, settings tabs, per-user access).

Revised the same day, and again on 2026-12-03 for the 1.4.1 base:
- Isaac asked for an **in-HA page** that lists common phrases that are good candidates for automation, where one click creates the automation. Review and apply move from Slack into AI-plugin.
- The proposed "learned rules" layer inside AI-plugin is **dropped**. Every fix it offered is covered by HA aliases, HA sentence-trigger automations or fork code fixes.
- 2026-12-03: the fork's own history store, route labels and strict authorization were dropped in the move to 1.4.1. The design now builds on upstream's activity log (`activity.py`), `Orchestrator.last_turn` and control center (`panel/`) instead, and the suggestions are a tab in that page, not a separate page.

Status: design only. Nothing has been built, installed or enabled.

## 1. Current routing and what it means for learning

```
Echo / HA app ─► Assist pipeline "AI Plugin (test)" (prefer_local on)
   │
   ├─ tier 1: HA default agent: built-in intents, custom_sentences/en/*.yaml,
   │          automation sentence triggers (weather_voice_home, plex_voice_play_title)
   │          → handled by HA, ~2–30 ms. AI-plugin never sees these turns.
   │
   └─(miss)─► AI-plugin Orchestrator.async_process
               ├─ tier 2: deterministic pre-LLM layers (orchestrator/core.py:643–905):
               │          timer callback, enrollment, alarm, broadcast, message answer,
               │          try_shortcut (time, sun, "<attr> in <area>"), media, sweep,
               │          single-device action, find-my-phone → ~1–50 ms
               └─ tier 3: LLM tool loop on gmlx qwen3.6-35b-a3b with AI-plugin tools
                          (get_entity, list_entities, search_entities, set_area_state,
                          media_command, play_music, web_search, …) plus HA's MCP tools
                          (HassTurnOn, GetLiveContext, …) → 1–60 s
```

What this means for the learner:

1. **A turn that HA didn't handle didn't necessarily reach the LLM.** In the voice recorder (AI Plugin (test), 2026-11-17 to 2026-12-02), 19 of the 131 runs HA passed on to AI-plugin were answered by its shortcuts in under 200 ms. The real fallthrough is "AI-plugin route = LLM".
2. **Only AI-plugin knows which tool and entity the LLM used.** HA's pipeline debug data has no tool calls for this agent (the recorder's `tool_calls` column is empty for all 172 runs). Capture therefore has to happen inside AI-plugin.
3. **A sentence-trigger automation is the right output.** It runs in tier 1, before AI-plugin, answers in about 10 ms with a live state lookup, reloads without a restart, and the user can see and edit it in HA's own automation editor. `weather_voice_home` (2026-12-02, 5 s → 10 ms) is the template. Note that HA 2026.11 filters `HassGetState` from local matches on CONTROL pipelines, which is another reason to use sentence triggers rather than built-in intents for read questions.
4. **Upstream 1.4.1 already has most of the building blocks:**
   - `activity.py` (`ActivityLog`): every turn's text, reply, seconds, device, kind, tool **names** and safeguards; the last 50 in memory and the last 20 kept in `.storage/ai_plugin_activity.<entry>`; listeners are called on each recorded turn (`add_listener`). It also records turns that sentence-trigger automations answered (agent `sentence_trigger`), which tells the learner when a created automation fired.
   - `Orchestrator.last_turn`: the tool names and safeguards of the turn just finished; `conversation._log_activity` writes it into the feed.
   - `panel/` (control center): a sidebar page for every user with tabs (`TABS` in `panel/frontend/ai-plugin-panel.js`), WS commands in `panel/api.py` with per-command `require_admin`, and a reduced view for non-admins.
   - `shortcuts/registry.is_exposed`, `helpers.storage.Store` (scheduler, diary, voice_id, activity).
   - Missing: which shortcut answered a turn (the feed only says `answered`), tool **arguments** and resolved entity ids, and a store longer than 20 turns.

### What the data says (recorder, AI Plugin (test), 172 runs)

- 35 handled by HA (tier 1), 19 by AI-plugin shortcuts (tier 2), 112 by the LLM (tier 3), 6 incomplete.
- Of the 112 LLM turns, 21 were one or two words ("You", "Yep", "Stop."): mostly false wakes or echo, not candidates.
- Candidates seen: "what's the humidity in the guestroom" (24.6 s, while the same question for the bedroom hit a shortcut in 2 ms; not yet diagnosed), "what's the temperature?" with no area, "what's going on today" / "when's the next meeting" (calendar), and the weather phrasings that `weather_voice_home` now covers.
- Not candidates: general knowledge, web questions, place-specific weather, multi-turn corrections.

## 2. Goal and non-goals

Goal: a **Suggestions** tab in upstream's AI Plugin control center that lists phrases people often say that reached the LLM but had a simple, deterministic result (one state read, or one on/off of one device). Each suggestion shows the phrasings, how often they were said, how long they took and what the LLM did. **Create automation** previews a sentence-trigger automation and, after confirmation, saves it in HA. The phrase is then answered in tier 1 the next time.

Non-goals: a model in the request path; changing AI-plugin's prompt or tool loop; creating anything without a person clicking; learning from general-knowledge or web turns; a rules engine inside AI-plugin.

## 3. Design

Everything runs inside AI-plugin on HA. The isaacstudio voice recorder stays as an independent measurement tool and isn't required.

```
┌──────────────────────────── HA ─────────────────────────────────────────────┐
│ tier 1 ◄──────────────── created automations (automations.yaml) ◄───┐       │
│   │ miss                                                            │       │
│ AI-plugin ─ tier 2 shortcuts ─ tier 3 LLM                           │       │
│   │ (A) route in last_turn  (B) capture (ActivityLog listener)      │       │
│   │                           └─► Store ai_plugin_learner.<id>      │       │
│   │                     (C) suggestions: group + score on request   │       │
│   │                                     │ ai_plugin/suggestions/*   │       │
│   │                     (D) control center "Suggestions" tab ─ preview ─► POST config/automation/config/<id>
│   │                                                   (the user's own HA credentials)
└─────────────────────────────────────────────────────────────────────────────┘
```

### A. Record which path answered

Upstream's feed records `kind` (answered, echo, offline, error) and tool names, but not which deterministic shortcut answered. Add a `route` field to `Orchestrator.last_turn` (`shortcut`, `media`, `sweep`, `action`, `phone`, `broadcast`, `message`, `refusal`, `alarm`, `timer`, `sentence_trigger`, `llm`), set where each branch of `async_process` returns, and pass it through `_log_activity` to `ActivityLog.record` (one more stored field, shown in the feed). It's small, generic and a good upstream PR candidate. It also makes the feed itself more useful.

### B. Capture (`learner.py`, new; option "Suggest automations from conversations", off by default)

An `ActivityLog` listener (`add_listener`), registered only when the option is on, plus a small extension of `last_turn` for the fields the feed doesn't keep. Per turn it records:

| Field | Source | Notes |
|---|---|---|
| ts, conversation id, device_id, user_id, language, voice_mode | `async_process` args | `user_id` is usually empty for satellites |
| text | `message` | household speech |
| route | `last_turn["route"]` from A | |
| tool calls: name + **sanitized** args | `last_turn` (extended to keep sanitized args alongside the names it already builds from `tool_msgs`) | args only for an allow-list of HA/read tools (`get_entity`, `list_entities`, `search_entities`, `set_area_state`, `set_brightness`, `media_command`, `Hass*`, `GetLiveContext`, `GetDateTime`, calendar reads), and only the keys `entity_id`, `name`, `area`, `domain`, `state`, `action`, `command`. Web, `tell`, message, memory and MCP tools: name only. |
| resolved entity_ids | tool results (ids only, never values) | what the LLM finally read or acted on |
| outcome | reply empty or not, grounding retries, `ActionDenied`, error code | |
| timings | the feed's `seconds`; the cache-metrics log for prompt/cached tokens | |
| re-ask flag | next turn on the same history id within 30 s | signal that the answer was wrong |

Storage: `helpers.storage.Store("ai_plugin_learner.<entry_id>")`, bounded (default 2,000 turns and 30 days, oldest evicted). Saves are batched with `async_delay_save`, never awaited on the response path, and all exceptions are swallowed, as `_log_activity` already does. Cleared when the option is turned off and when the entry is removed. Kept out of diagnostics, entity state and the recorder.

The activity store isn't simply enlarged: it keeps 20 turns for the live feed and has no tool arguments. The learner needs 30 days and sanitized arguments, under its own opt-in and retention, so it gets its own store fed by the same listener.

### C. Suggestions (computed on request, no model)

When the panel asks, AI-plugin groups and scores the captured turns. That's at most 2,000 records, so it's cheap, and nothing runs in the background.

- **Candidates:** `route = llm`; at most two tool calls, all from the arg-kept allow-list; ending in **exactly one** resolved entity read, or one on/off of one entity; no web, MCP, message or memory tool; no grounding retry; non-empty reply; no re-ask.
- **Drop:** turns of one or two words (shown only as a false-wake count), multi-turn chains, `ActionDenied`, entities no longer exposed, and denied domains for actions (lock, cover, alarm_control_panel, climate, and the SPAN breaker switches).
- **Group:** by normalized text (lowercase, no punctuation, numbers abstracted, area names → `{area}`) **and** the same resolved entity and action. One phrase that resolved to different entities isn't a candidate.
- **Rank:** count in the last 30 days × median LLM latency. Show only groups said at least 2 times (setting).
- **Already covered:** run each phrasing through `conversation/agent/homeassistant/debug`. If HA already matches it, hide it: a new automation or sentence was added since.
- **Suggested fix type:**
  - one exposed entity read → **answer automation** (sentence trigger + `set_conversation_response` with a live template, unavailable/unknown handled);
  - one on/off → **action automation** (sentence trigger + `homeassistant.turn_on/off` on that entity + a short spoken confirmation);
  - the area or name in the phrase is a near-miss of an existing area/entity (e.g. "guestroom" vs "Guest Room") → **add alias** instead, because one alias helps HA, AI-plugin's shortcuts and the LLM at once;
  - anything else → shown as **"needs a code fix"**, with a link to copy the transcripts. No button.

Each suggestion carries its source turn ids, an explanation ("said 4×, median 8.7 s; the LLM read `sensor.guest_room_humidity`"), and a dismiss state.

### D. Control center tab: "Suggestions"

A new entry in `TABS` (`panel/frontend/ai-plugin-panel.js`) with its data from new `ai_plugin/suggestions/*` commands in `panel/api.py`. It lists suggestions with their phrasings, counts, latency saved and fix type. Each one has **Preview**, **Dismiss** and, depending on the fix, **Create automation** or **Add alias**.

**Preview** shows the generated automation as editable YAML:
- Sentence-trigger `command` lines are generated deterministically from the grouped phrasings: the exact phrasings, with `[the]`/`[please]` made optional and `{area}` kept as a slot only when the source turns covered several areas with the same attribute.
- `alias: "Learned: <phrase>"`, and a `description` recording AI-plugin, the date and the source count.
- An id prefix `ai_plugin_learned_`.
- The response template copies the `weather_voice_home` safety pattern (unavailable/unknown → a fixed safe reply). Units come from the entity, as in `shortcuts/sensors._format_state`.

Before **Create** is enabled, AI-plugin checks the preview through `ai_plugin/suggestions/validate`, using hassil (already an HA dependency):
1. The YAML parses, and each `command` is valid hassil.
2. Every source phrasing matches.
3. None of the last 30 days' other LLM-only phrasings match (precision guard against templates that are too broad).
4. No phrasing matches an existing local intent with a different result (`conversation/agent/homeassistant/debug`).
5. The entity is still exposed, and actions aren't in a denied domain.

**Create** sends `POST /api/config/automation/config/<id>` **from the browser with the signed-in user's own HA credentials** (`hass.callApi`), the same call HA's automation editor makes. HA's own admin check and validation apply, and the automation lands in `automations.yaml` and reloads automatically. AI-plugin never writes HA config with its own privileges. After saving, the panel offers **Open in automation editor** (`/config/automation/edit/<id>`). Action automations are created **disabled** by default; the user enables them after a test.

**Add alias** uses `config/area_registry/update` or `config/entity_registry/update` over WebSocket from the browser, again with the user's own credentials. The previous aliases are shown and kept for undo.

**After creation** the suggestion moves to a "Created" list with the automation id. AI-plugin counts `automation_triggered` events for `ai_plugin_learned_*` ids (tier-1 hits never reach AI-plugin otherwise) and flags automations that were followed by a re-ask on the same satellite within 30 s. **Undo** deletes the automation (`DELETE /api/config/automation/config/<id>`) or restores the alias.

### Who can see and do what

HA only lets administrators create or edit automations and registry entries, and the panel shouldn't bypass that.

| | Administrator | Other HA users |
|---|---|---|
| See the panel | yes | yes, if the option "Show suggestions to all users" is on (default off) |
| Suggestions they see | all | aggregated groups only: phrasing, count and latency, from shared voice satellites and their own text chats. Never other users' own text chats. Groups said by fewer than 2 people, or fewer than 3 times, are hidden so a single person's requests aren't exposed. |
| Create automation / Add alias | yes | no; they get **Suggest to admin**, which marks the group and shows an HA persistent notification to administrators |
| Dismiss / Undo | yes | no |

The control center is already visible to every user in 1.4.1, with admin-only tabs filtered in the frontend and `@websocket_api.require_admin` on admin commands in `panel/api.py`. Follow that pattern: create, alias, dismiss and undo commands are `require_admin`; the list command returns the aggregated non-admin view to non-admins, and is admin-only unless "Show suggestions to all users" is on. The frontend filter is convenience only; the server-side checks are the boundary.

### Optional later: model-assisted wording

An admin-only **Broaden phrasing** button in the preview asks AI-plugin's configured LLM for alternative `command` lines given the group. It runs only on click, never during a voice turn, and its output goes through the same validation before it can be saved. It's left out of the first version because the deterministic phrasings already cover what people said.

## 4. Notifications and measurement

- Weekly HA persistent notification to admins: "N new automation suggestions". A Hermes Slack DM (`slack:D0BJPJTNF7B`) is optional, sent from isaacstudio through a read-only count command (`ai_plugin/suggestions/summary`).
- The isaacstudio voice recorder and week report stay as an independent check of tier 1/2/3 shares and latency per satellite.

## 5. Implementation notes

- Run `/gitnexus-plan` before implementing. `Orchestrator.async_process` and `_process_turn` (orchestrator/core.py) are the central request path; impact analysis returns risk UNKNOWN for it (HA calls it), so treat it as unresolved: keep call shapes unchanged and confirm callers by text search. The warm-up wrapper and `sentence_trigger` must keep being forwarded.
- New modules: `learner.py` (ActivityLog listener + store), `suggestions.py` (grouping, scoring, YAML generation, validation). Changes: `orchestrator/core.py` (`last_turn` route and sanitized args), `conversation._log_activity` and `activity.py` (route field), `panel/api.py` (suggestions commands), `panel/frontend/ai-plugin-panel.js` (tab), `__init__.py` (lifecycle), the options flow and strings. A (route in the feed) is a candidate upstream PR; B–D are likely fork-only unless upstream wants them.
- Tests: capture on/off parity (same reply, deltas and tool counts), sanitization canaries (secrets in web/MCP args never stored), bounds and eviction, grouping and scoring, YAML generation snapshots, validation precision, the permission matrix above for every command, and the panel never writing HA config itself.
- Deploying a new fork build is a live HA change: approval, backup of `custom_components/ai_plugin`, `ha core check`, restart, recorded in the echodots and finneganhome docs.

## 6. Open questions

1. Retention of the capture store on HA's disk: are 30 days and 2,000 turns acceptable? The recorder DB on isaacstudio already holds the same transcripts.
2. Non-admin visibility: is the aggregated view in §3 enough, or should non-admins see nothing but their own text chats?
3. Should action automations be created disabled (proposed), or enabled after a passing validation?
4. Should these fork changes be offered upstream (`bigbabol1/AI-plugin`)?

## 7. Increments

1. **A** (route in `last_turn` and the live feed) + tests; offer it upstream. Deploy with approval.
2. Hand-fix the current top misses from the recorder (diagnose the guestroom humidity miss, "what's the temperature" without an area, calendar "what's going on today") to confirm the automation pattern beyond weather.
3. **B** capture + **C** suggestions with an admin-only list (no create button yet). Check the suggestions against the recorder for a week.
4. **D** preview, validation and **Create automation** / **Add alias** for admins.
5. Non-admin view and "Suggest to admin"; then the optional model wording.
