"""LangGraph node implementations."""

from __future__ import annotations

from collections import Counter
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING
from uuid import uuid4

from brainstorm_agent.core.answers import (
    AnswerKind,
    ChosenAnswer,
    answer_field,
    apply_help,
    asks_only_help,
    assign_help,
    clean_suggestions,
    field_answer,
    help_reply,
    helped_question,
    is_suggested,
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
    action_fields,
    confirms_proposals,
    gate_check,
    gate_questions,
    gate_rule,
    is_proposal_copy,
    is_proposal_question,
    is_proposed,
    only_proposal_words,
    proposal_detail,
    proposal_wordings,
    proposed_fields,
    proposed_reason,
    settles_contradictions,
)
from brainstorm_agent.core.language import session_language
from brainstorm_agent.core.models import (
    AssistantAnalysis,
    AssistantTurnOutput,
    BrainstormSessionState,
    Clarification,
    FactItem,
    OpenQuestionItem,
    PartialField,
    QuestionHelp,
    StageState,
    StageValidationResult,
)
from brainstorm_agent.core.quality_rules import concrete
from brainstorm_agent.core.validation import validate_stage
from brainstorm_agent.services.llm_client import StreamingReply
from brainstorm_agent.services.markdown import MISSING_FIELD, format_field_value

if TYPE_CHECKING:
    from pydantic import BaseModel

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


def _settles_conflict(clicked: list[ChosenAnswer], previous: StageState) -> bool:
    """Tell whether a click names the correct one of the conflicting statements.

    Args:
        clicked (list[ChosenAnswer]): Options chosen.
        previous (StageState): Stored stage, with the help given on its questions.

    Returns:
        bool: True when a clicked option settles the conflict.
    """
    statements = [statement_key(item) for item in previous.contradictions]
    return any(
        settles_contradictions(
            item,
            # A suggested answer settles it only by naming one of the conflicting statements: one
            # putting the choice off, however worded, names none.
            suggested=is_suggested(item, previous.question_help)
            and any(statement_key(item.option) in text for text in statements),
        )
        for item in clicked
    )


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


