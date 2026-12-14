"""Reconcile identified risk answers before the stage is checked or rendered."""

from __future__ import annotations

import re
from collections import Counter
from typing import TYPE_CHECKING

from brainstorm_agent.core.models import RiskItem
from brainstorm_agent.core.partial_coverage import proposed_fields
from brainstorm_agent.core.quality_rules import concrete
from brainstorm_agent.core.stage_contracts import RiskField, RiskFields

if TYPE_CHECKING:
    from brainstorm_agent.core.models import AssistantAnalysis, StageState

_KEYS = ("impact", "probability", "mitigation", "action")
_TOKEN = re.compile(r"(?<![\w-])[\w-]+(?![\w-])")
_NUMBERED_RISK = re.compile(r"(?:r|risk|risque)[-_]?\d+", re.IGNORECASE)
_LEVEL = (
    r"(?:low|medium|high|critical|faible|moyen(?:ne)?|élevée?|forte?|critique|\d+(?:[.,]\d+)?(?:\s?%|/\d+))"
)
_ATTRIBUTE = r"(?:impact|probability|probabilité|likelihood)"
_RATING = re.compile(
    rf"\b({_ATTRIBUTE})\s*(?:(?:from|de)\s+{_LEVEL}\s+)?"
    rf"(?:(?:is|est|to|passe à|à)\s+|[:=]\s*)?({_LEVEL})(?!\w)"
    rf"|(?<!\w)({_LEVEL})\s+({_ATTRIBUTE})\b",
    re.IGNORECASE,
)
_MEASURE = re.compile(
    r"\b(mitigation|atténuation|parade|action)\s*[:=]\s*([^;\n|]+?)"
    rf"(?=[;\n|]|$|,?\s+(?:action|mitigation|atténuation|parade|{_ATTRIBUTE})\s*[:=])",
    re.IGNORECASE,
)


def _answers(text: str) -> dict[str, str]:
    """Read explicit labels, leaving ambiguous or contradictory values to clarification.

    Args:
        text (str): User wording for one identified risk.

    Returns:
        dict[str, str]: Unambiguous values with the user's spelling and punctuation.
    """
    text = re.sub(
        rf"\*{{1,2}}((?:mitigation|atténuation|parade|action|{_ATTRIBUTE})\s*[:=]?)\*{{1,2}}",
        r"\1",
        text,
        flags=re.IGNORECASE,
    )
    values: dict[str, set[str]] = {}
    for name, after, before, label in _RATING.findall(_MEASURE.sub(" ", text)):
        key = "impact" if (name or label).casefold() == "impact" else "probability"
        values.setdefault(key, set()).add(after or before)
    for name, value in _MEASURE.findall(text):
        if not value.strip():
            continue
        key = "action" if name.casefold() == "action" else "mitigation"
        values.setdefault(key, set()).add(value.strip())
    return {key: next(iter(items)) for key, items in values.items() if len(items) == 1}


def _by_risk(text: str, ids: set[str]) -> dict[str, str]:
    """Bound each answer by the next risk ID, including any omitted by the provider.

    Args:
        text (str): User text, without generated prompt context.
        ids (set[str]): IDs of the known risks.

    Returns:
        dict[str, str]: User passages keyed by unambiguous risk ID.
    """
    names = {key.casefold(): key for key in ids}
    counts = Counter(key.casefold() for key in ids)
    groups: list[tuple[int, int, list[str]]] = []
    for match in _TOKEN.finditer(text):
        key = match[0].casefold()
        if key not in names and not _NUMBERED_RISK.fullmatch(key):
            continue
        before = text[: match.start()]
        after = text[match.end() :]
        # Distinguish an edit from a reference such as "apply controls for R2".
        header = re.search(
            rf"(?:^|(?<=[.!?;\n|]))[\s*#-]*(?:(?:for|pour|lower|raise|change|update|modifier|réduire)\s+)?$"
            rf"|\b(?:{_ATTRIBUTE}|parade|mitigation|atténuation|action)\s+(?:de|of)\s+$",
            before,
            re.IGNORECASE,
        )
        if groups and re.fullmatch(r"\s+(?:and|et)\s+", before[groups[-1][1] :], re.IGNORECASE):
            start, _, keys = groups[-1]
            groups[-1] = (start, match.end(), [*keys, key])
        elif header or re.match(
            rf"(?:['\u2019]s)?[\s*]*(?:[:=]|\b(?:{_ATTRIBUTE}|mitigation|parade|atténuation|action)\b)",
            after,
            re.IGNORECASE,
        ):
            start = header.start() if header else match.start()
            # Preserve the command before an inline ID, including any negation.
            if not groups:
                start = 0
            groups.append((start, match.end(), [key]))
    if not groups and len(ids) == 1:
        return {next(iter(ids)): text}
    results: dict[str, str] = {}
    for index, (start, _, keys) in enumerate(groups):
        end = groups[index + 1][0] if index + 1 < len(groups) else len(text)
        for key in keys:
            if counts[key] == 1:
                name = names[key]
                results[name] = results.get(name, "") + "\n" + text[start:end]
    return results


