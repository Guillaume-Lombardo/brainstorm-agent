"""Shared builders for the graph node tests."""

from __future__ import annotations

import asyncio
from typing import Any

from brainstorm_agent.core.answers import ChosenAnswer, chosen_answer
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.gate_questions import gate_id
from brainstorm_agent.core.gate_wording import PROPOSAL_QUESTION
from brainstorm_agent.core.models import AssistantAnalysis, BrainstormSessionState, StageState
from brainstorm_agent.core.partial_coverage import PartialCoverage, PartialStatus
from brainstorm_agent.core.questions import SIMPLER_OPTION, OpenQuestionItem, QuestionHelp
from brainstorm_agent.core.stage_contracts import (
    ProblemFields,
)
from brainstorm_agent.graph.nodes import (
    make_extract_node,
    make_help_node,
)
from brainstorm_agent.graph.state import TurnGraphState  # ruff: ignore[typing-only-first-party-import]
from brainstorm_agent.services.llm_client import FakeBrainstormLLM
from brainstorm_agent.services.prompt_loader import PromptLoader
from brainstorm_agent.services.turn_input import proposal_turn_input

TODAY = "Nous voulons réduire le temps de qualification des prospects."


def click_on(question: OpenQuestionItem, option: str) -> ChosenAnswer:
    """Build the answer a click on an option sends for a question.

    Args:
        question (OpenQuestionItem): Question answered.
        option (str): Option chosen.

    Returns:
        ChosenAnswer: Matched answer.
    """
    return chosen_answer(question, option)


def suggested_help(question: OpenQuestionItem, *candidates: str) -> QuestionHelp:
    """Build the help a request for suggested answers left on a question.

    Args:
        question (OpenQuestionItem): Question helped.
        candidates (str): Answers suggested.

    Returns:
        QuestionHelp: Help kept for the question.
    """
    return QuestionHelp(
        asked=question.question,
        question=question.question,
        options=[*candidates, SIMPLER_OPTION[Language.EN]],
        suggested=list(candidates),
        field=question.field,
        question_id=question.id,
    )


def conflict_stage(question_id: str) -> tuple[OpenQuestionItem, StageState]:
    conflict = OpenQuestionItem(
        id=question_id,
        question="These statements conflict: Ops pay vs Sales pay. Which one is correct?",
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[conflict],
        contradictions=["Ops pay vs Sales pay"],
    )
    return conflict, previous


def confirm_all() -> tuple[OpenQuestionItem, StageState]:
    confirm = OpenQuestionItem(
        id=gate_id("proposal", "users_actors"),
        question=PROPOSAL_QUESTION.question[Language.EN],
        options=list(PROPOSAL_QUESTION.options[Language.EN]),
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[confirm],
        extracted_fields=ProblemFields(users_actors=["Sales", "Ops"]),
        partial_fields={"users_actors": PartialCoverage(status=PartialStatus.PROPOSED)},
    )
    return confirm, previous


def run_extract(  # ruff: ignore[too-many-parameters] - one argument per turn input
    patch: AssistantAnalysis,
    *,
    previous: StageState | None = None,
    user_text: str = "",
    opening: bool = False,
    answers: list[ChosenAnswer] | None = None,
    comment: str = "",
) -> AssistantAnalysis:
    """Run the extract node on a scripted provider answer.

    Args:
        patch (AssistantAnalysis): Provider answer.
        previous (StageState | None): Accumulated state of the stage.
        user_text (str): What the user typed.
        opening (bool): Whether the assistant opens the stage.
        answers (list[ChosenAnswer] | None): Options the user chose.
        comment (str): Section comments the analysis reads this turn.

    Returns:
        AssistantAnalysis: Merged analysis.
    """
    llm = FakeBrainstormLLM(
        prompt_loader=PromptLoader(),
        scripted_responses=[patch],
    )
    session = BrainstormSessionState(
        session_id="s",
        current_stage=patch.stage,
        stage_states={previous.stage.value: previous} if previous else {},
        transcript=[{"role": "user", "content": TODAY}],
    )

    async def run() -> dict[str, object]:
        return await make_extract_node(llm)({
            "session_id": "s",
            "session_state": session.model_dump(mode="json"),
            "current_stage": patch.stage.value,
            "user_message": user_text or "opening instructions",
            "user_text": user_text,
            "typed_text": user_text,
            **proposal_turn_input(user_text, previous, answers or [], has_comments=bool(comment)),
            "comment_text": comment,
            "opening": opening,
        })

    return AssistantAnalysis.model_validate(asyncio.run(run())["analysis"])


def copied_question_state(previous: StageState) -> TurnGraphState:
    wording = PROPOSAL_QUESTION.question[Language.EN]
    previous.stage_is_clear_enough = False
    previous.transition_decision_reason = "Reopened."
    return {
        "session_id": "s",
        "current_stage": previous.stage.value,
        "user_message": wording,
        "typed_text": wording,
        **proposal_turn_input(wording, previous, []),
        "session_state": BrainstormSessionState(
            session_id="s",
            current_stage=previous.stage,
            stage_states={previous.stage.value: previous},
        ).model_dump(mode="json"),
        "analysis": AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            stage_is_clear_enough=True,
        ).model_dump(mode="json"),
        "markdown": "",
        "validation": {"coverage": {}, "readiness": []},
    }


def run_help(
    open_questions: list[OpenQuestionItem],
    answers: list[ChosenAnswer],
    *,
    kept: list[QuestionHelp] | None = None,
    language: str = "Je réponds en français.",
    others: list[StageState] | None = None,
) -> dict[str, Any]:
    """Run the help node on the open questions a turn left.

    Args:
        open_questions (list[OpenQuestionItem]): Open questions after the stage rules.
        answers (list[ChosenAnswer]): Options the user chose.
        kept (list[QuestionHelp] | None): Help kept from earlier turns.
        language (str): Text deciding the session language.
        others (list[StageState] | None): States of the other stages.

    Returns:
        dict[str, Any]: Node update.
    """
    stage = Stage.STAGE_1_PROBLEM_FRAMING
    session = BrainstormSessionState(
        session_id="s",
        current_stage=stage,
        stage_states={
            **{item.stage.value: item for item in others or []},
            stage.value: StageState(stage=stage, question_help=kept or []),
        },
        transcript=[{"role": "user", "content": language}],
    )
    analysis = AssistantAnalysis(
        stage=stage,
        summary="",
        assistant_message="",
        open_questions=open_questions,
    )
    llm = FakeBrainstormLLM(prompt_loader=PromptLoader())

    async def run() -> dict[str, Any]:
        return await make_help_node(llm)({
            "session_id": "s",
            "session_state": session.model_dump(mode="json"),
            "current_stage": stage.value,
            "user_message": language,
            "user_text": language,
            "answers": [item.model_dump(mode="json") for item in answers],
            "analysis": analysis.model_dump(mode="json"),
        })

    return asyncio.run(run())
