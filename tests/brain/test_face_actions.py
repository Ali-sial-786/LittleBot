"""Face actions: the menu, live-voice request parsing, hidden [face: NAME] tags and playing them."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from littlebot.brain import face_actions
from littlebot.brain.face_actions import FACE_MENU, FaceAction, extract_tags, menu_text, parse_request, perform
from littlebot.brain.prompts import build_system_prompt
from littlebot.core.interfaces import EXPRESSIONS, FACE_ANIMATIONS
from littlebot.testing import FakeFace


# --------------------------------------------------------------------- menu
def test_menu_offers_expressions_animations_and_combos():
    required = ("happy surprised sleepy curious excited sad playful celebrating affectionate confused thinking "
                "neutral wink spin_eyes peekaboo nod shake bounce wiggle sparkle hearts confetti").split()
    assert set(required) <= set(FACE_MENU)
    assert not {"listening", "speaking", "zzz", "peek"} & set(FACE_MENU)
    for name, description in FACE_MENU.items():
        assert name in EXPRESSIONS or name in FACE_ANIMATIONS or name in ("wink", "peekaboo")
        assert description and len(description) < 60
    assert menu_text() == ", ".join(FACE_MENU)
    assert "happy" in menu_text() and "spin_eyes" in menu_text() and "\n" not in menu_text()


def test_prompt_face_section_is_opt_in():
    plain = build_system_prompt(age_months=40, max_words=20)
    assert "[face:" not in plain and "Your face" not in plain
    p = build_system_prompt(age_months=40, max_words=20, face_tags=True)
    assert "Your face:" in p and "animated face on a screen" in p and "[face: happy]" in p
    assert menu_text() in p and "never spoken" in p and "at most one" in p


# ---------------------------------------------------------- parse_request
@pytest.mark.parametrize(("text", "name"), [
    ("make a happy face", "happy"),
    ("Make a happy face.", "happy"),
    ("Wink at her", "wink"),
    ("Wink!", "wink"),
    ("spin your eyes", "spin_eyes"),
    ("Hey LittleBot, spin your eyes!", "spin_eyes"),
    ("close your eyes and play peekaboo", "peekaboo"),
    ("Let's play peek-a-boo", "peekaboo"),
    ("Peekaboo!", "peekaboo"),
    ("look surprised", "surprised"),
    ("look very sleepy", "sleepy"),
    ("do a sad face", "sad"),
    ("show hearts", "hearts"),
    ("face: happy", "happy"),
    ("Face: Spin_Eyes", "spin_eyes"),
    ("[face: wink]", "wink"),
    ("Can you make a happy face?", "happy"),
    ("Please make LittleBot smile", "happy"),
    ("Tell LittleBot to wink", "wink"),
    ("Look at her and smile", "happy"),
    ("give her a big smile", "happy"),
    ("make a silly face", "playful"),
    ("blow her a kiss", "affectionate"),
    ("make an excited face", "excited"),
    ("make a curious face", "curious"),
    ("make a confused face", "confused"),
    ("look like you're thinking", "thinking"),
    ("go back to a normal face", "neutral"),
    ("celebrate!", "celebrating"),
    ("Throw some confetti", "confetti"),
    ("show sparkles", "sparkle"),
    ("nod yes", "nod"),
    ("shake your head no", "shake"),
    ("bounce", "bounce"),
    ("do a little wiggle", "wiggle"),
    ("act sleepy", "sleepy"),
    ("happy face", "happy"),
])
def test_parse_request_recognises_face_requests(text, name):
    assert parse_request(text) == FaceAction(name)


@pytest.mark.parametrize("text", [
    "what's the weather",
    "how many fingers am I holding?",
    "How many fingers am I holding up?",
    "Is the baby smiling?",
    "Does she look happy?",
    "Is she happy?",
    "she is happy",
    "Look at her and tell me if she is smiling",
    "Can you see what she's holding?",
    "Describe what you see",
    "What color is her shirt?",
    "look at the camera",
    "Look around the room",
    "Look at the picture and tell me what animal it is",
    "Tell me a joke",
    "What does a cow say?",
    "Play a happy song",
    "Sing twinkle twinkle little star",
    "Count her fingers",
    "don't make a sad face",
    "Did you wink?",
    "",
    "   ",
])
def test_parse_request_ignores_questions_and_look_ups(text):
    assert parse_request(text) is None


# ------------------------------------------------------------ extract_tags
@pytest.mark.parametrize(("text", "clean", "names"), [
    ("Moo! The cow says moo. [face: happy]", "Moo! The cow says moo.", ["happy"]),
    ("Moo! [face:happy]", "Moo!", ["happy"]),
    ("[Face: Happy] Hi there!", "Hi there!", ["happy"]),
    ("Peekaboo! [ FACE :  peekaboo ]", "Peekaboo!", ["peekaboo"]),
    ("Round and round! [face: spin_eyes]", "Round and round!", ["spin_eyes"]),
    ("Whee [face: spin eyes]!", "Whee!", ["spin_eyes"]),
    ("Hi [face: blorp] there [face: wink].", "Hi there.", ["wink"]),
    ("Yay! [face: hearts] [face: confetti]", "Yay!", ["hearts", "confetti"]),
    ("[face: spin_eyes]", "", ["spin_eyes"]),
    ("Moo! [face: hap", "Moo!", []),
    ("No tags here.", "No tags here.", []),
])
def test_extract_tags(text, clean, names):
    out, actions = extract_tags(text)
    assert out == clean
    assert [a.name for a in actions] == names
    assert "face" not in out.lower() and "[" not in out


# ----------------------------------------------------------------- perform
@pytest.fixture
def face_ctx():
    return SimpleNamespace(face=FakeFace())


def _calls(face: FakeFace) -> list[tuple]:
    return [(n, *a, *k.values()) for n, a, k in face.calls]


async def test_perform_expression_is_held(face_ctx):
    assert await perform(face_ctx, FaceAction("surprised")) is True
    assert _calls(face_ctx.face) == [("set_expression", "surprised", face_actions.EXPRESSION_HOLD)]
    assert 3.0 <= face_actions.EXPRESSION_HOLD <= 5.0 and face_ctx.face.expression == "surprised"


@pytest.mark.parametrize("name", ["spin_eyes", "hearts", "confetti", "nod", "shake", "bounce", "wiggle", "sparkle"])
async def test_perform_animation(face_ctx, name):
    assert await perform(face_ctx, FaceAction(name)) is True
    assert _calls(face_ctx.face) == [("play_animation", name)]


async def test_perform_wink_is_a_brief_playful_face(face_ctx):
    assert await perform(face_ctx, FaceAction("wink")) is True
    assert _calls(face_ctx.face) == [("set_expression", "playful", face_actions.WINK_HOLD)]
    assert 0.8 <= face_actions.WINK_HOLD <= 1.5


async def test_perform_peekaboo_closes_then_peeks(face_ctx, monkeypatch):
    assert face_actions.PEEKABOO_CLOSED < 3.0
    monkeypatch.setattr(face_actions, "PEEKABOO_CLOSED", 0.05)
    face = face_ctx.face
    task = asyncio.create_task(perform(face_ctx, FaceAction("peekaboo")))
    await asyncio.sleep(0.01)
    assert face.eyes_closed and _calls(face) == [("close_eyes",)]
    assert await task is True
    assert _calls(face) == [("close_eyes",), ("open_eyes",), ("play_animation", "peek"),
                            ("set_expression", "happy", face_actions.PEEK_HOLD)]
    assert not face.eyes_closed and face.expression == "happy"


async def test_cancelled_peekaboo_never_leaves_the_eyes_shut(face_ctx):
    face = face_ctx.face
    task = asyncio.create_task(perform(face_ctx, FaceAction("peekaboo")))
    await asyncio.sleep(0.01)
    assert face.eyes_closed
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not face.eyes_closed


async def test_perform_unknown_or_no_face_is_false(face_ctx):
    assert await perform(face_ctx, FaceAction("moonwalk")) is False
    assert await perform(face_ctx, FaceAction("listening")) is False
    assert face_ctx.face.calls == []
    assert await perform(SimpleNamespace(face=None), FaceAction("happy")) is False
    assert await perform(SimpleNamespace(), FaceAction("happy")) is False


async def test_perform_never_raises():
    class BrokenFace(FakeFace):
        def set_expression(self, name, *, hold=None):
            raise RuntimeError("render thread gone")

        def play_animation(self, name):
            raise RuntimeError("render thread gone")

        def close_eyes(self):
            super().close_eyes()
            raise RuntimeError("render thread gone")

    ctx = SimpleNamespace(face=BrokenFace())
    for name in ("happy", "wink", "hearts", "peekaboo"):
        assert await perform(ctx, FaceAction(name)) is False
    assert not ctx.face.eyes_closed  # a failed peekaboo still reopens the eyes
