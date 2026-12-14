"""Prepare requested help and carry it forward with its questions."""

from __future__ import annotations

from typing import TYPE_CHECKING

from brainstorm_agent.core.answer_text import NOTHING_SAID_REPLY, help_reply
from brainstorm_agent.core.answers import AnswerKind, ChosenAnswer, clean_suggestions, mark_unknown
from brainstorm_agent.core.enums import Language, OpenQuestionStatus, Stage
from brainstorm_agent.core.gate_questions import gate_check, gate_rule
from brainstorm_agent.core.models import AssistantAnalysis, BrainstormSessionState
from brainstorm_agent.core.question_help import apply_help, assign_help, helped_question
from brainstorm_agent.core.questions import (
    RISK_ACKNOWLEDGEMENT,
    SIMPLER_OPTION,
    OpenQuestionItem,
    QuestionHelp,
)
from brainstorm_agent.graph.nodes.turn import (
    TurnNode,
    _only_help,
    _said_nothing,
    _server_applied,
    turn_language,
)

if TYPE_CHECKING:
    from brainstorm_agent.graph.state import TurnGraphState
    from brainstorm_agent.services.llm_client import BrainstormLLM
    from brainstorm_agent.services.llm_help import HelpItem


def _helped(state: TurnGraphState) -> list[str]:
    """Ids of the open questions that carry help the user asked for, most recent help first.

    Args:
        state (TurnGraphState): Current graph state, after the help node.

    Returns:
        list[str]: Question ids to show first, in that order.
    """
    return [item["question_id"] for item in state.get("question_help", []) if item.get("question_id")]


def _help_target(request: ChosenAnswer, questions: list[OpenQuestionItem]) -> OpenQuestionItem | None:
    """Find the open question a help request is about, as for any help kept (`helped_question`).

    Args:
        request (ChosenAnswer): Help request.
        questions (list[OpenQuestionItem]): Open questions after the stage rules.

    Returns:
        OpenQuestionItem | None: Question to help, if it is still open.
    """
    asked = QuestionHelp(
        asked=request.asked,
        question=request.question,
        options=[],
        field=request.field,
        question_id=request.question_id,
    )
    if (found := helped_question(asked, questions)) is not None:
        return found
    # The rule clicked may have been checked again on other data in this turn: its help is then
    # prepared for the question as it is now.
    rule = gate_rule(request.question_id)
    same = [
        q
        for q in questions
        if rule is not None and q.status is OpenQuestionStatus.OPEN and gate_rule(q.id) == rule
    ]
    return same[0] if len(same) == 1 else None


def _rebased(request: ChosenAnswer, question: OpenQuestionItem) -> ChosenAnswer:
    """Point a help request at the rule question raised again on other data in its turn.

    Such a question, such as other conflicting statements, is not the one clicked: the help is
    prepared for its new wording, and kept under it.

    Args:
        request (ChosenAnswer): Help request.
        question (OpenQuestionItem): Open question it is about.

    Returns:
        ChosenAnswer: The request, with the wording of the rule question when it was checked again.
    """
    rule = gate_rule(request.question_id)
    if (
        rule is None
        or gate_rule(question.id) != rule
        or gate_check(request.question_id) == gate_check(question.id)
    ):
        return request
    return request.model_copy(update={"question": question.question, "asked": question.question})


def _earlier_stages(state: TurnGraphState, stage: Stage) -> dict[str, dict[str, object]]:
    """Give the summary and fields of the earlier stages that still hold, to ground help.

    Args:
        state (TurnGraphState): Graph state.
        stage (Stage): Current stage.

    Returns:
        dict[str, dict[str, object]]: Summary and fields by stage key.
    """
    session_state = BrainstormSessionState.model_validate(state["session_state"])
    return {
        key: {
            "summary": item.summary,
            "fields": item.extracted_fields.model_dump(mode="json", exclude_none=True),
        }
        for key, item in session_state.earlier_stage_states(stage).items()
    }


