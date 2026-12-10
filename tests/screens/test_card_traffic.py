"""The traffic card (littlebot/screens/cards/traffic.py): built from the traffic skill's spec, drawn, never offered to
the AI, and its logged title and its description never name a place."""

from __future__ import annotations

import logging

from littlebot.info.traffic import Answer, Route, Spot, Trip
from littlebot.screens import base, preview
from littlebot.screens.cards import _kit as kit
from littlebot.screens.cards import traffic as traffic_card
from littlebot.screens.cards.traffic import LEVEL_COLORS, TIME_SIZES, TrafficCard
from littlebot.testing import make_test_context


def _spec(seconds: int = 1924, usual: int | None = 1452, via: str = "ON-403 E") -> dict:
    trip = Trip(Spot("home", query="17 Zebrawood Crescent", saved=True), Spot("Pearson Airport", query="Pearson Airport"),
                from_home=True)
    return Answer(trip, Route("google", seconds, usual, 21050, via)).card()


def test_it_is_registered_but_never_offered_to_the_ai():
    assert "traffic" in base.card_types() and "traffic" not in base.card_types(offered_only=True)


async def test_the_samples_build_and_draw():
    for spec in traffic_card.SAMPLES:
        card = await base.build(spec, None, base.RecordingHost())
        assert isinstance(card, TrafficCard)
        assert preview.surface(card, seconds=0.8).get_size() == (base.W, base.H)
    assert await base.build({"card": "traffic", "to": "To work"}, None, base.RecordingHost()) is None  # no time


async def test_the_skills_spec_makes_the_card():
    card = await base.build(_spec(), None, base.RecordingHost())
    assert isinstance(card, TrafficCard)
    assert (card.time, card.delay, card.level, card.via) == ("32 min", "8 min more than usual", "slow", "ON-403 E")
    assert card._heading() == "To Pearson Airport" and card.mood == "neutral"
    assert [head for head, _ in card._rows()] == ["Along", "On a usual day", "Distance"]
    assert card._rows()[1][1] == ("24 min",)
    preview.surface(card, seconds=1.0)
    assert card.tap(500, 300) and card.done


def test_the_title_and_the_description_never_name_a_place():
    card = TrafficCard(_spec())
    assert card.title == "Traffic"  # the screen service logs a card's title
    assert card.describe() == "the traffic for a drive: 32 min right now, 8 min more than usual, along ON-403 E"
    assert "Pearson" not in card.describe() and "Pearson" not in str(card.status())


async def test_the_screen_service_logs_no_place(caplog):
    from littlebot.screens.service import ScreenService  # noqa: PLC0415

    caplog.set_level(logging.INFO)
    ctx = make_test_context()
    try:
        screens = ScreenService(ctx)
        await screens.start()
        res = await screens.show(_spec(), source="traffic")
        assert res.get("ok"), res
        assert "card traffic shown (traffic): Traffic" in caplog.text
        assert "Pearson" not in caplog.text and "Zebrawood" not in caplog.text
        await screens.stop()
    finally:
        ctx.db.close()


def test_every_level_has_a_colour_and_the_layout_fits():
    for level, seconds in (("clear", 1440), ("quicker", 1200), ("a little slow", 1620), ("slow", 1924),
                           ("heavy", 3600)):
        card = TrafficCard(_spec(seconds))
        assert card.level == level and level in LEVEL_COLORS
        preview.surface(card, seconds=0.5)
    unknown = TrafficCard(_spec(usual=None, via=""))
    assert unknown.level == "unknown" and unknown.delay == "" and unknown._rows() == [("Distance", ("21 km",))]
    preview.surface(unknown, seconds=0.5)
    odd = TrafficCard({"card": "traffic", "time": "32 min", "level": "purple"})
    assert odd.level == "unknown" and odd._heading() == "Traffic"
    # the longest time the card can be given still fits its half at the smallest size
    assert kit.text_w("23 h 55 min", TIME_SIZES[-1]) <= traffic_card.LEFT.w
    long_road = TrafficCard({**_spec(), "via": "Queen Elizabeth Way and the Lincoln M. Alexander Parkway eastbound "
                                               "towards Niagara"})
    assert len(long_road._rows()[0][1]) <= 2
    for line in long_road._rows()[0][1]:
        assert kit.text_w(line, base.BODY_PX) <= traffic_card.RIGHT.w


async def test_with_a_map_the_route_takes_the_right_side_once_the_picture_is_there():
    """The spec's "map" is a token; the picture comes from the traffic service a moment after the card went up."""
    import io

    import pygame

    from littlebot.info.traffic import get_traffic

    ctx = make_test_context()
    try:
        svc = get_traffic(ctx)
        svc._maps["map1"] = None
        card = await base.build({**_spec(), "map": "map1"}, ctx, base.RecordingHost())
        assert isinstance(card, TrafficCard) and card.map is None
        preview.surface(card, seconds=0.5)  # no picture yet: the words alone
        assert card.map is None
        pic = pygame.Surface((516, 402))
        pic.fill((120, 180, 120))
        out = io.BytesIO()
        pygame.image.save(pic, out, "map.png")
        svc._maps["map1"] = out.getvalue()
        shot = preview.surface(card, seconds=1.0)
        assert card.map is not None and card.map.get_size() == traffic_card.MAP.size
        assert tuple(shot.get_at(traffic_card.MAP.center))[:3] == (120, 180, 120)
        assert card._side_lines() == ["Along ON-403 E", "21 km · usually 24 min"]
        assert "map" not in card.describe() and card.title == "Traffic"
        junk = await base.build({**_spec(), "map": "map2"}, ctx, base.RecordingHost())
        svc._maps["map2"] = b"not a picture"
        preview.surface(junk, seconds=0.5)
        assert junk.map is None  # unreadable: the words alone
    finally:
        ctx.db.close()
