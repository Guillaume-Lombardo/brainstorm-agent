"""Turns the server handles alone: clicks it applies, turns that say nothing."""

from __future__ import annotations

import asyncio
from typing import Any, cast

import pytest
from pytest_mock import MockerFixture  # noqa: TC002

from brainstorm_agent.core.answers import (
    CLICK_REPLY,
    HELP_FAILED_REPLY,
    NOTHING_SAID_REPLY,
    AnswerKind,
    ChosenAnswer,
)
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.gate_questions import (
    PROPOSAL_QUESTION,
    SIMPLER_OPTION,
    gate_id,
)
from brainstorm_agent.core.models import (
    SUGGEST_OPTION,
    AssistantAnalysis,
    AssistantTurnOutput,
    BrainstormSessionState,
    Clarification,
    CoverageStatus,
    OpenQuestionItem,
    QuestionHelp,
    ReadinessItem,
    StageState,
    StageValidationResult,
    clipped,
)
from brainstorm_agent.core.partial_coverage import PartialCoverage, PartialField, PartialStatus
from brainstorm_agent.core.stage_contracts import (
    BacklogFields,
    BacklogItem,
    ProblemFields,
    RiskField,
    RiskFields,
)
from brainstorm_agent.graph.builder import build_turn_graph
from brainstorm_agent.graph.nodes import (
    apply_stage_rules,
    make_challenge_node,
    make_extract_node,
    make_render_node,
)
from brainstorm_agent.graph.state import TurnGraphState  # noqa: TC001
from brainstorm_agent.services.llm_client import OpenAICompatibleBrainstormLLM
from brainstorm_agent.services.markdown import MarkdownRenderer
from brainstorm_agent.services.prompt_loader import PromptLoader
from brainstorm_agent.services.session_service import _still_put_off  # noqa: PLC2701 - stored by the service
from brainstorm_agent.services.turn_input import proposal_turn_input
from tests.unit.graph.support import (
    click_on,
    confirm_all,
    conflict_stage,
    copied_question_state,
    run_extract,
    run_help,
    suggested_help,
)


def _click_turn(previous: StageState, answers: list[ChosenAnswer]) -> TurnGraphState:
    """Build the graph state of a turn of clicks alone on a stored stage.

    Args:
        previous (StageState): Stored stage.
        answers (list[ChosenAnswer]): Options the user chose.

    Returns:
        TurnGraphState: Graph state the extract and challenge nodes read.
    """
    session = BrainstormSessionState(
        session_id="s",
        current_stage=previous.stage,
        stage_states={previous.stage.value: previous},
    )
    return {
        "session_id": "s",
        "session_state": session.model_dump(mode="json"),
        "current_stage": previous.stage.value,
        "user_message": "clicks",
        "user_text": "",
        "typed_text": "",
        "answers": [item.model_dump(mode="json") for item in answers],
        "comment_text": "",
        "opening": False,
    }


def _server_click(kind: str) -> tuple[StageState, ChosenAnswer]:
    """Build a stored stage and a click on it the server applies itself.

    Args:
        kind (str): Which click: a suggested answer, an offered item, the confirmation, or putting
            a conflict off.

    Returns:
        tuple[StageState, ChosenAnswer]: Stored stage and the click.
    """
    if kind == "confirmation":
        confirm, previous = confirm_all()
        return previous, click_on(confirm, PROPOSAL_QUESTION.options[Language.EN][0])
    if kind == "defer":
        conflict, previous = conflict_stage(gate_id("contradictions", "Ops pay vs Sales pay"))
        return previous, click_on(conflict, "Both, depending on the context: I will explain")
    who = OpenQuestionItem(
        id="q-1",
        question="Who uses it?",
        field="users_actors",
        options=["Ops", "Sales"],
        options_are_items=True,
    )
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, open_questions=[who])
    if kind == "suggested":
        previous.question_help = [suggested_help(who, "Support")]
        return previous, click_on(who, "Support")
    return previous, click_on(who, "Sales")


@pytest.mark.parametrize("kind", ["suggested", "offered", "confirmation", "defer"])
def test_a_click_the_server_applies_asks_the_model_nothing(mocker: MockerFixture, kind: str) -> None:
    previous, click = _server_click(kind)
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    llm.analyze = mocker.AsyncMock(side_effect=AssertionError("no analysis"))
    llm.challenge = mocker.AsyncMock(side_effect=AssertionError("no challenge"))
    state = _click_turn(previous, [click])

    async def run() -> dict[str, object]:
        update = await make_extract_node(llm)(state)
        state["analysis"] = AssistantAnalysis.model_validate(update["analysis"]).model_dump(mode="json")
        return await make_challenge_node(llm)(state)

    assert asyncio.run(run()) == {}
    llm.analyze.assert_not_called()
    llm.challenge.assert_not_called()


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


@pytest.mark.parametrize(
    "click",
    [
        # A conflict choice: which statement it keeps is for the analysis to apply.
        "conflict",
        # An option offered on a text field may be a value or a verdict ("Yes"): it is read.
        "text",
        # An answer the user picked on a question about no field.
        "no_field",
        # An option on a list question the analysis did not mark as an item: maybe an action.
        "unmarked",
        # Two different suggested values for one text field: which one, or both, is for it to say.
        "two_texts",
    ],
)
def test_a_click_the_server_cannot_apply_is_read_by_the_analysis(mocker: MockerFixture, click: str) -> None:
    answers: list[ChosenAnswer] = []
    if click == "conflict":
        question, previous = conflict_stage(gate_id("contradictions", "Ops pay vs Sales pay"))
        answers = [click_on(question, "The most recent statement")]
    elif click == "unmarked":
        previous, answer = _server_click("offered")
        previous.open_questions[0].options_are_items = False
        answers = [answer]
    elif click == "two_texts":
        what = OpenQuestionItem(id="q-1", question="What is the problem?", field="problem_statement")
        why = OpenQuestionItem(id="q-2", question="Why does it matter?", field="problem_statement")
        previous = StageState(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            open_questions=[what, why],
            question_help=[suggested_help(what, "Leads wait"), suggested_help(why, "Quotes get lost")],
        )
        answers = [click_on(what, "Leads wait"), click_on(why, "Quotes get lost")]
    else:
        question = OpenQuestionItem(
            id="q-1",
            question="Is the problem that leads wait?",
            field="problem_statement" if click == "text" else None,
            options=["Yes", "No"],
        )
        previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, open_questions=[question])
        answers = [click_on(question, "Yes")]
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    llm.analyze = mocker.AsyncMock(
        return_value=AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
    )
    llm.challenge = mocker.AsyncMock(
        return_value=AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
    )
    state = _click_turn(previous, answers)

    async def run() -> None:
        update = await make_extract_node(llm)(state)
        state["analysis"] = AssistantAnalysis.model_validate(update["analysis"]).model_dump(mode="json")
        await make_challenge_node(llm)(state)

    asyncio.run(run())
    llm.analyze.assert_awaited_once()
    llm.challenge.assert_awaited_once()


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


