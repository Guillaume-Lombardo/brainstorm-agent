"""Behavior of the turn nodes."""

from __future__ import annotations

import asyncio

import pytest
from pytest_mock import MockerFixture  # ruff: ignore[typing-only-third-party-import]

from brainstorm_agent.core.enums import Stage
from brainstorm_agent.core.gate_questions import (
    gate_id,
)
from brainstorm_agent.core.models import AssistantAnalysis, StageState
from brainstorm_agent.core.partial_coverage import PartialCoverage, PartialField
from brainstorm_agent.core.questions import OpenQuestionItem
from brainstorm_agent.core.stage_contracts import (
    BacklogFields,
    BacklogItem,
    ProblemFields,
)
from brainstorm_agent.graph.nodes import (
    make_extract_node,
)
from brainstorm_agent.services.llm_client import OpenAICompatibleBrainstormLLM
from tests.unit.graph.nodes.support import _apply_rules, _click_turn, _server_click, _two_texts
from tests.unit.graph.support import (
    click_on,
    run_extract,
)


def test_an_option_the_analysis_offered_on_a_list_question_is_added_to_the_list():
    previous, click = _server_click("offered")
    previous.extracted_fields = ProblemFields(users_actors=["Ops"])
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[click],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True) == {"users_actors": ["Ops", "Sales"]}
    assert analysis.open_questions == []
    assert [(item.question_id, item.answer) for item in analysis.clarifications] == [("q-1", "Sales")]


def test_an_offered_option_sent_back_stripped_is_still_an_item():
    previous, click = _server_click("offered")
    previous.open_questions[0].options = ["Ops", "Sales "]
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[click],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True) == {"users_actors": ["Sales"]}
    assert analysis.open_questions == []


def test_two_suggestions_for_one_text_are_left_to_the_analysis():
    previous, answers = _two_texts()
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=answers,
    )
    # The analysis kept neither and resolved nothing: the field stays empty, both stay asked.
    assert analysis.extracted_fields.model_dump(exclude_none=True) == {}
    assert [q.id for q in analysis.open_questions] == ["q-1", "q-2"]
    assert [fact for fact in analysis.facts if fact.field == "problem_statement"] == []


def test_an_ordinary_answer_beside_competing_suggestions_still_closes_its_question():
    previous, answers = _two_texts()
    when = OpenQuestionItem(id="q-3", question="How often?", field="problem_statement", options=["Daily"])
    previous.open_questions.append(when)
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[*answers, click_on(when, "Daily")],
    )
    assert [q.id for q in analysis.open_questions] == ["q-1", "q-2"]


@pytest.mark.parametrize(
    ("on_gate", "closed"),
    [
        # The text chosen on another question, read into a story's criteria: nothing typed answered.
        (False, False),
        # The text chosen on the gate question, read into a story's criteria, the reason repeated.
        (True, True),
    ],
)
def test_a_choice_nested_in_a_structured_item_counts_as_that_click(
    mocker: MockerFixture,
    on_gate: bool,  # ruff: ignore[boolean-annotated-positional-parameter] - parametrized expectation
    closed: bool,  # ruff: ignore[boolean-annotated-positional-parameter] - parametrized expectation
) -> None:
    stored = BacklogItem(id="s-1", statement="As a seller, I send a quote")
    reason = "No story covers the quote audit yet."
    criterion = "WHEN a quote is sent THE SYSTEM SHALL log it"
    asked = OpenQuestionItem(
        id=gate_id("field:mvp_user_stories") if on_gate else "q-audit",
        question="Which audit story is missing?",
        field="mvp_user_stories",
        options=[criterion],
    )
    previous = StageState(
        stage=Stage.STAGE_6_BACKLOG_SYNTHESIS,
        open_questions=[asked],
        extracted_fields=BacklogFields(mvp_user_stories=[stored]),
        partial_fields={"mvp_user_stories": PartialCoverage(detail=reason)},
    )
    story = BacklogItem(id="s-new", statement="As an auditor, I review quotes", ears_criteria=[criterion])
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    llm.analyze = mocker.AsyncMock(
        return_value=AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=BacklogFields(mvp_user_stories=[stored, story]),
            partial_fields=[PartialField(field="mvp_user_stories", detail=reason)] if on_gate else [],
        ),
    )
    typed = "The pilot starts in June."
    state = _click_turn(previous, [click_on(asked, criterion)])
    state.update({"user_message": typed, "user_text": typed, "typed_text": typed})

    async def run() -> None:
        state["analysis"] = AssistantAnalysis.model_validate(
            (await make_extract_node(llm)(state))["analysis"],
        ).model_dump(mode="json")
        _apply_rules(state)

    asyncio.run(run())
    reasons = {item["field"] for item in state["analysis"]["partial_fields"]}
    assert ("mvp_user_stories" not in reasons) is closed
