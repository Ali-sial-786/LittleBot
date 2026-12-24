"""The talking games on the dashboard's Games page and LittleBot's screen: listed, started from a button (LittleBot
says the first words and listens), stopped."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from littlebot.games.voice import launch as voice
from littlebot.games.voice.skill import GAMES, VoiceGames
from littlebot.screens.cards.games import _starter, everything
from test_dashboard_assistant import _install


def _games(dctx: Any) -> VoiceGames:
    skill = VoiceGames(dctx, model=False)
    dctx.skills = SimpleNamespace(get=lambda name: skill if name == "voice_games" else None)
    return skill


def test_every_voice_game_has_a_tile() -> None:
    assert set(GAMES) == voice.VOICE_IDS


async def test_the_games_page_lists_the_talking_games(authed, dctx) -> None:
    _games(dctx)
    res = (await authed.get("/api/games")).json()
    assert {g["id"] for g in res["voice"]} == set(GAMES)
    assert res["voice_running"] is None
    assert all(g["name"] and g["description"] and g["how_to"] for g in res["voice"])


async def test_play_starts_the_game_and_littlebot_talks(authed, dctx) -> None:
    skill = _games(dctx)
    svc = _install(dctx)
    dctx.privacy.set(cloud_enabled=True)
    r = await authed.post("/api/games/voice/riddles/start")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] and body["say"] and body["voice_running"]["game"] == "riddles"
    assert skill.active is not None and skill.active.id == "riddles"
    if body["listening"]:  # the chat it opened says the first words itself
        session = svc._session
        assert session is not None and session.opening == body["say"]
    assert (await authed.get("/api/games")).json()["voice_running"]["game"] == "riddles"
    r = await authed.post("/api/games/voice/stop")
    assert r.json() == {"ok": True, "stopped": True}
    assert skill.active is None
    await svc.stop_session("test over")


async def test_a_party_game_starts_in_its_lobby(authed, dctx) -> None:
    skill = _games(dctx)
    svc = _install(dctx)
    dctx.privacy.set(cloud_enabled=True)
    r = await authed.post("/api/games/voice/trivia/start")
    assert r.status_code == 200, r.text
    assert "play" in r.json()["say"].lower()  # "who's playing?"
    assert skill.active is not None and skill.active.id == "trivia"
    await svc.stop_session("test over")


async def test_an_unknown_voice_game_is_refused(authed, dctx) -> None:
    _games(dctx)
    assert (await authed.post("/api/games/voice/chess/start")).status_code == 404


async def test_the_screen_lists_and_starts_them_too(dctx) -> None:
    skill = _games(dctx)
    _install(dctx)
    dctx.privacy.set(cloud_enabled=True)
    ids = [g.id for g in everything(dctx)]
    assert "bubbles" in ids and set(GAMES) <= set(ids)
    start = _starter(dctx)
    assert start is not None
    got: list[tuple[bool, str]] = []
    start("hangman", lambda ok, why: got.append((ok, why)))
    for _ in range(100):
        if got:
            break
        await asyncio.sleep(0.05)
    assert got == [(True, "")]
    assert skill.active is not None and skill.active.id == "hangman"
    await dctx.assistant.stop_session("test over")