def make_extract_node(llm: BrainstormLLM) -> TurnNode:
    """Create the extract node closure.

    Args:
        llm: Structured LLM adapter.

    Returns:
        TurnNode: Graph node that builds structured analysis.
    """

    async def extract_structured_state(state: TurnGraphState) -> dict[str, object]:
        session_state = BrainstormSessionState.model_validate(state["session_state"])
        stage = Stage(state["current_stage"])
        current_stage_state = session_state.stage_states.get(stage.value)
        answers = [ChosenAnswer.model_validate(item) for item in state.get("answers", [])]
        typed = _typed(state)
        # What the analysis read beside the clicks: typed text and the owner's section comments.
        said = "\n".join(text for text in (typed, state.get("comment_text", "")) if text)
        values = {item.question_id: item for item in answers if item.kind is AnswerKind.VALUE}
        if current_stage_state and _only_help(state):
            # Only help was asked for: nothing the user said can change the stage, so the patch
            # carries over what a merge would otherwise replace.
            analysis = AssistantAnalysis(
                stage=stage,
                summary=current_stage_state.summary,
                assistant_message="",
                contradictions=list(current_stage_state.contradictions),
                uncertainties=list(current_stage_state.uncertainties),
            )
        else:
            analysis = await llm.analyze(
                stage=stage,
                user_message=state["user_message"],
                session_state=session_state,
                language=turn_language(state),
                current_stage_state=StageState.model_validate(current_stage_state)
                if current_stage_state
                else None,
            )
        helped = {item.question_id for item in answers if item.kind is not AnswerKind.VALUE}
        # A chosen option answers its question; asking for help on one never does, whatever
        # the model says: the stored question stays as it was.
        analysis.resolved_question_ids = [
            question_id
            for question_id in dict.fromkeys([*analysis.resolved_question_ids, *values])
            if question_id not in helped
        ]
        analysis.resolved_item_ids = [item for item in analysis.resolved_item_ids if item not in helped]
        analysis.open_questions = [item for item in analysis.open_questions if item.id not in helped]
        _guard_proposal_question(analysis, current_stage_state)
        inferred: set[str] = set()
        if current_stage_state is None and _says_nothing(state):
            _say_nothing(analysis, StageState(stage=stage))
        if current_stage_state and (clicked := _turn_clicks(state, current_stage_state)) is not None:
            _answer_typed_confirmation(analysis, values, clicked)
            inferred = _keep_unclicked(analysis, current_stage_state, clicked)
        # Defaults leave the fields first: a suggested answer the user chose is not a default.
        filter_defaults(analysis)
        if current_stage_state:
            stored = current_stage_state.extracted_fields
            analysed = analysis.extracted_fields
            analysis.extracted_fields = suggested_fields(
                analysed,
                stored,
                list(values.values()),
                current_stage_state.question_help,
            )
            _settle_filled(analysis, analysed, current_stage_state, set(values))
            if clicked is not None:
                _keep_details_unconfirmed(analysis, current_stage_state, clicked)
            # The question as it was first asked: a simpler wording given on request is help.
            asked = {item.question_id: item.asked for item in current_stage_state.question_help}
            clicked_fields = _clicked_fields(list(values.values()), current_stage_state)
            # A typed message answers each question with what it set in the question's field:
            # the whole message once per question would repeat it. The field as the model read the
            # text, before the clicks filled it: a click answers its own question only.
            analysis.clarifications = [
                Clarification(
                    question_id=q.id,
                    # A clicked suggestion fills the field its help names when the question lost it.
                    field=(
                        answer_field(values[q.id], current_stage_state.question_help)
                        if q.id in values
                        else None
                    )
                    or q.field,
                    question=values[q.id].asked if q.id in values else asked.get(q.id, q.question),
                    answer=values[q.id].option
                    if q.id in values
                    # A click on the same field may be what the model extracted: the text answers.
                    else (None if q.field in clicked_fields else field_answer(analysed, stored, q.field))
                    or said,
                )
                for q in current_stage_state.open_questions
                if q.id in analysis.resolved_question_ids and (q.id in values or said)
            ]
        if state.get("opening"):
            _as_proposal(analysis, turn_language(state))
        elif current_stage_state and confirms_proposals(typed, answers):
            _confirm_proposals(analysis, current_stage_state, clicked)
        merged = merge_analysis(previous=current_stage_state, patch=analysis)
        if current_stage_state and clicked is not None:
            _keep_clicked_proposals(
                merged,
                current_stage_state,
                clicked,
                inferred=inferred,
                language=turn_language(state),
            )
        # The session keeps a stale stage stale after a turn that says nothing.
        return {"analysis": merged.model_dump(mode="json"), "said_nothing": _says_nothing(state)}

    return extract_structured_state


def _keep_details_unconfirmed(
    analysis: AssistantAnalysis,
    previous: StageState,
    clicked: list[ChosenAnswer],
) -> None:
    """Keep a click that writes a field from confirming what is still open or proposed on it.

    A click answers its question, never the detail still open on its field. Nor does one that
    writes a proposed field, such as a suggested answer adding an item, confirm the rest of the
    proposal: only one that leaves the value as stored, or makes it the option chosen, may.

    Args:
        analysis (AssistantAnalysis): Turn analysis, with the chosen answers written; updated in
            place.
        previous (StageState): Stored stage.
        clicked (list[ChosenAnswer]): Options chosen.
    """
    chosen = {
        (name, statement_key(item.option)) for item in clicked for name in _clicked_fields([item], previous)
    }

    def confirms(name: str) -> bool:
        if not is_proposed(previous.partial_fields[name]):
            # A click never settles the detail still open on a field: it is asked again.
            return False
        value = getattr(analysis.extracted_fields, name, None)
        if value is None or _same_value(value, getattr(previous.extracted_fields, name, None)):
            return True
        texts = value if isinstance(value, list) else [value]
        return len(texts) == 1 and isinstance(texts[0], str) and (name, statement_key(texts[0])) in chosen

    analysis.confirmed_fields = [
        name for name in analysis.confirmed_fields if name not in previous.partial_fields or confirms(name)
    ]


