"""Rule-based validation for stage transitions."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from brainstorm_agent.core.check_messages import CHECK_TEXTS_EN
from brainstorm_agent.core.enums import OpenQuestionStatus, Stage
from brainstorm_agent.core.models import CoverageStatus, ReadinessItem, StageValidationResult
from brainstorm_agent.core.partial_coverage import PartialCoverage, PartialStatus, proposed_fields
from brainstorm_agent.core.quality_rules import STAGE_RULES, concrete
from brainstorm_agent.core.stage_contracts import (
    PITCH_ANALYSIS_FIELDS,
    STAGE_CONTRACTS,
    STAGE_MODELS,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from brainstorm_agent.core.quality_rules import Rule
    from brainstorm_agent.core.questions import OpenQuestionItem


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
        check = _rule_check(rule, rule_fields, previous)
        checks.append(check)
        if not check.passed:
            affected = rule.affected(extracted_fields, previous) if rule.affected else rule.required_fields
            for name in affected:
                if coverage[name] is CoverageStatus.CLEAR:
                    coverage[name] = CoverageStatus.PARTIAL
    # Later stages read optional fields too: a proposal never leaves its stage unconfirmed.
    proposed = proposed_fields(partial)
    if stage is Stage.STAGE_0_PITCH:
        proposed -= PITCH_ANALYSIS_FIELDS
    required.extend(
        name
        for name, status in coverage.items()
        if status is CoverageStatus.PARTIAL and name in proposed and name not in required
    )
    checklist = []
    for name in required:
        status = coverage[name]
        detail = partial[name].reason if status is CoverageStatus.PARTIAL and name in partial else None
        checklist.append(
            ReadinessItem(
                id=f"field:{name}",
                code=f"field.{status.value}",
                passed=status is CoverageStatus.CLEAR,
                detail=detail,
                message=f"Required field {name}: {status.value}" + (f" ({detail})" if detail else ""),
            ),
        )
    checklist.extend(checks)
    # Before the first field is filled, show real blockers but no automatic passes.
    started = any(status is not CoverageStatus.MISSING for status in coverage.values())
    general = [
        _blocking_check(stage, open_questions),
        _check(
            "contradictions",
            passed=not contradictions,
            detail="; ".join(contradictions) if contradictions else None,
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
    return _check("blocking_questions", passed=not blocked)


def _rule_check(rule: Rule, fields: dict[str, Any], previous: dict[str, Any]) -> ReadinessItem:
    """Distinguish a passing rule from a rule that did not apply.

    Args:
        rule (Rule): Business rule to evaluate.
        fields (dict[str, Any]): Values to check.
        previous (dict[str, Any]): Earlier stages referenced by this rule.

    Returns:
        ReadinessItem: Outcome with any duplicate identifiers kept separately.
    """
    if not rule.condition(fields, previous):
        duplicates = rule.duplicate_references(fields, previous)
        return _check(
            rule.id,
            passed=False,
            variant="duplicate_ids" if duplicates else None,
            detail=duplicates,
        )
    skipped = rule.not_applicable and not rule.applies(fields)
    return _check(rule.id, passed=True, variant="not_applicable" if skipped else None)


def _check(
    identifier: str,
    *,
    passed: bool,
    variant: str | None = None,
    detail: str | None = None,
) -> ReadinessItem:
    """Build the public code alongside the original English fallback.

    Args:
        identifier (str): Stable check identifier.
        passed (bool): Whether the requirement is satisfied.
        variant (str | None): More specific outcome, when needed.
        detail (str | None): Free text or references to preserve in both languages.

    Returns:
        ReadinessItem: A translatable rule or general check.
    """
    outcome = variant or ("passed" if passed else "failed")
    code = f"{identifier}.{outcome}"
    message = CHECK_TEXTS_EN[code]
    return ReadinessItem(
        id=identifier,
        code=code,
        passed=passed,
        detail=detail,
        message=f"{message}: {detail}" if detail else message,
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
        "transition_decision_reason": "; ".join(reasons) if reasons else CHECK_TEXTS_EN["stage.passed"],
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
