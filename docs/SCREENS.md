# Info cards: LittleBot's screen while it talks

During a voice chat LittleBot's face screen can show what was just asked: the weather, what a word
means, the key points of an explanation, a recipe one step at a time, a timer, a clock, a sum. The
screen backs up the voice: the card shows the gist and the useful details, big and readable, and the
voice says the rest. The 7" 1024x600 screen has room for more than the 3.5" one had: several points at
once, a second column, the details behind a number (see [The cards](#the-cards)), never smaller text.

LittleBot's own eyes stay on the screen, small, in a corner of the card: the **presenter**. They blink
now and then, glance at the card every few seconds, and a small mouth under them moves with the voice
(the same lip-sync the big face uses), so it looks like LittleBot is presenting the card.

Code: `littlebot/screens/` (see its `__init__.py` for the modules). The voice side (what to show for
what was asked) is `littlebot/screens/director.py` and the live voice's tools.

## How it looks

* The 1024x600 canvas, like the on-screen games: the robot's 7" screen pixel for pixel (no scaling on
  the robot; the desktop simulator scales it into its window). The games' soft pink background
  (`littlebot/games/art.py` `background`), rounded candy-coloured shapes, dark plum text. The screen
  service paints that background first, so every card sits on the same calm pink.
* The layout: the presenter top-left, the title to its right (`_kit.HEADER`, 788x112 px), and the card's
  content in a rounded panel under both (`_kit.PANEL` / `candy.PANEL`, 992x454 px); a card with a picture
  gives it a column on the right (`_kit.PIC_W`, 380 px).
* The presenter's box is `Card.presenter_box`, top-left by default (`base.PRESENTER_BOX`,
  184x106 px at (16, 12)). The eyes are the games' hosting eyes (`art.draw_eyes`: rim, gradient, big pupil, two
  catchlights) in the face's eye colour, on a little patch of LittleBot's pink face with a white rim;
  under them the real face's mouth (`face/frame.py` `mouth_edges`, `face/mouth.py` spoken shapes) at
  that size. A card may move the box but keeps it on the screen.
* Moods (`Card.mood`): `neutral`, `happy` (closed happy arcs and blush), `surprised` (wide eyes, an
  "o" mouth), `curious` (looking up a little).
* Pictures from the internet are fetched only when a card needs one (`littlebot/screens/images.py`):
  strict safe search, scaled down to at most 560x440, shown with a small credit line, never saved.

