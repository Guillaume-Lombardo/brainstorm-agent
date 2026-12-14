"""Reconcile risk facts and coverage after the server evaluates proposed changes."""

from __future__ import annotations

from typing import TYPE_CHECKING

from brainstorm_agent.core.facts import statement_key
from brainstorm_agent.core.models import FactItem
from brainstorm_agent.core.partial_coverage import PartialStatus
from brainstorm_agent.core.quality_rules import concrete
from brainstorm_agent.services.markdown import format_field_value

if TYPE_CHECKING:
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


def _restore_risk_facts(merged: AssistantAnalysis, previous: StageState) -> None:
    """Restore stored claims and any unbound originals displaced by a rejected duplicate.

    Args:
        merged (AssistantAnalysis): Analysis with unchanged risks, updated in place.
        previous (StageState): Last committed snapshot.
    """
    fields = type(merged.extracted_fields).model_fields
    name = "risks_by_category"
    rejected_ids = {f.id for f in merged.facts if f.bound_to(fields).field == name}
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
                and (f.id in rejected_ids or statement_key(f.statement) in rejected)
            )
        )
    ]
    ids = {f.id for f in stored}
    merged.facts = [f for f in kept if f.id not in ids] + stored


def refresh_risk_facts(
    merged: AssistantAnalysis,
    previous: StageState | None,
) -> None:
    """Replace superseded claims about individual risk attributes with the updated register.

    Args:
        merged (AssistantAnalysis): Stage after applying or reverting proposed changes.
        previous (StageState | None): The last committed register and its facts.
    """
    name = "risks_by_category"
    fields = type(merged.extracted_fields).model_fields
    register = merged.extracted_fields.model_dump(mode="json").get(name) or []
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
        if fact.risk_ref or fact.bound_to(fields).field != name or statement_key(fact.statement) in stated
    ]
    if len(kept) != len(merged.facts):
        if register and not any(
            p.field == name and p.status is PartialStatus.PROPOSED for p in merged.partial_fields
        ):
            kept.append(FactItem(field=name, statement=f"{name}: {format_field_value(register)}"))
        merged.facts = kept