def _keep_clicked_proposals(
    merged: AssistantAnalysis,
    previous: StageState,
    clicked: list[ChosenAnswer],
    *,
    inferred: set[str],
    language: Language,
) -> None:
    """Settle the proposals of a turn of clicks alone: what the clicks replaced, nothing else.

    Args:
        merged (AssistantAnalysis): Merged turn analysis; updated in place.
        previous (StageState): Stored stage.
        clicked (list[ChosenAnswer]): Options chosen.
        inferred (set[str]): Fields the model filled though no click answered them.
        language (Language): Language of the turn.
    """
    # A text field a suggested answer was clicked for was replaced by that choice: it now
    # holds another text, however the model worded it, or the text chosen. "No" replaces
    # nothing, nor does an answer for another field or one that left the text as it was
    # (up to case, spacing and final punctuation).
    texts = {
        name
        for item in clicked
        if is_suggested(item, previous.question_help)
        for name in _clicked_fields([item], previous)
        if isinstance(text := getattr(merged.extracted_fields, name, None), str)
        and (
            statement_key(text) == statement_key(item.option)
            or statement_key(text) != statement_key(getattr(previous.extracted_fields, name, None) or "")
        )
    }
    if _settles_conflict(clicked, previous):
        # Choosing one of the conflicting statements settles the proposed text it changes.
        texts |= {
            name
            for name in proposed_fields(previous.partial_fields)
            if isinstance(text := getattr(merged.extracted_fields, name, None), str)
            and not _same_value(text, getattr(previous.extracted_fields, name, None))
        }
    _keep_proposed(merged, previous, replaced=texts)
    # A click answers its own question only: what was still open on a confirmed proposal stays,
    # as does what is open on a field no click answers and the turn left as it was.
    # A gap the analysis found on such a field is added to what was open on it, never in its place.
    answered = {item.field: item.reason for item in merged.partial_fields}
    open_details = {
        name: _with_detail(reason, answered.get(name))
        for name, reason in previous.partial_fields.items()
        if name not in merged.confirmed_fields
        and not is_proposed(reason)
        and _keeps_value(
            getattr(merged.extracted_fields, name, None),
            getattr(previous.extracted_fields, name, None),
        )
    } | {
        name: detail
        for name in merged.confirmed_fields
        if (detail := proposal_detail(previous.partial_fields.get(name)))
    }
    merged.partial_fields = [
        *(item for item in merged.partial_fields if item.field not in open_details),
        *(PartialField(field=name, reason=detail) for name, detail in open_details.items()),
    ]
    # What the model drew for a field the user never answered is only a proposal; what it left
    # open on it, such as a figure to set, stays in the reason.
    reasons = {item.field: item.reason for item in merged.partial_fields}
    merged.partial_fields = [
        *(item for item in merged.partial_fields if item.field not in inferred),
        *(
            PartialField(field=name, reason=proposed_reason(language, reasons.get(name)))
            for name in sorted(inferred)
            if concrete(getattr(merged.extracted_fields, name, None))
        ),
    ]


def _keep_unclicked(
    analysis: AssistantAnalysis,
    previous: StageState,
    clicked: list[ChosenAnswer],
) -> set[str]:
    """Keep what a turn of clicks alone did not answer as it was stored.

    Clicks answer the clicked questions only. The model can neither settle nor restate another
    stored question, nor ask it again under another id (on the same field, in its shown or first
    wording). It confirms only the fields the clicks answer: the confirmation of every proposal is
    added by its own click (`confirms_proposals`). A proposal no click answers keeps its items and
    is never emptied. A field no click answers that the model fills from nothing is drawn, not
    said: it carries no fact and the caller keeps it as a proposal. The conflicting statements stay
    unless a click names the correct one.

    Args:
        analysis (AssistantAnalysis): Turn analysis; updated in place.
        previous (StageState): Stored stage.
        clicked (list[ChosenAnswer]): Options chosen.

    Returns:
        set[str]: Fields the model filled though no click answered them, to keep as proposals.
    """
    ids = {item.question_id for item in clicked}
    fields = _clicked_fields(clicked, previous)
    first = {item.question_id: item.asked for item in previous.question_help}
    # A question stored without a field may have one through the help given on it.
    helped = {item.question_id: item.field for item in previous.question_help}
    others = [q for q in previous.open_questions if q.id not in ids]
    # Nor ask again a question a click just answered.
    asked = {
        (field, statement_key(text))
        for q in previous.open_questions
        for field in {q.field, helped.get(q.id)}
        for text in (q.question, first.get(q.id, q.question))
    }
    analysis.resolved_question_ids = [
        item for item in analysis.resolved_question_ids if item not in {q.id for q in others}
    ]
    analysis.resolved_item_ids = [
        item for item in analysis.resolved_item_ids if item not in {q.id for q in others}
    ]
    analysis.open_questions = [
        item
        for item in analysis.open_questions
        if item.id not in {q.id for q in others} and (item.field, statement_key(item.question)) not in asked
    ]
    analysis.confirmed_fields = [name for name in analysis.confirmed_fields if name in fields]
    # Items of a proposed collection no click answers stay as stored: only a click on it may drop,
    # change or add one, as a conflict choice the items the conflicting statements are about.
    kept = _keep_proposed_items(
        analysis,
        previous,
        (proposed_fields(previous.partial_fields) - fields) & set(MERGED_COLLECTIONS),
        conflict=_settles_conflict(clicked, previous),
    )
    # An item kept under an id another stored item shares cannot go: the conflict stays open.
    blocked = bool(set(analysis.resolved_item_ids) & kept & _shared_ids(previous))
    analysis.resolved_item_ids = [item for item in analysis.resolved_item_ids if item not in kept]
    # Nor can it empty a proposal no click answers.
    emptied = {
        name
        for name in proposed_fields(previous.partial_fields) - fields
        if concrete(getattr(previous.extracted_fields, name, None))
        and not concrete(getattr(analysis.extracted_fields, name, None))
    }
    # Nor fill a field the user never answered: that would invent it, unless a click may write it
    # (`_beyond_fields`), as adding MVP items to the capabilities writes the capabilities.
    names = type(analysis.extracted_fields).model_fields
    beyond = _beyond_fields(clicked, previous)
    invented = set()
    if beyond is not None:
        invented = {
            name
            for name in set(names) - fields - beyond
            if not concrete(getattr(previous.extracted_fields, name, None))
            and concrete(getattr(analysis.extracted_fields, name, None))
        }
        _keep_unwritten(analysis, previous, set(names) - fields - beyond)
    if not clicked:
        # A turn that says nothing proposes, states, asks and settles nothing either.
        emptied |= invented
        invented = set()
        _say_nothing(analysis, previous)
    analysis.extracted_fields = analysis.extracted_fields.model_copy(update=dict.fromkeys(emptied))
    analysis.facts = [fact for fact in analysis.facts if fact.bound_to(names).field not in invented]
    if not _settles_conflict(clicked, previous) or blocked:
        analysis.contradictions = list(dict.fromkeys([*previous.contradictions, *analysis.contradictions]))
    return invented


