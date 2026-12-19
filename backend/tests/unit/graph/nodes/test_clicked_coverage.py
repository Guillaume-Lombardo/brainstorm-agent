"""Behavior of the clicked coverage nodes."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest
from pytest_mock import MockerFixture  # ruff: ignore[typing-only-third-party-import]

from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.gate_questions import gate_id
from brainstorm_agent.core.gate_wording import PROPOSAL_QUESTION
from brainstorm_agent.core.models import AssistantAnalysis, StageState, StageValidationResult
from brainstorm_agent.core.partial_coverage import PartialCoverage, PartialField, PartialStatus
from brainstorm_agent.core.questions import OpenQuestionItem
from brainstorm_agent.core.stage_contracts import (
    PitchFields,
    ProblemFields,
    RiskField,
    RiskFields,
)
from brainstorm_agent.graph.nodes import (
    apply_stage_rules,
    make_extract_node,
)
from brainstorm_agent.graph.state import TurnGraphState  # ruff: ignore[typing-only-first-party-import]
from brainstorm_agent.services.llm_client import OpenAICompatibleBrainstormLLM
from brainstorm_agent.services.turn_input import proposal_turn_input
from tests.unit.graph.nodes.support import _apply_rules, _click_turn, _failing_llm, _server_click
from tests.unit.graph.support import (
    click_on,
    confirm_all,
    run_extract,
    suggested_help,
)

if TYPE_CHECKING:
    from brainstorm_agent.core.answers import (
        ChosenAnswer,
    )


def test_confirming_every_proposal_next_to_another_answer_on_it_keeps_that_answer():
    confirm, previous = confirm_all()
    other = OpenQuestionItem(
        id="q-o",
        question="Who else uses it?",
        field="users_actors",
        options=["Support"],
    )
    previous.open_questions.append(other)
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Sales", "Ops", "Support"]),
        ),
        previous=previous,
        answers=[click_on(confirm, PROPOSAL_QUESTION.options[Language.EN][0]), click_on(other, "Support")],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True)["users_actors"] == [
        "Sales",
        "Ops",
        "Support",
    ]


def test_a_click_adding_an_item_to_a_proposed_list_never_confirms_the_rest_of_it():
    confirm, previous = confirm_all()
    other = OpenQuestionItem(
        id="q-o",
        question="Who else uses it?",
        field="users_actors",
        options=["Support"],
        options_are_items=True,
    )
    previous.open_questions = [confirm, other]
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Sales", "Ops", "Support"]),
            confirmed_fields=["users_actors"],
        ),
        previous=previous,
        answers=[click_on(other, "Support")],
    )
    assert {item.field: item.status for item in analysis.partial_fields}[
        "users_actors"
    ] is PartialStatus.PROPOSED


def test_a_click_leaving_a_list_as_stored_never_confirms_the_detail_open_on_it():
    team = OpenQuestionItem(
        id="q-t",
        question="Which team uses it?",
        field="clear_points",
        options=["Sales use it"],
        options_are_items=True,
    )
    previous = StageState(
        stage=Stage.STAGE_0_PITCH,
        open_questions=[team],
        extracted_fields=PitchFields(pitch_summary="Quote tool", clear_points=["Sales use it"]),
        partial_fields={"clear_points": PartialCoverage(detail="Who signs the quotes is unknown.")},
    )
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            confirmed_fields=["clear_points"],
        ),
        previous=previous,
        answers=[click_on(team, "Sales use it")],
    )
    reasons = {item.field: item.reason for item in analysis.partial_fields}
    assert reasons.get("clear_points") == "Who signs the quotes is unknown."


def test_a_gap_found_beside_a_clicked_item_stays_open_on_the_proposed_list():
    previous, click = _server_click("offered")
    previous.extracted_fields = ProblemFields(users_actors=["Ops"])
    previous.partial_fields = {"users_actors": PartialCoverage(status=PartialStatus.PROPOSED)}
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            partial_fields=[PartialField(field="users_actors", detail="Who validates quotes is unknown")],
        ),
        previous=previous,
        user_text="I still do not know who validates quotes.",
        answers=[click],
    )
    reason = {item.field: item for item in analysis.partial_fields}["users_actors"]
    assert reason.status is PartialStatus.PROPOSED
    assert reason.detail == "Who validates quotes is unknown"


def _support_gap(option: str) -> tuple[StageState, ChosenAnswer]:
    """Build a list holding "Support team" with a gap, and a click suggesting an item on its gap.

    Args:
        option (str): Suggested item clicked.

    Returns:
        tuple[StageState, ChosenAnswer]: Stored stage and the click.
    """
    gap = OpenQuestionItem(
        id=gate_id("field:users_actors"),
        question="Users and stakeholders are incomplete: who validates the quotes?",
        field="users_actors",
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[gap],
        extracted_fields=ProblemFields(users_actors=["Support team"]),
        partial_fields={"users_actors": PartialCoverage(detail="Who validates the quotes is unknown.")},
        question_help=[suggested_help(gap, option)],
    )
    return previous, click_on(gap, option)


@pytest.mark.parametrize("typed", ["", "The pilot starts in June."])
@pytest.mark.parametrize("option", ["Support team", "support team."])
def test_an_item_listed_already_up_to_case_adds_nothing_and_keeps_the_gap(
    mocker: MockerFixture,
    option: str,
    typed: str,
) -> None:
    previous, click = _support_gap(option)
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    # Read beside typed text, the analysis sets nothing and finds no gap.
    llm.analyze = mocker.AsyncMock(
        return_value=AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
    )
    state = _click_turn(previous, [click])
    state.update({"user_message": typed, "user_text": typed, "typed_text": typed})

    async def run() -> AssistantAnalysis:
        return AssistantAnalysis.model_validate((await make_extract_node(llm)(state))["analysis"])

    analysis = asyncio.run(run())
    assert analysis.extracted_fields.model_dump(exclude_none=True)["users_actors"] == ["Support team"]
    reasons = {item.field: item.reason for item in analysis.partial_fields}
    assert reasons["users_actors"] == "Who validates the quotes is unknown."


@pytest.mark.parametrize(
    ("on_gap", "elsewhere", "typed", "model_items", "closed"),
    [
        # An item listed already on the gap, a new one on another question: the gap stays.
        ("support team.", "users_actors", "", None, False),
        # A new item on another question beside unrelated text: the gap stays.
        (None, "users_actors", "The pilot starts in June.", None, False),
        # An item listed already on the gap, the missing one typed: the text answers the gap.
        ("support team.", "users_actors", "Finance validates the quotes.", ["Support team", "Finance"], True),
        # A new item on the gap the analysis left out of the list it set: the gap stays.
        ("Finance", None, "The pilot starts in June.", ["Support team"], False),
        # A click on another field beside unrelated text, the list read as it was: the gap stays.
        (None, "constraints", "The pilot starts in June.", ["Support team"], False),
        # The same item clicked for another field does not hide the one typed for this one.
        ("support team.", "constraints", "Finance validates the quotes.", ["Support team", "Finance"], True),
    ],
)
def test_a_list_gap_closes_only_on_an_item_that_answers_it(  # ruff: ignore[too-many-parameters, too-many-positional-parameters] - parametrized case
    mocker: MockerFixture,
    on_gap: str | None,
    elsewhere: str | None,
    typed: str,
    model_items: list[str] | None,
    closed: bool,  # ruff: ignore[boolean-annotated-positional-parameter] - parametrized expectation
) -> None:
    previous, click = _support_gap(on_gap or "Support team")
    other = OpenQuestionItem(
        id="q-other",
        question="Who else uses the tool?" if elsewhere == "users_actors" else "What else limits the pilot?",
        field=elsewhere or "constraints",
        options=["Sales", "Ops"] if elsewhere == "users_actors" else ["Finance", "Budget"],
        options_are_items=True,
    )
    previous.open_questions.append(other)
    clicks = [
        *([click_on(other, other.options[0])] if elsewhere else []),
        *([click] if on_gap else []),
    ]
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    llm.analyze = mocker.AsyncMock(
        return_value=AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=model_items),
        ),
    )
    state = _click_turn(previous, clicks)
    state.update({"user_message": typed, "user_text": typed, "typed_text": typed})
    state.update(**proposal_turn_input(typed, previous, clicks))

    async def run() -> AssistantAnalysis:
        return AssistantAnalysis.model_validate((await make_extract_node(llm)(state))["analysis"])

    reasons = {item.field: item.reason for item in asyncio.run(run()).partial_fields}
    assert ("users_actors" not in reasons) is closed


def test_an_item_the_typed_text_removes_beside_a_click_elsewhere_closes_the_gap(
    mocker: MockerFixture,
) -> None:
    gap = OpenQuestionItem(
        id=gate_id("field:users_actors"),
        question="Users and stakeholders are incomplete: does Finance take part?",
        field="users_actors",
    )
    other = OpenQuestionItem(
        id="q-login",
        question="How do users sign in?",
        field="constraints",
        options=["SSO"],
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[gap, other],
        extracted_fields=ProblemFields(users_actors=["Support team", "Finance"]),
        partial_fields={"users_actors": PartialCoverage(detail="Whether Finance takes part is unclear.")},
    )
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    # The analysis reads the typed text as dropping Finance, and finds no gap left.
    llm.analyze = mocker.AsyncMock(
        return_value=AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Support team"]),
        ),
    )
    typed = "Only the Support team is concerned."
    state = _click_turn(previous, [click_on(other, "SSO")])
    state.update({"user_message": typed, "user_text": typed, "typed_text": typed})

    async def run() -> AssistantAnalysis:
        return AssistantAnalysis.model_validate((await make_extract_node(llm)(state))["analysis"])

    analysis = asyncio.run(run())
    assert analysis.extracted_fields.model_dump(exclude_none=True)["users_actors"] == ["Support team"]
    assert "users_actors" not in {item.field for item in analysis.partial_fields}


@pytest.mark.parametrize(
    ("typed", "closed"),
    [
        ("The Support team is the only user, that is complete.", True),
        # Clicks alone: the analysis confirming the list read nothing typed.
        ("", False),
    ],
)
def test_a_list_the_typed_text_confirms_beside_a_click_elsewhere_closes_the_gap(
    mocker: MockerFixture,
    typed: str,
    closed: bool,  # ruff: ignore[boolean-annotated-positional-parameter] - parametrized expectation
) -> None:
    previous, _ = _support_gap("Finance")
    other = OpenQuestionItem(
        id="q-login",
        question="How do users sign in?",
        field="constraints",
        options=["SSO"],
    )
    previous.open_questions.append(other)
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    # The analysis reads the typed text as confirming the list as it is.
    llm.analyze = mocker.AsyncMock(
        return_value=AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Support team"]),
            confirmed_fields=["users_actors"],
        ),
    )
    state = _click_turn(previous, [click_on(other, "SSO")])
    state.update({"user_message": typed, "user_text": typed, "typed_text": typed})

    async def run() -> AssistantAnalysis:
        return AssistantAnalysis.model_validate((await make_extract_node(llm)(state))["analysis"])

    assert ("users_actors" not in {item.field for item in asyncio.run(run()).partial_fields}) is closed


def test_a_click_on_the_gate_question_for_what_a_list_lacks_answers_that_gap(mocker: MockerFixture) -> None:
    gap = OpenQuestionItem(
        id=gate_id("field:users_actors"),
        question="Users and stakeholders are incomplete: who validates the quotes?",
        field="users_actors",
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[gap],
        extracted_fields=ProblemFields(users_actors=["Sales"]),
        partial_fields={"users_actors": PartialCoverage(detail="Who validates the quotes is unknown.")},
        question_help=[suggested_help(gap, "Finance validates the quotes")],
    )
    state = _click_turn(previous, [click_on(gap, "Finance validates the quotes")])

    async def run() -> AssistantAnalysis:
        return AssistantAnalysis.model_validate(
            (await make_extract_node(_failing_llm(mocker))(state))["analysis"],
        )

    analysis = asyncio.run(run())
    assert analysis.extracted_fields.model_dump(exclude_none=True)["users_actors"] == [
        "Sales",
        "Finance validates the quotes",
    ]
    assert "users_actors" not in {item.field for item in analysis.partial_fields}
    state["analysis"] = analysis.model_dump(mode="json")
    questions = AssistantAnalysis.model_validate(apply_stage_rules(state)["analysis"]).open_questions
    # The gate does not ask the same question again.
    assert "users_actors" not in {item.field for item in questions}


def test_an_item_already_in_the_list_leaves_its_gap_open(mocker: MockerFixture) -> None:
    gap = OpenQuestionItem(
        id=gate_id("field:users_actors"),
        question="Users and stakeholders are incomplete: who validates the quotes?",
        field="users_actors",
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[gap],
        extracted_fields=ProblemFields(users_actors=["Sales"]),
        partial_fields={"users_actors": PartialCoverage(detail="Who validates the quotes is unknown.")},
        question_help=[suggested_help(gap, "Sales")],
    )
    state = _click_turn(previous, [click_on(gap, "Sales")])

    async def run() -> AssistantAnalysis:
        return AssistantAnalysis.model_validate(
            (await make_extract_node(_failing_llm(mocker))(state))["analysis"],
        )

    analysis = asyncio.run(run())
    # The list is as it was: the click said nothing the stage lacked.
    reasons = {item.field: item.reason for item in analysis.partial_fields}
    assert reasons["users_actors"] == "Who validates the quotes is unknown."
    state["analysis"] = analysis.model_dump(mode="json")
    validation = StageValidationResult.model_validate(apply_stage_rules(state)["validation"])
    assert not validation.stage_is_clear_enough


def test_a_click_on_another_question_of_an_incomplete_list_leaves_its_gap_open(mocker: MockerFixture) -> None:
    previous, click = _server_click("offered")
    previous.extracted_fields = ProblemFields(users_actors=["Ops"])
    previous.partial_fields = {"users_actors": PartialCoverage(detail="Who validates the quotes is unknown.")}
    state = _click_turn(previous, [click])

    async def run() -> AssistantAnalysis:
        return AssistantAnalysis.model_validate(
            (await make_extract_node(_failing_llm(mocker))(state))["analysis"],
        )

    reasons = {item.field: item.reason for item in asyncio.run(run()).partial_fields}
    assert reasons["users_actors"] == "Who validates the quotes is unknown."


def _risk_in_category(item_id: str, category: str) -> RiskField:
    """Build a stored risk.

    Args:
        item_id (str): Stable id of the risk.
        category (str): Its category.

    Returns:
        RiskField: The risk.
    """
    return RiskField(
        id=item_id,
        category=category,
        description=f"{category} may slip",
        impact="High",
        probability="Medium",
        mitigation="Weekly review",
        action="Name an owner",
    )


def _run_turn(
    mocker: MockerFixture,
    previous: StageState,
    clicks: list[ChosenAnswer],
    analysis: AssistantAnalysis,
    typed: str,
) -> TurnGraphState:
    """Run a turn's extraction and stage rules, the model answering with a given analysis.

    Args:
        mocker (MockerFixture): Mock factory.
        previous (StageState): Stored stage.
        clicks (list[ChosenAnswer]): Options chosen.
        analysis (AssistantAnalysis): What the model reads.
        typed (str): Text typed beside the clicks.

    Returns:
        TurnGraphState: State after the stage rules.
    """
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    llm.analyze = mocker.AsyncMock(return_value=analysis)
    state = _click_turn(previous, clicks)
    state.update({"user_message": typed, "user_text": typed, "typed_text": typed})
    state.update(**proposal_turn_input(typed, previous, clicks))

    async def run() -> None:
        state["analysis"] = AssistantAnalysis.model_validate(
            (await make_extract_node(llm)(state))["analysis"],
        ).model_dump(mode="json")
        _apply_rules(state)

    asyncio.run(run())
    return state


def _supplier_risk(description: str) -> RiskField:
    """Build the supplier risk the stage lacks.

    Args:
        description (str): What the risk says.

    Returns:
        RiskField: The risk, with a fresh id.
    """
    return _risk_in_category("r-new", "Supplier").model_copy(update={"description": description})


@pytest.mark.parametrize(
    ("case", "closed"),
    [
        # The stored risks given back, one with a final period: nothing new.
        ("repeated", False),
        # A risk made of a click on another question: the typed text answered nothing.
        ("clicked elsewhere", False),
        # Clicks alone, the click on another question reworded into a risk: nothing was typed.
        ("reworded click", False),
        # The same, the confirmation of the proposals typed instead of clicked: nothing more said.
        ("typed confirmation", False),
        # A stored risk chosen on the gate question, its mitigation reworded: nothing new.
        ("stored risk chosen", False),
        # A risk holding the text chosen on the gate question, the old reason repeated.
        ("gate click", True),
        # New text alone cannot settle an unassigned legacy gap.
        ("typed", False),
        # A patch giving back one stored risk alone, unchanged: the merge keeps the others.
        ("partial patch", False),
        # A click on another question read into a stored risk's mitigation, its id kept: the typed
        # text removed nothing.
        ("clicked mitigation", False),
        # A repeated value and a typed owner do not confirm the supplier gap.
        ("typed beside a repeated click", False),
    ],
)
def test_a_structured_list_beside_clicks_keeps_its_gap_and_the_stage_unless_answered(
    mocker: MockerFixture,
    case: str,
    closed: bool,  # ruff: ignore[boolean-annotated-positional-parameter] - parametrized expectation
) -> None:
    stored = [
        _risk_in_category("r-1", "Technical"),
        _risk_in_category("r-2", "Business"),
        _risk_in_category("r-3", "Delivery"),
    ]
    reason = "No supplier risk is recorded yet."
    pilot = OpenQuestionItem(id="q-pilot", question="When does the pilot start?", options=["June", "July"])
    other = OpenQuestionItem(
        id="q-other",
        question="What else may delay the pilot?",
        field="risks_by_category",
        options=["A network outage may delay the pilot"],
    )
    gate = OpenQuestionItem(
        id=gate_id("field:risks_by_category"),
        question="Risks are incomplete: which supplier risk?",
        field="risks_by_category",
        options=["A supplier may deliver late"],
    )
    previous = StageState(
        stage=Stage.STAGE_5_RISK_STORMING,
        # Only the questions the case clicks: an open question blocks the stage on its own.
        open_questions=[
            pilot,
            *(
                [other]
                if case in {"clicked elsewhere", "reworded click", "typed confirmation", "clicked mitigation"}
                else []
            ),
            *([gate] if case in {"gate click", "stored risk chosen"} else []),
        ],
        extracted_fields=RiskFields(risks_by_category=stored),
        partial_fields={"risks_by_category": PartialCoverage(detail=reason)},
    )
    # The analysis gives the stored risks back with fresh ids.
    risks = [item.model_copy(update={"id": f"new-{item.id}"}) for item in stored]
    clicks = [click_on(pilot, "June")]
    partial: list[PartialField] = []
    typed = "The sales team takes part."
    if case == "repeated":
        risks[0] = risks[0].model_copy(update={"description": f"{risks[0].description}."})
    elif case == "clicked elsewhere":
        clicks.append(click_on(other, other.options[0]))
        risks.append(_supplier_risk(other.options[0]))
    elif case in {"reworded click", "typed confirmation"}:
        clicks.append(click_on(other, other.options[0]))
        typed = "" if case == "reworded click" else PROPOSAL_QUESTION.options[Language.EN][0]
        risks.append(
            _risk_in_category("r-net", "Network").model_copy(
                update={"description": "Network outage", "mitigation": "Keep a backup link"},
            ),
        )
    elif case == "stored risk chosen":
        chosen = gate.model_copy(update={"options": [stored[0].description]})
        previous.open_questions = [pilot, chosen]
        clicks.append(click_on(chosen, stored[0].description))
        risks[0] = risks[0].model_copy(update={"mitigation": "Review it every week"})
        partial = [PartialField(field="risks_by_category", detail=reason)]
    elif case == "gate click":
        clicks.append(click_on(gate, gate.options[0]))
        risks.append(_supplier_risk(gate.options[0]))
        partial = [PartialField(field="risks_by_category", detail=reason)]
    elif case == "partial patch":
        risks = [stored[0]]
    elif case == "typed beside a repeated click":
        repeat = other.model_copy(update={"options": [stored[0].mitigation]})
        previous.open_questions = [pilot, repeat]
        clicks.append(click_on(repeat, stored[0].mitigation))
        typed = "Alice owns the technical risk."
        risks = [stored[0].model_copy(update={"action": "Alice owns it"}), *stored[1:]]
    elif case == "clicked mitigation":
        clicks.append(click_on(other, other.options[0]))
        typed = "The pilot starts in June."
        risks = [stored[0].model_copy(update={"mitigation": other.options[0]}), *stored[1:]]
    else:
        typed = "A supplier may deliver late."
        risks.append(_supplier_risk("Our supplier may deliver the devices late"))
    analysis = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        extracted_fields=RiskFields(risks_by_category=risks),
        partial_fields=partial,
    )
    state = _run_turn(mocker, previous, clicks, analysis, typed)
    reasons = {item["field"] for item in state["analysis"]["partial_fields"]}
    assert ("risks_by_category" not in reasons) is closed
    assert StageValidationResult.model_validate(state["validation"]).stage_is_clear_enough is closed


def test_a_gap_a_click_answered_closes_though_the_analysis_repeats_its_reason(mocker: MockerFixture) -> None:
    previous, click = _support_gap("Finance")
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    llm.analyze = mocker.AsyncMock(
        return_value=AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Support team", "Finance"]),
            partial_fields=[
                PartialField(field="users_actors", detail="Who validates the quotes is unknown."),
                PartialField(field="constraints", detail="The budget is unknown."),
            ],
        ),
    )
    typed = "The pilot starts in June."
    state = _click_turn(previous, [click])
    state.update({"user_message": typed, "user_text": typed, "typed_text": typed})

    async def run() -> AssistantAnalysis:
        return AssistantAnalysis.model_validate((await make_extract_node(llm)(state))["analysis"])

    reasons = {item.field: item.reason for item in asyncio.run(run()).partial_fields}
    assert "users_actors" not in reasons
    # A new gap the analysis found stays.
    assert reasons["constraints"] == "The budget is unknown."
