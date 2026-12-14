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
    rf"\b({_ATTRIBUTE})\s*(?:(?:passe\s+)?(?:from|de)\s+{_LEVEL}\s+)?"
    rf"(?:(?:is|est|to|passe à|à)\s+|[:=]\s*)?({_LEVEL})(?!\w)"
    rf"|(?<!\w)({_LEVEL})\s+({_ATTRIBUTE})\b",
    re.IGNORECASE,
)
_MEASURE = re.compile(
    r"\b(mitigation|atténuation|parade|action)\s*[:=]\s*([^;\n|]+?)"
    rf"(?=[;\n|]|$|,?\s+(?:action|mitigation|atténuation|parade|{_ATTRIBUTE})\s*[:=])",
    re.IGNORECASE,
)


def _plain_labels(text: str) -> str:
    return re.sub(
        rf"\*{{1,2}}((?:mitigation|atténuation|parade|action|{_ATTRIBUTE})\s*[:=]?)\*{{1,2}}",
        r"\1",
        text,
        flags=re.IGNORECASE,
    )


def _answers(text: str, prose: str) -> dict[str, str]:
    values: dict[str, set[str]] = {}
    for name, after, before, label in _RATING.findall(prose):
        key = "impact" if (name or label).casefold() == "impact" else "probability"
        values.setdefault(key, set()).add(after or before)
    for name, value in _MEASURE.findall(text):
        if not value.strip():
            continue
        key = "action" if name.casefold() == "action" else "mitigation"
        values.setdefault(key, set()).add(value.strip())
    return {key: next(iter(items)) for key, items in values.items() if len(items) == 1}


_BOUNDARY = re.compile(r"(?:^|(?<=[.!?;,\n|])|\s+(?:and|et)\s+)[\t *#-]*", re.IGNORECASE)
_COMMAND = re.compile(
    rf"(?:(?:do not|don['\u2019]t|never|ne|ne pas)\s+)?"
    rf"(?:(?:change|set|lower|raise|update|modifier|réduire|baisser|changer|modifie|changez|passe)\s+)?"
    rf"(?:pas\s+)?(?:(?:the|la|l['\u2019])\s*)?"
    rf"(?:(?:{_ATTRIBUTE}|mitigation|parade|atténuation|action)\s+(?:of|de)\s+)?"
    rf"(?:(?:{_ATTRIBUTE})\s+{_LEVEL}\s+(?=for\b|pour\b))?"
    rf"(?:(?:for|pour)\s+)?",
    re.IGNORECASE,
)
_JOIN = re.compile(r"\s*(?:[&/]\s*|,\s*(?:(?:and|et)\s+)?|\s+(?:and|et)\s+)", re.IGNORECASE)
_NEGATED = re.compile(r"\b(?:not|never|pas|jamais|aucun|aucune)\b|n['\u2019]t\b", re.IGNORECASE)


def _headers(text: str, names: set[str]) -> list[tuple[int, list[str]]]:
    """Read an optional command and a list of IDs at each clause boundary.

    Args:
        text (str): User answer.
        names (set[str]): Known case-folded IDs.

    Returns:
        list[tuple[int, list[str]]]: Offsets and owners of recognized clauses.
    """
    headers: list[tuple[int, list[str]]] = []
    end = 0
    for boundary in _BOUNDARY.finditer(text):
        if boundary.start() < end:
            continue
        command = _COMMAND.match(text, boundary.end())
        if not command:
            continue
        pos = command.end()
        keys = []
        while token := _TOKEN.match(text, pos):
            key = token[0].casefold()
            if key not in names and not _NUMBERED_RISK.fullmatch(key):
                break
            keys.append(key)
            end = token.end()
            join = _JOIN.match(text, end)
            if not join:
                break
            pos = join.end()
        if not keys:
            continue
        if boundary[0].strip().casefold() in {"and", "et"} and not re.match(
            rf"[\s*]*(?:[:=]|(?:{_ATTRIBUTE}|mitigation|parade|atténuation|action)\b)",
            text[end:],
            re.IGNORECASE,
        ):
            continue
        headers.append((boundary.start(), keys))
    return headers


def _by_risk(text: str, ids: set[str]) -> dict[str, str]:
    """Parse headers at clause boundaries, keeping references inside a measure opaque.

    Args:
        text (str): Original answer.
        ids (set[str]): Known risk identifiers.

    Returns:
        dict[str, str]: Complete passages for each uniquely identified risk.
    """
    names = {key.casefold(): key for key in ids}
    counts = Counter(key.casefold() for key in ids)
    headers = _headers(text, set(names))
    if (
        not headers
        and len(ids) == 1
        and not any(_NUMBERED_RISK.fullmatch(token) for token in _TOKEN.findall(text))
    ):
        return {next(iter(ids)): text}
    results: dict[str, str] = {}
    for index, (start, keys) in enumerate(headers):
        stop = headers[index + 1][0] if index + 1 < len(headers) else len(text)
        passage = text[start:stop].strip().removesuffix(",")
        for key in keys:
            if counts[key] == 1:
                name = names[key]
                results[name] = results.get(name, "") + "\n" + passage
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
    # Labelled measures own their entire body, including negative instructions.
    # Only the remaining prose can supply a rating or ground a model-suggested edit.
    prose = _MEASURE.sub(" ", _plain_labels(text))
    clauses = [
        part
        for part in re.split(r"(?<=[.!?;])\s+|\n+|,\s*(?=but\b|mais\b)", prose, flags=re.IGNORECASE)
        if not _NEGATED.search(re.split(r"\b(?:devient|becomes)\b", part, maxsplit=1, flags=re.IGNORECASE)[0])
    ]
    for key, label in labels.items():
        matches = {
            value.strip().rstrip(".").casefold(): value
            for risk in candidates
            if concrete(value := getattr(risk, key))
            and any(
                re.search(rf"\b(?:{label})\b", part, re.IGNORECASE)
                and re.search(
                    rf"(?<!\w){re.escape(value.strip().rstrip('.'))}(?!\w)",
                    re.sub(r"\b(?:from|de)\s+.+?\s+(?:to|à)\s+", " ", part, flags=re.IGNORECASE),
                    re.IGNORECASE,
                )
                for part in clauses
            )
        }
        if len(matches) == 1:
            values[key] = next(iter(matches.values()))
    return values | _answers(_plain_labels(text), "\n".join(clauses))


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
