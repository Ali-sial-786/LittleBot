# On-screen games

LittleBot can turn its face screen into a little games console. Eight games, in one soft-pink,
rounded, candy-coloured style; LittleBot's own eyes host every game.

| Game | id | Ages | What happens |
|---|---|---|---|
| Bubble Pop | `bubbles` | 6 months+ | Bubbles float up. Tap one: *pop* + sparkle. Tap empty space: a new bubble. Unpopped bubbles pop quietly by themselves; a golden star bubble comes by now and then. |
| Peekaboo Friends | `peekaboo` | 6 months+ | Cat, dog, duck, cow, frog and sheep hide behind three toy blocks and pop up ("Moooo!"). Tap a block to find who's hiding, tap an animal to make it giggle and hop. |
| Colour Burst | `colours` | 6 months+ | Every tap paints a splash or a smiling shape with a note (low on the left, high on the right). Paint fades after ~9 s. Idle? LittleBot paints something to invite a tap. |
| Follow the Star | `star` | 6 months+ | LittleBot's big eyes follow a smiling, twinkling star. With the camera on, the star looks at the child and LittleBot glances over every few seconds. Tap the star to catch it, or tap anywhere to send it there. |
| Memory Lights | `memory` | 3 years+ | Simon-style: four pads (circle, heart, star, diamond) light up with tones; copy the pattern, one step longer each round. A mistake shows the right pad and starts again; best round is kept. |
| Tic-Tac-Toe | `tictactoe` | 4 years+ | You are X. LittleBot always takes a win in front of it, otherwise plays perfectly only some of the time: it gets cleverer when you win and gentler when you lose. Who starts alternates. |
| Reaction Race | `reaction` | 4 years+ | LittleBot's round face goes red ("Wait..."), then green - tap! Shows milliseconds; five tries per round with best and average. Tapping early says "Too soon!" and doesn't count. |
| Rock Paper Scissors | `rps` | 4 years+ | With the camera on: tap Go (or say "go"), show rock, paper or scissors to the camera on "Shoot!" and LittleBot reads your hand on the robot (nothing is sent or kept). When it can't tell, it says why ("I couldn't see your hand") and asks what you showed; a move said as you show it counts too. Without the camera or the hand models: tap or say a choice. First to 3 wins the match ("Match point!", a celebration, then "go" for a rematch). LittleBot locks its pick in as the countdown starts, before it sees yours: at random, or in **tricky mode** ("tricky mode" / "easy mode") it learns your habits (what you play after a win or a loss, what you play most) and tries to beat them. In a voice chat it says each result itself ("I saw rock. Paper wraps rock: I win! 2 to 1 to me."). |

The little-ones games need no reading and reward every tap (nothing is ever "wrong"). They also
play by themselves, so a baby who only watches still sees bubbles pop and animals peek. They are
short on purpose (3 minutes by default) and best played together - name the colours and animals,
pop bubbles side by side. Sounds are LittleBot's gentle built-in effects at the parent's volume.

## Playing

* **On the robot**: tap the screen. Needs the touch layer (see *Touch* below).
* **Desktop simulator**: click (left button) in the face area; keys 1-9 / space / arrows work in
  the games that use them; **Esc** stops the game. All the usual simulator keys (X = STOP, E =
  motion e-stop, Q = quit) still work.
* **Dashboard** -> **Games** (in the side bar; on a phone under *More*): Play / Stop / Restart,
  the time left, and the game length (game default, 2, 3, 5 or 10 minutes; remembered in that
  browser). The big STOP button stops a game too.
* **Talking games from a button**: the nine voice games (trivia, categories, two truths and a lie, higher or
  lower, closest wins, hangman, twenty questions, riddles, would you rather) are listed next to the on-screen
  games on the dashboard's Games page ("Talking games"), in the games card and in the settings panel's Games
  tab. Play (`POST /api/games/voice/{id}/start`, `littlebot/games/voice/launch.py`) starts the game, LittleBot
  says the first words and a voice chat opens so players answer without the wake word. Party games start in
  their lobby ("who's playing?").
* **Voice**: the AI tools call `ctx.games.list()`, `await ctx.games.start(id)` and `ctx.games.stop()`.
* **Rock Paper Scissors with your hand**: needs the camera switched on (Privacy) and the hand models
  (`scripts/download_models.py hands`; the installer gets them). A few frames just after "Shoot!" are
  read on the robot (`littlebot/games/hand_sign.py`, ~30 ms each here), and the sign counts once two
  frames in a row agree. On TensorFlow's rock-paper-scissors test pictures (372 rendered hands) all were
  read right; made smaller, turned 25 degrees, mirrored or darker, 96-100% right, the rest "not sure",
  none wrong. On the robot with real hands (23-24 October 2026, 21 rounds) it read a sign in 20; the
  camera has been unplugged since, so the game is played by tap and voice until it is back.
