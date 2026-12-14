"""Build a stage patch from the turn and apply its chosen answers."""

from __future__ import annotations

import re
from collections import Counter
from typing import TYPE_CHECKING

from brainstorm_agent.core.answers import (
    AnswerKind,
    ChosenAnswer,
    answer_field,
    field_answer,
    suggested_fields,
)
from brainstorm_agent.core.elicitation import filter_defaults
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.facts import statement_key
from brainstorm_agent.core.gate_questions import is_proposal_question, proposal_question_wordings
from brainstorm_agent.core.models import (
    AssistantAnalysis,
    BrainstormSessionState,
    Clarification,
    FactItem,
    RiskAnalysis,
    StageState,
)
from brainstorm_agent.core.partial_coverage import (
    PartialField,
    PartialStatus,
    proposed_fields,
)
from brainstorm_agent.core.quality_rules import concrete
from brainstorm_agent.core.risk_answers import (
    guard_risk_choices,
    preserve_risk_answers,
)
from brainstorm_agent.core.stage_contracts import PitchFields
from brainstorm_agent.graph.nodes.clicked_coverage import (
    _keep_clicked_gaps,
    _keep_clicked_proposals,
    _settle_clicked,
)
from brainstorm_agent.graph.nodes.conflicts import _distinct_statements, _kept_conflicts
from brainstorm_agent.graph.nodes.merge import merge_analysis
from brainstorm_agent.graph.nodes.turn import (
    TurnNode,
    _answered_by_click,
    _clicked_fields,
    _confirms_proposals,
    _only_help,
    _said_nothing,
    _server_applied,
    _turn_clicks,
    _typed,
    turn_language,
)
from brainstorm_agent.services.markdown import MISSING_FIELD, format_field_value

if TYPE_CHECKING:
    from brainstorm_agent.core.stage_contracts import StageFields
    from brainstorm_agent.graph.state import TurnGraphState
    from brainstorm_agent.services.llm_client import BrainstormLLM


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
    analysis.partial_fields = [
        PartialField(field=name, status=PartialStatus.PROPOSED, language=language) for name in fields
    ]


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
    values: list[ChosenAnswer],
) -> AssistantAnalysis:
    """Get the patch of the turn: from the analysis, or from the stored stage when nothing is read.

    Args:
        llm (BrainstormLLM): Structured LLM adapter.
        state (TurnGraphState): Current graph state.
        session_state (BrainstormSessionState): Stored session.
        previous (StageState | None): Stored stage, if analysed before.
        values (list[ChosenAnswer]): Business answers chosen this turn.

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
    user_message = state["user_message"]
    if stage is Stage.STAGE_0_PITCH and previous and values:
        # Give the analysis the pitch selected for this field, even when the question's wording
        # only asks for a detail. Keep competing choices in the original question-answer context.
        selected = suggested_fields(
            PitchFields(),
            previous.extracted_fields,
            values,
            previous.question_help,
            previous.open_questions,
        )
        if pitch := selected.model_dump().get("pitch_summary"):
            user_message += f"\n\nSelected pitch summary:\npitch: {pitch}"
    return await llm.analyze(
        stage=stage,
        user_message=user_message,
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
    """Keep the original wording, using field excerpts only for unambiguous multi-answer turns.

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
    resolved = [q for q in previous.open_questions if q.id in analysis.resolved_question_ids]
    written = Counter(q.field for q in resolved if q.id not in values)
    clicked_fields = _clicked_fields(list(values.values()), previous)
    result = []
    for question in resolved:
        click = values.get(question.id)
        field = question.field
        if click:
            answer = click.option
            field = answer_field(click, helps) or field
        elif said:
            answer = said
            # A generated summary is never a quote. Repeated questions on the same field
            # cannot be distinguished by the extracted field, even when it quotes one answer.
            if len(written) > 1 and written[field] == 1 and field not in clicked_fields:
                excerpt = field_answer(analysed, stored, field)
                if excerpt and "?" not in said and "\n" not in said:
                    parts = re.split(r"(?<=[.!?])\s+", said)
                    sentences = [part for part in parts if excerpt in part]
                    if len(parts) == len(written) and len(sentences) == 1:
                        answer = sentences[0].strip()
        else:
            continue
        result.append(
            Clarification(
                question_id=question.id,
                field=field,
                question=click.asked if click else asked.get(question.id, question.question),
                answer=answer,
            ),
        )
    return result


