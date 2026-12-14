"""Only a choice can settle an existing risk attribute."""

from brainstorm_agent.core.answers import QuestionAnswer, chosen_answer, match_answers
from brainstorm_agent.core.models import FactItem, StageState
from brainstorm_agent.core.questions import OpenQuestionItem
from brainstorm_agent.core.risk_answers import preserve_risk_answers, reconcile_manual_risks
from brainstorm_agent.core.stage_contracts import RiskField, RiskFields
from tests.unit.core.test_risk_answers import _patch, _state
from tests.unit.graph.support import run_extract, run_help


def _register(state: StageState) -> list[RiskField]:
    assert isinstance(state.extracted_fields, RiskFields)
    assert state.extracted_fields.risks_by_category
    return state.extracted_fields.risks_by_category


def test_second_blank_cannot_answer_first():
    previous = _state("R1", "R2")
    for item in [*previous.risks, *_register(previous)]:
        item.impact = "TBD"
    previous.open_questions = [
        OpenQuestionItem(id="q", question="R1 impact?", field="risks_by_category", unknown=True),
    ]
    patch = _patch(previous, ("R2", "impact", "high"))
    patch.resolved_question_ids = ["q"]
    result = run_extract(patch, previous=previous, user_text="R2 impact high")
    assert result.risks[1].impact == "TBD"
    assert any(q.risk_choice and q.risk_choice.risk_id == "R2" for q in result.open_questions)
    assert not result.clarifications
    assert any(q.id == "q" and q.unknown for q in result.open_questions)


def test_duplicate_in_register_cannot_be_authorized_by_summary():
    previous = _state("R1")
    register = _register(previous)
    register.append(register[0].model_copy(update={"impact": "medium"}))
    patch = _patch(previous, ("R1", "impact", "high"))
    preserve_risk_answers(patch, previous, "R1 impact high")
    assert patch.open_questions
    assert not any(q.risk_choice for q in patch.open_questions)


def test_summary_only_risk_keeps_pending_choice_after_unrelated_edit():
    previous = _state("R1", "R2")
    _register(previous).pop()
    patch = _patch(previous, ("R2", "impact", "high"))
    preserve_risk_answers(patch, previous, "R2 impact high")
    [q] = patch.open_questions
    previous.open_questions = [q]
    after = previous.model_copy(deep=True)
    _register(after)[0].impact = "medium"
    reconcile_manual_risks(previous, after)
    assert after.open_questions == [q]


def test_empty_legacy_value_choice_can_still_be_used():
    previous = _state("R1")
    previous.risks[0].impact = _register(previous)[0].impact = ""
    patch = _patch(previous, ("R1", "impact", "medium"), ("R1", "impact", "high"))
    preserve_risk_answers(patch, previous, "medium or high")
    [q] = patch.open_questions
    q.options[0] = "Keep · R1 · impact · "
    previous.open_questions = [q]
    preserve_risk_answers(patch, previous, "", choices={q.id: chosen_answer(q, q.options[1])})
    assert patch.risks[0].impact == "high"
    assert not patch.open_questions


def _proposal_with_reason() -> tuple[StageState, OpenQuestionItem, FactItem]:
    previous = _state("R1")
    reason = FactItem(
        id="fact-1",
        statement="R1 impact is low because data is anonymised.",
        field="risks_by_category",
    )
    previous.facts = [reason]
    patch = _patch(previous, ("R1", "impact", "high"))
    proposed = run_extract(patch, previous=previous, user_text="R1 impact high")
    [question] = proposed.open_questions
    previous.open_questions = [question]
    previous.facts = proposed.facts
    return previous, question, reason


def test_keep_preserves_why_the_user_chose_low():
    previous, question, reason = _proposal_with_reason()
    result = run_extract(
        _patch(previous),
        previous=previous,
        answers=[chosen_answer(question, question.options[0])],
    )
    assert not result.open_questions
    assert result.risks[0].impact == "low"
    assert reason in result.facts


def test_unchanged_pending_facts_have_stable_ids():
    previous, question, _reason = _proposal_with_reason()
    result = run_extract(_patch(previous), previous=previous, user_text="Still thinking.")
    assert result.open_questions == [question]
    assert [f.statement for f in previous.facts] == [f.statement for f in result.facts]
    assert [f.id for f in previous.facts] == [f.id for f in result.facts]


def test_unquoted_echo_cannot_close_a_missing_impact():
    previous = _state("R1")
    previous.risks[0].impact = _register(previous)[0].impact = "TBD"
    previous.open_questions = [
        OpenQuestionItem(id="q", question="R1 impact?", field="risks_by_category", unknown=True),
    ]
    patch = _patch(previous).model_copy(deep=True)
    assert isinstance(patch.extracted_fields, RiskFields)
    assert patch.extracted_fields.risks_by_category
    patch.extracted_fields.risks_by_category[0].impact = "low"
    patch.resolved_question_ids = ["q"]
    result = run_extract(patch, previous=previous, user_text="No other risks.")
    assert result.risks[0].impact == "TBD"
    assert any(q.id == "q" and q.unknown for q in result.open_questions)


def test_rejected_proposal_leaves_no_false_fact():
    previous = _state("R1")
    patch = _patch(previous, ("R9", "impact", "high"))
    patch.facts = [FactItem(field="risks_by_category", statement="R1 impact is high")]
    result = run_extract(patch, previous=previous, user_text="R9 impact high")
    assert result.risks[0].impact == "low"
    assert all(f.statement != "R1 impact is high" for f in result.facts)


def test_unbound_unknown_requires_its_own_explicit_acknowledgement():
    previous = _state("R1", "R2")
    q = OpenQuestionItem(id="review", question="R1 impact?", field="risks_by_category")
    unknown = chosen_answer(q, "", unknown=True)
    update = run_help([q], [unknown])
    [offered] = [OpenQuestionItem.model_validate(item) for item in update["analysis"]["open_questions"]]
    assert offered.unknown
    assert offered.options
    previous.open_questions = [offered]
    answer = QuestionAnswer(
        question_id=q.id,
        question=q.question,
        stage=previous.stage,
        field=q.field,
        option=offered.options[0],
    )
    stale = answer.model_copy(update={"question_id": "old-id"})
    assert not match_answers([stale], [offered], [], previous.stage)
    clicks = match_answers([answer], [offered], [], previous.stage)
    result = run_extract(_patch(previous), previous=previous, answers=clicks)
    assert not result.open_questions
    assert result.extracted_fields == previous.extracted_fields


def test_unknown_edit_cannot_create_its_own_target():
    previous = _state("R1")
    patch = _patch(_state("R1", "R9"), ("R9", "impact", "high"))
    result = run_extract(patch, previous=previous, user_text="R9 impact high")
    assert result.open_questions
    assert result.risks == previous.risks
    assert result.extracted_fields == previous.extracted_fields


def test_duplicate_register_blocks_raw_replacement():
    previous = _state("R1")
    register = _register(previous)
    register.append(register[0].model_copy(update={"impact": "medium"}))
    patch = _patch(_state("R1"), ("R1", "impact", "high"))
    patch.risks[0].impact = "high"
    result = run_extract(patch, previous=previous, user_text="R1 impact high")
    assert result.open_questions
    assert result.risks == previous.risks
    assert result.extracted_fields == previous.extracted_fields