def test_an_item_added_to_a_proposed_list_states_no_fact_on_the_list():
    previous, click = _server_click("offered")
    previous.extracted_fields = ProblemFields(users_actors=["Ops"])
    previous.partial_fields = {"users_actors": PartialCoverage(status=PartialStatus.PROPOSED)}
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[click],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True) == {"users_actors": ["Ops", "Sales"]}
    assert {item.field: item.status for item in analysis.partial_fields}[
        "users_actors"
    ] is PartialStatus.PROPOSED
    assert [fact.statement for fact in analysis.facts if fact.field == "users_actors"] == []


def test_a_turn_that_says_nothing_keeps_the_checks_the_document_shows():
    _, previous = confirm_all()
    previous.readiness = [ReadinessItem(id="users", passed=True, message="Users are named.")]
    previous.coverage = {"users_actors": CoverageStatus.CLEAR}
    update = apply_stage_rules(copied_question_state(previous))
    validation = StageValidationResult.model_validate(update["validation"])
    assert validation.readiness == previous.readiness
    assert validation.coverage == previous.coverage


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


def _two_texts() -> tuple[StageState, list[ChosenAnswer]]:
    what = OpenQuestionItem(id="q-1", question="What is the problem?", field="problem_statement")
    why = OpenQuestionItem(id="q-2", question="Why does it matter?", field="problem_statement")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[what, why],
        question_help=[suggested_help(what, "Leads wait"), suggested_help(why, "Quotes get lost")],
    )
    return previous, [click_on(what, "Leads wait"), click_on(why, "Quotes get lost")]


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


def test_an_item_clicked_beside_typed_text_leaves_its_proposed_list_to_confirm():
    previous, click = _server_click("offered")
    previous.extracted_fields = ProblemFields(users_actors=["Ops"])
    previous.partial_fields = {"users_actors": PartialCoverage(status=PartialStatus.PROPOSED)}
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        user_text="The budget is 15k.",
        answers=[click],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True) == {"users_actors": ["Ops", "Sales"]}
    assert {item.field: item.status for item in analysis.partial_fields}[
        "users_actors"
    ] is PartialStatus.PROPOSED
    assert [fact.statement for fact in analysis.facts if fact.field == "users_actors"] == []


def test_a_turn_that_says_nothing_keeps_the_questions_its_checks_asked():
    _, previous = confirm_all()
    previous.readiness = [ReadinessItem(id="users", passed=True, message="Users are named.")]
    asked = OpenQuestionItem(id=gate_id("consistency", "Ops"), question="Does Ops still apply?")
    previous.open_questions = [*previous.open_questions, asked]
    update = apply_stage_rules(copied_question_state(previous))
    analysis = AssistantAnalysis.model_validate(update["analysis"])
    assert analysis.open_questions == previous.open_questions


def test_a_turn_that_says_nothing_on_a_stage_stored_without_checks_checks_it_again():
    _, previous = confirm_all()
    update = apply_stage_rules(copied_question_state(previous))
    assert StageValidationResult.model_validate(update["validation"]).readiness != []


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


def test_competing_suggestions_left_open_keep_their_help():
    previous, answers = _two_texts()
    update = run_help(
        previous.open_questions,
        answers,
        kept=previous.question_help,
        language="I answer in English.",
    )
    assert [item["question_id"] for item in update["question_help"]] == ["q-1", "q-2"]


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


def test_a_gap_found_beside_a_clicked_item_stays_open_on_the_proposed_list():
    previous, click = _server_click("offered")
    previous.extracted_fields = ProblemFields(users_actors=["Ops"])
    previous.partial_fields = {"users_actors": PartialCoverage(status=PartialStatus.PROPOSED)}
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            partial_fields=[PartialField(field="users_actors", detail="Who validates quotes is unknown")],
        ),
        previous=previous,
        user_text="I still do not know who validates quotes.",
        answers=[click],
    )
    reason = {item.field: item for item in analysis.partial_fields}["users_actors"]
    assert reason.status is PartialStatus.PROPOSED
    assert reason.detail == "Who validates quotes is unknown"


def _defer_beside(option: str) -> tuple[StageState, list[ChosenAnswer]]:
    """Build a stored conflict and a turn clicking a conflict option beside an unrelated "Yes".

    Args:
        option (str): Option clicked on the conflict question.

    Returns:
        tuple[StageState, list[ChosenAnswer]]: Stored stage and the clicks.
    """
    conflict, previous = conflict_stage(gate_id("contradictions", "Ops pay vs Sales pay"))
    other = OpenQuestionItem(id="q-1", question="Is the pilot in June?", options=["Yes", "No"])
    previous.open_questions.append(other)
    return previous, [click_on(conflict, option), click_on(other, "Yes")]


@pytest.mark.parametrize(
    ("option", "kept"),
    [
        ("Both, depending on the context: I will explain", ["Ops pay vs Sales pay"]),
        ("The most recent statement", []),
    ],
)
@pytest.mark.parametrize("typed", ["", "The pilot starts in June."])
def test_only_naming_a_statement_settles_a_conflict_in_a_turn_the_analysis_reads(
    mocker: MockerFixture,
    option: str,
    kept: list[str],
    typed: str,
) -> None:
    previous, answers = _defer_beside(option)
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    # The analysis reads the turn and leaves the conflict out, as the challenge does.
    llm.analyze = mocker.AsyncMock(
        return_value=AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
    )
    llm.challenge = mocker.AsyncMock(
        return_value=AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
    )
    state = _click_turn(previous, answers)
    # Text typed beside the deferral does not settle the conflict when the analysis omits it.
    state.update({"user_message": typed, "user_text": typed, "typed_text": typed})

    async def run() -> AssistantAnalysis:
        update = await make_extract_node(llm)(state)
        extracted = AssistantAnalysis.model_validate(update["analysis"])
        assert extracted.contradictions == kept
        state["analysis"] = extracted.model_dump(mode="json")
        challenged = await make_challenge_node(llm)(state)
        return AssistantAnalysis.model_validate(challenged["analysis"])

    assert asyncio.run(run()).contradictions == kept
    llm.analyze.assert_awaited_once()
    validation = StageValidationResult.model_validate(apply_stage_rules(state)["validation"])
    assert not validation.stage_is_clear_enough


