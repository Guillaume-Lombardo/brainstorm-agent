"""Answers chosen among the options of an open question, and the help some options ask for.

A clicked option reaches the server as a structured answer, so nothing has to be cut out of
the message text again. A business option is the answer itself; the help options ask the
server for candidate answers or a simpler wording and never answer the question.
"""

from __future__ import annotations

from collections import Counter
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from brainstorm_agent.core.enums import (
    OpenQuestionStatus,
    Stage,
)
from brainstorm_agent.core.gate_questions import SIMPLER_OPTION, SUGGEST_OPTION, gate_check, rule_check
from brainstorm_agent.core.models import QUESTION_TEXT_LIMIT

if TYPE_CHECKING:
    from brainstorm_agent.core.models import OpenQuestionItem, QuestionHelp

# Bounds of the candidate answers a suggestion offers.
MIN_SUGGESTIONS = 2
MAX_SUGGESTIONS = 4


class AnswerKind(StrEnum):
    """What a chosen option does."""

    VALUE = "value"
    SUGGEST = "suggest"
    SIMPLER = "simpler"

    @classmethod
    def of(cls, option: str) -> AnswerKind:
        """Tell a help option from a business answer, in any supported language.

        Args:
            option (str): Option text as offered.

        Returns:
            AnswerKind: Help kind, or `VALUE` for a business answer.
        """
        text = option.strip()
        if text in SUGGEST_OPTION.values():
            return cls.SUGGEST
        if text in SIMPLER_OPTION.values():
            return cls.SIMPLER
        return cls.VALUE


# Longest question or option wording a client may send back with an answer.
ANSWER_TEXT_LIMIT = 20_000


class QuestionAnswer(BaseModel):
    """Option the user chose for one open question, as sent by a client."""

    # A blank option must not pass as an answer: bounds apply to the stripped text.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    question_id: str = Field(min_length=1, max_length=64)
    question: str = Field(
        min_length=1,
        # Gate questions quote what they ask about, such as every contradiction found.
        max_length=ANSWER_TEXT_LIMIT,
        description="Wording shown with the option: it finds the question again once its id changed.",
    )
    option: str = Field(min_length=1, max_length=ANSWER_TEXT_LIMIT)
    stage: Stage | None = Field(
        default=None,
        description="Stage the question was asked for: an answer kept from another stage answers nothing.",
    )
    field: str | None = Field(
        default=None,
        max_length=128,
        description="Stage field of the question: the wording finds it again only for the same field.",
    )


class ChosenAnswer(BaseModel):
    """A structured answer matched with the open question it answers."""

    question_id: str
    question: str
    # Wording the question had before any rewrite: the key of its help.
    asked: str
    option: str
    kind: AnswerKind
    # Stage field the question targets, which follows it when the model rewords it.
    field: str | None = None


def same_field(first: str | None, second: str | None) -> bool:
    """Tell whether two questions may target the same stage field: an unknown field never differs.

    Args:
        first (str | None): Field of one question.
        second (str | None): Field of the other.

    Returns:
        bool: False only for two different known fields.
    """
    return first is None or second is None or first == second


