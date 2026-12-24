"""A grown-up saying who they are in a voice chat (littlebot/voices/naming.py): "I'm Ali", "it's her dad"."""

from __future__ import annotations

import pytest

from littlebot.voices.naming import called, claimed, same_words

PEOPLE = [{"id": 1, "name": "Ali", "role": "dad"}, {"id": 2, "name": "Sara", "role": "mum"},
          {"id": 3, "name": "Amara", "role": "the baby"}, {"id": 4, "name": "Nadia", "role": "grandma"}]


@pytest.mark.parametrize("text, who", [
    ("I'm Ali", "Ali"),
    ("Hi LittleBot, it's Ali.", "Ali"),
    ("this is Ali", "Ali"),
    ("I am her dad Ali", "Ali"),
    ("I'm Amara's dad", "Ali"),
    ("It's me, Ali!", "Ali"),
    ("I am her mum", "Sara"),
    ("it's daddy", "Ali"),
    ("I'm Sara, her mum", "Sara"),
    ("I'm her dad, sorry", "Ali"),
    ("Okay. It's Ali here. What's the weather?", "Ali"),
    ("It's granny", "Nadia"),
    ("my name is Sara", "Sara"),
    ("I’m Ali", "Ali"),  # a curly apostrophe, as transcripts often have
])
def test_someone_on_the_list_saying_who_they_are(text, who):
    claim = claimed(text, PEOPLE)
    assert claim is not None and claim.known and claim.person["name"] == who and claim.name == who


@pytest.mark.parametrize("text, name", [
    ("I'm Sam.", "Sam"),
    ("It's Sam speaking", "Sam"),
    ("my name is Sam Jones", "Sam Jones"),
])
def test_a_name_that_isnt_on_the_list(text, name):
    claim = claimed(text, PEOPLE)
    assert claim is not None and not claim.known and claim.name == name


@pytest.mark.parametrize("text", [
    "I'm tired", "It's Monday", "This is Ali's cup", "i'm sam", "Is it Ali?", "Ali is here",
    "It's Sam cooking dinner", "I'm LittleBot", "It's raining", "I'm her uncle", "I am going to the shop",
    "Hello LittleBot", "", "This is fun", "I'm Italian", "I am Pakistani.",
])
def test_sentences_that_dont_say_who_is_talking(text):
    assert claimed(text, PEOPLE) is None


@pytest.mark.parametrize(("text", "child", "who"), [
    ("I'm Leo's mum", None, None), ("I am Leo's mum.", "Amara", None), ("It's Leo's grandma", None, None),  # visitors
    ("I'm Leo's mum, Sara", None, "Sara"), ("I'm Amara's mum", None, "Sara"),
    ("I'm Bean's mum", "Bean", "Sara"), ("I'm the baby's mum", None, "Sara"),  # (the nickname on the dashboard)
    ("I'm Ali's brother", None, "Omar"), ("I'm Sara's brother", None, None), ("I'm her brother", None, "Omar"),
])
def test_only_the_familys_own_mum_is_the_mum(text, child, who):
    people = [*PEOPLE, {"id": 5, "name": "Omar", "role": "Ali's brother"}]
    claim = claimed(text, people, child=child)
    assert (claim.person["name"] if claim is not None else None) == who


def test_two_people_of_one_name_are_told_apart_by_role_or_not_at_all():
    people = [{"id": 1, "name": "Sam", "role": "dad"}, {"id": 2, "name": "Sam", "role": "uncle"}]
    assert claimed("I'm Sam", people) is None
    assert claimed("I'm Sam, her uncle", people).person["id"] == 2
    two_dads = [{"id": 1, "name": "Ali", "role": "dad"}, {"id": 2, "name": "Omar", "role": "dad"}]
    assert claimed("It's her dad", two_dads) is None  # which one?


@pytest.mark.parametrize("text, themselves", [
    ("I'm Sam", True), ("My name is Sam", True), ("It's me, Sam", True), ("You're talking to Sam", True),
    ("This is Sam", False), ("It's Sam", False), ("Here's Ali", False),
])
def test_this_is_sam_may_be_said_of_somebody_else(text, themselves):
    assert claimed(text, PEOPLE).themselves is themselves


@pytest.mark.parametrize("text, who", [
    ("This is Tom and I'm Leo", "Leo"), ("This is Ali. I am Leo.", "Leo"), ("I'm Leo and this is Tom", "Leo"),
    ("This is Tom, and this is Leo", "Tom"),
])
def test_whoever_says_who_they_are_counts_before_whoever_they_introduce(text, who):
    assert claimed(text, PEOPLE).name == who


@pytest.mark.parametrize("text, somebody", [
    ("I'm Sam", True), ("This is Sam", True), ("It's Sam speaking", True), ("It's Ali", True), ("It's Netflix", False),
    ("It's Paris", False),
])
def test_its_paris_isnt_somebody(text, somebody):
    assert claimed(text, PEOPLE).somebody is somebody


def _people(*rows: str) -> list[dict]:
    return [{"id": i, "name": row.split("/")[0], "role": (row + "/").split("/")[1]} for i, row in enumerate(rows, 1)]


LIST = _people("Ali/dad", "Sara Khan/Amara's mum", "Nana Joan", "Tom/the neighbour", "Omar/Ali's dad", "Zoë")


@pytest.mark.parametrize("name, who", [
    ("Ali", "Ali"), ("ali khan", "Ali"), ("Sara", "Sara Khan"), ("Sarah", "Sara Khan"), ("Sara Miller", None),
    ("Dad", "Ali"), ("Mummy", "Sara Khan"), ("Grandma", "Nana Joan"), ("Joan", "Nana Joan"), ("Grandma Joan", "Nana Joan"),
    ("Uncle Tom", "Tom"), ("Uncle", None), ("Zoe", "Zoë"), ("Tim", None), ("", None),
])
def test_who_on_the_list_calls_themselves_that(name, who):
    assert [p["name"] for p in called(name, LIST)] == ([who] if who else [])


def test_the_name_as_written_counts_before_one_that_sounds_like_it_and_before_the_role():
    assert [p["id"] for p in called("Sara", _people("Sarah", "Sara", "Sara Khan"))] == [2]
    assert [p["id"] for p in called("Dad", _people("Ali/dad", "Dad"))] == [2]
    assert [p["id"] for p in called("Sam", _people("Sam/dad", "Sam/uncle"))] == [1, 2]
    assert [p["id"] for p in called("Uncle Sam", _people("Sam/dad", "Sam/uncle"))] == [2]
    assert [p["id"] for p in called("Dad", _people("Omar/Ali's dad", "Ali/dad"))] == [2]


@pytest.mark.parametrize("a, b, same", [
    ("Jon", "John", True), ("Anne", "Ann", True), ("Phillip", "Philip", True), ("Muhammad", "Mohamed", True),
    ("Eric", "Erik", True), ("Lucy", "Lucie", True), ("Hannah", "Hana", True),
    ("Ellie", "Ali", False), ("Tom", "Tim", False), ("Carly", "Charlie", False), ("Daniel", "Danielle", False),
    ("Julian", "Julia", False), ("Christina", "Christine", False), ("Zara", "Sara", False), ("Emma", "Emily", False),
])
def test_speech_to_text_spells_names_as_it_likes(a, b, same):
    assert bool(called(a, _people(b))) is same and bool(called(b, _people(a))) is same


def test_the_same_words():
    assert same_words("Zoë-Marie", "zoe marie") and same_words("O’Neil", "O'Neil") and not same_words("Sam", "Sam Miller")
