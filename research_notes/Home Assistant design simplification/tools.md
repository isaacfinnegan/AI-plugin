# Tool execution, permissions, and LLM/MCP: AI-plugin compared with Home Assistant 2026.11.2

Scope: how AI-plugin discovers, authorizes and executes tools (HA's Assist tools, external MCP servers, plugin-local `ha_local` tools), compared with Home Assistant (HA) **2026.11.2**. I checked the tag `refs/tags/2026.11.2` against commit `ff5d56b825a0fb66b03d01bc297d49e206cdaba3` using the GitHub API, and `homeassistant/const.py` there reads `2026 / 11 / "2"`. I fetched the source files raw from that tag. Plugin evidence comes from the working tree at HEAD `4f5d77c`, which has uncommitted product changes that are not mine. The GitNexus 1.6.12 index was built at the same commit with runner identity `current`. Its only drift is three added docs/notes files, so the code graph is current. I made no product edits.

Abbreviations: **HA-tag** = `https://github.com/home-assistant/core/blob/2026.11.2/homeassistant`. **Plugin** = `custom_components/ai_plugin` in this repo.

---

## Q1. How does HA 2026.11.2 itself discover, authorize and execute LLM tools?

### Takeaway
HA has a single pipeline. A request builds a fresh `APIInstance` from `llm.async_get_api(hass, api_ids, LLMContext)`, which enforces `requires_admin`. Each integration's `llm.py` platform supplies the tools for that request, scoped to exposed entities and the device. Tools run through `APIInstance.async_call_tool`, or through `ChatLog.async_add_assistant_content` in a conversation agent, under the caller's `Context`, so the service layer applies the user's entity permissions. HA's own MCP server is a thin layer over this pipeline. It rebuilds the API instance on every MCP request.

### Cited Findings
- `async_get_api` accepts one API id or a list, builds a `MergedAPI` for a list, and always returns through `async_get_authorized_api_instance`. That function raises `Unauthorized` when `api.requires_admin` is set and the context has no user, an unknown user, or a non-admin user. — [HA-tag helpers/llm.py L98-137](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/helpers/llm.py#L98-L137)
- `MergedAPI` gets `requires_admin=any(...)` from its member APIs. Tool names are namespaced (`<api>__<tool>`) only when two APIs supply different tools with the same name. — [HA-tag helpers/llm.py L486-556](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/helpers/llm.py#L486-L556)
- The `llm` integration registers two built-in APIs. `AssistAPI` (`assist`, "Device control") is described as "bounded by entity exposure". `HomeAssistantAPI` (`homeassistant`) has `requires_admin=True`. Both collect their tools per request from `llm.py` platforms through `async_get_tools(hass, llm_context, api_id)`, sorted by domain. — [HA-tag components/llm/__init__.py L66-196](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/llm/__init__.py#L66-L196)
- Tool sources on the Assist API:
  - The intent platform offers `intent__HassTurnOn`, `intent__HassTurnOff` and the other generic intents only when a matching domain is exposed. It offers timer intents only when `llm_context.device_id` supports timers. — [HA-tag components/intent/llm.py L84-110](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/intent/llm.py#L84-L110)
  - The homeassistant platform adds `homeassistant__GetLiveContext` and an exposed-entity prompt for `assist`. For `homeassistant` it adds `render_template`, `search_actions` and `call_action`. — [HA-tag components/homeassistant/llm.py L636-662](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/homeassistant/llm.py#L636-L662)
- `ToolAnnotations` defaults to the least safe case: `read_only=False, destructive=True, idempotent=False, open_world=True`. — [HA-tag helpers/llm.py L192-202](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/helpers/llm.py#L192-L202)
- `APIInstance.async_call_tool`:
  - It appends a `TOOL_CALL` conversation-trace event.
  - It looks the tool up by name in *this instance's* tool list and raises `HomeAssistantError('Tool "x" not found')` if the name is missing.
  - It wraps a plain dict result in `ToolResult` and reports that as deprecated, `breaks_in_ha_version="2027.11.0"`.
  - Source: [HA-tag helpers/llm.py L255-287](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/helpers/llm.py#L255-L287)
- `IntentTool.async_call` passes `context=llm_context.context`, `device_id` and `assistant` to `intent.async_handle`. It also fills `preferred_area_id`/`preferred_floor_id` from the device, which is how a satellite's own room gets preferred. — [HA-tag helpers/llm.py L364-434](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/helpers/llm.py#L364-L434)
- Entity service calls with a `context.user_id` raise `UnknownUser` if the user does not exist. For non-admin users they check `user.permissions.check_entity(..., POLICY_CONTROL)`. A context with no user skips the permission checks. — [HA-tag helpers/service.py L700-715](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/helpers/service.py#L700-L715)
- `homeassistant__call_action` (admin API) calls services with `context=llm_context.context`. — [HA-tag components/homeassistant/llm.py L554-634](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/homeassistant/llm.py#L554-L634)
- How a conversation agent uses the pipeline:
  - `ChatLog.async_provide_llm_data(llm_context, user_llm_hass_api, ...)` gets the API, builds the system prompt (API prompt, date/time when no `GetDateTime` tool exists, extra system prompt) and stores `chat_log.llm_api`.
  - It keeps tools and prompt static between turns when the key `(agent_id, user_id, device_id, api_ids)` has not changed, so providers can cache them. It still swaps in the new turn's `llm_context`.
  - A failure to get the API raises `ConverseError`.
  - Source: [HA-tag components/conversation/chat_log.py L768-890](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/conversation/chat_log.py#L768-L890)
- `ChatLog.async_add_assistant_content` runs non-external tool calls as concurrent tasks through `self.llm_api.async_call_tool`. It turns `HomeAssistantError`/`probatio.Invalid` into `ToolResult(error=True, data={"error", "error_text"})` and appends `ToolResultContent`, notifying subscribers. Calls marked `external=True` are recorded but not run. — [HA-tag components/conversation/chat_log.py L491-566](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/conversation/chat_log.py#L491-L566)
- `ConversationInput.as_llm_context(domain)` carries `context`, `language`, `device_id` and `agent_id`. — [HA-tag components/conversation/models.py L63-72](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/conversation/models.py#L63-L72)
- HA's MCP server:
  - It builds `LLMContext(platform="mcp_server", context=<HTTP user context>, language="*", assistant="conversation", device_id=None)`. — [HA-tag components/mcp_server/http.py L173-189](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/mcp_server/http.py#L173-L189)
  - It calls `async_get_api_instance` again for **every** list or call request. It reads an optional device id from MCP `_meta` key `io.home-assistant/device_id`. In read-only mode it filters tools to `annotations.read_only` ("Removing the tools also blocks calls to them"). — [HA-tag components/mcp_server/server.py L31, L69-108](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/mcp_server/server.py#L69-L108)
  - It returns tool errors as `is_error=True` with text `Error calling tool: ...`. — [HA-tag components/mcp_server/server.py L212-240](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/mcp_server/server.py#L212-L240)
- MCP server settings and endpoints:
  - Settings live in `entry.data`. `all_llm_apis=True` means every registered API. `require_admin` is checked at the HTTP layer only. — [HA-tag components/mcp_server/http.py L112-125](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/mcp_server/http.py#L112-L125)
  - New entries default to `all_llm_apis=True, llm_hass_api=[], require_admin=True, read_only=False`, and the flow is at `MINOR_VERSION = 4`. — [HA-tag components/mcp_server/config_flow.py L95-122](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/mcp_server/config_flow.py#L95-L122)
  - Older entries are migrated to `require_admin=False` and `all_llm_apis=False`. — [HA-tag components/mcp_server/__init__.py L26-46](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/mcp_server/__init__.py#L26-L46)
  - Per-API URLs `/api/mcp/<api_id>` require an admin except for `assist`, and are never read-only. — [HA-tag components/mcp_server/http.py L396-415](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/mcp_server/http.py#L396-L415)
- The current docs confirm the model and the 2027 deadlines:
  - Assist "cannot do anything administrative". The Home Assistant API is "not limited to exposed entities, and only administrators can use it".
  - Tools contributed through `llm.py` must be prefixed `<domain>__` or they "stop working in Home Assistant 2027.3".
  - `integration` is required, enforced in 2027.10.
  - Plain-dict results stop working in 2027.11.
  - Agents should use `chat_log.async_provide_llm_data` and store `CONF_LLM_HASS_API` as a list.
  - Source: [Contributors: LLM API](https://contributors.home-assistant.io/core/internals/llm-api/); constants at [HA-tag components/llm/__init__.py L33](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/llm/__init__.py#L33) and [HA-tag helpers/llm.py L46](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/helpers/llm.py#L46)
- User docs say the MCP server options "only apply to the main URL (`/api/mcp`)". — [MCP Server docs](https://www.home-assistant.io/integrations/mcp_server/#configuration-options)

### Inferences
- In 2026.11.2 the admin check is enforced inside `async_get_api` itself. The open question in the modernization plan, whether `requires_admin` is enforced in-process (`docs/plans/2026-11-21-gitnexus-plan-home-assistant-modernization.md:406`), is answered **yes for `async_get_api`**. `async_call_tool` does not check it again. Authorization is decided when the `APIInstance` is created, which is why HA's MCP server and the ChatLog recreate or rekey the instance whenever the user or device changes.
- Because tools come from the instance, building the instance with the caller's context *at call time* gives the same "authorize at execution" property HA's own MCP server relies on.

### Gaps
- I did not run any of this against a live 2026.11.2 instance. The findings come from reading the source.
- I did not audit every `llm.py` platform in HA (todo, calendar, script, fan, KNX and others) for correct annotations or exposure filtering. I only checked that the intent, homeassistant, todo, script and calendar `llm.py` files exist at the tag.

---

## Q2. How does AI-plugin execute and authorize tools today, and where does it differ from HA's boundaries?

### Takeaway
AI-plugin has a **three-way tool router**. Its HA tool path (`HassToolSource`) is already a close in-process copy of HA's MCP server: a fresh `async_get_api` on every call, read-only filtering, and the device and user passed along. Four security-relevant gaps sit outside it:
- the plugin's own `ha_local` actuators call services with **no user context**;
- the model can turn off their exposure filter;
- voice ID replaces the HA `user_id` before tool calls;
- the plugin reads the MCP Server entry's settings in an outdated way.

### Cited Findings (plugin source, this repo)
- **HassToolSource.**
  - `_api()` reads the first `mcp_server` entry's `llm_hass_api` (default `assist`) and `read_only`, then calls `llm.async_get_api`.
  - On any exception for a non-Assist selection it **falls back to Assist**.
  - When read-only it filters `api.tools` by `annotations.read_only`.
  - Discovery runs with `llm_context()`, which has no user and no device. `call_tool` rebuilds the API with `Context(user_id=user_id)` and `device_id`, wraps the call in a 15 s timeout, and unpacks `ToolResult`/legacy dicts.
  - Source: [ha_llm.py L104-223](../../custom_components/ai_plugin/tools/ha_llm.py)
- `mcp_server_settings` ignores `all_llm_apis` and `require_admin`. It merges `{**entry.data, **entry.options}`, and HA 2026.11 keeps these in `data`. — [ha_llm.py L104-119](../../custom_components/ai_plugin/tools/ha_llm.py) compared with [HA-tag mcp_server/http.py L112-125](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/mcp_server/http.py#L112-L125)
- `llm_context` drops fields the running HA version does not have. It sets `platform="ai_plugin"`, `assistant="conversation"`, `language="*"` (to copy MCP wording) and `user_prompt=None`, which is not a field in 2026.11.2 and so gets dropped. It **does not set `agent_id`**. — [ha_llm.py L82-101](../../custom_components/ai_plugin/tools/ha_llm.py); [HA-tag helpers/llm.py L150-170](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/helpers/llm.py#L150-L170)
- `MCPToolRegistry`:
  - It puts `HassToolSource` in place of a configured MCP server that points at this HA's own `/api/mcp`, matched on hostname. If the built-in source fails at setup, it falls back to that configured server.
  - It strips the `domain__` namespace for model-facing names unless the stripped names would collide.
  - It routes calls only through `_tool_index`, which is rebuilt once on a miss, and returns `[Unknown tool]` otherwise.
  - It passes `device_id`/`user_id` only to the built-in source.
  - Source: [mcp_client.py L167-197, L539-705](../../custom_components/ai_plugin/tools/mcp_client.py)
- External MCP servers: the plugin runs its own persistent client with SSE, Streamable HTTP and stdio (subprocess with PATH search), a static bearer token, reconnect backoff, a 15 s call timeout and a 120 s connect timeout. — [mcp_client.py L114-525](../../custom_components/ai_plugin/tools/mcp_client.py); manifest `requirements: ["mcp>=1.0.0"]`, `homeassistant: "2025.7.0"` ([manifest.json](../../custom_components/ai_plugin/manifest.json))
- `Orchestrator._dispatch_tool` checks names in this order:
  1. room confinement, then "switched off" tools;
  2. `ha_local`, voice enrollment, ring-phone, scheduler, `tell`, broadcast, `move_music`, memory, web/browse/calendar;
  3. otherwise `self._mcp.call_tool(..., device_id, user_id)`.

  To-do items are split into one call each before going to MCP. — [orchestrator/core.py L1983-2140](../../custom_components/ai_plugin/orchestrator/core.py)
- GitNexus `impact(_dispatch_tool, upstream)` returns **HIGH** risk: 2 direct callers and 4 affected processes (`async_process`, `_async_handle_message`, `_message_answer_turn`, and others). `impact(HassToolSource)` and `impact(MCPToolRegistry)` are LOW, with 4 and 8 impacted nodes. — GitNexus 1.6.12, index at `4f5d77c` (run this session)
- **`ha_local` actuators run with no user context.**
  - `set_area_state` calls `hass.services.async_call(domain, service, target=..., blocking=True)` with no `context=`. — [tools/ha_local/lights.py L463-468](../../custom_components/ai_plugin/tools/ha_local/lights.py)
  - Climate, cover, media and Music Assistant calls follow the same pattern. — [climate.py L150](../../custom_components/ai_plugin/tools/ha_local/climate.py), [media.py L183-L300, L564](../../custom_components/ai_plugin/tools/ha_local/media.py)
  - The timer, shortcut and phone paths pass `context=Context()` explicitly, which also has no user. — [timers.py L259,L276](../../custom_components/ai_plugin/tools/ha_local/timers.py), [shortcuts/actions.py L161](../../custom_components/ai_plugin/shortcuts/actions.py), [shortcuts/sweep.py L186](../../custom_components/ai_plugin/shortcuts/sweep.py)
  - In HA a context with no user skips entity permission checks. — [HA-tag helpers/service.py L707-714](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/helpers/service.py#L707-L714)
- **The model can turn off exposure for `ha_local` actuators.**
  - `HALocalToolRegistry.call_tool` reads `exposed_only` from the model's arguments, `True` by default, for *every* tool. It passes the value to actuators such as `_set_brightness` and `set_area_state`. — [tools/ha_local/core.py L113-115, L186-198](../../custom_components/ai_plugin/tools/ha_local/core.py)
  - The schema offers the parameter on only two read tools, but its own comment says "the handlers still honour it if the model sends it". — [tools/ha_local/schemas.py L15-30](../../custom_components/ai_plugin/tools/ha_local/schemas.py)
  - `_is_exposed` **fails open**: it returns `True` when the exposure API is missing or raises. — [tools/ha_local/core.py L82-89](../../custom_components/ai_plugin/tools/ha_local/core.py); [exposure.py](../../custom_components/ai_plugin/tools/ha_local/exposure.py)
- **Voice ID replaces `user_id`.**
  - After the speaker is recognised, `user_id = speaker.memory_key` is assigned before the tool loop. — [orchestrator/core.py ~L918](../../custom_components/ai_plugin/orchestrator/core.py)
  - `memory_key` returns the person's HA `user_id` if the person has one, otherwise `"person_<slug>"`. — [voice_id/__init__.py L234-239](../../custom_components/ai_plugin/voice_id/__init__.py)
  - This value is the `user_id` that `_dispatch_tool` passes on to `HassToolSource.call_tool` → `Context(user_id=...)`. — [orchestrator/core.py L2127-2140](../../custom_components/ai_plugin/orchestrator/core.py), [ha_llm.py L201](../../custom_components/ai_plugin/tools/ha_llm.py)
- **Plugin-specific behaviour around tool calls:**
  - model-facing pruning of `ha_local` schemas;
  - read-only schema subsets for grounding retries;
  - recovery of tool calls the model wrote as text (`name(args)`), accepted only if the name is in `valid_names`;
  - `name_without_room`;
  - splitting list items into separate calls.
  - Source: [orchestrator/toolcalls.py](../../custom_components/ai_plugin/orchestrator/toolcalls.py)
- The conversation entity receives HA's `chat_log` but uses only `async_add_delta_content_stream` for streaming replies and `delta_listener`. It does not call `async_provide_llm_data`, and no `CONF_LLM_HASS_API` option exists (grep of the plugin finds only the string read from the MCP Server entry). — [conversation.py L858-1020](../../custom_components/ai_plugin/conversation.py); `grep CONF_LLM_HASS_API` (this session)

### Inferences
- **Effect of the voice-ID swap on HA tools (high confidence, from source; not run).**
  - A recognised person with an HA login: HA tool calls run as *that person's* HA user, chosen by voice biometrics rather than the authenticated satellite or app session. If that person is an admin and the user picked an admin API in the MCP Server entry, the per-call `async_get_api` would succeed for an admin-only API. Discovery used a user-less context, so it would have fallen back to Assist and the model would not see admin tool names. The registry returns `[Unknown tool]` for names it does not have, which limits the exposure today. Even so, voice is weaker identity evidence than an HA session, and it should not select the HA permission identity.
  - A recognised person **without** an HA login: `Context(user_id="person_x")` reaches intent handlers. Entity service calls then raise `UnknownUser` ([service.py L709-710](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/helpers/service.py#L709-L710)), so device control would likely fail for those speakers. This is a probable functional bug that should be confirmed with a test.
- **`ha_local` sits outside HA's permission model.** HA's intent tools run as the caller and respect exposure. `set_area_state`, `set_brightness`, climate, cover and media actions run as system with no user, and a model can ask them to ignore exposure. That is a wider authority than the Assist API ("bounded by entity exposure"). Fixing the context, by passing the turn's real `Context`, and fixing exposure, by enforcing it and failing closed for actuators, are each smaller and safer than the policy redesign in the modernization plan.
- **The settings drift means users don't get what they selected.** A new 2026.11 MCP Server entry has `all_llm_apis=True, llm_hass_api=[]`, and the plugin turns that into Assist only. This happens to be the safe result, but it means the plugin does not "keep the tools they chose", contrary to its own docstring. An entry with an explicit admin API silently falls back to Assist at discovery, and can succeed at call time for an admin user, so discovery and execution are inconsistent. The settings are documented as applying only to the HTTP main URL, so the plugin should stop borrowing them (Q3).
- Strengths worth keeping: per-call `async_get_api` gives execution-time authorization; the 15 s timeout bounds voice latency; routing by a name index rejects forged or unknown tool names.

### Gaps
- I did not run a test to confirm the `UnknownUser` failure for `person_*` keys or the admin-API-at-call-time path. Both are inferred from source.
- I did not check whether the uncommitted changes in `orchestrator/core.py` alter the `user_id` flow. The line numbers come from the working tree.
- Not assessed: whether ring-phone, `tell`, broadcast and scheduler tools enforce any user or person policy beyond `_speaking_person`.

---

## Q3. What could be reused natively or simplified, and what does each option cost?

### Takeaway
The best simplification is to **stop copying the MCP server and use HA's own pipeline for HA tools**. There are three tiers, from least to most invasive:
- **(A)** Fix identity and scope inside the existing `HassToolSource`.
- **(B)** Use `ChatLog.async_provide_llm_data` with a plugin-owned `CONF_LLM_HASS_API` option, and `chat_log.llm_api.async_call_tool` for HA tools.
- **(C)** Publish the plugin's own tools as an HA LLM API or `llm.py` platform.

Each tier trades away some plugin-specific behaviour, such as name stripping, prompt-cache stability and grounding retries, so the move should be gradual. It should not be a rewrite.

### Cited Findings
- HA intends conversation agents to "use an API … with `chat_log.async_provide_llm_data`", and to let the user pick APIs in the agent's own options flow, stored under `CONF_LLM_HASS_API` as a list. — [Contributors: LLM API](https://contributors.home-assistant.io/core/internals/llm-api/)
- `async_provide_llm_data` keeps tools and prompt static while `(agent_id, user_id, device_id, api_ids)` is unchanged, and swaps in the current turn's context "so LLM providers can cache them. Tool calls use the context of this turn." — [HA-tag chat_log.py L783-801](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/conversation/chat_log.py#L783-L801)
- HA's MCP *server* rebuilds the API on every request and passes the device through `_meta`. Its options apply only to `/api/mcp`. — [HA-tag mcp_server/server.py L101-108](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/mcp_server/server.py#L101-L108); [MCP Server docs](https://www.home-assistant.io/integrations/mcp_server/#configuration-options)
- Integrations can add tools without owning an API through an `llm.py` `async_get_tools` callback. Names must be `<domain>__` prefixed (2027.3), and `integration` is required (2027.10). Integrations can also register a whole API with `llm.async_register_api` and unregister it on unload. — [Contributors: LLM API](https://contributors.home-assistant.io/core/internals/llm-api/); [HA-tag components/llm/__init__.py L84-137](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/llm/__init__.py#L84-L137)
- **HA's MCP client integration** (`mcp`):
  - Each config entry registers one LLM API, so every remote server becomes a selectable API. — [HA-tag components/mcp/__init__.py](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/mcp/__init__.py)
  - A coordinator refreshes tools every 30 min with a 30 s timeout. Each call opens a short-lived session. OAuth with reauth is supported. Remote MCP annotations become `llm.ToolAnnotations`, and missing hints stay conservative. — [HA-tag components/mcp/coordinator.py L42-43, L148-328](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/mcp/coordinator.py#L148-L328)
  - The config flow takes only a `CONF_URL` (no stdio command). — [HA-tag components/mcp/config_flow.py L36](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/mcp/config_flow.py#L36)
  - The integration pins `mcp==2.3.0`. — [HA-tag components/mcp/manifest.json](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/mcp/manifest.json)
- The plugin's model-facing names strip `intent__`/`homeassistant__` so its prompts and checks keep using plain names (`HassTurnOn`), and it keeps tool order stable for the prompt cache. — [mcp_client.py L167-197](../../custom_components/ai_plugin/tools/mcp_client.py); [ha_llm.py module docstring](../../custom_components/ai_plugin/tools/ha_llm.py)

### Inferences: options, gains and tradeoffs
**A. Low-risk fixes inside the current design (do these first).**
1. Pass the **authenticated HA `user_id`** from `user_input.context` to HA tools. Keep the voice-ID `memory_key` for memory, diary and scheduler only. *Gain:* the HA permission identity is the session again, not voice biometrics, and `person_*` keys stop causing likely `UnknownUser` failures. *Tradeoff:* satellite turns often have no user or a system user, so per-person HA permissions would no longer follow the recognised voice. That is HA's own semantics.
2. Give every `ha_local` and shortcut service call the turn's `Context(user_id=<authenticated>)`, so HA applies entity permissions and logbook attribution is correct. *Tradeoff:* non-admin users with restricted entity permissions may see new `Unauthorized` errors that need friendly wording.
3. Make actuators ignore any `exposed_only` argument from the model and always enforce exposure. Fail closed for writes and keep fail-open only for reads, if desired. *Tradeoff:* the model can no longer act on hidden or diagnostic entities. Exposure should be the user-controlled boundary, so this is intended.
4. Stop reading `mcp_server` entry settings. Use an explicit plugin option, or hard-code `assist` until B lands. If the settings are kept for now, read `entry.data`, honour `all_llm_apis`, and **remove the silent Assist fallback**, or log it and surface a repair. *Gain:* one source of truth, consistent discovery and execution, and the plugin no longer depends on a component the user may not have installed.
5. Set `agent_id` (the entity_id) in `llm_context` when the field exists, as HA's own agents do.

**B. Use HA's ChatLog and LLM-API pipeline for HA tools (medium effort; the plugin's tool loop stays).**
- Add a `CONF_LLM_HASS_API` multi-select to the plugin options, defaulting to `[assist]`. Call `chat_log.async_provide_llm_data(user_input.as_llm_context(DOMAIN), options[CONF_LLM_HASS_API], ...)` once per turn and use `chat_log.llm_api.tools` as the HA tool source. Run HA tool calls through `chat_log.llm_api.async_call_tool`, or through `chat_log.async_add_assistant_content`, to get HA trace events and `ToolResultContent` in the chat log.
- *Gains:*
  - Removes `mcp_server_settings`, `llm_context`, `_to_openapi`/`tool_schema` version shims, the `_own_hosts` and own-server replacement logic, and the fallback-to-configured-server path (`mcp_client.py L539-609`; `__init__.py L116-142`).
  - Admin gating, merged-API namespacing, per-device timers and the date/time prompt rule then follow HA automatically.
  - The cache key gives the stable tool list the plugin built by hand.
  - HA's trace and chat-log subscribers see tool calls, which helps the history and debug panel work.
- *Tradeoffs and limits:*
  - ChatLog's tool runner runs every non-external call it is given, concurrently. The plugin's per-call interception (room confinement, to-do splitting, cover-class widening, read-only retries, the "switched off" refusal) needs either to stay in the plugin loop, calling `llm_api.async_call_tool` directly instead of `async_add_assistant_content`, or to be marked `external=True` and recorded with `async_add_assistant_content_without_tools`.
  - Model-facing names would be `intent__HassTurnOn`, and that is the documented direction. Keeping the plain-name mapping means keeping `_model_names`. Dropping it means updating prompts, `grounding.py` name sets and tests.
  - HA's prompt text (exposed-entity YAML, device-control guidance) would join the plugin's own prompt and may duplicate or conflict with it. Either use only `llm_api.tools` and ignore `api_prompt`, or budget for it.
  - `async_provide_llm_data` sets `content[0]` to a system prompt. That only matters if the plugin also adopts the chat log as model history, which the plugin's history work covers separately.

**C. Publish the plugin's own tools to HA (optional, higher effort).**
- Wrap `ha_local`, memory, scheduler and web tools as `llm.Tool` subclasses with `integration="ai_plugin"`, `ai_plugin__` names and honest `ToolAnnotations`. Register them as an `ai_plugin` API with `llm.async_register_api`, tied to the entry and unregistered on unload, or as an `llm.py` platform contributing to `assist`.
- *Gains:* one tool dispatcher. Other agents and external MCP clients (through `/api/mcp/<api_id>`) could reuse them, and `read_only` filtering and annotations work natively.
- *Tradeoffs:*
  - Contributing to `assist` would give these tools to *every* Assist-based agent and MCP client. Many of them (voice-room heuristics, `set_area_state` sweeps, memory) depend on plugin state and are not general-purpose. A separate `ai_plugin` API is safer than contributing to `assist`.
  - The tools would also need to accept HA's `LLMContext` and carry user and device in it instead of in orchestrator closures.
  - This tier is not needed to fix the security issues.

**D. External MCP servers: keep the plugin's client, possibly with native `mcp` as an alternative.**
- HA's native `mcp` client turns each remote server into an LLM API with OAuth, reauth and conservative annotations. If the plugin adopted B, users could add MCP servers natively and select them in `CONF_LLM_HASS_API`.
- *Tradeoffs:*
  - The native client is URL-only (no stdio). The plugin supports stdio subprocesses and alias deduplication.
  - The native client opens a session per call. The plugin keeps a persistent session, so the native client is probably slower per voice turn; this was not measured.
  - The native client refreshes tools only every 30 min.
  - The plugin's `mcp>=1.0.0` floor sits alongside HA's `mcp==2.3.0` pin. HA's pin wins at install time, so the plugin's floor is loose but compatible. Its `isError`/`is_error` and transport shims already account for mcp 2.
- Recommendation: keep the plugin client. Let both coexist, with native APIs selectable under B, and don't migrate stdio users.

### Gaps
- No latency measurement compared HA's per-call MCP sessions with the plugin's persistent ones, or `async_provide_llm_data` with the current path.
- I have not checked whether `async_add_assistant_content` concurrency would break the plugin's ordered to-do splitting or its "actuator replies are not spoken" logic. That is inferred from source only.
- Not verified: whether `ConversationEntity` subclasses on 2025.7 (the plugin's manifest minimum) have `async_provide_llm_data`. The deprecation call shows `async_update_llm_data` was due to break in 2026.1, so the older API name exists on older versions. A version matrix test is needed.

---

## Q4. Migration, compatibility deadlines and boundaries

### Takeaway
None of the 2027 deadlines (tool prefix in 2027.3, `integration` in 2027.10, `ToolResult` in 2027.11) applies to AI-plugin **today**, because it provides no `llm.Tool` to HA. They apply only if option C is adopted. The real migration risks are: users who rely on the inherited MCP Server settings; users whose HA tools currently run under a voice-recognised admin identity; and model prompts and checks that depend on bare tool names.

### Cited Findings
- Deadlines: unprefixed `llm.py` tools break in **2027.3**; tools without `integration` in **2027.10**; plain-dict tool results in **2027.11.0**. — [HA-tag components/llm/__init__.py L33,L110-137](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/llm/__init__.py#L110-L137); [HA-tag helpers/llm.py L46, L273-287](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/helpers/llm.py#L273-L287); [Contributors: LLM API](https://contributors.home-assistant.io/core/internals/llm-api/)
- `async_update_llm_data` was marked to break in 2026.1. `async_provide_llm_data` is the current name. — [HA-tag chat_log.py L749-766](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/conversation/chat_log.py#L749-L766)
- HA itself migrated MCP Server entries to keep old behaviour (`require_admin=False`, `all_llm_apis=False`) instead of silently changing access. — [HA-tag mcp_server/__init__.py L26-46](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/mcp_server/__init__.py#L26-L46); [MCP Server docs](https://www.home-assistant.io/integrations/mcp_server/#configuration-options)
- The plugin already handles HA's 2026 tool namespacing on the consuming side by stripping `domain__`, and the probatio and voluptuous_openapi schema conversion. — [mcp_client.py L167-177](../../custom_components/ai_plugin/tools/mcp_client.py); [ha_llm.py L52-67](../../custom_components/ai_plugin/tools/ha_llm.py)
- The modernization plan already requires: no silent privilege-broadening fallback, rechecking authorization before execution, and a user-reviewed migration. — [docs/plans/2026-11-21-gitnexus-plan-home-assistant-modernization.md L27, L405-407](../../docs/plans/2026-11-21-gitnexus-plan-home-assistant-modernization.md)

### Inferences
- **Suggested migration, following HA's own pattern:**
  1. Add a versioned options migration that writes an explicit `CONF_LLM_HASS_API`. Seed it from the current *effective* behaviour: Assist, or the MCP Server entry's explicit `llm_hass_api` if one is set. Record whether it was inherited, and carry over `read_only` as a plugin option.
  2. Never auto-select `homeassistant` (admin). If the inherited value includes it, keep it but raise a repair or notice explaining that it needs an authenticated admin session.
  3. Change the identity source (authenticated user, not voice) and `ha_local` context or exposure enforcement in the same release, with a changelog entry. Some restricted users may lose actions they had through system-context calls.
  4. Keep the bare-name mapping for one release after switching to `chat_log.llm_api` so prompts and grounding sets keep working, then retire it.
- **Boundaries to keep explicit in docs and tests:**
  - Assist = exposed entities, any user. Home Assistant API = admin only.
  - The plugin's local tools must not exceed Assist's scope.
  - External MCP tools get no HA user or device context, which is already documented in `MCPToolRegistry.call_tool`. They should be treated as `open_world`.
  - Voice ID is a personalisation signal, not an authorization identity.
- The GitNexus HIGH risk on `_dispatch_tool` means options A2, A3 and B need per-process regression tests (`async_process`, `_async_handle_message`, `_message_answer_turn`) before landing, as the project's AGENTS.md rules require.

### Gaps
- Not determined: how many real installs have an MCP Server entry with a non-default `llm_hass_api`, so the size of the migrating group is unknown.
- Not checked: whether HA's `mcp_server` per-request `_meta` device id could let the plugin's fallback-to-configured-server path pass a device. That path should probably be removed, not extended.
- The `home-assistant.io/integrations/mcp/` page mentions stdio and `mcp-proxy`. I only confirmed the link text, not the guidance around it.