def _say_nothing(analysis: AssistantAnalysis, previous: StageState) -> None:
    """Leave the stage as stored after a turn that says nothing, whatever the analysis returns.

    Args:
        analysis (AssistantAnalysis): Turn analysis; updated in place.
        previous (StageState): Stored stage.
    """
    for name in (
        "facts",
        "assumptions",
        "decisions",
        "risks",
        "open_questions",
        "partial_fields",
        "clarifications",
    ):
        setattr(analysis, name, [])
    analysis.resolved_item_ids = []
    analysis.resolved_question_ids = []
    analysis.confirmed_fields = []
    analysis.contradictions = list(previous.contradictions)
    analysis.uncertainties = list(previous.uncertainties)
    analysis.summary = previous.summary
    # No field is written, even one holding a placeholder such as `TBD`.
    analysis.extracted_fields = type(analysis.extracted_fields)()


def _confirm_proposals(
    analysis: AssistantAnalysis,
    previous: StageState,
    clicked: list[ChosenAnswer] | None,
) -> None:
    """Confirm every proposal, as the user did, each as it was shown in a turn of clicks alone.

    Args:
        analysis (AssistantAnalysis): Turn analysis; updated in place.
        previous (StageState): Stored stage.
        clicked (list[ChosenAnswer] | None): Options of a turn of clicks alone, else None.
    """
    analysis.confirmed_fields.extend(proposed_fields(previous.partial_fields))
    if clicked is not None:
        _confirm_as_shown(analysis, previous, clicked)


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
    clicked: list[ChosenAnswer],
) -> None:
    """Answer the proposal question with the confirmation typed alone, as its click would.

    Args:
        analysis (AssistantAnalysis): Turn analysis; updated in place.
        values (dict[str, ChosenAnswer]): Options chosen by question id; updated in place.
        clicked (list[ChosenAnswer]): Options of the turn, the typed confirmation among them.
    """
    for item in clicked:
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


