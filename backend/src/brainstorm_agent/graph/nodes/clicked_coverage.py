"""Carry forward proposals and gaps that the chosen values did not answer."""

from __future__ import annotations

import json
from itertools import starmap
from typing import TYPE_CHECKING, get_args, get_origin

from pydantic import BaseModel

from brainstorm_agent.core.answers import (
    ChosenAnswer,
    answer_field,
)
from brainstorm_agent.core.facts import statement_key
from brainstorm_agent.core.gate_questions import (
    gate_check,
    gate_id,
)
from brainstorm_agent.core.partial_coverage import (
    PartialCoverage,
    PartialField,
    PartialStatus,
    proposed_fields,
)
from brainstorm_agent.core.quality_rules import concrete
from brainstorm_agent.graph.nodes.merge import _join_proposal, _same_value
from brainstorm_agent.graph.nodes.turn import _clicked_fields

if TYPE_CHECKING:
    from pydantic.fields import FieldInfo

    from brainstorm_agent.core.models import (
        AssistantAnalysis,
        StageState,
    )
    from brainstorm_agent.core.stage_contracts import StageFields


def _changed_fields(analysis: AssistantAnalysis, previous: StageState) -> set[str]:
    """Tell the fields a patch gives another value than the stored one.

    Args:
        analysis (AssistantAnalysis): Turn patch.
        previous (StageState): Stored stage.

    Returns:
        set[str]: Fields the patch sets to a value that differs, texts up to case, spacing and
            final punctuation.
    """
    stored = previous.extracted_fields.model_dump(mode="json")
    return {
        name
        for name, value in analysis.extracted_fields.model_dump(mode="json", exclude_none=True).items()
        if not _same_value(value, stored.get(name))
    }


def _gaps_answered(values: dict[str, ChosenAnswer], previous: StageState) -> dict[str, set[str]]:
    """Tell the list fields whose gap a click answered: a new item chosen on the gate's question.

    Each item counts for the question it was clicked on: an item already listed (up to case,
    spacing and final punctuation) answers nothing, and an item added from another question of the
    field does not answer the gap.

    Args:
        values (dict[str, ChosenAnswer]): Options chosen by question id.
        previous (StageState): Stored stage, with its questions.

    Returns:
        dict[str, set[str]]: For each list field whose own gate question, asked for what is still
            open on it, got a click on an item the list did not hold, the keys (`statement_key`)
            of those items.
    """
    contract = type(previous.extracted_fields).model_fields
    gaps: dict[str, set[str]] = {}
    for q in previous.open_questions:
        if (
            q.id in values
            and q.field in contract
            and contract[q.field].annotation == (list[str] | None)
            and gate_check(q.id) == gate_check(gate_id(f"field:{q.field}"))
        ):
            key = statement_key(values[q.id].option)
            if key not in {statement_key(item) for item in getattr(previous.extracted_fields, q.field) or []}:
                gaps.setdefault(q.field, set()).add(key)
    return gaps


def _clicked_items(values: dict[str, ChosenAnswer], previous: StageState) -> dict[str, set[str]]:
    """Tell the options clicked for each field, as `_clicked_fields` attributes them.

    Args:
        values (dict[str, ChosenAnswer]): Options chosen by question id.
        previous (StageState): Stored stage, its questions and the help given on them.

    Returns:
        dict[str, set[str]]: Keys (`statement_key`) of the options clicked, by field.
    """
    stored = {q.id: q.field for q in previous.open_questions}
    items: dict[str, set[str]] = {}
    for item in values.values():
        if name := answer_field(item, previous.question_help) or stored.get(item.question_id):
            items.setdefault(name, set()).add(statement_key(item.option))
    return items


def _clicked_reasons(
    previous: StageState,
    analysis: AssistantAnalysis,
    answered: set[str],
    gaps: set[str],
) -> list[PartialField]:
    """Tell what stays open on each field after a turn of clicks the server applied itself.

    A confirmed proposal keeps only what was left open on it. A text a click replaces is settled,
    and choosing the proposed text settles the proposal. A field a click filled from nothing is
    answered. Anything else stays as it was: a click answers its own question, never what is
    still open on its field, and a proposed list a click adds to stays to confirm. A click on the
    gate question asking for what is open on a field answers that gap: kept, the gate would ask the
    same question again.

    Args:
        previous (StageState): Stored stage.
        analysis (AssistantAnalysis): Turn patch, with the values the clicks wrote and the fields
            confirmed.
        answered (set[str]): Fields the clicked options answer.
        gaps (set[str]): Fields whose gap a click answered (`_gaps_answered`).

    Returns:
        list[PartialField]: What stays open, by field.
    """
    changed = _changed_fields(analysis, previous)
    contract = type(previous.extracted_fields).model_fields
    reasons: dict[str, PartialCoverage] = {}
    for name, reason in previous.partial_fields.items():
        text = contract[name].annotation == (str | None) if name in contract else False
        if name in gaps and reason.status is not PartialStatus.PROPOSED:
            continue
        if name in analysis.confirmed_fields or (name in answered and text and name not in changed):
            if reason.detail or reason.status is PartialStatus.PARTIAL:
                reasons[name] = PartialCoverage(detail=reason.detail)
        elif name not in answered or (
            concrete(getattr(previous.extracted_fields, name, None)) and not (text and name in changed)
        ):
            reasons[name] = reason
    return list(starmap(PartialField.on, reasons.items()))


