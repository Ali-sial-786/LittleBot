"""The assistant (littlebot/assistant) from the phone: which voice is on and why, type to LittleBot, have it say
something (intercom), send a note to its screen, what its skills hold (lists, reminders, memories ...), and
Spotify (connect, disconnect, what plays; ``/api/assistant/spotify/...``) and where music plays from.

Keys are never returned: only whether each one is set (Spotify: only whether it is connected).
"""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import Field, field_validator

from littlebot.dashboard.deps import DashState, get_dash, log
from littlebot.dashboard.models import Body, clean_text
from littlebot.dashboard.routes.screens_routes import why_not_shown
from littlebot.dashboard.scrub import scrub

router = APIRouter(prefix="/api/assistant", tags=["assistant"])

UNAVAILABLE = "The assistant isn't running."


class ChatBody(Body):
    text: str = Field(..., min_length=1, max_length=2000)
    speak: bool = False  # also say the answer out loud

    @field_validator("text")
    @classmethod
    def _text(cls, v: str) -> str:
        return clean_text(v, max_len=2000)


TALK_MAX_BYTES = 8_000_000  # a recording from the phone: well over a minute in any format
TALK_MAX_SECONDS = 60
TALK_PATH = "/api/assistant/talk"


class SayBody(Body):
    text: str = Field(..., min_length=1, max_length=400)

    @field_validator("text")
    @classmethod
    def _text(cls, v: str) -> str:
        return clean_text(v, max_len=400)


class NoteBody(Body):
    text: str = Field(..., min_length=1, max_length=400)
    title: str = Field(default="Message", max_length=60)
    say: bool = False  # read it out too

    @field_validator("text", "title")
    @classmethod
    def _clean(cls, v: str) -> str:
        return clean_text(v, max_len=400)


def _assistant(dash: DashState) -> Any:
    svc = getattr(dash.ctx, "assistant", None)
    if svc is None:
        raise HTTPException(status_code=503, detail=UNAVAILABLE)
    return svc


def _skills(dash: DashState) -> list[dict[str, Any]]:
    hub = getattr(dash.ctx, "skills", None)
    if hub is None:
        return []
    out: list[dict[str, Any]] = []
    for skill in getattr(hub, "skills", []):
        try:
            entry = dict(skill.status())
            entry["now"] = str(skill.context_note() or "") if skill.available() else ""
        except Exception:  # noqa: BLE001 - one broken skill never breaks the page
            entry = {"name": getattr(skill, "name", "?"), "available": False}
        out.append(entry)
    return out


