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

from brainstorm_agent.core.gate_questions import SIMPLER_OPTION, SUGGEST_OPTION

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


class QuestionAnswer(BaseModel):
    """Option the user chose for one open question, as sent by a client."""

    model_config = ConfigDict(extra="forbid")

    question_id: str = Field(min_length=1, max_length=64)
    question: str = Field(
        min_length=1,
        max_length=2000,
        description="Wording shown with the option: it finds the question again once its id changed.",
    )
    option: str = Field(min_length=1, max_length=2000)


class ChosenAnswer(BaseModel):
    """A structured answer matched with the question it answers."""

    question_id: str
    question: str
    # Wording the question had before any rewrite: the key of its help.
    asked: str
    option: str
    kind: AnswerKind
    # The question is still open on the stage, so the answer can resolve it.
    current: bool


def help_for(question: str, help_items: list[QuestionHelp]) -> QuestionHelp | None:
    """Find the help given to a question, under its original or its rewritten wording.

    Args:
        question (str): Question wording.
        help_items (list[QuestionHelp]): Help kept for the stage.

    Returns:
        QuestionHelp | None: Matching help.
    """
    return next((item for item in help_items if question in {item.asked, item.question}), None)


def match_answers(
    answers: list[QuestionAnswer],
    questions: list[OpenQuestionItem],
    help_items: list[QuestionHelp],
) -> list[ChosenAnswer]:
    """Match each answer with an open question, by id then by the wording that was shown.

    Gate questions get new ids on every turn, so an answer chosen while a turn ran can only be
    found again by its wording. An answer to a question that is no longer open still carries
    information when it is a business answer; a help request on it is dropped.

    Args:
        answers (list[QuestionAnswer]): Answers sent by the client.
        questions (list[OpenQuestionItem]): Open questions of the current stage.
        help_items (list[QuestionHelp]): Help kept for the stage.

    Returns:
        list[ChosenAnswer]: Answers to keep, in the order they were sent.
    """
    chosen = []
    for answer in answers:
        question = next((q for q in questions if q.id == answer.question_id), None) or next(
            (q for q in questions if q.question.strip() == answer.question.strip()),
            None,
        )
        kind = AnswerKind.of(answer.option)
        if question is None and kind is not AnswerKind.VALUE:
            continue
        wording = question.question if question else answer.question.strip()
        given = help_for(wording, help_items)
        chosen.append(
            ChosenAnswer(
                question_id=question.id if question else answer.question_id,
                question=wording,
                asked=given.asked if given else wording,
                option=answer.option.strip(),
                kind=kind,
                current=question is not None,
            ),
        )
    return chosen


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
