"""The people LittleBot knows (littlebot/assistant/people.py): a child who talks, each person's own memories, and new
memories after a chat."""

from __future__ import annotations

import asyncio
from typing import Any

from littlebot.assistant import people
from littlebot.assistant.who import STICKY_S, Who, WhoTracker
from littlebot.core.storage import Database
from littlebot.skills.hub import SkillHub
from littlebot.skills.memory import Memory
from littlebot.testing import make_test_context
from littlebot.vision.faces import PeopleStore
from littlebot.voices.service import Heard

from test_session import Scripted, _service, _wait  # noqa: E402 (tests/assistant is on the path, as for test_lipsync)

DAY = 86400.0


def _ctx(clock: list[float] | None = None) -> tuple[Any, Memory, dict[str, Any], dict[str, Any]]:
    ctx = make_test_context()
    mem = Memory(ctx, **({"now": lambda: clock[0]} if clock is not None else {}))
    ctx.skills = SkillHub(ctx, [mem])
    store = PeopleStore(ctx.db)
    ali = store.add_person("Ali", "dad")
    sam = store.add_person("Sam", "Ali's nephew", child=True)
    return ctx, mem, ali, sam


def _who(p: dict[str, Any], *, sure: bool = True) -> Who:
    return Who(int(p["id"]), p["name"], p["role"], "voice", sure)


# ------------------------------------------------------------ Who's who: a child who talks
def test_a_person_can_be_a_child_who_talks() -> None:
    store = PeopleStore(Database())
    sam = store.add_person("Sam", "Ali's nephew", child=True)
    ali = store.add_person("Ali", "dad")
    assert sam["child"] is True and ali["child"] is False
    assert store.update_person(ali["id"], child=True)["child"] is True
    assert store.update_person(ali["id"], role="uncle")["child"] is True  # (left as it was)
    assert store.update_person(ali["id"], child=False)["child"] is False


def test_a_list_from_before_gets_the_child_column() -> None:
    db = Database()
    db.execute("CREATE TABLE face_people (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, "
               "role TEXT NOT NULL DEFAULT '', added_at TEXT NOT NULL)")
    db.execute("INSERT INTO face_people (name, role, added_at) VALUES ('Ali', 'dad', '2026-01-01T00:00:00+00:00')")
    store = PeopleStore(db)
    assert store.people()[0]["child"] is False
    assert PeopleStore(db).update_person(1, child=True)["child"] is True  # (and opening it twice is fine)


def test_the_brain_is_told_who_it_knows_without_the_little_one() -> None:
    ctx, _, _, _ = _ctx()
    PeopleStore(ctx.db).add_person("Amara", "the baby")
    assert people.roster_note(ctx) == "the people you know: Ali (dad), Sam (Ali's nephew, a child)"
    assert people.by_name(ctx, "sam")["name"] == "Sam" and people.by_name(ctx, "Leo") is None
    assert people.by_name(ctx, "Amara") is None


# ------------------------------------------------------------ each person's memories
def test_each_person_has_their_own_memories_with_when_they_were_said() -> None:
    clock = [1000 * DAY]
    ctx, mem, ali, sam = _ctx(clock)
    assert mem.keep_about("Sam", "Sam's best friend at school is Leo").startswith("ok")
    clock[0] += 3 * DAY
    mem.keep_about("Ali", "Ali takes his coffee black")
    mem.keep_about("Sam", "He has a football game on Saturday")  # (kept as about Sam)
    assert people.remembered(ctx, "Sam", now=lambda: clock[0]) == [
        "Sam: he has a football game on Saturday (today)", "Sam's best friend at school is Leo (3 days ago)"]
    assert people.remembered(ctx, "Ali", now=lambda: clock[0]) == ["Ali takes his coffee black (today)"]
    assert mem.keep_about("Sam", "Sam's password is 1234").startswith("error")  # the same checks as the tool


