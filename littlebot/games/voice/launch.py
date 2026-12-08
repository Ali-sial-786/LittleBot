"""Start a voice game from a button (the dashboard's Games page, the games card, the settings panel's Games tab).

A voice game is normally asked for out loud ("let's play trivia"). From a button there is nobody talking yet, so
``launch`` starts the game (party games in their lobby: "who's playing?"), has LittleBot say its first words and
opens a voice chat so the players can answer without the wake word. In a chat that is already open the words are
said there. ``VOICE_GAMES`` describes each game for the lists (the same shape as the on-screen games' catalog).
"""

from __future__ import annotations

import logging
from typing import Any

from littlebot.games.catalog import GameInfo

log = logging.getLogger("littlebot.games.voice")

OFF = "Voice games are switched off."
NO_VOICE = "LittleBot's voice isn't set up, so it can't play talking games yet."


def _info(gid: str, name: str, description: str, ages: str, months: int, emoji: str, how_to: str) -> GameInfo:
    return GameInfo(gid, name, description, ages, months, "big", 10.0, emoji, how_to, "", "")


VOICE_GAMES: tuple[GameInfo, ...] = (
    _info("trivia", "Trivia", "Quiz questions on any topic, for one player or a whole group taking turns.",
          "5 years+", 60, "❓", "LittleBot asks who is playing, then reads the questions. Say or tap your answer."),
    _info("categories", "Categories", "Name as many things in a category as you can before time runs out.",
          "6 years+", 72, "🗂️", "Take turns: LittleBot names a category and counts what you say."),
    _info("two_truths", "Two Truths and a Lie", "Three statements, one is made up. Spot the lie.",
          "7 years+", 84, "🤥", "LittleBot reads three facts. Say which one is the lie."),
    _info("higher_lower", "Higher or Lower", "Is the next number higher or lower? Keep your streak going.",
          "6 years+", 72, "↕️", "LittleBot gives a fact with a number. Say higher or lower for the next one."),
    _info("closest_wins", "Closest Wins", "Everyone guesses a number. The closest guess takes the point.",
          "7 years+", 84, "🎯", "LittleBot asks a how-many question. Each player says a number."),
    _info("hangman", "Hangman", "Guess the hidden word one letter at a time.",
          "6 years+", 72, "🔤", "Say a letter, or guess the whole word."),
    _info("twenty_questions", "Twenty Questions", "LittleBot thinks of something. Find out what with yes or no "
          "questions.", "5 years+", 60, "🕵️", "Ask yes or no questions, then guess what it is."),
    _info("riddles", "Riddles", "LittleBot asks a riddle. Take a guess, or ask for a hint.",
          "5 years+", 60, "🧩", "Say your answer, or say hint."),
    _info("would_you_rather", "Would You Rather", "Silly choices to talk about together. No wrong answers.",
          "4 years+", 48, "🤔", "LittleBot gives two choices. Say which one you'd pick."),
)
VOICE_IDS = frozenset(g.id for g in VOICE_GAMES)


def _skill(ctx: Any) -> Any:
    hub = getattr(ctx, "skills", None)
    return hub.get("voice_games") if hub is not None and hasattr(hub, "get") else None


def available(ctx: Any) -> bool:
    """Voice games can be started on this robot (the skill is there and switched on)."""
    skill = _skill(ctx)
    try:
        return skill is not None and bool(skill.available())
    except Exception:  # noqa: BLE001
        return False


def listing(ctx: Any) -> list[GameInfo]:
    """The voice games this robot knows, for the lists (none when they are off)."""
    skill = _skill(ctx)
    if skill is None or not available(ctx):
        return []
    try:
        known = {str(g.get("id")) for g in skill.status().get("games", [])}
    except Exception:  # noqa: BLE001
        known = set(VOICE_IDS)
    return [g for g in VOICE_GAMES if g.id in known]


def running(ctx: Any) -> dict[str, Any] | None:
    """The running voice game's status, or None."""
    skill = _skill(ctx)
    g = getattr(skill, "active", None) if skill is not None else None
    try:
        return dict(g.status()) if g is not None else None
    except Exception:  # noqa: BLE001
        return None


async def launch(ctx: Any, game_id: str, *, source: str = "screen") -> dict[str, Any]:
    """Start ``game_id`` and get LittleBot talking: ``{"ok", "error", "say", "listening"}``. Never raises."""
    skill = _skill(ctx)
    if game_id not in VOICE_IDS or skill is None:
        return {"ok": False, "error": "Unknown game."}
    if not available(ctx):
        return {"ok": False, "error": OFF}
    from littlebot.assistant import voice_front  # noqa: PLC0415
    from littlebot.games.voice.skill import PARTY_GAMES  # noqa: PLC0415

    assistant = getattr(ctx, "assistant", None)
    if assistant is None:
        return {"ok": False, "error": NO_VOICE}
    screen = getattr(ctx, "games", None)
    if getattr(screen, "active", False):  # one game at a time: the game on the screen goes first
        try:
            screen.stop("a voice game started")
        except Exception:  # noqa: BLE001
            log.debug("could not stop the on-screen game", exc_info=True)
    try:
        reply = await skill.start_game(game_id, lobby=game_id in PARTY_GAMES)
    except Exception:  # noqa: BLE001
        log.exception("starting the voice game %s from %s failed", game_id, source)
        return {"ok": False, "error": "LittleBot can't start that game right now."}
    say = str(getattr(reply, "say", "") or "")
    if getattr(skill, "active", None) is None:
        return {"ok": False, "error": say or "LittleBot can't start that game right now."}
    log.info("voice game %s started from %s", game_id, source)
    listening = False
    try:
        session = getattr(assistant, "_session", None)
        if session is not None and not session.ended:
            session.announce(say)
            listening = True
        elif voice_front(ctx) is assistant:
            res = await assistant.start_session(parent_present=True, source=source, opening=say)
            listening = bool(res.get("ok"))
            if not listening:
                log.info("voice game %s: no voice chat (%s); it says the first words anyway", game_id,
                         res.get("error"))
        if not listening:
            await assistant.speak(say)
    except Exception:  # noqa: BLE001
        log.exception("the voice game %s started, but its first words failed", game_id)
    return {"ok": True, "say": say, "listening": listening}


__all__ = ["NO_VOICE", "OFF", "VOICE_GAMES", "VOICE_IDS", "available", "launch", "listing", "running"]
