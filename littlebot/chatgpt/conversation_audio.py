"""The microphone and the speaker of a conversation, for both of LittleBot's voices: the assistant
(littlebot/assistant/) and GPT-Live (live.py).

:func:`conversation_audio` makes them: with LittleBot's own ears (full_duplex.py; the setting ``audio.ears``), or as it
was before them (live_audio.py) when they are switched off or can't be used here. :func:`open_audio` opens them, and
goes back to the old way when the ears can't start after all: a conversation without them is better than none.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable

from littlebot.chatgpt import live_audio

log = logging.getLogger("littlebot.chatgpt.live")

EARS_MEMORY = "audio.ears_calls"  # what the ears learned about the devices (full_duplex.EarsMemory)


def conversation_audio(ctx: Any, sound: Callable[[], Any], *, prepare: Callable[[Any], None] = lambda audio: None,
                       failed: Any = None, **kw: Any) -> Any:
    """``sound()``: the sound process (duplex_process.DuplexProcess), or None where there is none; ``prepare(audio)``
    sets what has to be set before it is opened; ``failed``: the ears could not start last time (they are tried again,
    but nobody is kept waiting for them); ``kw``: as for :class:`~littlebot.chatgpt.live_audio.LiveAudio`."""

    def before() -> Any:
        audio = live_audio.LiveAudio(**kw)
        prepare(audio)
        return audio

    if ctx.config.audio.ears == "off":
        return before()
    try:
        from littlebot.chatgpt.full_duplex import EarsMemory, FullDuplexAudio  # noqa: PLC0415

        process = sound()
        if process is None:
            return before()
        audio = FullDuplexAudio(process, memory=EarsMemory.from_dict(ctx.settings.get(EARS_MEMORY)),
                                remember=lambda memory: ctx.settings.set(EARS_MEMORY, memory.as_dict()), **kw)
        audio.fallback = before
        if failed:
            audio.open_retry_s = 0.0
        prepare(audio)
        return audio
    except Exception:  # noqa: BLE001 - the way it was before still works
        log.warning("LittleBot's own ears can't be used; the way it was before is", exc_info=True)
        return before()


async def open_audio(conversation: Any, loop: asyncio.AbstractEventLoop, service: Any, who: str,
                     over: Callable[[], bool] = lambda: False) -> None:
    """Open ``conversation.audio``; when LittleBot's own ears can't, put what was there before them in its place.
    ``service.ears_failed`` then says why, but only when it works without them: else it is the device. ``over()``: the
    conversation has ended meanwhile."""
    try:
        await asyncio.to_thread(conversation.audio.open, loop)
        service.ears_failed = None
    except Exception as e:  # noqa: BLE001
        fallback = getattr(conversation.audio, "fallback", None)
        if fallback is None or over():
            raise
        log.warning("%s: LittleBot's own ears could not start (%s); trying without them", who, e)
        conversation.audio = fallback()
        await asyncio.to_thread(conversation.audio.open, loop)
        service.ears_failed = str(e) or type(e).__name__