def test_what_the_brain_is_told_about_the_child_talking() -> None:
    clock = [1000 * DAY]
    ctx, mem, ali, sam = _ctx(clock)
    mem.keep_about("Sam", "Sam goes to daycare")
    people.mark_talked(ctx, sam["id"], clock[0])
    clock[0] += 5 * DAY
    notes = people.talking_notes(ctx, _who(sam), fresh=True, now=lambda: clock[0])
    text = " ; ".join(notes)
    assert "Sam is a child" in text and "school or daycare" in text
    assert "Sam goes to daycare (5 days ago)" in text
    assert "you last talked with Sam 5 days ago" in text
    assert "kept for you after the chat" in text
    assert ";" not in "".join(notes)  # (the context notes are joined with "; ")
    later = " ; ".join(people.talking_notes(ctx, _who(sam), fresh=False, now=lambda: clock[0]))
    assert "last talked" not in later and "Sam is a child" in later
    grown = " ; ".join(people.talking_notes(ctx, _who(ali), fresh=True, now=lambda: clock[0]))
    assert "is a child" not in grown and "last talked" not in grown  # (never talked before: nothing to say)
    assert people.talking_notes(ctx, _who(sam, sure=False), now=lambda: clock[0]) == []


def test_whoever_it_met_by_itself_is_a_child_if_their_voice_says_so_until_a_grown_up_has_looked() -> None:
    ctx, _, ali, sam = _ctx()
    store = PeopleStore(ctx.db)
    mia = store.add_person("Mia", met=True)
    for who, voice, child in ((mia, True, True), (mia, False, False), (ali, True, False), (sam, False, True)):
        assert people.talks_as_a_child(ctx, _who(who), voice) is child
    assert people.CHILD_VOICE in people.talking_notes(ctx, _who(mia), child_voice=True)
    assert not any("child" in n for n in people.talking_notes(ctx, _who(mia), child_voice=False))
    assert not any("child" in n for n in people.talking_notes(ctx, _who(ali), child_voice=True))  # (a high voice)
    store.update_person(mia["id"], met=False)  # (Who's who was changed on the dashboard, and "a child" isn't ticked)
    assert not people.talks_as_a_child(ctx, _who(mia), True)


def test_whom_it_may_ask_for_a_name() -> None:
    ctx, _, _, sam = _ctx()
    cfg = ctx.config
    assert people.may_ask_name(ctx)  # Sam is a child who talks to it: "which of the children are you?"
    PeopleStore(ctx.db).delete_person(sam["id"])
    assert not people.may_ask_name(ctx)
    ctx.privacy.set(voice_recognition_enabled=True)
    assert people.may_ask_name(ctx)  # somebody new is asked who they are ...
    for name, value in (("ask_names", False), ("listen_to", "family")):  # ... unless that is off
        before = getattr(cfg.assistant, name)
        setattr(cfg.assistant, name, value)
        assert not people.may_ask_name(ctx)
        setattr(cfg.assistant, name, before)


def test_what_is_remembered_about_somebody_goes_with_them() -> None:
    ctx, mem, ali, _ = _ctx()
    store = PeopleStore(ctx.db)
    tom = store.add_person("Tom")
    mem.keep_about("Tom", "Tom has a loose tooth")
    mem.keep_about("Ali", "Ali takes his coffee black")
    people.mark_talked(ctx, tom["id"], 5.0)
    tomas = store.update_person(tom["id"], name="Tomas")
    assert people.renamed(ctx, "Tom", "Tomas") == 1
    assert [f for f, _ in mem.about("Tomas", 5)] == ["Tomas has a loose tooth"] and mem.about("Tom", 5) == []
    other = store.add_person("tomas", "a neighbour")
    store.delete_person(tom["id"])
    assert people.forget(ctx, tomas) == 0 and mem.about("Tomas", 5)  # another Tomas is on the list: whose are they?
    assert people.last_talked(ctx, tom["id"]) is None
    assert people.renamed(ctx, "Tomas", "Tom") == 0
    store.delete_person(other["id"])
    assert people.forget(ctx, other) == 1 and mem.about("Tomas", 5) == []
    store.delete_person(ali["id"])
    ctx.config.skills.memory = False
    assert people.forget(ctx, ali) == 1 and mem.about("Ali", 5) == []  # (also while remembering is switched off)
    ctx.skills = None
    assert people.forget(ctx, ali) == people.renamed(ctx, "Ali", "Alan") == 0