def _keep_unwritten(analysis: AssistantAnalysis, previous: StageState, unwritten: set[str]) -> None:
    """Keep as stored each field with a value that no click of the turn may write.

    Removing items from the MVP writes the MVP scope, not the capabilities: whatever the analysis
    returns for them, they stay as they were, with what was stated of them.

    Args:
        analysis (AssistantAnalysis): Turn analysis; updated in place.
        previous (StageState): Stored stage.
        unwritten (set[str]): Fields no click answers or writes.
    """
    kept = {
        name
        for name in unwritten
        if concrete(getattr(previous.extracted_fields, name, None))
        # Even a text written otherwise, such as without its final period, is a change to merge.
        and getattr(analysis.extracted_fields, name, None) is not None
    }
    analysis.extracted_fields = analysis.extracted_fields.model_copy(update=dict.fromkeys(kept))
    names = type(analysis.extracted_fields).model_fields
    # Nor does the turn state anything of them, even a stored fact on them it rebinds elsewhere.
    stored = {fact.id for fact in previous.facts if fact.bound_to(names).field in unwritten}
    analysis.facts = [
        fact
        for fact in analysis.facts
        if fact.bound_to(names).field not in unwritten and fact.id not in stored
    ]
    # Nor drops an item of them, or a stored fact on them.
    items = {
        item["id"]
        for name in unwritten & set(MERGED_COLLECTIONS)
        for item in previous.extracted_fields.model_dump(mode="json").get(name) or []
    } | stored
    analysis.resolved_item_ids = [item for item in analysis.resolved_item_ids if item not in items]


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


def _keeps_value(new: object, stored: object) -> bool:
    """Tell whether a field still holds its stored value: the same, or a list it only added to.

    Args:
        new (object): Value of the field after the turn.
        stored (object): Stored value of the field.

    Returns:
        bool: True when nothing stored was replaced or removed.
    """
    if isinstance(new, list) and isinstance(stored, list):
        # Each stored item is still there, a text up to case, spacing and final punctuation.
        held = [_value_key(item) for item in new]
        return all(_value_key(item) in held for item in stored)
    return _same_value(new, stored)


def _not_confirming(clicked: list[ChosenAnswer]) -> list[ChosenAnswer]:
    """Leave out the answer to the proposal question, known by its rule or, for an older id, its wording.

    Args:
        clicked (list[ChosenAnswer]): Options chosen.

    Returns:
        list[ChosenAnswer]: The other options.
    """
    return [item for item in clicked if not is_proposal_question(item.question_id, item.asked)]


def _beyond_fields(
    clicked: list[ChosenAnswer],
    previous: StageState,
    *,
    conflicts: bool = True,
) -> set[str] | None:
    """Tell the fields clicks may write beyond the fields of their questions.

    The action of a rule question writes the fields of its rule, such as the capabilities for
    adding MVP items to them; choosing a conflicting statement, however it is offered (a
    suggested statement, an older question), or answering a question on no
    field, which may be about several, may write any. A gate question on no field, even under an
    older id, is about its rule, and confirming every proposal writes nothing.

    Args:
        clicked (list[ChosenAnswer]): Options chosen.
        previous (StageState): Stored stage, its questions and the help given on them.
        conflicts (bool): Whether a conflicting statement chosen counts; confirming the values
            shown says more of them than a conflict choice.

    Returns:
        set[str] | None: Fields written beyond, or None for any field.
    """
    beyond: set[str] = set()
    for item in _not_confirming(clicked):
        if _settles_conflict([item], previous):
            if conflicts:
                return None
            continue
        written = action_fields(item)
        if written is None or (
            not item.question_id.startswith(GATE_ID_PREFIX) and not _clicked_fields([item], previous)
        ):
            return None
        beyond |= written
    return beyond


def _conflict_changed(analysis: AssistantAnalysis, previous: StageState) -> set[str]:
    """Tell the fields the turn changed that the conflicting statements are about.

    A text is about a conflict when its stored or new text is part of a conflicting statement, a
    list when a text of an item the turn added, removed or resolved is; any other value the turn
    changed may be.

    Args:
        analysis (AssistantAnalysis): Turn analysis.
        previous (StageState): Stored stage, with its conflicting statements.

    Returns:
        set[str]: Fields the conflict choice may have changed.
    """
    keys = [statement_key(text) for text in previous.contradictions]
    old = previous.extracted_fields.model_dump(mode="json")
    new = analysis.extracted_fields.model_dump(mode="json")
    resolved = set(analysis.resolved_item_ids)
    changed = set()
    for name in type(analysis.extracted_fields).model_fields:
        value, stored = new.get(name), old.get(name)
        before = stored if isinstance(stored, list) else []
        gone = [item for item in before if isinstance(item, dict) and item.get("id") in resolved]
        if (value is None or _same_value(value, stored)) and not gone:
            continue
        if not isinstance(value, (str, list, type(None))):
            changed.add(name)
            continue
        if isinstance(value, str):
            texts = [value, str(stored or "")]
        else:
            # A list is about it through the items the turn added, removed or resolved.
            after = value if isinstance(value, list) else before
            items = [item for item in after if item not in before] + [
                item for item in before if item not in after
            ]
            texts = [text for item in [*items, *gone] for text in _item_texts(item)]
        if _about_conflict(texts, keys):
            changed.add(name)
    return changed