@pytest.mark.parametrize(
    ("deferred", "resolved", "kept"),
    [
        # Put off on an earlier turn: an unrelated typed turn the analysis reads leaves it standing,
        # while a conflict found after the deferral is the analysis's to drop.
        (["Ops pay vs Sales pay"], False, ["Ops pay vs Sales pay"]),
        # The analysis resolving the conflict question is the explanation the deferral waited for.
        (["Ops pay vs Sales pay"], True, []),
        # Never put off: the analysis decides, as before.
        ([], False, []),
    ],
    ids=["put-off", "explained", "never-put-off"],
)
def test_a_conflict_put_off_earlier_stays_until_the_analysis_resolves_its_question(
    mocker: MockerFixture,
    deferred: list[str],
    resolved: bool,  # noqa: FBT001 - parametrized case
    kept: list[str],
) -> None:
    conflict, previous = conflict_stage(gate_id("contradictions", "Ops pay vs Sales pay"))
    # A second conflict the analysis found after the deferral, settled by the typed turn.
    previous.contradictions.append("Q1 vs Q3 launch")
    previous.deferred_contradictions = deferred
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        resolved_question_ids=[conflict.id] if resolved else [],
    )
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    llm.analyze = mocker.AsyncMock(return_value=patch)
    llm.challenge = mocker.AsyncMock(return_value=patch.model_copy())
    typed = "The pilot starts in June."
    state = _click_turn(previous, [])
    state.update({"user_message": typed, "user_text": typed, "typed_text": typed})

    async def run() -> AssistantAnalysis:
        update = await make_extract_node(llm)(state)
        extracted = AssistantAnalysis.model_validate(update["analysis"])
        assert extracted.contradictions == kept
        assert update["deferred_contradictions"] == kept
        state["analysis"] = extracted.model_dump(mode="json")
        challenged = await make_challenge_node(llm)(state)
        return AssistantAnalysis.model_validate(challenged["analysis"])

    assert asyncio.run(run()).contradictions == kept
    llm.analyze.assert_awaited_once()


# Listed by the analysis, the challenge, or the analysis alone while the challenge omits it.
@pytest.mark.parametrize("found_by", ["analysis", "challenge", "analysis-only"])
# Written again with a final full stop, the conflict is the same one, kept as the analysis wrote it.
@pytest.mark.parametrize("written", ["Ops pay vs Sales pay", "Ops pay vs Sales pay."])
def test_a_conflict_put_off_stays_put_off_while_the_analysis_still_lists_it(
    mocker: MockerFixture,
    found_by: str,
    written: str,
) -> None:
    conflict, previous = conflict_stage(gate_id("contradictions", "Ops pay vs Sales pay"))
    previous.deferred_contradictions = ["Ops pay vs Sales pay"]
    # The analysis marks the conflict question resolved, yet still lists the conflict.
    listed = [written]
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        resolved_question_ids=[conflict.id],
        contradictions=[] if found_by == "challenge" else listed,
    )
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    llm.analyze = mocker.AsyncMock(return_value=patch)
    llm.challenge = mocker.AsyncMock(
        return_value=patch.model_copy(
            update={"contradictions": [] if found_by == "analysis-only" else listed},
        ),
    )
    typed = "The pilot starts in June."
    state = _click_turn(previous, [])
    state.update({"user_message": typed, "user_text": typed, "typed_text": typed})

    async def run() -> dict[str, object]:
        update = await make_extract_node(llm)(state)
        state["analysis"] = AssistantAnalysis.model_validate(update["analysis"]).model_dump(mode="json")
        return {**update, **await make_challenge_node(llm)(state)}

    update = asyncio.run(run())
    assert AssistantAnalysis.model_validate(update["analysis"]).contradictions == listed
    # Still listed, it was not explained: a later turn omitting it does not settle it.
    assert update["deferred_contradictions"] == listed


@pytest.mark.parametrize(("listed", "kept"), [([], []), (["Ops pay vs Sales pay"], ["Ops pay vs Sales pay"])])
def test_a_conflict_question_saved_by_an_older_version_and_reworded_on_request_still_explains_what_was_put_off(
    mocker: MockerFixture,
    listed: list[str],
    kept: list[str],
) -> None:
    # Saved before `gate:` ids named their check: only its first wording tells it is the conflict
    # question, and a simpler wording given on request replaced it on the stored question.
    conflict, previous = conflict_stage("gate:" + "d" * 31)
    asked = conflict.question
    conflict.question = "Simply put: which pay rule is right?"
    previous.question_help = [
        QuestionHelp(asked=asked, question=conflict.question, options=[], question_id=conflict.id),
    ]
    previous.deferred_contradictions = ["Ops pay vs Sales pay"]
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        resolved_question_ids=[conflict.id],
        contradictions=listed,
    )
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    llm.analyze = mocker.AsyncMock(return_value=patch)
    llm.challenge = mocker.AsyncMock(return_value=patch.model_copy())
    typed = "Ops pay; Sales only approves."
    state = _click_turn(previous, [])
    state.update({"user_message": typed, "user_text": typed, "typed_text": typed})

    async def run() -> dict[str, object]:
        update = await make_extract_node(llm)(state)
        state["analysis"] = AssistantAnalysis.model_validate(update["analysis"]).model_dump(mode="json")
        return {**update, **await make_challenge_node(llm)(state)}

    update = asyncio.run(run())
    assert AssistantAnalysis.model_validate(update["analysis"]).contradictions == kept
    assert update["deferred_contradictions"] == kept


