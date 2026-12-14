"""Challenge contradictions and retain conflicts that still need an answer."""

from __future__ import annotations

from typing import TYPE_CHECKING

from brainstorm_agent.core.answers import (
    AnswerKind,
    ChosenAnswer,
)
from brainstorm_agent.core.enums import Stage
from brainstorm_agent.core.facts import statement_key
from brainstorm_agent.core.gate_questions import (
    conflict_statements,
    defers_contradictions,
    listed_statements,
    on_conflict_question,
    settles_conflict,
)
from brainstorm_agent.core.models import (
    AssistantAnalysis,
    BrainstormSessionState,
    StageState,
)
from brainstorm_agent.graph.nodes.turn import TurnNode, _said_nothing, _server_applied, _turn_clicks

if TYPE_CHECKING:
    from collections.abc import Collection

    from brainstorm_agent.graph.state import TurnGraphState
    from brainstorm_agent.services.llm_client import BrainstormLLM


def _conflict_choices(state: TurnGraphState) -> tuple[list[ChosenAnswer], list[ChosenAnswer]]:
    """Split the turn's answers into chosen values and every answer.

    Args:
        state (TurnGraphState): Current graph state.

    Returns:
        tuple[list[ChosenAnswer], list[ChosenAnswer]]: Values chosen, then every answer.
    """
    answers = [ChosenAnswer.model_validate(item) for item in state.get("answers", [])]
    return [item for item in answers if item.kind is AnswerKind.VALUE], answers


def _conflict_stands(state: TurnGraphState, answers: list[ChosenAnswer]) -> bool:
    """Tell whether the turn leaves a stored conflict standing, whatever the analysis says.

    Help asked on the conflict question, or a turn of clicks alone, explains nothing: the
    analysis omitting the conflict or resolving its question then is no settlement.

    Args:
        state (TurnGraphState): Current graph state.
        answers (list[ChosenAnswer]): Every answer of the turn.

    Returns:
        bool: True when no analysis of the turn may settle the conflict.
    """
    return any(item.kind is not AnswerKind.VALUE and on_conflict_question(item) for item in answers) or bool(
        _turn_clicks(state),
    )


def _deferred_conflicts(
    state: TurnGraphState,
    previous: StageState | None,
    resolved: Collection[str],
    listed: Collection[str],
) -> list[str]:
    """Give the conflicting statements put off with "I will explain" that still wait for it.

    A deferral puts off the statements stored when it is chosen, and only those: a conflict found
    later is the analysis's to keep or drop. They wait until an option names a statement or the
    analysis of a turn that may explain them resolves the conflict question (`_conflict_stands`)
    and no longer lists them.

    Args:
        state (TurnGraphState): Current graph state.
        previous (StageState | None): Stored stage, if analysed before.
        resolved (Collection[str]): Questions the turn resolves.
        listed (Collection[str]): Conflicts the analysis of the turn still lists.

    Returns:
        list[str]: Statements put off, among those stored, or as the analysis lists them again.
    """
    if previous is None:
        return []
    chosen, answers = _conflict_choices(state)
    if any(settles_conflict(item) for item in chosen):
        return []
    if any(defers_contradictions(item) for item in chosen):
        return list(previous.contradictions)
    # The question as it was first asked: a simpler wording given on request no longer tells an
    # older version's conflict question.
    wordings = {item.question_id: item.asked for item in previous.question_help}
    asked = {
        q.id
        for q in previous.open_questions
        if on_conflict_question(
            ChosenAnswer(
                question_id=q.id,
                question=q.question,
                asked=wordings.get(q.id, q.question),
                option="",
                kind=AnswerKind.VALUE,
            ),
        )
    }
    put_off = [item for item in previous.contradictions if item in _put_off(previous, asked)]
    if asked & set(resolved) and not _conflict_stands(state, answers):
        # Resolving the question explains only what the analysis no longer lists; what it still
        # lists, maybe worded a little differently (`statement_key`), stays put off as it is listed.
        keys = {statement_key(item) for item in put_off}
        return [item for item in listed if statement_key(item) in keys]
    return put_off


