"""Behavior of the questions nodes."""

from __future__ import annotations

from typing import Any

from pytest_mock import MockerFixture  # ruff: ignore[typing-only-third-party-import]

from brainstorm_agent.core.answers import (
    AnswerKind,
    ChosenAnswer,
)
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.gate_questions import gate_id
from brainstorm_agent.core.models import AssistantAnalysis, AssistantTurnOutput, StageState
from brainstorm_agent.core.questions import SIMPLER_OPTION, SUGGEST_OPTION, OpenQuestionItem, QuestionHelp
from brainstorm_agent.graph.nodes import (
    decide_transition,
)
from brainstorm_agent.services.llm_client import FakeBrainstormLLM
from tests.unit.graph.nodes.support import _two_texts
from tests.unit.graph.support import (
    click_on,
    run_help,
)


def _questions(update: dict[str, Any]) -> list[OpenQuestionItem]:
    """Read the open questions of a help node update.

    Args:
        update (dict[str, Any]): Node update.

    Returns:
        list[OpenQuestionItem]: Open questions.
    """
    return AssistantAnalysis.model_validate(update["analysis"]).open_questions


def test_suggesting_answers_offers_candidates_instead_of_the_help_options():
    question = OpenQuestionItem(
        id="gate:1",
        question="Qui utilise le produit ?",
        options=[SUGGEST_OPTION[Language.FR], SIMPLER_OPTION[Language.FR]],
    )
    update = run_help([question], [click_on(question, SUGGEST_OPTION[Language.FR])])
    [helped] = _questions(update)
    assert helped.question == "Qui utilise le produit ?"
    assert helped.options == [
        "Réponse proposée 1",
        "Réponse proposée 2",
        "Réponse proposée 3",
        SIMPLER_OPTION[Language.FR],
    ]
    assert helped.recommended_option is None
    assert [item["asked"] for item in update["question_help"]] == ["Qui utilise le produit ?"]
    # Only the candidates are answers to the question: a click on one fills its field.
    assert update["question_help"][0]["suggested"] == [
        "Réponse proposée 1",
        "Réponse proposée 2",
        "Réponse proposée 3",
    ]


def test_a_simpler_question_rewrites_the_wording_and_keeps_the_options():
    question = OpenQuestionItem(
        id="gate:1",
        question="Who uses it?",
        options=["Sales", "Support"],
        recommended_option="Sales",
    )
    update = run_help(
        [question],
        [click_on(question, SIMPLER_OPTION[Language.EN])],
        language="I answer in English.",
    )
    [helped] = _questions(update)
    assert helped.question == "Simply put: Who uses it?"
    assert (helped.options, helped.recommended_option) == (["Sales", "Support"], "Sales")


def test_help_follows_a_gate_question_rebuilt_with_a_new_id_and_is_dropped_once_answered():
    kept = [
        QuestionHelp(
            asked="Who uses it?",
            question="Simply put: Who uses it?",
            options=["Sales", "Support"],
        ),
    ]
    rebuilt = OpenQuestionItem(id="gate:2", question="Who uses it?", options=["A", "B"])
    update = run_help([rebuilt], [], kept=kept)
    [helped] = _questions(update)
    assert (helped.id, helped.question, helped.options) == (
        "gate:2",
        "Simply put: Who uses it?",
        ["Sales", "Support"],
    )
    assert run_help([], [], kept=kept)["question_help"] == []


def test_a_second_rewrite_replaces_the_first_and_keeps_the_help():
    kept = [QuestionHelp(asked="Who uses it?", question="Simply put: Who uses it?", options=["A", "B"])]
    # A model question keeps its id and carries the first rewrite.
    shown = OpenQuestionItem(id="q-1", question="Simply put: Who uses it?", options=["A", "B"])
    again = ChosenAnswer(
        question_id="q-1",
        question=shown.question,
        asked="Who uses it?",
        option=SIMPLER_OPTION[Language.EN],
        kind=AnswerKind.SIMPLER,
    )
    update = run_help([shown], [again], kept=kept, language="I answer in English.")
    [helped] = _questions(update)
    second = "Simply put: Simply put: Who uses it?"
    assert (helped.question, helped.options) == (second, ["A", "B"])
    assert [(item["asked"], item["question"]) for item in update["question_help"]] == [
        ("Who uses it?", second),
    ]


