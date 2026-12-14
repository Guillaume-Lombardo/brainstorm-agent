"""Rule-based validation for stage transitions."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from brainstorm_agent.core.enums import OpenQuestionStatus, Stage
from brainstorm_agent.core.models import (
    INVALIDATED,
    CoverageStatus,
    OpenQuestionItem,
    ReadinessItem,
    StageValidationResult,
)
from brainstorm_agent.core.partial_coverage import PartialCoverage, PartialStatus, proposed_fields
from brainstorm_agent.core.quality_rules import STAGE_RULES, concrete
from brainstorm_agent.core.stage_contracts import (
    PITCH_ANALYSIS_FIELDS,
    STAGE_CONTRACTS,
    STAGE_FIELD_ALIASES,
    STAGE_MODELS,
)

if TYPE_CHECKING:
    from collections.abc import Mapping


def user_pitch(transcript: list[dict[str, str]], current: str = "") -> str:
    """Collect the user's stage 0 text, excluding generated options and stale turns.

    Args:
        transcript (list[dict[str, str]]): Retained messages, with typed text on newer turns.
        current (str): Text typed this turn, before it enters the transcript.

    Returns:
        str: The user's pitch across turns.
    """
    parts = [
        item.get("typed", item.get("content", ""))
        for item in transcript
        if item.get("role") == "user" and item.get("stage") == Stage.STAGE_0_PITCH and INVALIDATED not in item
    ]
    aliases = STAGE_FIELD_ALIASES[Stage.STAGE_0_PITCH]
    pitch = []
    for text in [*parts, current]:
        # A labelled pitch replaces the previous one. Its label and analysis notes
        # are not part of the pitch. Free-form follow-ups add to it.
        label, colon, value = text.partition(":")
        name = label.strip().casefold()
        if colon and name in aliases["pitch_summary"]:
            pitch = [value.partition("\n")[0]]
        elif not colon or not any(name in names for names in aliases.values()):
            pitch.append(text)
    return " ".join(pitch)


def validate_stage(  # noqa: PLR0913 - independent gate inputs at the domain boundary
    *,
    stage: Stage,
    extracted_fields: dict[str, Any],
    open_questions: list[OpenQuestionItem],
    partial_fields: Mapping[str, PartialCoverage] | None = None,
    previous_fields: dict[str, Any] | None = None,
    contradictions: list[str] | None = None,
    pitch_text: str | None = None,
) -> StageValidationResult:
    """Evaluate field coverage and declarative readiness without trusting provider approval.

    Args:
        stage (Stage): Active stage.
        extracted_fields (dict[str, Any]): Accumulated fields.
        open_questions (list[OpenQuestionItem]): All retained questions.
        partial_fields (Mapping[str, PartialCoverage] | None): Proposed partial coverage with reasons.
        previous_fields (dict[str, Any] | None): Earlier stage field snapshots.
        contradictions (list[str] | None): Unresolved contradictory findings.
        pitch_text (str | None): User wording when the pitch field is a generated summary.

    Returns:
        StageValidationResult: Authoritative readiness checklist and decision.
    """
    partial = partial_fields or {}
    coverage = {
        name: CoverageStatus.MISSING
        if not concrete(extracted_fields.get(name))
        else (
            CoverageStatus.PARTIAL
            if (gap := partial.get(name))
            and (gap.status is PartialStatus.PROPOSED or (gap.detail or "").strip())
            else CoverageStatus.CLEAR
        )
        for name in STAGE_MODELS[stage].model_fields
    }
    required = list(STAGE_CONTRACTS[stage].required_fields)
    checks = []
    rules = STAGE_RULES[stage]
    # Until relevance is known, neither the events nor the justification can be assessed.
    if stage is Stage.STAGE_3_EVENT_STORMING and extracted_fields.get("event_storming_relevant") is None:
        rules = ()
    previous = previous_fields or {}
    rule_fields = extracted_fields
    if (
        stage is Stage.STAGE_0_PITCH
        and pitch_text is not None
        and concrete(extracted_fields.get("pitch_summary"))
    ):
        rule_fields = {**extracted_fields, "pitch_summary": pitch_text}
    for rule in rules:
        if rule.applies(extracted_fields):
            required.extend(name for name in rule.required_fields if name not in required)
        passed = rule.condition(rule_fields, previous)
        if not passed:
            affected = rule.affected(extracted_fields, previous) if rule.affected else rule.required_fields
            for name in affected:
                if coverage[name] is CoverageStatus.CLEAR:
                    coverage[name] = CoverageStatus.PARTIAL
        checks.append(
            ReadinessItem(
                id=rule.id,
                passed=passed,
                message=rule.passed_message(extracted_fields) if passed else rule.failed_message(previous),
            ),
        )
    # Later stages read optional fields too: a proposal never leaves its stage unconfirmed.
    proposed = proposed_fields(partial)
    if stage is Stage.STAGE_0_PITCH:
        proposed -= PITCH_ANALYSIS_FIELDS
    required.extend(
        name
        for name, status in coverage.items()
        if status is CoverageStatus.PARTIAL and name in proposed and name not in required
    )
    checklist = [
        ReadinessItem(
            id=f"field:{name}",
            passed=coverage[name] is CoverageStatus.CLEAR,
            message=f"Required field {name}: {coverage[name].value}"
            + (
                f" ({partial[name].reason})"
                if coverage[name] is CoverageStatus.PARTIAL and name in partial
                else ""
            ),
        )
        for name in required
    ]
    checklist.extend(checks)
    # Before the first field is filled, show real blockers but no automatic passes.
    started = any(status is not CoverageStatus.MISSING for status in coverage.values())
    general = [
        _blocking_check(stage, open_questions),
        ReadinessItem(
            id="contradictions",
            passed=not contradictions,
            message="Unresolved contradictions: " + "; ".join(contradictions)
            if contradictions
            else "No unresolved contradictions.",
        ),
    ]
    checklist.extend(item for item in general if started or not item.passed)
    return StageValidationResult(
        stage=stage,
        coverage=coverage,
        readiness=checklist,
        missing_fields=[name for name in required if coverage[name] is CoverageStatus.MISSING],
        **_verdict(checklist),
    )


def _blocking_check(stage: Stage, open_questions: list[OpenQuestionItem]) -> ReadinessItem:
    """Check that no blocking question is still open.

    Args:
        stage (Stage): Stage whose gate is being evaluated.
        open_questions (list[OpenQuestionItem]): Questions of the stage.

    Returns:
        ReadinessItem: The check, saying what holds when it passes.
    """
    blocked = any(
        q.blocking
        and q.status is OpenQuestionStatus.OPEN
        and (stage is not Stage.STAGE_0_PITCH or q.field not in PITCH_ANALYSIS_FIELDS)
        for q in open_questions
    )
    return ReadinessItem(
        id="blocking_questions",
        passed=not blocked,
        message="Blocking questions remain open." if blocked else "No blocking question remains open.",
    )


def _verdict(checklist: list[ReadinessItem]) -> dict[str, Any]:
    """Decide the stage from its checks.

    Args:
        checklist (list[ReadinessItem]): Checks of the stage.

    Returns:
        dict[str, Any]: Blocking reasons, whether the stage is clear enough and why.
    """
    reasons = [item.message for item in checklist if not item.passed]
    return {
        "blocking_reasons": reasons,
        "stage_is_clear_enough": not reasons,
        "transition_decision_reason": "; ".join(reasons)
        if reasons
        else "All coded stage requirements are satisfied and no blocking questions remain.",
    }


def with_open_questions(
    result: StageValidationResult,
    open_questions: list[OpenQuestionItem],
) -> StageValidationResult:
    """Check the blocking questions again once the stage holds every question it asks.

    The questions the server asks for the failing checks come after the checks: the check on
    blocking questions never says none is open beside them.

    Args:
        result (StageValidationResult): Checks of the stage.
        open_questions (list[OpenQuestionItem]): Every question the stage asks.

    Returns:
        StageValidationResult: The checks, the one on blocking questions read again.
    """
    checklist = [
        _blocking_check(result.stage, open_questions) if item.id == "blocking_questions" else item
        for item in result.readiness
    ]
    return result.model_copy(update={"readiness": checklist, **_verdict(checklist)})
