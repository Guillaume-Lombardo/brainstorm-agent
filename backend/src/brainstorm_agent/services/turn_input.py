"""Adapt text-only proposal replies at the shared chat and turn API ingress."""

from __future__ import annotations

from itertools import pairwise
from typing import TYPE_CHECKING

from brainstorm_agent.core.answers import AnswerKind, ChosenAnswer, ProposalAction, assign_help, chosen_answer
from brainstorm_agent.core.enums import Language
from brainstorm_agent.core.gate_questions import (
    PROPOSAL_QUESTION,
    gate_id,
    is_proposal_question,
    proposal_question_wordings,
)
from brainstorm_agent.core.partial_coverage import proposed_fields

if TYPE_CHECKING:
    from brainstorm_agent.core.models import StageState
    from brainstorm_agent.graph.state import ProposalTurnInput


def proposal_turn_input(
    typed: str,
    previous: StageState | None,
    answers: list[ChosenAnswer],
    *,
    has_comments: bool = False,
) -> ProposalTurnInput:
    """Translate a pasted proposal question or confirmation into turn input.

    Keep the raw text for the transcript, language detection and provider context. A bare
    confirmation acts as a click. A confirmation in a longer message only confirms proposals.

    Args:
        typed (str): Original user text.
        previous (StageState | None): Current stage, from the locked session.
        answers (list[ChosenAnswer]): Choices matched against that stage.
        has_comments (bool): Whether the analysis has section comments to read.

    Returns:
        ProposalTurnInput: Structured choices and whether the text adds project information.
    """
    lines = [line.strip() for line in typed.splitlines() if line.strip()]
    options = PROPOSAL_QUESTION.options
    questions = PROPOSAL_QUESTION.question
    confirming = {choices[0] for choices in options.values()}
    words = confirming | set(questions.values())
    confirms = any(
        lines == [choices[0]] or (questions[language], choices[0]) in pairwise(lines)
        for language, choices in options.items()
    )
    bare_confirmation = confirms and all(line in words for line in lines)
    wordings = proposal_question_wordings(previous.question_help if previous else [])
    copy = bool(lines) and all(line in wordings for line in lines)
    quiet = bare_confirmation or copy if previous else bool(lines) and all(line in words for line in lines)

    confirmation = _confirmation(previous, answers) if confirms and previous else None
    if (
        confirmation
        and previous
        and bare_confirmation
        and not has_comments
        and any(q.id == confirmation.question_id for q in previous.open_questions)
    ):
        answers = [*answers, confirmation]
        confirmation = None
    return {
        "quiet_text": quiet,
        "answers": [answer.model_dump(mode="json") for answer in answers],
        "typed_confirmation": confirmation.model_dump(mode="json") if confirmation else None,
    }


def _confirmation(previous: StageState, answers: list[ChosenAnswer]) -> ChosenAnswer | None:
    """Bind the confirmation to the proposal question if the user left it unanswered.

    Args:
        previous (StageState): Current stage.
        answers (list[ChosenAnswer]): Choices already matched for the turn.

    Returns:
        ChosenAnswer | None: Confirmation of the current proposal, if available.
    """
    originals = {
        question.id: help_item.asked
        for help_item, question in assign_help(previous.open_questions, previous.question_help)
    }
    for question in previous.open_questions:
        asked = originals.get(question.id, question.question)
        if not is_proposal_question(question.id, asked):
            continue
        if any(answer.question_id == question.id for answer in answers):
            return None
        language = next(
            (lang for lang, text in PROPOSAL_QUESTION.question.items() if text == asked),
            Language.EN,
        )
        return chosen_answer(question, PROPOSAL_QUESTION.options[language][0], asked=asked)
    if not proposed_fields(previous.partial_fields):
        return None
    # Some earlier states held proposals without keeping the gate question.
    return ChosenAnswer(
        question_id=gate_id("proposal"),
        question=PROPOSAL_QUESTION.question[Language.EN],
        asked=PROPOSAL_QUESTION.question[Language.EN],
        option=PROPOSAL_QUESTION.options[Language.EN][0],
        kind=AnswerKind.VALUE,
        proposal_action=ProposalAction.CONFIRM,
    )