def test_a_conflict_put_off_is_listed_once_when_the_challenge_words_it_a_little_differently(
    mocker: MockerFixture,
) -> None:
    conflict, previous = conflict_stage(gate_id("contradictions", "Ops pay vs Sales pay"))
    previous.deferred_contradictions = ["Ops pay vs Sales pay"]
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        resolved_question_ids=[conflict.id],
        contradictions=["Ops pay vs Sales pay"],
    )
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    llm.analyze = mocker.AsyncMock(return_value=patch)
    llm.challenge = mocker.AsyncMock(
        return_value=patch.model_copy(update={"contradictions": ["ops pay vs sales pay."]}),
    )
    typed = "The pilot starts in June."
    state = _click_turn(previous, [])
    state.update({"user_message": typed, "user_text": typed, "typed_text": typed})

    async def run() -> dict[str, object]:
        update = await make_extract_node(llm)(state)
        state["analysis"] = AssistantAnalysis.model_validate(update["analysis"]).model_dump(mode="json")
        return {**update, **await make_challenge_node(llm)(state)}

    update = asyncio.run(run())
    # The same conflict, as first listed: the conflict question names it once.
    assert AssistantAnalysis.model_validate(update["analysis"]).contradictions == ["Ops pay vs Sales pay"]
    assert update["deferred_contradictions"] == ["Ops pay vs Sales pay"]


def test_a_stage_stored_before_it_kept_what_was_put_off_reads_a_reworded_older_conflict_question(
    mocker: MockerFixture,
) -> None:
    # An older version's conflict question, reworded on request, then put off: the clarification
    # holds the simpler wording, the help the first one.
    conflict, built = conflict_stage("gate:" + "e" * 31)
    asked = conflict.question
    conflict.question = "Simply put: which pay rule is right?"
    built.question_help = [
        QuestionHelp(asked=asked, question=conflict.question, options=[], question_id=conflict.id),
    ]
    built.clarifications.append(
        Clarification(
            question_id=conflict.id,
            question=conflict.question,
            answer="Both, depending on the context: I will explain",
        ),
    )
    stored = built.model_dump(mode="json")
    del stored["deferred_contradictions"]
    previous = StageState.model_validate(stored)
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    llm.analyze = mocker.AsyncMock(
        return_value=AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
    )
    typed = "The pilot starts in June."
    state = _click_turn(previous, [])
    state.update({"user_message": typed, "user_text": typed, "typed_text": typed})

    async def run() -> dict[str, object]:
        return await make_extract_node(llm)(state)

    update = asyncio.run(run())
    assert AssistantAnalysis.model_validate(update["analysis"]).contradictions == ["Ops pay vs Sales pay"]
    assert update["deferred_contradictions"] == ["Ops pay vs Sales pay"]


def test_a_conflict_put_off_under_another_wording_stays_put_off_once_listed_once(
    mocker: MockerFixture,
) -> None:
    # Stored before conflicts were kept once: the same conflict twice, put off as the second.
    _, previous = conflict_stage(gate_id("contradictions", "Ops pay vs Sales pay"))
    previous.contradictions.append("ops pay vs sales pay.")
    previous.deferred_contradictions = ["ops pay vs sales pay."]
    other = OpenQuestionItem(id="q-1", question="Is the pilot in June?", options=["Yes", "No"])
    previous.open_questions.append(other)
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    llm.analyze = mocker.AsyncMock(
        return_value=AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
    )

    async def run(state: TurnGraphState) -> dict[str, object]:
        return await make_extract_node(llm)(state)

    # Turn 1, a click on another question: the conflict is listed once, and stays put off.
    first = asyncio.run(run(_click_turn(previous, [click_on(other, "Yes")])))
    analysis = AssistantAnalysis.model_validate(first["analysis"])
    assert analysis.contradictions == ["Ops pay vs Sales pay"]
    stored = _still_put_off({**first, "analysis": analysis.model_dump(mode="json")})
    assert stored == ["Ops pay vs Sales pay"]
    # Turn 2, unrelated typed text the analysis reads without the conflict: it still waits.
    previous.contradictions, previous.deferred_contradictions = analysis.contradictions, stored
    typed = "The pilot starts in June."
    state = _click_turn(previous, [])
    state.update({"user_message": typed, "user_text": typed, "typed_text": typed})
    second = asyncio.run(run(state))
    assert AssistantAnalysis.model_validate(second["analysis"]).contradictions == ["Ops pay vs Sales pay"]


def test_a_click_on_another_question_keeps_what_was_put_off_whatever_the_analysis_resolves(
    mocker: MockerFixture,
) -> None:
    conflict, previous = conflict_stage(gate_id("contradictions", "Ops pay vs Sales pay"))
    other = OpenQuestionItem(id="q-1", question="Is the pilot in June?", options=["Yes", "No"])
    previous.open_questions.append(other)
    previous.deferred_contradictions = ["Ops pay vs Sales pay"]
    # The analysis reads the click and marks the conflict question resolved: a click on another
    # question is no explanation, so the conflict and its deferral both stay.
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        resolved_question_ids=[conflict.id],
    )
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    llm.analyze = mocker.AsyncMock(return_value=patch)
    llm.challenge = mocker.AsyncMock(return_value=patch.model_copy())
    state = _click_turn(previous, [click_on(other, "Yes")])

    async def run() -> dict[str, object]:
        return await make_extract_node(llm)(state)

    update = asyncio.run(run())
    llm.analyze.assert_awaited_once()
    assert AssistantAnalysis.model_validate(update["analysis"]).contradictions == ["Ops pay vs Sales pay"]
    assert update["deferred_contradictions"] == ["Ops pay vs Sales pay"]


