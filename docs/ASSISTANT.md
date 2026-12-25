# The assistant: LittleBot's fast voice

LittleBot has two voice pipelines. The wake word ("Hey LittleBot") starts whichever one is in use. The wake word
is heard by Vosk; LittleBot's own trained wake word model can listen next to it as a second opinion
(`wake.oww_mode`, see [WAKE_TRAINING.md](WAKE_TRAINING.md)).

* **The assistant** (new, `littlebot/assistant`): your words → fast speech-to-text that knows when you've
  finished → **one** Claude call that talks, uses LittleBot's tools, sets the face and puts a card on the screen →
  a natural streaming voice. It starts talking as soon as the first sentence is written.
* **GPT-Live** (as before, `littlebot/chatgpt`): ChatGPT's own voice, which hands harder questions to a text model.
  It is the assistant's fallback while the assistant's keys aren't set.

The assistant is LittleBot's voice. The old built-in push-to-talk voice (the brain's conversation engine, the AI
page's push-to-talk) was removed on 2026-11-29; its safety checks moved into the assistant (below, "Keeping the
family safe"). SPACE on the robot's keyboard now starts the assistant like the wake word does.

## Why a new pipeline

GPT-Live talks by itself, then hands anything that needs LittleBot (the weather, a timer, a video, a card) to a
second model, and the screen asks a third. Each hand-off is a pause, and ten layers of word lists grew around it to
decide who handles what (see docs/rethink/ANALYSIS.md, section 4). The assistant replaces all of that with one
brain per question:

| Step | What | Time (typical) |
|---|---|---|
| You stop talking | Deepgram Flux decides your turn is over (no fixed silence wait) | ~0.25 s |
| Brain | Claude Haiku 5.5, thinking off, prompt cached, streamed | first words ~0.4-0.6 s |
| Voice | Cartesia Sonic (or ElevenLabs Flash) streams the first sentence | first audio ~0.1-0.2 s |
| **Total** | **from the end of your question to the first word you hear** | **about 0.8-1.1 s** |

Deepgram also says when you are *probably* done ("eager end of turn"): the brain starts then and its first
sentence is already made into voice, but it is heard (and its tools run) only once your turn really ended with the
same words; if you carry on, it is dropped. At 0.3 that signal comes right as you stop, about 0.3 s before the turn
really ends, so the answer is nearly ready by then (`assistant.deepgram_eager_eot_threshold`, null: off).

Things that need no model at all are instant: "stop", "never mind", "louder", "volume 40", "pause", "skip",
"what time is it?", "thanks", "bye", "snooze" / "I'm up" while an alarm rings, and a voice game's moves ("let's
play trivia", "B!", "Paris", "is there an E?", "play again").

## Turning it on

`assistant.pipeline` (config/local.yaml):

* `auto` (the default): the assistant once **both** a `DEEPGRAM_API_KEY` and a `CARTESIA_API_KEY` (or
  `ELEVENLABS_API_KEY`) are set; until then GPT-Live, exactly as before.
