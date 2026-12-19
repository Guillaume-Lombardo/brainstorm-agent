"""Build the open questions raised by the coded stage gate, with their stable ids.

The gate decision stays in `core/validation.py` and the localized wording in
`core/gate_wording.py`; this module turns each failed requirement into a question a user
can answer, in the session language (decision D3).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import TYPE_CHECKING, cast
from uuid import uuid4

from brainstorm_agent.core.enums import Language, OpenQuestionStatus
from brainstorm_agent.core.facts import statement_key
from brainstorm_agent.core.gate_wording import (
    FIELD_QUESTIONS,
    PARTIAL_WHY,
    PROPOSAL_QUESTION,
    RULE_QUESTIONS,
    Wording,
)
from brainstorm_agent.core.models import CoverageStatus
from brainstorm_agent.core.partial_coverage import proposed_fields
from brainstorm_agent.core.questions import ConflictQuestion, OpenQuestionItem
from brainstorm_agent.core.vocabulary import check_text

if TYPE_CHECKING:
    from brainstorm_agent.core.models import StageState, StageValidationResult
    from brainstorm_agent.core.partial_coverage import PartialCoverage
    from brainstorm_agent.core.questions import QuestionHelp

GATE_ID_PREFIX = "gate:"
CONFLICT_DEFER_INDEX = 2
# `gate:` + 31 characters fits the 36-character `open_questions.id` column: 16 hex characters name
# the check that raised the question, so it is found again under the next turn's id, then `-`
# (older ids were 31 random hex characters) and 14 random ones, which keep ids unique. The check
# key is 4 characters for the rule and 12 for what the rule was checked on: two different failures
# of one rule practically never share a key.
GATE_CHECK_LENGTH = 16
GATE_RULE_LENGTH = 4
GATE_CHECK_END = "-"
GATE_RANDOM_LENGTH = 14


def _question(
    wording: Wording,
    *,
    language: Language,
    why: str,
    target: str | None,
    **values: str,
) -> OpenQuestionItem:
    options = list(wording.options[language])
    return OpenQuestionItem(
        question=wording.question[language].format(**values),
        why_it_matters=why,
        options=options,
        recommended_option=options[0],
        field=target,
    )


def is_proposal_question(question_id: str, question: str) -> bool:
    """Tell whether a question is the one confirming every proposal, not one worded the same way.

    Args:
        question_id (str): Question id.
        question (str): Question wording.

    Returns:
        bool: True for the proposal question, or an older gate question with its wording.
    """
    if gate_rule(question_id) == gate_rule(gate_id("proposal")):
        return True
    older = question_id.startswith(GATE_ID_PREFIX) and gate_check(question_id) is None
    return older and question in PROPOSAL_QUESTION.question.values()


def proposal_question_wordings(help_items: list[QuestionHelp]) -> set[str]:
    """Give each wording the proposal question was shown in: as written, or reworded on request.

    Args:
        help_items (list[QuestionHelp]): Help kept for the stage.

    Returns:
        set[str]: Wordings of the proposal question.
    """
    wordings = set(PROPOSAL_QUESTION.question.values())
    return wordings | {item.question.strip() for item in help_items if item.asked.strip() in wordings}


def duplicate_proposal_question(question: OpenQuestionItem, help_items: list[QuestionHelp]) -> bool:
    """Tell whether a question only copies the proposal question, as the analysis once asked it.

    Args:
        question (OpenQuestionItem): Open question.
        help_items (list[QuestionHelp]): Help kept for the stage, with the wording first asked.

    Returns:
        bool: True for a question worded as the proposal question, even reworded on request, that
            is not the proposal question.
    """
    asked = next((item.asked for item in help_items if item.question_id == question.id), question.question)
    wordings = proposal_question_wordings(help_items)
    return bool({question.question.strip(), asked.strip()} & wordings) and not is_proposal_question(
        question.id,
        asked,
    )


def _digest(text: str, length: int) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:length]


def _check_key(check: str, checked_on: str = "") -> str:
    rule = _digest(check, GATE_RULE_LENGTH)
    return rule + _digest(checked_on, GATE_CHECK_LENGTH - GATE_RULE_LENGTH)


def gate_id(check: str, checked_on: str = "") -> str:
    """Give a question raised by a gate check a new id that names the check.

    Args:
        check (str): Readiness check id, such as `field:slices` or `acyclic_dependencies`.
        checked_on (str): What the check failed on, for a rule question: its help leaves once
            that changes.

    Returns:
        str: Question id.
    """
    key = _check_key(check, checked_on)
    return f"{GATE_ID_PREFIX}{key}{GATE_CHECK_END}{uuid4().hex[:GATE_RANDOM_LENGTH]}"


def gate_check(question_id: str | None) -> str | None:
    """Read the key of the gate check that raised a question, from its id.

    Args:
        question_id (str | None): Question id.

    Returns:
        str | None: Check key, or None for a question the model asked or a gate question saved
            by an older version, whose id names no check.
    """
    if not question_id or not question_id.startswith(GATE_ID_PREFIX):
        return None
    key, end, rest = question_id[len(GATE_ID_PREFIX) :].partition(GATE_CHECK_END)
    if not end or len(key) != GATE_CHECK_LENGTH or len(rest) != GATE_RANDOM_LENGTH:
        return None
    return key


def gate_rule(question_id: str | None) -> str | None:
    """Read the key of the rule that raised a question, whatever it was checked on.

    Args:
        question_id (str | None): Question id.

    Returns:
        str | None: Rule key, or None for a question whose id names no check.
    """
    check = gate_check(question_id)
    return check[:GATE_RULE_LENGTH] if check else None


def rule_check(question_id: str | None, field: str | None) -> str | None:
    """Read the gate rule a question belongs to, unless that rule only asks for its field.

    A question asking for a field may be asked again by the model or the gate in other words;
    a rule question, such as a dependency cycle, is about that rule alone.

    Args:
        question_id (str | None): Question id.
        field (str | None): Stage field of the question.

    Returns:
        str | None: Rule check key, or None for a question about its field.
    """
    check = gate_check(question_id)
    if check is None or (field is not None and check == _check_key(f"field:{field}")):
        return None
    return check


def field_question(name: str, *, language: Language, partial_reason: str | None = None) -> OpenQuestionItem:
    """Phrase the question asking for one stage field.

    Args:
        name (str): Stage field name.
        language (Language): Session language.
        partial_reason (str | None): Why the current value is only partial.

    Returns:
        OpenQuestionItem: Blocking question targeting the field.
    """
    wording = FIELD_QUESTIONS[name]
    why = (
        PARTIAL_WHY[language].format(reason=partial_reason.strip())
        if partial_reason and partial_reason.strip()
        else wording.why[language]
    )
    return _question(wording, language=language, why=why, target=name)


def _proposed_values(proposed: set[str], checked_on: Mapping[str, object] | None) -> str:
    """Name what a proposal question proposes: each proposed field with its value.

    Args:
        proposed (set[str]): Proposed fields.
        checked_on (Mapping[str, object] | None): Fields the gate was checked on.

    Returns:
        str: Stable text of the proposed values.
    """
    fields = (checked_on or {}).get("fields")
    values = cast("Mapping[str, object]", fields) if isinstance(fields, Mapping) else {}
    return json.dumps({name: values.get(name) for name in sorted(proposed)}, sort_keys=True, default=str)


def gate_questions(  # ruff: ignore[too-many-parameters] - the gate inputs, as for validate_stage
    validation: StageValidationResult,
    *,
    language: Language,
    partial_fields: Mapping[str, PartialCoverage],
    contradictions: list[str],
    model_questions: list[OpenQuestionItem],
    checked_on: Mapping[str, object] | None = None,
) -> list[OpenQuestionItem]:
    """Phrase each failed readiness check as one answerable question.

    A check is skipped when an open model question already targets its field, and a rule is
    skipped when its own field is already asked for.

    Args:
        validation (StageValidationResult): Authoritative gate result.
        language (Language): Session language.
        partial_fields (Mapping[str, PartialCoverage]): Partial coverage reasons by field.
        contradictions (list[str]): Unresolved contradictions.
        model_questions (list[OpenQuestionItem]): Questions already asked by the model.
        checked_on (Mapping[str, object] | None): Fields of the stage and of the earlier stages
            the rules were checked on.

    Returns:
        list[OpenQuestionItem]: Gate questions with `gate:` identifiers.
    """
    asked = {q.field for q in model_questions if q.field and q.status is OpenQuestionStatus.OPEN}
    failed = [item for item in validation.readiness if not item.passed and item.id != "blocking_questions"]
    # A rule alone can make a field partial. Ask its specific question instead of asking
    # for the field again. Missing values and explicit analysis gaps keep their own questions.
    failed_fields = {item.id.removeprefix("field:") for item in failed if item.id.startswith("field:")}
    failed_fields.intersection_update(set(validation.missing_fields) | partial_fields.keys())
    proposed = {
        name
        for name in failed_fields & proposed_fields(partial_fields)
        if validation.coverage.get(name) is CoverageStatus.PARTIAL
    }
    failed = [item for item in failed if item.id.removeprefix("field:") not in proposed]
    # Whole, before any wording cuts it: two different failures never share a key.
    checked = json.dumps(
        {**(checked_on or {}), "contradictions": contradictions},
        sort_keys=True,
        default=str,
    )
    questions = []
    if proposed:
        # One question for the whole proposal instead of one per field.
        questions.append(
            _question(
                PROPOSAL_QUESTION,
                language=language,
                why=PROPOSAL_QUESTION.why[language],
                target=None,
                # Named by what it proposes: a confirmation shown before another proposal came finds
                # this question no more and confirms nothing it never showed.
            ).model_copy(update={"id": gate_id("proposal", _proposed_values(proposed, checked_on))}),
        )
    for item in failed:
        if item.id.startswith("field:"):
            name = item.id.removeprefix("field:")
            if name not in failed_fields:
                continue
            partial = validation.coverage.get(name) is CoverageStatus.PARTIAL
            question = field_question(
                name,
                language=language,
                partial_reason=partial_fields[name].reason if partial else None,
            )
        else:
            wording = RULE_QUESTIONS[item.id]
            if wording.target in failed_fields:
                continue
            question = _question(
                wording,
                language=language,
                why=check_text(item, language) if item.id == "backlog_references" else wording.why[language],
                target=wording.target,
                items="; ".join(contradictions),
            )
            if item.id == "contradictions":
                question.conflict = ConflictQuestion(
                    statements=contradictions,
                    defer_option=question.options[CONFLICT_DEFER_INDEX],
                )
        # Only the register gate carries the per-gap resolution controls.
        coverage_gate = item.id == "field:risks_by_category" and "risks_by_category" in partial_fields
        if question.field in asked and not coverage_gate:
            continue
        # A rule question is about what makes its rule fail, such as the objectives without a
        # figure or the conflicting statements: its help must not follow it once those change.
        on = "" if item.id.startswith("field:") else checked
        questions.append(question.model_copy(update={"id": gate_id(item.id, on)}))
    return questions


def upgrade_conflicts(stage: StageState) -> None:
    """Decode old conflict wording only here, when reading a stage saved without typed conflicts.

    Open questions covered all standing contradictions. Before deferrals were stored separately,
    the last answered question could cover fewer, so recover its list only if unambiguous.

    Args:
        stage (StageState): Stage to upgrade in place before the next turn.
    """
    legacy = [q for q in stage.open_questions if "conflict" not in q.model_fields_set]
    infer = stage.deferred_contradictions is None
    if infer:
        stage.deferred_contradictions = []
    if not stage.contradictions or not (legacy or infer):
        return

    # These are the saved formats, independent of today's translations.
    formats = {
        "These statements conflict: ": (
            ". Which one is correct?",
            "Both, depending on the context: I will explain",
        ),
        "Ces informations se contredisent : ": (
            ". Laquelle est la bonne ?",
            "Les deux, selon le contexte : je précise",
        ),
    }
    originals = {item.question_id: item.asked for item in stage.question_help}
    rule = _digest("contradictions", GATE_RULE_LENGTH)

    def was_conflict(key: str, text: str) -> bool:
        check = gate_rule(key)
        return check == rule or (
            check is None
            and key.startswith(GATE_ID_PREFIX)
            and originals.get(key, text).startswith(tuple(formats))
        )

    for question in (q for q in legacy if was_conflict(q.id, q.question)):
        text = originals.get(question.id, question.question)
        # Help may have kept the options in a different language from the original question.
        offered = next((option for _, option in formats.values() if option in question.options), None)
        defer = offered or next(
            (option for head, (_, option) in formats.items() if text.startswith(head)),
            "",
        )
        question.conflict = ConflictQuestion(statements=stage.contradictions, defer_option=defer)
    if not infer or not any(q.conflict for q in stage.open_questions):
        return
    answer = next(
        (a for a in reversed(stage.clarifications) if was_conflict(a.question_id, a.question)),
        None,
    )
    if answer is None or not any(
        statement_key(answer.answer) == statement_key(option) for _, option in formats.values()
    ):
        return

    # A clipped or ambiguous list keeps every statement. A statement can itself contain "; ".
    stage.deferred_contradictions = list(stage.contradictions)
    text = originals.get(answer.question_id, answer.question)
    listed = next(
        (
            text[len(head) : -len(tail)]
            for head, (tail, _) in formats.items()
            if text.startswith(head) and text.endswith(tail)
        ),
        None,
    )
    if listed is None:
        return
    listed += "; "
    # Count at most two readings of each suffix, starting with the empty suffix.
    candidates = set(stage.contradictions) - {""}
    readings: dict[int, list[list[str]]] = {len(listed): [[]]}
    for start in range(len(listed) - 1, -1, -1):
        readings[start] = [
            [item, *rest]
            for item in candidates
            if listed.startswith(item + "; ", start)
            for rest in readings.get(start + len(item) + 2, [])
        ][:2]
    if len(readings[0]) == 1:
        stage.deferred_contradictions = [item for item in stage.contradictions if item in readings[0][0]]
