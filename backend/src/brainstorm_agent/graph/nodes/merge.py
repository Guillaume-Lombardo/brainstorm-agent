"""Merge an extracted stage patch with the stored project state."""

from __future__ import annotations

from collections import Counter
from itertools import starmap
from typing import TYPE_CHECKING, Any
from uuid import uuid4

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
from brainstorm_agent.core.gate_questions import duplicate_proposal_question
from brainstorm_agent.core.partial_coverage import (
    PartialCoverage,
    PartialField,
    PartialStatus,
    proposed_fields,
)
from brainstorm_agent.core.quality_rules import concrete
from brainstorm_agent.core.risk_answers import risk_snapshot
from brainstorm_agent.core.risk_provenance import REGISTER, register_detail
from brainstorm_agent.services.markdown import format_field_value

if TYPE_CHECKING:
    from brainstorm_agent.core.models import (
        AssistantAnalysis,
        FactItem,
        StageState,
    )
    from brainstorm_agent.core.questions import OpenQuestionItem, RiskRef
    from brainstorm_agent.core.stage_contracts import StageFields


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


def _join_proposal(name: str, stored: PartialCoverage, found: str) -> PartialCoverage:
    """Add a newly found gap to a proposal's remaining detail.

    Args:
        name (str): Field under review.
        stored (PartialCoverage): Proposal waiting for confirmation.
        found (str): Gap found this turn.

    Returns:
        PartialCoverage: Proposal with the combined detail.
    """
    detail = (
        register_detail(stored.detail, found)
        if name == REGISTER
        else _with_detail(stored.detail or "", found).strip()
    )
    return stored.model_copy(update={"detail": detail})


def _by_id(items: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Group revisions without hiding duplicate ids within a single patch from the gate.

    Args:
        items (list[dict[str, Any]]): Serialized risks or backlog items.

    Returns:
        dict[str, list[dict[str, Any]]]: All entries for each id, in insertion order.
    """
    groups = {}
    for item in items:
        groups.setdefault(item["id"], []).append(item)
    return groups


def _merge_items(
    previous: list[dict[str, Any]],
    updates: list[dict[str, Any]],
    resolved: set[str],
) -> list[dict[str, Any]]:
    """Apply retractions before revisions in one risk or backlog list.

    Args:
        previous (list[dict[str, Any]]): Items held by this list.
        updates (list[dict[str, Any]]): Items sent for this list.
        resolved (set[str]): IDs to retract in this list.

    Returns:
        list[dict[str, Any]]: Items still present, including unresolved duplicates.
    """
    stored = _by_id(previous)
    for key in resolved:
        stored.pop(key, None)
    for key, group in _by_id(updates).items():
        # An ambiguous edit needs an explicit retraction and distinct replacement ids.
        if len(existing := stored.get(key, [])) <= 1:
            stored[key] = group
        else:
            existing.extend(group[len(existing) :])
    return [item for group in stored.values() for item in group]


def _merge_collections(
    fields: dict[str, Any],
    updates: dict[str, Any],
    resolved: set[str],
) -> None:
    """Apply risk and backlog revisions to the patch in place.

    Args:
        fields (dict[str, Any]): Stored non-null fields.
        updates (dict[str, Any]): Non-null fields supplied by this patch.
        resolved (set[str]): IDs to retract before applying revisions.
    """
    # An ID shared by several lists can only be retracted in lists the patch addresses.
    lists_per_id = Counter(
        key for name in MERGED_COLLECTIONS for key in {item["id"] for item in fields.get(name, [])}
    )
    unambiguous = {key for key in resolved if lists_per_id[key] == 1}
    for name in MERGED_COLLECTIONS:
        if name in fields or name in updates:
            updates[name] = _merge_items(
                fields.get(name, []),
                updates.get(name, []),
                resolved if name in updates else unambiguous,
            )


def _copy_key(question: OpenQuestionItem) -> tuple[RiskRef | None, str, bool, tuple[str, ...]]:
    """Compare wording only within the same target, requirement and offered answers.

    Args:
        question (OpenQuestionItem): Stored or incoming question.

    Returns:
        tuple[RiskRef | None, str, bool, tuple[str, ...]]: Identity of an equivalent copy.
    """
    return question.risk_ref, statement_key(question.question), question.blocking, tuple(question.options)


def _bind_question_ids(previous: StageState | None, patch: AssistantAnalysis) -> None:
    """Assign new IDs and reject attempts to retarget stored risk questions.

    Args:
        previous (StageState | None): Stored questions and original references.
        patch (AssistantAnalysis): Incoming questions to reconcile in place.
    """
    known = {q.id: q for q in previous.open_questions} if previous else {}
    # Separate collisions before merging by ID, even when the same batch
    # includes an echo of the stored question or a clean copy of the new one.
    incoming = {}
    collisions = []
    for item in patch.open_questions:
        prior = known.get(item.id)
        if (
            prior
            and REGISTER in {prior.field, item.field}
            and (prior.field != item.field or prior.risk_ref != item.risk_ref)
        ):
            if item.risk_ref and statement_key(item.question) != statement_key(prior.question):
                collisions.append(item)
        else:
            incoming[item.id] = item
    # Reserve both displayed and revised wording before accepting new copies.
    seen = {_copy_key(q) for q in known.values() if q.risk_ref}
    seen.update(_copy_key(q) for q in incoming.values() if q.id in known and q.risk_ref)
    targets = risk_snapshot(patch) if collisions else {}
    candidates = [(q, q.id in known) for q in incoming.values()]
    candidates.extend(
        (q, False) for q in collisions if q.risk_ref and (q.risk_ref.risk_id, q.risk_ref.attribute) in targets
    )
    bound = []
    for item, existing in candidates:
        if existing:
            bound.append(item)
            continue
        ref = item.risk_ref
        key = _copy_key(item)
        if ref and key in seen:
            continue
        bound.append(item.model_copy(update={"id": str(uuid4())}))
        seen.add(key)
    patch.open_questions = bound


def merge_analysis(*, previous: StageState | None, patch: AssistantAnalysis) -> AssistantAnalysis:
    """Merge non-null field updates and stable item ids before gate validation.

    Args:
        previous (StageState | None): Persisted accumulated state.
        patch (AssistantAnalysis): Typed provider update.

    Returns:
        AssistantAnalysis: Merged state; question resolutions are explicit.
    """
    if previous is None:
        _bind_question_ids(previous, patch)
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
            key: PartialCoverage(detail=reason.detail)
            for key, reason in previous.partial_fields.items()
            if key in patch.confirmed_fields
            and _same_value(updates.get(key, fields.get(key)), fields.get(key))
            and reason.status is PartialStatus.PROPOSED
            and reason.detail
        },
        **{
            item.field: item
            for item in patch.partial_fields
            if (item.field not in unconfirmed or item.field in patch.confirmed_fields)
            and item.status is PartialStatus.PARTIAL
        },
        # A gap found on a proposal still to confirm is added to what is left open on it.
        **{
            item.field: _join_proposal(item.field, previous.partial_fields[item.field], found)
            for item in patch.partial_fields
            if (item.field in unconfirmed or (item.field in proposed and item.field not in updates))
            and item.field not in patch.confirmed_fields
            and (found := item.detail)
        },
    }
    patch.partial_fields = list(starmap(PartialField.on, partial_fields.items()))
    _merge_collections(fields, updates, set(patch.resolved_item_ids))
    fields.update(updates)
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
        if collection == "open_questions":
            # Use both final risk lists to validate a new question's target.
            _bind_question_ids(previous, patch)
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
        q for q in patch.open_questions if not duplicate_proposal_question(q, previous.question_help)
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
