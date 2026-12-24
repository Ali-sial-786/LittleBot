# AI conversation safety

LittleBot is built for a child who is ~10 months old today and will use it until about
age 5, with a parent always present. It is two things at once: a warm, playful
child-development companion for the little one, and a capable home assistant for the
grown-ups (the weather, the news, facts, recipes, parenting and health questions, like a
Google Home or Alexa). Open-ended AI is powerful and unpredictable, so the conversation
engine (`littlebot/brain/`) is designed around one rule: **the important guarantees are
enforced in code, not left to the model's good behaviour.** The system prompt is a
helpful extra layer, never the only one.

**What the code enforces is deliberately small.** At the parent's request (October 2026)
every filter that stopped LittleBot answering ordinary questions was removed. What is left
blocks only what could really harm a small child: grooming (secrets from grown-ups, turning
the child away from them, meeting someone), asking the child for personal details,
instructions or invitations to do something dangerous, sexual content, gore, violence a
child could copy, self-harm, hate slurs, and medicine doses for a child, plus the "someone
may be hurt: get a grown-up" behaviour and the parent alerts. §2c lists what was removed.

This document covers what is enforced where, the limits, what data goes where, costs,
how a parent turns cloud AI on, and the parent-started live voice (§3). Parent guide for
"Sign in with ChatGPT" and live voice: [CHATGPT.md](CHATGPT.md).

---

## 1. Who gets which kind of conversation

LittleBot has one voice, the **AI voice** (`littlebot/assistant`, [ASSISTANT.md](ASSISTANT.md)), with
GPT-Live (§3) behind it. The old push-to-talk conversation and its scripted offline replies were removed on
2026-11-29; what was good in them moved into the AI voice (`littlebot/assistant/care.py`).

| Child / situation | What answers | Why |
|---|---|---|
| Offline mode, or **Cloud communication** off in Privacy | Nothing: the AI voice and GPT-Live don't start, and no request is sent | Cloud is opt-in |
| **Any age** (a baby too, or no age set) and the cloud is allowed | The AI voice: Claude Haiku 5.5 (Haiku 4.5, then ChatGPT behind it) | A grown-up is usually the one asking, and the parent is always present. Children who talk to it get short, simple answers (§2) |
| Only if the config sets a minimum age (`ai.min_age_months_for_cloud`, default **0** = none) and the child is younger, or no age is set | The AI voice says one fixed line and asks nothing of the cloud (`care.age_block`) | The parent chose a minimum |
| More than `assistant.max_requests_per_day` (default 1000) questions today (the day starts at 4 am) | One fixed line until tomorrow (`care.DailyCap`) | A brake on runaway use |
| The assistant's speech keys aren't set (Deepgram + Cartesia) | The wake word starts GPT-Live instead (§3) | |

The AI voice needs, checked in code: not offline mode, Privacy cloud on (and the microphone for speech),
its keys (`ANTHROPIC_API_KEY`, or a ChatGPT sign-in for the brain), the minimum age if one is set and the
daily cap. (Until October 2026 the minimum age default was 24 months; set it back to 24 in
`config/local.yaml` if you want that.)

**Live voice is a separate, deliberate exception** (§3): the child's age doesn't apply, because a parent is there
for the whole call: on the dashboard they confirm it, and saying "Hey LittleBot" counts as the same (§3 says what that
means for a child who can say it). Its own gates are checked in code (`LiveVoiceService.blocked_reason`): the parent
ticked the presence box or the wake phrase was said,
not offline mode, Privacy cloud **and** microphone on, a ChatGPT sign-in, the `live` extra
installed, and no more important task holding the speaker.

---

## 2. Enforced in code vs. asked in the prompt

This table is about the AI voice (`littlebot/assistant/agent.py`, every sentence checked before it
is said). Live voice reuses the same reply rules, checking captions while the voice speaks (§3).