def _settle_clicked(
    merged: AssistantAnalysis,
    previous: StageState,
    analysis: AssistantAnalysis,
    values: dict[str, ChosenAnswer],
) -> None:
    """Keep open what clicks the server applied leave open, and state no proposal as a fact.

    An item added to a proposed list leaves the rest of it to confirm: the fact stating the whole
    list waits for that confirmation. The clicked item is told by its clarification.

    Args:
        merged (AssistantAnalysis): Merged stage; updated in place.
        previous (StageState): Stored stage.
        analysis (AssistantAnalysis): Turn patch, with the values the clicks wrote.
        values (dict[str, ChosenAnswer]): Options chosen by question id.
    """
    merged.partial_fields = _clicked_reasons(
        previous,
        analysis,
        _clicked_fields(list(values.values()), previous),
        set(_gaps_answered(values, previous)),
    )
    _drop_proposed_facts(
        merged,
        previous,
        proposed_fields({item.field: item for item in merged.partial_fields}),
    )


def _keep_clicked_proposals(
    merged: AssistantAnalysis,
    previous: StageState,
    analysed: StageFields,
    values: dict[str, ChosenAnswer],
) -> None:
    """Keep to confirm a proposed list a click adds to, in a turn the analysis read too.

    The merge reads a changed list as the user's answer to its proposal; an item the server added
    from a click, on a list the analysis left as it was, answers the clicked question only.

    Args:
        merged (AssistantAnalysis): Merged stage; updated in place.
        previous (StageState): Stored stage.
        analysed (StageFields): Fields as the model set them, before the clicks filled them.
        values (dict[str, ChosenAnswer]): Options chosen by question id.
    """
    contract = type(previous.extracted_fields).model_fields
    kept = {
        name
        for name in _clicked_fields(list(values.values()), previous)
        & proposed_fields(previous.partial_fields)
        if name in contract
        and contract[name].annotation == (list[str] | None)
        and not concrete(getattr(analysed, name, None))
        and getattr(merged.extracted_fields, name) != getattr(previous.extracted_fields, name)
        and name not in merged.confirmed_fields
    }
    if not kept:
        return
    reasons: dict[str, PartialCoverage] = {item.field: item for item in merged.partial_fields}
    # A gap the analysis found on the list this turn joins what is left open on the proposal.
    reasons.update({
        name: _join_proposal(name, previous.partial_fields[name], found.detail)
        if (found := reasons.get(name)) and found.status is PartialStatus.PARTIAL and found.detail
        else previous.partial_fields[name]
        for name in kept
    })
    merged.partial_fields = list(starmap(PartialField.on, reasons.items()))
    _drop_proposed_facts(merged, previous, kept)


def _list_field(contract: dict[str, FieldInfo], name: str) -> bool:
    """Tell whether a stage field holds a list, of texts or of structured items.

    Args:
        contract (dict[str, FieldInfo]): Fields of the stage contract.
        name (str): Field name.

    Returns:
        bool: Whether the field is a list.
    """
    return name in contract and any(get_origin(arg) is list for arg in get_args(contract[name].annotation))


def _normal(value: object) -> object:
    """Normalize every text inside a value, as `statement_key` compares texts.

    Args:
        value (object): JSON value.

    Returns:
        object: The value, its texts keyed.
    """
    if isinstance(value, str):
        return statement_key(value)
    if isinstance(value, list):
        return [_normal(item) for item in value]
    if isinstance(value, dict):
        return {key: _normal(item) for key, item in value.items()}
    return value


def _item_key(item: object) -> str:
    """Key an item of a list by what it says: a structured item by its content, whatever its id.

    Args:
        item (object): Text or structured item.

    Returns:
        str: Key of what the item says, each text compared up to case, spacing and punctuation.
    """
    if isinstance(item, BaseModel):
        return json.dumps(_normal(item.model_dump(mode="json", exclude={"id"})), sort_keys=True)
    return statement_key(str(item))


def _item_id(item: object) -> str:
    """Tell the id of a structured item, tagged apart from any content key.

    Args:
        item (object): Text or structured item.

    Returns:
        str: `id:<id>` for a structured item with an id, else an empty string.
    """
    ident = getattr(item, "id", None) if isinstance(item, BaseModel) else None
    return f"id:{ident}" if isinstance(ident, str) and ident else ""


def _said(item: object) -> set[str]:
    """Tell the texts an item holds, nested ones included, each keyed apart.

    A click it came from is one of them, even read into a nested list; ids are not texts.

    Args:
        item (object): Text or structured item.

    Returns:
        set[str]: Keys (`statement_key`) of its texts.
    """
    if isinstance(item, BaseModel):
        return _said(item.model_dump(mode="json"))
    if isinstance(item, dict):
        return {key for name, value in item.items() if name != "id" for key in _said(value)}
    if isinstance(item, list):
        return {key for value in item for key in _said(value)}
    if isinstance(item, str):
        return {statement_key(item)} if item.strip() else set()
    return set()