def _about_conflict(texts: list[str], keys: list[str]) -> bool:
    """Tell whether a text is part of a conflicting statement.

    Args:
        texts (list[str]): Texts of a value.
        keys (list[str]): Keys of the conflicting statements (`statement_key`).

    Returns:
        bool: True when a text is part of one of them.
    """
    return any((key_text := statement_key(text)) and key_text in key for text in texts for key in keys)


def _keep_proposed_items(
    analysis: AssistantAnalysis,
    previous: StageState,
    names: set[str],
    *,
    conflict: bool,
) -> set[str]:
    """Keep the items of proposed collections as stored, but those a conflict choice is about.

    An item a conflicting statement mentions, in its stored or its new text, may change, go or
    come with the choice; any other stays as stored and no other is added.

    Args:
        analysis (AssistantAnalysis): Turn analysis; updated in place.
        previous (StageState): Stored stage, with its conflicting statements.
        names (set[str]): Proposed collections no click answers.
        conflict (bool): Whether a click of the turn settles the conflict.

    Returns:
        set[str]: Ids of the stored items kept as stored.
    """
    keys = [statement_key(text) for text in previous.contradictions] if conflict else []

    def about(item: BaseModel) -> bool:
        return bool(keys) and _about_conflict(_item_texts(item.model_dump(mode="json")), keys)

    kept: set[str] = set()
    update = {}
    seen: list[tuple[str, list[BaseModel], list[BaseModel], list[BaseModel]]] = []
    for name in names:
        stored = {item.id: item for item in getattr(previous.extracted_fields, name, None) or []}
        value = getattr(analysis.extracted_fields, name, None)
        new = {item.id: item for item in value or []}
        # Each collection keeps its own items: another one may hold the same id.
        here = {
            key for key, item in stored.items() if not about(item) and not (key in new and about(new[key]))
        }
        kept |= here
        if isinstance(value, list):
            update[name] = [
                stored[item.id] if item.id in here else item
                for item in value
                if item.id in stored or about(item)
            ]
        seen.append((name, list(stored.values()), list(value or []), update.get(name, [])))
    # An id kept anywhere is not resolved: the caller keeps the conflict open instead.
    gone, stored_gone = _gone_texts(
        seen,
        _other_items(analysis, previous, names),
        set(analysis.resolved_item_ids) - kept,
    )
    analysis.extracted_fields = analysis.extracted_fields.model_copy(update=update)
    fields = type(analysis.extracted_fields).model_fields
    analysis.resolved_item_ids = [
        *analysis.resolved_item_ids,
        *(
            fact.id
            for fact in previous.facts
            if (fact.bound_to(fields).field, statement_key(fact.statement)) in stored_gone
        ),
    ]
    analysis.facts = [
        fact
        for fact in analysis.facts
        if (fact.bound_to(fields).field, statement_key(fact.statement)) not in gone
    ]
    return kept


def _other_items(analysis: AssistantAnalysis, previous: StageState, names: set[str]) -> list[BaseModel]:
    """Give the items the merged collections not in `names` hold after the turn, resolved or not.

    Args:
        analysis (AssistantAnalysis): Turn analysis.
        previous (StageState): Stored stage.
        names (set[str]): Collections left out.

    Returns:
        list[BaseModel]: Their stored items, each under its id as the turn returns it if it does.
    """
    others = set(MERGED_COLLECTIONS) & set(type(previous.extracted_fields).model_fields) - names
    return [
        item
        for name in sorted(others)
        for item in {
            item.id: item
            for item in [
                *(getattr(previous.extracted_fields, name, None) or []),
                *(getattr(analysis.extracted_fields, name, None) or []),
            ]
        }.values()
    ]


