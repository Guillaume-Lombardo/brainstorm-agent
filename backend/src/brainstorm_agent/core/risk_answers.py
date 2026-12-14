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
    rf"\b({_ATTRIBUTE})\s*(?:(?:is|est)\s+|[:=]\s*)?({_LEVEL})(?!\w)"
    rf"|(?<!\w)({_LEVEL})\s+({_ATTRIBUTE})\b",
    re.IGNORECASE,
)
_MEASURE = re.compile(
    r"\b(mitigation|atténuation|action)\s*[:=]\s*([^;\n|]+?)"
    rf"(?=[;\n|]|$|,?\s+(?:action|mitigation|atténuation|{_ATTRIBUTE})\s*[:=])",
    re.IGNORECASE,
)


def _answers(text: str) -> dict[str, str]:
    """Read explicit labels, leaving ambiguous or contradictory values to clarification.

    Args:
        text (str): User wording for one identified risk.

    Returns:
        dict[str, str]: Unambiguous values with the user's spelling and punctuation.
    """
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


def _by_risk(text: str, ids: set[str]) -> dict[str, dict[str, str]]:
    """Bound each answer by the next risk ID, including any omitted by the provider.

    Args:
        text (str): User text, without generated prompt context.
        ids (set[str]): IDs of the known risks.

    Returns:
        dict[str, dict[str, str]]: Explicit revisions keyed by the exact risk ID.
    """
    mentions = [
        match for match in _TOKEN.finditer(text) if match[0] in ids or _NUMBERED_RISK.fullmatch(match[0])
    ]
    if not mentions and len(ids) == 1:
        return {next(iter(ids)): _answers(text)}
    results = {}
    for index, match in enumerate(mentions):
        end = mentions[index + 1].start() if index + 1 < len(mentions) else len(text)
        if match[0] in ids:
            results.setdefault(match[0], {}).update(_answers(text[match.end() : end]))
    return results


def _register(state: StageState | AssistantAnalysis) -> list[RiskField]:
    fields = state.extracted_fields
    if isinstance(fields, RiskFields):
        return fields.risks_by_category or []
    return []


def _revised[T: (RiskItem, RiskField)](
    risks: list[T],
    saved: dict[str, dict[str, str]],
    answers: dict[str, dict[str, str]],
) -> list[T]:
    # Leave ambiguous IDs to validation. A saved item can be shared with the old stage.
    counts = Counter(item.id for item in risks)
    return [
        risk.model_copy(update=saved.get(risk.id, {}) | answers.get(risk.id, {}))
        if counts[risk.id] == 1
        else risk
        for risk in risks
    ]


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
        for item in [*previous.risks, *_register(previous)]:
            saved[item.id] = {key: value for key in _KEYS if concrete(value := getattr(item, key))}
    answers = _by_risk(text, {risk.id for risk in [*analysis.risks, *register]})
    analysis.risks = _revised(analysis.risks, saved, answers)
    if register:
        analysis.extracted_fields = RiskFields(risks_by_category=_revised(register, saved, answers))
