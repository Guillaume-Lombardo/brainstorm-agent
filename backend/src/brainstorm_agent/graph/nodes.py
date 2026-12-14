"""LangGraph node implementations."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Collection
from typing import TYPE_CHECKING, get_args, get_origin
from uuid import uuid4

from pydantic import BaseModel

from brainstorm_agent.core.answers import (
    HELP_FAILED_REPLY,
    NOTHING_SAID_REPLY,
    AnswerKind,
    ChosenAnswer,
    answer_field,
    apply_help,
    asks_only_help,
    assign_help,
    clean_suggestions,
    click_reply,
    competing_texts,
    field_answer,
    help_reply,
    helped_question,
    is_suggested,
    offered_field,
    suggested_fields,
)
from brainstorm_agent.core.elicitation import filter_defaults, selected_questions
from brainstorm_agent.core.enums import Language, OpenQuestionStatus, Stage
from brainstorm_agent.core.facts import (
    MERGED_COLLECTIONS,
    changed_fields,
    current_facts,
    drop_repeated_statements,
    keep_stored_fields,
    retouched_fields,
    stated_fields,
    statement_key,
    without_outdated,
)
from brainstorm_agent.core.gate_questions import (
    GATE_ID_PREFIX,
    PROPOSAL_QUESTION,
    PROPOSED_REASON,
    SIMPLER_OPTION,
    confirms_proposals,
    conflict_statements,
    defers_contradictions,
    gate_check,
    gate_id,
    gate_questions,
    gate_rule,
    is_proposal_copy,
    is_proposal_question,
    is_proposed,
    listed_statements,
    on_conflict_question,
    only_proposal_words,
    proposal_detail,
    proposal_wordings,
    proposed_fields,
    settles_conflict,
)
from brainstorm_agent.core.language import session_language
from brainstorm_agent.core.models import (
    AssistantAnalysis,
    AssistantTurnOutput,
    BrainstormSessionState,
    Clarification,
    CoverageStatus,
    FactItem,
    OpenQuestionItem,
    PartialField,
    QuestionHelp,
    StageState,
    StageValidationResult,
)
from brainstorm_agent.core.quality_rules import concrete
from brainstorm_agent.core.validation import validate_stage, with_open_questions
from brainstorm_agent.core.vocabulary import covered_summary
from brainstorm_agent.services.document_language import check_text
from brainstorm_agent.services.llm_client import StreamingReply
from brainstorm_agent.services.markdown import MISSING_FIELD, format_field_value

if TYPE_CHECKING:
    from pydantic.fields import FieldInfo

    from brainstorm_agent.core.stage_contracts import StageFields
    from brainstorm_agent.graph.state import TurnGraphState
    from brainstorm_agent.services.llm_client import BrainstormLLM, HelpItem
    from brainstorm_agent.services.markdown import MarkdownRenderer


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


def _as_proposal(analysis: AssistantAnalysis, language: Language) -> None:
    """Keep a stage opening to proposals: without user input nothing is settled.

    Args:
        analysis (AssistantAnalysis): Opening analysis, modified in place.
        language (Language): Session language.
    """
    analysis.facts = []
    analysis.decisions = []
    analysis.resolved_item_ids = []
    analysis.resolved_question_ids = []
    analysis.confirmed_fields = []
    for assumption in analysis.assumptions:
        assumption.to_confirm = True
    # A placeholder proposes nothing: there is no value to confirm.
    fields = {
        name: [item for item in value if concrete(item)] if isinstance(value, list) else value
        for name, value in analysis.extracted_fields.model_dump(exclude_none=True).items()
    }
    fields = {name: value for name, value in fields.items() if concrete(value)}
    analysis.extracted_fields = type(analysis.extracted_fields).model_validate(fields)
    analysis.partial_fields = [PartialField(field=name, reason=PROPOSED_REASON[language]) for name in fields]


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
        return only_proposal_words(typed) and not state.get("answers") and not state.get("comment_text")
    previous = BrainstormSessionState.model_validate(state["session_state"]).stage_states[
        state["current_stage"]
    ]
    return _turn_clicks(state, previous) == []


def _clicks_only(state: TurnGraphState) -> list[ChosenAnswer] | None:
    """Read the options a turn of clicks alone chose, with nothing typed.

    Args:
        state (TurnGraphState): Current graph state.

    Returns:
        list[ChosenAnswer] | None: The chosen options when the turn is clicks only, with nothing
            typed and no section comment for the analysis to read, else None.
    """
    answers = [ChosenAnswer.model_validate(item) for item in state.get("answers", [])]
    values = [item for item in answers if item.kind is AnswerKind.VALUE]
    # Typing only the confirmation of every proposal says nothing more than clicking it, and
    # copying only its question says nothing.
    typed = _typed(state)
    previous = BrainstormSessionState.model_validate(state["session_state"]).stage_states.get(
        state["current_stage"],
    )
    quiet = not typed or _only_confirms(typed) or _copies_question(typed, previous)
    return values if values and quiet and not state.get("comment_text") else None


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


def _helped(state: TurnGraphState) -> list[str]:
    """Ids of the open questions that carry help the user asked for, most recent help first.

    Args:
        state (TurnGraphState): Current graph state, after the help node.

    Returns:
        list[str]: Question ids to show first, in that order.
    """
    return [item["question_id"] for item in state.get("question_help", []) if item.get("question_id")]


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
        if is_proposal_question(item.question_id, item.asked) or defers_contradictions(item):
            continue
        if is_suggested(item, previous.question_help):
            name, kinds = answer_field(item, previous.question_help), {str | None, list[str] | None}
        else:
            name, kinds = offered_field(item, previous.open_questions), {list[str] | None}
        if name not in contract or contract[name].annotation not in kinds:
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
    clicked = _turn_clicks(state, previous)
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
    return (
        any(item.kind is not AnswerKind.VALUE and on_conflict_question(item) for item in answers)
        or _clicks_only(state) is not None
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


def _as_stored(previous: StageState) -> AssistantAnalysis:
    """Give a patch that changes nothing on a stored stage.

    Args:
        previous (StageState): Stored stage.

    Returns:
        AssistantAnalysis: Patch carrying over the summary and the notes a merge would replace.
    """
    return AssistantAnalysis(
        stage=previous.stage,
        summary=previous.summary,
        assistant_message="",
        contradictions=list(previous.contradictions),
        uncertainties=list(previous.uncertainties),
    )


async def _turn_patch(
    llm: BrainstormLLM,
    state: TurnGraphState,
    session_state: BrainstormSessionState,
    previous: StageState | None,
) -> AssistantAnalysis:
    """Get the patch of the turn: from the analysis, or from the stored stage when nothing is read.

    Args:
        llm (BrainstormLLM): Structured LLM adapter.
        state (TurnGraphState): Current graph state.
        session_state (BrainstormSessionState): Stored session.
        previous (StageState | None): Stored stage, if analysed before.

    Returns:
        AssistantAnalysis: Patch of the turn, before the clicks are applied.
    """
    stage = Stage(state["current_stage"])
    if previous and (_server_applied(state) or _only_help(state)):
        # Help, a turn that says nothing, or clicks the server applies itself: nothing for the
        # model to read, so the patch carries over what a merge would otherwise replace.
        return _as_stored(previous)
    if previous is None and _said_nothing(state):
        # The proposal question copied, or its confirmation typed, on a stage never analysed.
        return AssistantAnalysis(stage=stage, summary="", assistant_message="")
    return await llm.analyze(
        stage=stage,
        user_message=state["user_message"],
        session_state=session_state,
        language=turn_language(state),
        current_stage_state=StageState.model_validate(previous) if previous else None,
    )


def _clarifications(
    analysis: AssistantAnalysis,
    analysed: StageFields,
    previous: StageState,
    values: dict[str, ChosenAnswer],
    said: str,
) -> list[Clarification]:
    """Record the answer each resolved question got: its click, else what the text set in its field.

    A typed message answers each question with what it set in the question's field: the whole
    message once per question would repeat it. The field as the model read the text, before the
    clicks filled it: a click answers its own question only.

    Args:
        analysis (AssistantAnalysis): Turn patch, with the questions it resolves.
        analysed (StageFields): Fields as the model set them, before the clicks filled them.
        previous (StageState): Stored stage.
        values (dict[str, ChosenAnswer]): Options chosen by question id.
        said (str): What the analysis read beside the clicks.

    Returns:
        list[Clarification]: One clarification per stored question resolved this turn.
    """
    stored = previous.extracted_fields
    helps = previous.question_help
    # The question as it was first asked: a simpler wording given on request is help.
    asked = {item.question_id: item.asked for item in helps}
    clicked_fields = _clicked_fields(list(values.values()), previous)
    return [
        Clarification(
            question_id=q.id,
            # A clicked suggestion fills the field its help names when the question lost it.
            field=(answer_field(values[q.id], helps) if q.id in values else None) or q.field,
            question=values[q.id].asked if q.id in values else asked.get(q.id, q.question),
            answer=values[q.id].option
            if q.id in values
            # A click on the same field may be what the model extracted: the text answers.
            else (None if q.field in clicked_fields else field_answer(analysed, stored, q.field)) or said,
        )
        for q in previous.open_questions
        if q.id in analysis.resolved_question_ids and (q.id in values or said)
    ]


def make_extract_node(llm: BrainstormLLM) -> TurnNode:
    """Create the extract node closure.

    Args:
        llm: Structured LLM adapter.

    Returns:
        TurnNode: Graph node that builds structured analysis.
    """

    async def extract_structured_state(state: TurnGraphState) -> dict[str, object]:
        session_state = BrainstormSessionState.model_validate(state["session_state"])
        current_stage_state = session_state.stage_states.get(state["current_stage"])
        answers = [ChosenAnswer.model_validate(item) for item in state.get("answers", [])]
        typed = _typed(state)
        # What the analysis read beside the clicks: typed text and the owner's section comments.
        said = "\n".join(text for text in (typed, state.get("comment_text", "")) if text)
        values = {item.question_id: item for item in answers if item.kind is AnswerKind.VALUE}
        analysis = await _turn_patch(llm, state, session_state, current_stage_state)
        helped = {item.question_id for item in answers if item.kind is not AnswerKind.VALUE}
        # A chosen option answers its question; asking for help on one never does, whatever
        # the model says: the stored question stays as it was.
        analysis.resolved_question_ids = [
            question_id
            for question_id in dict.fromkeys([
                *analysis.resolved_question_ids,
                *_answered_by_click(values, current_stage_state),
            ])
            if question_id not in helped
        ]
        analysis.resolved_item_ids = [item for item in analysis.resolved_item_ids if item not in helped]
        analysis.open_questions = [item for item in analysis.open_questions if item.id not in helped]
        _guard_proposal_question(analysis, current_stage_state)
        if current_stage_state:
            _answer_typed_confirmation(analysis, values, state, current_stage_state)
        # Defaults leave the fields first: a suggested answer the user chose is not a default.
        filter_defaults(analysis)
        analysed = analysis.extracted_fields
        if current_stage_state:
            analysis.extracted_fields = suggested_fields(
                analysed,
                current_stage_state.extracted_fields,
                list(values.values()),
                current_stage_state.question_help,
                current_stage_state.open_questions,
            )
            _settle_filled(analysis, analysed, current_stage_state, set(values))
            analysis.clarifications = _clarifications(analysis, analysed, current_stage_state, values, said)
        if state.get("opening"):
            _as_proposal(analysis, turn_language(state))
        elif current_stage_state and confirms_proposals(typed, answers):
            _confirm_proposals(analysis, current_stage_state)
        merged = merge_analysis(previous=current_stage_state, patch=analysis)
        if current_stage_state and _server_applied(state):
            _settle_clicked(merged, current_stage_state, analysis, values)
        elif current_stage_state and values:
            _keep_clicked_proposals(merged, current_stage_state, analysed, values)
            # Typing only the confirmation of the proposals says what its click says: nothing more.
            wrote = _turn_clicks(state, current_stage_state) is None
            _keep_clicked_gaps(merged, current_stage_state, analysed, values, said=wrote)
        resolved = analysis.resolved_question_ids
        merged.contradictions = _distinct_statements([
            *_kept_conflicts(state, current_stage_state, resolved),
            *merged.contradictions,
        ])
        return {
            "analysis": merged.model_dump(mode="json"),
            "deferred_contradictions": _deferred_conflicts(
                state,
                current_stage_state,
                resolved,
                merged.contradictions,
            ),
        }

    return extract_structured_state


def _confirm_proposals(analysis: AssistantAnalysis, previous: StageState) -> None:
    """Confirm every proposal, as the user did.

    Args:
        analysis (AssistantAnalysis): Turn analysis; updated in place.
        previous (StageState): Stored stage.
    """
    proposed = proposed_fields(previous.partial_fields)
    analysis.confirmed_fields.extend(sorted(proposed - set(analysis.confirmed_fields)))


def _changed_fields(analysis: AssistantAnalysis, previous: StageState) -> set[str]:
    """Tell the fields a patch gives another value than the stored one.

    Args:
        analysis (AssistantAnalysis): Turn patch.
        previous (StageState): Stored stage.

    Returns:
        set[str]: Fields the patch sets to a value that differs, texts up to case, spacing and
            final punctuation.
    """
    stored = previous.extracted_fields.model_dump(mode="json")
    return {
        name
        for name, value in analysis.extracted_fields.model_dump(mode="json", exclude_none=True).items()
        if not _same_value(value, stored.get(name))
    }


def _gaps_answered(values: dict[str, ChosenAnswer], previous: StageState) -> dict[str, set[str]]:
    """Tell the list fields whose gap a click answered: a new item chosen on the gate's question.

    Each item counts for the question it was clicked on: an item already listed (up to case,
    spacing and final punctuation) answers nothing, and an item added from another question of the
    field does not answer the gap.

    Args:
        values (dict[str, ChosenAnswer]): Options chosen by question id.
        previous (StageState): Stored stage, with its questions.

    Returns:
        dict[str, set[str]]: For each list field whose own gate question, asked for what is still
            open on it, got a click on an item the list did not hold, the keys (`statement_key`)
            of those items.
    """
    contract = type(previous.extracted_fields).model_fields
    gaps: dict[str, set[str]] = {}
    for q in previous.open_questions:
        if (
            q.id in values
            and q.field in contract
            and contract[q.field].annotation == (list[str] | None)
            and gate_check(q.id) == gate_check(gate_id(f"field:{q.field}"))
        ):
            key = statement_key(values[q.id].option)
            if key not in {statement_key(item) for item in getattr(previous.extracted_fields, q.field) or []}:
                gaps.setdefault(q.field, set()).add(key)
    return gaps


def _clicked_items(values: dict[str, ChosenAnswer], previous: StageState) -> dict[str, set[str]]:
    """Tell the options clicked for each field, as `_clicked_fields` attributes them.

    Args:
        values (dict[str, ChosenAnswer]): Options chosen by question id.
        previous (StageState): Stored stage, its questions and the help given on them.

    Returns:
        dict[str, set[str]]: Keys (`statement_key`) of the options clicked, by field.
    """
    stored = {q.id: q.field for q in previous.open_questions}
    items: dict[str, set[str]] = {}
    for item in values.values():
        if name := answer_field(item, previous.question_help) or stored.get(item.question_id):
            items.setdefault(name, set()).add(statement_key(item.option))
    return items


def _clicked_reasons(
    previous: StageState,
    analysis: AssistantAnalysis,
    answered: set[str],
    gaps: set[str],
) -> list[PartialField]:
    """Tell what stays open on each field after a turn of clicks the server applied itself.

    A confirmed proposal keeps only what was left open on it. A text a click replaces is settled,
    and choosing the proposed text settles the proposal. A field a click filled from nothing is
    answered. Anything else stays as it was: a click answers its own question, never what is
    still open on its field, and a proposed list a click adds to stays to confirm. A click on the
    gate question asking for what is open on a field answers that gap: kept, the gate would ask the
    same question again.

    Args:
        previous (StageState): Stored stage.
        analysis (AssistantAnalysis): Turn patch, with the values the clicks wrote and the fields
            confirmed.
        answered (set[str]): Fields the clicked options answer.
        gaps (set[str]): Fields whose gap a click answered (`_gaps_answered`).

    Returns:
        list[PartialField]: What stays open, by field.
    """
    changed = _changed_fields(analysis, previous)
    contract = type(previous.extracted_fields).model_fields
    reasons: dict[str, str] = {}
    for name, reason in previous.partial_fields.items():
        text = contract[name].annotation == (str | None) if name in contract else False
        if name in gaps and not is_proposed(reason):
            continue
        if name in analysis.confirmed_fields or (name in answered and text and name not in changed):
            if detail := proposal_detail(reason):
                reasons[name] = detail
            elif not is_proposed(reason):
                reasons[name] = reason
        elif name not in answered or (
            concrete(getattr(previous.extracted_fields, name, None)) and not (text and name in changed)
        ):
            reasons[name] = reason
    return [PartialField(field=name, reason=reason) for name, reason in reasons.items()]


def _settle_clicked(
    merged: AssistantAnalysis,
    previous: StageState,
    analysis: AssistantAnalysis,
    values: dict[str, ChosenAnswer],
) -> None:
    """Keep open what clicks the server applied leave open, and state no proposal as a fact.

    An item added to a proposed list leaves the rest of it to confirm: the fact stating the whole
    list waits for that confirmation. The clicked item is told by its clarification.

    Args:
        merged (AssistantAnalysis): Merged stage; updated in place.
        previous (StageState): Stored stage.
        analysis (AssistantAnalysis): Turn patch, with the values the clicks wrote.
        values (dict[str, ChosenAnswer]): Options chosen by question id.
    """
    merged.partial_fields = _clicked_reasons(
        previous,
        analysis,
        _clicked_fields(list(values.values()), previous),
        set(_gaps_answered(values, previous)),
    )
    _drop_proposed_facts(
        merged,
        previous,
        proposed_fields({item.field: item.reason for item in merged.partial_fields}),
    )


def _keep_clicked_proposals(
    merged: AssistantAnalysis,
    previous: StageState,
    analysed: StageFields,
    values: dict[str, ChosenAnswer],
) -> None:
    """Keep to confirm a proposed list a click adds to, in a turn the analysis read too.

    The merge reads a changed list as the user's answer to its proposal; an item the server added
    from a click, on a list the analysis left as it was, answers the clicked question only.

    Args:
        merged (AssistantAnalysis): Merged stage; updated in place.
        previous (StageState): Stored stage.
        analysed (StageFields): Fields as the model set them, before the clicks filled them.
        values (dict[str, ChosenAnswer]): Options chosen by question id.
    """
    contract = type(previous.extracted_fields).model_fields
    kept = {
        name
        for name in _clicked_fields(list(values.values()), previous)
        & proposed_fields(previous.partial_fields)
        if name in contract
        and contract[name].annotation == (list[str] | None)
        and not concrete(getattr(analysed, name, None))
        and getattr(merged.extracted_fields, name) != getattr(previous.extracted_fields, name)
        and name not in merged.confirmed_fields
    }
    if not kept:
        return
    reasons = {item.field: item.reason for item in merged.partial_fields}
    # A gap the analysis found on the list this turn joins what is left open on the proposal.
    reasons.update({
        name: _join_proposal(previous.partial_fields[name], found)
        if (found := reasons.get(name)) and not is_proposed(found)
        else previous.partial_fields[name]
        for name in kept
    })
    merged.partial_fields = [PartialField(field=name, reason=reason) for name, reason in reasons.items()]
    _drop_proposed_facts(merged, previous, kept)


def _list_field(contract: dict[str, FieldInfo], name: str) -> bool:
    """Tell whether a stage field holds a list, of texts or of structured items.

    Args:
        contract (dict[str, FieldInfo]): Fields of the stage contract.
        name (str): Field name.

    Returns:
        bool: Whether the field is a list.
    """
    return name in contract and any(get_origin(arg) is list for arg in get_args(contract[name].annotation))


def _normal(value: object) -> object:
    """Normalize every text inside a value, as `statement_key` compares texts.

    Args:
        value (object): JSON value.

    Returns:
        object: The value, its texts keyed.
    """
    if isinstance(value, str):
        return statement_key(value)
    if isinstance(value, list):
        return [_normal(item) for item in value]
    if isinstance(value, dict):
        return {key: _normal(item) for key, item in value.items()}
    return value


def _item_key(item: object) -> str:
    """Key an item of a list by what it says: a structured item by its content, whatever its id.

    Args:
        item (object): Text or structured item.

    Returns:
        str: Key of what the item says, each text compared up to case, spacing and punctuation.
    """
    if isinstance(item, BaseModel):
        return json.dumps(_normal(item.model_dump(mode="json", exclude={"id"})), sort_keys=True)
    return statement_key(str(item))


def _item_id(item: object) -> str:
    """Tell the id of a structured item, tagged apart from any content key.

    Args:
        item (object): Text or structured item.

    Returns:
        str: `id:<id>` for a structured item with an id, else an empty string.
    """
    ident = getattr(item, "id", None) if isinstance(item, BaseModel) else None
    return f"id:{ident}" if isinstance(ident, str) and ident else ""


def _said(item: object) -> set[str]:
    """Tell the texts an item holds, nested ones included, each keyed apart.

    A click it came from is one of them, even read into a nested list; ids are not texts.

    Args:
        item (object): Text or structured item.

    Returns:
        set[str]: Keys (`statement_key`) of its texts.
    """
    if isinstance(item, BaseModel):
        return _said(item.model_dump(mode="json"))
    if isinstance(item, dict):
        return {key for name, value in item.items() if name != "id" for key in _said(value)}
    if isinstance(item, list):
        return {key for value in item for key in _said(value)}
    if isinstance(item, str):
        return {statement_key(item)} if item.strip() else set()
    return set()


def _keep_clicked_gaps(
    merged: AssistantAnalysis,
    previous: StageState,
    analysed: StageFields,
    values: dict[str, ChosenAnswer],
    *,
    said: bool,
) -> None:
    """Keep open what a list lacked when neither the clicks nor the typed text answered it.

    The merge reads the analysis as the answer, on every list, clicked or not, of texts or of
    structured items. Beside clicks, a gap closes only on a new item chosen on the gate question
    asking for it and kept in the list (a structured item holding the chosen text), or on a new or
    changed item the analysis read in the text: neither stored nor made of a click for that field,
    or on a stored item the merged list no longer holds. Clicks alone type nothing: an
    item the analysis wrote from them, reworded, answers no gap.
    A gap the click answered closes even when the analysis repeats its reason; a new gap the
    analysis found stays.

    Args:
        merged (AssistantAnalysis): Merged stage; updated in place.
        previous (StageState): Stored stage.
        analysed (StageFields): Fields as the model set them, before the clicks filled them.
        values (dict[str, ChosenAnswer]): Options chosen by question id.
        said (bool): Whether the turn says more than its clicks: typed text other than the
            confirmation of the proposals, or a section comment.
    """
    contract = type(previous.extracted_fields).model_fields
    reasons = {item.field: item.reason for item in merged.partial_fields}
    clicked = _clicked_items(values, previous)

    def new_items(name: str, fields: StageFields) -> list[object]:
        stored = {_item_key(item) for item in getattr(previous.extracted_fields, name) or []}
        return [
            item
            for item in getattr(fields, name, None) or []
            if concrete(item) and _item_key(item) not in stored
        ]

    # A clicked item the turn's list left out (the analysis set the list) answered nothing.
    answered = {
        name
        for name, items in _gaps_answered(values, previous).items()
        if items & {statement_key(item) for item in getattr(merged.extracted_fields, name) or []}
    }
    # A structured list is written by the analysis: a new item holding the text chosen on its gate
    # question answers that gap. A text already held by a stored item adds nothing, whatever else
    # the analysis reworded.
    for q in previous.open_questions:
        field = q.field or ""
        if not (
            q.id in values
            and _list_field(contract, field)
            and contract[field].annotation != (list[str] | None)
            and gate_check(q.id) == gate_check(gate_id(f"field:{field}"))
        ):
            continue
        chosen = statement_key(values[q.id].option)
        held = {key for item in getattr(previous.extracted_fields, field) or [] for key in _said(item)}
        if chosen not in held and any(
            chosen in _said(item) for item in new_items(field, merged.extracted_fields)
        ):
            answered.add(field)

    def typed_item(name: str) -> bool:
        if not said:
            return False
        # A stored item the merge left out, neither its content nor its id kept, was removed by the
        # typed text; a patch repeating some items of a list merged by id removes none, and an item
        # changed under its id is judged as a new one below.
        read = getattr(merged.extracted_fields, name, None)
        kept = {key for item in read or [] for key in (_item_key(item), _item_id(item)) if key}
        if read is not None and any(
            concrete(item) and not {_item_key(item), _item_id(item)} & kept
            for item in getattr(previous.extracted_fields, name) or []
        ):
            return True
        # An item changed under a stored id is judged by the texts it adds: a click repeating a
        # value it already held hides no typed change.
        stored = {
            key: item for item in getattr(previous.extracted_fields, name) or [] if (key := _item_id(item))
        }
        return any(
            not ((_said(item) - _said(stored.get(_item_id(item)))) & clicked.get(name, set()))
            for item in new_items(name, analysed)
        )

    repeated = {
        name
        for name in answered
        if name in reasons
        and statement_key(reasons[name]) == statement_key(previous.partial_fields.get(name, ""))
    }
    kept = {
        name: reason
        for name, reason in previous.partial_fields.items()
        if name not in reasons
        and name not in answered
        # A list the typed text confirms as it is has no gap left; clicks alone confirm nothing.
        and not (said and name in merged.confirmed_fields)
        and not is_proposed(reason)
        and _list_field(contract, name)
        and not typed_item(name)
    }
    if kept or repeated:
        merged.partial_fields = [
            *(item for item in merged.partial_fields if item.field not in repeated),
            *(PartialField(field=k, reason=v) for k, v in kept.items()),
        ]


def _drop_proposed_facts(merged: AssistantAnalysis, previous: StageState, proposed: set[str]) -> None:
    """State no proposal still to confirm as a fact; a fact already stored stays.

    Args:
        merged (AssistantAnalysis): Merged stage; updated in place.
        previous (StageState): Stored stage.
        proposed (set[str]): Fields still to confirm.
    """
    stored = {fact.id for fact in previous.facts}
    merged.facts = [fact for fact in merged.facts if fact.field not in proposed or fact.id in stored]


def _guard_proposal_question(analysis: AssistantAnalysis, previous: StageState | None) -> None:
    """Keep the confirmation of every proposal to the server.

    The analysis may not ask the proposal question itself, as written or as reworded on request:
    a second question worded the same way would confirm, or block, what the server proposed.
    Typing only that question is read as no click (`_turn_clicks`).

    Args:
        analysis (AssistantAnalysis): Turn analysis; updated in place.
        previous (StageState | None): Stored stage, with the simpler wordings given on request.
    """
    wordings = proposal_wordings(previous.question_help if previous else [])
    analysis.open_questions = [
        item for item in analysis.open_questions if item.question.strip() not in wordings
    ]


def _copies_question(typed: str, previous: StageState | None) -> bool:
    """Tell whether typed text only copies the proposal question, without its answer.

    Args:
        typed (str): Text the user typed.
        previous (StageState | None): Stored stage, with the simpler wordings given on request.

    Returns:
        bool: True when each line is the proposal question, as written or reworded on request.
    """
    wordings = proposal_wordings(previous.question_help if previous else [])
    lines = [line.strip() for line in typed.splitlines() if line.strip()]
    return bool(lines) and all(line in wordings for line in lines)


def _answer_typed_confirmation(
    analysis: AssistantAnalysis,
    values: dict[str, ChosenAnswer],
    state: TurnGraphState,
    previous: StageState,
) -> None:
    """Answer the proposal question with the confirmation typed beside clicks, as its click would.

    Args:
        analysis (AssistantAnalysis): Turn analysis; updated in place.
        values (dict[str, ChosenAnswer]): Options chosen by question id; updated in place.
        state (TurnGraphState): Current graph state.
        previous (StageState): Stored stage.
    """
    for item in _turn_clicks(state, previous) or []:
        if item.question_id not in values:
            values[item.question_id] = item
            analysis.resolved_question_ids = [
                *dict.fromkeys([*analysis.resolved_question_ids, item.question_id]),
            ]


def _turn_clicks(state: TurnGraphState, previous: StageState) -> list[ChosenAnswer] | None:
    """Read the options of a turn of clicks alone; the confirmation typed alone is its click.

    Typing only "Yes, confirm them all" says what clicking it says: the turn gets the same
    protections as a turn of clicks, beside other clicks too. Copying only the proposal question
    says nothing: with no click, the turn is a turn of no clicks, which changes nothing.

    Args:
        state (TurnGraphState): Current graph state.
        previous (StageState): Stored stage.

    Returns:
        list[ChosenAnswer] | None: The options chosen, none for a turn that says nothing, or None
            for a turn that says more.
    """
    typed = _typed(state)
    clicked = _clicks_only(state)
    if clicked is None:
        # Help asked on a question beside it changes nothing; any other answer was read above.
        if state.get("comment_text"):
            return None
        if _copies_question(typed, previous):
            # The proposal question copied alone says nothing: the turn changes nothing.
            return []
        if not _only_confirms(typed):
            return None
        clicked = []
    elif not typed or _copies_question(typed, previous):
        return clicked
    confirmation = _typed_confirmation(previous)
    # Help asked on the proposal question beside its typed confirmation leaves it unanswered, as
    # another option chosen for it would (`confirms_proposals`).
    answers = [ChosenAnswer.model_validate(item) for item in state.get("answers", [])]
    if confirmation is None or any(item.question_id == confirmation.question_id for item in answers):
        # With no proposal open, the confirmation typed alone confirms nothing: it says nothing.
        return clicked
    return [*clicked, confirmation]


def _typed_confirmation(previous: StageState) -> ChosenAnswer | None:
    """Give the click the confirmation typed alone stands for, on the open proposal question.

    Args:
        previous (StageState): Stored stage.

    Returns:
        ChosenAnswer | None: The confirming option of the proposal question, if one is open.
    """
    for question in previous.open_questions:
        languages = [lang for lang, text in PROPOSAL_QUESTION.question.items() if text == question.question]
        if is_proposal_question(question.id, question.question):
            language = languages[0] if languages else Language.EN
            return ChosenAnswer(
                question_id=question.id,
                question=question.question,
                asked=question.question,
                option=PROPOSAL_QUESTION.options[language][0],
                kind=AnswerKind.VALUE,
            )
    return None


def _only_confirms(typed: str) -> bool:
    """Tell whether typed text only confirms every proposal, and says nothing else.

    Args:
        typed (str): Text the user typed.

    Returns:
        bool: True when each line is the proposal question or its confirmation, which it gives.
    """
    words = {
        *PROPOSAL_QUESTION.question.values(),
        *(options[0] for options in PROPOSAL_QUESTION.options.values()),
    }
    lines = [line.strip() for line in typed.splitlines() if line.strip()]
    # The question alone, copied without its answer, confirms nothing.
    return bool(lines) and all(line in words for line in lines) and confirms_proposals(typed, [])


def _same_value(first: object, second: object) -> bool:
    """Tell whether two field values are the same, each text up to case, spacing and final punctuation.

    Args:
        first (object): A field value.
        second (object): Another value of the field.

    Returns:
        bool: True for the same value.
    """
    return _value_key(first) == _value_key(second)


def _value_key(value: object) -> object:
    """Read a field value up to case, spacing and final punctuation of its texts.

    Args:
        value (object): A field value.

    Returns:
        object: The value, each text, alone or in a list, as its statement key.
    """
    if isinstance(value, str):
        return statement_key(value)
    if isinstance(value, list):
        return [_value_key(item) for item in value]
    return value


def _with_detail(stored: str, found: str | None) -> str:
    """Join what was open on a field with a gap the turn found on it, once each.

    Args:
        stored (str): Detail stored as still open on the field.
        found (str | None): Partial reason the turn gave the field, if any.

    Returns:
        str: The stored detail, followed by the gap found when it says something more.
    """
    if not found or statement_key(stored) in statement_key(found):
        return found or stored
    if statement_key(found) in statement_key(stored):
        return stored
    return f"{stored.rstrip()} {found.strip()}"


def _item_texts(item: object) -> list[str]:
    """Give the texts of a collection item, nested ones included, such as acceptance criteria.

    Args:
        item (object): An item of a list field, or a part of one, as dumped to JSON.

    Returns:
        list[str]: Texts the item states.
    """
    if isinstance(item, dict):
        return [text for key, value in item.items() if key != "id" for text in _item_texts(value)]
    if isinstance(item, list):
        return [text for value in item for text in _item_texts(value)]
    return [item] if isinstance(item, str) else []


def _proposal_prefix(reason: str) -> str:
    """Give the proposal mark a proposal reason starts with, in the language it was written in.

    Args:
        reason (str): Partial coverage reason of a proposal.

    Returns:
        str: The proposal mark, without what was left open on the proposal.
    """
    return next((text for text in PROPOSED_REASON.values() if reason.startswith(text)), reason)


def _join_proposal(stored: str, found: str) -> str:
    """Add a gap found on a proposal still to confirm to what is left open on it, once.

    Args:
        stored (str): Stored partial reason of the proposal.
        found (str): Gap the turn found on the field, not a proposal mark.

    Returns:
        str: The proposal mark, then what is left open on the proposal, the gap found included.
    """
    detail = _with_detail(proposal_detail(stored) or "", found).strip()
    return f"{_proposal_prefix(stored)}: {detail}"


def _settle_filled(
    analysis: AssistantAnalysis,
    analysed: StageFields,
    previous: StageState,
    answered: set[str],
) -> None:
    """Treat a field a chosen suggested answer filled as answered, as the user gave it.

    The model analysed the turn before the server filled the field: what it said about the field
    is about the empty one. Its new questions, partial-coverage reason and missing-field note on it
    go, and its fact states the new value. Another stored question on the same field asks something
    else ("Who validates?" next to "Who uses it?"): it stays open until it is answered.

    Args:
        analysis (AssistantAnalysis): Turn analysis, its fields with the chosen answers; updated
            in place.
        analysed (StageFields): Fields as the model set them, before the chosen answers.
        previous (StageState): Stored stage.
        answered (set[str]): Ids of the questions the chosen answers answer.
    """
    filled = {
        name
        for name in type(analysed).model_fields
        if getattr(analysis.extracted_fields, name) != getattr(analysed, name)
    }
    if not filled:
        return
    # Stored questions on a filled field that the user did not answer; the model may restate them.
    pending = {q.id for q in previous.open_questions if q.field in filled and q.id not in answered}
    analysis.open_questions = [q for q in analysis.open_questions if q.field not in filled or q.id in pending]
    # Only a field that was empty: what the model found missing on one holding values is about
    # those values, and stays beside what was open on it.
    empty = {name for name in filled if not concrete(getattr(previous.extracted_fields, name, None))}
    analysis.partial_fields = [item for item in analysis.partial_fields if item.field not in empty]
    analysis.uncertainties = [
        note
        for note in analysis.uncertainties
        if (missing := MISSING_FIELD.match(note)) is None or missing.group(1) not in filled
    ]
    values = analysis.extracted_fields.model_dump(mode="json")
    analysis.facts = [
        # A fact may name its field only by its `<field>: <value>` form: bind it as the merge will.
        *(fact for fact in analysis.facts if fact.bound_to(type(analysed).model_fields).field not in filled),
        *(
            FactItem(statement=f"{name}: {format_field_value(values[name])}", field=name)
            for name in sorted(filled)
        ),
    ]


def make_challenge_node(llm: BrainstormLLM) -> TurnNode:
    """Create the contradiction challenge node closure.

    Args:
        llm: Structured LLM adapter.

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


