"""Behavior of the support nodes."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from pytest_mock import MockerFixture  # ruff: ignore[typing-only-third-party-import]

from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.gate_questions import gate_id
from brainstorm_agent.core.gate_wording import PROPOSAL_QUESTION
from brainstorm_agent.core.models import AssistantAnalysis, BrainstormSessionState, StageState
from brainstorm_agent.core.partial_coverage import PartialCoverage, PartialStatus
from brainstorm_agent.core.questions import OpenQuestionItem
from brainstorm_agent.core.stage_contracts import (
    EventFields,
    ProblemFields,
    RiskField,
)
from brainstorm_agent.graph.nodes import (
    apply_stage_rules,
)
from brainstorm_agent.graph.state import TurnGraphState  # ruff: ignore[typing-only-first-party-import]
from brainstorm_agent.services.llm_client import OpenAICompatibleBrainstormLLM
from tests.unit.graph.support import (
    click_on,
    confirm_all,
    conflict_stage,
    suggested_help,
)

if TYPE_CHECKING:
    from brainstorm_agent.core.answers import (
        ChosenAnswer,
    )

PROPOSED = PartialCoverage(status=PartialStatus.PROPOSED, language=Language.FR)


def _proposed_state(**fields: object) -> StageState:
    return StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields=ProblemFields.model_validate(fields),
        partial_fields=dict.fromkeys(fields, PROPOSED),
    )


def _user_patch(**values: object) -> AssistantAnalysis:
    return AssistantAnalysis.model_validate(
        {"stage": Stage.STAGE_1_PROBLEM_FRAMING, "summary": "", "assistant_message": ""} | values,
    )


RISK = {
    "id": "risk-1",
    "category": "technical",
    "description": "Data loss",
    "impact": "high",
    "probability": "low",
    "mitigation": "Backup",
    "action": "Restore drill",
}


def _users_questions() -> tuple[OpenQuestionItem, OpenQuestionItem, StageState]:
    who = OpenQuestionItem(id="q-1", question="Who uses it?", field="users_actors")
    validates = OpenQuestionItem(id="q-2", question="Who validates?", field="users_actors")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[who, validates],
        question_help=[suggested_help(who, "Ops", "Sales")],
    )
    return who, validates, previous


def _proposed_users() -> tuple[OpenQuestionItem, StageState]:
    who, _, previous = _users_questions()
    previous.extracted_fields = ProblemFields(users_actors=["Ops"])
    previous.partial_fields = {"users_actors": PartialCoverage(status=PartialStatus.PROPOSED)}
    return who, previous


def _reasons(analysis: AssistantAnalysis) -> dict[str, str]:
    return {item.field: item.reason for item in analysis.partial_fields}


def _confirm_with_conflict(
    stage_fields: object,
    proposed: str,
    conflict_text: str,
    chosen: str,
    stage: Stage | None = None,
) -> tuple[list[ChosenAnswer], StageState]:
    confirm = OpenQuestionItem(
        id=gate_id("proposal", proposed),
        question=PROPOSAL_QUESTION.question[Language.EN],
        options=list(PROPOSAL_QUESTION.options[Language.EN]),
    )
    conflict = OpenQuestionItem(
        id=gate_id("contradictions", conflict_text),
        question=f"These statements conflict: {conflict_text}. Which one is correct?",
    )
    previous = StageState.model_validate({
        "stage": stage
        or (
            Stage.STAGE_3_EVENT_STORMING
            if isinstance(stage_fields, EventFields)
            else Stage.STAGE_1_PROBLEM_FRAMING
        ),
        "open_questions": [confirm, conflict],
        "question_help": [suggested_help(conflict, chosen)],
        "contradictions": [conflict_text],
        "extracted_fields": stage_fields,
        "partial_fields": {proposed: PartialCoverage(status=PartialStatus.PROPOSED)},
    })
    return [
        click_on(confirm, PROPOSAL_QUESTION.options[Language.EN][0]),
        click_on(conflict, chosen),
    ], previous


def _risk(item_id: str, description: str) -> RiskField:
    return RiskField(
        id=item_id,
        category="Compliance",
        description=description,
        impact="High",
        probability="Low",
        mitigation="Review the hosting contract",
        action="Ask legal",
    )


def _click_turn(previous: StageState, answers: list[ChosenAnswer]) -> TurnGraphState:
    """Build the graph state of a turn of clicks alone on a stored stage.

    Args:
        previous (StageState): Stored stage.
        answers (list[ChosenAnswer]): Options the user chose.

    Returns:
        TurnGraphState: Graph state the extract and challenge nodes read.
    """
    session = BrainstormSessionState(
        session_id="s",
        current_stage=previous.stage,
        stage_states={previous.stage.value: previous},
    )
    return {
        "session_id": "s",
        "session_state": session.model_dump(mode="json"),
        "current_stage": previous.stage.value,
        "user_message": "clicks",
        "user_text": "",
        "typed_text": "",
        "answers": [item.model_dump(mode="json") for item in answers],
        "comment_text": "",
        "opening": False,
    }


def _server_click(kind: str) -> tuple[StageState, ChosenAnswer]:
    """Build a stored stage and a click on it the server applies itself.

    Args:
        kind (str): Which click: a suggested answer, an offered item, the confirmation, or putting
            a conflict off.

    Returns:
        tuple[StageState, ChosenAnswer]: Stored stage and the click.
    """
    if kind == "confirmation":
        confirm, previous = confirm_all()
        return previous, click_on(confirm, PROPOSAL_QUESTION.options[Language.EN][0])
    if kind == "defer":
        conflict, previous = conflict_stage(gate_id("contradictions", "Ops pay vs Sales pay"))
        return previous, click_on(conflict, "Both, depending on the context: I will explain")
    who = OpenQuestionItem(
        id="q-1",
        question="Who uses it?",
        field="users_actors",
        options=["Ops", "Sales"],
        options_are_items=True,
    )
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, open_questions=[who])
    if kind == "suggested":
        previous.question_help = [suggested_help(who, "Support")]
        return previous, click_on(who, "Support")
    return previous, click_on(who, "Sales")


def _two_texts() -> tuple[StageState, list[ChosenAnswer]]:
    what = OpenQuestionItem(id="q-1", question="What is the problem?", field="problem_statement")
    why = OpenQuestionItem(id="q-2", question="Why does it matter?", field="problem_statement")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[what, why],
        question_help=[suggested_help(what, "Leads wait"), suggested_help(why, "Quotes get lost")],
    )
    return previous, [click_on(what, "Leads wait"), click_on(why, "Quotes get lost")]


def _apply_rules(state: TurnGraphState) -> None:
    """Run the stage rules on a turn, keeping their analysis and validation in its state.

    Args:
        state (TurnGraphState): Graph state after the extract node; updated in place.
    """
    update = apply_stage_rules(state)
    state["analysis"] = cast("dict[str, Any]", update["analysis"])
    state["validation"] = cast("dict[str, Any]", update["validation"])


def _failing_llm(mocker: MockerFixture) -> OpenAICompatibleBrainstormLLM:
    """Build a model client whose every call fails.

    Args:
        mocker (MockerFixture): Mock factory.

    Returns:
        OpenAICompatibleBrainstormLLM: Client failing on any analysis, challenge or reply.
    """
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    failure = RuntimeError("model down")
    llm.analyze = mocker.AsyncMock(side_effect=failure)
    llm.challenge = mocker.AsyncMock(side_effect=failure)
    llm.reply = mocker.AsyncMock(side_effect=failure)
    llm.stream_reply = mocker.Mock(side_effect=failure)
    return llm
