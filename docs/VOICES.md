# Recognising voices

With the dashboard's switch **Recognise family voices** on, LittleBot knows voices. That does three things:

* **With several people talking it only picks up the one who started the conversation** ("Hey LittleBot"), and does so
  far more reliably than without ([below](#2-with-several-people-in-the-room)).
* **It knows who is talking**, from "Hey LittleBot" on: your calendar, your memories, your name.
* **It gets to know new people.** Somebody whose voice it has never heard gets their answer first. Then LittleBot asks for
  their name and remembers their voice, so it knows them the next time.

It is **off by default** and happens entirely on the robot: only voiceprints (704 numbers each) are kept, never a recording.

Code: `littlebot/voices/` (`service.py` is `ctx.voices`; `call.py` is what a live voice call does with it),
`littlebot/assistant/one_to_one.py`, `partner.py`, `who_said.py` (whose words are whose) and `meeting.py` (somebody new).
Privacy summary: [AI_SAFETY.md §4](AI_SAFETY.md#4-privacy).

## 1. Set it up

`scripts/install_pi.sh` and `scripts/update.py` bring what it needs. By hand, on the robot (once):

```
.venv/bin/python -m pip install -e '.[voices]'            # sherpa-onnx (~17 MB, prebuilt for the Pi)
.venv/bin/python scripts/download_models.py voices        # the two voice models (57 MB together, checksums verified)
systemctl --user restart littlebot
```

Then switch on **Recognise family voices** on the dashboard's **Privacy** page (the **Microphone** switch must be on too).
From then on everybody can simply talk with it: whoever is new is asked for their name. For the people who live with
LittleBot a recording makes it surer:

1. **Profile** → **Who's who**: add the grown-ups if they aren't there yet (a name and a role such as "dad").
2. Press **Record voice** next to a person. The three sentences appear on the screen; that person reads them out loud to
   LittleBot, about an arm's length away, in a quiet room (about 20 seconds). Only they should talk. The row then shows
   **Voice: set up (4 samples)**. Recording again adds samples (at most 8 from recordings; the oldest go first).

Until the package and the models are installed, Who's who says what to run instead of a Record button that can't work.
"LittleBot can tell voices apart better" there means that one of the two models is missing: it works, with about twice as
many mistakes.

**Somebody new.** "Hey LittleBot, what's the weather tomorrow?" in a voice it has never heard: it answers. Then: "By the way,
I don't think we've met, and I'd like to remember your voice for next time. What's your name?" "I'm Tom." "Nice to meet you,
Tom! I'll know your voice next time." Tom is on Who's who from then on, together with one voiceprint of what was said in this
conversation. In detail:

* It asks once, after an answer, when it is at least 80 % sure that it is nobody it knows, and has heard at least 2 s of
  their voice ("Hey LittleBot" and a short question). Not while a game, a video or music is about to start, nor after an
  answer that ends in a question.
* "I'm Tom" is understood on the robot. "Tom, and that's my sister over there", "guess!" or "why?" goes to the brain, which
  knows that LittleBot has asked.
* Speech recognition writes names down wrong now and then. LittleBot says the name, so it can be put right at once ("no, it's
  Tomas"), or later with the pencil on Who's who.
* "I'd rather not say": nothing is kept, and that voice isn't asked again until LittleBot is restarted. Whoever doesn't answer
  the question is asked again an hour later at the earliest.
* Who says "Hi, I'm Tom" unasked isn't asked, but remembered as well, and told so.
* A name that is on Who's who already, without a voice: it is them, and now it knows their voice. With a clearly different
  voice: "I already know another Tom, with a different voice. What else can I call you?"
* The little one's name is never put on the list this way. The list holds 24 people; when it is full, LittleBot says so.
* Don't want it? Who's who → **Ask new people for their name** (`assistant.ask_names`).

**Learning in a chat.** Somebody on the list can also just say who they are: "I'm Ali", "it's Ali", "this is her dad".
LittleBot then keeps a voiceprint of what they said, if it was clearly one voice and, when Ali already has voiceprints, not
clearly someone else's voice. When LittleBot is very sure who is talking, it keeps that voiceprint too, so it gets better
over time (at most one every 2 minutes per person, at most 8 learned per person, the oldest go first; recordings are never
pushed out by these). The little one's voice is never learned in a chat.

**Check it works.** Profile → Who's who → **Who's talking?**: talk to LittleBot for 5 seconds and it says who it thinks you
are and how likely that is ("Ali 97%, somebody new 2%"). It says a name from 90 % on (`voices.sure`). Nothing is recorded or
learned by the check. If the right person is close but under it, record their voice again from where they usually talk to the
robot.

**In the assistant** ([ASSISTANT.md](ASSISTANT.md#who-is-talking)): the same recognition, put together over the whole
conversation and with the faces in view, so a short "yes" doesn't lose track of who is talking.

## 2. With several people in the room

The conversation belongs to whoever said "Hey LittleBot", known or not, until it is over:

* Only that voice is heard and answered, whether the others talk in between or at the same time. What they say doesn't end
  the question, isn't part of it, doesn't stop LittleBot's voice and gets no answer. It doesn't leave the robot either: the
  speech recognition service gets silence in its place.
* Somebody else says "Hey LittleBot": from then on it is their conversation. "Sam wants to talk to you" works too.
* "Stop", "wait", "hold on" and "be quiet" work for everybody.
* In a voice game everybody may answer.
* A conversation that a button started belongs to whoever talks first.

Who's who → **Who LittleBot listens to in a conversation** (`assistant.listen_to`):

| | |
|---|---|
| Whoever started the conversation (`starter`, the default) | as above |
| Only the people on this list (`family`) | as above, and nobody else gets an answer at all: no guests, nobody new, no TV |
| Everybody who talks (`anyone`) | everything that is said in the room counts |

It works with the switch off as well, by the sound of "Hey LittleBot" alone, but less well (see the numbers): then no
voiceprints are made, nobody is recognised, nothing is saved and nobody is asked for a name.

**How it tells people apart.** Two things listen. LittleBot's ears follow the voice of the wake phrase, fifty times a second
and also while two people talk at once ([EARS.md](EARS.md#one-voice-among-several)). And every second of talking gets a
voiceprint, by two models. Each of them is wrong about one second in ten, so neither decides alone: LittleBot weighs all
that was said in the conversation, by whom it may have been, and gets to know the others' voices as well as the one it is
talking with (`who_said.py`). What is clear goes to speech recognition while it is being said. What isn't is kept for the
moment it takes to be clear, then handed over all at once or left out. In doubt it is handed over, because an assistant that
doesn't hear you is worse than one that hears a word too many, and the brain is told that it may not have been meant for it.

@@NUMBERS@@

## 3. Knowing who is talking

* **Who woke it.** With the switch on, the wake word keeps "Hey LittleBot" itself (and at most 5 s
  of what followed) in memory; while the call connects, LittleBot works out whose voice it was.
  If it is sure in time (1.5 s), the call's instructions say "The grown-up who woke you sounds like
  Ali (dad), by voice."; if it is sure a little later, the voice gets that as one quiet note.
* **Who is talking now.** The call keeps a copy of what the microphone sends since the last turn
  (at most 20 s, in memory). When ChatGPT's transcript says their turn has ended, LittleBot
  identifies that stretch. When it is a grown-up the voice wasn't told about yet, ONE quiet note
  goes to the voice, at a moment when nobody is talking: "By voice, the grown-up talking now is
  Ali (dad). Don't announce this; just know it." Nothing is said for the same person again, for
  someone it isn't sure about, or for the little one. (The assistant's brain gets it with each question.)
* **"Do you know who I am?"** The answer puts together face recognition (if it is on and can look)
  and the voice. When they agree, the voice hears both; when the face says Ali but the voice
  sounds like Sara, the voice is told they disagree and to ask, never to guess.
* **When unsure, nothing.** Too little speech (under about 1.5 s of talking), a voice that isn't
  clearly one person's, two people at once: LittleBot says nothing about who it is.
* **Their own calendar.** When it knows who is talking, "what's on today?" is that person's events
  and the family's, and "add the dentist on Tuesday" goes on their own calendar
  ([CALENDAR.md](CALENDAR.md), "Everyone's own calendar"). When it isn't sure, it gives everyone's,
  each with whose it is, and asks whose calendar before adding.

### The `voice.speaker` event (for other parts of LittleBot)

Every identified turn (and the wake phrase) publishes `Topics.VOICE_SPEAKER` (`"voice.speaker"`,
`littlebot/core/events.py`) on the event bus:

```
{"person_id": 1, "name": "Ali", "role": "dad", "is_child": false, "score": 0.71,
 "speech_s": 1.8, "source": "turn"}          # source: "wake" | "turn"
```

When LittleBot isn't sure (or heard too little), `person_id`, `name` and `role` are None and
`is_child` is None; `score` is still the closest voice's similarity. It is published on every
identified turn, not only on a change, never carries sound, and only while the switch is on and
someone has recorded a voice. `is_child` follows the same rule as faces (the role says "baby" /
"child" / "toddler" ..., or the name is the child's nickname).

## 4. Privacy

* **What is kept, where:** table `voice_samples` in LittleBot's database on the robot
  (`data/littlebot.db`): per sample, the voiceprint (512 numbers from the first voice model and 192 from the
  second, under 3 KB), which models made it, how much talking is behind it, whether it came from **Record voice**
  or was learned in a chat, and when. The table only accepts rows that are far too small for sound. **No recording is
  ever stored**: the dashboard's 20 s recording, the wake phrase and the last seconds of a conversation are
  looked at in memory and dropped.
* **People who are only visiting:** their voice is remembered only if they tell LittleBot their name after it has said what
  it is for. Before that, and if they'd rather not, their voiceprint is in memory for as long as the conversation lasts (and
  in memory only, until the next restart, so that nobody is asked twice). It is also in memory only that LittleBot gets to know the
  voices of the others in the room, to tell them from the one it is talking with.
* **What leaves the robot:** never sound or voiceprints (they are never logged or shown either;
  logs say counts and scores only, never names). During a voice chat, only the **name and role**
  of who is talking go to the voice (OpenAI), as for faces. With `ai.share_child_name` off, the
  child's nickname in them becomes "the little one". (The call's microphone audio goes to OpenAI
  anyway, switch or no switch: that is how live voice works.)
* **Switched off:** no voiceprint is made, nobody is recognised, nothing is learned, nobody is asked for a name, and the
  models are unloaded. Switching it off during a call clears the call's copy at once and tells the voice it no longer
  knows who is talking. The voiceprints stay until you delete them. What stays on is that LittleBot's ears follow the voice
  that said "Hey LittleBot" (`assistant.listen_to: starter`): for that, the sound of the phrase stays in memory until the
  conversation is over. It says nothing about who that is, and isn't compared with anything saved.
* **How to delete:** Profile → Who's who: **Forget voice** next to a person deletes their
  voiceprints; the bin deletes the person with their face samples and voiceprints; **Forget all
  faces** deletes everyone, faces and voices. Deleted rows are overwritten in the database file
  (`secure_delete`).

## 5. Who it is: how well that works, and what it costs

@@WHO@@

## 6. Troubleshooting

| What you see | What to do |
|---|---|
| "The voice recognition package isn't installed yet." | `.venv/bin/python -m pip install -e '.[voices]'`, then `systemctl --user restart littlebot` |
| "The voice model isn't downloaded yet." | `.venv/bin/python scripts/download_models.py voices` |
| "The voice model couldn't be loaded." | `.venv/bin/python scripts/download_models.py voices --force`, then switch it off and on in Privacy |
| "LittleBot heard only N seconds of talking." | Read all three sentences, closer to the robot; check **Audio & devices → Test microphone** |
| "That didn't sound like one voice." | Only that person talks, in a quiet room, no TV. One odd piece (a cough, the baby) is left out by itself; more than a third of the recording unlike the rest is not. The log line "voice recognition: recording of ... piece(s), each like the rest [...]" shows how alike the pieces were (`grep -a "piece(s)" data/logs/littlebot.log`) |
| "That sounds more like Sara than Ali." | Someone else read the sentences, or their voices are very alike; try again with only Ali |
| "The microphone is in use by live voice" | End the voice chat first; the recording needs the microphone |
| It never says who is talking | Check the switch and that the person shows **Voice: set up**; the log says `live voice: the wake phrase was not recognised (unsure)` when it wasn't sure. Record again in the room where you talk to it, at the distance you usually talk from |
| It names the wrong person | Delete that person's voice (**Forget voice**) and record again. `voices.sure` (0.9) in `config/local.yaml` is how sure it has to be: 0.95 makes it more careful |
| It picks up other people's words | Is **Recognise family voices** on, with both models there (Who's who says so)? Then begin with "Hey LittleBot" in your normal voice: that is what it goes by. People whose voice is on Who's who are told apart best |
| It doesn't answer somebody it should | Only the voice that said "Hey LittleBot" is heard: say it yourself, also in the middle of somebody else's conversation. With **Only the people on this list** nobody new gets an answer |
| It lost me in the middle of the conversation | Say "Hey LittleBot" again. Please tell us, with the line `the one it talked with: ...` from the log (below): it says how much was yours and how much was left out |
| It asked somebody for their name whom it should know | It wasn't sure enough yet: say the name again. It is them (their voice is compared), and now it knows them better |

What the log says about it (`grep -a -E "the one it talked with|somebody else|never heard before" data/logs/littlebot.log | tail`): numbers and
what was decided, never a word or a name.

## 7. For developers

`ctx.voices` (`littlebot.voices.get_voices(ctx)`) is a `VoiceRecognition`; it may be None in a
context the robot didn't build, so check:

* `await identify(samples, rate, *, min_speech_s=1.0) -> VoiceMatch | None`: mono float (-1..1) or
  int16 at any rate (resampled to 16 kHz). `VoiceMatch(person_id, name, role, score, is_child,
  margin)`. None when switched off, nobody has a voiceprint, too little speech, or unsure.
  Thread-safe; `identify_now(...)` is the blocking version for a worker thread. Uses the last 3 s
  of speech.
* `await analyse(samples, rate, *, min_speech_s, take="last"|"first", one_voice=False) -> Heard`:
  the same with the reason (`ok`, `unsure`, `too_short`, `nobody`, or why it is blocked).
* `await voiceprint(samples, rate) -> (voiceprint, seconds)` and `tell(voiceprint, seconds) -> Heard`: the two halves of
  it, for a conversation that adds up what it hears of a voice. `Heard.sure` is how likely it is `Heard.match`, `Heard.new`
  that it is nobody on the list.
* `meet(name, voiceprint, seconds, role=, child=)`: somebody new has said their name.
* `await enrol(person_id, samples, rate)`, `await learn(person_id, samples, rate)`,
  `improve(heard)`, `forget(person_id)`, `status()`, `view()`, `blocked_reason()`.

Config (`voices:` in `config/*.yaml`): `model` and `second_model` (paths; `second_model: ""` uses the first one alone), `sure`
(0.9: how likely it has to be before a name is said), `threads` (2), and `match_threshold` (0.5, only for other models than
the usual one: the cosine similarity it takes).

**The two models.** WeSpeaker's CAM++ (VoxCeleb; 28 MB) is one of the fastest speaker models sherpa-onnx can load, and in
use since 2026-12-13. 3D-Speaker's CAM++ (200,000 Chinese and English speakers; 28 MB) has listened beside it since
2026-12-24. Their voiceprints stand side by side, 512 and 192 numbers. Voices that were recorded with the first one alone go
on working, by that half; recording again brings the other one. On a board with 2 GB of memory only the first is used. The
one from before 2026-12-13 (ERes2Net) is used until the newer ones are on the robot; its voiceprints don't fit theirs, so
people then record their voices again. A more accurate one, about ten times slower, is WeSpeaker's ResNet293-LM (109 MB):
`download_models.py speaker_best` and `voices.model: models/wespeaker_en_voxceleb_resnet293_LM.onnx`; how likely a voice is
somebody's wasn't measured for it, so it goes by `match_threshold`.

**Odds, not a limit.** A second of talking is a rough sketch of a voice, ten seconds are a portrait, and two sketches of one
person look less alike than two portraits. So no single likeness divides "the same person" from "somebody else".
`littlebot/voices/likeness.py` weighs how much talking is behind each of the two and answers with odds, which can be added up.
Within a conversation it uses what was learned about in which ways people differ and in which one person does from sentence
to sentence (`likeness_704.npz`, from 39,000 pieces of speech of 7,000 people in simulated rooms).

**The parts of it.** `assistant/partner.py` cuts what the microphone hears into seconds and hands on what is theirs;
`assistant/who_said.py` works out whose each of them was; `assistant/one_to_one.py` connects both with a conversation (the
wake phrase, the ears, voiceprints, a game, handing over); `chatgpt/one_person.py` does the same for a GPT-Live call. In
the sound process the ears decide by themselves whether somebody may talk over LittleBot's voice
(`audio/ears/attention.py`), and are told when they are wrong.

`assistant.listen_to: family` also checks each turn against Who's who (`family voice check: ... closest=0.62 ...` in the log;
`assistant.interrupt_voice_score`, 0.4, is what an unsure match has to reach). With voice recognition off, the models missing
or nobody recorded it is as `starter`, and the log says so. An answer never waits more than a quarter of a second for the
check: the brain starts anyway, and the answer is dropped before it is heard if it turns out to be somebody else's.

Tests use `littlebot.testing.FakeSpeakerEngine` (fake speaker k is a steady tone) and `speaker_tone`, whole conversations of
made-up people (`tests/assistant/talkers.py`, `tests/made_up_voices.py`) and recorded voices in a made-up room
(`tests/audio/room.py`); `tests/voices/test_voices_real_model.py` runs the real models when they are installed.