def _gone_texts(
    seen: list[tuple[str, list[BaseModel], list[BaseModel], list[BaseModel]]],
    others: list[BaseModel],
    resolved: set[str],
) -> tuple[set[tuple[str | None, str]], set[tuple[str | None, str]]]:
    """Tell the item texts each proposed collection no longer holds after a turn of clicks.

    Args:
        seen (list[tuple[str, list[BaseModel], list[BaseModel], list[BaseModel]]]): Per
            collection, its stored items, the items the analysis returned and those the turn
            writes over the stored ones.
        others (list[BaseModel]): Items the other merged collections hold after the turn.
        resolved (set[str]): Ids the turn resolves for good.

    Returns:
        tuple[set[tuple[str | None, str]], set[tuple[str | None, str]]]: `(collection, text key)`
            pairs of any version, stored or returned, no longer held; and those of stored items
            alone. The collection is None for a text no collection holds any more.
    """

    def keys(items: list[BaseModel]) -> set[str]:
        return {statement_key(text) for item in items for text in _item_texts(item.model_dump(mode="json"))}

    gone: set[tuple[str | None, str]] = set()
    stored_gone: set[tuple[str | None, str]] = set()
    held = keys([item for item in others if getattr(item, "id", "") not in resolved])
    for name, stored, returned, updated in seen:
        # Only what the collection ends up holding still states it: a replaced version of an
        # item no longer does, nor a resolved one.
        final = {getattr(item, "id", ""): item for item in [*stored, *updated]}
        kept = keys([item for key, item in final.items() if key not in resolved])
        texts = keys([*stored, *returned]) - kept
        held |= kept
        gone |= {(name, text) for text in texts}
        stored_gone |= {(name, text) for text in keys(stored) & texts}
    # A statement naming no collection is still stated while any collection holds it.
    gone |= {(None, text) for _, text in gone if text not in held}
    stored_gone |= {(None, text) for _, text in stored_gone if text not in held}
    return gone, stored_gone


def _shared_ids(previous: StageState) -> set[str]:
    """Tell the ids several stored collection items share.

    Args:
        previous (StageState): Stored stage.

    Returns:
        set[str]: Ids held by more than one item, in one collection or across them.
    """
    ids = Counter(
        item.id
        for name in MERGED_COLLECTIONS
        for item in getattr(previous.extracted_fields, name, None) or []
    )
    return {key for key, count in ids.items() if count > 1}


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


def _confirm_as_shown(analysis: AssistantAnalysis, previous: StageState, clicked: list[ChosenAnswer]) -> None:
    """Keep each confirmed proposal as it was shown: a bare confirmation changes no value.

    A field another option of the turn answers, such as "Support" chosen for "Who else uses
    it?", takes that answer, as does a field the action of a rule question or an answer on no
    field may write;
    what the analysis stated of a field kept as shown goes.

    Args:
        analysis (AssistantAnalysis): Turn analysis; updated in place.
        previous (StageState): Stored stage.
        clicked (list[ChosenAnswer]): Options chosen this turn.
    """
    beyond = _beyond_fields(clicked, previous, conflicts=False)
    if beyond is None:
        return
    if _settles_conflict(clicked, previous):
        beyond |= _conflict_changed(analysis, previous)
    confirmed = set(analysis.confirmed_fields) - _clicked_fields(_not_confirming(clicked), previous) - beyond
    shown = {name: getattr(previous.extracted_fields, name, None) for name in confirmed}
    analysis.extracted_fields = analysis.extracted_fields.model_copy(update=shown)
    names = type(analysis.extracted_fields).model_fields
    # A stored fact on a field kept as shown stays as stored, even under its id bound elsewhere.
    stored = {fact.id for fact in previous.facts if fact.bound_to(names).field in confirmed}
    analysis.facts = [
        fact
        for fact in analysis.facts
        if fact.bound_to(names).field not in confirmed and fact.id not in stored
    ]
    kept = stored | {
        item["id"]
        for name in confirmed & set(MERGED_COLLECTIONS)
        for item in previous.extracted_fields.model_dump(mode="json").get(name) or []
    }
    analysis.resolved_item_ids = [item for item in analysis.resolved_item_ids if item not in kept]