* The voice games' cards (`quiz`, `word_game`, `game_board`; docs/GAMES.md, *Voice games*) are the
  exception: a night-time game-show look (deep navy, LittleBot's cyan, white text). They are internal
  (`CardType.offered=False`): only the games show them, and they follow the live game.

* The `traffic` card (docs/TRAFFIC.md) is internal too: the traffic tool puts it up with the numbers the traffic
  service gave (the time now, the delay, the main road), so the brain never fills it in.

See them without a robot: `.venv/bin/python scripts/screen_preview.py --out /tmp/cards` renders every
card type's samples to PNGs (`--kind weather` for one kind, `--mouth 0.8` for a talking presenter).

## The cards

What each card shows on the 7" screen, and the fields the AI fills in (`*` required; the limits are each
field's JSON schema, enforced by `director.clean_spec`). New since the 3.5" screen in **bold**.

| Card | What it shows | Fields |
|---|---|---|
| `weather` | **now**: icon, temperature, conditions, feels-like, a **details column** (high / low, rain chance, wind and gusts, humidity, sunrise to sunset) and **the next 6 hours**; **a day**: high / low, **rain mm or snow cm, wind, UV in words, sunrise / sunset** and all its hours; **the week**: 7 tall tiles with **dates and rain / snow amounts**; **hour by hour**: a **temperature curve** with rain gauges | `place`, `view`, `day` (everything else comes from the forecast) |
| `clock` | a big dial and digital time, weekday, **the part of the day and the year**; another place adds the offset and **the time at home** | `place`, `timezone` |
| `timer` | **up to 4 timers**, each with **"Done at 6:42 pm"**; one gets a big ring and a side column | `seconds`\*, `label` |
| `maths` | the sum and the answer; **up to 5 working steps** beside it; conversions add **two handy equivalents** worked out on the robot | `expression`\*, `result`\*, `steps` (5 x 40), **`also`** (3 x 30) |
| `count` | objects popping in one by one, **up to 20**, in rows of ten, then "14: fourteen balls!" | `to`\* (max 20), `thing` |
| `definition` | a word: say-it, part of speech, **up to 3 meanings and 2 examples**, **"Same as" / "Opposite" chips, its origin**; a translation: **the example's meaning, other words, a tip**; spelling: big tiles, **the letter count and a tip** | `word`\*, `mode`, `say_it`, `part`, `meanings` (3), `example`, **`examples`** (2), **`synonyms`** (4), **`opposites`** (3), **`origin`**, **`example_meaning`**, **`note`**, `translation`, `language`, `picture_query` |
| `explain` | **all the points so far together** (up to 8, paged when they don't fit), each with **an optional detail line**, the newest one highlighted; **a summary** after the last; a picture beside them | `title`\*, `points`\* (8 x 90), **`details`** (8 x 80), **`summary`**, `picture_query`, `pace` |
| `recipe` | ingredients in **two columns** (14 fit on one page) with **serves, time and oven chips**; then each step big with **its tip and the next step** underneath; "Enjoy!" with the dish | `title`\*, `steps`\* (16 x 120), `ingredients` (16 x 40), `serves`, `time`, **`oven`**, **`tips`** (8 x {step, tip}), `steps_at_once`, `picture_query` |
| `facts` | a number with **up to 4 stat tiles**; a list (**up to 12, two columns**); a comparison (**up to 4 columns and 8 rows**); a profile (**5 facts and a row of stats**); a score (**with who scored**); an item; **a note** under most of them | `layout`\*, `title`, `value`, `label`, **`note`**, **`stats`** (4), `items` (12), `ordered`, `columns` (4), `rows`, `subtitle`, `facts` (5), `teams` (with **`detail`**), `status`, `kicker`, `text`, `picture_query` |
| `games` | every game in a **two-column grid** of big tiles | `ages` |

The assistant's and skills' cards (`lists`, `reminders` with the ringing alarm, `calendar`, `briefing`,
`home`, `music`, `glance`, `note`, `gallery` and its share card) and the voice games' cards (`quiz`, `word_game`,
`game_board`) are laid out for the 1024x600 screen the same way: bigger text, more on a page (an agenda grouped by
day, two columns of list items, all six smart-home tiles), tap targets of at least 90 px.

Text the AI writes is cleaned before it is drawn (`_kit.clean`): no markdown, one line, and signs the font
has no glyph for are written out ("≈" becomes "about", "→" "->"), so they never show as empty boxes.

## Dark mode

"Dark mode" / "night mode" (and "light mode", "turn off dark mode") to LittleBot, the **Dark mode** switch in its
settings panel (hold a finger still on the screen for 3 seconds) or on the dashboard's Face page set
`display.theme` to `dark` / `light` (kept across restarts). Said plainly, it switches at once without asking
the AI (`assistant/intents.py`, `chatgpt/quick.py`); otherwise the AI has the `set_screen_theme` tool.

* The face goes night blue (`face.dark_background_color`), so its eyes glow.
* Cards, games and the level bars follow it in `littlebot/games/art.py`, where colours are drawn: a pale
  surface (the background, a cream panel, a pastel tint: light and low in colour) turns dark with a hint of its
  hue (`art.surface`; a tint a little lighter than the panel, so that the row it marks stands out); text turns light
  with its hue kept, until it has at least the contrast it has on the light panels (`art.ink`: 10.5 for the plum ink,
  6.5 for colours and small print); a line between two rows, or round a panel, becomes a quiet one (`art.line`);
  bright candy colours, chips, pictures and LittleBot's eyes stay as they are, so white text on a coloured chip
  still reads.
  Text on something that stays light (a lemon chip) stays dark (`art.text(..., on=fill)`, `art.readable`).
  Cached sprites are kept per theme, so switching back and forth costs nothing.
* A card drawing with pygame directly passes its colours through `art.surface` / `art.ink` (the timer's dial,
  the kit's text blocks).

## The settings panel

Holding a finger still on the screen for 3 seconds, anywhere (the face, a card or a game: a running game stops
for it), opens LittleBot's own settings (`littlebot/screens/cards/settings.py`, kind `settings`, never offered
to the AI). From the first second a ring fills around the finger with "Settings" above it.

It is for a grown-up standing at the robot. Four big tabs on the left, a red **Close** top right; every tab but
the games is a list of rows under small headings, and drags to scroll. Every button is at least 90 px tall.

| Tab | Heading | Rows |
|---|---|---|
| **Settings** | Sound and screen | **Volume** and **Brightness** (- / a bar / + in steps of 10 %), **Dark mode**, **Upside down**, **Info cards** |
| | Resting | **Go to sleep**, **Doze when quiet** (`face.doze_enabled`), **Rest in the dark** (`face.screen_off_after_seconds`: a tap goes round 3, 10, 30 minutes and Never) |
| | Listening and looking | **Microphone** and **Camera** (the Privacy switches), **"Hey LittleBot"** (`wake.enabled`), **Follow faces** (`vision.follow_faces`) |
| | Alerts | **Battery warnings** (`power.announce_low`), **Door alerts** (`doorbell.enabled`) |
| **Apps** | Cameras | **Baby camera** ([NANIT.md](NANIT.md)), **Door camera** ([DOORBELL.md](DOORBELL.md)), the home camera, named after it (**Garage camera**, [HOME_CAMERAS.md](HOME_CAMERAS.md)): Show, and Close while it is on |
| | Photos and videos | **Photos and videos** (the gallery card), **Take a photo**, **Record a video** (Stop while it records), **Always recording** (Auto / On / Off), **Save the last 3 minutes** ([PHOTOS.md](PHOTOS.md)) |
| | Calls and phones | **WhatsApp** ([CALLS.md](CALLS.md)), **Show an iPhone**, **Show an Android phone** ([MIRRORING.md](MIRRORING.md)), **Android** ([ANDROID_ON_PI.md](ANDROID_ON_PI.md)) |
| | More | **Today** (the `glance` card, as a double tap on the face) |
| **Games** | | every on-screen game as a big tile; a tap starts it |
| **Robot** | Now | **Stop everything** (the big STOP, with what is running now), **Motors** (Arm on a second tap, not during an emergency stop; Disarm in one tap while they are armed) |
| | About LittleBot | the dashboard's address(es), the battery, the version, how long it has been on and how warm it is |
| | Care | **Test the screen** (the Face page's demo), **Restart LittleBot**, **Switch off** |

What it follows:

* **Only what this robot has.** A row is there when its feature exists on this robot and is switched on in the
  config. A feature switched off on the dashboard, not set up yet, or that can't open right now (the camera is
  off in Privacy, nothing is recorded yet) is greyed with a few words saying so, and a tap only says the same.
  LittleBot being asleep greys nothing: opening something wakes it.
  No battery, no wake word, no camera, simulated motors: no rows for them. Restart is only
  there when LittleBot runs as its service (something starts it again); Switch off also needs
  `power.allow_poweroff` ([POWER.md](POWER.md) 8.5).
* **The feature's own entry point.** A row calls what the dashboard's button or the voice's tool calls
  (`nanit.show`, `doorcam.show`, `calls.open`, `capture.take_photo`, `mirror.begin`, `android.open`,
  `robot.stop_all` ...), with `source="screen"`, so every check of the feature still applies (privacy, memory, the
  screen being busy); when the feature refuses, the panel says why in a few words.
* **A second tap** for what is disruptive: **Restart LittleBot**, **Switch off**, and switching the **Microphone**
  or the **Camera** back *on* (off is at once). The row asks in red ("Tap again to restart LittleBot") for 5
  seconds; a tap elsewhere or a drag takes the question away.
* **Arming the motors** is on the Robot tab: **Arm**, then **Yes, arm** within 5 seconds (the dashboard asks for
  typed words instead). Refused during an emergency stop. See [MOTION_SAFETY.md](MOTION_SAFETY.md).
* **Never on this screen**, because a child can end up here: deleting anything, signing in or
  out, keys, passwords, phone numbers, contacts, chats, the browser and the smart-home tiles.
* A row changes at once and the change runs on the robot's loop, never on the display thread; a change made
  elsewhere (the voice, the dashboard) shows within half a second. Outside a chat the panel goes a minute after
  the last touch, on a tap on the eyes, or on Esc.

Spec: `{"card": "settings", "tab": "settings" | "apps" | "games" | "robot"}`. Keys in the simulator: the arrows
move a highlight, Enter / space presses, page up / down scroll, Tab goes to the next tab.

## The games menu

Cards generally appear only during a voice chat (the director decides). One exception: the **games
menu** (`littlebot/screens/cards/games.py`, kind `games`): every game on the dashboard's Games page in a
two-column grid of big tiles that scrolls, each with a drawn icon, its name, a few words, the ages and a play
button.

* Opened by "show me the games" in a chat (`{"card": "games"}`; optional `"ages"`: `all`, `child` for
  the child's age, `little` or `big`). On the robot itself the games are also in its settings panel (hold a
  finger still for 3 seconds, below). A plain tap still makes LittleBot giggle: babies tap the face all the
  time.
* Drag to scroll (with a little fling), or the arrow keys (they move through the grid; Enter / space plays the highlighted game).
* Tap a game to play it: `ctx.games.start(id, source="screen")`, like the dashboard's Play button (a
  voice chat keeps talking while the game takes the screen). The game takes the screen and the menu goes;
  if it can't start, the menu says why for a moment.
