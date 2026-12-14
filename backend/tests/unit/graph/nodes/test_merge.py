"""Behavior of the merge nodes."""

from __future__ import annotations

import pytest

from brainstorm_agent.core.enums import Stage
from brainstorm_agent.core.models import AssistantAnalysis, AssumptionItem, DecisionItem, FactItem, StageState
from brainstorm_agent.core.partial_coverage import PartialCoverage, PartialField, PartialStatus
from brainstorm_agent.core.questions import OpenQuestionItem, RiskAttribute, RiskRef
from brainstorm_agent.core.stage_contracts import (
    BacklogFields,
    BacklogItem,
    ProblemFields,
    RiskFields,
)
from brainstorm_agent.core.validation import validate_stage
from brainstorm_agent.graph.nodes import (
    merge_analysis,
)
from tests.unit.graph.nodes.support import PROPOSED, RISK
from tests.unit.graph.support import (
    confirm_all,
)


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


def test_clarified_uncertainty_disappears_from_current_state():
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, uncertainties=["Target users are unknown"])
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="Users clarified",
        assistant_message="Continue",
        uncertainties=[],
    )
    assert merge_analysis(previous=previous, patch=patch).uncertainties == []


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
            partial_fields=[PartialField(field="risks_by_category", detail="Which data?")],
        ),
    )
    assert [(item.field, item.reason) for item in merged.partial_fields] == [
        ("risks_by_category", "Which data?"),
    ]


def test_an_item_returned_twice_unchanged_last_does_not_drop_one_worded_alike():
    decisions = [
        DecisionItem(id="d-1", statement="Web first", rationale="Users are on desktop"),
        DecisionItem(id="d-2", statement="Web first", rationale="The team knows the web"),
    ]
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, decisions=decisions)
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        # Listed twice, the decision ends as stored: the turn did not change it.
        decisions=[decisions[0].model_copy(update={"rationale": "Changed"}), decisions[0]],
    )
    assert merge_analysis(previous=previous, patch=patch).decisions == decisions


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


def test_a_gap_found_on_a_proposal_still_to_confirm_is_kept_at_merge():
    _, previous = confirm_all()
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        extracted_fields=ProblemFields(users_actors=["Sales", "Ops"]),
        partial_fields=[PartialField(field="users_actors", detail="What Ops does is unknown.")],
    )
    merged = merge_analysis(previous=previous, patch=patch)
    reason = {item.field: item for item in merged.partial_fields}["users_actors"]
    assert reason.status is PartialStatus.PROPOSED
    assert reason.detail == "What Ops does is unknown."


def test_a_gap_found_on_a_proposal_already_joined_is_not_repeated_at_merge():
    _, previous = confirm_all()
    previous.partial_fields["users_actors"] = PartialCoverage(
        status=PartialStatus.PROPOSED,
        detail="Who signs is unknown.",
    )
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        partial_fields=[
            PartialField(
                field="users_actors",
                status=PartialStatus.PROPOSED,
                detail="Who signs is unknown. What Ops does is unknown.",
            ),
        ],
    )
    merged = merge_analysis(previous=previous, patch=patch)
    reason = {item.field: item for item in merged.partial_fields}["users_actors"]
    assert reason.detail == "Who signs is unknown. What Ops does is unknown."


def test_duplicate_ids_in_one_patch_reach_the_gate_without_losing_a_story():
    stage = Stage.STAGE_6_BACKLOG_SYNTHESIS
    stories = [BacklogItem(id="report", statement=action) for action in ("Export", "Email")]
    result = merge_analysis(
        previous=StageState(stage=stage, extracted_fields=BacklogFields()),
        patch=AssistantAnalysis(
            stage=stage,
            summary="",
            assistant_message="",
            extracted_fields=BacklogFields(mvp_user_stories=stories),
        ),
    )
    assert result.extracted_fields.get("mvp_user_stories") == stories


@pytest.mark.parametrize("reissue", [True, False])
def test_renaming_a_spike_keeps_the_story_under_the_shared_id(*, reissue: bool) -> None:
    story = BacklogItem(id="report", statement="Export")
    spike = BacklogItem(id="report", statement="Explore file formats")
    previous = StageState(
        stage=Stage.STAGE_6_BACKLOG_SYNTHESIS,
        extracted_fields=BacklogFields(mvp_user_stories=[story], risk_spikes=[spike]),
    )
    renamed = spike.model_copy(update={"id": "formats"})
    merged = merge_analysis(
        previous=previous,
        patch=AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            resolved_item_ids=["report"],
            extracted_fields=BacklogFields(
                mvp_user_stories=[story] if reissue else None,
                risk_spikes=[renamed],
            ),
        ),
    )
    assert merged.extracted_fields.get("mvp_user_stories") == [story]
    assert merged.extracted_fields.get("risk_spikes") == [renamed]


@pytest.mark.parametrize("extra", [[], ["Email", "Print"]])
def test_an_edit_by_ambiguous_id_preserves_stories_and_extra_occurrences(extra: list[str]) -> None:
    stories = [BacklogItem(id="report", statement=action) for action in ("Export", "Email")]
    previous = StageState(
        stage=Stage.STAGE_6_BACKLOG_SYNTHESIS,
        extracted_fields=BacklogFields(mvp_user_stories=stories),
    )
    merged = merge_analysis(
        previous=previous,
        patch=AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=BacklogFields(
                mvp_user_stories=[
                    BacklogItem(id="report", statement=action) for action in ["Export CSV", *extra]
                ],
            ),
        ),
    )
    expected = [*stories, BacklogItem(id="report", statement="Print")] if extra else stories
    assert merged.extracted_fields.get("mvp_user_stories") == expected
    result = validate_stage(
        stage=previous.stage,
        extracted_fields=merged.extracted_fields.model_dump(),
        open_questions=[],
    )
    assert not next(item.passed for item in result.readiness if item.id == "unique_backlog_ids")


@pytest.mark.parametrize("reverse", [True, False])
def test_same_words_do_not_hide_a_required_risk_question(reverse):
    optional = OpenQuestionItem(
        field="risks_by_category",
        question="Which impact?",
        risk_ref=RiskRef(risk_id="R1", attribute=RiskAttribute.IMPACT),
        blocking=False,
    )
    required = optional.model_copy(update={"id": "second", "blocking": True})
    patch = AssistantAnalysis(
        stage=Stage.STAGE_5_RISK_STORMING,
        summary="",
        assistant_message="",
        extracted_fields=RiskFields(),
        open_questions=[required, optional] if reverse else [optional, required],
    )
    result = merge_analysis(previous=None, patch=patch)
    assert any(q.blocking for q in result.open_questions)
