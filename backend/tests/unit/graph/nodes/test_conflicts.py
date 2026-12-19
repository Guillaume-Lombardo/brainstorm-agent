"""Behavior of the conflicts nodes."""

from __future__ import annotations

import asyncio

import pytest
from pytest_mock import MockerFixture  # ruff: ignore[typing-only-third-party-import]

from brainstorm_agent.core.answers import ChosenAnswer  # ruff: ignore[typing-only-first-party-import]
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.gate_questions import gate_id
from brainstorm_agent.core.gate_wording import PROPOSAL_QUESTION
from brainstorm_agent.core.models import (
    AssistantAnalysis,
    BrainstormSessionState,
    Clarification,
    StageState,
    StageValidationResult,
)
from brainstorm_agent.core.questions import SIMPLER_OPTION, OpenQuestionItem, QuestionHelp, clipped
from brainstorm_agent.graph.nodes import (
    apply_stage_rules,
    make_challenge_node,
    make_extract_node,
)
from brainstorm_agent.graph.state import TurnGraphState  # ruff: ignore[typing-only-first-party-import]
from brainstorm_agent.services.llm_client import OpenAICompatibleBrainstormLLM
from brainstorm_agent.services.turn_input import proposal_turn_input
from brainstorm_agent.services.turn_state import _still_put_off  # ruff: ignore[import-private-name] - stored by the service
from tests.unit.graph.nodes.support import _click_turn, _server_click
from tests.unit.graph.support import (
    click_on,
    confirm_all,
    conflict_stage,
    suggested_help,
)


def test_a_turn_that_only_asks_for_help_is_not_challenged(mocker: MockerFixture) -> None:
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    question = OpenQuestionItem(id="q-1", question="Who uses it?")
    node = make_challenge_node(llm)

    async def run() -> dict[str, object]:
        return await node({
            "session_id": "s",
            "current_stage": Stage.STAGE_0_PITCH.value,
            "user_message": "",
            "typed_text": "",
            "answers": [click_on(question, SIMPLER_OPTION[Language.EN]).model_dump(mode="json")],
            "session_state": {},
            "analysis": AssistantAnalysis(summary="", assistant_message="").model_dump(mode="json"),
        })

    update = asyncio.run(run())
    assert update == {}
    llm.challenge.assert_not_called()


def test_the_proposal_question_copied_alone_is_not_challenged(mocker: MockerFixture) -> None:
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    _, previous = confirm_all()
    node = make_challenge_node(llm)
    wording = PROPOSAL_QUESTION.question[Language.EN]

    async def run() -> dict[str, object]:
        return await node({
            "session_id": "s",
            "current_stage": previous.stage.value,
            "user_message": wording,
            "typed_text": wording,
            **proposal_turn_input(wording, previous, []),
            "session_state": BrainstormSessionState(
                session_id="s",
                current_stage=previous.stage,
                stage_states={previous.stage.value: previous},
            ).model_dump(mode="json"),
            "analysis": AssistantAnalysis(stage=previous.stage, summary="", assistant_message="").model_dump(
                mode="json",
            ),
        })

    assert asyncio.run(run()) == {}
    llm.challenge.assert_not_called()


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
    resolved: bool,  # ruff: ignore[boolean-annotated-positional-parameter] - parametrized case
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
    stored = previous.model_dump(mode="json")
    del stored["open_questions"][0]["conflict"]
    previous = StageState.model_validate(stored)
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
    del stored["open_questions"][0]["conflict"]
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
    del stored["open_questions"][0]["conflict"]
    del stored["deferred_contradictions"]
    previous = StageState.model_validate(stored)
    assert previous.deferred_contradictions == kept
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
    del raw["open_questions"][0]["conflict"]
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
    answer = click_on(conflict, option)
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