@pytest.mark.parametrize(
    ("answer", "kept"),
    [
        # Put off before the stage kept what was: its clarification still tells.
        ("Both, depending on the context: I will explain", ["Ops pay vs Sales pay"]),
        ("Ops pay", []),
    ],
)
def test_a_stage_stored_before_it_kept_what_was_put_off_still_keeps_the_conflict(
    mocker: MockerFixture,
    answer: str,
    kept: list[str],
) -> None:
    conflict, built = conflict_stage(gate_id("contradictions", "Ops pay vs Sales pay"))
    built.clarifications.append(
        Clarification(question_id=conflict.id, question=conflict.question, answer=answer),
    )
    # A conflict found after the choice was put off: the analysis's to keep or drop.
    built.contradictions.append("Q1 vs Q3 launch")
    # As read back from a session saved before `deferred_contradictions` existed.
    stored = built.model_dump(mode="json")
    del stored["deferred_contradictions"]
    previous = StageState.model_validate(stored)
    assert previous.deferred_contradictions is None
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    llm.analyze = mocker.AsyncMock(
        return_value=AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
    )
    typed = "The pilot starts in June."
    state = _click_turn(previous, [])
    state.update({"user_message": typed, "user_text": typed, "typed_text": typed})

    async def run() -> dict[str, object]:
        return await make_extract_node(llm)(state)

    update = asyncio.run(run())
    assert AssistantAnalysis.model_validate(update["analysis"]).contradictions == kept
    assert update["deferred_contradictions"] == kept


LONG_STATEMENT = "Ops pay " + "for every regional quote " * 90


@pytest.mark.parametrize(
    ("listed", "stored", "kept"),
    [
        # A statement holding `; ` is read whole: a later statement it contains was not put off.
        ("Ops pay; Sales pay", ["Ops pay; Sales pay", "Sales pay"], ["Ops pay; Sales pay"]),
        # Read as two statements or as one holding both, the list no longer tells: every one waits.
        (
            "Ops pay; Sales pay",
            ["Ops pay", "Sales pay", "Ops pay; Sales pay"],
            ["Ops pay", "Sales pay", "Ops pay; Sales pay"],
        ),
        # A question cut at its length limit no longer tells what it listed: every statement waits.
        (LONG_STATEMENT, [LONG_STATEMENT, "Q1 vs Q3 launch"], [LONG_STATEMENT, "Q1 vs Q3 launch"]),
    ],
)
def test_an_old_deferral_puts_off_what_its_question_listed_or_everything_when_it_cannot_tell(
    mocker: MockerFixture,
    listed: str,
    stored: list[str],
    kept: list[str],
) -> None:
    conflict, built = conflict_stage(gate_id("contradictions", listed))
    question = f"These statements conflict: {listed}. Which one is correct?"
    built.clarifications.append(
        Clarification(
            question_id=conflict.id,
            question=clipped(question),
            answer="Both, depending on the context: I will explain",
        ),
    )
    built.contradictions = stored
    raw = built.model_dump(mode="json")
    del raw["deferred_contradictions"]
    previous = StageState.model_validate(raw)
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    llm.analyze = mocker.AsyncMock(
        return_value=AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
    )
    typed = "The pilot starts in June."
    state = _click_turn(previous, [])
    state.update({"user_message": typed, "user_text": typed, "typed_text": typed})

    async def run() -> dict[str, object]:
        return await make_extract_node(llm)(state)

    assert asyncio.run(run())["deferred_contradictions"] == kept


@pytest.mark.parametrize(
    ("option", "deferred"),
    [
        # "I will explain" puts off the statements stored when it is chosen.
        ("Both, depending on the context: I will explain", ["Ops pay vs Sales pay"]),
        # Naming a statement settles the conflict: nothing waits any more.
        ("Ops pay", []),
    ],
)
def test_the_answer_to_a_conflict_question_records_what_is_put_off(
    mocker: MockerFixture,
    option: str,
    deferred: list[str],
) -> None:
    conflict, previous = conflict_stage(gate_id("contradictions", "Ops pay vs Sales pay"))
    previous.deferred_contradictions = ["Ops pay vs Sales pay"] if not deferred else []
    answer = ChosenAnswer(
        question_id=conflict.id,
        question=conflict.question,
        asked=conflict.question,
        option=option,
        kind=AnswerKind.VALUE,
    )
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    llm.analyze = mocker.AsyncMock(
        return_value=AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
    )

    async def run() -> dict[str, object]:
        return await make_extract_node(llm)(_click_turn(previous, [answer]))

    assert asyncio.run(run())["deferred_contradictions"] == deferred


@pytest.mark.parametrize("typed", ["", "The pilot starts in June."])
def test_help_asked_on_a_conflict_beside_another_click_does_not_settle_it(
    mocker: MockerFixture,
    typed: str,
) -> None:
    previous, answers = _defer_beside(SIMPLER_OPTION[Language.EN])
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    # The analysis reads the turn and leaves the conflict out.
    llm.analyze = mocker.AsyncMock(
        return_value=AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
    )
    state = _click_turn(previous, answers)
    state.update({"user_message": typed, "user_text": typed, "typed_text": typed})

    async def run() -> AssistantAnalysis:
        return AssistantAnalysis.model_validate((await make_extract_node(llm)(state))["analysis"])

    assert asyncio.run(run()).contradictions == ["Ops pay vs Sales pay"]


def _support_gap(option: str) -> tuple[StageState, ChosenAnswer]:
    """Build a list holding "Support team" with a gap, and a click suggesting an item on its gap.

    Args:
        option (str): Suggested item clicked.

    Returns:
        tuple[StageState, ChosenAnswer]: Stored stage and the click.
    """
    gap = OpenQuestionItem(
        id=gate_id("field:users_actors"),
        question="Users and stakeholders are incomplete: who validates the quotes?",
        field="users_actors",
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[gap],
        extracted_fields=ProblemFields(users_actors=["Support team"]),
        partial_fields={"users_actors": PartialCoverage(detail="Who validates the quotes is unknown.")},
        question_help=[suggested_help(gap, option)],
    )
    return previous, click_on(gap, option)


@pytest.mark.parametrize("typed", ["", "The pilot starts in June."])
@pytest.mark.parametrize("option", ["Support team", "support team."])
def test_an_item_listed_already_up_to_case_adds_nothing_and_keeps_the_gap(
    mocker: MockerFixture,
    option: str,
    typed: str,
) -> None:
    previous, click = _support_gap(option)
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    # Read beside typed text, the analysis sets nothing and finds no gap.
    llm.analyze = mocker.AsyncMock(
        return_value=AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
    )
    state = _click_turn(previous, [click])
    state.update({"user_message": typed, "user_text": typed, "typed_text": typed})

    async def run() -> AssistantAnalysis:
        return AssistantAnalysis.model_validate((await make_extract_node(llm)(state))["analysis"])

    analysis = asyncio.run(run())
    assert analysis.extracted_fields.model_dump(exclude_none=True)["users_actors"] == ["Support team"]
    reasons = {item.field: item.reason for item in analysis.partial_fields}
    assert reasons["users_actors"] == "Who validates the quotes is unknown."