def _leave_unknown(
    analysis: AssistantAnalysis,
    previous: StageState,
    answers: list[ChosenAnswer],
) -> set[str]:
    """Prevent unrelated typed text from filling a gap explicitly left unknown.

    Args:
        analysis (AssistantAnalysis): Provider patch, updated before merging the saved state.
        previous (StageState): Questions and fields before the turn.
        answers (list[ChosenAnswer]): Choices matched against that state.

    Returns:
        set[str]: Stored questions on still empty fields, even if the provider closed them.
    """
    contract = type(previous.extracted_fields).model_fields
    unknown = [item for item in answers if item.kind is AnswerKind.UNKNOWN]
    fields = _clicked_fields(unknown, previous) & contract.keys()
    if any(is_proposal_question(item.question_id, item.asked) for item in unknown):
        fields.update(proposed_fields(previous.partial_fields) & contract.keys())
    chosen = {item.question_id for item in answers if item.kind is AnswerKind.VALUE}
    proposed = proposed_fields(previous.partial_fields)
    if "risks_by_category" in fields and isinstance(analysis, RiskAnalysis):
        analysis.risk_edits = []
    pending = {
        q.id: q.field
        for q in previous.open_questions
        if q.unknown
        and q.id not in chosen
        and q.field in contract
        and q.field != "risks_by_category"
        and (
            q.field not in analysis.confirmed_fields
            or q.field not in proposed
            or not concrete(getattr(previous.extracted_fields, q.field))
        )
        and (
            not concrete(getattr(analysis.extracted_fields, q.field))
            or getattr(analysis.extracted_fields, q.field) == getattr(previous.extracted_fields, q.field)
        )
    }
    fields.update(pending.values())
    # A register-wide unknown carries no attribute identity. A provider answer,
    # even a complete register, cannot resolve it on the user's behalf.
    pending.update({
        q.id: q.field
        for q in previous.open_questions
        if q.unknown and q.field == "risks_by_category" and q.id not in chosen
    })
    if not fields:
        return set(pending)
    if "risks_by_category" in fields:
        analysis.risks = []
    analysis.extracted_fields = analysis.extracted_fields.model_copy(update=dict.fromkeys(fields))
    analysis.facts = [fact for fact in analysis.facts if fact.bound_to(contract).field not in fields]
    analysis.partial_fields = [item for item in analysis.partial_fields if item.field not in fields]
    analysis.confirmed_fields = [name for name in analysis.confirmed_fields if name not in fields]
    analysis.open_questions = [item for item in analysis.open_questions if item.field not in fields]
    # A model may also try to retract the old value by id instead of replacing it.
    protected = {fact.id for fact in previous.facts if fact.field in fields}
    if "risks_by_category" in fields:
        protected.update(risk.id for risk in previous.risks)
    for name in fields:
        items = getattr(previous.extracted_fields, name)
        if isinstance(items, list):
            protected.update(item.id for item in items if hasattr(item, "id"))
    analysis.resolved_item_ids = [key for key in analysis.resolved_item_ids if key not in protected]
    return set(pending)


def _risk_review_open(merged: AssistantAnalysis, previous: StageState | None) -> bool:
    """Check for risk decisions still open or just answered.

    Args:
        merged (AssistantAnalysis): Result after applying the choices.
        previous (StageState | None): Last committed snapshot.

    Returns:
        bool: Whether bound facts need reconciliation.
    """
    return any(
        q.risk_choice or (q.unknown and q.field == "risks_by_category")
        for state in (previous, merged)
        if state
        for q in state.open_questions
    )


def _refresh_risk_facts(merged: AssistantAnalysis, previous: StageState | None, *, reviewing: bool) -> None:
    """Replace superseded claims about individual risk attributes with the updated register.

    Args:
        merged (AssistantAnalysis): Stage after applying or reverting proposed changes.
        previous (StageState | None): The last committed register and its facts.
        reviewing (bool): A decision is pending, answered or rejected this turn.
    """
    name = "risks_by_category"
    fields = type(merged.extracted_fields).model_fields
    register = merged.extracted_fields.model_dump(mode="json").get(name) or []
    if reviewing and previous and previous.extracted_fields == merged.extracted_fields:
        # A register echo or acknowledgement does not answer a separate gap.
        gap = previous.partial_fields.get(name)
        if (
            gap
            and gap.status is PartialStatus.PARTIAL
            and not any(p.field == name for p in merged.partial_fields)
        ):
            merged.partial_fields.append(PartialField.on(name, gap))
    if previous and previous.extracted_fields == merged.extracted_fields and previous.risks == merged.risks:
        # Keep IDs, justifications and provenance intact on proposals and refusals.
        stored = [
            fact
            for fact in previous.facts
            if fact.id not in merged.resolved_item_ids and fact.bound_to(fields).field == name
        ]
        ids = {fact.id for fact in stored}
        merged.facts = [
            fact for fact in merged.facts if fact.id not in ids and fact.bound_to(fields).field != name
        ] + stored
        return
    # Keep a statement that another risk still makes verbatim. Bound prose
    # cannot otherwise be assigned reliably to an individual attribute.
    stated = {
        statement_key(value)
        for item in register
        for key, value in item.items()
        if key != "id" and concrete(value)
    }
    kept = [
        fact
        for fact in merged.facts
        if fact.bound_to(fields).field != name or statement_key(fact.statement) in stated
    ]
    if len(kept) != len(merged.facts):
        if register and not any(
            p.field == name and p.status is PartialStatus.PROPOSED for p in merged.partial_fields
        ):
            kept.append(FactItem(field=name, statement=f"{name}: {format_field_value(register)}"))
        merged.facts = kept