def helped_question(
    item: QuestionHelp,
    questions: list[OpenQuestionItem],
    *,
    by_field: bool = True,
) -> OpenQuestionItem | None:
    """Find the open question a help belongs to.

    In order: the question it was given to, the question the same gate check raised again
    under a new id, then a question about the same field by wording, or by field alone. Help
    given to a rule question, such as a dependency cycle, never moves to another question: once
    the rule passes, the help is gone with it.

    Args:
        item (QuestionHelp): Help kept for the stage.
        questions (list[OpenQuestionItem]): Questions it may belong to.
        by_field (bool): Whether a question about the same field, worded differently, counts.

    Returns:
        OpenQuestionItem | None: Open question the help belongs to.
    """
    candidates = [q for q in questions if q.status is OpenQuestionStatus.OPEN]
    same = next((q for q in candidates if item.question_id and q.id == item.question_id), None)
    if same is not None:
        return same
    rule = rule_check(item.question_id, item.field)
    if rule is not None:
        return next((q for q in candidates if rule_check(q.id, q.field) == rule), None)
    free = [q for q in candidates if rule_check(q.id, q.field) is None]
    check = gate_check(item.question_id)
    again = next((q for q in free if check is not None and gate_check(q.id) == check), None)
    if again is not None:
        return again
    worded = sorted(
        (q for q in free if q.question in {item.asked, item.question} and same_field(q.field, item.field)),
        key=lambda q: q.field != item.field,
    )
    if worded:
        return worded[0]
    if by_field and item.field is not None:
        return next((q for q in free if q.field == item.field), None)
    return None


def help_for(question: OpenQuestionItem, help_items: list[QuestionHelp]) -> QuestionHelp | None:
    """Find the help an open question carries.

    Args:
        question (OpenQuestionItem): Open question.
        help_items (list[QuestionHelp]): Help kept for the stage.

    Returns:
        QuestionHelp | None: Its help.
    """
    return next(
        (item for item in help_items if helped_question(item, [question], by_field=False) is question),
        None,
    )


def _offered(question: OpenQuestionItem, option: str, kind: AnswerKind) -> bool:
    """Tell whether an option can answer a question: help always can, a value must be offered.

    Args:
        question (OpenQuestionItem): Open question.
        option (str): Chosen option, stripped.
        kind (AnswerKind): What the option does.

    Returns:
        bool: Whether the option belongs to the question.
    """
    return kind is not AnswerKind.VALUE or option in {item.strip() for item in question.options}


def match_answers(
    answers: list[QuestionAnswer],
    questions: list[OpenQuestionItem],
    help_items: list[QuestionHelp],
    stage: Stage,
) -> list[ChosenAnswer]:
    """Match each answer with an open question, by id then by the wording that was shown.

    Gate questions get new ids on every turn, so an answer chosen while a turn ran can only be
    found again by its wording, and only when it names the stage it was chosen on, the same
    field, and the wording was shown whole and is the only one of its kind. An answer
    counts only for an open question of the current stage, with an option that question offers:
    anything else is dropped, so it can neither resolve a question nor reach the model. When
    several answers reach the same question, the last one chosen wins.

    Args:
        answers (list[QuestionAnswer]): Answers sent by the client.
        questions (list[OpenQuestionItem]): Open questions of the current stage.
        help_items (list[QuestionHelp]): Help kept for the stage.
        stage (Stage): Current stage.

    Returns:
        list[ChosenAnswer]: Answers to keep, in the order they were last chosen.
    """
    questions = [q for q in questions if q.status is OpenQuestionStatus.OPEN]
    chosen: dict[str, ChosenAnswer] = {}
    for answer in answers:
        if answer.stage not in {None, stage}:
            continue
        kind = AnswerKind.of(answer.option)
        question = next((q for q in questions if q.id == answer.question_id), None)
        if question is None and answer.stage is not None:
            # Questions may get new ids every turn: the wording finds one again, if only one has it
            # for the same field. A wording cut to its display limit may hide a change: never.
            same = [
                q
                for q in questions
                if q.question.strip() == answer.question
                and q.field == answer.field
                and len(q.question) < QUESTION_TEXT_LIMIT
            ]
            question = same[0] if len(same) == 1 else None
        if question is None or not _offered(question, answer.option, kind):
            continue
        given = help_for(question, help_items)
        chosen.pop(question.id, None)
        chosen[question.id] = ChosenAnswer(
            question_id=question.id,
            question=question.question,
            asked=given.asked if given else question.question,
            option=answer.option,
            kind=kind,
            field=question.field,
        )
    return list(chosen.values())


