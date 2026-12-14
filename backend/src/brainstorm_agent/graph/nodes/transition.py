"""Run the stage readiness checks and decide whether the session can advance."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from brainstorm_agent.core.answers import AnswerKind, ChosenAnswer, answer_field
from brainstorm_agent.core.elicitation import selected_questions
from brainstorm_agent.core.enums import Stage
from brainstorm_agent.core.gate_questions import (
    GATE_ID_PREFIX,
    gate_id,
    gate_questions,
    gate_rule,
)
from brainstorm_agent.core.models import (
    AssistantAnalysis,
    AssistantTurnOutput,
    CoverageStatus,
    StageValidationResult,
)
from brainstorm_agent.core.questions import HELP_KINDS, OpenQuestionItem, QuestionHelp
from brainstorm_agent.core.stage_contracts import PITCH_ANALYSIS_FIELDS, pitch_lines
from brainstorm_agent.core.validation import validate_stage, with_open_questions
from brainstorm_agent.core.vocabulary import check_text, covered_summary
from brainstorm_agent.graph.nodes.questions import _helped
from brainstorm_agent.graph.nodes.turn import _said_nothing, _server_applied, _typed, turn_language

if TYPE_CHECKING:
    from brainstorm_agent.graph.state import TurnGraphState


def _sentence(text: str) -> str:
    """End a check with a full stop, as the summary reads it among other sentences.

    Args:
        text (str): Check in the session language.

    Returns:
        str: The check, ending with a full stop.
    """
    return text if text.endswith((".", "!", "?")) else f"{text}."


# Standalone requests for help still reach the assistant for a reply. Match the
# whole line so a concrete explanation after an introduction counts.
_PITCH_HELP = re.compile(
    r"(?:(?:can|could|would) you (?:give|show) me (?:an example|some examples)"
    r"|(?:peux-tu|pouvez-vous) me donner (?:un exemple|des exemples)"
    r"|(?:i want to|help me) (?:clarify|explain) my (?:project )?(?:pitch|idea|project)"
    r"|(?:je veux|je voudrais|aide-moi à) (?:préciser|clarifier|expliquer) "
    r"(?:mon pitch|mon projet|mon idée|l['\u2019]idée de mon projet))\s*[?.!]?",
    re.IGNORECASE,
)


def _turn_pitch(state: TurnGraphState) -> str:
    """Collect what the user typed, commented or selected for the pitch.

    Args:
        state (TurnGraphState): Current graph state.

    Returns:
        str: Pitch text without server context, help requests or analysis.
    """
    stored = state["session_state"].get("stage_states", {}).get(Stage.STAGE_0_PITCH, {})
    basis = stored.get("user_pitch")
    if basis is None:
        basis = stored.get("extracted_fields", {}).get("pitch_summary") or ""
    if _said_nothing(state):
        return basis
    parts = [basis] if basis else []
    typed = "" if state.get("quiet_text") else _typed(state)
    for text in (typed, state.get("comment_text", "")):
        for field, value in pitch_lines(text):
            if value in HELP_KINDS or _PITCH_HELP.fullmatch(value):
                continue
            if field == "pitch_summary":
                parts = [value]
            elif field is None:
                parts.append(value)
    helps = [QuestionHelp.model_validate(item) for item in stored.get("question_help", [])]
    for item in state.get("answers", []):
        answer = ChosenAnswer.model_validate(item)
        if answer.kind is AnswerKind.VALUE and answer_field(answer, helps) == "pitch_summary":
            parts.append(answer.option)
    return " ".join(parts)


def apply_stage_rules(state: TurnGraphState, *, pitch_text: str | None = None) -> dict[str, object]:
    """Apply deterministic stage validation rules.

    Args:
        state (TurnGraphState): Current graph state.
        pitch_text (str | None): Pitch wording retained or replaced by a direct edit.

    Returns:
        dict[str, object]: Validation payload update.
    """
    stage = Stage(state["current_stage"])
    analysis = AssistantAnalysis.model_validate(state["analysis"])
    derived = PITCH_ANALYSIS_FIELDS if stage is Stage.STAGE_0_PITCH else frozenset()
    analysis.open_questions = [
        q for q in analysis.open_questions if not q.id.startswith(GATE_ID_PREFIX) and q.field not in derived
    ]
    partial_fields = {item.field: item for item in analysis.partial_fields}
    stage_states = state["session_state"].get("stage_states", {})
    ordered = Stage.ordered()
    # Only earlier stages that still hold ground the rules, as they ground the analysis
    # (`earlier_stage_states`): a later or stale stage no longer says what the project is.
    previous_fields = {
        item.value: stage_states[item.value]["extracted_fields"]
        for item in ordered[: ordered.index(stage)]
        if item.value in stage_states and not stage_states[item.value].get("stale")
    }
    if stage is Stage.STAGE_0_PITCH and pitch_text is None:
        pitch_text = _turn_pitch(state)
    validation = validate_stage(
        pitch_text=pitch_text,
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
    confirmation = [q for q in questions if gate_rule(q.id) == gate_rule(gate_id("proposal"))]
    others = [q for q in questions if q not in confirmation]
    analysis.open_questions = [*confirmation, *analysis.open_questions, *others]
    validation = with_open_questions(validation, analysis.open_questions)
    if _said_nothing(state):
        # Help on a question, or the proposal question copied alone, says nothing about the
        # project: the stage keeps the verdict of its last analysed turn, in the document as in
        # the transition.
        stored = stage_states.get(stage.value, {})
        # A stage stored before its checks were kept is checked again now: a check failing today
        # is never shown beside a stored "clear enough" it contradicts.
        contradicted = stored.get("stage_is_clear_enough") and not validation.stage_is_clear_enough
        obsolete = any(item.get("field") in derived for item in stored.get("open_questions", [])) or any(
            item["id"].removeprefix("field:") in derived for item in stored.get("readiness", [])
        )
        if not obsolete and (stored.get("readiness") or not contradicted):
            validation.stage_is_clear_enough = bool(stored.get("stage_is_clear_enough", False))
            validation.transition_decision_reason = str(
                stored.get("transition_decision_reason", validation.transition_decision_reason),
            )
        if stored.get("readiness") and not obsolete:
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
        "user_pitch": pitch_text,
    }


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