def test_a_childs_voice_it_cant_name_is_asked_who_it_is() -> None:
    ctx, _, _, _ = _ctx()
    PeopleStore(ctx.db).add_person("Mia", "Ali's nephew", child=True)
    notes = people.child_voice_notes(ctx)
    assert "child's" in notes[0] and "Sam and Mia" in notes[1] and "talking_with" in notes[1]


def test_ago_in_words() -> None:
    assert [people.ago(d * DAY) for d in (0.2, 1.5, 6, 20, 100, 500)] == [
        "earlier today", "yesterday", "6 days ago", "2 weeks ago", "about 3 months ago", "over a year ago"]


# ------------------------------------------------------------ who said who they are
def test_what_they_said_holds_until_a_voice_says_otherwise() -> None:
    t = [0.0]
    w = WhoTracker(threshold=0.5, now=lambda: t[0])
    assert w.said(2, "Sam", "Ali's nephew", how="what they said").sure
    t[0] = STICKY_S + 60
    assert w.current().sure  # no voice to doubt it (voice recognition off): still Sam
    w.voice(Heard("unsure", 1.5, None, 5, 0.3, 0.2))  # a voice that isn't much like anyone: "probably" now
    assert not w.current().sure and w.current().person_id == 2
    assert w.said(2, "Sam", "Ali's nephew", how="what they said").sure  # said again: sure again
    w.voice(Heard("unsure", 1.5, None, 5, 0.3, 0.2))
    assert w.current().sure  # (a doubtful voice right after they said it changes nothing for STICKY_S)


# ------------------------------------------------------------ new memories after a chat
def test_the_models_lines_become_memories_of_people_on_the_list_only() -> None:
    names = {"sam": "Sam", "ali": "Ali"}
    text = ("Sam | Sam's best friend at school is Leo\n- sam | has a loose tooth\nLeo | Leo likes trains\n"
            "Ali: no bar here\nAli | ok\nnone")
    assert people.parse(text, names) == [("Sam", "Sam's best friend at school is Leo"),
                                         ("Sam", "Sam: has a loose tooth")]
    assert people.parse("none", names) == []


def test_the_diary_keeps_only_sessions_with_someone_recognised() -> None:
    d = people.Diary()
    d.add(None, "what's the weather", "Sunny.")
    assert not d.worth_reading() and d.turns[0][0] == "Someone"
    d.add(Who(2, "Sam", "nephew", "voice", False), "I went to the zoo today", "Wow!")
    assert not d.worth_reading() and d.turns[1][0] == "Sam?"
    d.add(Who(2, "Sam", "nephew", "voice", True), "we saw a tiger and a bear", "A tiger!")
    assert d.worth_reading() and d.sure == {2: "Sam"}


def test_a_name_it_misheard_is_put_right_in_the_diary() -> None:
    d = people.Diary()
    for who, words in ((_who({"id": 3, "name": "Tom", "role": ""}), "I went to the zoo"), (None, "is it raining"),
                       (_who({"id": 1, "name": "Ali", "role": "dad"}), "set a timer")):
        d.add(who, words, "OK.")
    tom = {"id": 3, "name": "Tom"}
    d.put_right(tom, {"id": 3, "name": "Tomas"})
    assert d.sure == {3: "Tomas", 1: "Ali"} and [t[0] for t in d.turns] == ["Tomas", "Someone", "Ali"]
    d.put_right({"id": 3, "name": "Tomas"}, None)  # "no, I'd rather not be remembered"
    assert d.sure == {1: "Ali"} and [t[0] for t in d.turns] == ["Someone", "Someone", "Ali"]
    d.put_right(tom, {"id": 9, "name": "Kim"})  # (nothing of the kind was written down)
    assert d.sure == {1: "Ali"}