* **In the fast voice** (`littlebot/assistant`): while a game is on, words that are only a move or "go"
  ("Rock!", "I'll go with paper", "one more time", "tricky mode") go straight to the game, never to the
  brain (which would make up its own pick); anything else ("play some jazz") is answered as usual. The
  game's ready words (`game.news`'s `say`) are said as they are, and the brain is told how the game is
  played and the score. The voice chat shares the face and speaker with the game, both ways: starting a
  game in a chat, or saying "Hey LittleBot" during a game, keeps the game on the screen.

Each game ends by itself (babies' games after 3 minutes, the others after 5 unless a length is
chosen; always between 30 s and 15 min): a short finale (confetti, LittleBot's happy eyes, a
summary like "12 bubbles popped") and then the face comes back with a happy expression.

## Touch (UNVERIFIED on the robot)

The 7" screen's capacitive touch is a USB multi-touch device: no driver, no overlay, not yet tested
on the robot - see [DISPLAY_SETUP.md](DISPLAY_SETUP.md) section 3. The compositor maps it to the
screen, and SDL delivers each touch to the window as a finger event **and** a synthesised left mouse
click (the first finger only); the display loop handles `MOUSEBUTTONDOWN`, so taps reach the games
(and the face's tap reaction) with no extra code. Things to check on the hardware:

1. `sudo evtest` shows the touchscreen and sensible coordinates.
2. Start Bubble Pop from the dashboard and tap a bubble: it should pop where you touched. If taps
   land in the wrong place, calibrate (DISPLAY_SETUP.md section 3) - targets are big (a bubble is
   about 1-1.5 cm across on the 7" glass, with some slack) but not that forgiving.
   `scripts/calibrate_touch.py` does it for you.
3. If touches do nothing at all while `evtest` works, SDL may not be synthesising mouse events
   (`SDL_HINT_TOUCH_MOUSE_EVENTS=0`); handling `FINGERDOWN` in `face/display.py` would then be needed.

Without touch the baby games still entertain on their own, and the kids' games can be played from
the desktop simulator; a phone-as-controller mode would be a possible next step.

## How it works

`littlebot/games/`:

* `catalog.py` - metadata (id, name, description, ages, audience, default minutes, emoji, how-to).
  Cheap to import; the game module is imported only when the game starts.
* `service.py` - `GamesService` (`create_service(ctx)`, registered as `ctx.games` in
  `app/robot.py`).
* `base.py` - `Game` base class and the `GameHost` interface.
* `art.py` - palette, cached anti-aliased sprites, text, LittleBot's eyes (`EyeState`,
  `draw_eyes`), particles.
* one module per game.

### Public API

```python
games.list()                            # [{id, name, description, ages, min_age_months, audience, minutes, emoji, how_to}]
await games.start("bubbles", source="voice", minutes=None)   # -> bool
games.stop()                            # truthy if a game was stopped; also `await games.stop()`
games.status()                          # {available, running, id, name, emoji, source, seconds_left, limit_seconds,
                                        #  elapsed_seconds, shared, drawn, game: {score, summary, ...}, last, last_error}
```

`start()` returns False for an unknown id or when LittleBot is busy with something more important
(a video holds the screen, the parent); `status()["last_error"]` says why in plain words. Starting
a game replaces a running one and stops a running activity. Events: `game.started`
`{id, name, source, limit_seconds, shared}` and `game.finished` `{id, name, reason, completed,
duration_seconds, summary, score}` (reasons: `completed`, `time up`, `stopped`, `parent stop`,
`stop all`, `keyboard`, `replaced`, `robot sleeping`, `preempted by <owner>`, `error`).

Dashboard API (`dashboard/routes/games_routes.py`): `GET /api/games`, `GET /api/games/status`,
`POST /api/games/{id}/start` (optional `{"minutes": 0.5..15}`; 404 unknown, 409 busy, 503 no
games), `POST /api/games/stop`.

### Screen, leases and robot state

A game takes `Resource.SCREEN` plus `FACE` and `AUDIO_OUT` at `Priority.ACTIVITY` (two leases:
screen, and face + speaker), and moves the robot to `PLAYING_ACTIVITY` so it doesn't doze off
mid-game. It ends on STOP ALL, `arbiter.preempt_all`, preemption by a video (MEDIA), an activity
(also one asked for in a chat, when the voice holds the face and the speaker), or the parent, when the robot goes to SLEEPING / ERROR / PLAYING_MEDIA, on Esc, or when its time
is up. The face is restored afterwards (eyes open, gaze released, neutral - or happy + sparkle
after a finished game; a preempting owner keeps control of the face).

Voice sharing: if a conversation lease owner (`conversation`, `live_voice`) holds the face /
speaker when a game starts - e.g. a voice tool starts a game in the middle of LittleBot's reply -
the game takes only the screen and *shares* the rest, so the reply is not cut off, and leaves the
robot state to the conversation. Likewise live voice (PARENT priority) starting during a game takes
the face / speaker while the game stays on screen. When the conversation ends, the game takes them
back. Voice features that want LittleBot's face back while a game holds it should call
`ctx.games.stop()` first.

### Display hook

`face/display.py` asks `ctx.games` each frame: while `games.active`, `games.render(window,
face_rect, dt)` draws the game *instead of* the face (overlays such as the setup code, debug and
help still draw on top), left clicks / taps go to `games.handle_tap(nx, ny)` (never falling through
to the face's giggle or the simulator's pretend camera face), keys go to `games.handle_key(name)`
first, and the frame rate is held at `display.fps`. Games draw on a 1024x600 canvas - exactly the
robot's 7" screen, so no scaling there; any other face rect (desktop window) gets a smooth-scaled
copy. Sizes grow with the canvas (`k = h / 480`, 1.25 on the 7" screen) and positions come from its
width and height; the board games use the extra width for side panels (scores, best times, the
pattern's progress). A game that throws is logged; after 30 bad frames it is stopped and the face returns.

Without a window (headless runs, tests) a small watchdog task keeps the game's clock running, so
time limits and finales still happen.

### Sounds

Games use only the built-in effects (`core.interfaces.SOUND_NAMES`), short `play_melody` notes and
`say()` for animal noises, all fire-and-forget. LittleBot's speaker plays one thing at a time, so
the host throttles: a sound is dropped when more than ~0.35 s of game audio is already queued
(speech: 1.2 s). A tap storm therefore never builds an audio backlog; the visual feedback is
always instant. Sounds that matter even when a little late (the giggle after "Moo!", Memory's
"uh-oh" after a pad's tone, the finale's "tada") pass `max_wait=` to queue for up to 1-2 s.

### Camera and speech

`host.child_gaze()` returns where LittleBot should look to look at the child (from
`vision.faces`, fresh for 2 s) - used by Follow the Star. Recognised speech (`audio.utterance`
events, and the fast voice's turns) is passed to the running game's `hear(text)`: Rock Paper Scissors
takes "rock", "paper" or "scissors" when that is all the words say. `host.tell(note, say=...)` gives a
voice chat what to say: the note for GPT-Live, which words it itself, and the ready words for the fast
voice. Games never start listening themselves.

## Adding a game

1. Subclass `littlebot.games.base.Game`; override `step(dt)` (logic), `render(surface)` (draw the
   whole 1024x600 canvas; size things from `self.w` / `self.h`), `on_tap(x, y)` (canvas pixels;
   tap targets at least ~90 px, ~110 px for babies) and optionally `on_key`, `hear`,
   `summary`, `finale_text`, `status_extra`. Keep update and draw separate; ask the host for
   sounds (`self.host.sound("pop")`).
2. Add a `GameInfo` to `catalog.GAMES`.
3. Test it headless with `RecordingHost` (see `tests/games/`).

Art tips (learned the hard way): cache every curved shape (`art.cached` + `art.supersampled`);
`pygame.draw` with an alpha colour on an SRCALPHA surface *replaces* pixels instead of blending
(use pre-mixed opaque colours, or blit); never restore a cached sprite with `set_alpha(None)` -
it switches off per-pixel blending for good (`art.blit_center` restores 255). Thick diagonal lines
come out thinner than their round caps; use `art.capsule`.

Cost on a desktop CPU: 0.6-2.5 ms per frame (update + draw); expect roughly 3-4x on the Pi 5,
well inside the 33 ms of a 30 fps frame. Colour Burst spends a few ms generating each new splash.

# Voice games (for grown-ups and the family)

Played by talking, with a card on the screen (`littlebot/games/voice`):

* **Trivia**, alone or as **Trivia Night** with named players;
* four party games for a room of people: **Categories**, **Two Truths and a Lie**, **Higher or Lower** and
  **Closest Wins**;
* **Hangman**, **Twenty Questions**, **Riddles** and **Would You Rather**.

"Hint", "skip" / "I give up", "repeat", "what's my score" and "stop the game" work in every game. "Play again" (or
"yes" to "Want another round?") starts another, with the same players and settings. "What's my high score in
trivia?" reads the scores. The toddler touch games above are separate and unchanged.

A game nobody finishes ends by itself: five minutes after its last move, on STOP ALL, and when the chat is ended with
"stop" or "goodbye" (`VoiceGames.end_quietly()`, safe from any thread). It says nothing, the score is kept, the card
leaves the screen, and a late "again" or "yes" starts nothing.

| Game | id | How it plays |
|---|---|---|
| Trivia | `trivia` | Alone: `voice_games.trivia_questions` (10) questions, A to D. With players: everyone takes turns for `voice_games.party_rounds` (3) rounds. Instant right/wrong with the answer and a one-line fun fact. 10 points a right answer, +5 from the third in a row, half after a fifty-fifty hint. A missed question can be **stolen** by the next player for 5 points. 22 topics (below) or any topic when the text model writes the questions; easy / medium / hard, for the game or per player. |
| Categories | `categories` | "A fruit beginning with P!" Name something that fits: 10 points for one on LittleBot's list, 5 for a word it doesn't know that starts with the letter ("I'll allow it!"). Two tries; a wrong letter, a word from another category ("potato is a vegetable, not a fruit") or one already said is caught. Easy, medium or hard letters. LittleBot takes "wine" for a drink, but never names or hints an alcoholic one itself. |
| Two Truths and a Lie | `two_truths` | Three statements, two true: say "one", "B" or "the second one" (or tap). 10 points for spotting the lie; a hint crosses out one truth (half points). |
| Higher or Lower | `higher_lower` | A chain from one deck (planets' sizes, years, heights, speeds...): "Earth is 12,700 km across. Saturn: bigger or smaller?" Say higher / lower (or the deck's words: "older", "taller") or tap. 10 points a right call. |
| Closest Wins | `closest_wins` | "How many keys are on a piano?" With players everyone guesses in turn, then the reveal: the closest gets 10, spot on 20, ties share. Alone: 20 for spot on, 10 within 5%, 5 within 20%; a year is judged in years (10 within 5 years, 5 within 20). Numbers are read forgivingly ("1.5 million", "four and a half billion", "nineteen sixty nine", "5k"). |
| Hangman | `hangman` | Five words a round, six lives each; the card shows the blanks, the letters tried and the hearts. "E", "is there an S", "T as in Tom", or the whole word. |
| Twenty Questions | `twenty_questions` | LittleBot thinks of an animal, food, thing, vehicle or something in nature; you ask yes/no questions (the AI answers them honestly, it knows the secret), guesses are judged on the robot: a slip ("pengin") is forgiven, but another thing never wins because it sounds alike ("parrot" for a carrot). Fewer questions, higher score. |
| Riddles | `riddles` | Five riddles; any short answer is a guess; a hint comes by itself after two misses, the answer after three. Something asked of LittleBot ("play baby shark", "good morning") is no guess: the AI does it, and the riddle waits. |
| Would You Rather | `would_you_rather` | Five pairs; LittleBot reacts with its own pick and the household tally ("most people here pick flying, 3 to 1"). Tap a side or say it. No score. |

## Party play: players, rounds, topics

Trivia and the four party games take named players. A **round** is everyone having one turn. The host calls the
next player by name, reads the scores at the end of each round ("End of round 1! Sara 20, Ali 10. Final round!")
and crowns the winner ("And the winner is... Sara, with 40 points!", or a tie). With one player or none the game
plays as before. The setup is read on the robot (`littlebot/games/voice/party.py`, no model wait). Three ways in:

1. **With the start**:
   * "let's play trivia with Ali, Sara and Dad";
   * "Ali and Sara want to play two truths and a lie";
   * "let's play trivia with Ali and Sara, give Sara movies, Ali gets easy questions, 2 rounds";
   * "can we play trivia with Ali, Sara and Dad, categories are science and history";
   * "let's play 3 rounds of trivia", "let's play trivia, hard".
2. **In a lobby** first: "trivia night" (also "quiz night", "family trivia"), or "let's play categories with the
   family / with friends". LittleBot asks who's playing; then say any of:
   * players: "Ali, Sara and Mom", "add Grandpa", "me and my dad", "Dad's out";
   * length: "three rounds", "ten questions", "a short game";
   * difficulty: "hard", "make it easier";
   * topics for everyone: "categories are science and history", "let's do movies, music and sports";
   * per player: "give Sara movies and Dad sports", "Sara gets easy movies", "hard questions for Ali",
     "Sara wants dinosaurs";
   * then "start" (or "let's go", "that's everyone"). "Just start" with nobody named plays alone.
3. **During the game**: "give Sara history", "Mom wants to play", "remove Ali", "make it harder".

**Trivia topics** (22): general, history, geography, science, space, nature, movies, TV, music, sports, food,
literature, art, tech, pop culture, nostalgia (80s, 90s & 2000s), mythology, words, brands, cars, holidays,
Canada. Many other names map onto them ("films", "planets", "animals", "the 90s", "books"). Any other topic
("dinosaurs", "Taylor Swift") is written by the text model. Offline it falls back to the nearest category or a
mix and says so ("I don't have dinosaur questions handy, so let's do a mix!").

**The host.** In a game LittleBot sounds like a game show host: the tool results and the fast-path replies carry
the host's lines, and the AI's prompt note tells it to stay warm, quick and a little theatrical, call players by
name, cheer right answers and keep it to a line or two. Its usual persona isn't changed.

### Phrases to try

* "Let's play trivia" (alone, ten questions) / "quiz me on space" / "play hard history trivia"
* "Trivia night" → "Ali, Sara and Dad" → "give Sara movies, Dad gets easy questions" → "two rounds" → "start"
* "Let's play trivia with Mom and Dad, categories are music and food, 3 rounds, hard"
* "Let's play categories with Ali and Sara" → "parrot" → "hint" → "skip"
* "Me and Dad want to play two truths and a lie" → "the second one"
* "Let's play higher or lower" → "higher" / "smaller"
* "Let's play closest wins with Ali and Sara" → "about 300" → "1.5 million"
* "What's the score", "play again", "stop the game"

**Fast.** The new voice pipeline gives the person's words to the running game first
(`VoiceGames.handle_utterance`): "B", "Paris" or "is there an E" are judged on the robot and the reply is spoken
straight away, with no model call. Only words that aren't a move ("this one's hard!") go to the AI, which sees the
game in its context. GPT-Live plays through the tools instead (`start_voice_game`, `game_answer`, `game_hint`,
`game_skip`, `stop_voice_game`, `game_scores`), whose results carry the exact words to say. `start_voice_game`
also takes `players`, `rounds`, `topics`, `player_settings` (a name with topics and a difficulty) and `setup`
(the lobby first). Answers are matched forgivingly (`answers.py`): "bee", "option b", "the second one", "two",
"jupitor", "da vinci", "nineteen sixty nine". Who changes their mind in one breath means the last one ("B, no wait, C"),
and "is it B or C?" is thinking aloud, not an answer.

**Questions.** With `voice_games.use_model_questions` on, Claude set up and the cloud allowed, Trivia asks the text
model for questions in one structured call per topic and level (6 s at most; a built-in topic starts with a bank
question and switches to the model's as they arrive). Otherwise, and whenever the model fails, the offline banks
are used: `assets/games/trivia.json` (212 questions, at least 8 per category), `categories.json`,
`two_truths.json`, `higher_lower.json` and `closest.json`. Recently asked items are remembered so a new round
doesn't repeat them. All content is clean, family-friendly.

**Scores** live in the robot's database (`voice_game_scores`: game, score, out_of, best_streak, detail,
played_at; `voice_game_seen`; `voice_game_votes`). A party game records the top score with the players' scores and
the winner ("Your best trivia: 40 points, by Sara"). Nothing said is stored.

**Settings** (`voice_games:` in config): `enabled`, `trivia_questions`, `use_model_questions`, `hangman_words`,
`riddles_per_round`, `would_you_rather_per_round`, `party_rounds` (3), `trivia_steals` (true), `sounds`.

**Cards** (internal, never offered to the AI), in a night-time game-show look (navy, cyan, white):

* `quiz`: the question and four tappable tiles, green / red on an answer. With players it adds a scores strip
  and "Sara's turn" / "Ali steals!" in the title.
* `party`: the lobby (players, with their own topic and level, and the settings), the party games' play view (a
  big letter or the options to tap), and the final ranking.
* `word_game`: blanks, letters tried, hearts.
* `game_board`: riddles, would you rather, twenty questions.

They follow the live game; a tap answers and the reply is spoken through `assistant.announce`.

Adding a voice game: subclass `littlebot.games.voice.base.VoiceGame` (`_begin`, `move`, `hint`, `skip`,
`describe`, `card_spec`), or `littlebot.games.voice.party.PartyGame` for named players (`_begin_play`, and
`player_for` / `round_banner` / `final_words` for the host). Add it to `GAMES` (and `PARTY_GAMES`) in
`littlebot/games/voice/skill.py`, and test it with `tests/games/voice_game_helpers.py`.
