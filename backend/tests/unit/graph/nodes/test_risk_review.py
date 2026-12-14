"""Risk review across structured extraction, merge and choice handling."""

from brainstorm_agent.core.answers import chosen_answer
from brainstorm_agent.core.gate_questions import gate_id
from brainstorm_agent.core.models import FactItem
from brainstorm_agent.core.partial_coverage import PartialCoverage, PartialField
from brainstorm_agent.core.questions import OpenQuestionItem
from brainstorm_agent.core.stage_contracts import RiskFields
from tests.unit.core.test_risk_answers import _patch, _state
from tests.unit.core.test_risk_choices import _register
from tests.unit.graph.support import run_extract


def test_repeated_claim_does_not_remove_unbound_fact():
    previous = _state("R1")
    previous.open_questions = [
        OpenQuestionItem(id="q", question="Impact?", field="risks_by_category", unknown=True),
    ]
    previous.facts = [FactItem(id="original", statement="Alice owns R1")]
    patch = _patch(previous)
    patch.facts = [FactItem(field="risks_by_category", statement="Alice owns R1")]
    result = run_extract(patch, previous=previous, user_text="Alice owns R1")
    assert result.facts == previous.facts


def test_confirming_unknown_field_check_settles_its_gap():
    previous = _state("R1")
    previous.partial_fields["risks_by_category"] = PartialCoverage(detail="Confirm supplier coverage")
    option = "All suppliers are covered"
    q = OpenQuestionItem(
        id=gate_id("field:risks_by_category"),
        question="Suppliers covered?",
        field="risks_by_category",
        unknown=True,
        options=[option],
    )
    previous.open_questions = [q]
    patch = _patch(previous)
    patch.confirmed_fields = ["risks_by_category"]
    patch.resolved_question_ids = [q.id]
    result = run_extract(patch, previous=previous, user_text=option, answers=[chosen_answer(q, option)])
    assert not result.partial_fields
    assert not result.open_questions


def test_unknown_rule_does_not_prevent_retiring_incomplete_risk():
    previous = _state("R1", "R2", "R3", "R4")
    previous.risks[0].impact = _register(previous)[0].impact = "TBD"
    previous.open_questions = [
        OpenQuestionItem(
            id=gate_id("concrete_risks"),
            question="Complete risks?",
            field="risks_by_category",
            unknown=True,
        ),
    ]
    remaining = _state("R2", "R3", "R4")
    patch = _patch(remaining)
    patch.resolved_item_ids = ["R1"]
    result = run_extract(patch, previous=previous, user_text="Remove R1")
    assert result.risks == remaining.risks
    assert result.extracted_fields == remaining.extracted_fields


def test_unanswered_gap_survives_a_second_reason():
    previous = _state("R0", "R1")
    previous.partial_fields["risks_by_category"] = PartialCoverage(detail="R1 needs an owner")
    previous.open_questions = [
        OpenQuestionItem(id="q", question="Impact?", field="risks_by_category", unknown=True),
    ]
    patch = _patch(previous)
    patch.partial_fields = [PartialField(field="risks_by_category", detail="R0 impact is still unknown")]
    result = run_extract(patch, previous=previous, user_text="Still thinking about R0")
    [reason] = result.partial_fields
    assert "R1 needs an owner" in reason.reason
    assert "R0 impact is still unknown" in reason.reason


def test_unaddressed_duplicate_does_not_discard_new_facts():
    previous = _state("R0")
    previous.risks = []
    _register(previous).append(_register(previous)[0].model_copy(update={"impact": "medium"}))
    patch = _patch(_state())
    patch.extracted_fields = RiskFields()
    fact = FactItem(field="risks_by_category", statement="Risk owners are reviewed monthly.")
    patch.facts = [fact]
    result = run_extract(patch, previous=previous, user_text=fact.statement)
    assert fact in result.facts


def test_consistent_retraction_with_unrelated_unknown():
    previous = _state("R1", "R2")
    previous.open_questions = [
        OpenQuestionItem(id="q", question="R1 impact?", field="risks_by_category", unknown=True),
    ]
    remaining = _state("R1")
    patch = _patch(remaining)
    patch.resolved_item_ids = ["R2"]
    result = run_extract(patch, previous=previous, user_text="Remove R2")
    assert result.risks == remaining.risks
    assert result.extracted_fields == remaining.extracted_fields
    assert result.open_questions == previous.open_questions