@router.get("")
async def assistant_info(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    svc = getattr(dash.ctx, "assistant", None)
    status = svc.status() if svc is not None else {"available": False, "active": False}
    live = getattr(dash.ctx, "live", None)
    return scrub({"assistant": status, "live_active": bool(live is not None and live.status().get("active")),
                  "skills": _skills(dash),
                  "privacy": {"cloud_enabled": dash.ctx.privacy.cloud_enabled,
                              "microphone_enabled": dash.ctx.privacy.microphone_enabled,
                              "offline_mode": dash.ctx.config.is_offline}})


@router.post("/chat")
async def chat(body: ChatBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    svc = _assistant(dash)
    res = await svc.handle_text(body.text, speak=body.speak, source="dashboard")
    if res.get("error") in ("offline", "cloud_off"):
        raise HTTPException(status_code=403, detail="Cloud communication is off (Privacy page)."
                            if res["error"] == "cloud_off" else "LittleBot is in offline mode.")
    return scrub(res)


@router.post("/talk")
async def talk(request: Request, speak: bool = Query(False), stream: bool = Query(False),
               voice: bool = Query(False), dash: DashState = Depends(get_dash)) -> Any:
    """Talk to LittleBot through the phone: the request body is one recording from the dashboard's microphone
    button (webm, m4a, wav ...). It is turned into words on the robot's usual speech-to-text and answered like a
    typed message: ``heard`` is what LittleBot understood. ``speak``: LittleBot also says the answer. The recording
    is never kept."""
    from littlebot.assistant.speech import SpeechError  # noqa: PLC0415
    from littlebot.audio import wake_clips  # noqa: PLC0415

    svc = _assistant(dash)
    if dash.ctx.config.is_offline or not dash.ctx.privacy.cloud_enabled:
        raise HTTPException(status_code=403, detail="LittleBot is in offline mode." if dash.ctx.config.is_offline
                            else "Cloud communication is off (Privacy page).")
    data = await request.body()
    if not data:
        raise HTTPException(status_code=422, detail="No recording came.")
    if len(data) > TALK_MAX_BYTES:
        raise HTTPException(status_code=413, detail="That recording is too long: keep it under a minute.")
    try:
        pcm = await asyncio.to_thread(wake_clips.decode, data)
    except wake_clips.ClipError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    finally:
        del data
    samples = pcm[: TALK_MAX_SECONDS * wake_clips.RATE].astype("float32") / 32768.0
    if len(samples) < wake_clips.RATE // 4:
        raise HTTPException(status_code=422, detail="That was too short: talk a little longer.")
    import time  # noqa: PLC0415

    t_stt = time.monotonic()
    try:
        heard = await svc.transcribe_clip(samples)
    except SpeechError as e:
        log.warning("dashboard: talk: speech-to-text failed (%s)", e.kind)
        raise HTTPException(status_code=503, detail="LittleBot couldn't turn that into words right now "
                            "(its speech-to-text isn't working). Type it instead.") from None
    if not heard.strip():
        return {"heard": "", "reply": "", "tools": [], "error": "nothing_heard"}
    heard_ms = int((time.monotonic() - t_stt) * 1000)
    log.info("dashboard: talked through the phone (%.1f s, %d words; into words in %d ms)",
             len(samples) / wake_clips.RATE, len(heard.split()), heard_ms)
    if not stream:
        res = await svc.handle_text(heard, speak=speak, source="dashboard")
        return scrub({**res, "heard": heard})
    return StreamingResponse(_talk_events(svc, heard, speak=speak, voice=voice, heard_ms=heard_ms), media_type="application/x-ndjson",
                             headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"})


async def _talk_events(svc: Any, heard: str, *, speak: bool, voice: bool, heard_ms: int = 0) -> Any:
    """One JSON object a line, as things are ready: ``{"heard"}``, then ``{"sentence"}`` for each sentence of the
    answer, ``{"audio"}`` (that sentence in LittleBot's voice, when ``voice``: a base64 WAV) and at last
    ``{"done": true, reply, tools, ...}``. The phone shows and plays the first sentence while the rest is written."""
    import json  # noqa: PLC0415

    def line(obj: dict[str, Any]) -> bytes:
        return (json.dumps(scrub(obj)) + "\n").encode()

    import time  # noqa: PLC0415

    yield line({"heard": heard})
    t0 = time.monotonic()
    first: dict[str, int] = {}  # ms from the words being known to the first sentence and its sound
    out: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
    to_say: asyncio.Queue[str | None] = asyncio.Queue()

    def on_sentence(text: str) -> None:
        out.put_nowait(("sentence", text))
        if voice:
            to_say.put_nowait(text)

    async def speaker() -> None:  # one sentence after another, in order
        while (text := await to_say.get()) is not None:
            try:
                out.put_nowait(("audio", await _voice_wav(svc, text)))
            except Exception as e:  # noqa: BLE001 - the phone uses its own voice for that sentence
                log.info("dashboard: talk: voice for the phone failed (%s)", getattr(e, "kind", type(e).__name__))
                out.put_nowait(("no_audio", text))

    async def think() -> None:
        try:
            res = await svc.handle_text(heard, speak=speak, source="dashboard", on_sentence=on_sentence)
        except Exception:  # noqa: BLE001
            log.exception("dashboard: talk failed")
            res = {"reply": "", "tools": [], "error": "failed"}
        to_say.put_nowait(None)
        await voices
        out.put_nowait(("done", res))

    voices = asyncio.ensure_future(speaker())
    brain = asyncio.ensure_future(think())
    try:
        while True:
            kind, value = await out.get()
            if kind == "done":
                log.info("dashboard: talk answered (into words %d ms, first sentence +%s ms, its sound +%s ms)",
                         heard_ms, first.get("sentence", "-"), first.get("audio", "-"))
                yield line({**value, "done": True, "heard": heard, "heard_ms": heard_ms,
                            "first_ms": first.get("sentence"), "sound_ms": first.get("audio")})
                return
            first.setdefault(kind, int((time.monotonic() - t0) * 1000))
            if kind == "audio":  # sound, not words: scrubbing would take the long base64 for a secret
                yield (json.dumps({"audio": value}) + "\n").encode()
            else:
                yield line({kind: value})
    finally:
        for t in (brain, voices):
            if not t.done():
                t.cancel()


async def _voice_wav(svc: Any, text: str) -> str:
    import numpy as np  # noqa: PLC0415

    tts = svc.tts()
    chunks = [np.asarray(c, dtype=np.float32) async for c in tts.stream(text)]
    if not chunks:
        raise RuntimeError("no sound")
    return _wav_base64(np.concatenate(chunks), int(getattr(tts, "sample_rate", 48000)))


@router.post("/hush")
async def hush(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    """Stop LittleBot saying the answer to a dashboard question (the phone's Talk: they talked over it)."""
    return {"ok": True, "stopped": bool(_assistant(dash).hush())}


class VoiceBody(Body):
    text: str = Field(..., min_length=1, max_length=1500)

    @field_validator("text")
    @classmethod
    def _text(cls, v: str) -> str:
        return clean_text(v, max_len=1500)


def _wav_base64(samples: Any, rate: int) -> str:
    """Float32 mono speech as a small WAV (16-bit, at most 24 kHz), base64 for a JSON answer."""
    import base64  # noqa: PLC0415
    import io  # noqa: PLC0415
    import wave  # noqa: PLC0415

    import numpy as np  # noqa: PLC0415

    a = np.asarray(samples, dtype=np.float32).reshape(-1)
    while rate > 24000 and rate % 2 == 0:  # halve: speech keeps all it needs
        a = (a[: len(a) // 2 * 2].reshape(-1, 2).mean(axis=1))
        rate //= 2
    pcm = (np.clip(a, -1.0, 1.0) * 32767.0).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(rate))
        w.writeframes(pcm.tobytes())
    return base64.b64encode(buf.getvalue()).decode("ascii")


@router.post("/voice")
async def voice(body: VoiceBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    """An answer in LittleBot's own voice, for the phone to play ("Spoken answer: this phone"): a WAV in base64.
    Nothing plays on the robot."""
    import numpy as np  # noqa: PLC0415

    svc = _assistant(dash)
    if dash.ctx.config.is_offline or not dash.ctx.privacy.cloud_enabled:
        raise HTTPException(status_code=403, detail="LittleBot's voice needs cloud communication (Privacy page).")
    try:
        tts = svc.tts()
        chunks = [np.asarray(c, dtype=np.float32) async for c in tts.stream(body.text)]
        rate = int(getattr(tts, "sample_rate", 48000))
    except Exception as e:  # noqa: BLE001 - the phone falls back to its own voice
        log.info("dashboard: voice for the phone failed (%s)", getattr(e, "kind", type(e).__name__))
        raise HTTPException(status_code=503, detail="LittleBot's voice isn't available right now.") from None
    if not chunks:
        raise HTTPException(status_code=503, detail="LittleBot's voice isn't available right now.")
    return {"audio": _wav_base64(np.concatenate(chunks), rate), "type": "audio/wav"}


@router.post("/say")
async def say(body: SayBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    """Intercom: LittleBot says ``text`` now (in its assistant voice when it can)."""
    svc = _assistant(dash)
    log.info("dashboard: intercom message (%d characters)", len(body.text))
    from littlebot.skills.base import announce  # noqa: PLC0415

    announce(dash.ctx, body.text, kind="intercom")
    return {"ok": True, "queued": True, "active": bool(svc.status().get("active"))}


@router.post("/note")
async def note(body: NoteBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    """Send a note to LittleBot's screen (and optionally read it out)."""
    screens = getattr(dash.ctx, "screens", None)
    if screens is None:
        raise HTTPException(status_code=503, detail="LittleBot's screen cards are unavailable.")
    res = await screens.show({"card": "note", "title": body.title or "Message", "text": body.text}, source="dashboard")
    if not res.get("ok"):
        raise HTTPException(status_code=409, detail=why_not_shown(res))
    if body.say:
        from littlebot.skills.base import announce  # noqa: PLC0415

        announce(dash.ctx, body.text, kind="intercom")
    return {"ok": True}


class TickBody(Body):
    list: str = Field(..., min_length=1, max_length=60)
    id: int = Field(..., ge=0)


class IdBody(Body):
    id: int = Field(..., ge=0)


def _skill(dash: DashState, name: str) -> Any:
    hub = getattr(dash.ctx, "skills", None)
    skill = hub.get(name) if hub is not None and hasattr(hub, "get") else None
    if skill is None:
        raise HTTPException(status_code=503, detail=f"The {name} skill isn't running.")
    return skill


@router.get("/data")
async def data(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    """What LittleBot keeps for the family: memories, lists and upcoming reminders (on the robot only)."""
    hub = getattr(dash.ctx, "skills", None)
    get = (lambda n: hub.get(n)) if hub is not None and hasattr(hub, "get") else (lambda n: None)
    out: dict[str, Any] = {"memories": [], "lists": [], "reminders": []}
    memory, lists, reminders = get("memory"), get("lists"), get("reminders")
    try:
        if memory is not None:
            out["memories"] = memory.entries()
        if lists is not None:
            out["lists"] = [{"name": name, "items": [{"id": int(i["id"]), "item": str(i["item"])}
                                                     for i in lists.items(name)]} for name, _ in lists.names()]
        if reminders is not None:
            out["reminders"] = [it.as_dict() for it in reminders.upcoming()]
    except Exception:  # noqa: BLE001 - never break the page
        log.exception("assistant data failed")
    return scrub(out)


@router.post("/lists/tick")
async def list_tick(body: TickBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    gone = _skill(dash, "lists").tick_off(body.list, body.id)
    return {"ok": gone is not None}


@router.post("/memories/forget")
async def memory_forget(body: IdBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    _skill(dash, "memory").delete(body.id)
    return {"ok": True}


@router.post("/reminders/cancel")
async def reminder_cancel(body: IdBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    rem = _skill(dash, "reminders")
    item = rem.item(body.id)
    if item is None:
        raise HTTPException(status_code=404, detail="That reminder is already gone.")
    rem.cancel([item])
    return {"ok": True}


@router.post("/glance")
async def glance(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    screens = getattr(dash.ctx, "screens", None)
    if screens is None:
        raise HTTPException(status_code=503, detail="LittleBot's screen cards are unavailable.")
    res = await screens.show({"card": "glance"}, source="dashboard")
    if not res.get("ok"):  # (the page says "Shown on LittleBot." to anything else)
        raise HTTPException(status_code=409, detail=why_not_shown(res))
    return {"ok": True, "error": None}


@router.post("/session/start")
async def session_start(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    svc = _assistant(dash)
    res = await svc.start_session(parent_present=True, source="dashboard")
    if not res.get("ok"):
        code = 409 if res.get("error") in ("already_running", "busy") else 403
        raise HTTPException(status_code=code, detail=res.get("detail") or "The assistant can't start right now.")
    return scrub(res)


@router.post("/session/stop")
async def session_stop(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    svc = _assistant(dash)
    return scrub(await svc.stop_session("stopped from the dashboard"))


@router.post("/history/clear")
async def history_clear(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    svc = _assistant(dash)
    svc.history.clear()
    return {"ok": True}


# ---------------------------------------------------------------- Spotify (littlebot/skills/spotify.py, docs/SPOTIFY.md)
# Connecting: the Client ID of the owner's app on developer.spotify.com, then the authorize URL (opened in a new tab)
# and the address the browser lands on afterwards (pasted back here). Tokens are never returned: only whether
# Spotify is connected.

class SpotifyClientIdBody(Body):
    client_id: str = Field(..., min_length=1, max_length=80)


class SpotifyConnectBody(Body):
    client_id: str | None = Field(default=None, max_length=80)


class SpotifyFinishBody(Body):
    url: str = Field(..., min_length=1, max_length=4000)


class SpotifyControlBody(Body):
    action: Literal["pause", "resume", "next", "previous", "volume_up", "volume_down"]


class MusicProviderBody(Body):
    provider: Literal["auto", "spotify", "youtube"]


def _spotify(dash: DashState) -> Any:
    from littlebot.skills.spotify import get_spotify  # noqa: PLC0415

    sp = get_spotify(dash.ctx)
    if sp is None:
        raise HTTPException(status_code=503, detail="The Spotify skill isn't running.")
    return sp


def _online(dash: DashState) -> None:
    if dash.ctx.config.is_offline:
        raise HTTPException(status_code=403, detail="LittleBot is in offline mode, so it can't reach Spotify.")
    if not dash.ctx.privacy.cloud_enabled:
        raise HTTPException(status_code=403, detail="Spotify needs cloud communication: switch it on in Privacy.")


@router.get("/spotify")
async def spotify_info(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    """Connected or not, the Client ID, whether LittleBot's receiver is visible, and what it plays (no token)."""
    sp = _spotify(dash)
    return scrub(await sp.refresh())


@router.post("/spotify/client_id")
async def spotify_client_id(body: SpotifyClientIdBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    from littlebot.skills.spotify import SpotifyError  # noqa: PLC0415

    try:
        cid = _spotify(dash).set_client_id(body.client_id)
    except SpotifyError as e:
        raise HTTPException(status_code=400, detail=_capital(str(e))) from None
    return {"ok": True, "client_id": cid}


@router.post("/spotify/connect")
async def spotify_connect(body: SpotifyConnectBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    """Start the sign-in: Spotify's authorize URL, for a new tab (long, and nothing secret in it: not scrubbed)."""
    from littlebot.skills.spotify import REDIRECT_URI, SpotifyError  # noqa: PLC0415

    sp = _spotify(dash)
    _online(dash)
    try:
        url = sp.begin_connect(body.client_id)
    except SpotifyError as e:
        raise HTTPException(status_code=400, detail=_capital(str(e))) from None
    log.info("dashboard: Spotify sign-in started")
    return {"ok": True, "url": url, "redirect_uri": REDIRECT_URI}


@router.post("/spotify/finish")
async def spotify_finish(body: SpotifyFinishBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    """Finish the sign-in with the address the browser landed on (http://127.0.0.1:8888/callback?code=...)."""
    from littlebot.skills.spotify import SpotifyError  # noqa: PLC0415

    sp = _spotify(dash)
    _online(dash)
    try:
        await sp.finish_connect(body.url)
    except SpotifyError as e:
        raise HTTPException(status_code=400, detail=_capital(str(e))) from None
    log.info("dashboard: Spotify connected")
    return scrub({"ok": True, "status": await sp.refresh()})


@router.post("/spotify/disconnect")
async def spotify_disconnect(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    was = _spotify(dash).disconnect()
    log.info("dashboard: Spotify disconnected")
    return {"ok": True, "was_connected": was}


@router.post("/spotify/control")
async def spotify_control(body: SpotifyControlBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    done, said = await _spotify(dash).command(body.action)
    if not done:
        raise HTTPException(status_code=409, detail=said)
    return {"ok": True, "said": said}


@router.post("/music/provider")
async def music_provider(body: MusicProviderBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    """Where "play some jazz" plays from: auto (Spotify when it's ready, else YouTube), spotify or youtube."""
    dash.ctx.settings.set("music.provider", body.provider, source="dashboard")
    return {"ok": True, "provider": body.provider}


def _capital(text: str) -> str:
    t = text.strip()
    return (t[:1].upper() + t[1:]).rstrip(".") + "." if t else t
