"""Facts and gaps with identical wording belong to independent risk attributes."""

import pytest
from pydantic import ValidationError

from brainstorm_agent.core.answers import chosen_answer
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.gate_questions import gate_id, gate_questions
from brainstorm_agent.core.models import AssistantAnalysis, FactItem
from brainstorm_agent.core.partial_coverage import PartialCoverage, PartialField, PartialStatus
from brainstorm_agent.core.questions import OpenQuestionItem, RiskAttribute, RiskEvidence, RiskGap
from brainstorm_agent.core.risk_answers import preserve_risk_answers, reconcile_manual_risks
from brainstorm_agent.core.risk_provenance import confirmations, coverage_choices
from brainstorm_agent.core.stage_contracts import ProblemFields, RiskFields
from brainstorm_agent.core.validation import validate_stage
from brainstorm_agent.services.llm_contracts import ProviderPartialField, decode_provider_partial_fields
from brainstorm_agent.services.stage_edits import StageEditService
from tests.unit.core.test_risk_answers import _patch, _state
from tests.unit.core.test_risk_choices import _register
from tests.unit.graph.support import run_extract

FIELD = "risks_by_category"


def _gap(key: str, attr: RiskAttribute = RiskAttribute.IMPACT) -> RiskGap:
    return RiskGap(risk_id=key, attribute=attr, reason="Owner missing")


def _fact(key: str, attr: RiskAttribute = RiskAttribute.IMPACT) -> FactItem:
    return FactItem(
        id=f"{key}-{attr}",
        field=FIELD,
        statement="Low because data is anonymised",
        risk_ref=RiskEvidence(risk_id=key, attribute=attr, value="low"),
    )


def test_withdrawal_only_removes_matching_scope():
    previous = _state("R1", "R10")
    previous.facts = [_fact("R1"), _fact("R10")]
    previous.partial_fields[FIELD] = PartialCoverage(risk_gaps=[_gap("R1"), _gap("R10")])
    patch = _patch(_state("R1"))
    patch.resolved_item_ids = ["R10"]
    result = run_extract(patch, previous=previous, user_text="Remove R10")
    assert _fact("R1") in result.facts
    assert _fact("R10") not in result.facts
    assert result.partial_fields[0].risk_gaps == [_gap("R1")]


def test_clicked_revision_does_not_change_other_attributes():
    previous = _state("R1")
    other = RiskAttribute.PROBABILITY
    previous.facts = [_fact("R1"), _fact("R1", other)]
    previous.partial_fields[FIELD] = PartialCoverage(
        detail="Check suppliers",
        risk_gaps=[_gap("R1"), _gap("R1", other)],
    )
    proposal = _patch(previous, ("R1", "impact", "high"))
    preserve_risk_answers(proposal, previous, "R1 impact high")
    [q] = previous.open_questions = proposal.open_questions
    result = run_extract(_patch(previous), previous=previous, answers=[chosen_answer(q, q.options[1])])
    assert _fact("R1", other) in result.facts
    assert _fact("R1") not in result.facts
    assert result.partial_fields[0].risk_gaps == [_gap("R1", other)]
    assert result.partial_fields[0].detail == "Check suppliers"


def test_manual_revision_preserves_neighbor_and_legacy_gap():
    previous = _state("R1", "R10")
    previous.facts = [_fact("R1"), _fact("R10")]
    previous.partial_fields[FIELD] = PartialCoverage(
        detail="Check suppliers",
        risk_gaps=[_gap("R1"), _gap("R10")],
    )
    after = previous.model_copy(deep=True)
    _register(after)[1].impact = "high"
    reconcile_manual_risks(previous, after)
    after.facts = StageEditService.edited_facts(previous, after, sent=False)
    StageEditService.settle_edited_fields(previous, after)
    assert _fact("R1") in after.facts
    assert _fact("R10") not in after.facts
    assert after.partial_fields[FIELD].risk_gaps == [_gap("R1")]
    assert after.partial_fields[FIELD].detail == "Check suppliers"


def test_provider_preserves_distinct_reasons_and_rejects_mismatched_values():
    previous = _state("R1", "R10")
    patch = _patch(previous)
    patch.partial_fields = decode_provider_partial_fields([
        {"field": FIELD, "risk_ref": {"risk_id": key, "attribute": "impact"}, "reason": "Owner missing"}
        for key in ("R1", "R10")
    ])
    invalid = _fact("R1", RiskAttribute.PROBABILITY)
    invalid.risk_ref = RiskEvidence(risk_id="R1", attribute=RiskAttribute.PROBABILITY, value="high")
    patch.facts = [_fact("R1"), _fact("R10"), invalid]
    result = run_extract(patch, previous=previous, user_text="Both impacts low because data is anonymised.")
    assert result.partial_fields[0].risk_gaps == [_gap("R1"), _gap("R10")]
    assert _fact("R1") in result.facts
    assert _fact("R10") in result.facts
    assert invalid not in result.facts


