"""Reconcile typed risk proposals. Only a choice on a stored question authorizes a revision."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import TYPE_CHECKING

from brainstorm_agent.core.enums import Language
from brainstorm_agent.core.models import RiskAnalysis
from brainstorm_agent.core.quality_rules import concrete
from brainstorm_agent.core.questions import (
    QUESTION_TEXT_LIMIT,
    OpenQuestionItem,
    RiskAttribute,
    RiskChoice,
)
from brainstorm_agent.core.stage_contracts import RiskFields

if TYPE_CHECKING:
    from brainstorm_agent.core.answers import ChosenAnswer
    from brainstorm_agent.core.models import AssistantAnalysis, RiskItem, StageState
    from brainstorm_agent.core.stage_contracts import RiskField

type Key = tuple[str, RiskAttribute]
RISK_ATTRIBUTE_FR = {
    RiskAttribute.IMPACT: "impact",
    RiskAttribute.PROBABILITY: "probabilité",
    RiskAttribute.MITIGATION: "parade",
    RiskAttribute.ACTION: "action",
}


def _register(state: StageState | AssistantAnalysis) -> list[RiskField]:
    fields = state.extracted_fields
    return (fields.risks_by_category or []) if isinstance(fields, RiskFields) else []


def _values(state: StageState | AssistantAnalysis) -> dict[Key, set[str]]:
    """Collect both representations, ignoring duplicate IDs within one source.

    Args:
        state (StageState | AssistantAnalysis): Snapshot or extraction.

    Returns:
        dict[Key, set[str]]: Concrete values grouped by identity, never position.
    """
    result = defaultdict(set)
    for source in (state.risks, _register(state)):
        counts = Counter(item.id for item in source)
        for risk in source:
            if counts[risk.id] == 1 and risk.id.strip():
                for attr in RiskAttribute:
                    if concrete(value := getattr(risk, attr)):
                        result[risk.id, attr].add(value)
    return dict(result)


def risk_snapshot(state: StageState | AssistantAnalysis) -> dict[Key, str]:
    """Collect all attributes, including blanks, for unambiguous risk IDs.

    Args:
        state (StageState | AssistantAnalysis): Snapshot or extraction.

    Returns:
        dict[Key,str]: Register values take precedence over a narrative summary.
    """
    result: dict[Key, str] = {}
    register = _register(state)
    # A unique summary can supplement an absent row, never disambiguate two
    # authoritative rows. The reverse order still permits a unique register.
    ambiguous = {key for key, count in Counter(item.id for item in register).items() if count > 1}
    for source in (state.risks, register):
        counts = Counter(risk.id for risk in source)
        for risk in source:
            if counts[risk.id] != 1 or not risk.id.strip() or risk.id in ambiguous:
                continue
            for attr in RiskAttribute:
                key = (risk.id, attr)
                value = getattr(risk, attr)
                if key not in result or concrete(value):
                    result[key] = value
    return result


def _saved(state: StageState | AssistantAnalysis) -> dict[Key, str]:
    return {key: v for key, v in risk_snapshot(state).items() if concrete(v)}


def _quoted(text: str, value: str) -> bool:
    # Offer full-record differences only when a whole value occurs in the message.
    phrase = value.strip().casefold()
    start = text.find(phrase)
    while start >= 0:
        end = start + len(phrase)
        if (not start or not text[start - 1].isalnum()) and (end == len(text) or not text[end].isalnum()):
            return True
        start = text.find(phrase, start + 1)
    return False


def _question(choice: RiskChoice, language: Language) -> OpenQuestionItem:
    fr = language is Language.FR
    label = RISK_ATTRIBUTE_FR[choice.attribute] if fr else choice.attribute.value
    name = f"{choice.risk_id} · {label}"
    prompt = f"{name} — Quelle valeur retenir ?" if fr else f"{name} — Which value should we use?"
    keep = "Conserver" if fr else "Keep"
    use = "Utiliser" if fr else "Use"
    retain = f"{keep} · {name} · {choice.current}"
    if not choice.current.strip() or len(retain) > QUESTION_TEXT_LIMIT:
        retain = f"{keep} · {name}"
    options = [retain, *(f"{use} · {name} · {v}" for v in choice.candidates)]
    # Never authorize the unseen tail of a clipped option.
    if not choice.candidates or any(len(option) > QUESTION_TEXT_LIMIT for option in options):
        choice = choice.model_copy(update={"candidates": []})
        options = [f"{keep} · {name}"]
        prompt += " Précisez une valeur plus courte." if fr else " Supply a shorter value."
    return OpenQuestionItem(
        question=prompt,
        why_it_matters="La valeur enregistrée reste inchangée." if fr else "The saved value is unchanged.",
        options=options,
        risk_choice=choice,
    )


def reconcile_manual_risks(before: StageState, after: StageState) -> None:
    """Align the other representation and discard choices invalidated by a direct edit.

    Args:
        before (StageState): Snapshot before editing.
        after (StageState): User-edited stage, updated in place.
    """
    register = _register(after)
    if register == _register(before) and after.risks == before.risks:
        return
    changes: dict[Key, str] = {}
    # Compare each representation to its own prior version. An untouched placeholder
    # in an older document cannot erase a commitment in the other representation.
    for old, new in ((before.risks, after.risks), (_register(before), register)):
        if old == new:
            continue
        prior = {(r.id, attr): getattr(r, attr) for r in old for attr in RiskAttribute}
        counts = Counter(r.id for r in new)
        for risk in new:
            if counts[risk.id] != 1:
                continue
            for attr in RiskAttribute:
                key = (risk.id, attr)
                value = getattr(risk, attr)
                if (key in prior or concrete(value)) and prior.get(key) != value:
                    changes[key] = value
    after.risks = _apply(after.risks, changes)
    if register:
        after.extracted_fields = RiskFields(risks_by_category=_apply(register, changes))
    removed = {item.id for item in _register(before)} - {item.id for item in register}
    after.risks = [risk for risk in after.risks if risk.id not in removed]
    values = risk_snapshot(after)
    after.open_questions = [
        q
        for q in after.open_questions
        if not (choice := q.risk_choice)
        or (
            choice.risk_id not in removed and values.get((choice.risk_id, choice.attribute)) == choice.current
        )
    ]


def guard_risk_choices(
    patch: AssistantAnalysis,
    previous: StageState | None,
    language: Language = Language.EN,
) -> bool:
    """Prevent provider content from creating, replacing or resolving a server choice.

    Args:
        patch (AssistantAnalysis): Incoming analysis, modified before the generic merge.
        previous (StageState | None): Last committed snapshot.
        language (Language): Session language for identity conflicts.

    Returns:
        bool: Whether raw records were rejected or an edit needs review.
    """
    blocked: set[str] = set()
    protected = {q.id for q in previous.open_questions if q.risk_choice} if previous else set()
    patch.open_questions = [q for q in patch.open_questions if not q.risk_choice and q.id not in protected]
    patch.resolved_question_ids = [key for key in patch.resolved_question_ids if key not in protected]
    if previous:
        protected.update(q.risk_choice.risk_id for q in previous.open_questions if q.risk_choice)
        incoming = {item.id for source in (patch.risks, _register(patch)) for item in source}
        if any(q.unknown and q.field == "risks_by_category" for q in previous.open_questions):
            # Reject conflicting instructions to remove and restate the same row.
            # A consistent retraction still applies to both representations.
            protected.update(incoming)
        existing = {key for key, _ in risk_snapshot(previous)}
        repeated = {
            key
            for source in (patch.risks, _register(patch))
            for key, count in Counter(item.id for item in source).items()
            if count > 1 and key in existing
        }
        # A proposed edit cannot invent its target via a simultaneous full record.
        # Nor may a summary silently replace a row whose register ID is ambiguous.
        invalid = (
            {edit.risk_id for edit in patch.risk_edits} - existing
            if isinstance(patch, RiskAnalysis)
            else set()
        )
        ambiguous = {r.id for r in _register(previous)} - existing
        blocked = repeated | invalid | (ambiguous & incoming)
        if blocked:
            protected.update(repeated)
            patch.risks = [r for r in patch.risks if r.id not in blocked]
            if register := _register(patch):
                patch.extracted_fields = RiskFields(
                    risks_by_category=[r for r in register if r.id not in blocked] or None,
                )
        if repeated:
            ids = ", ".join(sorted(repeated))
            prompt = (
                f"Quelle modification faut-il retenir pour {ids} ?"
                if language is Language.FR
                else f"Which change should we keep for {ids}?"
            )
            patch.open_questions.append(OpenQuestionItem(question=prompt))
    if isinstance(patch, RiskAnalysis):
        protected.update(edit.risk_id for edit in patch.risk_edits)
    patch.resolved_item_ids = [key for key in patch.resolved_item_ids if key not in protected]
    return bool(blocked or (isinstance(patch, RiskAnalysis) and patch.risk_edits))


def _apply[T: (RiskItem, RiskField)](items: list[T], values: dict[Key, str]) -> list[T]:
    counts = Counter(item.id for item in items)
    return [
        item.model_copy(
            update={attr.value: values[item.id, attr] for attr in RiskAttribute if (item.id, attr) in values},
        )
        if counts[item.id] == 1
        else item
        for item in items
    ]


def _proposals(
    analysis: AssistantAnalysis,
    saved: dict[Key, str],
    text: str,
    language: Language,
) -> dict[Key, set[str]]:
    changes: dict[Key, set[str]] = defaultdict(set)
    if isinstance(analysis, RiskAnalysis):
        for edit in analysis.risk_edits:
            key = (edit.risk_id, edit.attribute)
            if key not in saved or not concrete(edit.value):
                prompt = (
                    f"Quel risque et quelle valeur faut-il modifier pour {edit.risk_id} ?"
                    if language is Language.FR
                    else f"Which risk and value should change for {edit.risk_id}?"
                )
                if not any(q.question == prompt for q in analysis.open_questions):
                    analysis.open_questions.append(OpenQuestionItem(question=prompt))
            else:
                changes[key].add(edit.value)
        analysis.risk_edits = []
    # Full-record echoes can drift on unrelated turns. Only offer literal differences.
    text = text.casefold()
    for key, values in _values(analysis).items():
        if key in saved:
            changes[key].update(v for v in values if v != saved[key] and _quoted(text, v))
    return dict(changes)


def _valid_options(choice: RiskChoice, options: list[str]) -> bool:
    """Check all stored labels, including the former trailing separator on blanks.

    Args:
        choice (RiskChoice): Server-owned snapshot.
        options (list[str]): Trimmed labels from the stored question.

    Returns:
        bool: The option ordering and values exactly match a supported format.
    """
    for language in (Language.FR, Language.EN):
        expected = [label.strip() for label in _question(choice, language).options]
        if options == expected:
            return True
        if not choice.current.strip() and options == [expected[0] + " ·", *expected[1:]]:
            return True
    return False


def _resolve(
    previous: StageState,
    choices: dict[str, ChosenAnswer],
    saved: dict[Key, str],
    proposed: dict[Key, set[str]],
) -> list[OpenQuestionItem]:
    """Resolve only matching stored choices and retain unanswered ones.

    Args:
        previous (StageState): Authoritative questions before this turn.
        choices (dict[str, ChosenAnswer]): Matched clicks.
        saved (dict[Key, str]): Values to apply, updated in place.
        proposed (dict[Key, set[str]]): Proposals left to present, updated in place.

    Returns:
        list[OpenQuestionItem]: Still-pending questions.
    """
    pending = []
    for question in previous.open_questions:
        choice = question.risk_choice
        if not choice:
            continue
        key = (choice.risk_id, choice.attribute)
        if saved.get(key) != choice.current:
            continue
        alternatives = proposed.get(key, set()) - {saved[key]}
        click = choices.get(question.id)
        options = [option.strip() for option in question.options]
        if click and click.option in options and _valid_options(choice, options):
            index = options.index(click.option)
            if index:
                saved[key] = choice.candidates[index - 1]
        elif not alternatives or alternatives == set(choice.candidates):
            pending.append(question)
            proposed.pop(key, None)
    return pending


def preserve_risk_answers(
    analysis: AssistantAnalysis,
    previous: StageState | None,
    text: str,
    *,
    choices: dict[str, ChosenAnswer] | None = None,
    language: Language = Language.EN,
) -> None:
    """Apply approved edits to both lists, turning changed values into blocking choices.

    Args:
        analysis (AssistantAnalysis): Merged stage, modified in place.
        previous (StageState | None): Snapshot on which choices were offered.
        text (str): User text, never generated instructions.
        choices (dict[str, ChosenAnswer] | None): Validated value clicks on this stage.
        language (Language): Session language.
    """
    initial = _saved(analysis)
    if not previous:
        analysis.risks = _apply(analysis.risks, initial)
        if register := _register(analysis):
            analysis.extracted_fields = RiskFields(risks_by_category=_apply(register, initial))
        return
    saved = risk_snapshot(previous)
    proposed = _proposals(analysis, saved, text, language)
    pending = _resolve(previous, choices or {}, saved, proposed)
    for key, options in proposed.items():
        options.discard(saved[key])
        if not options:
            continue
        risk_id, attr = key
        choice = RiskChoice(risk_id=risk_id, attribute=attr, current=saved[key], candidates=sorted(options))
        pending.append(_question(choice, language))
    analysis.open_questions = [*pending, *(q for q in analysis.open_questions if not q.risk_choice)]
    analysis.risks = _apply(analysis.risks, initial | saved)
    if register := _register(analysis):
        analysis.extracted_fields = RiskFields(risks_by_category=_apply(register, initial | saved))
