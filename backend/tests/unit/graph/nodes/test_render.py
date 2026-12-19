"""Behavior of the render nodes."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator  # ruff: ignore[typing-only-standard-library-import]

import pytest
from pytest_mock import MockerFixture  # ruff: ignore[typing-only-third-party-import]

from brainstorm_agent.core.answer_text import (
    CLICK_REPLY,
    HELP_FAILED_REPLY,
    NO_HELP_REPLY,
    NOTHING_SAID_REPLY,
)
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.gate_wording import PROPOSAL_QUESTION
from brainstorm_agent.core.models import AssistantAnalysis, AssistantTurnOutput, StageState
from brainstorm_agent.core.partial_coverage import PartialField
from brainstorm_agent.core.questions import SIMPLER_OPTION, SUGGEST_OPTION, OpenQuestionItem
from brainstorm_agent.core.stage_contracts import (
    PitchFields,
    ProblemFields,
)
from brainstorm_agent.graph.builder import build_turn_graph
from brainstorm_agent.graph.nodes import (
    make_extract_node,
    make_render_node,
)
from brainstorm_agent.services.fake_llm import FakeBrainstormLLM
from brainstorm_agent.services.llm_client import OpenAICompatibleBrainstormLLM
from brainstorm_agent.services.markdown import MarkdownRenderer
from brainstorm_agent.services.prompt_loader import PromptLoader
from brainstorm_agent.services.turn_input import proposal_turn_input
from tests.unit.graph.nodes.support import _apply_rules, _click_turn, _failing_llm, _server_click
from tests.unit.graph.support import (
    click_on,
    confirm_all,
    copied_question_state,
    suggested_help,
)


def test_render_delivers_provider_deltas_before_return(mocker: MockerFixture) -> None:

    delivered = []
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)

    async def provider_deltas(*, analysis: AssistantAnalysis, **_kwargs: object) -> AsyncIterator[str]:
        analysis.prompt_tokens += 7
        analysis.completion_tokens += 3
        await asyncio.sleep(0)
        yield "First "
        assert delivered == ["First "]
        yield "second."

    async def consume(delta: str) -> None:
        await asyncio.sleep(0)
        delivered.append(delta)

    llm.stream_reply = provider_deltas
    renderer = mocker.Mock()
    renderer.render.return_value = "# Document"
    node = make_render_node(renderer, llm)

    async def render() -> dict[str, object]:
        return await node({
            "session_id": "session",
            "current_stage": "stage_0_pitch",
            "session_state": {},
            "user_message": "Hello",
            "on_delta": consume,
            "analysis": {
                "stage": "stage_0_pitch",
                "summary": "Summary",
                "assistant_message": "",
                "prompt_tokens": 11,
                "completion_tokens": 5,
            },
            "validation": {"stage": "stage_0_pitch", "transition_decision_reason": "Incomplete"},
        })

    result = asyncio.run(render())
    assert delivered == ["First ", "second."]
    rendered = AssistantAnalysis.model_validate(result["analysis"])
    assert rendered.assistant_message == "First second."
    assert (rendered.prompt_tokens, rendered.completion_tokens) == (18, 8)
    llm.reply.assert_not_called()


def test_a_help_only_turn_is_answered_without_a_model_reply(mocker: MockerFixture) -> None:
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    renderer = mocker.Mock()
    renderer.render.return_value = "# Document"
    delivered: list[str] = []

    async def consume(delta: str) -> None:
        await asyncio.sleep(0)
        delivered.append(delta)

    simpler = OpenQuestionItem(id="gate:1", question="Simply put: Who uses it?", options=["Sales"])
    suggested = OpenQuestionItem(id="gate:2", question="Which goal?", options=["Leads"])
    answers = [
        click_on(simpler, SIMPLER_OPTION[Language.EN]),
        click_on(suggested, SUGGEST_OPTION[Language.EN]),
    ]

    async def render() -> dict[str, object]:
        return await make_render_node(renderer, llm)({
            "session_id": "session",
            "current_stage": "stage_1_problem_framing",
            "session_state": {},
            "user_message": "",
            "user_text": "",
            "answers": [item.model_dump(mode="json") for item in answers],
            "help_given": [
                {"question_id": "gate:1", "kind": "simpler"},
                {"question_id": "gate:2", "kind": "suggest"},
            ],
            "on_delta": consume,
            "analysis": AssistantAnalysis(
                stage=Stage.STAGE_1_PROBLEM_FRAMING,
                summary="",
                assistant_message="",
                open_questions=[simpler, suggested],
            ).model_dump(mode="json"),
            "validation": {"stage": "stage_1_problem_framing", "transition_decision_reason": "Incomplete"},
        })

    result = asyncio.run(render())
    message = AssistantAnalysis.model_validate(result["analysis"]).assistant_message
    assert message == (
        "Put more simply:\n\n- **Simply put: Who uses it?**\n\n"
        "A few possible answers are below: pick one, or write your own."
    )
    assert "".join(delivered) == message
    llm.reply.assert_not_called()
    llm.stream_reply.assert_not_called()


def test_help_on_a_question_that_is_gone_is_answered_without_a_model_reply(mocker: MockerFixture) -> None:
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    renderer = mocker.Mock()
    renderer.render.return_value = "# Document"
    gone = OpenQuestionItem(id="gate:gone", question="Who uses it?", options=["Sales"])
    kept = OpenQuestionItem(id="gate:2", question="Which goal?", options=["Leads"])

    async def render() -> dict[str, object]:
        return await make_render_node(renderer, llm)({
            "session_id": "session",
            "current_stage": "stage_1_problem_framing",
            "session_state": {},
            "user_message": "",
            "user_text": "",
            "answers": [click_on(gone, SUGGEST_OPTION[Language.EN]).model_dump(mode="json")],
            "help_given": [],
            "analysis": AssistantAnalysis(
                stage=Stage.STAGE_1_PROBLEM_FRAMING,
                summary="",
                assistant_message="",
                open_questions=[kept],
            ).model_dump(mode="json"),
            "validation": {"stage": "stage_1_problem_framing", "transition_decision_reason": "Incomplete"},
        })

    result = asyncio.run(render())

    assert (
        AssistantAnalysis.model_validate(result["analysis"]).assistant_message == NO_HELP_REPLY[Language.EN]
    )
    llm.reply.assert_not_called()
    llm.stream_reply.assert_not_called()


def test_a_turn_that_says_nothing_is_answered_without_a_model_reply(mocker: MockerFixture) -> None:
    _, previous = confirm_all()
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    renderer = mocker.Mock()
    renderer.render.return_value = "# Document"
    state = copied_question_state(previous)
    state["validation"] = {"stage": previous.stage.value, "transition_decision_reason": "Reopened."}

    async def render() -> dict[str, object]:
        return await make_render_node(renderer, llm)(state)

    result = asyncio.run(render())
    message = AssistantAnalysis.model_validate(result["analysis"]).assistant_message
    assert message == NOTHING_SAID_REPLY[Language.EN]
    llm.reply.assert_not_called()
    llm.stream_reply.assert_not_called()


def test_help_asked_beside_the_copied_proposal_question_is_the_reply(mocker: MockerFixture) -> None:
    _, previous = confirm_all()
    simpler = OpenQuestionItem(id="gate:1", question="Simply put: Who uses it?", options=["Sales"])
    previous.open_questions = [*previous.open_questions, simpler]
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    renderer = mocker.Mock()
    renderer.render.return_value = "# Document"
    state = copied_question_state(previous)
    state["answers"] = [click_on(simpler, SIMPLER_OPTION[Language.EN]).model_dump(mode="json")]
    state["help_given"] = [{"question_id": "gate:1", "kind": "simpler"}]
    state["analysis"] = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        open_questions=[simpler],
    ).model_dump(mode="json")
    state["validation"] = {"stage": previous.stage.value, "transition_decision_reason": "Reopened."}

    async def render() -> dict[str, object]:
        return await make_render_node(renderer, llm)(state)

    message = AssistantAnalysis.model_validate(asyncio.run(render())["analysis"]).assistant_message
    assert message.startswith("Put more simply:")
    llm.reply.assert_not_called()
    llm.stream_reply.assert_not_called()


@pytest.mark.parametrize("kind", ["suggested", "offered", "confirmation", "defer"])
def test_a_click_the_server_applies_is_recorded_even_when_the_model_is_down(
    mocker: MockerFixture,
    kind: str,
) -> None:
    previous, click = _server_click(kind)
    graph = build_turn_graph(llm=_failing_llm(mocker), renderer=MarkdownRenderer())
    delivered: list[str] = []

    async def on_delta(part: str) -> None:
        await asyncio.sleep(0)
        delivered.append(part)

    async def run() -> dict[str, object]:
        return await graph.ainvoke({**_click_turn(previous, [click]), "on_delta": on_delta})

    result = asyncio.run(run())
    output = AssistantTurnOutput.model_validate(result["assistant_output"])
    assert (result["server_applied"], result["said_nothing"]) == (True, False)
    assert output.assistant_message.startswith(CLICK_REPLY[Language.EN])
    assert f"- {click.asked} **{click.option}**" in output.assistant_message
    assert "".join(delivered) == output.assistant_message


def test_a_suggested_pitch_goes_through_extraction_and_challenge(mocker: MockerFixture) -> None:
    pitch = "A weekly meal planner for families"
    question = OpenQuestionItem(question="What is the idea?", field="pitch_summary")
    previous = StageState(
        stage=Stage.STAGE_0_PITCH,
        open_questions=[question],
        question_help=[suggested_help(question, pitch)],
    )
    llm = FakeBrainstormLLM(prompt_loader=PromptLoader())
    analyze, challenge = mocker.spy(llm, "analyze"), mocker.spy(llm, "challenge")
    graph = build_turn_graph(llm=llm, renderer=MarkdownRenderer())

    async def run() -> dict[str, object]:
        return await graph.ainvoke(_click_turn(previous, [click_on(question, pitch)]))

    result = asyncio.run(run())
    analyze.assert_awaited_once()
    challenge.assert_awaited_once()
    output = AssistantTurnOutput.model_validate(result["assistant_output"])
    assert output.stage_clear_enough
    assert output.next_stage is Stage.STAGE_1_PROBLEM_FRAMING
    analysis = AssistantAnalysis.model_validate(result["analysis"])
    assert analysis.extracted_fields.model_dump() == {
        "pitch_summary": pitch,
        "clear_points": [pitch],
        "ambiguities": ["No ambiguity identified."],
        "missing_information": ["No missing information identified."],
    }


@pytest.mark.parametrize(
    "partial_fields",
    [[], [PartialField(field="pitch_summary", detail="The problem is unclear.")]],
    ids=["question-only", "question-with-partial-coverage"],
)
def test_a_suggested_pitch_with_a_blocking_follow_up_does_not_advance(
    mocker: MockerFixture,
    partial_fields: list[PartialField],
) -> None:
    pitch = "Families with school age children"
    question = OpenQuestionItem(question="Who is it for?", field="pitch_summary")
    previous = StageState(
        stage=Stage.STAGE_0_PITCH,
        open_questions=[question],
        question_help=[suggested_help(question, pitch)],
    )
    follow_up = OpenQuestionItem(
        question="What problem do these families face?",
        field="pitch_summary",
        blocking=True,
    )
    uncertainty = "Required field `pitch_summary` is still missing."
    llm = FakeBrainstormLLM(prompt_loader=PromptLoader())
    mocker.patch.object(
        llm,
        "analyze",
        return_value=AssistantAnalysis(
            stage=previous.stage,
            summary="The audience is known.",
            assistant_message="",
            extracted_fields=PitchFields(pitch_summary=None),
            open_questions=[follow_up],
            partial_fields=partial_fields,
            uncertainties=[uncertainty],
        ),
    )
    graph = build_turn_graph(llm=llm, renderer=MarkdownRenderer())

    async def run() -> dict[str, object]:
        return await graph.ainvoke(_click_turn(previous, [click_on(question, pitch)]))

    result = asyncio.run(run())
    output = AssistantTurnOutput.model_validate(result["assistant_output"])
    assert not output.stage_clear_enough
    assert output.next_stage is None
    assert any(q.question == follow_up.question and q.blocking for q in output.open_questions)
    assert uncertainty not in output.uncertainties
    analysis = AssistantAnalysis.model_validate(result["analysis"])
    assert analysis.partial_fields == partial_fields


def test_a_click_the_server_applies_rewrites_the_summary_the_model_wrote_before_it(
    mocker: MockerFixture,
) -> None:
    previous, click = _server_click("offered")
    previous.extracted_fields = ProblemFields(problem_statement="Quotes take three days to approve")
    previous.summary = "Problem framing lacks its users."
    graph = build_turn_graph(llm=_failing_llm(mocker), renderer=MarkdownRenderer())

    async def run() -> dict[str, object]:
        return await graph.ainvoke(_click_turn(previous, [click]))

    result = asyncio.run(run())
    output = AssistantTurnOutput.model_validate(result["assistant_output"])
    # The click filled the users: the summary says so, and names only what stays to clarify.
    assert output.summary.startswith("Problem framing covers so far: Problem, Users and stakeholders. ")
    assert "Still to clarify: " in output.summary
    assert "Users and stakeholders" not in output.summary.partition("Still to clarify: ")[2]
    assert previous.summary not in output.step_markdown
    assert output.summary in output.step_markdown


def test_the_summary_after_a_click_names_the_checks_that_still_fail(mocker: MockerFixture) -> None:
    previous, click = _server_click("offered")
    # The click fills the last required field, yet an objective has no numeric target.
    previous.extracted_fields = ProblemFields(
        problem_statement="Quotes take three days to approve",
        measurable_objectives=["Approve quotes faster"],
        constraints=["EU hosting"],
        non_goals=["Invoicing"],
        hypotheses=["Sales want it"],
        initial_risks=["Adoption"],
        five_w_one_h="Sales approve quotes in the CRM every day",
    )
    graph = build_turn_graph(llm=_failing_llm(mocker), renderer=MarkdownRenderer())

    async def run() -> dict[str, object]:
        return await graph.ainvoke(_click_turn(previous, [click]))

    output = AssistantTurnOutput.model_validate(asyncio.run(run())["assistant_output"])
    assert not output.stage_clear_enough
    assert "Every required field is clear." not in output.summary
    assert output.summary.endswith(
        "To fix: Every objective needs an explicit numeric target or metric value. "
        "A blocking question stays open.",
    )
    # The server asks about the objective: no check says no blocking question is open beside it.
    assert any(item.blocking for item in output.open_questions)
    checks = {item.id: (item.passed, item.message) for item in output.readiness}
    assert checks["blocking_questions"] == (False, "Blocking questions remain open.")


def test_the_summary_after_a_click_never_says_all_is_clear_beside_a_blocking_question(
    mocker: MockerFixture,
) -> None:
    previous, click = _server_click("offered")
    # The click fills the last required field; every check passes but a blocking question.
    previous.extracted_fields = ProblemFields(
        problem_statement="Quotes take three days to approve",
        measurable_objectives=["Approve 90% of quotes within 1 day"],
        constraints=["EU hosting"],
        non_goals=["Invoicing"],
        hypotheses=["Sales want it"],
        initial_risks=["Adoption"],
        five_w_one_h="Sales approve quotes in the CRM every day",
    )
    previous.open_questions.append(
        OpenQuestionItem(id="q-3", question="Who approves exceptions?", blocking=True),
    )
    graph = build_turn_graph(llm=_failing_llm(mocker), renderer=MarkdownRenderer())

    async def run() -> dict[str, object]:
        return await graph.ainvoke(_click_turn(previous, [click]))

    output = AssistantTurnOutput.model_validate(asyncio.run(run())["assistant_output"])
    assert not output.stage_clear_enough
    assert "Who approves exceptions?" in [item.question for item in output.open_questions]
    assert "Every required field is clear." not in output.summary
    assert output.summary.endswith("A blocking question stays open.")


def test_a_click_the_server_applies_is_recorded_when_the_help_asked_beside_it_fails(
    mocker: MockerFixture,
) -> None:
    previous, click = _server_click("offered")
    other = OpenQuestionItem(id="q-2", question="Who pays?", field="constraints")
    previous.open_questions.append(other)
    llm = _failing_llm(mocker)
    llm.help_questions = mocker.AsyncMock(side_effect=RuntimeError("model down"))
    graph = build_turn_graph(llm=llm, renderer=MarkdownRenderer())
    turn = _click_turn(previous, [click, click_on(other, SUGGEST_OPTION[Language.EN])])

    async def run() -> dict[str, object]:
        return await graph.ainvoke(turn)

    result = asyncio.run(run())
    llm.help_questions.assert_awaited_once()
    output = AssistantTurnOutput.model_validate(result["assistant_output"])
    # The click is told and kept; the help is said to have failed, not to be out of date.
    assert f"- {click.asked} **{click.option}**" in output.assistant_message
    assert output.assistant_message.endswith(HELP_FAILED_REPLY[Language.EN])
    stage = AssistantAnalysis.model_validate(result["analysis"])
    assert stage.extracted_fields.model_dump(exclude_none=True)["users_actors"] == ["Sales"]


def test_the_reply_to_a_server_click_names_the_next_question(mocker: MockerFixture) -> None:
    previous, click = _server_click("offered")
    previous.open_questions.append(OpenQuestionItem(id="q-2", question="Who pays?", field="constraints"))
    state = _click_turn(previous, [click])

    async def run() -> AssistantAnalysis:
        state["analysis"] = AssistantAnalysis.model_validate(
            (await make_extract_node(_failing_llm(mocker))(state))["analysis"],
        ).model_dump(mode="json")
        _apply_rules(state)
        renderer = mocker.Mock()
        renderer.render.return_value = "# Document"
        rendered = await make_render_node(renderer, _failing_llm(mocker))(state)
        return AssistantAnalysis.model_validate(rendered["analysis"])

    message = asyncio.run(run()).assistant_message
    assert "Who pays?" in message
    assert "Who uses it?" not in message.split("\n\n")[-1]


def test_the_confirmation_typed_alone_is_told_as_its_click(mocker: MockerFixture) -> None:
    _, previous = confirm_all()
    typed = PROPOSAL_QUESTION.options[Language.EN][0]
    state = _click_turn(previous, [])
    state.update({"user_message": typed, "user_text": typed, "typed_text": typed})
    state.update(**proposal_turn_input(typed, previous, []))
    renderer = mocker.Mock()
    renderer.render.return_value = "# Document"

    async def run() -> AssistantAnalysis:
        state["analysis"] = AssistantAnalysis.model_validate(
            (await make_extract_node(_failing_llm(mocker))(state))["analysis"],
        ).model_dump(mode="json")
        _apply_rules(state)
        rendered = await make_render_node(renderer, _failing_llm(mocker))(state)
        return AssistantAnalysis.model_validate(rendered["analysis"])

    assert f"**{typed}**" in asyncio.run(run()).assistant_message
