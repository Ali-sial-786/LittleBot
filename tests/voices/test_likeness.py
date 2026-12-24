"""What it says when two voiceprints look alike (littlebot/voices/likeness.py), and voiceprints of two models at once."""

from __future__ import annotations

import math

import numpy as np
import pytest

from littlebot.testing import FakeSpeakerEngine, make_test_context, speaker_tone
from littlebot.voices import likeness as K
from littlebot.voices import service as S
from littlebot.voices import store as vstore
from littlebot.voices.engine import Together
from littlebot.voices.service import VoiceRecognition

FIRST_NAME = "wespeaker_en_voxceleb_CAM++.onnx"
SECOND_NAME = "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"


def some(seed: int, size: int = 512) -> np.ndarray:
    v = np.random.default_rng(seed).normal(size=size).astype(np.float32)
    return v / np.linalg.norm(v)


def like(v: np.ndarray, cosine: float, seed: int = 99) -> np.ndarray:
    """A voiceprint that is so much like ``v``."""
    u = some(seed, v.size)
    u = u - np.dot(u, v) * v
    return (cosine * v + math.sqrt(1 - cosine ** 2) * u / np.linalg.norm(u)).astype(np.float32)


# ------------------------------------------------------------ two models' voiceprints as one
def test_two_voiceprints_side_by_side_are_one_and_come_apart_again() -> None:
    a, b = some(1), some(2, 192)
    v = K.side_by_side(a, b)
    assert v.shape == (704,) and np.linalg.norm(v) == pytest.approx(1.0, abs=1e-5)
    one, two = K.halves(v)
    assert two is not None and np.allclose(one, a, atol=1e-5) and np.allclose(two, b, atol=1e-5)
    assert np.allclose(K.first(v), a, atol=1e-5) and K.first(None) is None
    assert K.halves(a)[1] is None and K.halves(b)[1] is None  # one model's


def test_how_alike_they_are_is_what_both_models_think_of_it() -> None:
    a, b = some(1), some(2, 192)
    v, w = K.side_by_side(a, b), K.side_by_side(like(a, 0.8), like(b, 0.4))
    assert K.alike(v, w) == pytest.approx(0.8 * K.SHARE + 0.4 * (1 - K.SHARE), abs=1e-4)
    assert K.alike(v, like(a, 0.8)) == pytest.approx(0.8, abs=1e-4)  # one from before there were two: the first half counts
    assert K.alike(like(a, 0.8), v) == pytest.approx(0.8, abs=1e-4)
    assert K.alike(a, some(3, 256)) is None and K.alike(v, some(3, 192)) is None  # another model's


# ------------------------------------------------------------ odds
@pytest.mark.parametrize("size", [512, 704, 256])
def test_the_more_alike_and_the_longer_the_surer(size: int) -> None:
    v = some(5, size)
    assert K.saved_odds(v, 9.0, v, 3.0) > 3 and K.saved_odds(v, 9.0, some(6, size), 3.0) < -1.5
    assert K.odds(v, 3.0, v, 3.0) > K.odds(v, 3.0, some(6, size), 3.0) + 4
    assert K.saved_odds(v, 9.0, like(v, 0.8), 3.0) > K.saved_odds(v, 9.0, like(v, 0.5), 3.0)
    # more talking says more, either way (what is heard of one person is more alike, the longer it is)
    assert K.saved_odds(v, 9.0, like(v, 0.75), 3.0) > K.saved_odds(v, 9.0, like(v, 0.6), 1.0)
    assert K.saved_odds(v, 9.0, some(6, size), 3.0) < K.saved_odds(v, 9.0, some(6, size), 1.0)


def test_another_models_voiceprints_cant_be_compared() -> None:
    assert K.odds(some(1), 3.0, some(1, 256), 3.0) is None and K.saved_odds(some(1), 3.0, some(1, 256), 3.0) is None


def test_one_from_before_there_were_two_models_still_counts() -> None:
    a, b = some(1), some(2, 192)
    old, new = a, K.side_by_side(like(a, 0.9), b)
    assert K.odds(old, 3.0, new, 2.0) == pytest.approx(K.odds(old, 3.0, like(a, 0.9), 2.0), abs=1e-3)
    assert K.saved_odds(old, 9.0, new, 2.0) == pytest.approx(K.saved_odds(old, 9.0, like(a, 0.9), 2.0), abs=1e-3)


def test_a_learned_file_that_cant_be_read_leaves_the_cosine(monkeypatch) -> None:
    monkeypatch.setattr(K, "_voices", lambda size: None)
    v = some(5)
    assert K.odds(v, 3.0, like(v, 0.7), 2.0) == pytest.approx(K.cosine_odds(0.7, 2.0, 3.0), abs=1e-3)