def _put_off(previous: StageState, asked: Collection[str]) -> list[str]:
    """Give the statements a stored stage put off with "I will explain".

    A stage stored before it kept them tells by its clarifications: when the last answer to a
    conflict question put the choice off and a conflict question is still open, the statements
    that question listed wait; a conflict found after it is the analysis's to keep or drop. When
    the question no longer tells what it listed, every stored statement waits.

    Args:
        previous (StageState): Stored stage.
        asked (Collection[str]): Conflict questions still open on it.

    Returns:
        list[str]: Statements put off.
    """
    if previous.deferred_contradictions is not None:
        return previous.deferred_contradictions
    # The question as it was first asked: a simpler wording given on request no longer tells an
    # older version's conflict question, nor what it listed.
    wordings = {item.question_id: item.asked for item in previous.question_help}
    answers = [
        ChosenAnswer(
            question_id=item.question_id,
            question=item.question,
            asked=wordings.get(item.question_id, item.question),
            option=item.answer,
            kind=AnswerKind.VALUE,
        )
        for item in previous.clarifications
    ]
    on_conflict = [item for item in answers if on_conflict_question(item)]
    if not asked or not on_conflict or not defers_contradictions(on_conflict[-1]):
        return []
    listed = conflict_statements(on_conflict[-1].asked)
    statements = None if listed is None else listed_statements(listed, previous.contradictions)
    # A question that no longer tells what it listed puts off every stored statement: what was
    # put off may be among them, and only an answer settles it.
    return [item for item in previous.contradictions if statements is None or item in statements]


def _distinct_statements(statements: list[str]) -> list[str]:
    """Keep each conflicting statement once, as first listed, however a later step words it.

    Args:
        statements (list[str]): Statements, the stored or extracted ones first.

    Returns:
        list[str]: One statement per `statement_key`, in order.
    """
    first: dict[str, str] = {}
    for item in statements:
        first.setdefault(statement_key(item), item)
    return list(first.values())


def _kept_conflicts(
    state: TurnGraphState,
    previous: StageState | None,
    resolved: Collection[str],
    listed: Collection[str] = (),
) -> list[str]:
    """Give the stored conflicting statements that stay, whatever the analysis says.

    Only an option of the conflict question naming a statement settles the conflict
    (`settles_conflict`). "I will explain" leaves it standing, also beside typed text, and so does
    a turn of clicks alone on other questions, even when the analysis reads the turn and omits it.
    What was put off also outlives later typed turns (`_deferred_conflicts`).

    Args:
        state (TurnGraphState): Current graph state.
        previous (StageState | None): Stored stage, if analysed before.
        resolved (Collection[str]): Questions the turn resolves.
        listed (Collection[str]): Conflicts the analysis of the turn lists; what was put off among
            them stays, as listed, whatever a later step of the turn says.

    Returns:
        list[str]: Stored statements that must stay.
    """
    if previous is None or not previous.contradictions:
        return []
    chosen, answers = _conflict_choices(state)
    if any(settles_conflict(item) for item in chosen):
        return []
    # Putting the choice off, or asking for help on the conflict question, says the conflict
    # holds, whatever is typed beside it: the analysis omitting it then is no settlement.
    if any(defers_contradictions(item) for item in chosen) or _conflict_stands(state, answers):
        return list(previous.contradictions)
    return _deferred_conflicts(state, previous, resolved, listed)


def make_challenge_node(llm: BrainstormLLM) -> TurnNode:
    """Create the contradiction challenge node closure.

    Args:
        llm (BrainstormLLM): Structured LLM adapter.

    Returns:
        TurnNode: Graph node that challenges ambiguity and contradictions.
    """

    async def challenge_contradictions(state: TurnGraphState) -> dict[str, object]:
        if _said_nothing(state) or _server_applied(state):
            # Nothing new to challenge: the stage is as the last analysed turn left it, or holds
            # only what the user chose.
            return {}
        stage = Stage(state["current_stage"])
        previous = BrainstormSessionState.model_validate(state["session_state"]).stage_states.get(stage.value)
        analysis = AssistantAnalysis.model_validate(state["analysis"])
        challenged = await llm.challenge(stage=stage, analysis=analysis)
        # Clicks that do not name a statement leave the conflict standing, whatever the model says,
        # and so does the extraction still listing what was put off.
        kept = _kept_conflicts(state, previous, analysis.resolved_question_ids, analysis.contradictions)
        challenged.contradictions = _distinct_statements([
            *(item for item in analysis.contradictions if item in kept),
            *challenged.contradictions,
        ])
        return {
            "analysis": challenged.model_dump(mode="json"),
            # What the challenge still lists was not explained either.
            "deferred_contradictions": _deferred_conflicts(
                state,
                previous,
                analysis.resolved_question_ids,
                challenged.contradictions,
            ),
        }

    return challenge_contradictions