def _kept_help(
    state: TurnGraphState,
    analysis: AssistantAnalysis,
    answers: list[ChosenAnswer],
) -> list[QuestionHelp]:
    """Read the help kept for the stage, without the help of the questions answered this turn.

    The help of an answered question leaves with it: it must not move to another question about
    the same field.

    Args:
        state (TurnGraphState): Current graph state.
        analysis (AssistantAnalysis): Analysis after the stage rules.
        answers (list[ChosenAnswer]): Answers of the turn.

    Returns:
        list[QuestionHelp]: Help kept, most recent first.
    """
    previous = state["session_state"].get("stage_states", {}).get(state["current_stage"], {})
    # A clicked question still open, as one of two competing suggestions, keeps its help.
    still_open = {q.id for q in analysis.open_questions if q.status is OpenQuestionStatus.OPEN}
    resolved = {
        *(
            item.question_id
            for item in answers
            if item.kind is AnswerKind.VALUE and item.question_id not in still_open
        ),
        *analysis.resolved_question_ids,
        *(q.id for q in analysis.open_questions if q.status is not OpenQuestionStatus.OPEN),
    }
    return [
        item
        for item in (QuestionHelp.model_validate(raw) for raw in previous.get("question_help", []))
        if item.question_id not in resolved
    ]


def _new_help(
    request: ChosenAnswer,
    item: HelpItem,
    question: OpenQuestionItem,
    known: QuestionHelp | None,
    language: Language,
) -> QuestionHelp | None:
    """Turn what the model prepared for one request into the help kept for its question.

    Args:
        request (ChosenAnswer): Help request.
        item (HelpItem): What the model prepared for it.
        question (OpenQuestionItem): Open question it is about.
        known (QuestionHelp | None): Help the question already carried.
        language (Language): Session language.

    Returns:
        QuestionHelp | None: New help, or None when the model gave nothing usable.
    """
    if request.kind is AnswerKind.SUGGEST:
        options = clean_suggestions(item.options)
        if not options:
            return None
        # Candidates are the user's to choose: none is recommended.
        return QuestionHelp(
            asked=request.asked,
            question=known.question if known else question.question,
            options=[*options, SIMPLER_OPTION[language]],
            suggested=options,
            field=question.field,
            question_id=question.id,
        )
    if not (wording := " ".join(item.question.split())):
        return None
    return QuestionHelp(
        asked=request.asked,
        question=wording,
        options=known.options if known else question.options,
        recommended_option=known.recommended_option if known else question.recommended_option,
        suggested=known.suggested if known else [],
        field=question.field,
        question_id=question.id,
    )


async def _prepared_help(
    llm: BrainstormLLM,
    state: TurnGraphState,
    analysis: AssistantAnalysis,
    requests: list[ChosenAnswer],
) -> dict[str, HelpItem] | None:
    """Ask the model for the help requested, by question id.

    Args:
        llm (BrainstormLLM): Adapter preparing the help.
        state (TurnGraphState): Current graph state.
        analysis (AssistantAnalysis): Analysis grounding the help.
        requests (list[ChosenAnswer]): Help requests, rebased on the questions shown.

    Returns:
        dict[str, HelpItem] | None: Help by question id, or None when the model failed on a turn
            whose clicks the server applied. On any other turn the model's failure propagates:
            nothing else of the turn would be saved.
    """
    stage = Stage(state["current_stage"])
    try:
        items = await llm.help_questions(
            stage=stage,
            requests=requests,
            analysis=analysis,
            language=turn_language(state),
            previous_stages=_earlier_stages(state, stage),
        )
    except Exception:
        # Clicks the server applied are kept without the help: no model call stands in the way
        # of saving them. A turn of help alone fails, to be retried.
        if not _server_applied(state) or _said_nothing(state):
            raise
        return None
    return {item.question_id: item for item in items}


def _mark_unknown(state: TurnGraphState, analysis: AssistantAnalysis, answers: list[ChosenAnswer]) -> None:
    """Keep unknown choices on the same open question across gate ID renewals.

    Args:
        state (TurnGraphState): Session before this turn.
        analysis (AssistantAnalysis): Current questions after validation, updated in place.
        answers (list[ChosenAnswer]): Choices on the previous questions.
    """
    previous = state["session_state"].get("stage_states", {}).get(state["current_stage"], {})
    unknown = {q["id"] for q in previous.get("open_questions", []) if q.get("unknown")}
    unknown.update(item.question_id for item in answers if item.kind is AnswerKind.UNKNOWN)
    unknown.difference_update(analysis.resolved_question_ids)
    mark_unknown(analysis.open_questions, unknown)


