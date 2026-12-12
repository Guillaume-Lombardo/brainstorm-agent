"""LangGraph node implementations."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import TYPE_CHECKING, NamedTuple, cast
from uuid import uuid4

from brainstorm_agent.core.answers import (
    AnswerKind,
    ChosenAnswer,
    apply_help,
    asks_only_help,
    assign_help,
    clean_suggestions,
    help_reply,
    helped_question,
)
from brainstorm_agent.core.elicitation import filter_defaults, selected_questions
from brainstorm_agent.core.enums import Language, OpenQuestionStatus, Stage
from brainstorm_agent.core.gate_questions import (
    GATE_ID_PREFIX,
    PROPOSAL_QUESTION,
    PROPOSED_REASON,
    SIMPLER_OPTION,
    confirms_proposals,
    gate_check,
    gate_questions,
    gate_rule,
    proposed_fields,
)
from brainstorm_agent.core.language import session_language
from brainstorm_agent.core.models import (
    AssistantAnalysis,
    AssistantTurnOutput,
    AssumptionItem,
    BrainstormSessionState,
    Clarification,
    DecisionItem,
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

if TYPE_CHECKING:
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


# Fields merged item by item, by stable identifier.
MERGED_COLLECTIONS = ("risks_by_category", "mvp_user_stories", "risk_spikes", "cross_cutting_work")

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
        if current_stage_state:
            analysis.clarifications = [
                Clarification(
                    question_id=q.id,
                    question=q.question,
                    answer=values[q.id].option if q.id in values else typed,
                )
                for q in current_stage_state.open_questions
                if q.id in analysis.resolved_question_ids and (q.id in values or typed)
            ]
        filter_defaults(analysis)
        if state.get("opening"):
            _as_proposal(analysis, turn_language(state))
        elif current_stage_state and confirms_proposals(typed, answers):
            analysis.confirmed_fields.extend(proposed_fields(current_stage_state.partial_fields))
        analysis = merge_analysis(previous=current_stage_state, patch=analysis)
        return {"analysis": analysis.model_dump(mode="json")}

    return extract_structured_state


def make_challenge_node(llm: BrainstormLLM) -> TurnNode:
    """Create the contradiction challenge node closure.

    Args:
        llm: Structured LLM adapter.

    Returns:
        TurnNode: Graph node that challenges ambiguity and contradictions.
    """

    async def challenge_contradictions(state: TurnGraphState) -> dict[str, object]:
        if _only_help(state):
            # Nothing new to challenge: the stage is as the last analysed turn left it.
            return {}
        stage = Stage(state["current_stage"])
        analysis = AssistantAnalysis.model_validate(state["analysis"])
        challenged = await llm.challenge(stage=stage, analysis=analysis)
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
    if _only_help(state):
        # Help on a question says nothing about the project: the stage keeps the verdict of its
        # last analysed turn, in the document as in the transition.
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
    # A turn that only asks for help never moves the session on, even on a stage already clear.
    next_stage = stage.next_stage() if analysis.stage_is_clear_enough and not _only_help(state) else None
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


def statement_key(statement: str) -> str:
    """Key a statement so case, spacing and final punctuation do not make it another one.

    Args:
        statement (str): Statement of a fact, an assumption or a decision.

    Returns:
        str: Key shared by the statements that say the same.
    """
    return _spelled(statement.casefold())


def _field_of(item: FactItem | AssumptionItem | DecisionItem) -> str | None:
    return item.field if isinstance(item, FactItem) else None


def distinct_facts(facts: list[FactItem]) -> list[FactItem]:
    """Keep one fact per text and field, the one bound to its field over the same words unbound.

    Args:
        facts (list[FactItem]): Facts, bound to their field where they state one.

    Returns:
        list[FactItem]: Facts without repeats.
    """
    return _distinct(facts, set(), set())


def _distinct[T: (FactItem, AssumptionItem, DecisionItem)](
    items: list[T],
    updated: set[str],
    settled: set[str],
) -> list[T]:
    kept: dict[str, list[T]] = {}
    dropped: set[str] = set()
    # One item per id first: an item listed twice is not a repeat of another one.
    items = list({item.id: item for item in items}.values())
    for item in items:
        same = kept.setdefault(statement_key(item.statement), [])
        # The same words stating two different fields are two facts.
        first = next(
            (other for other in same if _field_of(other) in {None, _field_of(item)} or not _field_of(item)),
            None,
        )
        if first is None:
            same.append(item)
        elif _field_of(item) and not _field_of(first):
            # The same fact given again with its field: keep the bound one, so a later change of
            # the field replaces it.
            dropped.add(first.id)
            same[same.index(first)] = item
        elif first.id in settled and item.id in settled:
            # Two stored items the turn left alone, such as two decisions an edit saved with
            # one wording and their own rationale, are not a repeat of the turn.
            continue
        elif item.id in updated and first.id not in updated:
            # An item the turn updated by id wins over another one with the same text.
            dropped.add(first.id)
            same[same.index(first)] = item
        else:
            dropped.add(item.id)
    return [item for item in items if item.id not in dropped]


def _drop_repeated_statements(
    analysis: AssistantAnalysis,
    updated: dict[str, set[str]],
    settled: dict[str, set[str]],
) -> AssistantAnalysis:
    # Providers give a new id to a fact they already listed, so the text identifies it. Ids are
    # per collection: a decision is not stored because a fact has its id.
    analysis.facts = _distinct(analysis.facts, updated.get("facts", set()), settled.get("facts", set()))
    analysis.assumptions = _distinct(
        analysis.assumptions,
        updated.get("assumptions", set()),
        settled.get("assumptions", set()),
    )
    analysis.decisions = _distinct(
        analysis.decisions,
        updated.get("decisions", set()),
        settled.get("decisions", set()),
    )
    return analysis


def current_facts(facts: list[FactItem], fields: Iterable[str], superseded: set[str]) -> list[FactItem]:
    """Leave out the facts stating an earlier value of their field.

    A fact states the current value of its field: a change of the field, or another fact stating
    it, replaces it. Earlier document versions keep it. A fact saved before facts named their
    field is bound to it when it has the generated form `<field>: <value>`; a field the stage does
    not have names none, whatever the statement says.

    Args:
        facts (list[FactItem]): Stored facts.
        fields (Iterable[str]): Field names of the stage contract.
        superseded (set[str]): Fields whose stored facts no longer hold.

    Returns:
        list[FactItem]: Facts still current, each bound to its field when it states one.
    """
    names = set(fields)
    kept = []
    for item in facts:
        bound = item.bound_to(names)
        if bound.field not in superseded:
            kept.append(bound)
    return kept


def without_outdated(
    facts: list[FactItem],
    previous: list[FactItem],
    fields: Iterable[str],
    changed: set[str],
    retouched: Mapping[str, Retouch] | None = None,
) -> list[FactItem]:
    """Leave out the facts that state again the old value of a changed field.

    An old fact is told by its field and its words; a fact without field by its words. Case,
    spacing and final punctuation do not tell them apart. A fact that carries what the change only
    retouched (`retouched_fields`: a recased word as written, or a text retouched only in spacing or
    punctuation) states the new value and stays; an old fact sent back as it was stays old. The same words on another field still state the new value.

    Args:
        facts (list[FactItem]): Facts a turn or an edit gives.
        previous (list[FactItem]): Facts stored before it.
        fields (Iterable[str]): Field names of the stage contract.
        changed (set[str]): Fields whose value changed.
        retouched (Mapping[str, Retouch] | None): What the change only retouched, by field.

    Returns:
        list[FactItem]: The facts given, bound to their field, without the outdated ones.
    """
    names = set(fields)
    spelled = retouched or {}
    stored = [item for item in current_facts(previous, names, set()) if item.field in changed]
    outdated = {(item.field, statement_key(item.statement)) for item in stored}
    verbatim = {(item.field, item.statement) for item in stored}
    old_fields = {item.field for item in stored}

    def states_new_value(field: str | None, statement: str) -> bool:
        retouch = spelled.get(field or "")
        if retouch is None or (field, statement) in verbatim:
            return False
        return bool(retouch.words & set(_words(statement))) or any(
            text in statement for text in retouch.texts
        )

    def states_old_value(item: FactItem) -> bool:
        candidates = old_fields if item.field is None else {item.field}
        return any(
            (field, statement_key(item.statement)) in outdated and not states_new_value(field, item.statement)
            for field in candidates
        )

    return [item for item in current_facts(facts, names, set()) if not states_old_value(item)]


def _spelled(statement: str) -> str:
    """Spell a statement without its spacing or final punctuation, its case kept.

    Args:
        statement (str): Statement of a fact.

    Returns:
        str: The statement as its words spell it.
    """
    return " ".join(statement.split()).rstrip(" .!;")


def _keep_stored_fields(
    facts: list[FactItem],
    previous: list[FactItem],
    fields: Iterable[str],
) -> list[FactItem]:
    """Give a stored fact repeated by id and words, its field left out, the field it was stored with.

    Case, spacing and final punctuation do not tell a repeat apart. The stored field, null
    included, wins over what the text would name. A field given, null included, stays as given.

    Args:
        facts (list[FactItem]): Facts a turn gives.
        previous (list[FactItem]): Facts stored before it.
        fields (Iterable[str]): Field names of the stage contract.

    Returns:
        list[FactItem]: The facts, repeats bound as stored.
    """
    names = set(fields)
    stored = {item.id: item for item in current_facts(previous, names, set())}
    kept = []
    for item in facts:
        known = stored.get(item.id)
        if (
            known is not None
            and statement_key(known.statement) == statement_key(item.statement)
            and "field" not in item.model_fields_set
        ):
            item = item.model_copy(update={"field": known.field})  # noqa: PLW2901 - Repeat bound as stored
        kept.append(item)
    return kept


def changed_fields(previous: StageFields, merged: StageFields) -> set[str]:
    """Tell the fields whose value changed, so their stored facts no longer hold.

    Fields are compared once merged and resolved, so retracting the last item of a collection
    changes it too. A collection merged by item id only changes when a stored item changed or left:
    an added item leaves the facts on the others true. Turns and edits share this rule.

    Args:
        previous (StageFields): Fields before the turn or edit.
        merged (StageFields): Fields after it.

    Returns:
        set[str]: Changed fields.
    """
    before = previous.model_dump(exclude_none=True)
    after = merged.model_dump(exclude_none=True)
    superseded: set[str] = set()
    for name in before.keys() | after.keys():
        if name in MERGED_COLLECTIONS:
            kept = {item["id"]: item for item in after.get(name, [])}
            if any(kept.get(item["id"]) != item for item in before.get(name, [])):
                superseded.add(name)
        elif before.get(name) != after.get(name):
            superseded.add(name)
    return superseded


_WORD = re.compile(r"\w+")


class Retouch(NamedTuple):
    """What a change only retouched in a field: same words, another case, spacing or stop.

    Attributes:
        words (set[str]): New words whose case changed, as written.
        texts (list[str]): New texts retouched only in spacing or punctuation.
    """

    words: set[str]
    texts: list[str]


def _words(text: str) -> list[str]:
    """Give the words of a text as written, split at quotes, apostrophes, hyphens and punctuation.

    Values and facts split alike, so an elided `d\u2019OPS` carries the word `OPS`.

    Args:
        text (str): Text of a value or a fact.

    Returns:
        list[str]: Its words, in order.
    """
    return _WORD.findall(text)


def _word_key(text: str) -> tuple[str, ...]:
    """Key a value by its words, whatever their case and the marks between them.

    Args:
        text (str): Text of a value.

    Returns:
        tuple[str, ...]: Its words, casefolded.
    """
    return tuple(word.casefold() for word in _words(text))


def retouched_fields(previous: StageFields, merged: StageFields) -> dict[str, Retouch]:
    """Tell what a change only retouched, by field.

    Args:
        previous (StageFields): Fields before the turn or edit.
        merged (StageFields): Fields after it.

    Returns:
        dict[str, Retouch]: Recased words and retouched texts of each field that has some.
    """
    before = previous.model_dump(mode="json", exclude_none=True)
    after = merged.model_dump(mode="json", exclude_none=True)
    retouched: dict[str, Retouch] = {}
    for name in before.keys() & after.keys():
        if before[name] == after[name]:
            continue
        spellings: dict[tuple[str, ...], set[str]] = {}
        for text in _texts(before[name]):
            spellings.setdefault(_word_key(text), set()).add(text)
        retouch = Retouch(words=set(), texts=[])
        for text in _texts(after[name]):
            for old in spellings.get(_word_key(text), set()) - {text}:
                recased = {new for was, new in zip(_words(old), _words(text), strict=False) if was != new}
                retouch.words.update(recased)
                if not recased:
                    retouch.texts.append(text)
        if retouch.words or retouch.texts:
            retouched[name] = retouch
    return retouched


def _texts(value: object) -> list[str]:
    """Give the texts of a JSON value.

    Args:
        value (object): Field value, as JSON.

    Returns:
        list[str]: Its non-blank texts, in order.
    """
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list):
        return [text for item in cast("list[object]", value) for text in _texts(item)]
    if isinstance(value, dict):
        return [text for item in cast("dict[str, object]", value).values() for text in _texts(item)]
    return []


def _stated_fields(facts: list[FactItem], stored: list[FactItem]) -> set[str]:
    """Name the fields a turn's facts give a new value.

    A new fact on a field replaces the stored one; on a collection merged by id it states an item.
    A stored fact repeated, or given the field it lacked, states nothing new, whatever its case,
    spacing or final punctuation.

    Args:
        facts (list[FactItem]): Facts of the turn, bound to their field.
        stored (list[FactItem]): Stored facts, bound to their field.

    Returns:
        set[str]: Fields whose stored facts the turn replaces.
    """
    known = {(item.field, statement_key(item.statement)) for item in stored}
    unbound = {statement_key(item.statement) for item in stored if item.field is None}
    return {
        item.field
        for item in facts
        if item.field
        and item.field not in MERGED_COLLECTIONS
        and (item.field, statement_key(item.statement)) not in known
        and statement_key(item.statement) not in unbound
    }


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
        return _drop_repeated_statements(patch, {}, {})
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
    unconfirmed = {
        name
        for name in proposed_fields(previous.partial_fields)
        if name in MERGED_COLLECTIONS or updates.get(name) == fields.get(name)
    }
    partial_fields = {
        **{
            key: reason
            for key, reason in previous.partial_fields.items()
            if key not in patch.confirmed_fields and (key not in updates or key in unconfirmed)
        },
        **{
            item.field: item.reason
            for item in patch.partial_fields
            if (item.field not in unconfirmed or item.field in patch.confirmed_fields)
            and item.reason not in PROPOSED_REASON.values()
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
    patch.facts = current_facts(_keep_stored_fields(patch.facts, previous.facts, names), names, set())
    stated = _stated_fields(patch.facts, current_facts(previous.facts, names, set()))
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
    return _drop_repeated_statements(patch, updated, settled)
