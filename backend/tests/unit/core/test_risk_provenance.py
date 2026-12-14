"""Facts and gaps with identical wording belong to independent risk attributes."""

from brainstorm_agent.core.answers import chosen_answer
from brainstorm_agent.core.models import FactItem
from brainstorm_agent.core.partial_coverage import PartialCoverage
from brainstorm_agent.core.questions import RiskAttribute, RiskEvidence, RiskGap
from brainstorm_agent.core.risk_answers import preserve_risk_answers, reconcile_manual_risks
from brainstorm_agent.services.llm_contracts import decode_provider_partial_fields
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
