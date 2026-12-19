"""Fact reconciliation: one current fact per field value, without repeats.

A fact states the current value of its field (`FactItem.field`). Turns and direct edits share
these rules: a changed field replaces the facts stating its old value, a correction of case,
spacing or punctuation keeps the corrected fact, and the same statement is kept once.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, NamedTuple, cast

from brainstorm_agent.core.models import AssistantAnalysis, AssumptionItem, DecisionItem, FactItem

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from brainstorm_agent.core.stage_contracts import StageFields

# Fields merged item by item, by stable identifier.
MERGED_COLLECTIONS = ("risks_by_category", "mvp_user_stories", "risk_spikes", "cross_cutting_work")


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
    kept: dict[tuple[str, object], list[T]] = {}
    dropped: set[str] = set()
    # One item per id first: an item listed twice is not a repeat of another one.
    items = list({item.id: item for item in items}.values())
    for item in items:
        same = kept.setdefault(
            (statement_key(item.statement), item.risk_ref if isinstance(item, FactItem) else None),
            [],
        )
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


def drop_repeated_statements(
    analysis: AssistantAnalysis,
    updated: dict[str, set[str]],
    settled: dict[str, set[str]],
) -> AssistantAnalysis:
    """Keep each fact, assumption and decision once, whatever id a provider gave its repeat.

    Args:
        analysis (AssistantAnalysis): Merged analysis.
        updated (dict[str, set[str]]): Ids the turn changed, by collection: they win a repeat.
        settled (dict[str, set[str]]): Stored ids the turn left alone, by collection.

    Returns:
        AssistantAnalysis: The analysis without repeated statements.
    """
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
    spacing and final punctuation do not tell them apart. On a field the change only retouched
    (`retouched_fields`), a fact other than the old one sent back as it was states the new value
    when it carries a recased word as written, or when the field changed only spacing or marks. The same words on another field still state the new value.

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
        return retouch.marks or bool(retouch.words & set(_words(statement)))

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


def keep_stored_fields(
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
            item = item.model_copy(update={"field": known.field})  # ruff: ignore[redefined-for-or-with-target] - Repeat bound as stored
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
            if before.get(name) == after.get(name):
                continue
            # Equal IDs need not mean equal rows. Count each occurrence when
            # comparing an ambiguous saved register to a later superset.
            remaining: dict[str, list[dict[str, object]]] = {}
            for item in after.get(name, []):
                remaining.setdefault(item["id"], []).append(item)
            for item in before.get(name, []):
                bucket = remaining.get(item["id"], [])
                if item not in bucket:
                    superseded.add(name)
                    break
                bucket.remove(item)
        elif before.get(name) != after.get(name):
            superseded.add(name)
    return superseded


_WORD = re.compile(r"\w+")


class Retouch(NamedTuple):
    """What a change only retouched in a field: same words, another case, spacing or stop.

    Attributes:
        words (set[str]): New words whose case changed, as written.
        marks (bool): Whether a text kept its words and changed only its spacing or punctuation.
    """

    words: set[str]
    marks: bool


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
        words: set[str] = set()
        marks = False
        for text in _texts(after[name]):
            for old in spellings.get(_word_key(text), set()) - {text}:
                recased = {new for was, new in zip(_words(old), _words(text), strict=False) if was != new}
                words.update(recased)
                marks = marks or not recased
        if words or marks:
            retouched[name] = Retouch(words=words, marks=marks)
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


def stated_fields(facts: list[FactItem], stored: list[FactItem]) -> set[str]:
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
