from __future__ import annotations

from brainstorm_agent.core.answers import QuestionAnswer
from brainstorm_agent.core.enums import Language
from brainstorm_agent.core.questions import SIMPLER_OPTION, SUGGEST_OPTION, HelpKind, OpenQuestionItem


def test_a_shown_question_is_short_enough_to_be_answered():
    contradictions = "; ".join(f"Contradiction {n}: " + "x" * 1200 for n in range(20))
    question = OpenQuestionItem(
        id="gate:1",
        question=f"Which is right? {contradictions}",
        options=["y" * 30_000],
    )
    assert len(question.question) <= 2000
    assert question.question.endswith("…")
    QuestionAnswer(question_id=question.id, question=question.question, option=question.options[0])


def test_a_saved_question_recommending_help_loads_with_typed_help_and_no_recommendation():
    suggest = SUGGEST_OPTION[Language.FR]
    question = OpenQuestionItem.model_validate({
        "id": "gate:1",
        "question": "Qui utilise le produit ?",
        "options": ["Ventes", suggest, SIMPLER_OPTION[Language.FR]],
        "recommended_option": suggest,
        # A client cannot impose help options: the server derives them from the options.
        "help_options": [],
    })
    assert question.recommended_option is None
    assert [(item.kind, item.option) for item in question.help_options] == [
        (HelpKind.SUGGEST, suggest),
        (HelpKind.SIMPLER, SIMPLER_OPTION[Language.FR]),
    ]