def asks_only_help(typed: str, answers: list[ChosenAnswer]) -> bool:
    """Tell whether a turn only asks for help: nothing typed, no business answer.

    Args:
        typed (str): Stripped typed text.
        answers (list[ChosenAnswer]): Answers kept for the turn.

    Returns:
        bool: True when the turn has nothing for the model to analyse.
    """
    return not typed and bool(answers) and all(item.kind is not AnswerKind.VALUE for item in answers)


def answers_text(answers: list[ChosenAnswer]) -> str:
    """Write the chosen options as the user message shown in the conversation.

    The questions are already in the reply above: one line per option is enough, with the
    number of questions it answers.

    Args:
        answers (list[ChosenAnswer]): Chosen answers.

    Returns:
        str: One line per distinct option.
    """
    counts = Counter(answer.option for answer in answers)
    return "\n".join(
        option if count == 1 else f"{option} ({count} questions)" for option, count in counts.items()
    )


def apply_help(questions: list[OpenQuestionItem], help_items: list[QuestionHelp]) -> list[QuestionHelp]:
    """Give the open questions the help kept for them, and keep only the help still in use.

    Each help goes to one open question (see `helped_question`), the most recent help first,
    and remembers the id of that question.

    Args:
        questions (list[OpenQuestionItem]): Open questions, updated in place.
        help_items (list[QuestionHelp]): Help kept for the stage, most recent first.

    Returns:
        list[QuestionHelp]: Help given to an open question, in the order given.
    """
    kept: list[QuestionHelp] = []
    taken: set[str] = set()
    for item in help_items:
        question = helped_question(item, [q for q in questions if q.id not in taken])
        if question is None:
            continue
        taken.add(question.id)
        question.question = item.question
        question.options = list(item.options)
        question.recommended_option = item.recommended_option
        kept.append(item.model_copy(update={"question_id": question.id}))
    return kept


def answers_context(answers: list[ChosenAnswer]) -> str:
    """Write the chosen answers for the model, each with its question.

    Args:
        answers (list[ChosenAnswer]): Chosen answers.

    Returns:
        str: Model context, empty without answers.
    """
    sections = []
    values = [answer for answer in answers if answer.kind is AnswerKind.VALUE]
    if values:
        sections.append(
            "Answers the user chose in the interface:\n"
            + "\n".join(f"- Question: {item.question}\n  Answer: {item.option}" for item in values),
        )
    for kind, intro in (
        (
            AnswerKind.SUGGEST,
            "The user asked for candidate answers to choose from (the server prepares them) for:",
        ),
        (AnswerKind.SIMPLER, "The user asked for a simpler wording (the server prepares it) of:"),
    ):
        asked = [item.question for item in answers if item.kind is kind]
        if asked:
            sections.append(intro + "\n" + "\n".join(f"- {question}" for question in asked))
    return "\n\n".join(sections)


def usable_help(kind: AnswerKind, question: str, options: list[str]) -> bool:
    """Tell whether prepared help gives the user something: candidates, or a new wording.

    Args:
        kind (AnswerKind): Help asked for.
        question (str): Rewritten wording, for a simpler question.
        options (list[str]): Candidate answers, for a suggestion.

    Returns:
        bool: Whether the help can be shown.
    """
    if kind is AnswerKind.SUGGEST:
        return bool(clean_suggestions(options))
    return bool(question.split())


def clean_suggestions(options: list[str]) -> list[str]:
    """Keep distinct, non-empty candidate answers, within the suggestion bounds.

    Args:
        options (list[str]): Candidate answers from the model.

    Returns:
        list[str]: Usable candidates, empty when too few remain.
    """
    kept = list(dict.fromkeys(text for option in options if (text := " ".join(option.split()))))
    kept = [option for option in kept if AnswerKind.of(option) is AnswerKind.VALUE][:MAX_SUGGESTIONS]
    return kept if len(kept) >= MIN_SUGGESTIONS else []
