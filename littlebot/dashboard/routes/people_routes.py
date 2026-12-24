"""Who's who: the family members LittleBot may recognise on its camera (opt-in; littlebot/vision/faces.py)
and by their voice (opt-in; littlebot/voices/).

Only names, roles and sample counts ever reach the browser, never a sample's numbers. Taking a sample
or checking who is in view sends back one small preview photo for the parent to see; it is not kept.
"Record voice" records about 20 s with LittleBot's microphone, in memory: only voiceprints are kept.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import Field

from littlebot.assistant import people as known
from littlebot.dashboard.deps import DashState, get_dash, log
from littlebot.dashboard.models import Body, PersonBody, PersonUpdateBody
from littlebot.vision.faces import (
    ERRORS, MAX_PEOPLE, MAX_SAMPLES, RETAKE_DAYS, SUGGESTED_SAMPLES, FaceRecognition, FacesUnavailable, get_faces,
)

router = APIRouter(prefix="/api/people", tags=["people"])

# Switched off (the parent decides): 409; nothing to recognise with (camera, models): 503.
_OFF = {"off", "camera_off", "microphone_off"}


class VoiceRecordBody(Body):
    seconds: float = Field(default=20.0, ge=5.0, le=30.0)


class PeopleSettingsBody(Body):
    """Who LittleBot listens to (``assistant.listen_to``, ``ask_names``; docs/VOICES.md)."""

    listen_to: Literal["starter", "family", "anyone"] | None = None  # whose words count in a conversation
    ask_names: bool | None = None  # somebody it has never heard before is asked who they are


def _faces(dash: DashState) -> FaceRecognition:
    return get_faces(dash.ctx)


def _voices(dash: DashState) -> Any:
    from littlebot.voices import get_voices  # noqa: PLC0415

    return get_voices(dash.ctx)


def _voice_view(dash: DashState) -> dict[str, Any] | None:
    try:
        return _voices(dash).view()
    except Exception:  # noqa: BLE001 - Who's who still works without voices
        log.warning("who's who: voice recognition status unavailable", exc_info=True)
        return None


def _view(dash: DashState) -> dict[str, Any]:
    faces = _faces(dash)
    people = faces.store.people()
    voices = _voice_view(dash)
    counts = (voices or {}).get("counts") or {}
    for p in people:  # how many voiceprints each has (never the numbers)
        c = counts.get(str(p["id"])) or {}
        p["voice_samples"], p["voice_learned"] = int(c.get("samples", 0)), int(c.get("learned", 0))
    return {**faces.status(), "people": people, "max_people": MAX_PEOPLE, "max_samples": MAX_SAMPLES,
            "suggested_samples": SUGGESTED_SAMPLES, "retake_days": RETAKE_DAYS, "voices": voices}


def _refuse(reason: str) -> HTTPException:
    return HTTPException(status_code=409 if reason in _OFF else 503, detail=ERRORS.get(reason, ERRORS["photo_failed"]))


@router.get("")
async def people(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    return _view(dash)


@router.post("")
async def add_person(body: PersonBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    # ValueError (full, duplicate) -> 422
    person = _faces(dash).store.add_person(body.name, body.role, child=body.child)
    log.info("who's who: a person was added from the dashboard")
    return {"ok": True, "person": person, **_view(dash)}


@router.put("/settings")
async def settings(body: PeopleSettingsBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    """Whom LittleBot listens to, and whether somebody new is asked for their name. Kept on the robot and used instead
    of the config file's from the next conversation on; the file's own value isn't kept, so the file decides again."""
    given = body.model_dump(exclude_none=True)
    if not given:
        raise HTTPException(status_code=422, detail="Nothing to change.")
    kept, defaults = dash.ctx.settings, dash.ctx.settings.defaults()
    for name, value in given.items():
        key = f"assistant.{name}"
        if value == defaults[key]:
            kept.reset(key, source="dashboard")
        else:
            kept.set(key, value, source="dashboard")
    log.info("who's who: whom LittleBot listens to was changed from the dashboard (%s)",
             ", ".join(f"{k}: {v}" for k, v in given.items()))
    return {"ok": True, **_view(dash)}


