# Echo lab

## ReSpeaker Lite over USB

LittleBot normally plays through a separate UACDemo USB speaker. The two-mic Lite hears that speaker
through the air. Its XMOS processor also needs the audio being played as an electrical reference.
The USB setup below sends the same mono signal to both USB outputs and listens to one measured
capture channel. The Lite handles cancellation. PipeWire routes audio, compensates for the reported
output latencies and applies a measured timing adjustment. The microphone stays open during playback.

### Separate USB speaker on the Pi

Keep the Lite connected by its XMOS USB port. **Leave the Lite's 3.5 mm jack and JST speaker connector
empty** for this test. The reference is real audio. Pause music, wait for LittleBot to finish talking,
and use the usual listening volume. Run as the desktop user in the Pi's LittleBot checkout.

```bash
.venv/bin/python scripts/respeaker_usb.py --apply
```

Allow about 90 quiet seconds. Expect short phrases from LittleBot's offline eSpeak voice, or
synthetic buzzing if the local voice is unavailable. Stay quiet through the silent end of each pass.
Omit `--apply` for measurement only. For an 11-second check of both outputs **and the microphone** use
`.venv/bin/python scripts/respeaker_usb.py --probe`. If multiple USB speakers are
connected, add `--speaker UACDemo`. Use `wpctl status` to check the names. Both capture and playback
must be available on the Lite's USB card. Use a duplex profile. Leave `audio.echo_cancel` on `auto`
and both device settings on automatic so that LittleBot uses the new endpoints.

* One temporary stereo stream drives both USB devices. The test starts with speech on both
  to let the board estimate the acoustic delay. Then it briefly withholds the reference and
  plays a two-second phrase through the USB speaker alone. It repeats this comparison after
  testing eight offsets from −25 to +70 ms. A positive value gives the Lite the reference first.
  The last phrase goes to the unused Lite output alone, with the real speaker silent.
* PipeWire can record a quiet digital copy of a speaker that sounds fine. The test checks each
  output monitor against its own solo playback, comparing the 20 ms loudness pattern and relative
  level. A damaged timing sample is excluded on both channels. A missing or inconsistent control
  stops the test. The microphone test rejects clipping, unstable or weak baseline echo, a silent mic,
  excess sound during the Lite-only phrase and incomplete captures. It compares the same words
  on each channel with its quieter speaker-only baseline. Identical channels are measured once.
* Installation requires **at least 10 dB less echo** both on those words and over all the speech
  after two seconds of adaptation, accounting for playback level. It also requires
  **zero 20 ms bursts** at the configured interruption level (0.1 when disabled). The same channel
  and offset must pass again with a different synthetic voice. These are LittleBot's trial criteria.
  They do not guarantee clean speech in every room.
* If neither channel passes, the existing audio configuration stays in place. On success the installer
  writes the PipeWire and ALSA files, restarts audio and an active LittleBot service, then checks
  the links. A failed installation restores the previous audio files. The test discards temporary
  recordings. It leaves volume, firmware and interruption settings alone.

### Verify with your voice

Run this step only after installation succeeds. A stopped calibration leaves the previous route in place.

```bash
scripts/setup_echo_cancel.sh --check
.venv/bin/python scripts/respeaker_usb.py --verify
```

The first command checks routing. The second plays through `littlebot_ec_speaker` and records
`littlebot_ec_mic`, the devices LittleBot actually uses. Stay quiet for the first playback, then
count from one to five when prompted and repeat at the same distance and volume over the next playback.
The test checks for loud echo and sustained sound above the echo in both speaking windows.
It cannot judge which words survived. Let LittleBot give a long answer, then interrupt a second
answer normally. Repeat at the loudest volume you actually use. A quiet recording with lost words
is a failed test. Rerun calibration after moving a speaker or changing the enclosure.

### If the Lite still hears the speaker

* If a playback check fails, run `--probe` at the same volume. Keep the output showing microphone
  and monitor levels, any skipped delays and the failure details. Each monitor needs to match its
  own test pattern. The two RMS numbers can differ. If either is silent, check `wpctl status`
  and the corresponding monitor input's mute and volume in the audio mixer. Avoid raising the
  physical speaker volume just to increase the monitor reading.
* If playback passes but the microphone controls fail, look at the phrase matches. They compare
  changes in loudness over time. A strong match on the Lite-only phrase could indicate a returned
  signal or a response from the chip's echo filter. A loud signal with a weak match could be room
  noise amplified by automatic gain. Neither result alone identifies the cause. The printed times
  include recorder startup, so do not use them as the speaker delay. The script also prints
  PipeWire gains along the test path as linear multipliers. A value of 1 means unchanged.
* Check that the reference and microphone are unmuted, and the real speaker is audible.
  If the microphone clips, reduce the speaker volume or move the speaker away from the microphones.
  Turning down the recording in PipeWire cannot repair distortion that already happened on the board.
* The two USB devices have independent clocks. Compensation depends on the latency they report.
  A speaker with its own buffering, distortion or gain processing may still defeat the Lite.
  For a single audio clock, keep the Lite on USB and connect **a powered speaker with analog input**
  to the Lite's 3.5 mm jack, or use its [supported speaker connector](https://wiki.seeedstudio.com/respeaker_lite_faq/#speaker-output-options).
  Start at low volume. A USB-only speaker cannot plug into the analog jack.
  Run `scripts/setup_echo_cancel.sh --respeaker-direct` followed by the two verification commands.
  This mode sends audio through the Lite alone. It skips the separate-speaker calibration.
  Choose `--mic-channel FR` to test the right channel instead of the default left.
