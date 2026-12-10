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