def test_help_follows_a_question_the_model_reworded_for_the_same_field():
    asked = OpenQuestionItem(id="q-1", question="Who uses it?", field="users_actors")
    reworded = OpenQuestionItem(
        id="gate:3",
        question="Who are the users?",
        options=["A", "B"],
        field="users_actors",
    )
    update = run_help(
        [reworded],
        [click_on(asked, SIMPLER_OPTION[Language.EN])],
        language="I answer in English.",
    )
    [helped] = _questions(update)
    assert (helped.id, helped.question, helped.options) == ("gate:3", "Simply put: Who uses it?", ["A", "B"])
    assert [item["asked"] for item in update["question_help"]] == ["Who uses it?"]


def test_help_after_a_reopening_sees_only_the_stages_before(mocker: MockerFixture) -> None:
    # Stage 1 was reopened: the user stories of stage 2 rest on answers that may change.
    question = OpenQuestionItem(id="gate:1", question="Who uses it?")
    spy = mocker.spy(FakeBrainstormLLM, "help_questions")
    run_help(
        [question],
        [click_on(question, SUGGEST_OPTION[Language.EN])],
        others=[
            StageState(stage=Stage.STAGE_0_PITCH, summary="A CRM for field sales teams"),
            StageState(stage=Stage.STAGE_2_USER_STORY_MAPPING, summary="Old users", stale=True),
            StageState(stage=Stage.STAGE_3_EVENT_STORMING, summary="Old events"),
        ],
    )
    assert set(spy.call_args.kwargs["previous_stages"]) == {Stage.STAGE_0_PITCH.value}


def test_help_asked_in_a_turn_that_changes_what_its_rule_was_checked_on_is_given():
    # The user fills in the users while asking for suggestions on the objectives rule.
    clicked = OpenQuestionItem(id=gate_id("measurable_objectives", "before"), question="Which figure?")
    now = OpenQuestionItem(id=gate_id("measurable_objectives", "after"), question="Which figure?")
    update = run_help([now], [click_on(clicked, SUGGEST_OPTION[Language.FR])])
    [helped] = _questions(update)
    assert helped.options[0] == "Réponse proposée 1"
    assert [item["question_id"] for item in update["question_help"]] == [now.id]


def test_help_on_a_conflict_replaced_in_its_turn_is_prepared_for_the_new_one():
    # The user's text settles one conflict and raises another while asking for a simpler question.
    clicked = OpenQuestionItem(
        id=gate_id("contradictions", "couriers"),
        question="Couriers: staff or freelance?",
    )
    now = OpenQuestionItem(id=gate_id("contradictions", "delay"), question="Delivery: 24 h or 48 h?")
    update = run_help(
        [now],
        [click_on(clicked, SIMPLER_OPTION[Language.EN])],
        language="I answer in English.",
    )
    [helped] = _questions(update)
    assert helped.question == "Simply put: Delivery: 24 h or 48 h?"
    assert [item["asked"] for item in update["question_help"]] == ["Delivery: 24 h or 48 h?"]


def test_help_on_a_question_that_left_is_not_requested(mocker: MockerFixture) -> None:
    gone = OpenQuestionItem(id="gate:1", question="Who uses it?")
    spy = mocker.spy(FakeBrainstormLLM, "help_questions")
    update = run_help([], [click_on(gone, SUGGEST_OPTION[Language.EN])])
    assert update["question_help"] == []
    spy.assert_not_called()


def test_help_goes_to_the_question_clicked_when_two_share_a_wording():
    first = OpenQuestionItem(id="q-1", question="Who decides?", options=["A", "B"], field="stakeholders")
    second = OpenQuestionItem(id="q-2", question="Who decides?", options=["C", "D"], field="constraints")
    update = run_help(
        [first, second],
        [click_on(second, SIMPLER_OPTION[Language.EN])],
        language="I answer in English.",
    )
    assert [(item.id, item.question) for item in _questions(update)] == [
        ("q-1", "Who decides?"),
        ("q-2", "Simply put: Who decides?"),
    ]
    assert [item["field"] for item in update["question_help"]] == ["constraints"]


def test_help_given_last_is_shown_first_even_after_three_others():
    questions = [OpenQuestionItem(id=f"q-{n}", question=f"Q{n}?", options=["A", "B"]) for n in range(4)]
    kept = [QuestionHelp(asked=f"Q{n}?", question=f"Simply put: Q{n}?", options=["A", "B"]) for n in range(3)]
    update = run_help(
        questions,
        [click_on(questions[3], SIMPLER_OPTION[Language.EN])],
        kept=kept,
        language="In English.",
    )
    assert [item["asked"] for item in update["question_help"]] == ["Q3?", "Q0?", "Q1?", "Q2?"]
    analysis = AssistantAnalysis.model_validate(update["analysis"])
    output = decide_transition({
        "session_id": "s",
        "current_stage": Stage.STAGE_1_PROBLEM_FRAMING.value,
        "user_message": "",
        "typed_text": "",
        "answers": [],
        "session_state": {},
        "analysis": analysis.model_dump(mode="json"),
        "question_help": update["question_help"],
        "markdown": "",
        "validation": {"coverage": {}, "readiness": []},
    })["assistant_output"]
    shown = AssistantTurnOutput.model_validate(output).open_questions
    assert [item.id for item in shown] == ["q-3", "q-0", "q-1"]