def _keep_clicked_gaps(
    merged: AssistantAnalysis,
    previous: StageState,
    analysed: StageFields,
    values: dict[str, ChosenAnswer],
    *,
    said: bool,
) -> None:
    """Keep open what a list lacked when neither the clicks nor the typed text answered it.

    The merge reads the analysis as the answer, on every list, clicked or not, of texts or of
    structured items. Beside clicks, a gap closes only on a new item chosen on the gate question
    asking for it and kept in the list (a structured item holding the chosen text), or on a new or
    changed item the analysis read in the text: neither stored nor made of a click for that field,
    or on a stored item the merged list no longer holds. Clicks alone type nothing: an
    item the analysis wrote from them, reworded, answers no gap.
    A gap the click answered closes even when the analysis repeats its reason; a new gap the
    analysis found stays.

    Args:
        merged (AssistantAnalysis): Merged stage; updated in place.
        previous (StageState): Stored stage.
        analysed (StageFields): Fields as the model set them, before the clicks filled them.
        values (dict[str, ChosenAnswer]): Options chosen by question id.
        said (bool): Whether the turn says more than its clicks: typed text other than the
            confirmation of the proposals, or a section comment.
    """
    contract = type(previous.extracted_fields).model_fields
    reasons: dict[str, PartialCoverage] = {item.field: item for item in merged.partial_fields}
    clicked = _clicked_items(values, previous)

    def new_items(name: str, fields: StageFields) -> list[object]:
        stored = {_item_key(item) for item in getattr(previous.extracted_fields, name) or []}
        return [
            item
            for item in getattr(fields, name, None) or []
            if concrete(item) and _item_key(item) not in stored
        ]

    # A clicked item the turn's list left out (the analysis set the list) answered nothing.
    answered = {
        name
        for name, items in _gaps_answered(values, previous).items()
        if items & {statement_key(item) for item in getattr(merged.extracted_fields, name) or []}
    }
    # A structured list is written by the analysis: a new item holding the text chosen on its gate
    # question answers that gap. A text already held by a stored item adds nothing, whatever else
    # the analysis reworded.
    for q in previous.open_questions:
        field = q.field or ""
        if not (
            q.id in values
            and _list_field(contract, field)
            and contract[field].annotation != (list[str] | None)
            and gate_check(q.id) == gate_check(gate_id(f"field:{field}"))
        ):
            continue
        chosen = statement_key(values[q.id].option)
        held = {key for item in getattr(previous.extracted_fields, field) or [] for key in _said(item)}
        if chosen not in held and any(
            chosen in _said(item) for item in new_items(field, merged.extracted_fields)
        ):
            answered.add(field)

    def typed_item(name: str) -> bool:
        if not said:
            return False
        # A stored item the merge left out, neither its content nor its id kept, was removed by the
        # typed text; a patch repeating some items of a list merged by id removes none, and an item
        # changed under its id is judged as a new one below.
        read = getattr(merged.extracted_fields, name, None)
        kept = {key for item in read or [] for key in (_item_key(item), _item_id(item)) if key}
        if read is not None and any(
            concrete(item) and not {_item_key(item), _item_id(item)} & kept
            for item in getattr(previous.extracted_fields, name) or []
        ):
            return True
        # An item changed under a stored id is judged by the texts it adds: a click repeating a
        # value it already held hides no typed change.
        stored = {
            key: item for item in getattr(previous.extracted_fields, name) or [] if (key := _item_id(item))
        }
        return any(
            not ((_said(item) - _said(stored.get(_item_id(item)))) & clicked.get(name, set()))
            for item in new_items(name, analysed)
        )

    repeated = {
        name
        for name in answered
        if name in reasons
        and name in previous.partial_fields
        and reasons[name].status is previous.partial_fields[name].status
        and reasons[name].language == previous.partial_fields[name].language
        and statement_key(reasons[name].detail or "")
        == statement_key(previous.partial_fields[name].detail or "")
    }
    kept = {
        name: reason
        for name, reason in previous.partial_fields.items()
        if name not in reasons
        and name not in answered
        # A list the typed text confirms as it is has no gap left; clicks alone confirm nothing.
        and not (said and name in merged.confirmed_fields)
        and reason.status is not PartialStatus.PROPOSED
        and _list_field(contract, name)
        and not typed_item(name)
    }
    if kept or repeated:
        merged.partial_fields = [
            *(item for item in merged.partial_fields if item.field not in repeated),
            *starmap(PartialField.on, kept.items()),
        ]


def _drop_proposed_facts(merged: AssistantAnalysis, previous: StageState, proposed: set[str]) -> None:
    """State no proposal still to confirm as a fact; a fact already stored stays.

    Args:
        merged (AssistantAnalysis): Merged stage; updated in place.
        previous (StageState): Stored stage.
        proposed (set[str]): Fields still to confirm.
    """
    stored = {fact.id for fact in previous.facts}
    merged.facts = [fact for fact in merged.facts if fact.field not in proposed or fact.id in stored]