@pytest.mark.parametrize(
    ("on_gap", "elsewhere", "typed", "model_items", "closed"),
    [
        # An item listed already on the gap, a new one on another question: the gap stays.
        ("support team.", "users_actors", "", None, False),
        # A new item on another question beside unrelated text: the gap stays.
        (None, "users_actors", "The pilot starts in June.", None, False),
        # An item listed already on the gap, the missing one typed: the text answers the gap.
        ("support team.", "users_actors", "Finance validates the quotes.", ["Support team", "Finance"], True),
        # A new item on the gap the analysis left out of the list it set: the gap stays.
        ("Finance", None, "The pilot starts in June.", ["Support team"], False),
        # A click on another field beside unrelated text, the list read as it was: the gap stays.
        (None, "constraints", "The pilot starts in June.", ["Support team"], False),
        # The same item clicked for another field does not hide the one typed for this one.
        ("support team.", "constraints", "Finance validates the quotes.", ["Support team", "Finance"], True),
    ],
)
def test_a_list_gap_closes_only_on_an_item_that_answers_it(  # noqa: PLR0913, PLR0917 - parametrized case
    mocker: MockerFixture,
    on_gap: str | None,
    elsewhere: str | None,
    typed: str,
    model_items: list[str] | None,
    closed: bool,  # noqa: FBT001 - parametrized expectation
) -> None:
    previous, click = _support_gap(on_gap or "Support team")
    other = OpenQuestionItem(
        id="q-other",
        question="Who else uses the tool?" if elsewhere == "users_actors" else "What else limits the pilot?",
        field=elsewhere or "constraints",
        options=["Sales", "Ops"] if elsewhere == "users_actors" else ["Finance", "Budget"],
        options_are_items=True,
    )
    previous.open_questions.append(other)
    clicks = [
        *([click_on(other, other.options[0])] if elsewhere else []),
        *([click] if on_gap else []),
    ]
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    llm.analyze = mocker.AsyncMock(
        return_value=AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=model_items),
        ),
    )
    state = _click_turn(previous, clicks)
    state.update({"user_message": typed, "user_text": typed, "typed_text": typed})
    state.update(proposal_turn_input(typed, previous, clicks))

    async def run() -> AssistantAnalysis:
        return AssistantAnalysis.model_validate((await make_extract_node(llm)(state))["analysis"])

    reasons = {item.field: item.reason for item in asyncio.run(run()).partial_fields}
    assert ("users_actors" not in reasons) is closed


def test_an_item_the_typed_text_removes_beside_a_click_elsewhere_closes_the_gap(
    mocker: MockerFixture,
) -> None:
    gap = OpenQuestionItem(
        id=gate_id("field:users_actors"),
        question="Users and stakeholders are incomplete: does Finance take part?",
        field="users_actors",
    )
    other = OpenQuestionItem(
        id="q-login",
        question="How do users sign in?",
        field="constraints",
        options=["SSO"],
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[gap, other],
        extracted_fields=ProblemFields(users_actors=["Support team", "Finance"]),
        partial_fields={"users_actors": PartialCoverage(detail="Whether Finance takes part is unclear.")},
    )
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    # The analysis reads the typed text as dropping Finance, and finds no gap left.
    llm.analyze = mocker.AsyncMock(
        return_value=AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Support team"]),
        ),
    )
    typed = "Only the Support team is concerned."
    state = _click_turn(previous, [click_on(other, "SSO")])
    state.update({"user_message": typed, "user_text": typed, "typed_text": typed})

    async def run() -> AssistantAnalysis:
        return AssistantAnalysis.model_validate((await make_extract_node(llm)(state))["analysis"])

    analysis = asyncio.run(run())
    assert analysis.extracted_fields.model_dump(exclude_none=True)["users_actors"] == ["Support team"]
    assert "users_actors" not in {item.field for item in analysis.partial_fields}


@pytest.mark.parametrize(
    ("typed", "closed"),
    [
        ("The Support team is the only user, that is complete.", True),
        # Clicks alone: the analysis confirming the list read nothing typed.
        ("", False),
    ],
)
def test_a_list_the_typed_text_confirms_beside_a_click_elsewhere_closes_the_gap(
    mocker: MockerFixture,
    typed: str,
    closed: bool,  # noqa: FBT001 - parametrized expectation
) -> None:
    previous, _ = _support_gap("Finance")
    other = OpenQuestionItem(
        id="q-login",
        question="How do users sign in?",
        field="constraints",
        options=["SSO"],
    )
    previous.open_questions.append(other)
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    # The analysis reads the typed text as confirming the list as it is.
    llm.analyze = mocker.AsyncMock(
        return_value=AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Support team"]),
            confirmed_fields=["users_actors"],
        ),
    )
    state = _click_turn(previous, [click_on(other, "SSO")])
    state.update({"user_message": typed, "user_text": typed, "typed_text": typed})

    async def run() -> AssistantAnalysis:
        return AssistantAnalysis.model_validate((await make_extract_node(llm)(state))["analysis"])

    assert ("users_actors" not in {item.field for item in asyncio.run(run()).partial_fields}) is closed


def _apply_rules(state: TurnGraphState) -> None:
    """Run the stage rules on a turn, keeping their analysis and validation in its state.

    Args:
        state (TurnGraphState): Graph state after the extract node; updated in place.
    """
    update = apply_stage_rules(state)
    state["analysis"] = cast("dict[str, Any]", update["analysis"])
    state["validation"] = cast("dict[str, Any]", update["validation"])


def _failing_llm(mocker: MockerFixture) -> OpenAICompatibleBrainstormLLM:
    """Build a model client whose every call fails.

    Args:
        mocker (MockerFixture): Mock factory.

    Returns:
        OpenAICompatibleBrainstormLLM: Client failing on any analysis, challenge or reply.
    """
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    failure = RuntimeError("model down")
    llm.analyze = mocker.AsyncMock(side_effect=failure)
    llm.challenge = mocker.AsyncMock(side_effect=failure)
    llm.reply = mocker.AsyncMock(side_effect=failure)
    llm.stream_reply = mocker.Mock(side_effect=failure)
    return llm


