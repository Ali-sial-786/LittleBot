# Echo lab: trying the fixes for LittleBot hearing itself

LittleBot's own voice sometimes gets past the echo canceller, loud, and it takes it for someone talking over it.
`scripts/echo_lab.py` switches each fix on and off, alone or together, and measures what the microphone hears.
Nothing here is proven on the robot yet: that is what this page is for.

> **Since 2026-12-24 LittleBot has its own ears** ([EARS.md](EARS.md)), which take its voice out of the microphone
> themselves, past PipeWire's echo canceller and whatever the microphone's chip makes of a copy. While they are on
> (`audio.ears: auto`), only `interrupt`, `voices` and `limit` change anything in a conversation, and the hearing
> test on the dashboard is the thing to measure with. The other switches, the presets and this page are for
> **the way before**: `.venv/bin/python scripts/set_config.py audio.ears off`, then restart LittleBot.

Every command below runs on the robot. From another computer, put it in quotes after
`ssh -t alisial3@littlebot.local`, for example:

```bash
ssh -t alisial3@littlebot.local "cd ~/LittleBot && .venv/bin/python scripts/echo_lab.py status"
```

## The switches

| Switch | What it does | Off / as it was |
|---|---|---|
| `copy=on` | Everything played also goes to the microphone board's own sound output (nothing is plugged in there), so the ReSpeaker Lite's chip knows what is playing. `audio.reference_to_mic` | `copy=off` |
| `software_ec=off` | PipeWire's own echo canceller is switched to pass-through, leaving the chip alone to cancel. Only sensible with `copy=on`. PipeWire restarts | `software_ec=on` |
| `mic_gain=60` | The microphone's level in PipeWire, in percent. Lower if the first line of a measurement shows clipping | `mic_gain=100` |
| `limit=1.5` | The voice's loud syllables are kept under 1.5 times its usual loudness. `assistant.voice_peak_ratio` | `limit=0` |
| `match=0.5` | A sound over the voice is compared with what the speaker has just played; at this match or more it is its own voice and doesn't interrupt (on since 2026-12-12). `assistant.interrupt_own_match` | `match=0` (still measured: `match=` in every log line) |
| `raised_pitch=on` | A shout interrupts only at the pitch of the voice being answered (the fix of 2026-12-11). `assistant.interrupt_raised_at_their_pitch` | `raised_pitch=off` |
| `near=0.1` | Only a sound this loud at the microphone can interrupt. `assistant.interrupt_near_level` | `near=0` |
| `interrupt=talk` | `talk`, `words` or `stop_word` (docs/ASSISTANT.md) | |
| `voices=starter` | Who can talk over it: `starter` (the one it is talking with), `family` (only people on Who's who) or `anyone` (below). `assistant.interrupt_voices` | |

```bash
.venv/bin/python scripts/echo_lab.py set copy=on limit=1.5
```

`set` saves the switches, restarts LittleBot and prints what is on.

## Named combinations

`preset NAME` sets every switch at once (the microphone's level is left as it is):

| Name | What is on |
|---|---|
| `tonight` | the fixes already made, nothing new |
| `before` | `tonight` without the last fix (`raised_pitch=off`) |
| `copy` | `tonight` + the copy to the microphone's chip |
| `chip` | the copy, and PipeWire's canceller off: the chip alone |
| `limit` | `tonight` + the voice's loud syllables evened out |
| `match` | `tonight` + sounds that match what it played don't interrupt |
| `limit+match` | both |
| `all` | copy + limit + match |
| `anyone` / `family` | `tonight`, and anybody's voice can talk over it / only those on Who's who (below) |

```bash
.venv/bin/python scripts/echo_lab.py preset copy
```

## Measuring

With the room quiet and LittleBot not talking:

```bash
.venv/bin/python scripts/echo_lab.py measure
```

It plays 20 seconds of a made-up voice (about LittleBot's pitch, with some syllables twice as loud) through the
speaker and records the microphone twice: as PipeWire gets it, and after PipeWire's canceller. Then:

* **The microphone as PipeWire gets it**: how loud its own voice arrives, and whether it **clips**. Clipping here
  means the microphone itself is overloaded: nothing after it can cancel that. Try `mic_gain` lower, or `limit`.
  With `copy=on` this line is already after the chip: compare it with the same line under `copy=off`.
* **After PipeWire's echo canceller**: what LittleBot hears. Lower is better.
* **Moments loud enough to interrupt**: 20 ms pieces at 0.1 or more. The aim is 0.
* **End against the start (drift)**: with `copy=on`, more than about +3 dB says the two devices' clocks are
  drifting apart. `measure --seconds 60` shows it better.

Every measurement is kept with the switches that were on:

```bash
.venv/bin/python scripts/echo_lab.py results
```

The made-up voice isn't LittleBot's real one. The real test is a conversation: after each answer the log has one
line with the switches (`setup=`), what the microphone heard, and what cut in:

```bash
grep -a 'barge-in' ~/LittleBot/data/logs/littlebot.log | tail -25
```

In those lines `match=` is how alike a sound was to what the speaker had just played (its own voice should be
high, you talking low), `clipped_pct` how often the microphone clipped, `limited_pct` how much of the voice the
limiter turned down, and `taken=` how often something cut in.

## Whose voice interrupts

* `starter` (the default since 2026-12-24): the one LittleBot is talking with, whoever that is. Its ears follow that
  voice from "Hey LittleBot" on; somebody else, or the television, doesn't stop it (docs/ASSISTANT.md, "One person at a
  time").
* `anyone`: anybody who talks makes it stop and listen. If it wasn't the one it is talking with
  (`assistant.listen_to: starter`), it carries on where it stopped.
* `family`: only people on Who's who. This was the default from 2026-12-13 to 2026-12-24.

`family` needs "Recognise family voices" switched on (dashboard, Privacy) and a voice recording for each person (dashboard,
Profile, Who's who). When LittleBot pauses for a voice, what that voice says in the next second or two is compared
with the family's voiceprints. One of them: as before. Anyone else (a guest, the TV): it plays on and their words
are passed over. Too little speech to tell, or a game waiting for anyone's answer: as before. "Stop" still works
for everyone. Each decision is one log line with its scores:

```bash
grep -a 'family voice' ~/LittleBot/data/logs/littlebot.log | tail -20
```

`closest=` is how alike the voice was to the nearest person's voiceprint; `assistant.interrupt_voice_score` (0.4)
is what it has to reach when voice recognition isn't sure who it is.

## Everything in one go

```bash
.venv/bin/python scripts/echo_lab.py sweep
```

It switches to each sound setup in turn (tonight's, the microphone at 60%, the copy to the chip, the copy with the
microphone at 60%, the chip alone), restarts LittleBot, measures, and at the end goes back to tonight's setup and
prints the table. About 5 minutes with the room quiet. `limit` and `match` aren't in it: they act on LittleBot's
own talking, so they are judged from a conversation's log lines (below).

## What the microphone's chip does

```bash
.venv/bin/python scripts/echo_lab.py channels
```

Three short recordings of the microphone board's two channels, each on its own: the test voice on the speaker
only, on the speaker and also played to the chip, and played to the chip only (the speaker silent). It prints the
board's firmware version and what it found: whether the two channels differ, whether what is played to the chip
comes straight back on a channel, and whether the chip takes its own voice out when it is given the sound.
About a minute; it changes no settings.

## A way through it

1. `preset tonight`, `measure`, and one conversation where you let it talk, then interrupt it once. That is the
   starting point.
2. If the first line clips: `set mic_gain=60` (then 40), `measure` again.
3. `preset limit`, then `preset match`, then `preset copy`: measure and talk to it after each.
4. `preset chip` only if `copy` made the first line clearly quieter.
5. Keep what helped; `preset tonight` goes back.

## What isn't known

* Whether the ReSpeaker Lite's chip uses sound played to it as its reference at all. Seeed's pages don't say, and
  owners report its echo cancelling often does little even with a speaker on its own connector.
* How well it copes with the two devices' clocks drifting.
* The right `match` number. 0.7 comes from made-up voices here (its own voice 0.9 and up, clipped hard 0.7 to
  0.8, someone at 130 Hz under 0.4). The log's `match=` on the robot is what it should be set from.
* `software_ec=off` needs PipeWire's pass-through canceller (`libspa-aec-null.so`); without it the switch says so
  and changes nothing.
