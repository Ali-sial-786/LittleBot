# How LittleBot hears you while it talks

LittleBot talks and listens at the same time. You can call it while it sings, talk over it, and say "stop" in the
middle of its sentence. This page explains how that works, how to check it in your own room, and what to do when it
doesn't hear you. It is the same for both of its voices, the assistant ([ASSISTANT.md](ASSISTANT.md)) and GPT-Live
([CHATGPT.md](CHATGPT.md)).

* [What was wrong before](#what-was-wrong-before)
* [How it works now](#how-it-works-now)
* [One voice among several](#one-voice-among-several)
* [What it gets used to by itself](#what-it-gets-used-to-by-itself)
* [What you notice](#what-you-notice)
* [Try it in your room: the hearing test](#try-it-in-your-room-the-hearing-test)
* [If it doesn't hear you](#if-it-doesnt-hear-you)
* [Settings](#settings)
* [What the journal says](#what-the-journal-says)
* [Measured: before and now](#measured-before-and-now)
* [For developers](#for-developers)

## What was wrong before

A microphone next to a loudspeaker mostly hears the loudspeaker. There were three ways to deal with that, and all of
them were a compromise:

| | LittleBot's own voice | You, while it talks |
|---|---|---|
| Microphone shut while it talks | never a problem | not heard at all |
| PipeWire's echo canceller (`setup_echo_cancel.sh`) | mostly removed | **partly removed too**: words were missing, "stop" was often lost |
| Thresholds (`live_barge_in_*`) | set strict: never interrupts itself | set strict: doesn't hear you; set loose: stops for a cough |

On the robot (2026-10-29) only a third to half of what a parent said over the voice was still clearly speech after
the canceller, and "Tell me more about Alexander the Great" arrived as "Under the Great". No setting repairs that:
what the canceller has removed is gone. So the settings only ever moved the problem from one side to the other.

## How it works now

LittleBot has its own ears: software written for this robot (`littlebot/audio/ears/`). They don't have to guess what
the echo is, because they get an **exact copy of everything the speaker plays**.

1. **Line up.** They measure how long sound takes from the speaker to the microphone (once; then it is remembered).
2. **Subtract.** They learn how the loudspeaker sounds in your room and take that out of the microphone. The filter
   works out by itself how much to learn, so your voice neither confuses it nor gets removed.
3. **Tell people from the rest.** A small neural network, trained on real recordings of people talking over
   loudspeakers, takes out what is left of the echo and says how likely it is that *a person in the room* is talking.
4. **Know the important words.** A second, tiny network knows only LittleBot's name, "stop", "wait" and "be quiet". It
   learned them the way they sound across a room, over a voice, a song or a video.

**The decision to stop has two steps**, so it can be quick without being nervous. At the first sign of somebody talking,
LittleBot turns its voice *down*. That costs nothing if it was only a cough, and it makes you easier to hear. If it
is you, it stops, and everything you said, from your first word on, goes on to whoever answers. If it wasn't anybody,
its voice comes back up.

A single "stop" is over before that is decided. So the word itself counts too, together with how clearly a person is
talking: what LittleBot's own voice leaves behind sounds like "stop" now and then, but not like somebody talking at the
same time.

**There is nothing to balance any more.** No threshold depends on your room, your microphone or the volume.

All of this happens on the robot. Nothing is recorded: the last second of sound is kept in memory so your first word
isn't lost, and nothing else.

It runs in a small process of its own ("the sound process"), so a busy moment elsewhere (the face, the camera, the
dashboard) can't make the voice crackle or swallow a word. The voice itself is also received differently: a lost
Wi-Fi packet is filled in instead of stopping the voice for a third of a second
(`littlebot/chatgpt/voice_rtp.py`, `littlebot/audio/playout.py`). Songs, stories and typed answers are played by LittleBot's
own process as before, but with 0.3 s of sound in reserve instead of 35 ms (`littlebot/audio/devices.py`).

## One voice among several

With more people in the room, LittleBot listens to the one who said "Hey LittleBot"
([ASSISTANT.md](ASSISTANT.md#one-person-at-a-time)). How loud or how high a voice is doesn't tell who it is, and a
voiceprint takes a second of somebody talking alone. So the ears have a third network that does what people do at a party: it is
given a moment of one voice, the wake phrase, and from then on says 50 times a second how much of what the microphone
hears is that voice and how much is somebody else. What isn't theirs is taken away, band by band, also while two people talk
at the same time (`littlebot/audio/ears/follow.py`).

* It gets to know the voice better while the conversation goes on, and a voiceprint, if **Recognise family voices** is on,
  helps it from the first syllable.
* While LittleBot talks, somebody who may be the one it is talking with turns its voice down, and stops it as soon as that is
  clear. Somebody else at the table doesn't stop it.
* It knows a voice after a fraction of a second, but not always: with people it had never heard before it took somebody for
  somebody else 10 % of the time after half a second of talking, 6 % after a second, 4 to 5 % after two. In a conversation its mistakes
  are put right by the voiceprints and by everything else that was said ([VOICES.md](VOICES.md#2-with-several-people-in-the-room)).
* **"Hey LittleBot" in the middle of a conversation:** is it somebody else, who has the conversation from then on? The ears compare
  how both sounded, and with voice recognition on their voiceprints are compared too. For 880 pairs of phrases, by people they
  had never heard, each of the two was wrong up to one time in ten, both together about one time in thirty.
* **A television that never pauses** still gets past all this now and then. With somebody reading aloud without a break, half as
  loud as the person at the microphone, 7 out of 10 answers of eight seconds were said to their end (114 of 160, simulated).
  Turning it down helps most. Or let only "stop" and "wait" interrupt LittleBot (`assistant.interrupt: stop_word`).
* The moment of the voice stays in memory for as long as the conversation lasts, and is never compared with anything saved.

## What it gets used to by itself

* **A microphone that is far too loud** (some USB microphones give six times as much as others). People are turned down to
  the usual loudness before speech recognition gets them, so they don't arrive distorted. Even with one sample in seven cut
  off it still hears people over its voice.
* **A quiet microphone, or somebody at the other end of the room.** Nothing has to be "loud enough": it is about somebody
  talking, not about how loud.
* **The television in the next room.** After you have said a few things it knows how loud people who talk with it are. A
  voice far quieter than that doesn't stop it.
* **Being moved**, or somebody standing in front of it: the filter learns the new echo while it talks.
* **A moment in which this computer is too busy.** When a few hundredths of a second of sound are missing, its ears need a
  moment to find their place again. For that long they don't decide anything.
* **Unplugging.** With the USB microphone or speaker unplugged, PipeWire moves LittleBot to another one and leaves it there.
  LittleBot notices and goes back to the right one once it is plugged in again. When its ears couldn't start at all (right after switching on,
  for example), it listens the way it did before, and tries them again every now and then.

## What you notice

**In a conversation**

* Just talk. Its voice gets softer at once and stops within about half a second.
* "Stop", "wait", "hold on" and "be quiet" stop it however short they are.
* A cough, a clatter or a baby's babbling turns the voice down for a moment, no more.
* If you didn't mean to interrupt, say "sorry, go on", and it carries on with what it was saying. The same helps when it
  stopped although nobody said anything.
* With several people in the room only the one it is talking with can talk over it (`assistant.interrupt_voices`). When its ears
  can't tell yet whose voice that is, LittleBot's gets softer and talks on until they can. "Stop", "wait", "hold on" and "be quiet"
  work for everybody at once, and so does "Hey LittleBot": whoever says it has the conversation from then on.

**Between conversations**, also while it sings, tells a story, or shows a video:

* "Hey LittleBot" starts a conversation. A song or story ends, a video is paused. If it didn't react, just say it again:
  when it was already fairly sure the first time, the second time within eight seconds counts.
* If a conversation starts and nobody says a word, it was probably the television. LittleBot hangs up by itself and has to
  be surer of its name for the next half hour.
* A plain "stop" or "be quiet" ends its own song or story, or a ringing timer. No conversation is started and nothing
  leaves the robot. It has to be all you say: "stop hitting your brother" doesn't count.
* A video is stopped by name, because people talk to each other while one plays: "stop the video" or "LittleBot,
  stop". It is paused, so "continue the video" works afterwards.
* "Stop the game" ends a game.

## Try it in your room: the hearing test

Dashboard → **Audio & devices** → **Does it hear you while it talks?** → **Start the hearing test**. It takes about a minute: LittleBot
talks by itself for a moment, then you say something over it, three times. Then it tells you

* how much of its own voice its ears take out (more than 22 dB is good, more than 35 dB is very good),
* whether it heard you each time, and how quickly,
* how loud you are at its microphone next to its own voice, and what would help,
* which settings are in the way, if you changed some while trying things out, and the command that puts each one right.

Without the dashboard:

```bash
systemctl --user stop littlebot                 # the microphone and speaker have to be free
.venv/bin/python scripts/check_hearing.py
systemctl --user start littlebot
```

Do it once after setting LittleBot up, and again after moving the microphone or the speaker.

## If it doesn't hear you

Start with the hearing test. Most of the time its tips are enough. In order of what helps most:

1. **Where the microphone is.** It should face the room, not a wall, and not touch the speaker or stand right in front
   of it. A hand's width more distance between the two helps more than any setting.
2. **The volume.** At the microphone your voice should be about as loud as LittleBot's. If the test says you are more
   than 10 dB quieter, turn the volume down one step.
3. **Is it using its own ears?** The dashboard's Home page says "LittleBot hears you less well while it talks" when the
   last conversation had to go without them. In the journal, look for the line that begins with `live audio:`
   ([What the journal says](#what-the-journal-says)).
4. **The wake word during songs and videos** needs LittleBot's own sound to go through PipeWire. It does once
   `scripts/setup_echo_cancel.sh` has been run ([PI_SETUP.md](PI_SETUP.md#echo-cancelling)). Its echo canceller is no
   longer used for hearing you, but LittleBot still plays through the devices the script sets up.
5. **Another USB port, not a hub.** Crackling or gaps are counted in the journal ("dropouts").

To compare with how it was before, switch its own ears off, and later on again:

```bash
.venv/bin/python scripts/set_config.py audio.ears off      # the way it was
.venv/bin/python scripts/set_config.py audio.ears auto     # its own ears
systemctl --user restart littlebot
```

## Settings

There is normally nothing to set. In `config/local.yaml`:

| Key | Default | |
|---|---|---|
| `audio.ears` | `auto` | `auto`: in conversations and for the wake word. `calls`: only in conversations. `off`: the way it was before |
| `assistant.interrupt` | `talk` | what interrupts the assistant. `talk`: somebody talking, at once. `words`: it talks on, softer, and stops when speech recognition has their words. `stop_word`: only "stop", "wait" ... |
| `assistant.interrupt_voices` | `starter` | whose voice can interrupt the assistant: `starter` (the one it is talking with), `family` (those on Who's who, with voice recognition on) or `anyone` |
| `assistant.listen_to` | `starter` | whose words count at all: the same three ([ASSISTANT.md](ASSISTANT.md#one-person-at-a-time)). Both also for GPT-Live |
| `chatgpt.live_barge_in` | `auto` | `off`: one at a time; LittleBot finishes its sentence whatever you say (for the assistant: `assistant.barge_in: false`) |
| `chatgpt.live_barge_in_max_pitch_hz` | `260` | a voice higher than this is a small child's and doesn't stop it (a "stop" still does, up to 400 Hz) |
| `chatgpt.live_barge_in_false_alarm_ms` | `2500` | no words from you by then: its voice carries on (the assistant already after 1.2 s) |
| `chatgpt.live_stop_words` | `true` | "stop", "wait", "be quiet" stop it however short |
| `chatgpt.live_half_duplex` | `true` | `false`: the microphone is always open to ChatGPT (only for headsets) |
| `wake.stop_commands` | `true` | "stop" ends a song or story without a conversation |

These still exist for the old way and do nothing while LittleBot uses its own ears: `live_echo_tail_ms`,
`live_barge_in_speech_ms`, `live_barge_in_over_echo_db`, `live_barge_in_min_level`, `live_voice_level`,
`wake.video_min_confidence`, `audio.echo_cancel` (which now only chooses the speaker LittleBot plays through); for the
assistant `interrupt_near_level`, `interrupt_raised_at_their_pitch`, `interrupt_own_match`; and everything the echo lab
switches in PipeWire and in the microphone's chip ([ECHO_LAB.md](ECHO_LAB.md)).

## What the journal says

```bash
journalctl --user-unit littlebot -f | grep -E "live audio|live voice|wake word|audio:"
```

| Line | Meaning |
|---|---|
| `live audio: mic … speaker …; own ears: people are heard while it talks, and can stop it` | the conversation uses its own ears |
| `live voice: LittleBot's own ears could not start (…); trying without them` | it uses the old way; the reason is in the brackets |
| `live voice: interrupted after 0.42 s (…)` | somebody talked over it and it stopped, this long after they began |
| `live voice: interrupted by 'stop' after 0.35 s` | the same, because of a stop word |
| `live voice: ChatGPT heard them 850 ms after they cut in; …` | it understood words, so the rest of its old answer is dropped |
| `live voice: listening to somebody after 0.42 s of talking (…): the voice, softer, talks on until their words come` | the same with `assistant.interrupt: words` |
| `live voice: false alarm (…), the voice carried on` | nobody said any words after all |
| `live voice: heard 'stop' while the voice talked, but nobody was talking then: it carried on` | LittleBot had said the word itself |
| `live audio: sound of this call: 2 gap(s) in the voice (90 ms), 0 speaker and 0 microphone dropout(s), … ears busy 9.1 s, echo after 112 ms, …` | the summary of a conversation. Gaps come from the internet connection, dropouts from this computer |
| `audio: 3 gap(s) in 41.2 s of sound (120 ms): this computer was too busy to keep up` | a song, story or answer had gaps although 0.3 s of it was in reserve. Now and then is harmless; after every song something keeps the robot very busy (`top` shows what) |
| `wake word: heard also while LittleBot plays something; 'stop' ends its songs …` | its own ears are listening between conversations |
| `audio: LittleBot can't hear the wake word while it plays something (…)` | they aren't; the reason is in the brackets. They are tried again every now and then |
| `audio: LittleBot hears the wake word also while it plays something, again` | ... and now they are |
| `wake word: LittleBot's own ears heard its name (0.97, sure)` | why a conversation starts: they were sure, *so did the recogniser*, or it was *said twice* |
| `wake word: perhaps LittleBot's name (0.72), but its ears aren't sure enough: it counts when it is said again` | nothing happened yet; many of these when nobody calls it are harmless |
| `wake word: heard 'stop': stopping what LittleBot was saying` | a stop command |
| `wake word: nobody said anything in that conversation; for 30 minutes …` | it was started by mistake; the ears are stricter for a while |

## Measured: before and now

**None of these numbers comes from the robot.** They were measured on a development computer, before and now under the
same conditions: recorded people talk in simulated rooms while LittleBot's voice, a song or a video plays from a small
loudspeaker next to a microphone like the robot's. The four columns say how loud the person is at the microphone, next to
that sound. The hearing test shows where you are in your room.

**In a conversation** (144 of them): how often the voice stopped for the person.

| | 12 dB quieter | 6 dB quieter | as loud | 6 dB louder |
|---|---|---|---|---|
| a sentence, before | 0 % | 17 % | 42 % | 42 % |
| **a sentence, now** | **83 %** | **100 %** | **100 %** | **100 %** |
| "stop", before | 8 % | 0 % | 8 % | 25 % |
| **"stop", now** | **67 %** | **100 %** | **100 %** | **100 %** |
| "no", "yes", "go" …, before | 0 % | 0 % | 17 % | 17 % |
| **"no", "yes", "go" …, now** | **50 %** | **83 %** | **100 %** | **100 %** |

The voice is turned down 0.1 to 0.3 s after they begin and stops after 0.4 to 0.6 s. It never stopped without a reason in
these conversations. Speech recognition, which also listens for "stop" in both, isn't part of these numbers.

What that costs, in 71 minutes of LittleBot talking with nobody else in the room: once it stopped because it thought that
somebody was talking (it carries on by itself after 2.5 s), and twice it heard a "stop" nobody had said (it is quiet then,
as after a real one, until you say "go on"). About once a minute it turned its voice down for a moment.

**When not everything goes well**, also in simulated conversations:

| | |
|---|---|
| a few hundredths of a second of sound are missing (40 times) | it never stopped because of it (an earlier version of its ears did 5 times) |
| a microphone so loud that 14.5 % of what it hears is cut off | a sentence stops it as often as with a good one, from 6 dB quieter than its voice on |
| people so far away that they are 30 to 58 dB below full scale, with nothing playing | noticed 85 to 91 % of the time |

**Between conversations**: how often it was heard.

| | 12 dB quieter | 6 dB quieter | as loud | 6 dB louder |
|---|---|---|---|---|
| "Hey LittleBot" over a video, before | 0 % | 6 % | 6 % | 12 % |
| **now** | **62 %** | **88 %** | **88 %** | **94 %** |
| "Hey LittleBot" over music, before | 0 % | 0 % | 0 % | 0 % |
| **now** | **75 %** | **88 %** | **94 %** | **100 %** |
| "stop" over its own story (before: not possible) | 67 % | 88 % | 83 % | 83 % |
| "stop" over its own song (before: not possible) | 71 % | 71 % | 67 % | 83 % |

With nothing playing "Hey LittleBot" is heard 94 % of the time (before 83 %), usually 0.3 s after it was said. In 11.7
hours of people talking without a break, none of them to LittleBot, it took something for its name once. People who say
similar things on purpose ("hey little one", "little book", "hey pop") manage it about once in three minutes.

**The sound itself**

| | before | now |
|---|---|---|
| gaps in 30 s of its voice, good Wi-Fi | 0 | 0 |
| … normal Wi-Fi | 8 | 1.2 |
| … busy Wi-Fi | 27 | 1.8 |
| … bad Wi-Fi | 56 | 0.8 |
| its voice is behind by (normal Wi-Fi) | 0.36 s | 0.18 s |
| gaps in 8 s of a song while LittleBot is very busy | 57 | 0 |

**All parts together**, through a real PipeWire with a pretend microphone and speaker: the hearing test says "good" (it took
out 49 dB of its own voice, and heard the person 3 of 3 times after 0.25 to 0.35 s). A conversation begins 0.7 s after "Hey
LittleBot" (before 1.5 s). "Stop" ends a story after 0.3 s, "be quiet" after 0.45 s.

## For developers

### The parts

| File | What it does |
|---|---|
| `littlebot/audio/ears/reference.py` | what the speaker played, in step with the microphone's own clock |
| `ears/delay.py`, `ears/echo.py` | how late the echo is; the adaptive filter (partitioned-block frequency-domain Kalman filter) and the gain per band |
| `ears/bands.py`, `ears/net.py`, `ears/listen.npz` | the 31 bands, the recurrent networks in plain numpy, and the hearing network's weights |
| `ears/words.py`, `ears/words.npz` | the word spotter |
| `ears/follow.py`, `ears/follow.npz` | following one voice among several |
| `ears/attention.py`, `ears/one_voice.py` | whether somebody who begins to talk is the one it is talking with; the sound with nobody else in it |
| `ears/front.py` | all of these together, 10 ms at a time |
| `ears/loudness.py` | people as loud as speech recognition is used to, whatever the microphone |
| `ears/talk_over.py`, `ears/outbox.py` | softer, stop or carry on; what is sent of the microphone, from the first word on |
| `littlebot/audio/duplex.py` | microphone and speaker of a conversation |
| `littlebot/audio/listening.py` | between conversations: the microphone, and the speaker's monitor as the copy of what is played |
| `littlebot/audio/duplex_process.py` | the sound process: the two above, outside LittleBot's own process |
| `littlebot/audio/raw_devices.py` | the way past PipeWire's echo canceller to the devices themselves |
| `littlebot/audio/playout.py`, `littlebot/chatgpt/voice_rtp.py` | the voice as it comes over the network |
| `littlebot/chatgpt/full_duplex.py`, `littlebot/audio/ears_input.py` | the call's side and the wake word's side |
| `littlebot/audio/hearing_test.py` | the hearing test |

Everything is numpy and comes in prebuilt wheels; there is no PyTorch or ONNX on the robot.

### Why not only an echo canceller?

* A filter can only remove the part of the echo that behaves like a filter. Small loudspeakers distort, plastic cases
  rattle, and a microphone chip such as the ReSpeaker Lite's turns its own gain up and down *after* the echo is already
  in the signal. In real recordings of that kind the filter alone takes away about 10 dB. The network does the rest,
  because it has seen what such remains look like and what people look like.
* Canceller chips and PipeWire's module must decide what to remove without knowing whether the result is still good
  enough to notice a "stop". Here both come from the same network, which sees the microphone, the predicted echo and what
  was played.

### Why the ReSpeaker's own echo cancelling doesn't help

The microphone's chip can cancel an echo too, but as far as its documentation shows only of sound that is played
through *its own* headphone output. LittleBot's speaker is a separate USB device, so the chip never learns what is
being played. Its noise suppression and automatic gain stay on; the ears are trained to live with them.

### Cost

On the development computer the ears' calculations take 4.7 % of one core while something plays and 3 % in silence. The
whole sound process, which wakes up for every 20 ms of sound, takes about 10 %. One core of a Raspberry Pi 5 is two to
three times slower, so expect a fifth to a third of one of its four cores. The process needs about 50 MB of memory.
`.venv/bin/python scripts/diagnose.py --section audio` measures it on the robot itself (`own_ears`).

Following one voice ([above](#one-voice-among-several)) takes another 2.6 % of a core on the development computer, only while a
conversation is going on.

### How the networks were made

All three are small recurrent networks, trained with PyTorch on a normal computer in an hour or so each and exported
to numpy files. Their sound was put together from public recordings, played through simulated and real rooms, loudspeakers
and microphone chips (gain control, noise suppression, distortion, clock drift), at levels from "the person is much
louder" to "the echo is much louder". They learned on some speakers and rooms and were tested on others. **No recording from
this family or from this robot was used.**

* **The hearing network** (`listen.npz`, 292,000 weights): every 10 ms it gets seven numbers for each of 31 frequency bands
  (`ears/front.py`, `Analysis`), and two GRU layers (160 and 128 cells) turn them into how much of each band is a person,
  and whether a person is talking. It learned from 20 hours of mixed sound for which both answers are known.
* **The word network** (`words.npz`, 55,000 weights): every 20 ms it gets what the hearing network left over, the echo and
  "a person is talking"; one GRU layer (96 cells) says which of the four words, if any, has just been said. It learned
  from 27 hours of mixed sound with the words, similar words ("stock", "little boy") and ordinary sentences, also with
  LittleBot's own voice saying them, and then from another 19 hours of people simply talking, with extra practice on whatever
  it had mistaken for a word there.
* **The following network** (`follow.npz`, 1.26 million weights): every 20 ms it gets 80 frequency bands of what the microphone
  hears. Its first LSTM layer (256 cells) makes a sketch of the voices in it; its second compares that with the moment of the
  voice to follow, and with its voiceprint if there is one, and says which part of each band is that voice and who is
  talking. It learned from 75 hours of made-up scenes of one to four people in simulated rooms, with voices from three
  collections with thousands of speakers, noise, LittleBot's own voice in the background and the microphone chip's processing.

| Data | Used for | Licence |
|---|---|---|
| [LibriSpeech](https://www.openslr.org/12) | people talking, and the voice in the hearing test | CC BY 4.0 |
| [Multilingual LibriSpeech](https://www.openslr.org/94) (English) | many different voices, to tell them apart | CC BY 4.0 |
| [Common Voice](https://commonvoice.mozilla.org) | voices at home, with all kinds of microphones | CC0 |
| [Microsoft AEC Challenge](https://github.com/microsoft/AEC-Challenge) | real loudspeaker echoes in real rooms, with and without people talking over them | CC BY 4.0 |
| [Speech Commands](https://arxiv.org/abs/1804.03209) | short words, "stop" among them | CC BY 4.0 |
| [DEMAND](https://zenodo.org/records/1227121) | household and street noise | CC BY 4.0 |
| A synthetic voice trained on [LibriTTS-R](https://www.openslr.org/141) | "hey LittleBot", "stop", "wait", "be quiet" and similar-sounding sentences, in many voices | CC BY 4.0 |

The recorded voices in `tests/audio/speech/` and `littlebot/audio/ears/test_voice.npz` are short pieces of LibriSpeech
and Speech Commands.

### Testing status

Tested on a development computer: with simulated rooms, with recordings of real loudspeakers in real rooms, and end to end
through a real PipeWire with virtual devices. **Not yet on the robot.** What to check there first:

1. the hearing test says "good" or "fair";
2. in a conversation, "stop" in the middle of a long answer stops it, and it doesn't stop by itself;
3. "Hey LittleBot" works during a song and during a video;
4. a song or story plays without crackling while a card is on the screen;
5. `scripts/diagnose.py --section audio` says how much of a processor core the ears need there: `own_ears` and
   `ears_between` should both say PASS.