* `cascade`: always the assistant, with whatever is there (OpenAI speech-to-text and voice with the OpenAI key the
  robot already has, or the robot's own Vosk and espeak).
* `live`: always GPT-Live.

The speech services (which ones, prices, measured latencies, privacy): [ASSISTANT_SPEECH.md](ASSISTANT_SPEECH.md).

Keys: easiest on the dashboard's **Keys** page (More → Keys, from your phone): paste the key, LittleBot checks it and
uses it straight away, no restart. See [KEYS.md](KEYS.md). Over ssh instead (each one: a hidden prompt, saved in
`data/<name>_api_key` with chmod 600, never printed):

```
ssh -t alisial3@littlebot.local "cd ~/LittleBot && .venv/bin/python scripts/set_key.py deepgram"
ssh -t alisial3@littlebot.local "cd ~/LittleBot && .venv/bin/python scripts/set_key.py cartesia"
ssh alisial3@littlebot.local "cd ~/LittleBot && .venv/bin/python scripts/set_key.py --check"
```

A key in `~/LittleBot/.env` (`DEEPGRAM_API_KEY=...`) works too and wins over that file (a key saved on the Keys page
wins over both). After an ssh change restart: `systemctl --user restart littlebot`. The dashboard's **Assistant** page says which pipeline is on and why.

## How a conversation goes

1. "Hey LittleBot, what's the weather tomorrow?" in one breath works: what you said with the wake word is sent first.
   With its own ears (or echo cancelling) on, it starts listening the moment it hears its name, and plays the "listening"
   sound itself only if you wait for it (none when you go straight on). Speech-to-text then hears your question as
   you say it, not as a recording it has to catch up on: on the robot that ended turns about half a second sooner.
2. LittleBot answers; its face follows its mood sentence by sentence (the brain tags its sentences `[happy]`,
   `[curious]` ...), and a card goes up when seeing helps (the forecast, a recipe, a list, a timer).
3. It keeps listening for **8 seconds** (`assistant.follow_up_seconds`; 12 s when it asked you something): ask the
   next question without the wake word. Then it goes back to waiting for "Hey LittleBot".
4. Talk over it to interrupt ("can you show me the hourly forecast?"): its voice gets softer at once and stops within
   about half a second, and your words end its answer (it carries on if there were none). It hears you with its own ears,
   which take its voice out of what the microphone hears: nothing has to be set for your room, and the dashboard has a
   hearing test ([EARS.md](EARS.md)). A voice much quieter than yours, the TV in the next room, doesn't stop it.
   "Stop" quiets it at once; "wait" / "hold on" quiets it and it listens. `assistant.interrupt` can also be
   `words` (it talks on, softer, until speech-to-text has your words) or `stop_word` (only the stop words interrupt).
   Telling it to stop in any words ("stop talking", "shh", "end the call", "that's all", "can you be quiet")
   ends the conversation **without a word**; "wait" / "hold on" only pauses it and it listens. Words said while
   it's still thinking are added to your question (but a stop ends it there too). If it talks on after a "stop":
   [You say "stop" while it talks, and it talks on](#you-say-stop-while-it-talks-and-it-talks-on).
5. "Play a video", "start peekaboo", "go to sleep": it says so, then hands over the screen and speaker.

### One person at a time

With several people talking (dinner, visitors, the TV on), LittleBot listens to **the one who said "Hey LittleBot"**, whoever
that is, until the conversation is over (`assistant.listen_to: starter`, `littlebot/assistant/one_to_one.py`):

* Its ears follow that voice from the wake phrase on, also while others talk at the same time
  ([EARS.md](EARS.md#one-voice-among-several)). With **Recognise family voices** on, voiceprints check them all the time,
  which makes it much more reliable ([VOICES.md](VOICES.md#2-with-several-people-in-the-room): how it decides, and
  how often it is wrong).
* What others say isn't sent to speech-to-text at all: silence takes its place. So it doesn't end up in your question, your turn
  ends when *you* stop talking however much they go on, and nobody else gets an answer.
* Only you can talk over its voice (`assistant.interrupt_voices: starter`): it stops as soon as it is clear that it is you. "Stop",
  "wait", "hold on" and "be quiet" work for everybody.
* Others talking don't keep the conversation open: 8 seconds without a word from you, and it goes back to waiting for "Hey
  LittleBot".
* **Somebody else's turn:** they say "Hey LittleBot", also in the middle of the conversation, and it is theirs. "Sam wants
  to talk to you" works too: then it listens to whoever talks next.
* In a voice game everybody may answer. A conversation that a button started, or that was handed over, belongs to whoever says
  something first; until then everybody is heard.
* When it isn't sure whose words those were, it takes them, and the brain is told that they may not have been meant for it: it
  then answers only what is clearly said to LittleBot. Only between two sentences of an answer it is still saying they have to be
  clearly yours: a television talks in every one of those pauses, and would end many a longer answer.

Everybody's words again: Who's who → **Who LittleBot listens to in a conversation** → "Everybody who talks"
(`assistant.listen_to: anyone`), or "Only the people on this list" (`family`): then nobody else gets an answer at all.

The log says when a conversation changes hands (`assistant: somebody else said "Hey LittleBot": the conversation is theirs
now`), when a turn got no answer (`assistant: 7 words from somebody else than the one it is talking with: no answer`), and at the
end how it went (`assistant: the one it talked with: 21 s of talking were theirs, 14 s somebody else's and left out, ...`).

### Somebody new

Somebody whose voice LittleBot has never heard gets their answer like anybody else. After it LittleBot asks for their name, and
from then on it knows them (`assistant.ask_names`, `littlebot/assistant/meeting.py`). Only with **Recognise family voices** on,
and while LittleBot listens to whoever started the conversation (`listen_to: starter`).
How it goes, what is kept and what isn't: [VOICES.md](VOICES.md#1-set-it-up).

### When everybody is heard: whoever asked first is answered

With `listen_to: anyone` (and where voices can't be told apart: without its own ears and with voice recognition off),
speech-to-text hears everyone and only ends a turn on a
pause that never comes, so LittleBot used to say nothing (or answer a mash of everyone after 30 s). There each round
has one voice holding **the floor** (`assistant.first_speaker`, `littlebot/assistant/floor.py`):

* The first voice heard holds it: the one that said "Hey LittleBot", or the first to talk after an answer. Its
  loudness at the microphone (whoever talks *to* LittleBot is near it, louder than the room) and its pitch (a
  child's ~250-450 Hz, a grown-up's ~85-260 Hz) are learned from its first second. With voice recognition on
  (Who's who, opt-in) its voiceprint too, which tells people apart best.
* Their turn ends when **their** voice stops (`busy_end_of_turn_ms`, 800 ms; less after a whole sentence, more after
  "and"/"um"; x1.4 for a child, who pauses more), however much the others go on. Log:
  `assistant: their voice stopped 560 ms ago, others still talking: their turn ends now`.
* While it thinks and talks, other people's words are left out (`assistant: 7 words from someone else while it
  answers the one who asked; left out`), its answer doesn't wait for them to stop, and only the floor holder can
  talk over it. A child it is answering can interrupt it too (before, children never could). "Stop" and "wait"
  still work for anyone: a turn that only says that is never left out (`assistant: 2 words from someone else
  while it answers, telling it to stop: taken`). Your own "stop" said over its voice often reads as someone
  else's, because echo cancelling takes level and pitch off it.
* Once the answer was said completely the floor is free (`assistant: floor free again (its answer was said)`):
  whoever talks next is answered next.

`first_speaker: false` goes back to the old way (everyone's words are one turn).

The last 12 exchanges (15 minutes, `history_turns` / `history_minutes`) are kept **in memory only**, so "and
tomorrow?" works across follow-ups and the next wake word. Nothing is recorded or written anywhere.
With them goes a short note of what the tools did in the last 4 turns (an instant command such as "send this
to my phone" counts too), so "how did you send it?" knows it went. A look-up (the calendar, the weather, the
camera's photo) is kept only as "looked it up then": "what do you see?" always takes a new photo, before the
brain is asked, and it says "Let me look." meanwhile. An answer you talked over is kept as the words you heard.

## The brain

`littlebot/assistant/agent.py`. One streamed request per question:

* model: `claude.model` (Haiku 5.5) → `claude.fallback_models` (Haiku 4.5) → ChatGPT (your sign-in): the next one
  is asked only if nothing was said or done yet;
* the system prompt (cached): who LittleBot is, its personality (`skills.persona`, or "be more witty"), how to talk
  for a voice, the face tags, when to use the screen, every skill's note;
* this turn's context: the time and date, home, what the screen shows, a video or timers running, what the skills
  hold (your memories, lists, next reminders, a game);
* tools: everything GPT-Live's hand-offs had (volume, videos, activities, games, weather, time, cards, camera,
  browser, battery, debug log) plus every skill's tools (below), Anthropic's web search, and **think_harder**:
  hard questions (multi-step maths, planning, comparisons) go to `assistant.deep_model` (Claude Sonnet 5.5 with
  thinking) while LittleBot says "Let me think about that";
* the same safety check on every sentence before it is said (`safety/content.validate_reply`, the medicine-dose
  rule); `ai.relaxed_rules` applies as for GPT-Live;
* short answers: one or two sentences of about 15 words (a how-to, a comparison or a week's weather: three), the
  card holding the details. A sentence of the brain's own plan ("no tools needed, keep it brief") or about its card
  ("I'll put it on the screen") is never said, nor a second "Done, I've..." for an action it already announced.

### When the internet or Claude is down

It hears (Vosk) and talks (its own voice) without the internet, and what needs no brain is still done, by LittleBot
itself (`littlebot/assistant/alone.py`): setting a timer, how long is left on one and cancelling it, the time and the
date, the volume, dark and light mode, and sums. If only Claude is out of reach (its key, its credit, an outage), the
weather too. Anything else gets an honest "I can't reach the internet right now", and once per conversation what it can
still do. The brain is always asked first: it says it better.

## Keeping the family safe

`littlebot/assistant/care.py`, used by the brain on every question (moved from the old push-to-talk voice):

* **Worrying words** ("help", "he swallowed a coin", "there's a fire", "a stranger said ..."): what was heard is
  checked on the robot (`safety.content.classify_child_input`) before the brain is asked. The parents get the
  dashboard alert "Your child may need you" with **only the category** (swallowed, emergency, stranger, hurt ...),
  never the words. The brain is told it may be an emergency: calm "get a grown-up right now" for a child, clear
  first-aid steps and "call emergency services" for a grown-up. If the brain fails, or answers nothing, LittleBot
  says the gentle grown-up line itself instead of "sorry, try me again". No backup card is made for them.
* **An answer that urges a grown-up about a hazard** ("Tell a grown-up right now!") alerts the parents the same way.
* **Personal details stay on the robot**: phone numbers, e-mail and home addresses, long numbers, a school and
  "my name is ..." are replaced by `[phone]`, `[address]` ... in the question and in the earlier exchanges before
  they go to the cloud (also the camera's question and the backup card's). The child's nickname too, unless
  "Share your child's nickname" is on (`ai.share_child_name`). Only the kinds removed are logged.
* **Children talk to it too**: the prompt describes your child with their real age from the Child profile (and
  their nickname when shared) and tells the brain that children may talk to it (yours as they grow, and visiting
  children). When the words sound like a child's (simple words, the child's name, a who-is-talking note saying a
  child), it answers simply, warmly and in at most `ai.max_words` words (60; "Longest answer to a child" on the
  Assistant page), keeping grown-up topics for grown-ups.
* **Only the one it is talking with is heard** ([above](#one-person-at-a-time)): worrying words of somebody else in the
  room are noticed only if they say "Hey LittleBot" first. LittleBot is no alarm and never listens in on the room.
* **A minimum age** (`ai.min_age_months_for_cloud`, 0 = any age): under it the brain isn't asked and LittleBot
  says its internet brain is switched off.
* **A daily brake**: at most `assistant.max_requests_per_day` (1000) brain requests a day, answers and backup cards
  together (0 = no cap). Then LittleBot says its internet brain is resting until tomorrow. The count (a number per
  day, no words) shows on the Assistant page.
* **"I didn't hear that"**: `care.DIDNT_HEAR` is ready for a turn that ends with no words, but the voice session
  doesn't say it yet: a wake with no words is usually a false wake, so it stays quiet then.
  The session's hook for it would be `VoiceSession._on_event`: on an `end_of_turn` with empty text after a real
  voice (the microphone heard someone louder than `VOICE_RMS` for a while), say `care.DIDNT_HEAR` once and keep
  listening.

## Who is talking

Both are opt-in and run on the robot only (only a name reaches the brain, never a voiceprint or a picture):

* **Voice** ([VOICES.md](VOICES.md)): with **Recognise family voices** on (dashboard → Privacy), the assistant recognises who
  said "Hey LittleBot", in the background (an answer never waits for it), and the brain is told "the person talking is
  Ali (dad)". It then uses your name now and then and your own memories ("my sister" means *your* sister). It knows the voices
  that were recorded on Who's who, and those of the people who told it their name ([Somebody new](#somebody-new)).
* **Over the whole conversation**: everything you say in it adds to what LittleBot knows of your voice, so it gets surer
  with every sentence, and a short "yes" doesn't lose track of you. When somebody else takes the conversation over, who
  that is is open again. (With `listen_to: anyone` each turn is looked at by itself, `littlebot/assistant/who.py`: one clear
  turn is enough; after that a short or unclear one that still sounds closest to you keeps you as the speaker, and one that
  clearly sounds like someone else switches at once.)
* **Voice and face together**: a voice that isn't clear on its own but is closest to the one grown-up in front of
  the camera is them. With face recognition on and no voice to go on, the one grown-up in view is "probably" them.
* **Learning by talking**: say "I'm Ali" (or "I'm her dad") and that turn's voiceprint is kept for you; turns it is
  very sure about sharpen your voiceprint over time (a few at most, oldest first: recordings are never pushed out).
* **Faces**: blurred and turned-away faces are no longer compared (that's where most wrong or missed matches came
  from); new samples must be sharp and facing the camera too.
* **"Do you know who I am?"**: the brain takes a fresh look and puts the face and the voice together (`who_is_here`),
  and never guesses a name.

### The people it knows: their own memories, and chatting

Everyone on **Who's who** (dashboard → Profile) is someone LittleBot knows: the family and regular visitors, such
as a nephew or niece who comes over often (`littlebot/assistant/people.py`). Tick **A child who talks to
LittleBot** for a child (not for the little one of the profile, who doesn't talk yet). From a shell:
`.venv/bin/python scripts/add_person.py Sam "Ali's nephew" --child`.

* **Who it is**: by voice or face as above, or by saying so. "I'm Sam" from someone on the list counts at once,
  also with voice recognition off, and it holds for the chat. (If LittleBot knows Sam's voice and this isn't it, it asks:
  "Are you the Sam I know?") A bare "Sam" in answer to "who's this?" works too
  (the brain's `talking_with` tool). A child's voice it can't put a name to is asked who it is, once.
* **Their own memories**: after a chat in which it recognised someone, one small model request reads who said what
  and keeps what is worth remembering about the people on the list: lasting facts (age, school or daycare,
  friends, favourite things) and what is going on in their life (a football game on Saturday, a loose tooth).
  Each is a memory about that person in the Memory skill, on the robot. The next time they talk, the brain is
  told what it remembers about them and when it was said ("3 days ago"), so it can ask how the game went.
  Dashboard → Assistant → "What LittleBot remembers" lists every memory with a **Forget** button. They go with the
  person: somebody deleted on Who's who takes them along, and with a new name they are about the new name.
  `people_memories: false` switches the keeping off (it then only keeps what it is asked to remember).
* **Just chatting**: when someone it knows is only talking with it, not asking for something, it answers and then
  asks one easy question to keep the chat going: about their day, school or daycare, friends, or something it
  remembers. With a child it does this every time they are just talking, and it waits 15 s for their answer
  (10 s for a grown-up); with a grown-up only when they are clearly in the mood to chat. After a request or a
  factual question it still just answers.
* **After a while away**: the first turns of a chat say when they last talked ("a week ago"), so it asks how they
  have been.

Privacy: nothing is kept from a chat in which nobody was recognised. The words go through the same scrub as any
question (phone numbers, addresses, long numbers taken out) and the request obeys offline mode, the cloud switch,
the minimum age and the daily cap. The model is told never to keep addresses, phone numbers, passwords, health or
money worries, or anything said in confidence. Children are asked about their day, never for a full name, an
address or where their school is.

## Skills (both pipelines)

`littlebot/skills`: each skill adds tools and a note to the brain, and GPT-Live's hand-offs get the same tools.

| Skill | Say | Notes |
|---|---|---|
| Ideas | "What can you do?", "What can I ask you?" | answered at once, with a card of six things to ask: only what is set up on this robot, others every time. Tap one and it is asked; one that would leave something behind (a reminder, a message) isn't done by a tap, LittleBot says how to say it (`littlebot/assistant/ideas.py`) |
| Memory | "Remember that my sister's birthday is May 3rd", "What do you know about me?", "Forget my sister's birthday" | facts kept on the robot (SQLite); the recent ones go with every question |
| Reminders & alarms | "Remind me at 6 to call mom", "Wake me at 7 on weekdays", "Snooze", "What are my reminders?" | announced by voice with a card, even outside a conversation |
| Calendar | "What's on today?", "When is the dentist?", "Add the dentist on Tuesday at 3", "Move it to 4", "Cancel it", "What's on Sara's calendar?" | Google Calendar or a secret iCal address (read only), the family's and each grown-up's own: whoever is talking (voice or face) gets theirs and the family's. Set up on the dashboard (Assistant → Calendars and phones) or `scripts/setup_calendar.py [--person NAME]`: [CALENDAR.md](CALENDAR.md) |
| Heads-ups | (by itself) "Heads up, Ali: Dentist at 3 pm, in 30 minutes", "Heads up: rain is likely around 3 pm"; "stop telling me about the weather" | quiet hours 9:30 pm to 7 am; also to the phone of whoever the event is for, with ntfy (dashboard, or `scripts/setup_phone.py [--person NAME]`), and "send the list to my phone" |
| Doorbell & cameras | (by itself) "Someone's at the front door.", "A package was left at the front door."; "Who was at the door?", "Stop telling me about motion" | a phone (Android: MacroDroid or Home Assistant's app) or Home Assistant calls a secret address on the robot; the alert has no video (see the door camera): [DOORBELL.md](DOORBELL.md) |
| Door camera (Aosu) | "Show me the front door", "Switch to the doorbell camera", "Close the door camera"; and by itself on a ring | the Aosu app's live view, opened on the paired Android phone that has it and mirrored full screen; off until switched on on the dashboard; that phone needs no screen lock: [DOORBELL.md](DOORBELL.md#the-door-camera-on-littlebots-screen) |
| Find my phone | "Find my phone", "Ring Sara's phone", "Where's my iPad?", "Found it" | an iPhone rings through Apple's Find My, on silent too, once `scripts/setup_find_my.py` signed in; any phone with the ntfy app gets a loud alert; Google's Find Hub can't be reached by a program ([FIND_PHONE.md](FIND_PHONE.md)) |
| Phone mirroring | "Mirror my iPhone", "Show my Android phone on your screen", "Stop mirroring" | an iPhone by AirPlay (pick LittleBot under Screen Mirroring) or a paired Android phone by scrcpy over Wi-Fi; only while asked for. Install with `scripts/setup_mirroring.sh`, pair Android phones on the dashboard (Assistant → Phone mirroring): [MIRRORING.md](MIRRORING.md) |
| Home cameras | "Show me the garage camera", "What's happening outside?", "Close the camera" | a home camera's live picture (RTSP, straight from the camera on the home network) full screen; closes by itself after 10 minutes. Add one with `.venv/bin/python scripts/setup_camera.py`: [HOME_CAMERAS.md](HOME_CAMERAS.md) |
| Baby camera | "Show the baby camera", "Let me see the nursery", "Close the camera" | the Nanit camera's live picture full screen, with sound, through an unofficial bridge on the robot; closes by itself after 30 minutes. Set up once with `bash ~/LittleBot/scripts/setup_nanit.sh` (you sign in to Nanit there): [NANIT.md](NANIT.md) |
| WhatsApp calls | "Call Dad", "Video call Mum on WhatsApp", "Voice call Dad", "Open WhatsApp", "Answer on WhatsApp", "Hang up" | a video (or voice) call through WhatsApp Web on the robot's screen, on your own WhatsApp (linked once with a QR code). Only people on your list (dashboard: Assistant → WhatsApp calls), only a grown-up. Your chats stay hidden behind LittleBot's cover. The robot doesn't ring by itself, and WhatsApp is shut down when the call ends. Not tried on the robot yet: [CALLS.md](CALLS.md) |
| Photos & videos | "Take a picture", "Record this", "Stop recording", "Show me my photos", "Send it to my phone" | a 3-2-1 countdown on the screen, then the photo; a recording runs until "Hey LittleBot, stop recording" (10 minutes at most) with a red REC sign on the face. Kept on the robot only; sent to a phone as a link (a notification, or a QR code on the screen) that opens over the home Wi-Fi. Dashboard: Photos page: [PHOTOS.md](PHOTOS.md) |
| Lists | "Add milk and eggs to the shopping list", "What's on my to-do list?", "Take milk off" | tap an item on the card to tick it off |
| Messages | "Tell Amara her lunch is in the fridge", "Let Dad know I'll be late", "Any messages for me?", "Did Amara get my message?" | kept on the robot; given once, the next time that person talks to it (recognised by voice or face, or they say who they are); `skills.messages` |
| Baby log | "She just had 4 ounces", "Dirty diaper", "He's down for a nap", "She's awake", "When did she last eat?", "How many diapers today?", "That was wrong" | feeds, diapers, sleep, medicine and notes, kept on the robot 60 days; the last feed, diaper and sleep go with every question, so "when did she last eat?" is instant. Logging only, never dose advice; `skills.baby_log` |
| Personality | "Be more concise", "Be witty", "Go back to normal" | warm, witty, calm, concise, playful |
| Briefing & news | "Good morning", "What's my day?", "What's the news?" | weather, the calendar, reminders, lists, headlines (CBC, BBC) |
| Smart home | "Turn off the kitchen lights", "Set the thermostat to 21" | Home Assistant: `skills.home_assistant_url` + `scripts/set_key.py home_assistant` |
| Traffic | "What's the traffic like to work?", "How long to get to the airport?", "What's the traffic from work to daycare?" | the driving time right now, the delay against a usual day and the main road, with a card. Needs one key: TomTom's (free, no card) or Google Maps' (a card on file). Save home and work on the dashboard (Settings → Traffic). With no key the map opens on the screen instead: [TRAFFIC.md](TRAFFIC.md) |
| Routines | "When I say good night, turn off the lights and set an alarm for 7" | then "Good night" runs it (your own routine comes before LittleBot's goodbye) |
| Sleep | "Good night", "Go to sleep" | it says good night and falls asleep; "Hey LittleBot", an alarm or somebody who comes in wakes it. With the baby camera, a door camera or a mirrored phone on the screen "good night" leaves that on; "go to sleep" closes it |
| Music | "Play some jazz", "Play my liked songs", "Next song", "What's playing?", "Play it on YouTube" | Spotify by default once it is set up ([SPOTIFY.md](SPOTIFY.md): Premium, `scripts/setup_spotify.sh` for the robot's speaker (Spotify Soloist, with a Soloist API key; it replaced librespot), Connect on the dashboard), with a now-playing card; else YouTube audio with a now-playing screen |
| Translator | "Translate to Urdu", "Be my interpreter for Spanish", "Stop translating" | |
| Voice games | "Let's play trivia", "Hangman", "20 questions", "Tell me a riddle", "Would you rather" | answers judged instantly on the robot; scores kept |

## Screen

The brain shows a card when seeing helps (weather, a definition, steps, a recipe, a list, maths, a timer, a
note, today at a glance). If it answers with facts but forgets the card, a short second request makes the card
from what it said, while it is still talking (`card_backup`). A card the brain sends in an odd shape is still
shown: if it can't be made as sent, its text is shown as a facts card (only the safety rules, or a card with no
text at all, keep one off the screen). Double-tap the face for **today at a glance**
(time, weather, what's coming up); a third tap right after it is a child drumming on the face, and opens nothing. The dashboard's Assistant page can send a note to the screen or have LittleBot say something (intercom).

## Measuring

Each answer logs one line (numbers and labels only, never the words):

```
assistant turn: by=brain stt=deepgram first_text_ms=480 first_audio_ms=690 total_ms=2210 tools=get_weather tts=cartesia model=claude-haiku-5-5
```

`first_audio_ms` is from the end of your turn to the first sound. To see them:

```
ssh alisial3@littlebot.local "grep -a assistant.turn ~/LittleBot/data/logs/littlebot.log | tail -20"
```

### It hears its name, then nothing

A session that listened and ended without a turn (`session ended (no words after the wake word) ... 0 turn(s)`)
logs one more line. Numbers and labels only, never a word or a sound:

```
assistant no turn: stt=assemblyai listened_s=6.4 carry_s=0.9 carry_peak=0.31 carry_rms=0.041 mic_s=6.5 mic_peak=1.00 mic_rms=0.212 clipped_pct=3.1 voice_s=5.2 quiet_ms=180 gain=1.0 gated_s=0.0 lost_ms=0 gap_ms=40 waiting_s=0.0 starts=0 partials=0 wake_only=0 ends=0 empty_ends=0 errors=- stt_packets=74 stt_messages=2 stt_begin=1 stt_speech_started=0 stt_turn_messages=0 stt_with_words=0 stt_turn_ends=0 stt_errors=0 stt_heard_s=7.4
```

```
ssh alisial3@littlebot.local "grep -a 'assistant no turn' ~/LittleBot/data/logs/littlebot.log | tail -5"
```

Levels are of full scale (1.0). A quiet room is about 0.002, a voice near the robot 0.05 to 0.3.

| Field | Meaning |
|---|---|
| `listened_s` | how long it listened |
| `carry_s`, `carry_peak`, `carry_rms` | what was said with the wake word, as sent first: seconds, loudest sample, level |
| `mic_s` | seconds of microphone sent to speech-to-text. It should be about `listened_s` |
| `mic_peak`, `mic_rms` | the loudest sample and the level of all of it |
| `clipped_pct` | share of its samples at full scale |
| `voice_s` | seconds louder than a quiet room (0.01) |
| `quiet_ms` | how long before the end it was last that loud (-1: never) |
| `gain` | `audio.input_gain` (the microphone is multiplied by it) |
| `gated_s` | microphone silenced because LittleBot's own sound was playing |
| `lost_ms`, `gap_ms` | microphone dropped because it was not read in time; the longest wait for a frame (20 ms is normal) |
| `waiting_s` | microphone that speech-to-text never took (it was not open) |
| `starts`, `partials`, `ends` | what speech-to-text told the session: turns started, words so far, turns ended with words |
| `wake_only`, `empty_ends` | events whose words were only "Hey LittleBot"; turns ended with no words |
| `errors` | speech-to-text failures in the session (`assemblyai:closed`), or `-` |
| `stt_*` | AssemblyAI's own counts: audio packets sent (100 ms each), messages back, `Begin`, `SpeechStarted`, `Turn` messages, those with words, those that ended a turn, errors, and the seconds of audio it says it got |

How to read it:

| What you see | What happened |
|---|---|
| `mic_s` far under `listened_s`, or `lost_ms` / `gap_ms` / `waiting_s` large | the sound did not reach speech-to-text: the robot was too busy to read the microphone, or the microphone stalled |
| `mic_rms` under 0.003 and `voice_s` near 0 | the microphone was silent: nobody spoke, or it is muted or dead (`gated_s` large: LittleBot's own sound shut it) |
| `voice_s` above 0 but `mic_rms` under 0.01 | very quiet: far away, or the echo canceller holds the microphone down |
| `mic_peak=1.00` and `clipped_pct` above 1 | clipped: the microphone (or `gain`) is too loud, or a loud noise is on it |
| `voice_s` near `mic_s` with nobody talking | a steady noise at the microphone (a motor, a fan) |
| `stt_packets` fits `mic_s`, `stt_speech_started=0`, `stt_turn_messages=0` | speech-to-text got the sound and heard no speech in it |
| `stt_begin=0` | AssemblyAI never started its session |
| `partials` above 0, `ends=0` | words came but the turn never ended |
| `stt_with_words` above `partials` + `ends` + `wake_only` | the words came only as it closed: you were still talking when it gave up. Raise `first_words_seconds` |
| `wake_only` above 0 and nothing else | it heard "Hey LittleBot" and nothing after it |
| `quiet_ms` small | something was still loud when it ended |
| `errors` not `-` | speech-to-text failed; the warning lines above it say how |

### You say "stop" while it talks, and it talks on

First look which ears it used. The log says so at the start of every conversation:

```bash
ssh alisial3@littlebot.local "grep -a -E 'live audio: mic |own ears|live voice: (interrupted|false alarm|heard )|hearing test' ~/LittleBot/data/logs/littlebot.log | tail -30"
```

* `own ears: people are heard while it talks, and can stop it`: do the hearing test (dashboard → **Audio & devices**). It
  says how loud you are next to its own voice and what would help. What the lines mean:
  [EARS.md](EARS.md#what-the-journal-says).
* Anything else, or `LittleBot's own ears could not start`: it went the way before, and the rest of this section is about that.

#### The way before (`audio.ears: off`)

While its voice plays, the microphone is shut to speech-to-text. Only two things open it
(`littlebot/chatgpt/live_audio.py`, details in [CHATGPT.md](CHATGPT.md#barge-in-echo-cancelling)):

* **Talking over it.** 0.3 s of voiced speech from the one it is answering, each 20 ms frame louder than all of:
  0.008, the room's noise plus 10 dB, and what is left of its own voice plus 8 dB. Not in the first second of an
  answer after a silence.
* **A stop word** ("stop", "stop talking", "wait", "be quiet" ...), found on the robot by Vosk. It needs only 3
  such loud frames (60 ms), but Vosk finds it up to a second after you said it.

Then the voice fades out in 50 ms. What was already handed to the sound card still plays (`out_delay_ms` below).
Your words go to speech-to-text from just before you started. A stop word ends the conversation at once. Other
words cut the answer when speech-to-text has the first of them. No words within 0.8 s (2.5 s if you went on making
sound): a false alarm, and the voice carries on.

**A noisy microphone blocks it.** A frame must be 10 dB over the room's noise. With the Pi's fan running next to
the microphone (about 0.02 after echo cancelling) that is 0.066: a voice from across the room never makes a loud
frame, so neither of the two reacts, and it talks to the end of its answer. `floor` and `mic_peak` below show it.

One line of numbers at each step, never a sound or a word you said (a stop word is named: it is one of a fixed
list):

```
live voice: barge-in taken: by=speech speech_ms=299 loud=15 in_band=15 above=0 pitch_hz=123 peak=0.103 threshold=0.033 echo_ref=0.158 coupling=0.084 floor=0.002 queued_ms=420
live voice: barge-in speaker quiet: cut=cut-in after_ms=139 after_first_sound_ms=439 out_delay_ms=60 fade_ms=50
live voice: barge-in not taken: why=short speech_ms=159 loud=8 in_band=8 above=0 pitch_hz=122 peak=0.107 threshold=0.033 echo_ref=0.158 coupling=0.084 floor=0.002 measured_ms=580
live voice: barge-in stop word not taken: why=no_sound late_ms=640 sure=0.86 measured_ms=1400 threshold=0.035 coupling=0.086 sounds_lately=0
live voice: barge-in watch: voice_s=5.3 guard_s=1.3 measured_s=1.9 coupling=0.059 floor=0.002 threshold_avg=0.033 threshold_max=0.035 mic_avg=0.031 mic_peak=0.107 clipped_pct=0.0 over_ms=1160 taken=0 false_alarms=0 stop_heard=1 stop_taken=0 not_taken=high_pitch:1,short:1
```

After a "stop" it ignored, on your computer (the log has binary bytes in it, so `grep -a`):

```bash
ssh alisial3@littlebot.local "grep -a -E 'live voice: (barge-in|false alarm|heard |they said|someone talked|ChatGPT heard)|live audio: mic |assistant: (interrupted|their turn ended|that turn was its own|[0-9]+ words from someone else|told to stop|session ended|.[a-z ]+.: (stopped|quiet now))' ~/LittleBot/data/logs/littlebot.log | tail -60"
```

| Line | When | What it says |
|---|---|---|
| `barge-in watch` | 2 s after its voice went quiet, and as the conversation ends | the microphone while it talked: `voice_s` it talked, of that `guard_s` in which nothing can cut in; `floor` the room's noise; `coupling` what is left of its voice at the microphone (per unit played); `threshold_avg` / `threshold_max` what a frame had to reach; `mic_avg` / `mic_peak` what it did reach; `over_ms` how long it was over; `clipped_pct`; then what came of it |
| `barge-in not taken` | a sound over the voice ended (the first 30 of a conversation) | `why`: `short` (under 0.3 s), `no_pitch` (a noise), `high_pitch` / `other_pitch` (not the voice it listens for), `few_voiced`, `child_by_voice` / `other_voice` (voice recognition), `not_measured` (its echo was not measured yet), `own_voice` (it followed the pitch of what the speaker had just played: `own` of `own_of` voiced frames, `own_lag_ms` later) |
| `barge-in taken` | the voice stops for you | `by=speech`, `by=raised_voice` or `by=stop_word`; `speech_ms` from your first loud frame; `queued_ms` of voice that was waiting to play; `own` of `own_of` voiced frames were at the pitch the speaker had just played (few: a person) |
| `barge-in speaker quiet` | the speaker has nothing more of the voice | `after_ms` from the cut to silence: the 50 ms fade plus `out_delay_ms`, what PortAudio had already taken. PipeWire's echo canceller and the USB speaker add their own delay on top, which LittleBot cannot see. `cut` is `cut-in`, `dropped` (an answer cut by your next turn) or `muted` |
| `barge-in stop word not taken` | Vosk heard a stop word and nothing loud went with it | `why=no_sound`: no 3 loud frames near it (your voice was under `threshold`, or it was the voice's own word); `late_ms`: how long Vosk took |
| `barge-in echo measured late` | once | the echo could not be measured for 2 s (every frame was loud); it was then taken from the loudest 0.3 s |

How to read it:

| What you see | What happened |
|---|---|
| no `taken` and no `not taken`, `mic_peak` under `threshold_avg` | your voice never got over what a frame must reach. `floor` near `threshold_avg` / 3.2: the room's noise sets it (a fan, a motor): quieter room, or come closer. `coupling` x the speaker's level sets it: lower the volume |
| `not taken: why=short` | it heard you, for under 0.3 s. A stop word should have caught it: look for `heard 'stop'` lines |
| `not taken: why=high_pitch` (or `other_pitch`) with your own voice | echo cancelling took the low part off your voice while it talked. A stop word still works, unless it reads above 400 Hz and Vosk is under 0.9 sure of it (`heard 'stop', but it sounded like a child or its own voice`) |
| `stop_heard=0` although you said "stop" | Vosk did not find the word in what the microphone gave it (noise, or your voice mostly cancelled) |
| `taken`, then `false alarm (...)` | it stopped for you, and no words came from speech-to-text in time. `quiet as soon as the voice stopped`: what you said ended within half a second of the cut |
| `taken`, a long `after_ms` | the voice went on that long after it had decided: the sound card's buffer (`out_delay_ms`) |
| `assistant: N words from someone else while it answers ...; left out` | speech-to-text heard a turn, and it was not the voice that asked. A turn that only says stop or wait is never left out |
| `guard_s` close to `voice_s` | short answers: nothing cuts in during the first second of voice after a silence, nor in the next 0.3 s of the first answer |

## Settings (`assistant:` in config/local.yaml, `littlebot/core/config.py` AssistantConfig)

| Key | Default | Meaning |
|---|---|---|
| `pipeline` | `auto` | see above |
| `stt` | `[assemblyai, elevenlabs, vosk]` | speech-to-text, first that works (docs/ASSISTANT_SPEECH.md) |
| `tts` | `[cartesia, elevenlabs, openai, local]` | voice, first that works; a voice that fails before a sentence starts hands it to the next |
| `cartesia_voice` / `elevenlabs_voice` / `openai_tts_voice` | Tessa / Jessica / coral | the voice |
| `cartesia_speed` | `1.0` | 0.6-1.5 (1.0 normal; 0.9 is a little slower) |
| `cartesia_emotion` | `calm` | the voice's emotion when a sentence has no mood; tagged sentences get a gentle matching one ([happy] → content, [sad] → sympathetic, [excited] → happy) |
| `cartesia_concurrency` | `1` | Cartesia requests open at once (the free plan allows 2: one is kept spare for a sentence just cut off). The next sentence is made while one plays, so there's no gap |
| `pronunciations` | `{Genghis: Jenghis}` | words the voice says wrong, respelled for it (whole words, any case); add your own, e.g. a name |
| `follow_up_seconds` | `8` | listening after an answer without the wake word (0: one question per wake word) |
| `first_words_seconds` | `7` | after the wake word it waits this long for your first words, counted from when it starts to listen |
| `deep_model` | `claude-sonnet-5-5` | think_harder's model (null: off) |
| `max_requests_per_day` | `1000` | the brain's daily brake (answers and backup cards); 0 = no cap |
| `barge_in` | `true` | talk over LittleBot to interrupt it |
| `interrupt` | `talk` | what interrupts it: `talk` (somebody talking), `words` (once speech-to-text has their words) or `stop_word` |
| `listen_to` | `starter` | whose words count: `starter` (whoever said "Hey LittleBot", see "One person at a time"), `family` (the same, but only people on Who's who, with voice recognition on) or `anyone` |
| `interrupt_voices` | `starter` | whose voice can talk over it: `starter` (the one it is talking with), `family` or `anyone` |
| `ask_names` | `true` | somebody it has never heard before gets their answer, then it asks for their name to remember their voice (only with voice recognition on) |
| `end_of_turn_ms` | `650` | without Deepgram: quiet this long ends your turn (shorter after a full sentence, longer after "and", "um") |
| `first_speaker` | `true` | with `listen_to: anyone`: whoever spoke first is answered (see "When everybody is heard") |
| `floor_level_db` | `12` | their voice: as loud as it was give or take this; people further away are someone else |
| `busy_end_of_turn_ms` | `800` | busy room: their turn ends this long after their own voice stopped (x1.4 for a child) |
| `people_memories` | `true` | after a chat with someone it recognised, keep what it learned about the people it knows (see "The people it knows") |
| `history_turns` / `history_minutes` | `12` / `15` | earlier exchanges sent with each question (RAM only) |
| `expressions` | `true` | the face follows the brain's mood tags |
| `card_backup` | `true` | an answer with facts said without a card gets one made from its words (a cheap Haiku call, no wait) |
| `log_timings` | `true` | the "assistant turn:" line |

Change one with `scripts/set_config.py`, e.g.
`ssh alisial3@littlebot.local "cd ~/LittleBot && .venv/bin/python scripts/set_config.py assistant.follow_up_seconds 10"`.

## Troubleshooting

| Log line | Meaning |
|---|---|
| `assistant: voice pipeline GPT-Live (auto: GPT-Live until DEEPGRAM_API_KEY ... are set)` | add the keys, or set `assistant.pipeline cascade` |
| `assistant: speech-to-text deepgram didn't open (auth)` | the Deepgram key was refused: the next speech-to-text took over |
| `assistant: microphone littlebot_ec_mic, speaker littlebot_ec_speaker, volume 100%` but nothing is heard | the echo canceller plays on another output: LittleBot moves it back by itself (`audio: the echo canceller plays on ...: moved it back`); by hand: `.venv/bin/python -m littlebot.audio.ec_route --fix` (docs/TROUBLESHOOTING.md, "No sound") |
| `assistant tts: cartesia is busy; asking again` | Cartesia refused a request (too many at once): it is asked again half a second later, so the voice stays the same |
| `assistant tts: cartesia failed (rate_limit); trying the next voice` | still busy: the next voice (OpenAI's, a different one) says that sentence, and Cartesia rests 15 s |
| `assistant: no voice for a sentence (...)` | every voice failed for one sentence (it was skipped) |
| `assistant: the brain failed (timeout)` | no answer in time: LittleBot says sorry; check the internet |
| `assistant: no speech-to-text is available; GPT-Live answers instead` | no key, no OpenAI key and no Vosk model |
| `assistant: session ended (no words after the wake word) ... 0 turn(s)` although you spoke | read the `assistant no turn:` line after it (above, "It hears its name, then nothing") |
| it talks on after "stop" | the hearing test on the dashboard; above, "You say "stop" while it talks, and it talks on" |
| `assistant: worrying words heard (category=...)` | the parents were alerted on the dashboard; the brain was told it may be an emergency |
| `assistant: removed personal info before thinking: phone,email` | what kinds were taken out before the cloud (never the words) |
| `assistant: the brain was not asked (too_young)` | the child is under `ai.min_age_months_for_cloud` |
| `assistant: the brain's daily cap (1000 requests) is reached` | raise `assistant.max_requests_per_day`, or wait until tomorrow (4 am) |
| `config: ignoring settings of the old push-to-talk voice ...` | `config/local.yaml` still has the old `ai.*` keys: harmless; remove them with `scripts/set_config.py --unset` |

Code: `littlebot/assistant/` (service, session, agent, care, sentences, intents, voice_out, tts/, stt/),
`littlebot/skills/`, `littlebot/games/voice/`. Tests: `tests/assistant/`, `tests/skills/`.
