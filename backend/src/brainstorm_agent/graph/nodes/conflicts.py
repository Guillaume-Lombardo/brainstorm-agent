"""Challenge contradictions and retain conflicts that still need an answer."""

from __future__ import annotations

from typing import TYPE_CHECKING

from brainstorm_agent.core.answers import ChosenAnswer, ConflictAction
from brainstorm_agent.core.enums import Stage
from brainstorm_agent.core.facts import statement_key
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
    *,
    deferred_only: bool = False,
) -> list[str]:
    """Keep conflicts a turn cannot settle, or just those still awaiting an explanation.

    A deferral covers the statements on the matched question. A later turn can explain them
    by resolving the question and omitting them from both extraction and challenge.

    Args:
        state (TurnGraphState): Current graph state.
        previous (StageState | None): Stored stage, if analysed before.
        resolved (Collection[str]): Questions the turn resolves.
        listed (Collection[str]): Statements still listed by extraction or challenge.
        deferred_only (bool): Return only the deferrals to persist for the next turn.

    Returns:
        list[str]: Statements to retain.
    """
    if previous is None or not previous.contradictions:
        return []
    conflicts = {q.id: q.conflict for q in previous.open_questions if q.conflict is not None}
    answers = (ChosenAnswer.model_validate(data) for data in state.get("answers", []))
    choice = next((item for item in answers if item.question_id in conflicts), None)
    if choice and choice.conflict_action is ConflictAction.SETTLE:
        return []
    if choice and choice.conflict_action is ConflictAction.DEFER:
        return list(conflicts[choice.question_id].statements)
    deferred = previous.deferred_contradictions or []
    put_off = [item for item in previous.contradictions if item in deferred]
    # Asking for help on the conflict or clicking alone gives no explanation.
    if (choice and choice.conflict_action is ConflictAction.HELP) or _turn_clicks(state):
        return put_off if deferred_only else list(previous.contradictions)
    if conflicts.keys() & resolved:
        keys = {statement_key(item) for item in put_off}
        return [item for item in listed if statement_key(item) in keys]
    return put_off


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
            "deferred_contradictions": _kept_conflicts(
                state,
                previous,
                analysis.resolved_question_ids,
                challenged.contradictions,
                deferred_only=True,
            ),
        }

    return challenge_contradictions