@pytest.mark.parametrize("kind", ["suggested", "offered", "confirmation", "defer"])
def test_a_click_the_server_applies_is_recorded_even_when_the_model_is_down(
    mocker: MockerFixture,
    kind: str,
) -> None:
    previous, click = _server_click(kind)
    graph = build_turn_graph(llm=_failing_llm(mocker), renderer=MarkdownRenderer(PromptLoader()))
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


def test_a_click_the_server_applies_rewrites_the_summary_the_model_wrote_before_it(
    mocker: MockerFixture,
) -> None:
    previous, click = _server_click("offered")
    previous.extracted_fields = ProblemFields(problem_statement="Quotes take three days to approve")
    previous.summary = "Problem framing lacks its users."
    graph = build_turn_graph(llm=_failing_llm(mocker), renderer=MarkdownRenderer(PromptLoader()))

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
    graph = build_turn_graph(llm=_failing_llm(mocker), renderer=MarkdownRenderer(PromptLoader()))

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
    graph = build_turn_graph(llm=_failing_llm(mocker), renderer=MarkdownRenderer(PromptLoader()))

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
    graph = build_turn_graph(llm=llm, renderer=MarkdownRenderer(PromptLoader()))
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
    state.update(proposal_turn_input(typed, previous, []))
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


def test_a_click_on_the_gate_question_for_what_a_list_lacks_answers_that_gap(mocker: MockerFixture) -> None:
    gap = OpenQuestionItem(
        id=gate_id("field:users_actors"),
        question="Users and stakeholders are incomplete: who validates the quotes?",
        field="users_actors",
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[gap],
        extracted_fields=ProblemFields(users_actors=["Sales"]),
        partial_fields={"users_actors": PartialCoverage(detail="Who validates the quotes is unknown.")},
        question_help=[suggested_help(gap, "Finance validates the quotes")],
    )
    state = _click_turn(previous, [click_on(gap, "Finance validates the quotes")])

    async def run() -> AssistantAnalysis:
        return AssistantAnalysis.model_validate(
            (await make_extract_node(_failing_llm(mocker))(state))["analysis"],
        )

    analysis = asyncio.run(run())
    assert analysis.extracted_fields.model_dump(exclude_none=True)["users_actors"] == [
        "Sales",
        "Finance validates the quotes",
    ]
    assert "users_actors" not in {item.field for item in analysis.partial_fields}
    state["analysis"] = analysis.model_dump(mode="json")
    questions = AssistantAnalysis.model_validate(apply_stage_rules(state)["analysis"]).open_questions
    # The gate does not ask the same question again.
    assert "users_actors" not in {item.field for item in questions}


def test_an_item_already_in_the_list_leaves_its_gap_open(mocker: MockerFixture) -> None:
    gap = OpenQuestionItem(
        id=gate_id("field:users_actors"),
        question="Users and stakeholders are incomplete: who validates the quotes?",
        field="users_actors",
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[gap],
        extracted_fields=ProblemFields(users_actors=["Sales"]),
        partial_fields={"users_actors": PartialCoverage(detail="Who validates the quotes is unknown.")},
        question_help=[suggested_help(gap, "Sales")],
    )
    state = _click_turn(previous, [click_on(gap, "Sales")])

    async def run() -> AssistantAnalysis:
        return AssistantAnalysis.model_validate(
            (await make_extract_node(_failing_llm(mocker))(state))["analysis"],
        )

    analysis = asyncio.run(run())
    # The list is as it was: the click said nothing the stage lacked.
    reasons = {item.field: item.reason for item in analysis.partial_fields}
    assert reasons["users_actors"] == "Who validates the quotes is unknown."
    state["analysis"] = analysis.model_dump(mode="json")
    validation = StageValidationResult.model_validate(apply_stage_rules(state)["validation"])
    assert not validation.stage_is_clear_enough


def test_a_click_on_another_question_of_an_incomplete_list_leaves_its_gap_open(mocker: MockerFixture) -> None:
    previous, click = _server_click("offered")
    previous.extracted_fields = ProblemFields(users_actors=["Ops"])
    previous.partial_fields = {"users_actors": PartialCoverage(detail="Who validates the quotes is unknown.")}
    state = _click_turn(previous, [click])

    async def run() -> AssistantAnalysis:
        return AssistantAnalysis.model_validate(
            (await make_extract_node(_failing_llm(mocker))(state))["analysis"],
        )

    reasons = {item.field: item.reason for item in asyncio.run(run()).partial_fields}
    assert reasons["users_actors"] == "Who validates the quotes is unknown."


def _risk(item_id: str, category: str) -> RiskField:
    """Build a stored risk.

    Args:
        item_id (str): Stable id of the risk.
        category (str): Its category.

    Returns:
        RiskField: The risk.
    """
    return RiskField(
        id=item_id,
        category=category,
        description=f"{category} may slip",
        impact="High",
        probability="Medium",
        mitigation="Weekly review",
        action="Name an owner",
    )


def _run_turn(
    mocker: MockerFixture,
    previous: StageState,
    clicks: list[ChosenAnswer],
    analysis: AssistantAnalysis,
    typed: str,
) -> TurnGraphState:
    """Run a turn's extraction and stage rules, the model answering with a given analysis.

    Args:
        mocker (MockerFixture): Mock factory.
        previous (StageState): Stored stage.
        clicks (list[ChosenAnswer]): Options chosen.
        analysis (AssistantAnalysis): What the model reads.
        typed (str): Text typed beside the clicks.

    Returns:
        TurnGraphState: State after the stage rules.
    """
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    llm.analyze = mocker.AsyncMock(return_value=analysis)
    state = _click_turn(previous, clicks)
    state.update({"user_message": typed, "user_text": typed, "typed_text": typed})
    state.update(proposal_turn_input(typed, previous, clicks))

    async def run() -> None:
        state["analysis"] = AssistantAnalysis.model_validate(
            (await make_extract_node(llm)(state))["analysis"],
        ).model_dump(mode="json")
        _apply_rules(state)

    asyncio.run(run())
    return state


def _supplier_risk(description: str) -> RiskField:
    """Build the supplier risk the stage lacks.

    Args:
        description (str): What the risk says.

    Returns:
        RiskField: The risk, with a fresh id.
    """
    return _risk("r-new", "Supplier").model_copy(update={"description": description})