def test_repeated_gap_cannot_reopen_an_accepted_change():
    previous = _state("R1")
    previous.partial_fields[FIELD] = PartialCoverage(risk_gaps=[_gap("R1")])
    proposal = _patch(previous, ("R1", "impact", "high"))
    preserve_risk_answers(proposal, previous, "R1 impact high")
    [q] = previous.open_questions = proposal.open_questions
    patch = _patch(previous)
    patch.partial_fields = decode_provider_partial_fields([
        {"field": FIELD, "risk_ref": {"risk_id": "R1", "attribute": "impact"}, "reason": "Owner missing"},
    ])
    result = run_extract(
        patch,
        previous=previous,
        user_text="Also check the dates",
        answers=[chosen_answer(q, q.options[1])],
    )
    assert not result.partial_fields


def test_rejected_link_cannot_claim_an_unrelated_id():
    previous = _state("R1")
    previous.facts = [_fact("R1")]
    patch = _patch(previous)
    patch.facts = [_fact("R1", RiskAttribute.PROBABILITY).model_copy(update={"id": previous.facts[0].id})]
    result = run_extract(patch, previous=previous, user_text="Check probability")
    assert result.facts == previous.facts


def test_opening_proposes_risks_without_establishing_facts():
    patch = _patch(_state("R1"))
    patch.facts = [_fact("R1"), FactItem(statement="Unconfirmed")]
    result = run_extract(patch, opening=True)
    assert not result.facts
    assert result.partial_fields


def test_wrong_stage_reference_does_not_swallow_the_fact():
    fact = _fact("R1").model_copy(update={"field": "problem_statement", "statement": "Ops owns this."})
    patch = AssistantAnalysis(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        summary="",
        assistant_message="",
        extracted_fields=ProblemFields(problem_statement=fact.statement),
        facts=[fact],
    )
    result = run_extract(patch, user_text=fact.statement)
    assert result.facts == [fact.model_copy(update={"risk_ref": None})]


def test_manual_revision_settles_question_after_last_gap():
    previous = _state("R1")
    previous.partial_fields[FIELD] = PartialCoverage(risk_gaps=[_gap("R1")])
    previous.open_questions = [OpenQuestionItem(question="What is R1 impact?", field=FIELD)]
    after = previous.model_copy(deep=True)
    _register(after)[0].impact = "high"
    reconcile_manual_risks(previous, after)
    StageEditService.settle_edited_fields(previous, after)
    assert not after.partial_fields
    assert not after.open_questions


def test_manual_revision_does_not_acknowledge_unassigned_unknown():
    previous = _state("R1")
    previous.partial_fields[FIELD] = PartialCoverage(risk_gaps=[_gap("R1")])
    previous.open_questions = [OpenQuestionItem(question="Who owns the register?", field=FIELD, unknown=True)]
    after = previous.model_copy(deep=True)
    _register(after)[0].impact = "high"
    reconcile_manual_risks(previous, after)
    StageEditService.settle_edited_fields(previous, after)
    assert after.open_questions == previous.open_questions


def test_provider_question_cannot_hide_coverage_actions():
    state = _state("R1", "R2", "R3")
    coverage = PartialCoverage(risk_gaps=[_gap("R1")])
    questions = [OpenQuestionItem(question="Who owns R2?", field=FIELD, blocking=False)]
    validation = validate_stage(
        stage=state.stage,
        extracted_fields=state.extracted_fields.model_dump(),
        open_questions=questions,
        partial_fields={FIELD: coverage},
        contradictions=[],
    )
    gates = gate_questions(
        validation,
        language=Language.EN,
        partial_fields={FIELD: coverage},
        contradictions=[],
        model_questions=questions,
    )
    coverage_choices(gates, coverage, Language.EN)
    assert any("Resolved · R1 · impact · Owner missing" in q.options for q in gates)


@pytest.mark.parametrize("summary_only", [False, True])
def test_manual_removal_retires_both_evidence_and_gap(summary_only):
    previous = _state("R1", "R4")
    if summary_only:
        _register(previous).pop()
    previous.facts = [_fact("R4")]
    previous.partial_fields[FIELD] = PartialCoverage(risk_gaps=[_gap("R4")])
    after = previous.model_copy(deep=True)
    if summary_only:
        after.risks.pop()
    else:
        _register(after).pop()
    reconcile_manual_risks(previous, after)
    after.facts = StageEditService.edited_facts(previous, after, sent=False)
    StageEditService.settle_edited_fields(previous, after)
    assert _fact("R4") not in after.facts
    assert FIELD not in after.partial_fields