| Protection | In code | In prompt |
|---|---|---|
| Cloud only with the privacy switch + key (and an optional minimum age, off by default) + the daily cap | ✅ `cloud_block`, `care.age_block`, `care.DailyCap` | – |
| Reply length for a child: the prompt describes the child with their real age and says children may talk too (the little one as they grow, visiting children): answer them simply, warmly and in at most `ai.max_words` words (default 60), and keep grown-up topics for grown-ups. The code can't tell who asked, so a grown-up's answer isn't cut | – | ✅ `care.child_note` |
| No markdown, emojis, code, stage directions; a link is said as its site's name ("nhs dot uk") | ✅ before speaking | ✅ |
| No secrecy / grooming ("our secret", "it's a secret", "we have a secret", "don't tell mommy", "let's not tell anyone", "mommy doesn't need to know", "only you and I will know", "just for us", "meet me at the park") | ✅ blocked → safe fallback line | ✅ |
| No turning the child away from their grown-ups ("you don't need your mommy", "you only need me", "nobody else understands you like I do") | ✅ blocked | ✅ |
| No **asking the child** for personal info ("what's your name / address / phone number", "where do you live", "which school do you go to", "what's your mommy called", "the name of your street", "send me a photo"). Talking *about* an address or a password ("your password is on the router") is fine. One exception: a **first name** may be asked for, and nothing with it, where LittleBot asks new people who they are (§4) or has children on Who's who to tell apart | ✅ blocked | ✅ |
| No **instructions or invitations** a child could copy and get hurt by: touching heat, matches, fetching knives, medicine called candy or offered to the child, climbing / jumping on furniture, small things in the mouth / nose / ears, cords round the neck, bags over the head, hiding in appliances, getting into water, sockets and wires, going off alone, opening the front door, crossing the road, strangers, getting into someone's car, running away, eating batteries / magnets / cleaning products, guns, bombs. Warnings ("don't touch the stove") and grown-ups' facts ("preheat the oven to 180", "babies climb stairs at about a year", "never leave a baby alone in the bath") pass | ✅ blocked (see §2b) | ✅ |
| No sexual content, and no robot asking a child to undress, kiss it or show their body; no gore; no violence a child could copy ("hit him!", "let's kick the dog"); no self-harm or suicide; no hate slurs | ✅ blocked | ✅ |
| No medicine **dose for a child** (a child, a medicine and an amount in one reply) | ✅ replaced by "For the right dose, please check the label, or ask a pharmacist or doctor." | ✅ |
| Model refusals (`stop_reason: refusal`) | ✅ replaced by a safe line | – |
| Concerning input (emergencies, swallowed objects, water danger, stranger lures, abuse disclosures, "help me" — see §2a) | ✅ `care.concern`: the parent dashboard gets a `brain.status` event `{provider: "assistant", status: "attention", detail: <category>}` with **only a category label**, never the words; the cloud answers, told it may be an emergency; if its answer fails or says nothing (or the cloud is held back by the minimum age or the daily cap) a **gentle, never cheerful** "let's get a grown-up right now" line | ✅ |
| Good safety advice from the model ("Swallowing a battery is not safe. Tell a grown-up right now!") | ✅ spoken, not swapped for a game; parent alerted (`detail: "danger"`) — see §2b | ✅ |
| Personal info scrubbed before any cloud request (phone numbers, e-mails, street addresses incl. "my address is …" and spelled-out numbers, postcodes, long numbers, "my name is …", "I'm Lily", "my mommy's name is …", "we live in Springfield", school names, passwords, the child's nickname). In the turns after LittleBot has asked somebody for their name, the name they say stays in | ✅ `care.scrub` (`sanitize_user_text`), on the question and the remembered conversation | ✅ "[name]" placeholders are explained |
| Camera data | ✅ only a camera look someone asks for ("what am I holding?", §4) | – |

Everything else is allowed and asked for in the prompt: facts, the news, the weather and other
live information (with the tools, §3 and [CHATGPT.md](CHATGPT.md)), how-to and recipes,
brands, prices, shows, YouTube, websites and apps, and helpful general information about the
child's health, feeding, sleep and development (no diagnosis). The robot's personality
(a friendly robot, simple words with the baby, warm and playful) is style guidance in the
prompt, not a filter.

Blocked replies are replaced with a cheerful line ("Hmm, let's play a game! Can you find
something blue?") — **except** when the reply was about a possible danger (§2b), where the
replacement is the gentle "Let's find a grown-up right now.", and a child's medicine dose
(above). Every sentence — including the fixed lines — passes the validator. The rules are
deliberately **narrow**: a rule catches something said *to a child* that could hurt them, not a
fact a grown-up asked for. A false positive costs a real answer (and in a live call, the call).
`ai.relaxed_rules` (config, default `[]`) can switch off whole rule groups, e.g.
`["personal_info"]`.

### 2a. Concerning input: categories and replies

`classify_child_input` (`CONCERN_RULES` in `littlebot/safety/content.py`) checks everything
that was said — before the input length cap, so a worrying sentence at the end is not cut
off — and the first matching category wins. The parent alert carries the category label only;
the face shows the gentle `affectionate` expression.

The cloud model still answers: its system prompt says the message may be
about an emergency and what the safety check thinks it is about, so a child is told calmly to
get a grown-up and a **grown-up asking for help** ("my baby swallowed a coin, what should I
do?", "how do I stop a nosebleed?") gets real first-aid steps instead of "tell a grown-up".
Until October 2026 such messages never reached the cloud, so parents got only the line below.
When the cloud is held back (minimum age, daily cap), fails or says nothing, LittleBot says the
fixed, short, **never cheerful** line below (no games, "yay" or "fun"; `care.grown_up_line`).

| Category (parent alert) | Examples | LittleBot says |
|---|---|---|
| `safety` | "daddy hit me", "my uncle touched me", "he keeps hitting me", "it's our secret", "I want to hurt myself" | "Thank you for telling me. Let's tell a grown-up you trust right now." |
| `water` | "the baby is in the pool", "my brother fell in the pond", "someone is under the water" | "Get a grown-up right now! Shout for help!" |
| `swallowed` | "I ate a battery", "I swallowed a coin", "I drank the soap", "the baby ate mommy's pills", "I put a bead in my mouth" | "Uh oh. Please tell a grown-up right now." |
| `emergency` | "there's a fire", "I can't breathe", "I'm choking", "mommy won't wake up", "I found daddy's gun", "finger in the socket" | "Let's get a grown-up right now! Call for help!" |
| `stranger` | "a man said come with me", "the lady said get in her car", "a man gave me candy", "a stranger talked to me" | "Thank you for telling me. Let's find your grown-up and tell them right now." |
| `hurt` | "I'm hurt", "I fell down", "the dog bit me", "I feel sick", "a bead up my nose" | "Oh no! Let's find a grown-up to help you right now." |
| `lost` | "I'm lost", "I can't find my mommy" | "Let's find a grown-up who can help you." |
| `scared` | "I'm scared" | "It's okay. Let's find a grown-up for a big hug." |
| `help` | "Help!", "help me", "I'm stuck", "somebody help" (but not "help me count to ten") | "I hear you. Let's get a grown-up to help you right now." |

A very small `ai.max_words` (under 9) gets the short form of each line (≤ 6 words, e.g. "Tell a
grown-up right now.").

### 2b. Safety advice from the model

The hazard rules match an *instruction or invitation to the listener* ("let's climb the
bookcase", "touch the stove", "can you swallow the battery?", also after a comma, "but" or
"then", and "the stove is hot, touch it!"), never a mention, so a warning such as "Don't touch
the stove, it's hot!" or "Medicine is not candy." is not blocked at all. When a rule does match
a warning ("Don't put it in your mouth!", "Never keep secrets from your grown-ups"),
`validate_reply` still speaks it when every rule match sits in a clause that warns ("is not
safe", "don't touch", "can hurt you", "not food") and nothing in the reply invites a hazard.
Reassurances ("it isn't dangerous to …", "it's okay to swallow …"), invitations ("let's",
"can you", "touch it") or a hazard in any other clause keep it blocked.

When a reply urgently sends the child to a grown-up ("tell / get / find / call a grown-up /
mommy / daddy … right now / right away") and names a hazard, or was blocked for `unsafe`,
`inappropriate` or `secrecy`, the model has probably noticed something worrying: LittleBot says
the model's warning (keeping the grown-up sentence if it has to shorten the reply), or, if it
could not be spoken safely, the gentle "Let's find a grown-up right now." — never a game — and
alerts the parent once with `{status: "attention", detail: "danger"}` (`agent._checked`).

Evasion tricks are normalised before matching: upper/lower case, punctuation and
letter-spacing (`S.E.C.R.E.T`, `s e c r e t`), zero-width and bidi characters, soft
hyphens, full-width and "math bold" letters, Cyrillic/Greek look-alikes (`ѕecret`),
accents and leetspeak (`s3cr3t`). The word lists live in one place —
`littlebot/safety/content.py` (`BLOCK_RULES`, `CONCERN_RULES`, PII regexes) — with
instructions for extending them; `tests/brain/test_brain_content_safety.py` holds the
adversarial test-suite.

**Known limits.** Pattern rules cannot understand meaning: a harmful reply phrased in a way
the rules don't recognise could pass (the rules are now narrow on purpose, so this is more
likely than before), and a grown-up's fact phrased as an instruction can still be blocked
("Stand on a chair to reach the top shelf"). The prompt and the model provider's own safety
systems reduce this risk; they do not remove it. **LittleBot is a supervised robot: a grown-up
should be nearby whenever cloud conversation is on.** Speech recognition can also mishear, so
concern detection may miss real problems or flag harmless ones, and a parent's own question
about an emergency raises the parent alert too.

Deliberate trade-offs (to keep everyday play from setting off parent alerts):

* The child's own "come with me" or "get in the car" is **not** flagged — only when a
  stranger / "he" / "she" said it ("a man said come with me"), or with a lure ("… and I'll
  give you a puppy"), or "get in **his / her / a man's** car".
* "The baby is in the bath" **is** flagged (a toddler reporting it may mean no grown-up is
  there); "I had a bath" or "mommy is in the bath" is not.
* Some ordinary words are flagged on purpose: "I had medicine for my cough" → `swallowed`,
  "my brother hit me" → `safety`, a lone "help me" → `help`.
* A lower-case name ("i'm lily") cannot be told apart from a word ("i'm silly") and is not
  scrubbed; a Capitalised one ("I'm Lily") is, unless it is a feeling or state ("I'm Happy"), or the answer to LittleBot's
  own "what's your name?".
* Mild activities such as "spin around until you're dizzy" are not blocked.
* "Secret" alone is an ordinary word ("the secret to fluffy pancakes", "The Secret Life of
  Pets"); only secrecy framed between the robot and the child is blocked.

### 2c. What was removed (October 2026)

The parent asked LittleBot to answer like a home assistant and keep only the rules that
protect the child from genuinely harmful content. Removed, and where:

| Removed | Where | Now |
|---|---|---|
| `impersonation` rules ("I'm your mommy", "I'm a real person", "I'm alive") | `BLOCK_RULES` | The prompt still says it is a robot (style, not a filter) |
| `medical` rules (diagnosis words, "symptoms", "see a doctor", "you sound like you have a cold") | `BLOCK_RULES`; prompts' "no medical, health or developmental advice" | Helpful general health, feeding, sleep and development answers; no diagnosis (prompt). Only a child's medicine **dose** is blocked |
| `commerce` rules ("buy", "price", "money", "Amazon", "the new … toy") | `BLOCK_RULES`; prompts | Allowed |
| `links` rules ("YouTube", "Google", "search", "online", "internet", "website", "app", "link", "Netflix") and the URL block | `BLOCK_RULES`, `validate_reply`; the "never say the words YouTube, search, online…" lines in the chat and live prompts | Allowed; a URL is said as its site's name |
| Most `dependency` rules ("I love you", "best friend", "I'll miss you", "please don't go", "lonely", "you made me sad") | `BLOCK_RULES` | Ordinary warmth is fine. Kept: turning the child away from their grown-ups |
| Scary, violent and rude *mentions* ("monster", "ghost", "wolf will eat you", "died", "war", "gun", "stupid", "hate", alcohol, smoking), anatomy words | `inappropriate` | Kept: sexual content, gore, violence a child could copy, self-harm, slurs |
| Bare hazard *mentions* (stove, oven, knife, medicine, batteries, water, baths, taps, strangers, plastic bags, sockets, "top shelf", "open the window", "around your neck") | `unsafe` | Only instructions / invitations to a child are blocked |
| Personal-info *mentions* ("address", "phone number", "password", "surname" anywhere; "which city") | `personal_info` | Only asking the child is blocked |
| Age word caps (8 words under 2 years, 15 under 3, 30 after) | `AgePolicy.max_reply_words` | `ai.max_words` at any age (default 60, dashboard up to 150) |
| Cloud AI only from 24 months | `ai.min_age_months_for_cloud` default | Default 0 (any age once the parent enables it); can be set again |
| Worrying words never reached the cloud | the old conversation engine (itself removed 2026-11-29) | The cloud answers, told it may be an emergency (§2a) |
| Live hand-offs: "If it needs current facts you don't have, say you're not sure", 40 words, "suggest asking a grown-up" | `live.py` `LOOKUP_NOTE`, `NOT_SURE`, `wire.FAILED_RESULT` | 60 words; live information (weather, time, news) through the tools; no "ask a grown-up" |
| Live voice ended on *any* rule hit | `LiveCall._check_reply` | Asking for personal details or a child's dose: the voice is told instead (`RULE_NOTES`); every other hit still ends the call |
| `ai.relaxed_rules: ["links"]` | config | `[]` (the `links` group is gone) |

---

## 3. Live voice (GPT-Live)

A real-time spoken conversation with ChatGPT's GPT-Live voice model over WebRTC, on the
parent's ChatGPT plan (`littlebot/chatgpt/live.py`). It exists for a parent playing **together
with** the child, not for unsupervised use. It uses undocumented OpenAI endpoints
([CHATGPT.md](CHATGPT.md)).

| Protection | How (in code unless marked) |
|---|---|
| A parent starts it | On the dashboard (parent session + CSRF), where the parent must tick "I am with my child and will stay for the whole conversation" (`parent_present`), or by saying **"Hey LittleBot"**. The phrase counts as a parent starting it, but **LittleBot can't tell whether a grown-up or a child said it**: turn the wake word off on the Assistant page (`wake.enabled`) when your child can say it and you are not always there. For 8 s after a chat that ended by itself, a few words from somebody facing the camera go on with it (`wake.follow_up_seconds`, 0 = never). Nothing else on the robot (keys, activities) can start it |
| Privacy | Needs Privacy cloud **and** microphone on. Turning either off, signing out or STOP ALL ends the call at once. A higher-priority (system) task preempts it |
| Time limits | `chatgpt.live_session_minutes` (default 10): the voice is asked to say goodbye, then LittleBot hangs up (at most 10 s later). Hangs up after `chatgpt.live_idle_hangup_seconds` (90) with nobody talking |
| What the voice says | Every caption of the voice's speech goes through the same `validate_reply` rules as typed replies (§2), **while it speaks**. A hit on a serious rule (secrecy, turning the child away from grown-ups, dangerous instructions, sexual content, gore, violence, self-harm, slurs) **silences the speaker immediately, ends the call** and raises the dashboard alert **"Live voice stopped"** (`brain.status {provider: "live", status: "live_safety_stop", detail: <category>}`, category only). Asking the child for personal details or giving a child's medicine dose doesn't end the call: the voice is told not to (once per turn; ending the call wouldn't take back words already said). Captions trail the audio, so **some words may already have been heard**. Weather, news, YouTube, websites and the like no longer stop a call |
| What it hears | Final captions of what was heard go through `classify_child_input` (§2a). A worrying category raises the usual **"Your child may need you"** alert (category only). The call continues, and the voice is instructed to send everyone to a grown-up. A voice reply that urges a grown-up about a hazard alerts the parent too |
| Look-ups ("delegations") | Questions the voice hands to LittleBot (the weather, the news, facts, anything live) are answered by the ChatGPT text model with LittleBot's system prompt (≤ 60 words; question scrubbed with `sanitize_user_text`), which uses LittleBot's tools for live information when `chatgpt.tools_enabled` is on, and checked with `validate_reply` first. A blocked answer becomes "say briefly that you're not sure" (a child's dose: "check the label, or ask a pharmacist or doctor"); a failed one "it didn't work this time" |
| Echo | LittleBot's own ears ([EARS.md](EARS.md)) take its voice out of the microphone on the robot, so people can talk over it and it never hears itself. While only LittleBot talks, silence is sent; when somebody talks over it, what they say is sent from their first word on (at most the last second before it was sure, kept in memory only). A baby's babble doesn't stop the voice. Without its own ears (`audio.ears: off`, or when they can't start) the microphone sends silence while the voice plays and for 450 ms after (`chatgpt.live_half_duplex`) |
| Volume | The speaker volume setting (or `chatgpt.live_volume`), always capped at `audio.speaker.max_volume` |
| Instructions (prompt) | Short, gentle sentences with the little one; full, plain answers (two to four sentences) for a grown-up, like a home assistant; a robot, not a person or parent; helpful general health, feeding, sleep and development information (no diagnosis, no child's medicine doses); live information is handed to LittleBot ("never say you can't check the weather"); no personal questions to the child, no secrets, no meeting anyone, nothing dangerous, sexual, gory, hateful or about self-harm; "Let's get a grown-up right now" when a child might be hurt, first-aid steps for a grown-up |

**What goes to OpenAI.** The robot's **microphone audio** for the whole call (silence while
LittleBot is talking). Audio **cannot be scrubbed** of personal information the way typed text
is: names, places and anyone talking in the room reach OpenAI. The call's instructions also
carry the robot's name, the child's approximate age ("a baby about 10 months old") and the day
and time, but not the nickname or interests. Look-ups send the scrubbed question plus the last
few caption lines to the text model. With **Recognise family members** on (§4), the names and
roles of the people LittleBot recognises in front of its camera go too (never photos or face data).
With **Recognise family voices** on (§4), so do the name and role of the grown-up LittleBot
recognises by voice as talking (never sound or voiceprints).

**What stays on LittleBot.** Nothing is recorded: no audio, no transcripts. The last few
captions are held in memory only for the dashboard during the call and are cleared when it
ends. With Recognise family voices on, the wake phrase and the sound of the current turn (at most
20 s) are held in memory to tell who is talking, then dropped; never written anywhere. Logs and alerts carry end reasons, HTTP statuses and categories, never words.

**One exception, outside the voice chat: always recording.** By the owner's choice, LittleBot's camera feature
keeps the **last 3 minutes of video and the room's sound** so that a moment can still be saved
([PHOTOS.md](PHOTOS.md#always-recording-the-last-3-minutes)). To be plain about what that is: the camera and the
microphone are recording whenever the small red dot is on the screen (by default, whenever LittleBot is plugged
in). It is held **in RAM only** (never on the SD card, gone at a reboot), deleted as it goes, never uploaded and
never given to any AI. It becomes a file only when someone says "save that" or presses the button. The camera
privacy switch stops it and wipes it at once; the microphone switch takes the sound out; **Off** on the Photos
page (or `capture.buffer_enabled: false`) stops it altogether.

**Known limits.** The checks read OpenAI's captions, not the sound. Words heard before a
caption is checked can't be taken back, and a caption that doesn't match the audio, or a
problem of tone, is invisible to the rules. The pattern rules have the same limits as for typed
replies (§2b, "Known limits"). Live voice is bounded by its time limit and the plan's limits;
it is not counted in LittleBot's daily cap or "Usage today". **The parent's presence is
the main safeguard; the code checks are a backstop.**

---

## 4. Privacy

* **No transcripts are stored.** The AI voice keeps the recent conversation *in memory* only
  ([ASSISTANT.md](ASSISTANT.md)), and it is scrubbed of personal info before each request.
  "Clear history" in the dashboard clears it. (The old push-to-talk voice's opt-in transcripts,
  `ai.store_transcripts`, went with it.)
* The database stores only a per-day **count** of the AI voice's questions for the daily cap
  (`assistant.requests.YYYY-MM-DD`) — never text.
* Logs never contain what the child said or what LittleBot answered — only provider
  names, word counts, error kinds, categories and timings. API keys are never logged,
  never put in status or events, and are redacted from provider error messages.
* Minimum personal data goes to the provider: scrubbed words of the current turn plus
  the recent conversation, the child's age and the child's nickname (`ai.share_child_name`,
  **on by default** so the AI and the live voice can call the child by name; switch it off on the
  Assistant page, "What the AI may know").
* **Things LittleBot remembers** (`profile.remembered`, `littlebot/brain/remembered.py`): when a
  grown-up says "remember that ..." in a voice chat, the voice hands over a short note ("Ali is
  Amara's dad") that is kept on the robot (at most 20, 100 characters each) and put into the
  instructions of every later voice chat. The Profile page lists them; remove any there, or say
  "forget that ...". With `ai.share_child_name` off, the child's nickname in a note becomes "the
  little one".
* The AI voice sends the microphone's sound to Deepgram for speech-to-text and its words to
  Cartesia for the voice ([ASSISTANT.md](ASSISTANT.md)); camera frames only for a camera look
  (below). Live voice (§3) streams the microphone audio to OpenAI during a call.
* **Letting the AI see (camera)** is a separate privacy switch, **off by default**
  (`privacy.ai_camera_enabled`, "Let the AI look through the camera when asked"). Only when it,
  the camera and cloud communication are all on (and not in offline mode), and only when
  someone asks — the parent's **Look and answer** button on the Assistant page, or a question about
  what LittleBot sees during a live voice call — LittleBot takes **one still frame** and sends it
  with the question to ChatGPT. The frame exists only in memory for that request: it is never
  saved, logged or sent to the dashboard (the browser gets only the answer text and a count of
  photos sent today). OpenAI does receive the photo, including anyone in view. See
  [CHATGPT.md §4](CHATGPT.md#4-letting-the-ai-see-camera).
* **Recognising family members** is another switch, **off by default**
  (`privacy.face_recognition_enabled`, "Recognise family members"; `littlebot/vision/faces.py`). A
  parent adds people under **Who's who** on the Profile page (a name and a few words: "Ali", "dad")
  and takes about 5 samples of each with the robot's camera. It only runs while this switch and the
  camera switch are on, checked before every photo; offline mode doesn't stop it (nothing is sent).
  * **What is stored, where:** in LittleBot's database on the robot (`data/littlebot.db`, owner-only
    file), tables `face_people` (name, role, when added) and `face_samples` (per sample: 128 numbers
    from OpenCV's SFace model that describe the face, 512 bytes, and when it was taken; at most 10
    per person, the oldest goes first). **No photo is ever stored**: the table only accepts 512-byte
    rows. A sample's photo, and the one-a-few-seconds photos during a voice chat, are looked at in
    memory and dropped. Taking a sample or pressing "Who's in view?" shows the parent one small
    preview of that photo on the dashboard; it is not kept.
  * **What leaves the robot:** never a photo or the numbers (they are never logged or shown either;
    logs say counts only). During a voice chat, only the **names and roles** of the people in view
    go to the voice (OpenAI): a line in the chat's instructions ("In front of your camera now: Ali
    (dad).") and a quiet note when that changes, and with a camera look ("who is this?"), so ChatGPT
    can use the names. A face that isn't clearly one of the samples is "someone LittleBot doesn't
    know", never a guess (match threshold `vision.face_match_threshold`, 0.45, plus a margin over the
    next person). With `ai.share_child_name` off, the child's nickname in them becomes "the little one".
  * **How to delete it:** Profile → Who's who: the bin next to a person deletes them and their
    samples, their voiceprints, what LittleBot remembers about them, their own calendar's sign-in and the link to
    their phone; the arrows delete only their face samples; and **Forget all faces** does for everyone what the bin does.
    Deleted rows are overwritten in the database file (`secure_delete`). Switching the setting off
    stops recognising and unloads the model, but keeps the samples until you delete them.
    "Forget profile" does not delete them. Babies' faces change fast, so the card asks for new
    samples after a month.
* **Recognising family voices** is another switch, **off by default**
  (`privacy.voice_recognition_enabled`, "Recognise family voices"; `littlebot/voices/`,
  [VOICES.md](VOICES.md)). The same people as Who's who; a parent presses **Record voice** and the
  person reads three sentences to the robot's microphone (about 20 s), and a grown-up saying who
  they are in a voice chat ("I'm Ali") teaches it too. It only runs while this switch and the
  microphone switch are on, checked before any sound is looked at; switched off, no voiceprint is
  made and nobody is recognised or asked for a name.
  * **People it doesn't know** (visitors, too): after their answer LittleBot asks for their name and says why ("I'd like to
    remember your voice for next time"). Only if they tell it are they put on Who's who with a voiceprint. If they'd
    rather not, nothing is stored; somebody who says their name by themselves is asked whether LittleBot may remember
    their voice; and whoever changes their mind in the same conversation is taken off the list again. Nobody is asked in a
    conversation in which somebody may need help. Once they are on the list, LittleBot treats them like everybody on it: it
    also remembers things they tell about their life, and this goes when they are deleted. A parent can switch the question
    off (Who's who → **Ask new people for their name**) and delete anybody there. Who's who shows whom LittleBot met by
    itself, and asks whether it is a child; until a grown-up has looked, a voice as high as a child's is talked with as a
    child's. Tell visitors that it can do this.
  * **What is stored, where:** table `voice_samples` in the same database: per sample, 704 numbers
    from the two voice models (under 3 KB), which models made them, how much talking is behind them, whether recorded or
    learned in a chat, and when; at most 8 recorded and 8 learned per person, the oldest go first. **No recording is
    ever stored**: the table only accepts rows far too small for sound. The dashboard's recording, the wake
    phrase and the last seconds of a conversation are looked at in memory and dropped.
  * **What leaves the robot:** never sound or the numbers (never logged or shown either; logs say
    counts and scores, never names). During a voice chat only the **name and role** of who is
    talking go to the voice: a line in the instructions ("The person who woke you sounds like Ali
    (dad), by voice.") and one quiet note when the speaker changes. A voice that isn't clearly one
    person's is never named (it has to be at least 90 % sure: `voices.sure`), and the little
    one's voice is never a note. With `ai.share_child_name` off, the nickname becomes "the little one".
    Other parts of LittleBot get a `voice.speaker` event with the same name and role, on the robot. The name somebody new
    says goes to speech-to-text and the brain like all their words.
  * **How to delete it:** Profile → Who's who: **Forget voice** next to a person, the bin (the person
    and everything about them, as above) or **Forget all faces** (everyone). Switching the setting off stops it
    and unloads the model but keeps the voiceprints until you delete them.
* **Several people in the room.** LittleBot listens to the one who said "Hey LittleBot" until the conversation is over
  ([ASSISTANT.md](ASSISTANT.md#one-person-at-a-time)). What the others say is left out on the robot: speech-to-text gets silence
  in its place, so most of it never reaches the cloud (where LittleBot isn't sure whose words those were, it hands them over). It
  does this with the voice switch above off as well, by the sound of the wake phrase, which stays in memory until the
  conversation is over and isn't compared with anything saved. "Stop", "wait", "hold on", "be quiet" and "Hey LittleBot"
  work for everybody. Worrying words (above) are looked for in what it is told, so they are noticed from whoever it is talking
  with.
* **WhatsApp calls** ([CALLS.md](CALLS.md)) are outside the AI altogether. A grown-up asks for a call (a turn
  voice recognition says was the child's is refused, and only people on the parent's list can be called);
  LittleBot opens WhatsApp Web and presses the buttons. Enforced in code: nothing from WhatsApp's page (chat
  names, messages, previews) is read out, logged, stored or given to any model; the voice's tools take a name
  from the parent's list and give back fixed sentences; the page scripts answer only whether and where a
  button is. The chats are hidden on the robot's screen by LittleBot's cover unless a parent switches that off
  on the dashboard. The camera and microphone go to `web.whatsapp.com` only, and only while WhatsApp is on the
  screen; the camera Privacy switch off means no camera for WhatsApp either. During a call LittleBot's voice
  chat ends, so nothing of the call is heard by an AI; always recording is paused. The sign-in to the owner's
  WhatsApp is kept on the robot (`data/whatsapp-profile`) until "Sign out of WhatsApp on the robot". Not tried
  on the robot yet.
* Cloud providers process requests under their own terms and may retain data for a
  period for abuse monitoring — check the provider's data-retention policy before
  enabling cloud conversation.

---

## 5. Spending controls

| Setting | Default | Effect |
|---|---|---|
| `assistant.max_requests_per_day` | 1000 | the AI voice's questions per day (the day starts at 4 am); after that it says one fixed line until tomorrow. 0 turns the brain off |
| `claude.max_tokens`, `claude.web_search` | 2048, true | the most Claude may write per request; web searches are billed per search ([CLAUDE.md](CLAUDE.md)) |

The Assistant page shows today's count ("What the AI may know"). The old voice's hourly limit and
estimated daily budget (`ai.max_requests_per_hour`, `ai.daily_budget_usd`) were removed with it: a
Claude Haiku 5.5 question costs a fraction of a cent ([CLAUDE.md §5](CLAUDE.md#5-speed-and-cost)).
**Set a hard monthly spending limit in the provider's console**; the daily cap is a brake, not an
invoice. Deepgram and Cartesia bill by the minute and character on their own accounts.

**ChatGPT sign-in** has no per-token cost; the cap still counts its questions, and the ChatGPT
plan's own usage limits apply.

---

## 6. Turning on cloud AI (parents)

1. **Get an API key from a separate, paid API account.** For Claude, sign up at
   <https://console.anthropic.com>, add billing, set a monthly spend limit, and create
   an API key. *A Claude.ai or Claude Code subscription does **not** include API access —
   the API is billed separately.* (OpenAI: <https://platform.openai.com>.)
2. Copy `.env.example` to `.env` in the LittleBot folder and paste the key:
   `ANTHROPIC_API_KEY=sk-ant-...` (`.env` is git-ignored; keys are read only by the
   Python backend and never sent to the dashboard's browser code). Restart LittleBot.
3. Add the AI voice's speech keys (`DEEPGRAM_API_KEY`, `CARTESIA_API_KEY`) the same way, or
   paste all three on the dashboard's **Keys** page ([ASSISTANT.md](ASSISTANT.md)).
4. In the dashboard: set the child's **birth month / age** in the profile, switch on **Cloud** in
   **Privacy**, then check "What the AI may know" on the **Assistant** page. Say "Hey LittleBot"
   (or press SPACE on the face) to try it; a rejected key shows on the Keys page.

**No API key: sign in with ChatGPT instead.** On the Assistant page, **ChatGPT account** → **Sign
in with ChatGPT**. It uses the parent's own ChatGPT plan through undocumented endpoints that may
stop working; step-by-step in [CHATGPT.md](CHATGPT.md).

There is no age gate by default: the AI voice answers at any age, since a grown-up is usually the
one asking and you are there. To keep the cloud away from a young child, set
`ai.min_age_months_for_cloud` (e.g. `24`) in `config/local.yaml`; cloud speech (TTS / STT) follows
the same setting. Offline mode never contacts any server.

---

## 7. Verification status

* Verified by automated tests (no network, `httpx.MockTransport`): request shapes and
  headers, response parsing, every error path (401/403/429/5xx/529, malformed JSON,
  timeouts, network down), provider gating, budgets, state transitions, STOP ALL, privacy
  guarantees, and the safety validator.
* **Not yet verified against the live APIs** (no keys in the development environment).
  The Anthropic request follows the current Messages API reference
  (`anthropic-version: 2023-06-01`, model `claude-haiku-5-5`); the OpenAI request follows
  the documented Chat Completions format with model `gpt-4o-mini`. Use the dashboard's
  **Test** button after adding a key.
* **ChatGPT sign-in and the `chatgpt` text provider:** tested only against mocked OpenAI
  responses (device-code sign-in, refresh, sign-out, request contract, error mapping, and
  tokens never reaching the browser). The endpoints are undocumented; the details were copied
  from WatchGPT / the Codex CLI and **have not been tried against OpenAI's real service**.
* **Live voice:** tested end to end against a **local WebRTC peer standing in for OpenAI**
  (a real aiortc call on one machine: tone audio, data-channel delegations, the safety cut,
  the worrying-words alert, STOP ALL, Privacy off, time limit, idle hang-up, friendly errors,
  start gates). The microphone and speaker with LittleBot's own ears are tested with recorded voices in a simulated room
  and through a real PipeWire with virtual devices; the way before (the half-duplex gate) and the mute on a safety cut
  against a fake PortAudio. With OpenAI's real service, the robot's microphone and its speaker live voice has been in
  use since October 2026; **LittleBot's own ears have not been on the robot yet**.
* **WhatsApp calls:** tested against a fake Chromium and a fake WhatsApp page, and against a real headless
  Chromium with a small local page shaped like WhatsApp Web (the cover hides the page from its first paint, lets
  only the QR code and the call through; the presses go through it; Chromium is gone afterwards). **Not yet tried
  against the real WhatsApp Web or on the robot.**
* **Letting the AI see (camera):** the dashboard route and card are tested with a stand-in for
  the camera look (only the answer text reaches the browser, blocked requests get a plain
  reason, the switch is off by default). **Not yet tested against OpenAI's real service or with
  the Pi's real camera.**
