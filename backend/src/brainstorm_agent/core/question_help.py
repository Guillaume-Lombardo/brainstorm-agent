"""Match stored help to open questions and apply it once."""

from __future__ import annotations

from typing import TYPE_CHECKING

from brainstorm_agent.core.enums import Language, OpenQuestionStatus
from brainstorm_agent.core.gate_questions import CONFLICT_DEFER_INDEX, GATE_ID_PREFIX, gate_check, rule_check
from brainstorm_agent.core.questions import RISK_ACKNOWLEDGEMENT

if TYPE_CHECKING:
    from brainstorm_agent.core.questions import OpenQuestionItem, QuestionHelp


def same_field(first: str | None, second: str | None) -> bool:
    """Tell whether two questions may target the same stage field: an unknown field never differs.

    Args:
        first (str | None): Field of one question.
        second (str | None): Field of the other.

    Returns:
        bool: False only for two different known fields.
    """
    return first is None or second is None or first == second


def _anchored(item: QuestionHelp, candidates: list[OpenQuestionItem]) -> OpenQuestionItem | None:
    """Find the question a help was given to, or the same gate check raised again.

    Args:
        item (QuestionHelp): Help kept for the stage.
        candidates (list[OpenQuestionItem]): Open questions still without help.

    Returns:
        OpenQuestionItem | None: Question it was given to.
    """
    same = next((q for q in candidates if item.question_id and q.id == item.question_id), None)
    if same is not None:
        return same
    check = gate_check(item.question_id)
    return next((q for q in candidates if check is not None and gate_check(q.id) == check), None)


def _moves(item: QuestionHelp) -> bool:
    """Tell whether a help may follow its field: help on a rule question stays with that rule.

    Args:
        item (QuestionHelp): Help kept for the stage.

    Returns:
        bool: Risk questions and rule checks require an exact anchor.
    """
    return item.field != "risks_by_category" and rule_check(item.question_id, item.field) is None


def _worded(item: QuestionHelp, candidates: list[OpenQuestionItem]) -> OpenQuestionItem | None:
    """Find a question worded as the help was asked or rewritten, for the same field.

    Args:
        item (QuestionHelp): Help that may follow its field.
        candidates (list[OpenQuestionItem]): Open questions still without help.

    Returns:
        OpenQuestionItem | None: Question worded alike.
    """
    # Older gate ids still have the prefix, even when they name no check.
    if not (item.question_id or "").startswith(GATE_ID_PREFIX):
        candidates = [q for q in candidates if q.conflict is None]
    words = {item.asked, item.question}
    free = sorted(
        (
            q
            for q in candidates
            if rule_check(q.id, q.field) is None and q.question in words and same_field(q.field, item.field)
        ),
        key=lambda q: q.field != item.field,
    )
    if free:
        return free[0]
    if gate_check(item.question_id) is not None:
        return None
    # Help kept by an older version names no check: the rule question with its exact wording and
    # field is the one, if only one has them.
    ruled = [q for q in candidates if rule_check(q.id, q.field) is not None and q.question in words]
    ruled = [q for q in ruled if q.field == item.field]
    return ruled[0] if len(ruled) == 1 else None


def _by_field(item: QuestionHelp, candidates: list[OpenQuestionItem]) -> OpenQuestionItem | None:
    """Find a question about the same field, worded differently.

    Args:
        item (QuestionHelp): Help that may follow its field.
        candidates (list[OpenQuestionItem]): Open questions still without help.

    Returns:
        OpenQuestionItem | None: Question about the field.
    """
    if item.field is None:
        return None
    return next((q for q in candidates if rule_check(q.id, q.field) is None and q.field == item.field), None)


