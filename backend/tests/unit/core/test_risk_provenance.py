"""Facts and gaps with identical wording belong to independent risk attributes."""

import pytest
from pydantic import ValidationError

from brainstorm_agent.core.answers import QuestionAnswer, chosen_answer, match_answers
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.gate_questions import gate_id, gate_questions
from brainstorm_agent.core.models import AssistantAnalysis, FactItem
from brainstorm_agent.core.partial_coverage import PartialCoverage, PartialField, PartialStatus
from brainstorm_agent.core.questions import OpenQuestionItem, RiskAttribute, RiskEvidence, RiskGap, RiskRef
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


@pytest.mark.parametrize("detail", [None, "   "])
def test_manual_revision_settles_question_after_last_gap(detail):
    previous = _state("R1")
    previous.partial_fields[FIELD] = PartialCoverage(detail=detail, risk_gaps=[_gap("R1")])
    previous.open_questions = [
        OpenQuestionItem(
            question="What is R1 impact?",
            field=FIELD,
            risk_ref=RiskRef(risk_id="R1", attribute=RiskAttribute.IMPACT),
        ),
    ]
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


@pytest.mark.parametrize("qid", [gate_id("field:risks_by_category"), "ordinary"])
def test_expired_choices_are_removed_after_help(qid):
    q = OpenQuestionItem(
        id=qid,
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


def test_pending_register_combines_each_reason_once_through_confirmation():
    previous = _state("R1", "R10")
    previous.partial_fields[FIELD] = PartialCoverage(status=PartialStatus.PROPOSED, detail="Check suppliers")
    expected = ["Check suppliers"]
    for reason in ("Owner missing for R10", "Owner missing for R1", "Owner missing for R10"):
        patch = _patch(_state("R1", "R10"))
        patch.partial_fields = [PartialField(field=FIELD, detail=reason)]
        result = run_extract(patch, previous=previous, user_text=reason)
        [coverage] = result.partial_fields
        if reason not in expected:
            expected.append(reason)
        assert coverage.status is PartialStatus.PROPOSED
        assert coverage.detail == "\n".join(expected)
        previous.partial_fields[FIELD] = PartialCoverage(status=coverage.status, detail=coverage.detail)

    patch = _patch(previous)
    patch.confirmed_fields = [FIELD]
    result = run_extract(patch, previous=previous, user_text="Yes, confirm the proposal")
    [coverage] = result.partial_fields
    assert coverage.status is PartialStatus.PARTIAL
    assert coverage.detail == "\n".join(expected)
    assert list(confirmations(coverage, Language.EN)) == ["Resolved · Register · " + "\n".join(expected)]


def test_summary_withdrawal_cannot_confirm_unchanged_proposal():
    previous = _state("R1", "R2", "R3", "R4")
    _register(previous).pop()
    previous.partial_fields[FIELD] = PartialCoverage(status=PartialStatus.PROPOSED, risk_gaps=[_gap("R4")])
    after = previous.model_copy(deep=True)
    after.risks.pop()
    reconcile_manual_risks(previous, after)
    StageEditService.settle_edited_fields(previous, after)
    assert after.partial_fields[FIELD] == PartialCoverage(status=PartialStatus.PROPOSED)


def test_manual_gap_resolution_preserves_unassigned_blocking_question():
    previous = _state("R1", "R2", "R3")
    previous.partial_fields[FIELD] = PartialCoverage(risk_gaps=[_gap("R1")])
    previous.open_questions = [OpenQuestionItem(question="Who owns R2?", field=FIELD)]
    after = previous.model_copy(deep=True)
    _register(after)[0].impact = "high"
    reconcile_manual_risks(previous, after)
    StageEditService.settle_edited_fields(previous, after)
    assert after.open_questions == previous.open_questions


def test_rejected_collision_does_not_hide_valid_copy():
    previous = _state("R1", "R2")
    previous.facts = [_fact("R1")]
    patch = _patch(previous)
    patch.facts = [_fact("R2").model_copy(update={"id": previous.facts[0].id}), _fact("R2")]
    result = run_extract(patch, previous=previous, user_text="R2 is also low")
    assert _fact("R2") in result.facts
    assert _fact("R1") in result.facts


def test_new_risk_question_cannot_inherit_a_queued_answer_by_wording():
    state = _state("R1", "R2")
    q = OpenQuestionItem(
        question="Which impact?",
        field=FIELD,
        options=["High"],
        risk_ref=RiskRef(risk_id="R2", attribute=RiskAttribute.IMPACT),
    )
    answer = QuestionAnswer(
        question_id="original",
        question=q.question,
        field=q.field,
        stage=state.stage,
        option="High",
    )
    assert not match_answers([answer], [q], [], state.stage)
    assert match_answers([answer.model_copy(update={"question_id": q.id})], [q], [], state.stage)


def test_wrong_stage_reference_does_not_change_question_identity():
    patch = AssistantAnalysis(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        summary="",
        assistant_message="",
        extracted_fields=ProblemFields(),
        open_questions=[
            OpenQuestionItem(
                question="Who reports the incident?",
                field="users_actors",
                risk_ref=RiskRef(risk_id="R1", attribute=RiskAttribute.IMPACT),
            ),
        ],
    )
    result = run_extract(patch, user_text="Reporting takes too long.")
    [question] = result.open_questions
    assert question.field == "users_actors"
    assert question.risk_ref is None


def test_stale_risk_answer_cannot_move_to_legacy_question():
    previous = _state("R1", "R2", "R3")
    legacy = OpenQuestionItem(field=FIELD, question="Which impact?", options=["High"])
    targeted = legacy.model_copy(
        update={"id": "r1", "risk_ref": RiskRef(risk_id="R1", attribute=RiskAttribute.IMPACT)},
    )
    answer = QuestionAnswer(
        question_id="old-r3",
        question=legacy.question,
        field=FIELD,
        option="High",
        stage=previous.stage,
    )
    for questions in ([targeted, legacy], [legacy]):
        assert not match_answers([answer], questions, [], previous.stage)
        assert match_answers(
            [answer.model_copy(update={"question_id": legacy.id})],
            questions,
            [],
            previous.stage,
        )


@pytest.mark.parametrize(("prior", "incoming"), [(None, "R1"), ("R2", "R1"), ("R2", None)])
def test_repeated_id_cannot_retarget_an_open_question(prior, incoming):
    previous = _state("R1", "R2", "R3")
    question = OpenQuestionItem(
        question="Who owns the response?",
        field=FIELD,
        risk_ref=RiskRef(risk_id=prior, attribute=RiskAttribute.IMPACT) if prior else None,
    )
    previous.open_questions = [question]
    patch = _patch(previous)
    patch.open_questions = [
        question.model_copy(
            update={
                "risk_ref": RiskRef(risk_id=incoming, attribute=RiskAttribute.IMPACT) if incoming else None,
                "question": "What is R1 impact?",
            },
        ),
    ]
    result = run_extract(patch, previous=previous, user_text="I am checking.")
    assert result.open_questions[0] == question
    if incoming:
        assert len(result.open_questions) == 2
        assert result.open_questions[1].id != question.id
    else:
        assert result.open_questions == [question]
    after = previous.model_copy(deep=True)
    after.open_questions = result.open_questions
    _register(after)[0].impact = "high"
    reconcile_manual_risks(previous, after)
    StageEditService.settle_edited_fields(previous, after)
    assert after.open_questions == [question]


def test_repeated_evidence_cannot_reserve_an_unused_id():
    previous = _state("R1", "R2")
    patch = _patch(previous)
    second = _fact("R2").model_copy(update={"id": "shared"})
    patch.facts = [_fact("R1"), _fact("R1").model_copy(update={"id": "shared"}), second]
    result = run_extract(patch, previous=previous, user_text="Both impacts are low")
    assert result.facts == [_fact("R1"), second]


def test_distinct_question_with_reused_id_survives_once_under_a_new_id():
    previous = _state("R1", "R2", "R3")
    original = OpenQuestionItem(question="Who owns the response?")
    previous.open_questions = [original]
    incoming = OpenQuestionItem(
        id=original.id,
        field=FIELD,
        question="What is R1 impact?",
        risk_ref=RiskRef(risk_id="R1", attribute=RiskAttribute.IMPACT),
    )

    def repeat() -> AssistantAnalysis:
        patch = _patch(previous)
        patch.open_questions = [incoming.model_copy(deep=True)]
        return run_extract(patch, previous=previous, user_text="I am checking.")

    result = repeat()
    first, second = result.open_questions
    assert first == original
    assert second.id != original.id
    assert second == incoming.model_copy(update={"id": second.id})
    previous.open_questions = result.open_questions
    assert repeat().open_questions == [first, second]


@pytest.mark.parametrize("risk_id", ["R1", "absent"])
def test_collision_does_not_create_a_question_for_an_absent_or_withdrawn_risk(risk_id):
    previous = _state("R1", "R2")
    original = OpenQuestionItem(question="Who owns the response?")
    previous.open_questions = [original]
    patch = _patch(_state("R2"))
    patch.resolved_item_ids = ["R1"]
    patch.open_questions = [
        OpenQuestionItem(
            id=original.id,
            question="Which impact?",
            field=FIELD,
            risk_ref=RiskRef(risk_id=risk_id, attribute=RiskAttribute.IMPACT),
        ),
    ]
    result = run_extract(patch, previous=previous, user_text="Remove R1")
    assert result.open_questions == [original]


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("echo", [False, True])
def test_colliding_question_is_independent_of_batch_order(reverse, echo):
    previous = _state("R1")
    original = OpenQuestionItem(question="Who owns the response?")
    previous.open_questions = [original]
    incoming = OpenQuestionItem(
        id=original.id,
        field=FIELD,
        question="What is R1 impact?",
        risk_ref=RiskRef(risk_id="R1", attribute=RiskAttribute.IMPACT),
    )
    other = original if echo else incoming.model_copy(update={"id": "other"})
    patch = _patch(previous)
    patch.open_questions = [other, incoming] if reverse else [incoming, other]
    result = run_extract(patch, previous=previous, user_text="Checking")
    first, second = result.open_questions
    assert first == original
    assert second.id != original.id
    assert second == incoming.model_copy(update={"id": second.id})

    # A provider can repeat both the collision and a new copy in the next turn.
    previous.open_questions = result.open_questions
    fresh = incoming.model_copy(update={"id": "fresh"})
    patch = _patch(previous)
    patch.open_questions = [fresh, incoming] if reverse else [incoming, fresh]
    repeated = run_extract(patch, previous=previous, user_text="Checking again")
    assert repeated.open_questions == [first, second]


@pytest.mark.parametrize("wording", ["Which impact?", "  WHICH  impact? "])
def test_repeated_copy_preserves_the_displayed_answer_and_other_target(wording):
    previous = _state("R1", "R2")
    first = OpenQuestionItem(
        field=FIELD,
        question="Which impact?",
        options=["Low"],
        risk_ref=RiskRef(risk_id="R1", attribute=RiskAttribute.IMPACT),
    )
    previous.open_questions = [first]
    patch = _patch(previous)
    patch.open_questions = [
        first.model_copy(update={"id": "copy", "question": wording}),
        first.model_copy(
            update={"id": "other", "risk_ref": RiskRef(risk_id="R2", attribute=RiskAttribute.IMPACT)},
        ),
    ]
    result = run_extract(patch, previous=previous, user_text="Checking")
    old, other = result.open_questions
    assert old == first
    assert other.risk_ref is not None
    assert other.risk_ref.risk_id == "R2"
    answer = QuestionAnswer(
        question_id=first.id,
        question=first.question,
        stage=previous.stage,
        field=FIELD,
        option="Low",
    )
    [matched] = match_answers([answer], result.open_questions, [], previous.stage)
    assert matched.question_id == first.id