def test_a_sketch_gets_better_with_every_stretch() -> None:
    v = some(7, 704)
    s = K.Sketch()
    assert s.voiceprint is None and s.odds(v, 1.0) is None
    s.add(like(v, 0.7, 11), 1.0)
    one = float(np.dot(s.voiceprint, v))
    s.add(like(v, 0.7, 12), 1.0)
    s.add(like(v, 0.7, 13), 0.0)  # nothing was heard: nothing changes
    assert float(np.dot(s.voiceprint, v)) > one and s.seconds == 2.0
    assert s.odds(some(8, 256), 1.0) is None  # another model's


@pytest.mark.parametrize("size", [512, 704, 256])
def test_a_look_compared_with_many_says_what_the_sketch_says(size: int) -> None:
    v = some(7, size)
    look = K.Look(like(v, 0.6), 1.0)
    assert look.odds(K.Sketch()) is None  # nothing is known of them
    for known in (K.Sketch(v, 1.0), K.Sketch(v, 9.0), K.Sketch(some(8, size), 3.0)):
        assert look.odds(known) == pytest.approx(known.odds(look.voiceprint, look.seconds), abs=1e-3)
    sketch = K.Sketch(some(8, size), 1.0)
    before = look.odds(sketch)
    for i in range(3):
        sketch.add(like(v, 0.6, seed=20 + i), 1.0)
    assert look.odds(sketch) > before + 1  # (what was worked out for the old one isn't used any more)


def test_a_sketch_and_a_stretch_more_is_another_sketch() -> None:
    a, b = some(1), like(some(1), 0.5)
    one = K.Sketch(a, 2.0)
    more = one.plus(b, 1.0)
    assert one.seconds == 2.0 and np.allclose(one.voiceprint, a, atol=1e-5)
    both = K.Sketch(a, 2.0)
    both.add(b, 1.0)
    assert more.seconds == 3.0 and np.allclose(more.voiceprint, both.voiceprint, atol=1e-5)
    assert one.plus(b, 0.0).seconds == 2.0


def test_whose_voice_it_is_among_the_saved_ones() -> None:
    a, b = some(1, 704), some(2, 704)
    old = K.halves(some(3, 704))[0]  # saved before there was a second model
    people = [("Ali", a, 9.0), ("Sara", b, 9.0), ("Gran", old, 9.0), ("someone else's model", some(4, 256), 9.0)]
    guess = K.tell(like(a, 0.8), 3.0, people)
    assert guess.best == "Ali" and guess.sure > 0.95 and guess.new < 0.05
    guess = K.tell(K.side_by_side(like(old, 0.85), some(9, 192)), 3.0, people)
    assert guess.best == "Gran"
    guess = K.tell(some(20, 704), 3.0, people)
    assert guess.new > 0.8 and guess.sure < 0.1
    assert K.tell(a, 3.0, []) == K.Guess()
    saved = K.Saved(people)
    assert len(saved) == 4 and saved.odds(a, 3.0)[3] == 0.0  # (says nothing either way)


# ------------------------------------------------------------ in the database
@pytest.fixture
def db():
    ctx = make_test_context()
    yield ctx.db
    ctx.db.close()


def test_both_halves_are_saved_and_a_littlebot_that_doesnt_know_the_second_reads_the_first(db) -> None:
    store = vstore.VoiceStore(db, FIRST_NAME, SECOND_NAME)
    ali = store.people.add_person("Ali", "dad")["id"]
    a, b = some(1), some(2, 192)
    store.add(ali, K.side_by_side(a, b), vstore.RECORDED, 3.0)
    row = db.query_one("SELECT length(features) AS n, length(second) AS m, second_model AS s FROM voice_samples")
    assert (row["n"], row["m"], row["s"]) == (2048, 768, SECOND_NAME)
    assert np.allclose(store.known()[0].centre, K.side_by_side(a, b), atol=1e-5)
    assert np.allclose(vstore.VoiceStore(db, FIRST_NAME).known()[0].centre, a, atol=1e-5)  # without the second model
    assert np.allclose(vstore.VoiceStore(db, FIRST_NAME, "another.onnx").known()[0].centre, a, atol=1e-5)
    assert vstore.VoiceStore(db, "another.onnx", SECOND_NAME).known() == []


def test_a_voice_saved_before_the_second_model_came_gets_its_half_with_the_next_one(db) -> None:
    a, b = some(1), some(2, 192)
    before = vstore.VoiceStore(db, FIRST_NAME)
    ali = before.people.add_person("Ali", "dad")["id"]
    before.add(ali, a, vstore.RECORDED, 3.0)
    store = vstore.VoiceStore(db, FIRST_NAME, SECOND_NAME)
    assert store.known()[0].centre.size == 512
    store.add(ali, K.side_by_side(a, b), vstore.LEARNED, 2.0)
    voice = store.known()[0]
    assert voice.centre.size == 704 and voice.samples == 2 and voice.seconds == 5.0
    assert np.allclose(K.halves(voice.centre)[1], b, atol=1e-5)