def _revision(saved: dict[str, str], text: str, candidates: list[RiskItem | RiskField]) -> dict[str, str]:
    """Resolve each named attribute once across both representations of a risk.

    Args:
        saved (dict[str, str]): Previously recorded attributes.
        text (str): Passage about this risk alone.
        candidates (list[RiskItem | RiskField]): Extracted versions of this risk.

    Returns:
        dict[str, str]: Preserved values and explicit replacements.
    """
    values = saved.copy()
    labels = {
        "mitigation": r"mitigation|parade|atténuation",
        "action": "action",
        "impact": "impact",
        "probability": r"probability|probabilité|likelihood",
    }
    clauses = [
        part
        for part in re.split(r"(?<=[.!?;])\s+|\n+", text)
        if not re.search(
            r"\b(?:not|never|pas|jamais|aucun|aucune)\b|n['\u2019]t\b",
            _MEASURE.sub(" ", part),
            re.IGNORECASE,
        )
    ]
    for key, label in labels.items():
        matches = {
            value
            for risk in candidates
            if concrete(value := getattr(risk, key))
            and any(
                re.search(rf"\b(?:{label})\b", part, re.IGNORECASE)
                and re.search(rf"(?<!\w){re.escape(value.strip().rstrip('.'))}(?!\w)", part, re.IGNORECASE)
                for part in clauses
            )
        }
        if len(matches) == 1:
            values[key] = matches.pop()
    return values | _answers("\n".join(clauses))


def _register(state: StageState | AssistantAnalysis) -> list[RiskField]:
    fields = state.extracted_fields
    if isinstance(fields, RiskFields):
        return fields.risks_by_category or []
    return []


def _revised[T: (RiskItem, RiskField)](
    risks: list[T],
    revisions: dict[str, dict[str, str]],
) -> list[T]:
    counts = Counter(item.id for item in risks)
    return [risk.model_copy(update=revisions[risk.id]) if counts[risk.id] == 1 else risk for risk in risks]


def preserve_risk_answers(analysis: AssistantAnalysis, previous: StageState | None, text: str) -> None:
    """Apply the same user commitments to the risk section and the stage 5 register.

    Args:
        analysis (AssistantAnalysis): Merged stage, updated in place.
        previous (StageState | None): Last stored stage. Unconfirmed proposals are not commitments.
        text (str): User text and selected answers, without model or server instructions.
    """
    register = _register(analysis)
    if not register and not analysis.risks:
        return
    saved: dict[str, dict[str, str]] = {}
    if previous and "risks_by_category" not in proposed_fields(previous.partial_fields):
        for source in (previous.risks, _register(previous)):
            counts = Counter(item.id for item in source)
            for item in source:
                if counts[item.id] == 1:
                    saved.setdefault(item.id, {}).update({
                        key: value for key in _KEYS if concrete(value := getattr(item, key))
                    })
    candidates: dict[str, list[RiskItem | RiskField]] = {}
    for source in (analysis.risks, register):
        counts = Counter(item.id for item in source)
        for risk in source:
            if counts[risk.id] == 1:
                candidates.setdefault(risk.id, []).append(risk)
    answers = _by_risk(text, set(candidates))
    revisions = {
        key: _revision(saved.get(key, {}), answers.get(key, ""), items) for key, items in candidates.items()
    }
    analysis.risks = _revised(analysis.risks, revisions)
    if register:
        analysis.extracted_fields = RiskFields(risks_by_category=_revised(register, revisions))
