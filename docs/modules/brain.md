# Module: brain (what the voices share for thinking)

`littlebot/brain/` is no longer a voice of its own. The old push-to-talk conversation engine (its scripted
mock, the raw Anthropic / OpenAI providers and the usage budget) was removed on 2026-11-29: the **AI voice**
(`littlebot/assistant`, [../ASSISTANT.md](../ASSISTANT.md)) is LittleBot's voice, with GPT-Live
(`littlebot/chatgpt/live.py`) as its fallback. What both of them use stays here.

Safety rationale and parent instructions: [../AI_SAFETY.md](../AI_SAFETY.md).

```
littlebot/brain/
  text_model.py        the text model: Claude (claude.model, then claude.fallback_models) with ChatGPT behind it;
                       cloud_block(ctx): offline / cloud off stops every model
  prompts.py           the pieces of the prompts: the child's age (age_description, _AGE_GUIDANCE), the emergency
                       hints (EMERGENCY_HINTS), profile sanitising (clean_child_name, clean_profile_items), and
                       GPT-Live's look-up prompt (build_system_prompt)
  identity.py          who LittleBot is and who made it (ai.creator, ai.creator_relation)
  remembered.py        what the family asked LittleBot to remember (the profile's "remembered" list)
  face_actions.py      hidden [face: NAME] tags and the faces they play
  providers/
    base.py            ProviderReply, BaseProvider, typed errors
    claude.py          ClaudeProvider (the Anthropic SDK: streaming, prompt caching, tools, web search)
    timing.py          the one "text model:" log line per call
littlebot/chatgpt/responses.py  ChatGPTProvider: the parent's ChatGPT plan (../CHATGPT.md)
littlebot/safety/content.py     validate_reply, sanitize_user_text, classify_child_input
```

## What moved where

| The old voice had | Now |
|---|---|
| worrying words alert the parents (`brain.status` attention, the category only) and the model is told | `littlebot/assistant/care.py` (`concern`, `emergency_note`), used by `assistant/agent.py` |
| the gentle "let's get a grown-up" line when the answer can't be used | `care.grown_up_line`, said by the AI voice's brain when the model fails or says nothing |
| a reply that urges a grown-up about a hazard alerts the parents | `agent._checked` (the `validate_reply` concern) |
| personal details scrubbed before the cloud | `care.scrub` / `care.scrub_history` |
| the child's age in the prompt; `ai.min_age_months_for_cloud` | `care.child_note` (the AI voice's prompt), `care.age_block` |
| request limits and a daily budget | `care.DailyCap`: `assistant.max_requests_per_day` (a request count; Claude Haiku costs a fraction of a cent a request) |
| "I didn't hear that" | `care.DIDNT_HEAR` (the voice session decides when to say it: see ASSISTANT.md) |
| push-to-talk (SPACE on the face, the AI and Simulator pages) | SPACE starts the AI voice (`assistant.voice_front`), like "Hey LittleBot"; typed chat on the Assistant page |

## Configuration (`ai:` in config/default.yaml)

| Key | Default | Meaning |
|---|---|---|
| `max_words` | 60 | the longest answer to a child (the AI voice's prompt); settings key `ai.max_words` |
| `min_age_months_for_cloud` | 0 | the cloud brain and the cloud speech voice stay off until the child is this old (0: any age) |
| `creator` / `creator_relation` | Ali / the little one's dad | who made LittleBot, told to the AI |
| `share_child_name` | true | the child's nickname may go to the AI (settings key `ai.share_child_name`) |
| `relaxed_rules` | `[]` | safety-rule groups switched off (the parent's choice) |

Settings key `ai.enabled` still gates the cloud speech voice for activities' fixed lines
(`audio/service.py`); its switch is on the Assistant page ("Cloud voice for activities").

The old voice's keys (`ai.provider`, `anthropic_model`, `openai_model`, `timeout_seconds`, `max_output_tokens`,
`max_requests_per_hour`, `max_requests_per_day`, `daily_budget_usd`, `store_transcripts`, `anthropic_effort`,
`anthropic_thinking`, `thinking_headroom_tokens`, the base URLs, `price_per_mtok`, `context_turns`,
`context_ttl_seconds`, `max_input_chars`, `listen_timeout_seconds`, `say_didnt_hear`,
`reply_to_utterance_events`, `share_interests`) are ignored when a `config/local.yaml` still sets them
(`core/config.py` `RETIRED_AI_KEYS`), with one log note naming them. Settings stored for the old ones
(`ai.provider`, `ai.max_requests_*`, `ai.daily_budget_usd`, `ai.share_interests`) are ignored as the settings load.

## Extending

* **New block rule / concern rule**: `safety/content.py` (`BLOCK_RULES` / `CONCERN_RULES`), plus a case in
  `tests/brain/test_brain_content_safety.py` (blocked *and* a must-still-pass control). A new concern category
  also needs a gentle line in `_CONCERN_REPLIES` and a hint in `prompts.EMERGENCY_HINTS`.
* **Another model for the voices**: `text_model.py` (and `providers/claude.py` for Claude's options).

## Tests

`.venv/bin/python -m pytest -q tests/brain` (the shared pieces) and `tests/assistant/test_care.py` (the checks the
AI voice took over).