@pytest.mark.parametrize(
    ("case", "closed"),
    [
        # The stored risks given back, one with a final period: nothing new.
        ("repeated", False),
        # A risk made of a click on another question: the typed text answered nothing.
        ("clicked elsewhere", False),
        # Clicks alone, the click on another question reworded into a risk: nothing was typed.
        ("reworded click", False),
        # The same, the confirmation of the proposals typed instead of clicked: nothing more said.
        ("typed confirmation", False),
        # A stored risk chosen on the gate question, its mitigation reworded: nothing new.
        ("stored risk chosen", False),
        # A risk holding the text chosen on the gate question, the old reason repeated.
        ("gate click", True),
        # A supplier risk read in the typed text.
        ("typed", True),
        # A patch giving back one stored risk alone, unchanged: the merge keeps the others.
        ("partial patch", False),
        # A click on another question read into a stored risk's mitigation, its id kept: the typed
        # text removed nothing.
        ("clicked mitigation", False),
        # A click repeating a stored risk's mitigation beside a typed owner: the typed change counts.
        ("typed beside a repeated click", True),
    ],
)
def test_a_structured_list_beside_clicks_keeps_its_gap_and_the_stage_unless_answered(
    mocker: MockerFixture,
    case: str,
    closed: bool,  # noqa: FBT001 - parametrized expectation
) -> None:
    stored = [_risk("r-1", "Technical"), _risk("r-2", "Business"), _risk("r-3", "Delivery")]
    reason = "No supplier risk is recorded yet."
    pilot = OpenQuestionItem(id="q-pilot", question="When does the pilot start?", options=["June", "July"])
    other = OpenQuestionItem(
        id="q-other",
        question="What else may delay the pilot?",
        field="risks_by_category",
        options=["A network outage may delay the pilot"],
    )
    gate = OpenQuestionItem(
        id=gate_id("field:risks_by_category"),
        question="Risks are incomplete: which supplier risk?",
        field="risks_by_category",
        options=["A supplier may deliver late"],
    )
    previous = StageState(
        stage=Stage.STAGE_5_RISK_STORMING,
        # Only the questions the case clicks: an open question blocks the stage on its own.
        open_questions=[
            pilot,
            *(
                [other]
                if case in {"clicked elsewhere", "reworded click", "typed confirmation", "clicked mitigation"}
                else []
            ),
            *([gate] if case in {"gate click", "stored risk chosen"} else []),
        ],
        extracted_fields=RiskFields(risks_by_category=stored),
        partial_fields={"risks_by_category": PartialCoverage(detail=reason)},
    )
    # The analysis gives the stored risks back with fresh ids.
    risks = [item.model_copy(update={"id": f"new-{item.id}"}) for item in stored]
    clicks = [click_on(pilot, "June")]
    partial: list[PartialField] = []
    typed = "The sales team takes part."
    if case == "repeated":
        risks[0] = risks[0].model_copy(update={"description": f"{risks[0].description}."})
    elif case == "clicked elsewhere":
        clicks.append(click_on(other, other.options[0]))
        risks.append(_supplier_risk(other.options[0]))
    elif case in {"reworded click", "typed confirmation"}:
        clicks.append(click_on(other, other.options[0]))
        typed = "" if case == "reworded click" else PROPOSAL_QUESTION.options[Language.EN][0]
        risks.append(
            _risk("r-net", "Network").model_copy(
                update={"description": "Network outage", "mitigation": "Keep a backup link"},
            ),
        )
    elif case == "stored risk chosen":
        chosen = gate.model_copy(update={"options": [stored[0].description]})
        previous.open_questions = [pilot, chosen]
        clicks.append(click_on(chosen, stored[0].description))
        risks[0] = risks[0].model_copy(update={"mitigation": "Review it every week"})
        partial = [PartialField(field="risks_by_category", detail=reason)]
    elif case == "gate click":
        clicks.append(click_on(gate, gate.options[0]))
        risks.append(_supplier_risk(gate.options[0]))
        partial = [PartialField(field="risks_by_category", detail=reason)]
    elif case == "partial patch":
        risks = [stored[0]]
    elif case == "typed beside a repeated click":
        repeat = other.model_copy(update={"options": [stored[0].mitigation]})
        previous.open_questions = [pilot, repeat]
        clicks.append(click_on(repeat, stored[0].mitigation))
        typed = "Alice owns the technical risk."
        risks = [stored[0].model_copy(update={"action": "Alice owns it"}), *stored[1:]]
    elif case == "clicked mitigation":
        clicks.append(click_on(other, other.options[0]))
        typed = "The pilot starts in June."
        risks = [stored[0].model_copy(update={"mitigation": other.options[0]}), *stored[1:]]
    else:
        typed = "A supplier may deliver late."
        risks.append(_supplier_risk("Our supplier may deliver the devices late"))
    analysis = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        extracted_fields=RiskFields(risks_by_category=risks),
        partial_fields=partial,
    )
    state = _run_turn(mocker, previous, clicks, analysis, typed)
    reasons = {item["field"] for item in state["analysis"]["partial_fields"]}
    assert ("risks_by_category" not in reasons) is closed
    assert StageValidationResult.model_validate(state["validation"]).stage_is_clear_enough is closed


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
    on_gate: bool,  # noqa: FBT001 - parametrized expectation
    closed: bool,  # noqa: FBT001 - parametrized expectation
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


def test_a_gap_a_click_answered_closes_though_the_analysis_repeats_its_reason(mocker: MockerFixture) -> None:
    previous, click = _support_gap("Finance")
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    llm.analyze = mocker.AsyncMock(
        return_value=AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Support team", "Finance"]),
            partial_fields=[
                PartialField(field="users_actors", detail="Who validates the quotes is unknown."),
                PartialField(field="constraints", detail="The budget is unknown."),
            ],
        ),
    )
    typed = "The pilot starts in June."
    state = _click_turn(previous, [click])
    state.update({"user_message": typed, "user_text": typed, "typed_text": typed})

    async def run() -> AssistantAnalysis:
        return AssistantAnalysis.model_validate((await make_extract_node(llm)(state))["analysis"])

    reasons = {item.field: item.reason for item in asyncio.run(run()).partial_fields}
    assert "users_actors" not in reasons
    # A new gap the analysis found stays.
    assert reasons["constraints"] == "The budget is unknown."