def test_rejected_unquoted_drift_preserves_unrelated_gap():
    previous = _state("R0", "R1")
    previous.partial_fields["risks_by_category"] = PartialCoverage(detail="R1 needs an owner")
    previous.facts = [FactItem(field="risks_by_category", statement="R0 impact low due to WAF")]
    patch = _patch(previous).model_copy(deep=True)
    assert isinstance(patch.extracted_fields, RiskFields)
    assert patch.extracted_fields.risks_by_category
    patch.extracted_fields.risks_by_category[0].impact = "high"
    patch.facts = [FactItem(field="risks_by_category", statement="R0 impact high")]
    result = run_extract(patch, previous=previous, user_text="Still thinking about timeline.")
    assert result.extracted_fields == previous.extracted_fields
    assert result.facts == previous.facts
    assert [p.detail for p in result.partial_fields] == ["R1 needs an owner"]


def test_retiring_one_risk_cannot_settle_another_risks_legacy_gap():
    previous = _state("R1", "R2", "R3", "R4")
    previous.partial_fields["risks_by_category"] = PartialCoverage(detail="Who owns the R1 mitigation?")
    previous.open_questions = [
        OpenQuestionItem(
            id=gate_id("field:risks_by_category"),
            field="risks_by_category",
            question="Coverage?",
            unknown=True,
        ),
    ]
    patch = _patch(_state("R1", "R2", "R3"))
    patch.resolved_item_ids = ["R4"]
    result = run_extract(patch, previous=previous, user_text="Remove R4")
    assert [gap.detail for gap in result.partial_fields] == ["Who owns the R1 mitigation?"]


def test_duplicate_registry_does_not_invalidate_unchanged_facts():
    previous = _state("R1", "R3")
    _register(previous).append(_register(previous)[1].model_copy(update={"impact": "high"}))
    previous.facts = [FactItem(field="risks_by_category", statement="R1 impact is low due to anonymisation")]
    patch = _patch(_state())
    patch.extracted_fields = RiskFields()
    result = run_extract(patch, previous=previous, user_text="Still thinking.")
    assert result.facts == previous.facts


def test_rejected_claim_with_same_id_preserves_original():
    previous = _state("R1")
    previous.open_questions = [
        OpenQuestionItem(id="q", question="Impact?", field="risks_by_category", unknown=True),
    ]
    previous.facts = [FactItem(id="f1", statement="Alice owns R1")]
    patch = _patch(previous)
    patch.facts = [FactItem(id="f1", field="risks_by_category", statement="Bob owns R1")]
    result = run_extract(patch, previous=previous, user_text="Still thinking")
    assert result.facts == previous.facts


def test_overlapping_ids_keep_both_reasons():
    previous = _state("R1", "R10")
    previous.open_questions = [
        OpenQuestionItem(id="q", question="Owner?", field="risks_by_category", unknown=True),
    ]
    previous.partial_fields["risks_by_category"] = PartialCoverage(detail="Owner missing for R10.")
    patch = _patch(previous)
    patch.partial_fields = [PartialField(field="risks_by_category", detail="Owner missing for R1.")]
    result = run_extract(patch, previous=previous, user_text="Owner missing for R1.")
    assert all(f"Owner missing for {key}." in result.partial_fields[0].reason for key in ["R1", "R10"])


def test_click_alone_on_confirmed_field_check_settles_legacy_detail():
    previous = _state("R1")
    previous.partial_fields["risks_by_category"] = PartialCoverage(detail="Confirm supplier coverage")
    option = "All suppliers are covered"
    q = OpenQuestionItem(
        id=gate_id("field:risks_by_category"),
        question="Covered?",
        field="risks_by_category",
        unknown=True,
        options=[option],
    )
    previous.open_questions = [q]
    patch = _patch(previous)
    patch.confirmed_fields = ["risks_by_category"]
    result = run_extract(patch, previous=previous, answers=[chosen_answer(q, option)])
    assert not result.partial_fields


def test_unrelated_click_cannot_clear_legacy_detail():
    previous = _state("R1")
    previous.partial_fields["risks_by_category"] = PartialCoverage(detail="Confirm supplier coverage")
    q = OpenQuestionItem(id="q", question="Impact?", field="risks_by_category", options=["high"])
    previous.open_questions = [q]
    patch = _patch(previous).model_copy(deep=True)
    assert isinstance(patch.extracted_fields, RiskFields)
    assert patch.extracted_fields.risks_by_category
    patch.extracted_fields.risks_by_category[0].action = "Replace"
    result = run_extract(
        patch,
        previous=previous,
        user_text="Something else.",
        answers=[chosen_answer(q, "high")],
    )
    assert [p.detail for p in result.partial_fields] == ["Confirm supplier coverage"]