* To restore the original software route with the robot's separate speaker connected, run
  `scripts/setup_echo_cancel.sh --speaker UACDemo --mic ReSpeaker`. Running the installer without
  either ReSpeaker option also selects WebRTC. `--remove` removes both LittleBot endpoints.
  The old `copy`, `chip` and `sweep` experiments below are for the software route.

The hardware path uses PipeWire's loopback, combine-stream and filter-chain modules. It has been
tested on PipeWire 1.4.2 and WirePlumber 0.5.8 with virtual devices. Real acoustic performance
depends on the board, speaker and room. For a manual replay of a measured setting use
`scripts/setup_echo_cancel.sh --respeaker-usb --mic-channel FL --delay-ms 20`, substituting
the channel and offset from your results. This bypasses the acoustic checks.

### Firmware evidence

[Seeed's USB build](https://github.com/respeaker/sln_voice_respeaker_lite/blob/1e37a2be2821c2cf1b98b7d3d453ad70a96be4e3/examples/ffva/ffva_ua.cmake#L6-L16)
selects USB playback as the reference. Its [USB output code](https://github.com/respeaker/sln_voice_respeaker_lite/blob/1e37a2be2821c2cf1b98b7d3d453ad70a96be4e3/examples/ffva/src/usb/usb_audio.c#L139-L150)
sends the same processed channel twice. The [default USB pipeline](https://github.com/respeaker/sln_voice_respeaker_lite/blob/1e37a2be2821c2cf1b98b7d3d453ad70a96be4e3/modules/audio_pipelines/reference/adec_alt_arch/audio_pipeline_t1.c#L86-L101)
requests delay estimation at startup. The [XMOS library it uses](https://github.com/xmos/lib_voice/blob/ac8489b62ae8f24908082a7728df56fe91fc9f28/lib_voice/src/stage1/stage1.c#L37-L70)
can switch from echo cancellation to two-mic interference cancellation after three seconds
without reference activity. Short speaker-only comparisons reduce the chance of measuring two
different processing modes. The published source may differ from a particular factory image.

[Seeed's Lite guide](https://wiki.seeedstudio.com/reSpeaker_usb_v3/) lists onboard AEC.
[The firmware repository](https://github.com/respeaker/reSpeaker_Lite) lists USB v2.0.7 and documents
the configuration interface for I²S firmware only. [Owners report weak USB cancellation](https://github.com/corus87/Respeaker-lite-on-raspberry-pi/issues/1).
The [report about removing automatic gain after noise suppression](https://github.com/respeaker/reSpeaker_Lite/issues/9)
used an ESP32 and I²S firmware. The [four-mic XVF3800](https://wiki.seeedstudio.com/respeaker_xvf3800_introduction/)
has different firmware and host controls.

The optional `scripts/echo_lab.py chip` diagnostic uses a read-only
[XMOS USB request](https://github.com/xmos/fwk_rtos/blob/develop/modules/sw_services/device_control/host/device_access_usb.c).
A response alone cannot confirm the I²S register meanings or USB write support. Calibration works without
that probe or elevated USB permissions. No firmware flash or vendor writes are involved.

## Earlier PipeWire experiments

LittleBot's own voice sometimes gets past the echo canceller, loud, and it takes it for someone talking over it.
`scripts/echo_lab.py` switches each fix on and off, alone or together, and measures what the microphone hears.
Nothing here is proven on the robot yet: that is what this page is for.

Every command below runs on the robot. From another computer, put it in quotes after
`ssh -t alisial3@littlebot.local`, for example:

```bash
ssh -t alisial3@littlebot.local "cd ~/LittleBot && .venv/bin/python scripts/echo_lab.py status"
```

### The switches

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
| `voices=family` | Only the voices on Who's who can talk over it (below). `assistant.interrupt_voices` | `voices=anyone` |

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
  can come from the board or software gain. Reduce speaker volume if the board itself clips.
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

## Only the family's voices interrupt

```bash
.venv/bin/python scripts/echo_lab.py preset family
```

Needs "Recognise family voices" switched on (dashboard, Privacy) and a voice recording for each person (dashboard,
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
The legacy test unmutes the Lite output and sets it to full volume. Leave its connectors empty.

## A way through it

1. `preset tonight`, `measure`, and one conversation where you let it talk, then interrupt it once. That is the
   starting point.
2. If the first line clips: `set mic_gain=60` (then 40), `measure` again.
3. `preset limit`, then `preset match`, then `preset copy`: measure and talk to it after each.
4. `preset chip` only if `copy` made the first line clearly quieter.
5. Keep what helped; `preset tonight` goes back.

## What isn't known

* How closely each factory firmware version matches Seeed's published USB build, and how much
  echo the board removes with a particular speaker and enclosure.
* How well it copes with the two devices' clocks drifting.
* The right `match` number. 0.7 comes from made-up voices here (its own voice 0.9 and up, clipped hard 0.7 to
  0.8, someone at 130 Hz under 0.4). The log's `match=` on the robot is what it should be set from.
* `software_ec=off` needs PipeWire's pass-through canceller (`libspa-aec-null.so`); without it the switch says so
  and changes nothing.