@router.put("/{person_id}")
async def update_person(body: PersonUpdateBody, person_id: int = Path(ge=1),
                        dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    changes, store = body.model_dump(exclude_unset=True), _faces(dash).store
    before = store.person(person_id)
    person = store.update_person(person_id, name=changes.get("name"), role=changes.get("role"), child=changes.get("child"),
                                 met=False)  # (a grown-up has looked at what LittleBot wrote down itself)
    if before is not None and person["name"] != before["name"]:
        known.renamed(dash.ctx, before["name"], person["name"])  # what it remembers about them goes with them
    return {"ok": True, "person": person, **_view(dash)}


@router.delete("/{person_id}")
async def delete_person(person_id: int = Path(ge=1), dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    store = _faces(dash).store
    person = store.person(person_id)
    if person is None or not store.delete_person(person_id):
        raise HTTPException(status_code=404, detail="That person isn't on the list.")
    _forget_calendar(dash, person_id)
    gone = known.forget(dash.ctx, person)
    log.info("who's who: a person was deleted from the dashboard, with their face samples, their voiceprints and %d "
             "memories about them", gone)
    return {"ok": True, **_view(dash)}


def _forget_calendar(dash: DashState, person_id: int) -> None:
    """Their own calendar sign-in, iCal addresses and phone go with them (littlebot/skills/agenda.py, push.py)."""
    hub = getattr(dash.ctx, "skills", None)
    get = hub.get if hub is not None and hasattr(hub, "get") else (lambda _n: None)
    try:
        cal = get("calendar")
        if cal is not None:
            cal.forget_person(person_id)
        heads = get("heads_up")
        if heads is not None:
            heads.push.remove_topic(person_id)
    except Exception:  # noqa: BLE001 - the person is gone anyway
        log.warning("who's who: a person's calendar or phone couldn't be removed", exc_info=True)


@router.post("/{person_id}/samples")
async def take_sample(person_id: int = Path(ge=1), dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    """One new photo now: keep its face numbers for this person (never the photo) if it is clear."""
    try:
        result = await _faces(dash).take_sample(person_id)  # KeyError -> 404
    except FacesUnavailable as e:
        raise _refuse(e.reason) from None
    return {**result, **_view(dash), "ok": result["ok"]}


@router.delete("/{person_id}/samples")
async def clear_samples(person_id: int = Path(ge=1), dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    faces = _faces(dash)
    if faces.store.person(person_id) is None:
        raise HTTPException(status_code=404, detail="That person isn't on the list.")
    faces.store.clear_samples(person_id)
    log.info("who's who: a person's face samples were deleted from the dashboard")
    return {"ok": True, **_view(dash)}


@router.post("/check")
async def check(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    """Who LittleBot recognises in front of its camera right now (one photo, shown, not kept)."""
    try:
        result = await _faces(dash).check()
    except FacesUnavailable as e:
        raise _refuse(e.reason) from None
    return {**result, **_view(dash)}


@router.post("/forget-all")
async def forget_all(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    store = _faces(dash).store
    people = store.people()
    gone = store.forget_all()
    for person in people:
        _forget_calendar(dash, person["id"])
        known.forget(dash.ctx, person)
    log.info("who's who: everybody was forgotten from the dashboard (%d people)", gone)
    return {"ok": True, "forgotten": gone, **_view(dash)}


# ------------------------------------------------------------------ voices (littlebot/voices/)
def _voice_refuse(reason: str) -> HTTPException:
    from littlebot.voices.service import ERRORS as VOICE_ERRORS  # noqa: PLC0415

    return HTTPException(status_code=409 if reason in _OFF else 503,
                         detail=VOICE_ERRORS.get(reason, "Voice recognition isn't available right now."))


@router.post("/{person_id}/voice")
async def record_voice(body: VoiceRecordBody | None = None, person_id: int = Path(ge=1),
                       dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    """Record the person reading the three sentences (LittleBot's microphone, in memory): keep their voiceprints."""
    from littlebot.voices.engine import EngineUnavailable  # noqa: PLC0415

    voices = _voices(dash)
    if voices.store.people.person(person_id) is None:
        raise HTTPException(status_code=404, detail="That person isn't on the list.")
    reason = voices.blocked_reason()
    if reason is not None:
        raise _voice_refuse(reason)
    record = getattr(dash.need("audio"), "record_clip", None)
    if record is None:
        raise HTTPException(status_code=503, detail="This robot's audio can't record a voice.")
    got = await record(body.seconds if body is not None else 20.0)
    if not got.get("ok"):
        return {"ok": False, "error": "recording", "detail": got.get("detail") or "The recording didn't work.",
                **_view(dash)}
    samples, rate = got.pop("samples"), int(got.get("rate") or 0)
    try:
        result = await voices.enrol(person_id, samples, rate)
    except KeyError:  # deleted while recording
        raise HTTPException(status_code=404, detail="That person isn't on the list.") from None
    except EngineUnavailable as e:
        raise _voice_refuse(e.reason) from None
    finally:
        del samples  # the recording is dropped here: only the voiceprints are kept
    log.info("who's who: a voice was recorded from the dashboard (%s)", "kept" if result.get("ok") else "not kept")
    return {**result, **_view(dash), "ok": result["ok"]}


@router.post("/voice-check")
async def voice_check(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    """Who LittleBot thinks is talking: 5 s from its microphone (in memory, dropped), with how close each person's
    voice is, to see that recognition works and how sure it is. Nothing is kept or learned."""
    from littlebot.voices.engine import MAX_EMBED_S, EngineUnavailable  # noqa: PLC0415

    voices = _voices(dash)
    reason = voices.blocked_reason()
    if reason is not None:
        raise _voice_refuse(reason)
    record = getattr(dash.need("audio"), "record_clip", None)
    if record is None:
        raise HTTPException(status_code=503, detail="This robot's audio can't record a voice.")
    got = await record(5.0)
    if not got.get("ok"):
        return {"ok": False, "detail": got.get("detail") or "The recording didn't work."}
    samples, rate = got.pop("samples"), int(got.get("rate") or 0)
    try:
        heard = await voices.analyse(samples, rate)
    except EngineUnavailable as e:
        raise _voice_refuse(e.reason) from None
    finally:
        del samples
    match = heard.match
    return {"ok": True, "reason": heard.reason, "speech_seconds": round(heard.speech_s, 1),
            "who": match.label if match is not None else None, "threshold": round(float(voices.threshold), 2),
            "sure": None if heard.sure is None else round(heard.sure, 2),
            "new": None if heard.new is None else round(heard.new, 2),
            "scores": [] if heard.voiceprint is None else
            voices.compare(heard.voiceprint, min(heard.speech_s, MAX_EMBED_S))}  # (so much of it made the voiceprint)


@router.delete("/{person_id}/voice")
async def forget_voice(person_id: int = Path(ge=1), dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    voices = _voices(dash)
    if voices.store.people.person(person_id) is None:
        raise HTTPException(status_code=404, detail="That person isn't on the list.")
    voices.forget(person_id)
    log.info("who's who: a person's voiceprints were deleted from the dashboard")
    return {"ok": True, **_view(dash)}
