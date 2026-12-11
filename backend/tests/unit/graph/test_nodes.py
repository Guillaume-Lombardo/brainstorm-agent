from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator  # noqa: TC003

import pytest
from pytest_mock import MockerFixture  # noqa: TC002
from sqlalchemy import String

from brainstorm_agent.core.elicitation import selected_questions
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.gate_questions import PROPOSAL_QUESTION, PROPOSED_REASON
from brainstorm_agent.core.models import (
    AssistantAnalysis,
    AssistantTurnOutput,
    AssumptionItem,
    BrainstormSessionState,
    DecisionItem,
    FactItem,
    OpenQuestionItem,
    PartialField,
    StageState,
)
from brainstorm_agent.core.stage_contracts import (
    BacklogFields,
    BacklogItem,
    EventFields,
    ProblemFields,
    RiskFields,
)
from brainstorm_agent.graph.nodes import (
    answer_to,
    apply_stage_rules,
    decide_transition,
    make_extract_node,
    make_render_node,
    merge_analysis,
)
from brainstorm_agent.persistence.models import OpenQuestionRecord
from brainstorm_agent.services.llm_client import FakeBrainstormLLM, OpenAICompatibleBrainstormLLM
from brainstorm_agent.services.prompt_loader import PromptLoader


def test_patch_preserves_fields_ids_and_resolves_questions():
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields=ProblemFields(problem_statement="Slow discovery"),
        facts=[FactItem(id="fact-1", statement="Confirmed")],
        open_questions=[OpenQuestionItem(id="question-1", question="Who?")],
    )
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="More detail",
        assistant_message="Continue",
        extracted_fields=ProblemFields(users_actors=["Teams"]),
        facts=[FactItem(id="fact-2", statement="New fact")],
        resolved_question_ids=["question-1"],
    )
    result = merge_analysis(previous=previous, patch=patch)
    assert result.extracted_fields.get("problem_statement") == "Slow discovery"
    assert result.extracted_fields.get("users_actors") == ["Teams"]
    assert [item.id for item in result.facts] == ["fact-1", "fact-2"]
    assert result.open_questions == []


def test_identified_backlog_patch_preserves_empty_lists_and_retracts_by_id():
    previous = StageState(
        stage=Stage.STAGE_6_BACKLOG_SYNTHESIS,
        extracted_fields=BacklogFields(
            mvp_user_stories=[
                BacklogItem(id="story-1", statement="Original"),
                BacklogItem(id="story-2", statement="Remove"),
            ],
        ),
    )
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="Update",
        assistant_message="Continue",
        extracted_fields=BacklogFields(mvp_user_stories=[]),
    )
    assert (
        len(merge_analysis(previous=previous, patch=patch).extracted_fields.model_dump()["mvp_user_stories"])
        == 2
    )
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="Update",
        assistant_message="Continue",
        extracted_fields=BacklogFields(mvp_user_stories=[BacklogItem(id="story-1", statement="Revised")]),
        resolved_item_ids=["story-2"],
    )
    result = merge_analysis(previous=previous, patch=patch).extracted_fields.model_dump()["mvp_user_stories"]
    assert [item["id"] for item in result] == ["story-1"]
    assert result[0]["statement"] == "Revised"


def test_gate_questions_fit_the_persisted_open_question_id():
    analysis = AssistantAnalysis(stage=Stage.STAGE_1_PROBLEM_FRAMING, summary="", assistant_message="")
    result = apply_stage_rules({
        "session_id": "s",
        "current_stage": Stage.STAGE_1_PROBLEM_FRAMING.value,
        "user_message": "",
        "session_state": {},
        "analysis": analysis.model_dump(mode="json"),
    })
    gate_ids = [item.id for item in AssistantAnalysis.model_validate(result["analysis"]).open_questions]
    id_type = OpenQuestionRecord.__table__.c.id.type
    assert isinstance(id_type, String)
    max_length = id_type.length
    assert max_length is not None
    assert gate_ids
    assert all(item.startswith("gate:") and len(item) <= max_length for item in gate_ids)
    assert len(set(gate_ids)) == len(gate_ids)


def _gate_run(user_message: str, questions: list[OpenQuestionItem] | None = None) -> AssistantAnalysis:
    analysis = AssistantAnalysis(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        summary="",
        assistant_message="",
        open_questions=questions or [],
    )
    result = apply_stage_rules({
        "session_id": "s",
        "current_stage": Stage.STAGE_1_PROBLEM_FRAMING.value,
        "user_message": user_message,
        "session_state": {},
        "analysis": analysis.model_dump(mode="json"),
    })
    return AssistantAnalysis.model_validate(result["analysis"])


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Nous voulons réduire le temps de qualification des prospects.", "Quel problème"),
        ("We want to cut the time spent qualifying leads.", "What problem"),
    ],
)
def test_failed_gate_asks_readable_questions_in_the_session_language(message: str, expected: str):
    gate = [q for q in _gate_run(message).open_questions if q.id.startswith("gate:")]
    assert gate
    assert any(q.question.startswith(expected) for q in gate)
    assert not any("Please clarify" in q.question or "Required field" in q.question for q in gate)
    assert all(2 <= len(q.options) <= 4 and q.recommended_option in q.options for q in gate)
    assert all(q.why_it_matters and q.field for q in gate)


