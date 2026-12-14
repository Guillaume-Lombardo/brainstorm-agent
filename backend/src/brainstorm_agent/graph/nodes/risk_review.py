"""Reconcile risk facts and coverage after the server evaluates proposed changes."""

from __future__ import annotations

from typing import TYPE_CHECKING

from brainstorm_agent.core.facts import statement_key
from brainstorm_agent.core.gate_questions import gate_check, rule_check
from brainstorm_agent.core.models import FactItem
from brainstorm_agent.core.partial_coverage import PartialField, PartialStatus
from brainstorm_agent.core.quality_rules import concrete
from brainstorm_agent.graph.nodes.merge import _with_detail
from brainstorm_agent.graph.nodes.turn import _clicked_fields
from brainstorm_agent.services.markdown import format_field_value

if TYPE_CHECKING:
    from brainstorm_agent.core.answers import ChosenAnswer
    from brainstorm_agent.core.models import AssistantAnalysis, StageState


def risk_review_open(merged: AssistantAnalysis, previous: StageState | None) -> bool:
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


def _confirmed_risk_gap(
    previous: StageState | None,
    merged: AssistantAnalysis,
    clicks: dict[str, ChosenAnswer],
    *,
    reviewing: bool,
) -> bool:
    """Recognize confirmation of the specific field check, never a separate rule or acknowledgement.

    Args:
        previous (StageState | None): Questions shown to the user.
        merged (AssistantAnalysis): Current analysis after applying the choices.
        clicks (dict[str, ChosenAnswer]): Matched value choices.
        reviewing (bool): Whether the turn includes a risk review.

    Returns:
        bool: Whether the user answered the register coverage check.
    """
    if not previous:
        return False
    if not reviewing:
        # Ordinary answers already went through the structured click coverage rules.
        return "risks_by_category" in _clicked_fields(list(clicks.values()), previous)
    return bool(
        "risks_by_category" in merged.confirmed_fields
        and any(
            q.id in clicks
            and q.field == "risks_by_category"
            and gate_check(q.id)
            and not rule_check(q.id, q.field)
            for q in previous.open_questions
        ),
    )


def _restore_risk_facts(merged: AssistantAnalysis, previous: StageState) -> None:
    """Restore stored claims and any unbound originals displaced by a rejected duplicate.

    Args:
        merged (AssistantAnalysis): Analysis with unchanged risks, updated in place.
        previous (StageState): Last committed snapshot.
    """
    fields = type(merged.extracted_fields).model_fields
    name = "risks_by_category"
    rejected = {statement_key(f.statement) for f in merged.facts if f.bound_to(fields).field == name}
    kept = [f for f in merged.facts if f.bound_to(fields).field != name]
    surviving = {f.id for f in kept}
    stored = [
        f
        for f in previous.facts
        if f.id not in merged.resolved_item_ids
        and (
            f.bound_to(fields).field == name
            or (
                f.id not in surviving
                and not f.bound_to(fields).field
                and statement_key(f.statement) in rejected
            )
        )
    ]
    ids = {f.id for f in stored}
    merged.facts = [f for f in kept if f.id not in ids] + stored


def refresh_risk_facts(
    merged: AssistantAnalysis,
    previous: StageState | None,
    clicks: dict[str, ChosenAnswer],
    *,
    reviewing: bool,
) -> None:
    """Replace superseded claims about individual risk attributes with the updated register.

    Args:
        merged (AssistantAnalysis): Stage after applying or reverting proposed changes.
        previous (StageState | None): The last committed register and its facts.
        clicks (dict[str, ChosenAnswer]): Matched choices on the stored questions.
        reviewing (bool): Whether the turn includes a risk review.
    """
    name = "risks_by_category"
    fields = type(merged.extracted_fields).model_fields
    register = merged.extracted_fields.model_dump(mode="json").get(name) or []
    if (
        previous
        and previous.extracted_fields == merged.extracted_fields
        and not _confirmed_risk_gap(previous, merged, clicks, reviewing=reviewing)
    ):
        # A register echo or acknowledgement does not answer a separate gap.
        gap = previous.partial_fields.get(name)
        if gap and gap.status is PartialStatus.PARTIAL:
            found = next((p for p in merged.partial_fields if p.field == name), None)
            if found:
                combined = _with_detail(gap.detail or "", found.detail)
                merged.partial_fields = [
                    p.model_copy(update={"detail": combined}) if p is found else p
                    for p in merged.partial_fields
                ]
            else:
                merged.partial_fields.append(PartialField.on(name, gap))
    if previous and previous.extracted_fields == merged.extracted_fields and previous.risks == merged.risks:
        _restore_risk_facts(merged, previous)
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