def test_withdrawal_cannot_add_new_gap_for_retired_risk():
    previous = _state("R1", "R4")
    patch = _patch(_state("R1"))
    patch.resolved_item_ids = ["R4"]
    patch.partial_fields = [PartialField(field=FIELD, risk_gaps=[_gap("R4")])]
    result = run_extract(patch, previous=previous, user_text="Remove R4")
    assert not result.partial_fields


def test_new_evidence_can_replace_invalidated_value_under_same_id():
    previous = _state("R1")
    previous.facts = [_fact("R1")]
    proposal = _patch(previous, ("R1", "impact", "high"))
    preserve_risk_answers(proposal, previous, "R1 impact high")
    [q] = previous.open_questions = proposal.open_questions
    patch = _patch(previous)
    new = _fact("R1")
    new.risk_ref = RiskEvidence(risk_id="R1", attribute=RiskAttribute.IMPACT, value="high")
    new.statement = "High because data is public"
    patch.facts = [new]
    result = run_extract(
        patch,
        previous=previous,
        user_text=new.statement,
        answers=[chosen_answer(q, q.options[1])],
    )
    assert new in result.facts


def test_confirming_proposal_does_not_close_legacy_detail():
    previous = _state("R1")
    previous.partial_fields[FIELD] = PartialCoverage(status=PartialStatus.PROPOSED, detail="Check suppliers")
    patch = _patch(_state("R1", "R4"))
    patch.confirmed_fields = [FIELD]
    result = run_extract(patch, previous=previous, user_text="Yes and add R4")
    assert result.partial_fields[0].detail == "Check suppliers"


def test_manual_gap_resolution_keeps_other_pending_choice():
    previous = _state("R1", "R2")
    previous.partial_fields[FIELD] = PartialCoverage(risk_gaps=[_gap("R1")])
    proposal = _patch(previous, ("R2", "impact", "high"))
    preserve_risk_answers(proposal, previous, "R2 impact high")
    [q] = previous.open_questions = proposal.open_questions
    after = previous.model_copy(deep=True)
    _register(after)[0].impact = "high"
    reconcile_manual_risks(previous, after)
    StageEditService.settle_edited_fields(previous, after)
    assert after.open_questions == [q]


def test_pending_register_cannot_support_evidence():
    previous = _state("R1")
    previous.partial_fields[FIELD] = PartialCoverage(status=PartialStatus.PROPOSED)
    patch = _patch(_state())
    patch.extracted_fields = RiskFields()
    patch.facts = [_fact("R1")]
    result = run_extract(patch, previous=previous, user_text="Still thinking")
    assert result.partial_fields[0].status is PartialStatus.PROPOSED
    assert not result.facts


def test_manual_proposal_edit_keeps_only_outstanding_detail():
    previous = _state("R1")
    previous.partial_fields[FIELD] = PartialCoverage(
        status=PartialStatus.PROPOSED,
        detail="Check suppliers",
        language=Language.EN,
    )
    after = previous.model_copy(deep=True)
    _register(after)[0].impact = "high"
    reconcile_manual_risks(previous, after)
    StageEditService.settle_edited_fields(previous, after)
    assert after.partial_fields[FIELD] == PartialCoverage(detail="Check suppliers")


def test_blank_reason_rejected_inside_provider_validation():
    with pytest.raises(ValidationError):
        ProviderPartialField.model_validate({
            "field": FIELD,
            "reason": "   ",
            "risk_ref": {"risk_id": "R1", "attribute": "impact"},
        })


def test_blank_legacy_detail_creates_no_choice():
    assert not confirmations(PartialCoverage(detail="   "), Language.EN)


def test_only_gaps_for_existing_risks_are_admitted():
    patch = _patch(_state("R1"))
    patch.partial_fields = [PartialField(field=FIELD, risk_gaps=[_gap("R9"), _gap("R1")])]
    result = run_extract(patch, user_text="Check owner")
    assert result.partial_fields[0].risk_gaps == [_gap("R1")]


def test_expired_choices_are_removed_after_help():
    q = OpenQuestionItem(
        id=gate_id("field:risks_by_category"),
        field=FIELD,
        question="Which risks?",
        options=["Other", "Resolved · R1 · impact · Owner missing"],
    )
    coverage_choices([q], None, Language.EN)
    assert q.options == ["Other"]


def test_scoped_evidence_does_not_generate_redundant_register_fact():
    previous = _state("R1")
    previous.facts = [_fact("R1")]
    proposal = _patch(previous, ("R1", "probability", "high"))
    preserve_risk_answers(proposal, previous, "R1 probability high")
    [q] = previous.open_questions = proposal.open_questions
    result = run_extract(_patch(previous), previous=previous, answers=[chosen_answer(q, q.options[1])])
    assert result.facts == previous.facts