def test_gate_and_model_questions_share_the_three_question_budget():
    model = [
        OpenQuestionItem(question="Qui utilise le service ?", field="users_actors"),
        OpenQuestionItem(question="Quelles contraintes ?", field="constraints"),
    ]
    analysis = _gate_run("Nous voulons un outil de cadrage pour les équipes.", model)
    shown = selected_questions(analysis.open_questions)
    assert len(shown) == 3
    assert [q.field for q in shown][:2] == ["users_actors", "constraints"]
    fields = [q.field for q in analysis.open_questions]
    assert len(fields) == len(set(fields))


def test_clarified_uncertainty_disappears_from_current_state():
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, uncertainties=["Target users are unknown"])
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="Users clarified",
        assistant_message="Continue",
        uncertainties=[],
    )
    assert merge_analysis(previous=previous, patch=patch).uncertainties == []


@pytest.mark.parametrize("stage", Stage.ordered())
@pytest.mark.parametrize("ready", [False, True])
def test_transition_table_respects_order_and_terminal_stage(stage, ready):
    analysis = AssistantAnalysis(stage=stage, summary="", assistant_message="", stage_is_clear_enough=ready)
    result = decide_transition({
        "session_id": "s",
        "current_stage": stage.value,
        "user_message": "",
        "session_state": {},
        "analysis": analysis.model_dump(mode="json"),
        "markdown": "",
        "validation": {"coverage": {}, "readiness": []},
    })["assistant_output"]
    result = AssistantTurnOutput.model_validate(result)
    assert result.next_stage == (stage.next_stage() if ready else None)
    assert result.current_stage == ((stage.next_stage() or stage) if ready else stage)


def test_render_delivers_provider_deltas_before_return(mocker: MockerFixture) -> None:

    delivered = []
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)

    async def provider_deltas(**_kwargs: object) -> AsyncIterator[str]:
        await asyncio.sleep(0)
        yield "First "
        assert delivered == ["First "]
        yield "second."

    async def consume(delta: str) -> None:
        await asyncio.sleep(0)
        delivered.append(delta)

    llm.stream_reply = provider_deltas
    renderer = mocker.Mock()
    renderer.render.return_value = "# Document"
    node = make_render_node(renderer, llm)

    async def render() -> dict[str, object]:
        return await node({
            "session_id": "session",
            "current_stage": "stage_0_pitch",
            "session_state": {},
            "user_message": "Hello",
            "on_delta": consume,
            "analysis": {"stage": "stage_0_pitch", "summary": "Summary", "assistant_message": ""},
            "validation": {"stage": "stage_0_pitch", "transition_decision_reason": "Incomplete"},
        })

    result = asyncio.run(render())
    assert delivered == ["First ", "second."]
    assert AssistantAnalysis.model_validate(result["analysis"]).assistant_message == "First second."
    llm.reply.assert_not_called()


PROPOSED = PROPOSED_REASON[Language.FR]
TODAY = "Nous voulons réduire le temps de qualification des prospects."