async def test_a_chat_with_a_child_who_says_their_name_is_remembered(monkeypatch: Any) -> None:
    monkeypatch.setattr("littlebot.assistant.session.CHILD_FOLLOW_UP_S", 1.5)  # (15 s on the robot)
    brain = Scripted(["Hi Sam! How was your day?"], ["A tiger, wow! What did it do?"],
                     ["Sam | Sam went to the zoo with his class and saw a tiger\nLeo | Leo is tall"])
    svc, stt, tts, _ = _service(brain, follow_up_seconds=0.5)
    ctx = svc.ctx
    mem = Memory(ctx)
    ctx.skills = SkillHub(ctx, [mem])
    sam = PeopleStore(ctx.db).add_person("Sam", "Ali's nephew", child=True)
    mem.keep_about("Sam", "Sam goes to Maple daycare")
    svc.brain.talked_today()
    assert "Just chatting" in svc.brain.system_prompt()
    await svc.start()
    await svc.start_session()
    await _wait(lambda: stt.stream is not None and svc.status().get("phase") == "listening")
    stt.say("I'm Sam.")
    await _wait(lambda: "How was your day?" in tts.said and len(svc.history) == 1)
    assert "the people you know: Sam (Ali's nephew, a child)" in brain.asked[0]
    assert "the person talking is Sam" in brain.asked[0]  # (what they said counts at once)
    stt.say("We went to the zoo and I saw a tiger")
    await _wait(lambda: len(brain.asked) >= 2)
    assert "the person talking is Sam (Ali's nephew)" in brain.asked[1]
    assert "Sam is a child" in brain.asked[1] and "Sam goes to Maple daycare (today)" in brain.asked[1]
    await _wait(lambda: svc.status().get("phase") == "listening" and len(svc.history) == 2)
    await asyncio.sleep(0.9)
    assert svc.status()["active"]  # it asked a child something: it waits longer than follow_up_seconds
    await _wait(lambda: not svc.status()["active"], timeout=10)
    await _wait(lambda: len(brain.asked) == 3 and len(mem.about("Sam")) == 2)
    diary = brain.asked[2]
    assert "Sam: We went to the zoo and I saw a tiger" in diary and "Robot: Hi Sam! How was your day?" in diary
    assert "- Sam goes to Maple daycare (today)" in diary
    facts = [f for f, _ in mem.about("Sam")]
    assert facts[0] == "Sam went to the zoo with his class and saw a tiger" and len(facts) == 2
    assert not mem.search("Leo is tall")  # (not someone it knows)
    assert people.last_talked(ctx, sam["id"]) is not None
    await svc.stop()


async def test_the_brain_can_say_who_is_talking_and_nothing_is_kept_when_switched_off() -> None:
    brain = Scripted([("talking_with", '{"name": "sam"}'), "Hi Sam!"], ["Football is fun."])
    svc, stt, tts, _ = _service(brain, follow_up_seconds=0.5, people_memories=False)
    ctx = svc.ctx
    ctx.skills = SkillHub(ctx, [Memory(ctx)])
    sam = PeopleStore(ctx.db).add_person("Sam", "Ali's nephew", child=True)
    svc.brain.talked_today()
    await svc.start()
    await svc.start_session()
    await _wait(lambda: stt.stream is not None and svc.status().get("phase") == "listening")
    stt.say("Sam")
    await _wait(lambda: "Hi Sam." in tts.said and len(svc.history) == 1)  # (the voice softens "!")
    stt.say("I like playing football with my friends")
    await _wait(lambda: len(brain.asked) >= 2)
    assert "the person talking is Sam" in brain.asked[1] and "kept for you" not in brain.asked[1]
    await _wait(lambda: not svc.status()["active"], timeout=10)
    await _wait(lambda: not svc._bg - {svc._preloading})  # (which has nothing to do with it, and takes its time)
    assert len(brain.asked) == 2  # no request for memories
    assert people.last_talked(ctx, sam["id"]) is not None  # (when they last talked is still kept)
    await svc.stop()


def test_add_person_from_a_shell(tmp_path: Any, capsys: Any) -> None:
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "scripts" / "add_person.py"
    spec = importlib.util.spec_from_file_location("add_person", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    db = tmp_path / "littlebot.db"
    assert mod.main(["Sam", "Ali's nephew", "--child", "--db", str(db)]) == 0
    assert mod.main(["Ali", "dad", "--db", str(db)]) == 0
    assert mod.main(["sam", "--child", "--db", str(db)]) == 0  # already there: updated, not added twice
    assert mod.main(["Bad;name", "--db", str(db)]) == 1
    rows = PeopleStore(Database(db)).people()
    assert [(p["name"], p["role"], p["child"]) for p in rows] == [("Sam", "Ali's nephew", True), ("Ali", "dad", False)]
    assert "Sam (Ali's nephew, a child who talks to LittleBot)" in capsys.readouterr().out