def _offer_risk_acknowledgement(questions: list[OpenQuestionItem], language: Language) -> None:
    """Let users explicitly close unbound unknowns without supplying a risk value.

    Args:
        questions (list[OpenQuestionItem]): Questions remaining after the rules and help.
        language (Language): Session language.
    """
    for q in questions:
        if q.unknown and q.field == "risks_by_category" and not gate_check(q.id) and not q.risk_choice:
            option = RISK_ACKNOWLEDGEMENT[language]
            if option not in q.options:
                q.options.append(option)


def make_help_node(llm: BrainstormLLM) -> TurnNode:
    """Create the node giving the open questions the help the user asked for.

    Args:
        llm (BrainstormLLM): Adapter preparing candidate answers and simpler wordings.

    Returns:
        TurnNode: Graph node applying the help kept for the stage to its open questions.
    """

    async def help_questions(state: TurnGraphState) -> dict[str, object]:
        analysis = AssistantAnalysis.model_validate(state["analysis"])
        language = turn_language(state)
        answers = [ChosenAnswer.model_validate(raw) for raw in state.get("answers", [])]
        _mark_unknown(state, analysis, answers)
        given = _kept_help(state, analysis, answers)
        carried = {question.id: item for item, question in assign_help(analysis.open_questions, given)}
        targets = {
            item.question_id: question
            for item in answers
            if item.kind.requests_help
            and (question := _help_target(item, analysis.open_questions)) is not None
        }
        requests = [
            _rebased(item, targets[item.question_id]) for item in answers if item.question_id in targets
        ]
        prepared = await _prepared_help(llm, state, analysis, requests) if requests else {}
        fresh: list[QuestionHelp] = []
        given_now: list[dict[str, str]] = []
        for request in requests:
            question = targets[request.question_id]
            known = carried.get(question.id)
            item = (prepared or {}).get(request.question_id)
            if item is not None and (new := _new_help(request, item, question, known, language)) is not None:
                fresh.append(new)
                given_now.append({"question_id": question.id, "kind": request.kind.value})
            # The question may carry an earlier rewrite: give it the original wording again, so
            # the help found next matches it whatever it became.
            question.question = request.asked
        # The help given now replaces the questions' earlier help and is shown first, in the
        # order the questions were asked.
        given = [
            *fresh,
            *(g for g in given if all(g is not carried.get(new.question_id or "") for new in fresh)),
        ]
        kept = apply_help(analysis.open_questions, given)
        _offer_risk_acknowledgement(analysis.open_questions, language)
        return {
            "analysis": analysis.model_dump(mode="json"),
            "question_help": [item.model_dump(mode="json") for item in kept],
            "help_given": given_now,
            "help_failed": prepared is None,
        }

    return help_questions


def _given_help(state: TurnGraphState, analysis: AssistantAnalysis) -> list[tuple[AnswerKind, str]]:
    """List the help given this turn, with the question as worded now.

    Args:
        state (TurnGraphState): Current graph state, after the help node.
        analysis (AssistantAnalysis): Analysis carrying the questions with their help.

    Returns:
        list[tuple[AnswerKind, str]]: Kind of each help given and its question, in the order asked.
    """
    questions = {question.id: question.question for question in analysis.open_questions}
    return [
        (AnswerKind(item["kind"]), questions[item["question_id"]])
        for item in state.get("help_given", [])
        if item["question_id"] in questions
    ]


def _help_reply(state: TurnGraphState, analysis: AssistantAnalysis) -> str | None:
    """Write the reply of a turn that only asked for help, given or not, or that says nothing.

    Args:
        state (TurnGraphState): Current graph state, after the help node.
        analysis (AssistantAnalysis): Analysis carrying the questions with their help.

    Returns:
        str | None: The reply, or None when the turn holds more than help.
    """
    if not _only_help(state):
        if not _said_nothing(state) or not state["session_state"].get("stage_states", {}).get(
            state["current_stage"],
        ):
            return None
        if not any(item.get("kind") != AnswerKind.VALUE for item in state.get("answers", [])):
            # The proposal question copied alone: nothing to answer, so no model writes it.
            return NOTHING_SAID_REPLY[turn_language(state)]
        # Copied beside a help request: the help is the reply.
    return help_reply(turn_language(state), _given_help(state, analysis))