def _keep_proposed(merged: AssistantAnalysis, previous: StageState, *, replaced: set[str]) -> None:
    """Keep to confirm the proposals a turn of clicks alone neither confirmed nor replaced.

    A click may change a proposed field, as an action adding to the capabilities or a suggested
    answer added to a proposed list; what was proposed is still not confirmed. Only a confirmation,
    or a suggested answer replacing a proposed text, settles it.

    Args:
        merged (AssistantAnalysis): Merged turn analysis; updated in place.
        previous (StageState): Stored stage.
        replaced (set[str]): Text fields the clicks answered: a text is replaced as a whole.
    """
    reasons = {item.field: item.reason for item in merged.partial_fields}
    for name in proposed_fields(previous.partial_fields) - set(merged.confirmed_fields) - replaced:
        stored, found = previous.partial_fields[name], reasons.get(name)
        # A gap the analysis found on the proposal is added to what was open on it.
        reasons[name] = _join_proposal(stored, found) if found and not is_proposed(found) else stored
    for name in replaced:
        # Choosing a text, even the proposed one, is settling it; what was still open on the
        # proposed text stays open if the text stays.
        if is_proposed(reason := reasons.get(name)):
            detail = proposal_detail(reason)
            same = statement_key(str(getattr(merged.extracted_fields, name, None) or "")) == statement_key(
                str(getattr(previous.extracted_fields, name, None) or ""),
            )
            if detail and same:
                reasons[name] = detail
            else:
                del reasons[name]
    merged.partial_fields = [PartialField(field=key, reason=value) for key, value in reasons.items()]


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
        if _says_nothing(state):
            # Nothing new to challenge: the stage is as the last analysed turn left it.
            return {}
        stage = Stage(state["current_stage"])
        previous = BrainstormSessionState.model_validate(state["session_state"]).stage_states.get(stage.value)
        analysis = AssistantAnalysis.model_validate(state["analysis"])
        challenged = await llm.challenge(stage=stage, analysis=analysis)
        if (clicked := _clicks_only(state)) and not _settles_conflict(
            clicked,
            previous or StageState(stage=stage),
        ):
            # Clicks that do not answer the conflict leave it standing, whatever the model says.
            challenged.contradictions = list(
                dict.fromkeys([*analysis.contradictions, *challenged.contradictions]),
            )
        return {"analysis": challenged.model_dump(mode="json")}

    return challenge_contradictions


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
    if _says_nothing(state):
        # Help on a question, or the proposal question copied alone, says nothing about the
        # project: the stage keeps the verdict of its last analysed turn, in the document as in
        # the transition.
        stored = session_state.get("stage_states", {}).get(stage.value, {})
        validation.stage_is_clear_enough = bool(stored.get("stage_is_clear_enough", False))
        validation.transition_decision_reason = str(
            stored.get("transition_decision_reason", validation.transition_decision_reason),
        )
    analysis.stage_is_clear_enough = validation.stage_is_clear_enough
    analysis.transition_decision_reason = validation.transition_decision_reason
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
    resolved = {
        *(item.question_id for item in answers if item.kind is AnswerKind.VALUE),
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


def make_help_node(llm: BrainstormLLM) -> TurnNode:
    """Create the node giving the open questions the help the user asked for.

    Args:
        llm (BrainstormLLM): Adapter preparing candidate answers and simpler wordings.

    Returns:
        TurnNode: Graph node applying the help kept for the stage to its open questions.
    """

    async def help_questions(state: TurnGraphState) -> dict[str, object]:
        analysis = AssistantAnalysis.model_validate(state["analysis"])
        stage = Stage(state["current_stage"])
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
        prepared = (
            {
                item.question_id: item
                for item in await llm.help_questions(
                    stage=stage,
                    requests=requests,
                    analysis=analysis,
                    language=language,
                    previous_stages=_earlier_stages(state, stage),
                )
            }
            if requests
            else {}
        )
        fresh: list[QuestionHelp] = []
        given_now: list[dict[str, str]] = []
        for request in requests:
            question = targets[request.question_id]
            known = carried.get(question.id)
            item = prepared.get(request.question_id)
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
        }

    return help_questions


def _help_reply(state: TurnGraphState, analysis: AssistantAnalysis) -> str | None:
    """Write the reply of a turn that only asked for help, given or not.

    Args:
        state (TurnGraphState): Current graph state, after the help node.
        analysis (AssistantAnalysis): Analysis carrying the questions with their help.

    Returns:
        str | None: The reply, or None when the turn holds more than help and a model writes it.
    """
    if not _only_help(state):
        return None
    given = state.get("help_given", [])
    questions = {question.id: question.question for question in analysis.open_questions}
    return help_reply(
        turn_language(state),
        [
            (AnswerKind(item["kind"]), questions[item["question_id"]])
            for item in given
            if item["question_id"] in questions
        ],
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
        composed = _help_reply(state, analysis)
        if composed is not None:
            # Only help was asked for: the server words the reply, with no model call.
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
    next_stage = stage.next_stage() if analysis.stage_is_clear_enough and not _says_nothing(state) else None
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