def make_extract_node(llm: BrainstormLLM) -> TurnNode:
    """Create the extract node closure.

    Args:
        llm (BrainstormLLM): Structured LLM adapter.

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
        analysis = await _turn_patch(llm, state, session_state, current_stage_state, list(values.values()))
        review_risks = guard_risk_choices(analysis, current_stage_state, turn_language(state))
        unanswered = {item.question_id for item in answers if item.kind is not AnswerKind.VALUE}
        if current_stage_state:
            unanswered.update(_leave_unknown(analysis, current_stage_state, answers))
        # Help and explicit unknowns keep the original question open.
        analysis.resolved_question_ids = [
            question_id
            for question_id in dict.fromkeys([
                *analysis.resolved_question_ids,
                *_answered_by_click(values, current_stage_state),
            ])
            if question_id not in unanswered
        ]
        analysis.resolved_item_ids = [item for item in analysis.resolved_item_ids if item not in unanswered]
        analysis.open_questions = [item for item in analysis.open_questions if item.id not in unanswered]
        _guard_proposal_question(analysis, current_stage_state)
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
        elif current_stage_state and _confirms_proposals(state, answers):
            _confirm_proposals(analysis, current_stage_state)
        merged = merge_analysis(previous=current_stage_state, patch=analysis)
        if current_stage_state and _server_applied(state):
            _settle_clicked(merged, current_stage_state, analysis, values)
        elif current_stage_state and values:
            _keep_clicked_proposals(merged, current_stage_state, analysed, values)
            # Typing only the confirmation of the proposals says what its click says: nothing more.
            wrote = _turn_clicks(state) is None
            _keep_clicked_gaps(merged, current_stage_state, analysed, values, said=wrote)
        if not state.get("opening") and not _said_nothing(state):
            before = merged.extracted_fields, merged.risks
            preserve_risk_answers(
                merged,
                current_stage_state,
                said,
                choices=values,
                language=turn_language(state),
            )
            reviewing = review_risks or _risk_review_open(merged, current_stage_state)
            if reviewing or before != (merged.extracted_fields, merged.risks):
                _refresh_risk_facts(merged, current_stage_state, reviewing=reviewing)
        resolved = analysis.resolved_question_ids
        merged.contradictions = _distinct_statements([
            *_kept_conflicts(state, current_stage_state, resolved),
            *merged.contradictions,
        ])
        return {
            "analysis": merged.model_dump(mode="json", exclude={"risk_edits"}),
            "deferred_contradictions": _kept_conflicts(
                state,
                current_stage_state,
                resolved,
                merged.contradictions,
                deferred_only=True,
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


def _guard_proposal_question(analysis: AssistantAnalysis, previous: StageState | None) -> None:
    """Keep the confirmation of every proposal to the server.

    The analysis may not ask the proposal question itself, as written or as reworded on request:
    a second question worded the same way would confirm, or block, what the server proposed.
    Typing only that question is read as no click (`_turn_clicks`).

    Args:
        analysis (AssistantAnalysis): Turn analysis; updated in place.
        previous (StageState | None): Stored stage, with the simpler wordings given on request.
    """
    wordings = proposal_question_wordings(previous.question_help if previous else [])
    analysis.open_questions = [
        item for item in analysis.open_questions if item.question.strip() not in wordings
    ]


def _settle_filled(
    analysis: AssistantAnalysis,
    analysed: StageFields,
    previous: StageState,
    answered: set[str],
) -> None:
    """Treat a field a chosen suggested answer filled as answered, as the user gave it.

    A suggestion applied after extraction can settle a question or a gap about the empty field.
    For a pitch suggestion, keep the questions and partial coverage from extraction. Drop the
    generic missing-field message for every field filled by a suggestion. Another stored question
    on the same field stays open until it is answered. The fact states the value the user chose.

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
    settled = filled - {"pitch_summary"}
    # Stored questions on a filled field that the user did not answer; the model may restate them.
    pending = {q.id for q in previous.open_questions if q.field in settled and q.id not in answered}
    analysis.open_questions = [
        q for q in analysis.open_questions if q.field not in settled or q.id in pending
    ]
    # Only a field that was empty: what the model found missing on one holding values is about
    # those values, and stays beside what was open on it.
    empty = {name for name in settled if not concrete(getattr(previous.extracted_fields, name, None))}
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
