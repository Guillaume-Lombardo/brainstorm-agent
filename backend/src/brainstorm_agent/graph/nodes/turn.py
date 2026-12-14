"""Read the turn and decide whether its choices can be applied by the server."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from brainstorm_agent.core.answers import (
    AnswerKind,
    ChosenAnswer,
    ConflictAction,
    ProposalAction,
    answer_field,
    asks_only_help,
    competing_texts,
    is_suggested,
    offered_field,
)
from brainstorm_agent.core.enums import Stage
from brainstorm_agent.core.language import session_language
from brainstorm_agent.core.models import StageState
from brainstorm_agent.core.partial_coverage import proposed_fields
from brainstorm_agent.core.questions import RISK_ACKNOWLEDGEMENT
from brainstorm_agent.core.risk_provenance import coverage_clicks

if TYPE_CHECKING:
    from brainstorm_agent.core.enums import Language
    from brainstorm_agent.graph.state import TurnGraphState


def turn_language(state: TurnGraphState) -> Language:
    """Detect the turn language from what the user typed, never from the server context.

    A chosen option is not the user's writing: a turn of clicks keeps the session language.

    Args:
        state (TurnGraphState): Current graph state.

    Returns:
        Language: Session language.
    """
    return session_language(
        state.get("typed_text", state.get("user_text", state["user_message"])),
        state["session_state"].get("transcript", []),
    )


type TurnNode = Callable[[TurnGraphState], Awaitable[dict[str, object]]]


def _typed(state: TurnGraphState) -> str:
    """Read what the user typed this turn.

    Args:
        state (TurnGraphState): Current graph state.

    Returns:
        str: Stripped typed text.
    """
    return state.get("typed_text", state.get("user_text", state["user_message"])).strip()


def _only_help(state: TurnGraphState) -> bool:
    """Tell whether the turn only asks for help on questions, with nothing typed.

    Args:
        state (TurnGraphState): Current graph state.

    Returns:
        bool: True when the turn brings no information about the project.
    """
    answers = [ChosenAnswer.model_validate(item) for item in state.get("answers", [])]
    return asks_only_help(_typed(state), answers)


def _says_nothing(state: TurnGraphState) -> bool:
    """Tell whether the turn says nothing of the project: help only, or no click and no answer.

    Such a turn, as the proposal question copied alone, keeps the stage as its last analysed turn
    left it, verdict and transition included.

    Args:
        state (TurnGraphState): Current graph state.

    Returns:
        bool: True when the turn changes nothing on the stage.
    """
    if _only_help(state):
        return True
    typed = _typed(state)
    if not typed:
        # Nothing typed: clicks say what they choose.
        return False
    if not state["session_state"].get("stage_states", {}).get(state["current_stage"]):
        # A stage never analysed has no question to answer: the proposal question copied or its
        # confirmation typed alone says nothing there either.
        return bool(state.get("quiet_text")) and not state.get("answers") and not state.get("comment_text")
    return _turn_clicks(state) == []


def _clicked_fields(answers: list[ChosenAnswer], previous: StageState) -> set[str]:
    """Tell the fields the clicked options answer, as the suggested answers fill them.

    Args:
        answers (list[ChosenAnswer]): Options chosen.
        previous (StageState): Stored stage, its questions and the help given on them.

    Returns:
        set[str]: Field of each clicked option: its own, its help's, else its question's.
    """
    stored = {q.id: q.field for q in previous.open_questions}
    return {
        name
        for item in answers
        if (name := answer_field(item, previous.question_help) or stored.get(item.question_id))
    }


def _answered_by_click(values: dict[str, ChosenAnswer], previous: StageState | None) -> list[str]:
    """Tell the questions a chosen answer closes whatever the analysis says.

    A click answers its own question, except a suggestion competing with another for one text
    field (`competing_texts`): the analysis says which questions the values it kept answer.

    Args:
        values (dict[str, ChosenAnswer]): Options chosen as answers, by question id.
        previous (StageState | None): Stored stage, with the help given on its questions.

    Returns:
        list[str]: Ids of the questions the clicks close.
    """
    if previous is None:
        return list(values)
    helps = previous.question_help
    competing = competing_texts(previous.extracted_fields, list(values.values()), helps)
    return [
        question_id
        for question_id, item in values.items()
        if not (is_suggested(item, helps) and answer_field(item, helps) in competing)
    ]


def _applies_alone(clicked: list[ChosenAnswer], previous: StageState) -> bool:
    """Tell whether the server applies every chosen option itself, with nothing to interpret.

    The confirmation of every proposal, or its "I will say which", putting a conflict off, and a
    suggested answer that is a value of a text or text-list field are applied as they are. A
    conflict choice, the action of a rule question, an answer on no field or on a structured
    field, an option the analysis did not mark as an item of its list field (`offered_field`),
    and two different values for one text field need the analysis, which reads them as typed text.

    Args:
        clicked (list[ChosenAnswer]): Options of a turn of clicks alone.
        previous (StageState): Stored stage, with the help given on its questions.

    Returns:
        bool: True when no option needs the analysis.
    """
    contract = type(previous.extracted_fields).model_fields
    for item in clicked:
        if (
            previous.stage is Stage.STAGE_0_PITCH
            and item.proposal_action is ProposalAction.CONFIRM
            and "pitch_summary" in proposed_fields(previous.partial_fields)
        ):
            return False
        if (
            item.kind is AnswerKind.UNKNOWN
            or coverage_clicks(previous, {item.question_id: item})
            or any(
                q.id == item.question_id
                and (
                    q.risk_choice
                    or (
                        q.unknown
                        and q.field == "risks_by_category"
                        and item.option in RISK_ACKNOWLEDGEMENT.values()
                    )
                )
                for q in previous.open_questions
            )
            or item.proposal_action is not None
            or item.conflict_action is ConflictAction.DEFER
        ):
            continue
        if is_suggested(item, previous.question_help):
            name, kinds = answer_field(item, previous.question_help), {str | None, list[str] | None}
        else:
            name, kinds = offered_field(item, previous.open_questions), {list[str] | None}
        # A proposed pitch needs the analysis of what is clear, ambiguous and still missing.
        if (previous.stage is Stage.STAGE_0_PITCH and name == "pitch_summary") or (
            name not in contract or contract[name].annotation not in kinds
        ):
            return False
    return not competing_texts(previous.extracted_fields, clicked, previous.question_help)


def _server_clicks(state: TurnGraphState, previous: StageState | None) -> list[ChosenAnswer] | None:
    """Read the options of a turn the server applies itself, with no analysis.

    Args:
        state (TurnGraphState): Current graph state.
        previous (StageState | None): Stored stage, if analysed before.

    Returns:
        list[ChosenAnswer] | None: The options, none for a turn that says nothing, or None when
            the analysis reads the turn.
    """
    if previous is None:
        return None
    clicked = _turn_clicks(state)
    return clicked if clicked is not None and _applies_alone(clicked, previous) else None


def read_turn(state: TurnGraphState) -> dict[str, object]:
    """Read once what the turn says, for every node after it.

    Args:
        state (TurnGraphState): Current graph state.

    Returns:
        dict[str, object]: Whether the turn says nothing of the project, and whether the server
            applies it itself, with no model call (a turn that says nothing included).
    """
    return {"said_nothing": _says_nothing(state), "server_applied": _server_applied(state)}


def _said_nothing(state: TurnGraphState) -> bool:
    """Tell whether the turn says nothing of the project, as `read_turn` read it.

    Args:
        state (TurnGraphState): Current graph state.

    Returns:
        bool: True when the turn changes nothing on the stage.
    """
    return bool(state["said_nothing"]) if "said_nothing" in state else _says_nothing(state)


def _server_applied(state: TurnGraphState) -> bool:
    """Tell whether the server applies the turn itself, as `read_turn` read it.

    Args:
        state (TurnGraphState): Current graph state.

    Returns:
        bool: True for clicks the server applies, or a turn that says nothing on an analysed stage.
    """
    if "server_applied" in state:
        return bool(state["server_applied"])
    stored = state["session_state"].get("stage_states", {}).get(state["current_stage"])
    return stored is not None and _server_clicks(state, StageState.model_validate(stored)) is not None


def _turn_clicks(state: TurnGraphState) -> list[ChosenAnswer] | None:
    """Read the chosen values when the turn adds no other information.

    Args:
        state (TurnGraphState): Current graph state.

    Returns:
        list[ChosenAnswer] | None: Values chosen, empty for an ignored proposal reply, or None
            when the turn needs interpretation.
    """
    if state.get("comment_text") or (_typed(state) and not state.get("quiet_text")):
        return None
    values = [
        item
        for data in state.get("answers", [])
        if not (item := ChosenAnswer.model_validate(data)).kind.requests_help
    ]
    return values if values or state.get("quiet_text") else None


def _confirms_proposals(state: TurnGraphState, answers: list[ChosenAnswer]) -> bool:
    """Read proposal confirmation from structured turn choices.

    Args:
        state (TurnGraphState): Current graph state.
        answers (list[ChosenAnswer]): Choices with normal click semantics.

    Returns:
        bool: Whether the user confirmed the proposals.
    """
    if any(item.proposal_action is ProposalAction.REVISE for item in answers):
        return False
    if typed := state.get("typed_confirmation"):
        answers = [*answers, ChosenAnswer.model_validate(typed)]
    return any(item.proposal_action is ProposalAction.CONFIRM for item in answers)
