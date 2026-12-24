# The assistant's ears and voice (speech services)

> **Since 2026-12-11 the services are these.** Everything below about Deepgram Flux, Cartesia Ink and OpenAI's
> speech describes services LittleBot no longer uses: a config file or dashboard choice that still names one has
> it dropped when LittleBot starts.
>
> | | First | Behind it | Last resort (on the robot) |
> |---|---|---|---|
> | Listening (`assistant.stt`) | `assemblyai`: AssemblyAI 3.7 Realtime-Agent, with Voice Focus | `elevenlabs`: Scribe v3 Live | `vosk` |
> | Speaking (`assistant.tts`) | `cartesia`: Sonic 3.6 | `elevenlabs` (Eleven v4 Turbo), `fish` (Fish Audio S3 Pro), `qwen` (Qwen Audio 3.1 TTS Plus) | the robot's own voice |
>
> * **Voice Focus** (`assistant.assemblyai_voice_focus`: `near-field`, `far-field` or `""` for off;
>   `assemblyai_voice_focus_threshold` 0 to 1): AssemblyAI turns down the TV and far-off voices before making words.
>   AssemblyAI describes near-field for a microphone close to the mouth and far-field for one across a room. LittleBot
>   uses `far-field`. If the TV still gets through, try `near-field` or raise the threshold.
> * **Scribe** runs with its background filter and its own end-of-turn judgement on (both off by default there),
>   and gets the same names to listen for. `assistant.stt_shadow: [elevenlabs]` (the default) has it listen next
>   to AssemblyAI so the log shows what each heard; that only happens with `assistant.log_words: true` ("Log the
>   words" on the Assistant page).
> * **Eleven v4 Turbo** is documented by ElevenLabs for its "Text to Dialogue" websocket. LittleBot asks for it
>   with a plain streamed request; if ElevenLabs refuses, the log says so once and Flash v2.5
>   (`assistant.elevenlabs_fallback_model`) speaks instead.
> * **Qwen Audio 3.1 TTS Plus** needs `assistant.qwen_workspace_id` (your Model Studio workspace ID) as well as
>   the key: it is part of the service's address. Its voices are `longanhuan_v3.1` (the default),
>   `longanlingxin_v3.1`, `longanfengyue_v3.1` and `xunanchuan_v3.1`; the English-named voices (`Emily_v3.1`,
>   `Luna_v3.1` ...) belong to `qwen_model: qwen-audio-3.1-tts-flash`.
> * **Keys** (dashboard, Keys page): AssemblyAI, Cartesia, ElevenLabs (one key for its voice and Scribe), Fish
>   Audio, Qwen (Alibaba Cloud). A service without a key is skipped.
> * To hear one of the other voices, choose it under "Speaks with" on the Assistant page.
> * Singing still uses OpenAI's voice when its key is set. OpenAI switches that model off on 2027-01-06;
>   `scripts/sing_test.py` has ElevenLabs (its `[sings]` tag, and Eleven Music) sing the same verse to compare.


The new voice pipeline (`littlebot/assistant`, the "cascade") listens with a **speech-to-text** service and
answers with a **text-to-speech** voice. Each side is a list of services tried in order; the first one that is
set up and allowed is used, and if it fails LittleBot quietly moves to the next. Without any new keys it still
works, with the OpenAI key the robot already has, or entirely on the robot (Vosk and espeak) with no network.

> **Status (2026-10-30).** Written and tested overnight with fake services only (no keys on the build
> machine): the requests follow the services' current API documents (links below), but **none of them has
> been tried against the real service or on the robot yet**. The first run with real keys is the test.

## 1. What is used, in order

| Listening (`assistant.stt`) | What it is | Needs |
|---|---|---|
| `deepgram` | **Deepgram Flux**: streams the words while you talk and itself decides when you finished (it hears the difference between a pause and the end of a sentence) | `DEEPGRAM_API_KEY`, the `websockets` package, cloud on |
| `cartesia` | **Cartesia Ink 2**: works the same way as Flux (streams the words, decides when you finished); not in the list by default, see "Comparing two" below | `CARTESIA_API_KEY` (the voice's key), the `websockets` package, cloud on |
| `assemblyai` | **AssemblyAI Universal-3.6 Pro**: also streams and decides when you finished (after a sentence's full stop or question mark and a short pause); gives word confidences like Flux; no "probably done" signal, and its words while you talk come only in pauses; not in the list by default | `ASSEMBLYAI_API_KEY`, the `websockets` package, cloud on |
| `openai` | **OpenAI gpt-4o-mini-transcribe**: the whole turn is sent once LittleBot decides you finished | `OPENAI_API_KEY` (already on the robot for GPT-Live), cloud on |
| `vosk` | **Vosk** on the robot, the small English model the wake word already uses | nothing (offline). Less accurate |

| Speaking (`assistant.tts`) | What it is | Needs |
|---|---|---|
| `cartesia` | **Cartesia Sonic**: the fastest to start talking, natural voice ("Katie") | `CARTESIA_API_KEY`, cloud on |
| `elevenlabs` | **ElevenLabs Flash v2.5**: very natural voice ("Jessica") | `ELEVENLABS_API_KEY`, cloud on |
| `openai` | **OpenAI gpt-4o-mini-tts**, voice "coral", told to sound warm, natural and calm | `OPENAI_API_KEY`, cloud on |
| `local` | the robot's own voice: piper if `audio.tts.provider: piper` and its model is installed, else espeak-ng | nothing (offline). Robotic with espeak. Always there, always last |

"Cloud on" means the parent's **cloud switch** (dashboard, Privacy) is on and the robot is not in offline mode.
When the switch is off, only Vosk and the local voice are used, and nothing is sent anywhere.

What happens when something is missing or goes wrong:

* **No key** (or no `websockets` package, or no Vosk model): that service is skipped. The log says so once,
  for example `assistant tts: cartesia skipped (no_key)`.
* **A voice fails or is slow:** if it hasn't made a sound within `assistant.tts_first_audio_timeout_seconds`
  (2.5 s), the same sentence goes to the next voice, so you never wait long. The slow or failing voice is then
  left alone for a while (20 s; a refused key or a wrong voice id: 10 minutes; "too many requests": 1 minute),
  so the next sentences don't wait for it again. Log: `assistant tts: cartesia failed (timeout); trying the
  next voice`.
* A voice that fails **in the middle** of a sentence is not replaced for that sentence (you would hear the
  start of it twice); the next sentence goes to the next voice.
* **Listening fails** (Deepgram can't connect, the connection drops, the key is refused): that service is left
  alone for a while the same way and the conversation carries on with the next one (OpenAI, then Vosk).

The dashboard and the log can show which service would be used now and which was used last
(`describe()`); they never show a key.

**Comparing listening services.** `assistant.stt_shadow: cartesia` sends every chat's sound to Cartesia
Ink 2 as well as to the one that listens (Deepgram); `assistant.stt_shadow: [cartesia, assemblyai]` sends it
to both. They only listen: what each hears is written to the log next to what Deepgram heard (only with
`assistant.log_words: true`), and changes nothing. After a day,

```bash
cd ~/LittleBot && .venv/bin/python scripts/stt_compare.py
```

lists every turn where they heard different words, so you can see which one mishears less. To switch to
Ink: `assistant.stt: [cartesia, deepgram, openai, vosk]` (AssemblyAI: `[assemblyai, deepgram, openai, vosk]`).
Turn the comparison off with `assistant.stt_shadow: ""`. Each costs for every second of a chat, silence
included: Cartesia 3 credits a second (about 11,000 for an hour of chats), AssemblyAI about $0.45 an hour.

**Which did best?** `scripts/speech_report.py` sums up the same logs per service: turns missed, who had the words
first, failures, and each voice's time to its first sound. `--judge 30` shows you the turns the listening services
heard differently, names hidden, and counts which you say was right. `--voices 5` has every voice in `assistant.tts`
say LittleBot's last 5 answers, times them and saves them in `data/speech_test/` to listen to (a few credits with
each service; the answers' words go to all of them).

**A test by itself.** `scripts/speech_autotest.py` needs nobody to talk and plays nothing: every voice says the same
sentences (timed), then ten known sentences go to every listening service at once, half of them with room noise, and
the words each got wrong are counted. About two minutes and a few credits with each service. A made voice is clearer
than a child across the room, so check its winner with the comparison above.

**From the dashboard.** The Assistant page's "Voices and models" card changes the same things without
editing a file: what the wake word starts (`pipeline`), what listens first (`stt`: the others stay behind it
as backups), what also listens to compare (`stt_shadow`, with `log_words`), the brain (`claude.model`) and the
hard-question model (`deep_model`), what speaks first (`tts`) and the Cartesia voice. Voices are searched in
Cartesia's library from the robot (its key never leaves it) and "Hear it" has LittleBot say a line in a voice
before you choose it (a few credits). A change is used at once, or when the conversation going on ends. It is
kept on the robot (its database, `core/settings.py` `CONFIG_OVERRIDES`) and used instead of
`config/local.yaml`'s value, even when the file changes later, until "Back to the config file"; the start-up
log names any it uses ("settings: the dashboard's choices are used instead of the config file's: ...").

## 2. Putting the keys on the robot

The keys are read **on the robot only**, exactly like the Anthropic key. They never go to the dashboard's
pages, the browser or the logs (the dashboard only says whether a key is set). Use **one** of these per key:

* **`.env`** in `~/LittleBot` (the file LittleBot already reads):

  ```bash
  DEEPGRAM_API_KEY=...
  CARTESIA_API_KEY=sk_car_...
  ASSEMBLYAI_API_KEY=...
  ELEVENLABS_API_KEY=...
  ```

* **or a key file** in `~/LittleBot/data/` holding just the key, readable only by you:

  ```bash
  nano ~/LittleBot/data/deepgram_api_key        # paste the key, save
  chmod 600 ~/LittleBot/data/deepgram_api_key
  ```

  The file names are `deepgram_api_key`, `cartesia_api_key`, `assemblyai_api_key` and `elevenlabs_api_key`
  (`scripts/set_key.py <name>` writes one at a hidden prompt). A key file other users
  can read is **ignored** (the log says to run `chmod 600`, never what is in it).

The variable in `.env` (or the environment) wins over the file. In offline mode no key is loaded at all.

Where to get them: Deepgram at console.deepgram.com (new accounts get $200 of free use), Cartesia at
play.cartesia.ai/keys, AssemblyAI at assemblyai.com/dashboard/api-keys, ElevenLabs at elevenlabs.io
(Profile, API keys).

Deepgram also needs the `websockets` package (it isn't one of LittleBot's standard packages yet):

```bash
cd ~/LittleBot && .venv/bin/pip install websockets
```

Without it Deepgram is skipped (`assistant stt: deepgram skipped (not_installed)`).

## 3. How fast, and what it costs

All figures are the services' own unless marked; none was measured on the robot yet. Prices read on
2026-10-30, pay-as-you-go, in US dollars.

| Service | Latency | Price | Sources |
|---|---|---|---|
| Deepgram Flux (listening) | ends a turn ~260 ms after you stop (p95 1.5 s) | $0.0077 per minute of listening | [pricing](https://deepgram.com/pricing), [Flux launch](https://deepgram.com/learn/introducing-flux-conversational-speech-recognition) |
| OpenAI gpt-4o-mini-transcribe | LittleBot's pause (0.65 s) + roughly 0.3-0.8 s upload and transcription (estimate) | about $0.003 per minute (third-party estimate from OpenAI's token prices) | [API reference](https://developers.openai.com/api/reference/resources/audio/subresources/transcriptions/methods/create) |
| Vosk (on the robot) | LittleBot's pause; the words are ready right after | free | |
| Cartesia Sonic | first sound under 100 ms of model time (vendor); one independent benchmark reported ~190 ms median end to end | 1 credit per character (~750-800 per minute of speech); free plan 20,000 credits a month (~27 min), Pro $5/month for 100,000 (~133 min) | [API reference](https://docs.cartesia.ai/api-reference/tts/bytes), [pricing](https://cartesia.ai/pricing) |
| ElevenLabs Flash v2.5 | first sound ~75 ms of model time (vendor) | about $0.04 per 1,000 characters (roughly a minute of speech); a free tier of 20,000 characters | [API reference](https://elevenlabs.io/docs/api-reference/text-to-speech/stream), [pricing](https://elevenlabs.io/pricing/api) |
| OpenAI gpt-4o-mini-tts | no official figure | about $0.015 per minute (third-party estimate from OpenAI's token prices: $0.60 per million text tokens in, $12 per million audio tokens out) | [API reference](https://developers.openai.com/api/reference/resources/audio/subresources/speech/methods/create) |
| Local (espeak / piper) | espeak ~0.1 s, piper ~0.5-1.5 s per sentence on a Pi 5 (estimate) | free | |

On top of the model's time comes the trip over the internet (usually 50-150 ms each way from home). LittleBot
keeps the connection to each voice open between sentences (and opens it before the first one), so the slow
part of connecting (~0.1-0.4 s on Wi-Fi) is paid once, not per sentence.

**Cartesia over its websocket** (`assistant.cartesia_websocket`, on by default). Measured on the robot on
2026-11-03, the same sentences: over the websocket the first bytes came in 145-160 ms every time and the first
loud sound at about 200 ms; over HTTP 155-305 ms and about 335 ms. So each answer's first word comes about
0.1 s sooner, and later sentences are steadier. One connection is kept open (opened when it wakes; a kept one
that doesn't answer a ping then is opened again), each sentence is its own "context" on it, and a sentence cut
off by a barge-in is cancelled there so Cartesia stops making it. If the websocket fails, or sends nothing within
1 s, the sentence is said over HTTP instead and the websocket rests 5 minutes (the log says
`cartesia's websocket failed (<why>); the HTTP stream for 5 minutes`). To switch it off:
`.venv/bin/python scripts/set_config.py assistant.cartesia_websocket false`, then restart LittleBot.

**Note:** OpenAI says the gpt-4o-mini-tts models shut down on **2027-01-06**. Before then, set
`assistant.openai_tts_model` to its successor (or rely on Cartesia / ElevenLabs).

A rough example: half an hour of conversation a day, of which LittleBot talks about 15 minutes. Deepgram is
paid for every minute the microphone is streamed (the whole conversation): 15 hours a month, about **$7**.
LittleBot's 7.5 hours of talking (~360,000 characters) would be about **$14** with ElevenLabs, about **$7**
with OpenAI, and more than Cartesia's $5 Pro plan includes (its next plan, Startup, is $49 a month for ~1,667
minutes). Less talking (a few questions a day) fits in Cartesia's or ElevenLabs' free or $5 plans.

## 4. Privacy

* Nothing is recorded or stored: the microphone audio of a turn is kept in memory only until it has been
  turned into words, then dropped. Sentences to be spoken are sent and forgotten.
* Every cloud service is used **only while the cloud switch is on** (checked for every sentence and every
  80 ms of audio: switching it off mid-conversation stops sending at once, and LittleBot carries on with
  Vosk and the local voice).
* Deepgram is asked not to use the audio to improve its models (`mip_opt_out=true`; since 2026-03-05 this
  doesn't change the price for pay-as-you-go accounts).
* Audio goes to Deepgram as raw 16 kHz sound in 80 ms pieces; to OpenAI as one short WAV per turn, made in
  memory.
* **Names it listens for.** So it hears "Amara" and not "a mara", Deepgram is given a short list of words to
  listen harder for when a chat starts, updated after every turn: the robot's name, the volume words, who built
  it, the baby's nickname (only if `ai.share_child_name` is on), the people in Family & faces, Spotify's
  most-played artists and playlists (looked up every 6 hours), the smart-home devices, the baby cameras, and
  names from the last few turns ("the Great Wall"). At most 50 of them. Set `assistant.personal_keyterms:
  false` to send only the robot's name and the volume words.

## 5. Settings (config `assistant:` section)

Change them in `config/local.yaml` (or with `scripts/set_config.py`). `pipeline`, `stt`, `stt_shadow`,
`log_words`, `tts`, `cartesia_voice` and `deep_model` (and `claude.model`) can also be chosen on the dashboard
(above), and a choice made there wins over the file until "Back to the config file":

| Setting | Default | What it does |
|---|---|---|
| `stt` | `[assemblyai, elevenlabs, vosk]` | the listening services, in order |
| `tts` | `[cartesia, elevenlabs, openai, local]` | the voices, in order (local is always added last) |
| `deepgram_eot_threshold` | 0.6 | how sure Flux must be that you finished (higher: fewer interruptions, a little slower) |
| `deepgram_eager_eot_threshold` | 0.3 | when the brain (and the voice of its first sentence) starts on "probably done" (null: off) |
| `deepgram_eot_timeout_ms` | 3000 | Flux ends the turn after this much silence, however unsure it is (Ink uses it too) |
| `assemblyai_max_turn_silence_ms` | 750 | AssemblyAI's own: the turn ends after this much silence when the words don't read as finished (about 1 s after you stop; higher if it cuts you off mid-sentence) |
| `assemblyai_interruption_delay_ms` | 0 | AssemblyAI's first words come this long after speech starts (0: soonest, so talking over LittleBot is confirmed sooner; raise it if "um"s or noise stop it too often) |
| `assemblyai_continuous_partials` | true | AssemblyAI also sends the words every second or so while you talk on without a pause |
| `stt_shadow` | `""` | services that also listen, to compare (one name or a list; needs `log_words: true`) |
| `cartesia_stt_model`, `assemblyai_stt_model` | ink-2, universal-3-6-pro | the Ink and AssemblyAI models |
| `deepgram_keyterms` | `[louder, quieter, volume]` | words Flux listens harder for; the robot's name is always added |
| `personal_keyterms` | true | also listen harder for the family's names, Spotify playlists and artists, smart-home devices and baby cameras, and names said in the last few turns (see below); false: only the words above |
| `cartesia_voice`, `cartesia_speed` | Tessa, 1.0 | the Cartesia voice id and speed (0.6-1.5, or slowest ... fastest) |
| `elevenlabs_voice` | Jessica | the ElevenLabs voice id |
| `openai_tts_voice` | coral | alloy, ash, ballad, coral, echo, fable, onyx, nova, sage, shimmer, verse, marin, cedar |
| `tts_first_audio_timeout_seconds` | 2.5 | how long a voice may take to start before the next one is asked |
| `end_of_turn_ms` | 650 | for OpenAI and Vosk listening: how long a pause ends your turn |
| `max_turn_seconds` | 30 | a turn ends after this long whatever happens |
| `earcon` | true | the soft "listening" sound when the wake word is heard (`wake.sound`; skipped when you keep talking) |
| `thinking_sound` | true | a soft sound while a slow tool (a web search, the weather) runs and nothing is said |

When you talk over LittleBot, a short turn right after it ("No," "Wait," four words or fewer) is answered only once
you have been quiet for 1.2 s (`CUT_IN_HOLD_S` in session.py); whatever you go on to say joins it, so "No, ... I
meant the other one" is one question, not "Okay." and then another. The same for a turn AssemblyAI ended mid-sentence
on its quiet limit (its words end without a full stop or question mark: "So then what did they"), after 0.8 s
(`CUT_OFF_HOLD_S`). A turn ending on a word no sentence ends with ("and", "or", "between", "the", "my", "um",
`DANGLING_WORDS`: "the difference between Kublai Khan and") waits 2.5 s (`DANGLING_HOLD_S`): you are thinking of
the next word. Either way the answer is worked out meanwhile, so it starts as soon as the wait is over.

An answer never starts while you are talking again. While its voice plays, the microphone sends speech-to-text
silence, so the rest of your sentence would be lost. The turn that ended on that silence would then cut the answer
off. So its first words wait until your new turn ends, and that turn joins the one before it: "Hello, bot. ... Can
you tell me the difference between Google and Apple?" is one question. The log says "its answer waited ... for them
to stop talking" when a wait ended without a new turn.

In a pause between its sentences the microphone is open again. A turn there of only "yes", "okay", "mm" and the like
(`ASIDE_WORDS`, three words at most) doesn't stop the answer when another sentence is still to come and nobody cut
in. Said over its voice, the voice is held (as for any cut-in) but not dropped: once those words are the whole turn
it plays on where it stopped ("live voice: false alarm (only 'Yeah.' said over it)" in the log). On its last
sentence it counts, as it may answer a question. Anything else still cuts in as before.

The first question of a chat used to wait about 1.3 s for its first word against 0.6 s later on: Anthropic keeps
the brain's long prompt cached only 5 minutes. When a chat starts and the brain hasn't been asked anything for 4
minutes, the prompt is cached while you speak (one token of answer; "purpose=prime" in the log).

"Tell me a joke" gets a note with the jokes it told lately (the last 15 of up to 40, kept 30 days in
`data/jokes_told.json`; only LittleBot's own answers are kept), so a new chat doesn't tell the same one again.

Cartesia gets one steady emotion: `cartesia_emotion` (calm) for most sentences, content for happy ones,
sympathetic for sad ones; never "happy", "curious" or none at all, which made the voice suddenly loud and excited.
An exclamation mark is sent as a full stop for the same reason (the caption keeps it).

**How LittleBot decides you finished** (for OpenAI and Vosk; Deepgram decides by itself): it listens to the
loudness of the microphone. You start a turn once it hears about a tenth of a second of voice (louder than
`audio.microphone.vad_threshold`, or three times the room's background noise when that is louder). Your turn
ends after a pause of `end_of_turn_ms`. With Vosk it also knows the words so far: after something that sounds
like a whole sentence ("what time is it in Tokyo") it waits less (0.7x, about 0.45 s), after "and", "um",
"the", "because" ... it waits longer (1.8x, at most 2 s), so you aren't cut off mid-thought. Coughs, claps
and door bangs (less than a quarter second of voice) don't count as a turn.

## 6. For developers

* `build_tts_chain(ctx)` (`littlebot/assistant/tts/__init__.py`) -> `TTSChain`: `stream(text)` yields
  float32 mono chunks at 48 kHz; `warm()`, `aclose()`, `describe()`, `last_provider`.
* `build_stt(ctx)` (`littlebot/assistant/stt/__init__.py`) -> `STTChain` or None: `await open(on_event)`
  gives an `STTStream` (`feed`, `finish`, `reset`, `aclose`) that emits `start_of_turn`, `partial`,
  `end_of_turn` and `error` events (`littlebot/assistant/speech.py`).
* Tests: `tests/assistant/test_speech_tts.py`, `test_speech_stt.py`, `test_endpointer.py` (fake HTTP and
  websocket servers; no network, no keys).
