"""Reconcile evidence and coverage by risk identity after a turn or manual edit."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from brainstorm_agent.core.enums import Language
from brainstorm_agent.core.facts import statement_key
from brainstorm_agent.core.gate_questions import gate_check, rule_check
from brainstorm_agent.core.partial_coverage import PartialCoverage, PartialField, PartialStatus
from brainstorm_agent.core.quality_rules import concrete
from brainstorm_agent.core.questions import QUESTION_TEXT_LIMIT, RiskAttribute, clipped
from brainstorm_agent.core.risk_answers import RISK_ATTRIBUTE_FR, _register, risk_snapshot

if TYPE_CHECKING:
    from brainstorm_agent.core.answers import ChosenAnswer
    from brainstorm_agent.core.models import AssistantAnalysis, FactItem, StageState
    from brainstorm_agent.core.questions import OpenQuestionItem, RiskGap

REGISTER = "risks_by_category"


def register_detail(stored: str | None, incoming: str | None) -> str:
    """Combine unassigned reasons by whole line, keeping distinct risk IDs.

    Args:
        stored (str | None): Previously recorded reasons.
        incoming (str | None): Reasons returned this turn.

    Returns:
        str: Distinct nonempty reasons in their original order.
    """
    lines = (stored or "").splitlines() + (incoming or "").splitlines()
    return "\n".join(dict.fromkeys(line.strip() for line in lines if line.strip()))


def confirmations(coverage: PartialCoverage, language: Language) -> dict[str, RiskGap | None]:
    """Build choices for the exact unresolved reasons, without authorizing clipped labels.

    Args:
        coverage (PartialCoverage): Outstanding gaps.
        language (Language): Session language.

    Returns:
        dict[str, RiskGap | None]: Options mapped to the gap, or None for legacy detail.
    """
    prefix = "Résolu" if language is Language.FR else "Resolved"
    options: dict[str, RiskGap | None] = {}
    if coverage.detail and coverage.detail.strip() and coverage.status is PartialStatus.PARTIAL:
        label = "Registre" if language is Language.FR else "Register"
        options[f"{prefix} · {label} · {coverage.detail.strip()}"] = None
    for gap in coverage.risk_gaps:
        attribute = RISK_ATTRIBUTE_FR[gap.attribute] if language is Language.FR else gap.attribute.value
        options[f"{prefix} · {gap.risk_id} · {attribute} · {gap.reason}"] = gap
    # Long details remain visible in the document. Number their controls within
    # this exact gate instead of silently omitting the only way to settle them.
    return {
        label
        if len(label) <= QUESTION_TEXT_LIMIT
        else f"{prefix} · #{index} · {clipped(label, QUESTION_TEXT_LIMIT - 40)}": gap
        for index, (label, gap) in enumerate(options.items(), 1)
    }


def _withdrawn(before: StageState, after: StageState | AssistantAnalysis) -> set[str]:
    """Find retired IDs, including risks that existed only in the summary.

    Args:
        before (StageState): Previous stage.
        after (StageState | AssistantAnalysis): Updated risk lists.

    Returns:
        set[str]: IDs withdrawn from the register or from both views.
    """
    prior = {r.id for r in _register(before)}
    current = {r.id for r in _register(after)}
    summaries = {r.id for r in before.risks} - {r.id for r in after.risks}
    return (prior | summaries) - current


def retained_gaps(before: StageState, after: StageState | AssistantAnalysis) -> list[RiskGap]:
    """Keep gaps until their attribute changes to a concrete value or the risk is withdrawn.

    Args:
        before (StageState): Stored state.
        after (StageState | AssistantAnalysis): Authoritative result after choices.

    Returns:
        list[RiskGap]: Outstanding scoped gaps, including ambiguous targets.
    """
    coverage = before.partial_fields.get(REGISTER)
    if not coverage or not coverage.risk_gaps:
        return []
    settled = settled_attributes(before, after)
    return [gap for gap in coverage.risk_gaps if (gap.risk_id, gap.attribute) not in settled]


def settled_attributes(
    before: StageState,
    after: StageState | AssistantAnalysis,
) -> set[tuple[str, RiskAttribute]]:
    """Identify withdrawn risks and attributes changed to concrete values.

    Args:
        before (StageState): Stored state.
        after (StageState | AssistantAnalysis): Updated risk lists.

    Returns:
        set[tuple[str, RiskAttribute]]: References an edit can settle.
    """
    old, new = risk_snapshot(before), risk_snapshot(after)
    settled = {(key, attr) for key in _withdrawn(before, after) for attr in RiskAttribute}
    settled.update(key for key in old.keys() & new.keys() if concrete(new[key]) and new[key] != old[key])
    return settled


def scoped_facts(state: StageState | AssistantAnalysis, candidates: list[FactItem]) -> list[FactItem]:
    """Retain facts only if their stated value matches the unique final attribute.

    Args:
        state (StageState | AssistantAnalysis): Final risk values.
        candidates (list[FactItem]): Stored facts followed by new evidence.

    Returns:
        list[FactItem]: One copy per statement and reference, with stable IDs.
    """
    values = risk_snapshot(state)
    facts = {}
    for item in candidates:
        ref = item.risk_ref
        if (
            ref
            and item.field == REGISTER
            and concrete(ref.value)
            and values.get((ref.risk_id, ref.attribute)) == ref.value
        ):
            facts.setdefault((ref, statement_key(item.statement)), item)
    return list(facts.values())


@dataclass
class RiskProvenance:
    """Evidence captured before the generic, field-level merge."""

    facts: list[FactItem]
    gaps: list[RiskGap]

    @classmethod
    def capture(cls, patch: AssistantAnalysis) -> RiskProvenance:
        """Separate typed evidence before deduplication by statement or field.

        Args:
            patch (AssistantAnalysis): Incoming analysis, modified in place.

        Returns:
            RiskProvenance: Evidence to validate after the choice protocol.
        """
        # Misplaced references must not affect ordinary facts or queued answers.
        has_register = REGISTER in type(patch.extracted_fields).model_fields
        for item in [*patch.facts, *patch.open_questions]:
            if item.field != REGISTER or not has_register:
                item.risk_ref = None
        facts = [f for f in patch.facts if f.risk_ref]
        patch.facts = [f for f in patch.facts if not f.risk_ref]
        gaps = [g for p in patch.partial_fields if p.field == REGISTER for g in p.risk_gaps]
        patch.partial_fields = [p for p in patch.partial_fields if not p.risk_gaps or p.detail]
        return cls(facts, gaps)

    def apply(
        self,
        previous: StageState | None,
        merged: AssistantAnalysis,
        confirmed: set[RiskGap | None],
    ) -> None:
        """Apply validated references and carry unrelated decisions across turns.

        Args:
            previous (StageState | None): Last persisted snapshot.
            merged (AssistantAnalysis): Final result, modified in place.
            confirmed (set[RiskGap | None]): Explicitly settled coverage options.
        """
        if REGISTER not in type(merged.extracted_fields).model_fields:
            return
        field = next((p for p in merged.partial_fields if p.field == REGISTER), PartialField(field=REGISTER))
        if field.status is PartialStatus.PROPOSED:
            self.facts.clear()
        removed = _withdrawn(previous, merged) if previous else set()
        self._apply_facts(previous, merged, removed)

        gaps = retained_gaps(previous, merged) if previous else []
        old = previous.partial_fields.get(REGISTER) if previous else None
        # A provider echo of the old question cannot reopen a settled decision.
        active = {r.id for r in [*merged.risks, *_register(merged)]} - removed
        incoming = [g for g in self.gaps if g.risk_id in active and (not old or g not in old.risk_gaps)]
        gaps = list(dict.fromkeys(g for g in [*gaps, *incoming] if g not in confirmed))
        detail = (field.detail or "").strip() or None
        if old and old.detail and old.detail.strip():
            if None in confirmed:
                if detail == old.detail.strip():
                    detail = None
            else:
                detail = register_detail(old.detail, detail)
        merged.partial_fields = [p for p in merged.partial_fields if p.field != REGISTER]
        if gaps or detail or field.status is PartialStatus.PROPOSED:
            merged.partial_fields.append(field.model_copy(update={"risk_gaps": gaps, "detail": detail}))

    def _apply_facts(
        self,
        previous: StageState | None,
        merged: AssistantAnalysis,
        removed: set[str],
    ) -> None:
        """Reserve surviving evidence IDs before accepting revised explanations.

        Args:
            previous (StageState | None): Stored facts and their original references.
            merged (AssistantAnalysis): Result with authoritative attribute values.
            removed (set[str]): Risk IDs retired this turn.
        """
        stored = (
            [f for f in previous.facts if f.risk_ref and f.id not in merged.resolved_item_ids]
            if previous
            else []
        )
        ids = {f.id for f in stored}
        kept = [f for f in merged.facts if not f.risk_ref and f.id not in ids]
        prior_refs = {f.id: f.risk_ref for f in stored}
        stored = scoped_facts(merged, stored)
        reserved = {f.id for f in stored} | {f.id for f in kept} | set(merged.resolved_item_ids)
        seen = {(f.risk_ref, statement_key(f.statement)) for f in stored}
        values = risk_snapshot(merged)
        for fact in self.facts:
            ref = fact.risk_ref
            prior = prior_refs.get(fact.id)
            if (
                not ref
                or ref.risk_id in removed
                or values.get((ref.risk_id, ref.attribute)) != ref.value
                or not concrete(ref.value)
            ):
                continue
            if prior and (prior.risk_id, prior.attribute) != (ref.risk_id, ref.attribute):
                continue
            identity = (ref, statement_key(fact.statement))
            if fact.id not in reserved and identity not in seen:
                stored.append(fact)
                seen.add(identity)
                reserved.add(fact.id)
        merged.facts = kept + stored


def coverage_choices(
    questions: list[OpenQuestionItem],
    coverage: PartialCoverage | None,
    language: Language,
) -> None:
    """Offer one explicit action per visible coverage gap after applying help.

    Args:
        questions (list[OpenQuestionItem]): Stage questions, modified in place.
        coverage (PartialCoverage | None): Current coverage of the register.
        language (Language): Session language.
    """
    for q in questions:
        if q.field != REGISTER:
            continue
        q.options = [o for o in q.options if not o.startswith(("Resolved · ", "Résolu · "))]
        if coverage and gate_check(q.id) and not rule_check(q.id, q.field):
            q.options.extend(confirmations(coverage, language))
        if q.recommended_option not in q.options:
            q.recommended_option = None


def coverage_clicks(
    previous: StageState | None,
    clicks: dict[str, ChosenAnswer],
    merged: AssistantAnalysis | None = None,
) -> set[RiskGap | None]:
    """Match only previously displayed options for the exact field gate.

    Args:
        previous (StageState | None): Saved stage.
        clicks (dict[str, ChosenAnswer]): Matched button values.
        merged (AssistantAnalysis | None): Result of the ordinary gate answer, if already evaluated.

    Returns:
        set[RiskGap | None]: Confirmed gaps.
    """
    if not previous or not (coverage := previous.partial_fields.get(REGISTER)):
        return set()
    options = confirmations(coverage, Language.FR) | confirmations(coverage, Language.EN)
    settled: set[RiskGap | None] = set()
    for q in previous.open_questions:
        if q.field != REGISTER or not gate_check(q.id) or rule_check(q.id, q.field):
            continue
        click = clicks.get(q.id)
        if not click or click.option not in q.options:
            continue
        if click.option in options:
            settled.add(options[click.option])
        elif merged and (
            REGISTER in merged.confirmed_fields
            or (
                previous.extracted_fields != merged.extracted_fields
                and not any(p.field == REGISTER for p in merged.partial_fields)
            )
        ):
            settled.add(None)
    return settled
