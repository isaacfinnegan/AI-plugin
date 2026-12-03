# AI Plugin changes made in this session

This is a historical snapshot of work performed in the IsaacStudio session, not a statement of the current HA configuration. Later changes by other sessions are excluded.

## 1. Prompt-cache metrics

Installed the opt-in AI Plugin cache-metrics patch (`136e602`, based on deployed filler snapshot `fb88318`). It records validated numeric prompt, cached, and completion token counts for decoded OpenAI-compatible responses. It does not log prompts or replies, and does not send additional requests. The option `cache_metrics` was enabled via the Home Assistant UI. Visibility requires setting `custom_components.ai_plugin.providers.openai_compat` to INFO; the runtime logger setting resets on HA restart.

Real AI Plugin requests showed 16,384–18,432 cached tokens out of roughly 18–19k prompt tokens, with subsecond follow-up TTFT in some samples. These observations are not a controlled warmed-versus-unwarmed comparison. Upstream PR #4 proposed the metrics separately.

## 2. GMLX-compatible prompt warmup

Installed production-base port `e66f436`. It extends the existing voice prompt warmup to opt-in OpenAI-compatible servers and adds an independent periodic refresh interval usable with Ollama or an enabled OpenAI-compatible server. Both settings were enabled: `openai_warmup=true` and `voice_prompt_refresh_seconds=300`.

The warmup sends the voice system prompt and tool schemas with a one-token output cap and does not dispatch returned tool calls. It is an ordinary server request: it can load the model, maintain effective residency, and compete with foreground requests. The request carries no real utterance or conversation history; schemas can contain contextual information and are handled by the server's normal cache policies.

Live GMLX metrics showed one-token requests recurring at about five-minute intervals, and cache checkpoints were reused. The benefit to subsequent real voice requests was not isolated in a controlled comparison.

## 3. English spoken temperature formatting and toggle

Installed `a31f592`, `b3a385b`, and `0f45588` to omit Fahrenheit/Celsius designators in English voice output while leaving typed and non-English output unchanged. It handles streamed responses and deterministic sensor shortcuts. The user verified the original change on an Echo Dot. Follow-up commit `5286a41` added the Advanced setting `voice_omit_temp_unit`, default on, preserving the verified behavior; off retains the designator. A post-toggle live test of both settings was not recorded in this session.

A different, narrower shortcut-only proposal was prepared as upstream PR #5. The maintainer closed it without merging, saying a broader satellite speech fix would be included in the next release. At the next upgrade, verify the released code contains that fix, then remove/reconcile the local temperature formatting and toggle rather than stacking both. Preserve the separately needed warmer, cache metrics, and filler; test Echo Dot, typed, streamed, and mixed-scale/conversion behavior.

## 4. Related filler and upstream work

The existing experimental voice wait filler and its then-current `Okay, one moment.` wording were preserved during this session's deployments. The upstream-based local candidate with filler fallback fixes was tested but not deployed to HA as part of this session. Upstream PR #4 covers metrics; PR #5, the shortcut-only temperature option, was closed without merging. A periodic warmer and the filler were prepared separately, not merged upstream in this session.

## Deployments and rollback assets

HA Core 2026.11.3 passed `ha core check` and restarted after targeted deployments. Backups are on the HA host. Those containing `core.config_entries` contain credentials and must be preserved only in encrypted backups.

- Metrics: `/homeassistant/ai_plugin-metrics-136e602-backup-20261130T182700-1000/`.
- Warmup: `/homeassistant/ai_plugin-warmup-e66f436-backup-20261201T0455-1000/`.
- Temperature formatting, three source files: `/homeassistant/ai_plugin-temp-fix-0f45588-backup-20261201T0720-1000/`.
- Temperature toggle, including protected configuration: `/homeassistant/ai_plugin-voice-temp-unit-5286a41-backup-20261201T0830-1000/`.

Restore only the intended files, preserve later unrelated work, run `ha core check`, and obtain required approval before restarting HA. The upstream-based AI Plugin 1.4.1 candidate was not deployed during this session.

Sources: this session's deployment and test records; `/Users/isaac/Projects/finneganhome/docs/ai-plugin-metrics.md`; `/Users/isaac/Projects/isaacstudio/CONTEXT.md`; [upstream PR #5 response](https://github.com/bigbabol1/AI-plugin/pull/5#issuecomment-7339157326).
