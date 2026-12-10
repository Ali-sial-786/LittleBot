"""A number worked out from their numbers (a mortgage payment) shows its working on the maths card."""

from littlebot.assistant.agent import CARDS
from littlebot.screens.cards.maths import SAMPLES, MathsCard


def test_a_worked_answer_keeps_its_title_working_and_result():
    spec = next(s for s in SAMPLES if s.get("title") == "Monthly mortgage payment")
    card = MathsCard(spec)
    assert card.title == "Monthly mortgage payment"
    assert card.expression == "$500,000 at 5% for 25 years" and card.result == "$2,923 a month"
    assert len(card.steps) == 5 and not card.conversion and not card.also


def test_the_brain_is_told_worked_numbers_go_on_the_maths_card():
    assert "mortgage" in CARDS and "maths, never facts" in CARDS


def test_working_written_in_words_is_shown_in_signs_and_nothing_is_cut_off():
    """The robot, 2026-12-10: every line of a mortgage answer ended in "..."."""
    import pygame

    from littlebot.screens.base import H, W
    from littlebot.screens.cards import maths

    card = MathsCard({"expression": "Monthly payment on $500,000 at 3% over 30 years",
                      "result": "About $2,108 a month, before taxes and insurance.",
                      "steps": ["Monthly rate: 3% divided by 12, which is 0.25%",
                                "Number of payments: 30 times 12, which is 360",
                                "Formula: payment = loan times rate divided by (1 − (1 + rate)^−360)",
                                "Result: about $2,108 a month, before taxes and insurance"]})
    assert card.steps[:2] == ["Monthly rate: 3% ÷ 12 = 0.25%", "Number of payments: 30 × 12 = 360"]
    assert len(card.steps) == 3  # the last one only said the answer again
    assert card.about and card.result == "$2,108 a month"
    shown: list[str] = []
    real = maths.art.text
    maths.art.text = lambda s, *a, **k: (shown.append(s), real(s, *a, **k))[1]
    try:
        card.t = 9.0
        card.draw(pygame.Surface((W, H)))
    finally:
        maths.art.text = real
    assert shown and not any("..." in s for s in shown)
    head, blocks, gap = card._working()
    assert max(b.get_width() for b in [head, *blocks]) <= maths.STEPS_W - 50
    assert head.get_height() + 14 + sum(b.get_height() + gap for b in blocks) <= maths.candy.PANEL.h - 44


def test_a_very_long_step_still_fits_its_two_lines():
    from littlebot.screens.cards import maths

    lines, size = maths.fit_lines("word " * 60, (36, 28), 500, 2)
    assert len(lines) <= 2 and lines[-1].endswith("...") and size == 28
    assert maths.fit_lines("12 × 7 = 84", (46, 36), 500, 2) == (["12 × 7 = 84"], 46)