def test_help_goes_to_the_question_clicked_and_not_to_an_earlier_one_worded_alike():
    first = OpenQuestionItem(id="q-1", question="Who decides?", options=["A", "B"])
    second = OpenQuestionItem(id="q-2", question="Who decides?", options=["C", "D"], field="constraints")
    update = run_help(
        [first, second],
        [click_on(second, SIMPLER_OPTION[Language.EN])],
        language="In English.",
    )
    assert [(item.id, item.question, item.options) for item in _questions(update)] == [
        ("q-1", "Who decides?", ["A", "B"]),
        ("q-2", "Simply put: Who decides?", ["C", "D"]),
    ]
    assert [item["question_id"] for item in update["question_help"]] == ["q-2"]


def test_a_rewrite_keeps_the_options_of_its_own_question_beside_a_twin():
    first = OpenQuestionItem(id="q-1", question="Who decides?", options=["A", "B"], field="budget")
    second = OpenQuestionItem(id="q-2", question="Who decides?", options=["C", "D"], field="budget")
    kept = [
        QuestionHelp(
            asked="Who decides?",
            question="Who decides?",
            options=["C", "D"],
            field="budget",
            question_id="q-2",
        ),
        QuestionHelp(
            asked="Who decides?",
            question="Who decides?",
            options=["A", "B"],
            field="budget",
            question_id="q-1",
        ),
    ]
    update = run_help(
        [first, second],
        [click_on(first, SIMPLER_OPTION[Language.EN])],
        kept=kept,
        language="In English.",
    )
    assert [(item.id, item.question, item.options) for item in _questions(update)] == [
        ("q-1", "Simply put: Who decides?", ["A", "B"]),
        ("q-2", "Who decides?", ["C", "D"]),
    ]
    assert [item["question_id"] for item in update["question_help"]] == ["q-1", "q-2"]


def test_the_help_of_an_answered_question_does_not_move_to_another_of_its_field():
    support = OpenQuestionItem(
        id="q-1",
        question="Who runs support?",
        options=["Operations"],
        field="constraints",
    )
    budget = OpenQuestionItem(
        id="q-2",
        question="Which hosting budget?",
        options=["Low", "High"],
        field="constraints",
    )
    kept = [
        QuestionHelp(
            asked="Who runs support?",
            question="Who runs support?",
            options=["Operations", "Vendor"],
            field="constraints",
            question_id="q-1",
        ),
    ]
    update = run_help([budget], [click_on(support, "Operations")], kept=kept, language="In English.")
    assert [(item.question, item.options) for item in _questions(update)] == [
        ("Which hosting budget?", ["Low", "High"]),
    ]
    assert update["question_help"] == []


def test_help_on_a_gate_question_saved_by_an_older_version_is_given():
    legacy = OpenQuestionItem(id="gate:" + "b" * 31, question="Who uses it?", field="users_actors")
    rebuilt = legacy.model_copy(update={"id": gate_id("field:users_actors")})
    update = run_help([rebuilt], [click_on(legacy, SIMPLER_OPTION[Language.EN])], language="In English.")
    assert [item.question for item in _questions(update)] == ["Simply put: Who uses it?"]


def test_help_on_several_questions_keeps_the_order_they_were_asked_in():
    first = OpenQuestionItem(id="gate:1", question="Who uses it?", options=["Sales", "Support"])
    second = OpenQuestionItem(id="gate:2", question="Which goal?", options=["Leads", "Margin"])
    update = run_help(
        [first, second],
        [click_on(first, SIMPLER_OPTION[Language.EN]), click_on(second, SIMPLER_OPTION[Language.EN])],
        language="I answer in English.",
    )
    assert [item["asked"] for item in update["question_help"]] == ["Who uses it?", "Which goal?"]
    assert update["help_given"] == [
        {"question_id": "gate:1", "kind": "simpler"},
        {"question_id": "gate:2", "kind": "simpler"},
    ]


def test_competing_suggestions_left_open_keep_their_help():
    previous, answers = _two_texts()
    update = run_help(
        previous.open_questions,
        answers,
        kept=previous.question_help,
        language="I answer in English.",
    )
    assert [item["question_id"] for item in update["question_help"]] == ["q-1", "q-2"]