def _extract(
    patch: AssistantAnalysis,
    *,
    previous: StageState | None = None,
    user_text: str = "",
    opening: bool = False,
) -> AssistantAnalysis:
    """Run the extract node on a scripted provider answer.

    Args:
        patch (AssistantAnalysis): Provider answer.
        previous (StageState | None): Accumulated state of the stage.
        user_text (str): What the user typed.
        opening (bool): Whether the assistant opens the stage.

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
            "opening": opening,
        })

    return AssistantAnalysis.model_validate(asyncio.run(run())["analysis"])


def test_opening_keeps_only_proposals_to_confirm():
    analysis = _extract(
        AssistantAnalysis(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(
                problem_statement="Slow",
                users_actors=["Sales"],
                measurable_objectives=["100 % by June", "TBD"],
                non_goals=["TBD"],
            ),
            facts=[FactItem(statement="Invented fact")],
            decisions=[DecisionItem(statement="Invented decision")],
            assumptions=[AssumptionItem(statement="Sales qualify alone")],
            confirmed_fields=["problem_statement"],
        ),
        opening=True,
    )
    assert analysis.facts == []
    assert analysis.decisions == []
    assert analysis.confirmed_fields == []
    assert analysis.extracted_fields.model_dump(exclude_none=True) == {
        "problem_statement": "Slow",
        "users_actors": ["Sales"],
        "measurable_objectives": ["100 % by June"],
    }
    assert [item.to_confirm for item in analysis.assumptions] == [True]
    assert {item.field: item.reason for item in analysis.partial_fields} == {
        "problem_statement": PROPOSED,
        "users_actors": PROPOSED,
        "measurable_objectives": PROPOSED,
    }


CONFIRMATION = "\n".join((
    PROPOSAL_QUESTION.question[Language.FR],
    PROPOSAL_QUESTION.options[Language.FR][0],
))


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


@pytest.mark.parametrize(
    ("patch", "user_text", "remaining"),
    [
        # The user talks about something else and the model repeats a value.
        (
            {"extracted_fields": ProblemFields(problem_statement="Slow")},
            "Encore une idée",
            {"problem_statement", "users_actors"},
        ),
        # The user corrects one value.
        (
            {"extracted_fields": ProblemFields(problem_statement="Costly")},
            "C'est surtout cher",
            {"users_actors"},
        ),
        # The user confirms one value in their own words.
        ({"confirmed_fields": ["users_actors"]}, "Oui pour les utilisateurs", {"problem_statement"}),
        # A repeated server reason never outlives the confirmation.
        (
            {
                "confirmed_fields": ["users_actors", "problem_statement"],
                "partial_fields": [PartialField(field="users_actors", reason=PROPOSED)],
            },
            "Oui à tout",
            set(),
        ),
        # The user picks the confirming answer: no provider judgement is needed.
        ({}, PROPOSAL_QUESTION.options[Language.FR][0], set()),
        ({}, f"Le budget ?\nAucun\n\n{CONFIRMATION}", set()),
        # Quoting that answer confirms nothing.
        (
            {},
            f"Je ne veux pas dire « {PROPOSAL_QUESTION.options[Language.FR][0]} », j'hésite.",
            {"problem_statement", "users_actors"},
        ),
    ],
)
def test_proposals_wait_for_the_user(patch: dict[str, object], user_text: str, remaining: set[str]):
    analysis = _extract(
        _user_patch(**patch),
        previous=_proposed_state(problem_statement="Slow", users_actors=["Sales"]),
        user_text=user_text,
    )
    assert {item.field for item in analysis.partial_fields} == remaining


def test_adding_an_item_does_not_confirm_a_proposed_collection():
    items = [BacklogItem(id=f"R{n}", statement=f"Risk {n}") for n in (1, 2)]
    previous = StageState(
        stage=Stage.STAGE_6_BACKLOG_SYNTHESIS,
        extracted_fields=BacklogFields(risk_spikes=items[:1]),
        partial_fields={"risk_spikes": PROPOSED},
    )
    merged = merge_analysis(
        previous=previous,
        patch=AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=BacklogFields(risk_spikes=items[1:]),
        ),
    )
    assert [item.field for item in merged.partial_fields] == ["risk_spikes"]


RISK = {
    "id": "risk-1",
    "category": "technical",
    "description": "Data loss",
    "impact": "high",
    "probability": "low",
    "mitigation": "Backup",
    "action": "Restore drill",
}


def test_confirming_a_proposed_collection_keeps_a_new_ambiguity():
    previous = StageState(
        stage=Stage.STAGE_5_RISK_STORMING,
        extracted_fields=RiskFields.model_validate({"risks_by_category": [RISK]}),
        partial_fields={"risks_by_category": PROPOSED},
    )
    merged = merge_analysis(
        previous=previous,
        patch=AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            confirmed_fields=["risks_by_category"],
            partial_fields=[PartialField(field="risks_by_category", reason="Which data?")],
        ),
    )
    assert [(item.field, item.reason) for item in merged.partial_fields] == [
        ("risks_by_category", "Which data?"),
    ]


def test_an_optional_proposal_never_leaves_its_stage_unconfirmed():
    def rules(*proposed: str) -> AssistantAnalysis:
        result = apply_stage_rules({
            "session_id": "s",
            "current_stage": Stage.STAGE_3_EVENT_STORMING.value,
            "user_message": TODAY,
            "session_state": {},
            "analysis": AssistantAnalysis(
                stage=Stage.STAGE_3_EVENT_STORMING,
                summary="",
                assistant_message="",
                extracted_fields=EventFields(
                    event_storming_relevant=True,
                    domain_events=["Order placed"],
                    aggregates=["Order"],
                ),
                partial_fields=[PartialField(field=name, reason=PROPOSED) for name in proposed],
            ).model_dump(mode="json"),
        })
        return AssistantAnalysis.model_validate(result["analysis"])

    waiting = rules("aggregates")
    assert not waiting.stage_is_clear_enough
    assert [q.question for q in waiting.open_questions] == [PROPOSAL_QUESTION.question[Language.FR]]
    assert rules().stage_is_clear_enough


def test_proposals_are_confirmed_with_one_question():
    state = _proposed_state(problem_statement="Slow", users_actors=["Sales"])
    result = apply_stage_rules({
        "session_id": "s",
        "current_stage": state.stage.value,
        "user_message": TODAY,
        "session_state": {},
        "analysis": _user_patch(
            extracted_fields=state.extracted_fields,
            partial_fields=[
                PartialField(field=key, reason=reason) for key, reason in state.partial_fields.items()
            ],
            open_questions=[OpenQuestionItem(question=f"Question {n}?") for n in range(3)],
        ).model_dump(mode="json"),
    })
    gate = [
        q
        for q in AssistantAnalysis.model_validate(result["analysis"]).open_questions
        if q.id.startswith("gate:")
    ]
    # The question budget keeps it even when the provider asks three questions of the first topic.
    assert (
        selected_questions(
            AssistantAnalysis.model_validate(result["analysis"]).open_questions,
        )[0].question
        == PROPOSAL_QUESTION.question[Language.FR]
    )
    assert gate[0].question == PROPOSAL_QUESTION.question[Language.FR]
    assert gate[0].options == list(PROPOSAL_QUESTION.options[Language.FR])
    assert not {"problem_statement", "users_actors"} & {q.field for q in gate}


def test_merge_keeps_one_fact_per_statement():
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        facts=[FactItem(id="fact-1", statement="Sales teams lose leads.")],
    )
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        facts=[
            FactItem(id="fact-2", statement="  sales teams   lose leads "),
            FactItem(id="fact-3", statement="Leads come from the website"),
            FactItem(id="fact-4", statement="Leads come from the website."),
        ],
        decisions=[
            DecisionItem(id="d-1", statement="Web first"),
            DecisionItem(id="d-2", statement="web first"),
        ],
    )
    first = merge_analysis(previous=None, patch=patch.model_copy(deep=True))
    merged = merge_analysis(previous=previous, patch=patch)
    assert [item.id for item in merged.facts] == ["fact-1", "fact-3"]
    assert [item.id for item in merged.decisions] == ["d-1"]
    assert [item.id for item in first.facts] == ["fact-2", "fact-3"]


def test_a_clicked_answer_records_only_the_answer_to_each_question():
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[
            OpenQuestionItem(id="q-1", question="Who uses it?"),
            OpenQuestionItem(id="q-2", question="Which goal?"),
        ],
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            resolved_question_ids=["q-1", "q-2"],
        ),
        previous=previous,
        user_text="Who uses it?\nSales teams\n\nWhich goal?\nMore leads",
    )
    assert [(item.question, item.answer) for item in analysis.clarifications] == [
        ("Who uses it?", "Sales teams"),
        ("Which goal?", "More leads"),
    ]


def test_an_item_updated_into_a_duplicate_keeps_its_update():
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        assumptions=[
            AssumptionItem(id="a-1", statement="Teams pay", to_confirm=True),
            AssumptionItem(id="a-2", statement="Shops pay", to_confirm=True),
        ],
    )
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        assumptions=[AssumptionItem(id="a-2", statement="Teams pay", to_confirm=False)],
    )
    merged = merge_analysis(previous=previous, patch=patch)
    assert [(item.id, item.to_confirm) for item in merged.assumptions] == [("a-2", False)]


def test_an_answer_is_found_under_a_question_written_on_two_lines():
    question = "Who uses it?\nThink of daily users."
    text = f"Which goal?\nMore leads\n\n{question}\nSales teams"
    assert answer_to(question, text) == "Sales teams"
    assert answer_to("Unknown?", text) == text


def test_a_repeated_item_does_not_hide_a_real_update_with_its_text():
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        assumptions=[
            AssumptionItem(id="a-1", statement="Teams pay", to_confirm=True),
            AssumptionItem(id="a-2", statement="Shops pay", to_confirm=True),
        ],
    )
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        assumptions=[
            AssumptionItem(id="a-1", statement="Teams pay", to_confirm=True),
            AssumptionItem(id="a-2", statement="Teams pay", to_confirm=False),
        ],
    )
    merged = merge_analysis(previous=previous, patch=patch)
    assert [(item.id, item.to_confirm) for item in merged.assumptions] == [("a-2", False)]


def test_an_answer_is_found_under_a_question_ending_with_spaces():
    assert answer_to("Who? ", "Who? \r\nSales\r\n\r\nWhy?\nSpeed") == "Sales"