* `describe()` lists the names in order, so the voice can read them out.
* Outside a chat it goes a minute after the last touch (the card's own `linger_seconds`), on a tap on
  the presenter's eyes, or on Esc.

## How a card goes away

* While a voice chat is on (the live voice or a conversation holds the face / speaker / microphone)
  the card stays. A new card replaces the old one.
* After the chat ends it stays **30 s** (`screens.linger_seconds` in the config; a card may set its
  own `linger_seconds`), then the face comes back. A new chat in those 30 s keeps it, and so does a touch
  on the card (the wait starts again).
* A **running timer** (a `sticky` card) stays until it is done, chat or no chat, and keeps LittleBot
  from falling asleep meanwhile (it publishes `screen.keep_awake` every minute). Each of these keeps the face
  awake for 90 s, and so do the ones that the mirror, the cameras, a recording (every 30 s) and a touch on a web
  page send. When they stop coming, the face dozes and the screen goes dark at the usual times: nothing has to say
  that it is over (`mirror.stopped`, `nanit.stopped`, `homecams.stopped`, `browser.closed` and the end of a
  recording end it at once).
* A running timer is **never lost to another card**. When a new card replaces it, or a video, a game or
  an activity takes the screen, it carries on behind it (`screens.behind`): it still chimes and tells
  the voice at zero, LittleBot stays awake for it, and the timer card comes back by itself once the
  screen has been free for a second (the card on top went, the video ended), or at once when a timer
  rings. Put away by hand (a tap on the eyes, Esc, "close it", the dashboard) it comes back only when a
  timer rings. A timer that already rang is let go. A new timer joins the one behind the screen, and
  the voice can still add time to it, pause it or cancel it. STOP ALL, sleep and the parent's switch
  end it.
* Sooner: a **tap on the presenter's little eyes**, "close it" to the voice, **Esc** in the
  simulator, the dashboard's *Close the card* button, or a card that has nothing more to show.
* Always: STOP ALL, LittleBot going to sleep, a game, a video or an activity starting (they take the
  screen; a game always wins over a card; a timer carries on behind them, above), and the parent
  switching cards off.

### While LittleBot sleeps

After ten quiet minutes (`system.sleep_after_idle_minutes`) LittleBot falls asleep. Until December 2026 no card could
go up then, and it said that its screen was *busy*. Now:

* A card asked for shows, over the sleeping face: a recipe from the typed chat, a note, a timer, a reminder that is
  due. It goes away as above (30 s after it came up when nobody is in a voice chat), and LittleBot sleeps on. A
  running timer keeps counting and rings.
* Talking to LittleBot on the dashboard's Assistant page **wakes it** when somebody has *its screen* open there or it
  answers out loud, and it stays awake while you go on talking. An answer that is only read on the phone wakes nobody.
* Something bigger that is asked for (a camera, the browser, a mirrored phone, WhatsApp, Android) wakes it too.
* What comes by itself still keeps quiet while it sleeps: heads-ups, and the door camera on an alert.

The screen is **busy** only while something else is on it, and LittleBot then says what: a video, a game, an activity,
the browser, a camera, WhatsApp, Android, a mirrored phone or a recording (`ScreenService.in_the_way`).

A card takes only the screen (`Resource.SCREEN`, at conversation priority). The face and speaker stay
with the voice, so a card never stops the voice; a game or a video simply takes the screen from it.
Other taps go to the card (next page, next step).

**A card's picture, full screen.** On a card with a picture (explain, facts, a word's meaning), "zoom into
that", "make the picture bigger" or "make the image take over the screen" show the picture on the whole
screen; "zoom in" again goes closer (1.5x, 2.25x, 3x: the middle of the picture), "zoom out" steps back, and
"back to the card" or a tap shows the whole card again. The screen service does it for every such card
(action `picture`, `base.PICTURE_ACTION`; words in `director._PICTURE_VIEWS` and, looser, in
`screens/picture_words.py`: "show the picture in full screen", "can I see it bigger?", "exit full screen"); the
same command heard twice within 2.5 s (the voice's hand-off and the screen director) counts once. When the voice
hands such a request over, LittleBot does it at once without the text model (`chatgpt/quick.py`), and the text
model has a `change_card` tool (offered only while a card is up, naming it and what it can do) for anything the
words miss, so it changes the card instead of making a new one or opening Google.

## The parent's switches

Dashboard → **Privacy** → *LittleBot's screen*:

| Switch | Setting | Default | What it does |
|---|---|---|---|
| Info cards on the screen during voice chats | `screens.enabled` | on | Off: the voice still answers, the screen keeps the face. Switching it off closes a card on the screen. |
| Show pictures from the internet on LittleBot's screen | `screens.web_pictures` | on | Off: cards show no pictures. On: a picture of what was asked about, found with strict safe search; only the search words are sent, nothing is kept. |

The same section shows what is on the screen now, with a button to close it.

**The browser view** is the other thing that can take the screen in a chat: only when a grown-up
explicitly says "google it" / "look it up online" / "search that in the browser" (never a card for those
words; no card is decided while it shows). Its own switch, *Allow the browser view (Google with
SafeSearch, grown-ups only)*, is in this section too. See [BROWSER.md](BROWSER.md).

`screens.enabled: false` in the config (`config/default.yaml`, `screens:` section) switches the feature
off whatever the parent chose; `linger_seconds` and `presenter_backing` live there too.

API (parent login, like every dashboard route): `GET /api/screens` (status), `POST /api/screens/close`,
`PUT /api/screens/settings` `{enabled?, web_pictures?}`, and `POST /api/screens/show` `{spec}` to try a
card from the dashboard (`{"spec": {"card": "explain", "title": "...", "points": [...]}}`).

## The screen service (`ctx.screens`)

`littlebot/screens/service.py`, `ScreenService`:

* `await show(spec, source="voice")` → `{"ok", "showing", "error"}`; errors `"disabled"`, `"no_card"` and `"busy"`
  (with `"detail"`: what has the screen, in words, e.g. "a video is playing"; `in_the_way()` says the same).
* `show_card(card, source=...)` for a card already built (`make_host()` gives the real host to build with).
* `command(action, args)` → bool, `close(reason)` → bool, `current`, `active`, `describe()`, `status()`.
* Display hooks for `face/display.py`: `render(surface, rect, dt)`, `handle_tap(nx, ny)`,
  `handle_press` / `handle_drag` / `handle_release(nx, ny)` (the finger's path: a card with an optional
  `drag(dx, dy)` method, and `drag_end()`, scrolls, and a press-and-release that didn't move is its tap;
  other cards get their tap on the press, like the games), `handle_key(name)`, `animating` (full frame rate while the card pops in, the presenter talks, or the
  card sets `animating = True`; otherwise the idle rate).
* Bus: `screen.card_shown` {kind, title, source}, `screen.card_closed` {kind, reason},
  `screen.news` {kind, title, text}, `screen.keep_awake` {kind}.
* The presenter's mouth follows `Topics.AUDIO_VISEME` ({level, shape}) from the voice.

The host a card gets: `sound(name)` and `say(text)` go through `ctx.audio` fire-and-forget (`say`
becomes `tell` while a chat is on, so a card never talks over the voice); `tell(text)` publishes
`screen.news`, which the live voice passes into the call as a quiet note; `picture(query, url)` calls
`images.fetch(ctx, query=..., url=...)` (when pictures are off, or `images.py` isn't there, it
returns a picture that is `ready` with no `surface`, as a failed fetch would: the card shows its
no-picture layout); `close()` takes the card off.

## Adding a card type

A card is a small object driven by the display loop, like a game (`littlebot/screens/base.py`):

```python
from littlebot.games import art
from littlebot.screens.base import BODY_PX, TITLE_PX, W, Card, CardType, register


class ShoppingCard(Card):
    kind = "shopping"

    def __init__(self, spec, host=None):
        super().__init__(spec, host)
        self.items = [str(i)[:40] for i in spec.get("items", [])][:5]

    def update(self, dt):           # logic only, no drawing
        super().update(dt)

    def draw(self, surf):           # the whole 1024x600 canvas; leave presenter_box free
        surf.blit(art.background(), (0, 0))
        art.blit_text(surf, self.title, TITLE_PX, (W / 2 + 90, 64))
        for i, item in enumerate(self.items):
            surf.blit(art.text(item, BODY_PX), (240, 150 + i * 56))

    def command(self, action, args):  # the voice steering it
        return False

    def describe(self):             # one line for the voice: what the screen shows
        return f"{self.title}: {len(self.items)} things"


async def _build(spec, ctx, host):  # fetch what it needs; None = nothing to show
    return ShoppingCard(spec, host) if spec.get("items") else None


register(CardType(
    kind="shopping", description="A short shopping list", build=_build, required=("title", "items"),
    fields={"title": {"type": "string"}, "items": {"type": "array", "items": {"type": "string"}}},
))

SAMPLES = [{"card": "shopping", "title": "Shopping", "items": ["Milk", "Bananas", "Nappies"]}]
```

* Put it in `littlebot/screens/cards/<kind>.py` and add the module name to `_MODULES` in
  `littlebot/screens/cards/__init__.py`.
* `fields` / `required` are what the AI fills in (JSON Schema properties); `actions` lists what
  `command()` understands, for the AI ({"next": "the next step"}).
* Set `self.mood` for the presenter, `self.sticky = True` while something runs that must outlive the
  chat (and `self.done = True` when it is over), `self.presenter_box` to move the eyes.
* Ask the host for sounds, notes to the voice and pictures; never touch the robot directly. Never
  block: `update` / `draw` / `tap` run on the display thread at up to 30 fps on a Pi 5.
* A module-level `SAMPLES` list feeds `scripts/screen_preview.py`. Test cards with `RecordingHost`
  and `littlebot/screens/preview.py` (`preview.render(card, "out.png")`).

## Readability rules

A 7" screen read across a room, or by a parent with flour on their hands. One canvas pixel is about
0.15 mm on the glass (it was 0.10 mm on the 3.5" screen), so the same numbers are half as big again:

* Text at least `BODY_PX` (36 px on the canvas, about 3.6 mm tall); titles `TITLE_PX` (52), a recipe step
  `STEP_PX` (48) or bigger; nothing smaller than `SMALL_PX` (28), and that only for labels and credits.
* At most `MAX_LINES` (8) lines of text at a time: more is paged (a tap, a swipe or "next").
* The gist and the useful details, not the transcript: a few words per line; the voice says the rest.
  Use the room for more of the answer (another point, a second column, the numbers behind it), never for
  smaller text.
* Tap targets (arrows, tiles, buttons) at least about 70 px (1 cm).
* Dark plum text on light shapes (`art.INK`), no text over busy pictures, no thin fonts.
* Keep the presenter's box free and on screen.
