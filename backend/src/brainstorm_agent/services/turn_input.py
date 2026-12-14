"""Adapt text-only proposal replies at the shared chat and turn API ingress."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING

from brainstorm_agent.core.answer_text import answers_context, answers_text
from brainstorm_agent.core.answers import (
    AnswerKind,
    ChosenAnswer,
    ProposalAction,
    QuestionAnswer,
    asks_only_help,
    chosen_answer,
    match_answers,
)
from brainstorm_agent.core.enums import Language, OpenQuestionStatus, Stage
from brainstorm_agent.core.gate_questions import gate_id, is_proposal_question, proposal_question_wordings
from brainstorm_agent.core.gate_wording import PROPOSAL_QUESTION
from brainstorm_agent.core.language import session_language
from brainstorm_agent.core.partial_coverage import proposed_fields
from brainstorm_agent.core.question_help import assign_help
from brainstorm_agent.core.stage_contracts import PITCH_ANALYSIS_FIELDS
from brainstorm_agent.exceptions import ConflictError

if TYPE_CHECKING:
    from brainstorm_agent.core.models import BrainstormSessionState, StageState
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


@dataclass(frozen=True)
class TurnText:
    """What a turn shows in the conversation and what the model reads."""

    answers: list[ChosenAnswer]
    # What the user typed.
    typed: str
    # The typed text, then one line per chosen option.
    shown: str
    # The typed text and each chosen answer with its question; None when the assistant opens.
    model_input: str | None

    @classmethod
    def read(
        cls,
        state: BrainstormSessionState,
        content: str | None,
        answers: list[QuestionAnswer],
    ) -> TurnText:
        """Match the chosen options with the open questions of the current stage.

        Args:
            state (BrainstormSessionState): Session state.
            content (str | None): Typed text, or None when the assistant opens the stage.
            answers (list[QuestionAnswer]): Options chosen for open questions.

        Returns:
            TurnText: Texts of the turn.

        Raises:
            questions_closed: The turn only answers questions that are no longer open.
        """
        stage_state = state.stage_states.get(state.current_stage.value)
        questions = stage_state.open_questions if stage_state else []
        if state.current_stage is Stage.STAGE_0_PITCH:
            questions = [q for q in questions if q.field not in PITCH_ANALYSIS_FIELDS]
        chosen = match_answers(
            answers,
            questions,
            stage_state.question_help if stage_state else [],
            state.current_stage,
            session_language(content or "", state.transcript),
        )
        typed = (content or "").strip()
        # Fields several open questions ask about: a help line names its question by its wording.
        fields = Counter(
            item.field for item in questions if item.field and item.status is not OpenQuestionStatus.RESOLVED
        )
        shared = {field for field, count in fields.items() if count > 1}
        shown = "\n\n".join(part for part in (typed, answers_text(chosen, shared)) if part)
        if answers and not shown:
            raise ConflictError.questions_closed()
        model_input = (
            None
            if content is None
            else "\n\n".join(part for part in (typed, answers_context(chosen)) if part)
        )
        return cls(answers=chosen, typed=typed, shown=shown, model_input=model_input)

    @property
    def asks_only_help(self) -> bool:
        """Whether the user typed nothing and only asked for help on questions.

        Returns:
            bool: True when the turn has nothing for the model to analyse.
        """
        return asks_only_help(self.typed, self.answers)