def _sentence(text: str) -> str:
    """End a check with a full stop, as the summary reads it among other sentences.

    Args:
        text (str): Check in the session language.

    Returns:
        str: The check, ending with a full stop.
    """
    return text if text.endswith((".", "!", "?")) else f"{text}."


def apply_stage_rules(state: TurnGraphState) -> dict[str, object]:
    """Apply deterministic stage validation rules.

    Args:
        state: Current graph state.

    Returns:
        dict[str, object]: Validation payload update.
    """
    stage = Stage(state["current_stage"])
    analysis = AssistantAnalysis.model_validate(state["analysis"])
    analysis.open_questions = [q for q in analysis.open_questions if not q.id.startswith(GATE_ID_PREFIX)]
    partial_fields = {item.field: item.reason for item in analysis.partial_fields}
    session_state = state["session_state"]
    stage_states = session_state.get("stage_states", {})
    ordered = Stage.ordered()
    # Only earlier stages that still hold ground the rules, as they ground the analysis
    # (`earlier_stage_states`): a later or stale stage no longer says what the project is.
    previous_fields = {
        item.value: stage_states[item.value]["extracted_fields"]
        for item in ordered[: ordered.index(stage)]
        if item.value in stage_states and not stage_states[item.value].get("stale")
    }
    validation = validate_stage(
        stage=stage,
        extracted_fields=analysis.extracted_fields.model_dump(exclude_none=True),
        open_questions=analysis.open_questions,
        partial_fields=partial_fields,
        contradictions=analysis.contradictions,
        previous_fields=previous_fields,
    )
    questions = gate_questions(
        validation,
        language=turn_language(state),
        partial_fields=partial_fields,
        contradictions=analysis.contradictions,
        model_questions=analysis.open_questions,
        # Some rules read earlier stages too, such as the slices against the domain model.
        checked_on={
            "fields": analysis.extracted_fields.model_dump(mode="json", exclude_none=True),
            "previous_fields": previous_fields,
        },
    )
    # The question budget never hides the confirmation: nothing else settles the whole proposal.
    confirmation = [q for q in questions if q.question in PROPOSAL_QUESTION.question.values()]
    others = [q for q in questions if q not in confirmation]
    analysis.open_questions = [*confirmation, *analysis.open_questions, *others]
    validation = with_open_questions(validation, analysis.open_questions)
    if _said_nothing(state):
        # Help on a question, or the proposal question copied alone, says nothing about the
        # project: the stage keeps the verdict of its last analysed turn, in the document as in
        # the transition.
        stored = session_state.get("stage_states", {}).get(stage.value, {})
        # A stage stored before its checks were kept is checked again now: a check failing today
        # is never shown beside a stored "clear enough" it contradicts.
        contradicted = stored.get("stage_is_clear_enough") and not validation.stage_is_clear_enough
        if stored.get("readiness") or not contradicted:
            validation.stage_is_clear_enough = bool(stored.get("stage_is_clear_enough", False))
            validation.transition_decision_reason = str(
                stored.get("transition_decision_reason", validation.transition_decision_reason),
            )
        if stored.get("readiness"):
            # The checks and the questions they asked too, as the kept document shows them:
            # earlier stages changed since are checked again by the next turn that says
            # something. A stage stored before its checks were kept is checked again now.
            validation = StageValidationResult.model_validate({
                **validation.model_dump(mode="json"),
                "readiness": stored["readiness"],
                "coverage": stored.get("coverage", {}),
            })
            analysis.open_questions = [
                OpenQuestionItem.model_validate(item) for item in stored.get("open_questions", [])
            ]
    analysis.stage_is_clear_enough = validation.stage_is_clear_enough
    analysis.transition_decision_reason = validation.transition_decision_reason
    if not _said_nothing(state) and _server_applied(state):
        # The model wrote the stored summary before these clicks: the server states what the
        # stage covers now and what stays to clarify, so no summary names a gap a click closed.
        analysis.summary = covered_summary(
            stage,
            [name for name, status in validation.coverage.items() if status is CoverageStatus.CLEAR],
            [
                item.id.removeprefix("field:")
                for item in validation.readiness
                if item.id.startswith("field:") and not item.passed
            ],
            [
                _sentence(check_text(item.message, turn_language(state)))
                for item in validation.readiness
                # The questions themselves follow the summary: they are what is asked, not a fix.
                if not item.id.startswith(("field:", "blocking_questions")) and not item.passed
            ],
            turn_language(state),
            blocked=any(
                item.id.startswith("blocking_questions") and not item.passed for item in validation.readiness
            ),
        )
    return {
        "analysis": analysis.model_dump(mode="json"),
        "validation": validation.model_dump(mode="json"),
    }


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
        given = _kept_help(state, analysis, answers)
        carried = {question.id: item for item, question in assign_help(analysis.open_questions, given)}
        targets = {
            item.question_id: question
            for item in answers
            if item.kind is not AnswerKind.VALUE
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


def _composed_reply(
    state: TurnGraphState,
    analysis: AssistantAnalysis,
    shown: AssistantAnalysis,
) -> str | None:
    """Write the reply of a turn the server handled alone: help, nothing said, or applied clicks.

    Args:
        state (TurnGraphState): Current graph state, after the help node.
        analysis (AssistantAnalysis): Analysis carrying the questions with their help.
        shown (AssistantAnalysis): Analysis as the reply shows it, its questions in display order.

    Returns:
        str | None: The reply, or None when a model writes it.
    """
    if (composed := _help_reply(state, analysis)) is not None:
        return composed
    if not _server_applied(state) or _said_nothing(state):
        return None
    previous = BrainstormSessionState.model_validate(state["session_state"]).stage_states[
        state["current_stage"]
    ]
    language = turn_language(state)
    given = _given_help(state, analysis)
    help_text = help_reply(language, given) if given else None
    return click_reply(
        language,
        # The confirmation typed alone is told as the click it stands for.
        _turn_clicks(state, previous) or [],
        help_text=HELP_FAILED_REPLY[language] if state.get("help_failed") else help_text,
        next_question=shown.open_questions[0].question if shown.open_questions else None,
        clear=analysis.stage_is_clear_enough,
    )


def make_render_node(renderer: MarkdownRenderer, llm: BrainstormLLM) -> TurnNode:
    """Create the Markdown rendering node closure.

    Args:
        renderer (MarkdownRenderer): Markdown renderer.
        llm (BrainstormLLM): Conversational reply adapter.

    Returns:
        TurnNode: Graph node that renders Markdown.
    """

    async def render_step_markdown(state: TurnGraphState) -> dict[str, object]:
        analysis = AssistantAnalysis.model_validate(state["analysis"])
        validation = StageValidationResult.model_validate(state["validation"])
        stage = Stage(state["current_stage"])
        reply_analysis = analysis.model_copy(
            update={"open_questions": selected_questions(analysis.open_questions, _helped(state))},
        )
        callback = state.get("on_delta")
        composed = _composed_reply(state, analysis, reply_analysis)
        if composed is not None:
            # Help, a turn that says nothing or clicks the server applied: the server words the
            # reply, with no model call, so no model failure can lose the turn.
            analysis.assistant_message = composed
            if callback is not None:
                for part in composed.splitlines(keepends=True):
                    await callback(part)
        elif callback is not None and isinstance(llm, StreamingReply):
            parts = []
            async for part in llm.stream_reply(
                stage=stage,
                analysis=reply_analysis,
                user_message=state["user_message"],
                language=turn_language(state),
            ):
                parts.append(part)
                await callback(part)
            analysis.assistant_message = "".join(parts)
        else:
            analysis.assistant_message = await llm.reply(
                stage=stage,
                analysis=reply_analysis,
                user_message=state["user_message"],
                language=turn_language(state),
            )
            if callback is not None:
                for part in analysis.assistant_message.splitlines(keepends=True):
                    await callback(part)

        markdown = renderer.render(
            stage=stage,
            analysis=analysis,
            validation=validation,
        )
        return {"markdown": markdown, "analysis": analysis.model_dump(mode="json")}

    return render_step_markdown


def decide_transition(state: TurnGraphState) -> dict[str, object]:
    """Build the final assistant output for the processed turn.

    Args:
        state: Current graph state.

    Returns:
        dict[str, object]: Assistant output payload.
    """
    stage = Stage(state["current_stage"])
    analysis = AssistantAnalysis.model_validate(state["analysis"])
    # A turn that says nothing never moves the session on, even on a stage already clear.
    next_stage = stage.next_stage() if analysis.stage_is_clear_enough and not _said_nothing(state) else None
    current_stage = next_stage or stage
    output = AssistantTurnOutput(
        prompt_tokens=analysis.prompt_tokens,
        completion_tokens=analysis.completion_tokens,
        session_id=state["session_id"],
        current_stage=current_stage,
        processed_stage=stage,
        stage_clear_enough=analysis.stage_is_clear_enough,
        assistant_message=analysis.assistant_message,
        summary=analysis.summary,
        facts=analysis.facts,
        assumptions=analysis.assumptions,
        decisions=analysis.decisions,
        uncertainties=analysis.uncertainties,
        open_questions=selected_questions(analysis.open_questions, _helped(state)),
        coverage=state["validation"]["coverage"],
        readiness=state["validation"]["readiness"],
        risks=analysis.risks,
        step_markdown=state["markdown"],
        transition_decision_reason=analysis.transition_decision_reason,
        next_stage=next_stage,
    )
    return {"assistant_output": output.model_dump(mode="json")}


def merge_analysis(*, previous: StageState | None, patch: AssistantAnalysis) -> AssistantAnalysis:
    """Merge non-null field updates and stable item ids before gate validation.

    Args:
        previous (StageState | None): Persisted accumulated state.
        patch (AssistantAnalysis): Typed provider update.

    Returns:
        AssistantAnalysis: Merged state; question resolutions are explicit.
    """
    known_ids = {item.id for item in previous.open_questions} if previous else set()
    patch.open_questions = [
        item if item.id in known_ids else item.model_copy(update={"id": str(uuid4())})
        for item in {item.id: item for item in patch.open_questions}.values()
    ]
    if previous is None:
        patch.facts = current_facts(patch.facts, type(patch.extracted_fields).model_fields, set())
        return drop_repeated_statements(patch, {}, {})
    # Items the turn changed under their known id; a known text under a new id, or an item
    # repeated as it was, is only a repeat.
    updated: dict[str, set[str]] = {}
    settled: dict[str, set[str]] = {}
    for collection in ("facts", "assumptions", "decisions"):
        # An item listed twice counts as its last occurrence, the one the merge keeps.
        setattr(patch, collection, list({item.id: item for item in getattr(patch, collection)}.values()))
        known = {item.id: item for item in getattr(previous, collection)}
        updated[collection] = {
            item.id for item in getattr(patch, collection) if item.id in known and item != known[item.id]
        }
        settled[collection] = set(known) - updated[collection]
    patch.clarifications = [*previous.clarifications, *patch.clarifications]
    fields = previous.extracted_fields.model_dump(exclude_none=True)
    updates = patch.extracted_fields.model_dump(exclude_none=True)
    # A proposal needs a confirmation or another value: repeating it, or adding one item to a
    # proposed collection, says nothing about the rest.
    proposed = proposed_fields(previous.partial_fields)
    unconfirmed = {
        name
        for name in proposed
        if name in MERGED_COLLECTIONS or _same_value(updates.get(name), fields.get(name))
    }
    partial_fields = {
        **{
            key: reason
            for key, reason in previous.partial_fields.items()
            if key not in patch.confirmed_fields and (key not in updates or key in unconfirmed)
        },
        # Confirming a proposal as it was leaves open what was still open on it, such as a figure
        # to set; a turn that changes the value answers it.
        **{
            key: detail
            for key, reason in previous.partial_fields.items()
            if key in patch.confirmed_fields
            and _same_value(updates.get(key, fields.get(key)), fields.get(key))
            and (detail := proposal_detail(reason))
        },
        **{
            item.field: item.reason
            for item in patch.partial_fields
            if (item.field not in unconfirmed or item.field in patch.confirmed_fields)
            and not is_proposed(item.reason)
        },
        # A gap found on a proposal still to confirm is added to what is left open on it.
        **{
            item.field: _join_proposal(previous.partial_fields[item.field], found)
            for item in patch.partial_fields
            if (item.field in unconfirmed or (item.field in proposed and item.field not in updates))
            and item.field not in patch.confirmed_fields
            and (found := proposal_detail(item.reason) if is_proposed(item.reason) else item.reason)
        },
    }
    patch.partial_fields = [PartialField(field=key, reason=value) for key, value in partial_fields.items()]
    for name, value in updates.items():
        if name in MERGED_COLLECTIONS:
            items = {item["id"]: item for item in fields.get(name, [])}
            items.update({item["id"]: item for item in value})
            fields[name] = list(items.values())
        else:
            fields[name] = value
    for name in MERGED_COLLECTIONS:
        if name in fields:
            fields[name] = [item for item in fields[name] if item["id"] not in patch.resolved_item_ids]
    patch.extracted_fields = type(patch.extracted_fields).model_validate(fields)
    names = type(previous.extracted_fields).model_fields
    changed = changed_fields(previous.extracted_fields, patch.extracted_fields)
    patch.facts = current_facts(keep_stored_fields(patch.facts, previous.facts, names), names, set())
    stated = stated_fields(patch.facts, current_facts(previous.facts, names, set()))
    # The old fact of a changed or restated field is no longer current, even when the turn lists it
    # again.
    retouched = retouched_fields(previous.extracted_fields, patch.extracted_fields)
    patch.facts = without_outdated(patch.facts, previous.facts, names, changed | stated, retouched)
    previous = previous.model_copy(update={"facts": current_facts(previous.facts, names, changed | stated)})
    for collection in ("facts", "assumptions", "decisions", "risks", "open_questions"):
        items = {item.id: item for item in getattr(previous, collection)}
        for item in getattr(patch, collection):
            items[item.id] = item
        if collection == "open_questions":
            items = {key: item for key, item in items.items() if key not in patch.resolved_question_ids}
        items = {key: item for key, item in items.items() if key not in patch.resolved_item_ids}
        setattr(patch, collection, list(items.values()))
    # A copy of the proposal question the analysis stored earlier is not the proposal question,
    # even reworded on request: its help keeps the wording it was first asked in.
    patch.open_questions = [
        q for q in patch.open_questions if not is_proposal_copy(q, previous.question_help)
    ]
    patch.facts = follow_collections(patch.facts, previous.extracted_fields, patch.extracted_fields)
    return drop_repeated_statements(patch, updated, settled)


def follow_collections(facts: list[FactItem], before: StageFields, after: StageFields) -> list[FactItem]:
    """Bring the facts stating a whole merged collection up to its new value.

    Items added to a collection keep the facts on the others, but the fact in the
    `<field>: <value>` form stating its whole former value is outdated: it now states the new
    value, or goes when the collection has none.

    Args:
        facts (list[FactItem]): Current facts.
        before (StageFields): Fields before the change.
        after (StageFields): Fields after the change.

    Returns:
        list[FactItem]: Facts, each whole-collection one stating the current value.
    """
    old = before.model_dump(mode="json")
    new = after.model_dump(mode="json")
    outdated = {
        statement_key(f"{name}: {format_field_value(old[name])}"): name
        for name in MERGED_COLLECTIONS
        if concrete(old.get(name)) and old.get(name) != new.get(name)
    }
    result: list[FactItem] = []
    for fact in facts:
        name = outdated.get(statement_key(fact.statement))
        if name is None:
            result.append(fact)
        elif concrete(new.get(name)):
            result.append(fact.model_copy(update={"statement": f"{name}: {format_field_value(new[name])}"}))
    return result