def helped_question(item: QuestionHelp, questions: list[OpenQuestionItem]) -> OpenQuestionItem | None:
    """Find the open question one help, or help request, is about.

    Args:
        item (QuestionHelp): Help, or help request.
        questions (list[OpenQuestionItem]): Questions it may be about.

    Returns:
        OpenQuestionItem | None: Open question it is about.
    """
    candidates = [q for q in questions if q.status is OpenQuestionStatus.OPEN and not q.risk_choice]
    found = _anchored(item, candidates)
    if found is None and _moves(item):
        found = _worded(item, candidates) or _by_field(item, candidates)
    return found


def assign_help(
    questions: list[OpenQuestionItem],
    help_items: list[QuestionHelp],
) -> list[tuple[QuestionHelp, OpenQuestionItem]]:
    """Give each help one open question, over all of them at once.

    In order, for all the help: the question it was given to or the same gate check raised
    again, then a question worded alike for the same field, then a question about the same field.
    Help on a rule question, such as a dependency cycle, never moves to another question: once
    the rule passes, the help is gone with it. Within each step, the most recent help goes first.

    Args:
        questions (list[OpenQuestionItem]): Questions of the stage.
        help_items (list[QuestionHelp]): Help kept for the stage, most recent first.

    Returns:
        list[tuple[QuestionHelp, OpenQuestionItem]]: Each help with its question, in the order given.
    """
    candidates = [q for q in questions if q.status is OpenQuestionStatus.OPEN and not q.risk_choice]
    found: dict[int, OpenQuestionItem] = {}
    for step in (_anchored, _worded, _by_field):
        for index, item in enumerate(help_items):
            if index in found or (step is not _anchored and not _moves(item)):
                continue
            taken = {q.id for q in found.values()}
            question = step(item, [q for q in candidates if q.id not in taken])
            if question is not None:
                found[index] = question
    return [(item, found[index]) for index, item in enumerate(help_items) if index in found]


def _offer_risk_acknowledgement(questions: list[OpenQuestionItem], language: Language) -> None:
    """Let users explicitly close unbound unknowns without supplying a risk value.

    Args:
        questions (list[OpenQuestionItem]): Questions remaining after the rules and help.
        language (Language): Session language.
    """
    for q in questions:
        if q.unknown and q.field == "risks_by_category" and not gate_check(q.id) and not q.risk_choice:
            q.options = [o for o in q.options if o not in RISK_ACKNOWLEDGEMENT.values()]
            q.options.append(RISK_ACKNOWLEDGEMENT[language])


def apply_help(
    questions: list[OpenQuestionItem],
    help_items: list[QuestionHelp],
    *,
    language: Language = Language.EN,
) -> list[QuestionHelp]:
    """Give the open questions the help kept for them, and keep only the help still in use.

    Each help goes to one open question (see `assign_help`) and remembers its id.

    Args:
        questions (list[OpenQuestionItem]): Open questions, updated in place.
        help_items (list[QuestionHelp]): Help kept for the stage, most recent first.
        language (Language): Session language for the register acknowledgement.

    Returns:
        list[QuestionHelp]: Help given to an open question, in the order given.
    """
    kept = []
    for item, question in assign_help(questions, help_items):
        # Validated again, so the options asking for help among the new ones stay typed as help.
        helped = question.model_validate({
            **question.model_dump(),
            "question": item.question,
            "options": list(item.options),
            "recommended_option": item.recommended_option,
        })
        # The analysis marked the options it offered, not others the help wrote in their place.
        offered = {option.strip() for option in question.options}
        question.options_are_items = question.options_are_items and all(
            option.strip() in offered for option in helped.options
        )
        # A simpler question retains the original choices, even across a change of language.
        if question.conflict and not item.suggested and len(helped.options) > CONFLICT_DEFER_INDEX:
            question.conflict.defer_option = helped.options[CONFLICT_DEFER_INDEX]
        question.question, question.options = helped.question, helped.options
        question.recommended_option, question.help_options = helped.recommended_option, helped.help_options
        kept.append(item.model_copy(update={"question_id": question.id}))
    _offer_risk_acknowledgement(questions, language)
    return kept