# ------------------------------------------------------------ two models listening
def two_engines() -> Together:
    one, two = FakeSpeakerEngine(dim=512), FakeSpeakerEngine(dim=192)
    one.name, two.name = FIRST_NAME, SECOND_NAME
    return Together(one, two)


async def test_with_two_models_everything_works_as_with_one() -> None:
    ctx = make_test_context()
    ctx.privacy.set(voice_recognition_enabled=True, microphone_enabled=True)
    engine = two_engines()
    voices = VoiceRecognition(ctx, engine=engine)
    await voices.start()
    try:
        assert engine.dim == 704 and voices.store.second == SECOND_NAME and voices.status()["both_models"]
        ali, sara = (voices.store.people.add_person(n)["id"] for n in ("Ali", "Sara"))
        assert (await voices.enrol(ali, speaker_tone(0, 12.0), 16000))["ok"]
        assert (await voices.enrol(sara, speaker_tone(1, 12.0), 16000))["ok"]
        assert (await voices.enrol(sara, speaker_tone(0, 12.0), 16000))["error"] == "looks_like_other"
        many = np.concatenate([speaker_tone(k, 3.0) for k in (0, 1, 2, 3)])
        assert (await voices.enrol(sara, many, 16000))["error"] == "many_voices"
        heard = await voices.analyse(speaker_tone(0, 3.0), 16000, one_voice=True)
        assert heard.match is not None and heard.match.name == "Ali" and heard.one_voice and heard.sure > 0.95
        heard = await voices.analyse(speaker_tone(4, 3.0), 16000)
        assert heard.match is None and heard.new > 0.8
        assert voices.meet("Kim", heard.voiceprint, 3.0)["new"]
        assert (await voices.identify(speaker_tone(4, 2.0), 16000)).name == "Kim"
    finally:
        await voices.stop()
        ctx.db.close()


def test_the_second_model_is_used_when_it_is_there_wanted_and_there_is_room(tmp_path) -> None:
    ctx = make_test_context()
    made: list[str] = []

    class Engine:
        def __init__(self, path, threads: int = 2) -> None:
            made.append(path.name)
            if path.read_bytes() == b"broken":
                raise S.EngineUnavailable("load_failed")
            self.name, self.dim = path.name, 512 if path.name == FIRST_NAME else 192

    def service(**voices: object) -> VoiceRecognition:
        for key, value in {"model": S.MODEL, "second_model": S.SECOND_MODEL, **voices}.items():
            setattr(ctx.config.voices, key, value)
        made.clear()
        v = VoiceRecognition(ctx, root=tmp_path)
        v._package = (True, float("inf"))  # noqa: SLF001 - sherpa-onnx counts as installed
        return v

    original, S.SpeakerEngine = S.SpeakerEngine, Engine
    try:
        (tmp_path / FIRST_NAME).write_bytes(b"model")
        ctx.config.system.memory = "roomy"
        v = service()
        assert v.store.second == "" and v.engine().name == FIRST_NAME and made == [FIRST_NAME]  # not downloaded yet
        assert v.status()["second_missing"] and not service(second_model="").status()["second_missing"]
        ctx.config.system.memory = "small"
        assert not service().status()["second_missing"]  # (it wouldn't be used)
        ctx.config.system.memory = "roomy"
        (tmp_path / SECOND_NAME).write_bytes(b"model")
        assert v.status()["second_missing"]  # (as before until LittleBot is restarted)
        v = service()
        assert not v.status()["second_missing"]
        assert v.store.second == SECOND_NAME and isinstance(v.engine(), Together) and made == [FIRST_NAME, SECOND_NAME]
        assert v.status()["both_models"]
        assert isinstance(service(second_model="").engine(), Engine) and made == [FIRST_NAME]  # not wanted
        ctx.config.system.memory = "small"
        assert isinstance(service().engine(), Engine) and made == [FIRST_NAME]  # no room for it
        ctx.config.system.memory = "roomy"
        (tmp_path / "other.onnx").write_bytes(b"model")
        assert isinstance(service(model="models/other.onnx").engine(), Engine) and made == ["other.onnx"]
        (tmp_path / SECOND_NAME).write_bytes(b"broken")
        assert isinstance(service().engine(), Engine)  # it can't be loaded: the first one goes on alone
    finally:
        S.SpeakerEngine = original
        ctx.db.close()
