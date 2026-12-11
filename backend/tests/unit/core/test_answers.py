from __future__ import annotations

import pytest
from pydantic import ValidationError

from brainstorm_agent.core.answers import (
    AnswerKind,
    ChosenAnswer,
    QuestionAnswer,
    answers_context,
    answers_text,
    clean_suggestions,
    match_answers,
)
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.gate_questions import DEFAULT_OPTIONS, SIMPLER_OPTION, SUGGEST_OPTION
from brainstorm_agent.core.models import OpenQuestionItem, QuestionHelp


@pytest.mark.parametrize(
    ("option", "kind"),
    [
        (SUGGEST_OPTION[Language.FR], AnswerKind.SUGGEST),
        (f" {SUGGEST_OPTION[Language.EN]} ", AnswerKind.SUGGEST),
        (SIMPLER_OPTION[Language.FR], AnswerKind.SIMPLER),
        ("Sales teams", AnswerKind.VALUE),
    ],
)
def test_help_options_are_told_from_business_answers(option: str, kind: AnswerKind):
    assert AnswerKind.of(option) is kind


def test_default_options_only_ask_for_help():
    # A default never satisfies a gate: an option that looks like an answer would mislead.
    for options in DEFAULT_OPTIONS.values():
        assert {AnswerKind.of(option) for option in options} == {AnswerKind.SUGGEST, AnswerKind.SIMPLER}


PITCH = Stage.STAGE_0_PITCH


@pytest.mark.parametrize(
    "payload",
    [
        {"question_id": "q", "question": "Q?", "option": "A", "x": 1},
        # Spaces are no answer.
        {"question_id": "q", "question": "Q?", "option": "   "},
    ],
)
def test_a_client_answer_rejects_unknown_fields_and_blank_options(payload: dict[str, object]):
    with pytest.raises(ValidationError):
        QuestionAnswer.model_validate(payload)


def _answer(
    question_id: str,
    question: str,
    option: str,
    stage: Stage | None = None,
) -> QuestionAnswer:
    return QuestionAnswer(question_id=question_id, question=question, option=option, stage=stage)


def test_answers_find_their_question_by_id_then_by_wording():
    questions = [
        OpenQuestionItem(id="gate:2", question="Who uses it?", options=["Sales"]),
        OpenQuestionItem(id="q-1", question="Which goal?", options=["More leads"]),
    ]
    chosen = match_answers(
        [
            _answer("q-1", "Which goal?", "More leads"),
            # Gate ids change every turn: the wording finds the question again.
            _answer("gate:1", "Who uses it? ", "Sales"),
            _answer("gate:9", "Which budget?", "None"),
            _answer("gate:8", "Which deadline?", SUGGEST_OPTION[Language.EN]),
        ],
        questions,
        [],
        PITCH,
    )
    assert [(item.question_id, item.option, item.current) for item in chosen] == [
        ("q-1", "More leads", True),
        ("gate:2", "Sales", True),
        # A business answer to a closed question still informs the model.
        ("gate:9", "None", False),
    ]


def test_a_rewritten_question_keeps_the_wording_its_help_is_kept_under():
    questions = [OpenQuestionItem(id="gate:3", question="Simply put: who?")]
    help_items = [QuestionHelp(asked="Who uses it?", question="Simply put: who?", options=["A", "B"])]
    [chosen] = match_answers(
        [_answer("gate:3", "Simply put: who?", SIMPLER_OPTION[Language.EN])],
        questions,
        help_items,
        PITCH,
    )
    assert (chosen.question, chosen.asked) == ("Simply put: who?", "Who uses it?")


def test_an_answer_resolves_only_with_an_offered_option_of_its_stage():
    questions = [OpenQuestionItem(id="q-1", question="Who uses it?", options=["Sales", "Support"])]
    chosen = match_answers(
        [
            _answer("q-1", "Who uses it?", "Sales", PITCH),
            _answer("q-1", "Who uses it?", "Anyone"),
            # Kept from another stage, where the same wording meant something else.
            _answer("q-1", "Who uses it?", "Support", Stage.STAGE_1_PROBLEM_FRAMING),
            _answer("q-1", "Who uses it?", SUGGEST_OPTION[Language.EN], Stage.STAGE_1_PROBLEM_FRAMING),
        ],
        questions,
        [],
        PITCH,
    )
    assert [(item.option, item.current) for item in chosen] == [
        ("Sales", True),
        ("Anyone", False),
        ("Support", False),
    ]


def _chosen(question: str, option: str) -> ChosenAnswer:
    return ChosenAnswer(
        question_id=question,
        question=question,
        asked=question,
        option=option,
        kind=AnswerKind.of(option),
        current=True,
    )


def test_the_shown_message_has_one_line_per_option():
    suggest = SUGGEST_OPTION[Language.FR]
    answers = [_chosen("A?", suggest), _chosen("B?", "Sales"), _chosen("C?", suggest)]
    assert answers_text(answers) == f"{suggest} (2 questions)\nSales"


def test_the_model_reads_each_answer_with_its_question():
    context = answers_context([
        _chosen("Who?", "Sales"),
        _chosen("Why?", SUGGEST_OPTION[Language.EN]),
        _chosen("When?", SIMPLER_OPTION[Language.FR]),
    ])
    assert "- Question: Who?\n  Answer: Sales" in context
    assert "candidate answers to choose from (the server prepares them) for:\n- Why?" in context
    assert "simpler wording (the server prepares it) of:\n- When?" in context
    assert not answers_context([])


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        (["A", " a  b ", "A", "", "C", "D", "E"], ["A", "a b", "C", "D"]),
        # A help option is never a candidate answer.
        (["A", SUGGEST_OPTION[Language.FR]], []),
        (["A", "A "], []),
    ],
)
def test_suggestions_are_distinct_and_bounded(options: list[str], expected: list[str]):
    assert clean_suggestions(options) == expected
