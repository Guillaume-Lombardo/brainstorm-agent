"""Explicit risk changes belong to one identified risk."""

import pytest

from brainstorm_agent.core.answers import QuestionAnswer, chosen_answer, match_answers
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.models import FactItem, RiskAnalysis, RiskItem, StageState
from brainstorm_agent.core.partial_coverage import PartialCoverage, PartialStatus
from brainstorm_agent.core.questions import OpenQuestionItem, RiskAttribute, RiskEdit
from brainstorm_agent.core.risk_answers import (
    guard_risk_choices,
    preserve_risk_answers,
    reconcile_manual_risks,
)
from brainstorm_agent.core.stage_contracts import RiskField, RiskFields
from brainstorm_agent.graph.nodes.merge import merge_analysis
from brainstorm_agent.services.stage_edits import StageEditService
from tests.unit.graph.support import run_extract


def _risk(key: str) -> RiskItem:
    return RiskItem(
        id=key,
        category="privacy",
        description="Data leak",
        probability="low",
        impact="low",
        mitigation="Encrypt files.",
        action="Test encryption.",
    )


def _state(*ids: str) -> StageState:
    risks = [_risk(key) for key in ids]
    return StageState(
        stage=Stage.STAGE_5_RISK_STORMING,
        risks=risks,
        extracted_fields=RiskFields(
            risks_by_category=[RiskField.model_validate(item.model_dump()) for item in risks],
        ),
    )


def _patch(previous: StageState, *edits: tuple[str, str, str]) -> RiskAnalysis:
    return RiskAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        risks=previous.risks,
        extracted_fields=previous.extracted_fields,
        risk_edits=[
            RiskEdit(risk_id=key, attribute=RiskAttribute(attr), value=value) for key, attr, value in edits
        ],
    )


@pytest.mark.parametrize(
    "text",
    [
        "R1: impact high. Do not change R2 probability to high.",
        "R1: Mitigation: Apply the mitigation of R2. Action: Audit both.",
        "R1: Action: Prioritize high impact cases.",
        "R1: Action: Verify the checks. Do not retain client data.",
        "R1, R2 et R3 : impact élevé.",
        "Pour R1, impact faible, pour R2, probabilité moyenne.",
        "R1 & R2: impact high",
        "R1/R2: impact high",
        "R1, R2: impact high, but don't change probability",
        "R1 et R2 : impact high, mais ne change pas la probabilité",
        "Impact high for R2. R1: probability medium.",
        "R2: use the mitigation of R1, impact high. R1: probability medium.",
        "- R1: Mitigation: Encrypt backups.\n- Pour R2, réduire la probabilité à faible.",
        "R1: **Mitigation** should be weekly backups.",
        "Pour R1, la parade devient Ne jamais stocker de PDF.",
        "R1: Change the mitigation from weekly backups to daily backups.",
    ],
)
def test_even_wrong_cross_references_and_negations_cannot_change_saved_values(text):
    previous = _state("R1", "R2", "R3")
    patch = _patch(previous, ("R2", "probability", "high"))
    patch.risks = [
        r.model_copy(update={"action": "Rewrite", "impact": "high", "mitigation": ""})
        for r in reversed(previous.risks)
    ]
    preserve_risk_answers(patch, previous, text)
    assert patch.risks == previous.risks[::-1]
    assert patch.extracted_fields == previous.extracted_fields
    assert any(q.risk_choice and q.blocking for q in patch.open_questions)


def test_separate_clicks_bind_to_one_identifier_and_attribute():
    previous = _state("R1", "R10")
    patch = _patch(
        previous,
        ("R1", "impact", "high"),
        ("R10", "impact", "high"),
        ("R1", "action", "Never cache a PDF."),
    )
    preserve_risk_answers(
        patch,
        previous,
        "R1 and R10: high impact. R1: Action: Never cache a PDF.",
        language=Language.FR,
    )
    first, second, action = patch.open_questions
    assert len(set(first.options + second.options + action.options)) == 6
    assert "Conserver" in first.options[0]
    previous.open_questions = patch.open_questions
    preserve_risk_answers(
        patch,
        previous,
        "",
        choices={
            first.id: chosen_answer(first, first.options[0]),
            second.id: chosen_answer(second, second.options[1]),
        },
    )
    assert patch.open_questions == [action]
    assert [r.impact for r in patch.risks] == ["low", "high"]
    assert patch.risks[0] == previous.risks[0]
    assert previous.risks[1].impact == "low"


def test_competing_edits_require_selection_and_replacement_invalidates_previous_click():
    previous = _state("R1")
    patch = _patch(previous, ("R1", "impact", "high"), ("R1", "impact", "medium"), ("R1", "impact", "medium"))
    preserve_risk_answers(patch, previous, "high or medium")
    [question] = patch.open_questions
    assert question.risk_choice
    assert question.risk_choice.candidates == ["high", "medium"]
    previous.open_questions = [question]
    changed = _patch(previous, ("R1", "impact", "medium"))
    preserve_risk_answers(changed, previous, "medium")
    [replacement] = changed.open_questions
    assert replacement.id != question.id
    previous.open_questions = [replacement]
    preserve_risk_answers(
        changed,
        previous,
        "",
        choices={question.id: chosen_answer(question, question.options[2])},
    )
    assert changed.open_questions == [replacement]
    assert changed.risks == previous.risks


def test_stale_snapshot_and_long_options_cannot_authorize_hidden_values():
    previous = _state("R1")
    long = "x" * 2001
    patch = _patch(previous, ("R1", "action", long))
    preserve_risk_answers(patch, previous, long)
    [question] = patch.open_questions
    assert len(question.options) == 1
    assert question.risk_choice
    assert not question.risk_choice.candidates
    replacement = _patch(previous, ("R1", "action", "Audit"))
    preserve_risk_answers(replacement, previous, "Audit")
    [question] = replacement.open_questions
    previous.open_questions = [question]
    assert isinstance(previous.extracted_fields, RiskFields)
    assert previous.extracted_fields.risks_by_category
    previous.extracted_fields.risks_by_category[0].action = "Manual edit"
    preserve_risk_answers(
        replacement,
        previous,
        "",
        choices={question.id: chosen_answer(question, question.options[1])},
    )
    assert replacement.risks[0].action == "Manual edit"
    assert not replacement.open_questions


def test_missing_or_duplicate_identity_requires_clarification():
    previous = _state("R1", "R1", "R2")
    patch = _patch(previous, ("R1", "action", "Audit"), ("R9", "impact", "high"))
    preserve_risk_answers(patch, previous, "Audit. R9 high.")
    assert patch.risks == previous.risks
    assert patch.open_questions
    assert all(q.blocking and not q.risk_choice for q in patch.open_questions)


def test_register_wins_disagreements_and_receives_missing_attributes():
    patch = _patch(_state("R1"))
    patch.risks[0].impact = "medium"
    assert isinstance(patch.extracted_fields, RiskFields)
    assert patch.extracted_fields.risks_by_category
    patch.extracted_fields.risks_by_category[0].action = ""
    preserve_risk_answers(patch, None, "")
    assert patch.risks[0].impact == "low"
    assert patch.extracted_fields.risks_by_category[0].action == "Test encryption."


def test_manual_change_invalidates_only_the_superseded_choice():
    previous = _state("R1", "R2")
    patch = _patch(previous, ("R1", "impact", "high"), ("R2", "impact", "high"))
    preserve_risk_answers(patch, previous, "high")
    previous.open_questions = patch.open_questions
    after = previous.model_copy(deep=True)
    assert isinstance(after.extracted_fields, RiskFields)
    assert after.extracted_fields.risks_by_category
    after.extracted_fields.risks_by_category[0].impact = "medium"
    reconcile_manual_risks(previous, after)
    assert after.open_questions == [previous.open_questions[1]]
    assert after.risks[0].impact == "medium"


def test_repeated_id_in_provider_register_does_not_replace_a_commitment():
    previous = _state("R1")
    patch = _patch(previous)
    replacement = RiskField.model_validate({**_risk("R1").model_dump(), "impact": "high"})
    patch.extracted_fields = RiskFields(risks_by_category=[replacement, replacement])
    guard_risk_choices(patch, previous)
    patch = merge_analysis(previous=previous, patch=patch)
    preserve_risk_answers(patch, previous, "R1 impact high")
    assert patch.extracted_fields == previous.extracted_fields
    assert any(q.blocking for q in patch.open_questions)


@pytest.mark.parametrize("blank_all", [False, True])
@pytest.mark.parametrize("echo", [False, True])
def test_typed_edit_fills_a_missing_measure_even_without_any_saved_attributes(blank_all, echo):
    previous = _state("R1")
    assert isinstance(previous.extracted_fields, RiskFields)
    assert previous.extracted_fields.risks_by_category
    for risk in [*previous.risks, *previous.extracted_fields.risks_by_category]:
        risk.mitigation = ""
        if blank_all:
            risk.action = risk.probability = risk.impact = "TBD"
    patch = _patch(previous, ("R1", "mitigation", "Encrypt backups daily.")).model_copy(deep=True)
    if echo:
        patch.risks[0].mitigation = "Encrypt backups daily."
    preserve_risk_answers(patch, previous, "R1 mitigation: Encrypt backups daily.")
    [q] = patch.open_questions
    assert not patch.risks[0].mitigation
    previous.open_questions = [q]
    preserve_risk_answers(patch, previous, "", choices={q.id: chosen_answer(q, q.options[1])})
    assert not patch.open_questions
    assert isinstance(patch.extracted_fields, RiskFields)
    assert patch.extracted_fields.risks_by_category
    assert patch.extracted_fields.risks_by_category[0].mitigation == "Encrypt backups daily."
    assert patch.risks[0].mitigation == "Encrypt backups daily."
    assert not previous.risks[0].mitigation


def test_click_and_different_written_revision_still_ask_about_the_new_value():
    previous = _state("R1")
    first = _patch(previous, ("R1", "impact", "high"))
    preserve_risk_answers(first, previous, "high")
    [q] = first.open_questions
    previous.open_questions = [q]
    patch = _patch(previous, ("R1", "impact", "medium"))
    preserve_risk_answers(patch, previous, "Actually medium", choices={q.id: chosen_answer(q, q.options[1])})
    assert patch.risks[0].impact == "high"
    [new] = patch.open_questions
    assert new.id != q.id
    assert new.risk_choice
    assert new.risk_choice.current == "high"
    assert new.risk_choice.candidates == ["medium"]


@pytest.mark.parametrize(("text", "expected"), [("High.", True), ("Higher", False)])
def test_full_record_proposals_match_whole_words(text, expected):
    previous = _state("R1")
    patch = _patch(previous).model_copy(deep=True)
    patch.risks[0].impact = "high"
    preserve_risk_answers(patch, previous, text)
    assert bool(patch.open_questions) == expected
    assert patch.risks == previous.risks


@pytest.mark.parametrize("value", ["", "TBD"])
@pytest.mark.parametrize("edit_register", [True, False])
def test_manual_clear_invalidates_choice_and_survives_subsequent_turn(value, edit_register):
    previous = _state("R1")
    previous.facts = [FactItem(field="risks_by_category", statement="R1 impact is low.")]
    patch = _patch(previous, ("R1", "impact", "high"))
    preserve_risk_answers(patch, previous, "high")
    previous.open_questions = patch.open_questions
    after = previous.model_copy(deep=True)
    assert isinstance(after.extracted_fields, RiskFields)
    assert after.extracted_fields.risks_by_category
    target = after.extracted_fields.risks_by_category if edit_register else after.risks
    target[0].impact = value
    reconcile_manual_risks(previous, after)
    assert not after.open_questions
    after.facts = StageEditService.edited_facts(previous, after, sent=False)
    StageEditService.settle_edited_fields(previous, after)
    assert all(f.statement != "R1 impact is low." for f in after.facts)
    followup = _patch(after)
    preserve_risk_answers(followup, after, "Unrelated")
    assert followup.risks[0].impact == value
    assert followup.extracted_fields.model_dump()["risks_by_category"][0]["impact"] == value


def test_typed_edit_updates_the_stage_opening_proposal():
    previous = _state("R1")
    previous.partial_fields["risks_by_category"] = PartialCoverage(
        status=PartialStatus.PROPOSED,
        language=Language.EN,
    )
    patch = _patch(previous, ("R1", "impact", "high"))
    preserve_risk_answers(patch, previous, "Set R1 impact high")
    [question] = patch.open_questions
    assert patch.risks[0].impact == "low"
    previous.open_questions = [question]
    preserve_risk_answers(
        patch,
        previous,
        "",
        choices={question.id: chosen_answer(question, question.options[1])},
    )
    assert patch.risks[0].impact == "high"
    assert patch.extracted_fields.model_dump()["risks_by_category"][0]["impact"] == "high"


@pytest.mark.parametrize("language", [Language.EN, Language.FR])
@pytest.mark.parametrize("candidate", ["medium", "x" * 2001], ids=["padded", "long"])
def test_keep_is_actionable_for_padded_values_and_oversized_candidates(language, candidate):
    previous = _state("R1")
    assert isinstance(previous.extracted_fields, RiskFields)
    assert previous.extracted_fields.risks_by_category
    previous.extracted_fields.risks_by_category[0].impact = "low "
    patch = _patch(previous, ("R1", "impact", candidate))
    preserve_risk_answers(patch, previous, candidate, language=language)
    [q] = patch.open_questions
    previous.open_questions = [q]
    [click] = match_answers(
        [QuestionAnswer(question_id=q.id, question=q.question, option=q.options[0])],
        [q],
        [],
        previous.stage,
        language,
    )
    preserve_risk_answers(patch, previous, "", choices={q.id: click}, language=language)
    assert not patch.open_questions
    assert patch.risks[0].impact == "low "


@pytest.mark.parametrize("stage", [Stage.STAGE_1_PROBLEM_FRAMING, Stage.STAGE_5_RISK_STORMING])
def test_manual_change_outside_register_preserves_only_other_choices(stage):
    previous = StageState(stage=stage, risks=[_risk("R1"), _risk("R2")])
    patch = _patch(previous, ("R1", "impact", "high"), ("R2", "impact", "high"))
    preserve_risk_answers(patch, previous, "high")
    previous.open_questions = patch.open_questions
    after = previous.model_copy(deep=True)
    after.risks[0].impact = "medium"
    reconcile_manual_risks(previous, after)
    assert after.open_questions == [previous.open_questions[1]]


def test_competing_values_for_a_blank_stay_pending_across_a_provider_echo():
    previous = _state("R1")
    assert isinstance(previous.extracted_fields, RiskFields)
    assert previous.extracted_fields.risks_by_category
    previous.extracted_fields.risks_by_category[0].impact = previous.risks[0].impact = "TBD"
    patch = _patch(previous, ("R1", "impact", "medium"), ("R1", "impact", "high"))
    preserve_risk_answers(patch, previous, "medium or high")
    [q] = patch.open_questions
    previous.open_questions = [q]
    echo = _patch(previous).model_copy(deep=True)
    echo.risks[0].impact = "high"
    preserve_risk_answers(echo, previous, "Another topic")
    assert echo.risks[0].impact == "TBD"
    assert echo.open_questions == [q]


def test_unique_register_survives_ambiguous_narrative():
    previous = _state("R1")
    previous.risks.append(_risk("R1"))
    patch = _patch(previous).model_copy(deep=True)
    assert isinstance(patch.extracted_fields, RiskFields)
    assert patch.extracted_fields.risks_by_category
    patch.extracted_fields.risks_by_category[0].impact = "high"
    preserve_risk_answers(patch, previous, "R1 impact high")
    assert patch.extracted_fields.risks_by_category[0].impact == "low"
    assert patch.open_questions


def test_a_confirmed_attribute_cannot_be_overwritten_while_other_items_are_proposed():
    previous = _state("R1")
    previous.partial_fields["risks_by_category"] = PartialCoverage(
        status=PartialStatus.PROPOSED,
        language=Language.EN,
    )
    patch = _patch(previous, ("R1", "impact", "high"), ("R1", "impact", "medium"))
    preserve_risk_answers(patch, previous, "high or medium")
    [q] = patch.open_questions
    previous.open_questions = [q]
    confirm = _patch(previous)
    preserve_risk_answers(confirm, previous, "", choices={q.id: chosen_answer(q, q.options[1])})
    assert confirm.risks[0].impact == "high"
    previous.risks = confirm.risks
    previous.extracted_fields = confirm.extracted_fields
    previous.open_questions = confirm.open_questions
    next_turn = _patch(previous, ("R1", "impact", "medium"))
    preserve_risk_answers(next_turn, previous, "medium")
    assert next_turn.risks[0].impact == "high"
    assert next_turn.open_questions


def test_a_full_echo_cannot_restore_an_explicit_clear():
    previous = _state("R1")
    echo = _patch(previous).model_copy(deep=True)
    assert isinstance(previous.extracted_fields, RiskFields)
    assert previous.extracted_fields.risks_by_category
    previous.risks[0].impact = previous.extracted_fields.risks_by_category[0].impact = "TBD"
    preserve_risk_answers(echo, previous, "No other risks.")
    assert echo.risks[0].impact == "TBD"
    assert echo.extracted_fields == previous.extracted_fields


def test_a_click_cannot_silence_a_written_return_to_the_initial_value():
    previous = _state("R1")
    first = _patch(previous, ("R1", "impact", "high"))
    preserve_risk_answers(first, previous, "high")
    [q] = first.open_questions
    previous.open_questions = [q]
    patch = _patch(previous, ("R1", "impact", "low"))
    preserve_risk_answers(patch, previous, "Actually low", choices={q.id: chosen_answer(q, q.options[1])})
    assert patch.risks[0].impact == "high"
    [new] = patch.open_questions
    assert new.risk_choice
    assert new.risk_choice.candidates == ["low"]


def test_a_proposed_fact_does_not_state_that_the_change_was_applied():
    previous = _state("R1")
    patch = _patch(previous, ("R1", "impact", "high"))
    patch.facts = [FactItem(field="risks_by_category", statement="R1 impact is high")]
    result = run_extract(patch, previous=previous, user_text="R1 impact high")
    assert result.open_questions
    assert all(f.statement != "R1 impact is high" for f in result.facts)


def test_typed_answer_can_fill_a_previously_unknown_impact():
    previous = _state("R1")
    assert isinstance(previous.extracted_fields, RiskFields)
    assert previous.extracted_fields.risks_by_category
    previous.risks[0].impact = previous.extracted_fields.risks_by_category[0].impact = "TBD"
    previous.open_questions = [
        OpenQuestionItem(id="q", question="R1 impact?", field="risks_by_category", unknown=True),
    ]
    patch = _patch(previous, ("R1", "impact", "high"))
    patch.resolved_question_ids = ["q"]
    result = run_extract(patch, previous=previous, user_text="R1 impact high")
    assert result.risks[0].impact == "TBD"
    assert any(q.risk_choice for q in result.open_questions)
    assert any(q.id == "q" and q.unknown for q in result.open_questions)
    assert not result.clarifications


@pytest.mark.parametrize("edit_register", [True, False])
def test_unrelated_manual_edit_does_not_copy_an_untouched_blank(edit_register):
    previous = _state("R1", "R2")
    assert isinstance(previous.extracted_fields, RiskFields)
    assert previous.extracted_fields.risks_by_category
    source = previous.extracted_fields.risks_by_category if edit_register else previous.risks
    source[0].mitigation = ""
    proposal = _patch(previous, ("R1", "mitigation", "Encrypt backups."))
    preserve_risk_answers(proposal, previous, "Encrypt backups.")
    previous.open_questions = proposal.open_questions
    [q] = previous.open_questions
    after = previous.model_copy(deep=True)
    assert isinstance(after.extracted_fields, RiskFields)
    assert after.extracted_fields.risks_by_category
    changed = after.extracted_fields.risks_by_category if edit_register else after.risks
    untouched = after.risks if edit_register else after.extracted_fields.risks_by_category
    changed[1].impact = "high"
    reconcile_manual_risks(previous, after)
    assert untouched[0].mitigation == "Encrypt files."
    assert after.open_questions == [q]
    assert after.risks[1].impact == "high"
    assert after.extracted_fields.risks_by_category[1].impact == "high"


def test_one_answer_fills_an_unknown_after_competing_edits():
    previous = _state("R1")
    assert isinstance(previous.extracted_fields, RiskFields)
    assert previous.extracted_fields.risks_by_category
    previous.extracted_fields.risks_by_category[0].impact = previous.risks[0].impact = "TBD"
    patch = _patch(previous, ("R1", "impact", "medium"), ("R1", "impact", "high"))
    preserve_risk_answers(patch, previous, "medium or high")
    previous.open_questions = patch.open_questions
    assert len(previous.open_questions) == 1
    answer = _patch(previous, ("R1", "impact", "high"))
    preserve_risk_answers(answer, previous, "high")
    [q] = answer.open_questions
    assert answer.risks[0].impact == "TBD"
    previous.open_questions = [q]
    preserve_risk_answers(answer, previous, "", choices={q.id: chosen_answer(q, q.options[1])})
    assert answer.risks[0].impact == "high"
    assert not answer.open_questions


def test_unquoted_competing_full_records_cannot_fill_a_blank():
    previous = _state("R1")
    assert isinstance(previous.extracted_fields, RiskFields)
    assert previous.extracted_fields.risks_by_category
    previous.extracted_fields.risks_by_category[0].mitigation = previous.risks[0].mitigation = ""
    patch = _patch(previous).model_copy(deep=True)
    assert isinstance(patch.extracted_fields, RiskFields)
    assert patch.extracted_fields.risks_by_category
    patch.risks[0].mitigation = "Encrypt backups."
    patch.extracted_fields.risks_by_category[0].mitigation = "Delete old files."
    preserve_risk_answers(patch, previous, "No other risks.")
    # Read back through fresh names: the call mutates both risks in place.
    risk, category_risk = patch.risks[0], patch.extracted_fields.risks_by_category[0]
    assert not risk.mitigation
    assert not category_risk.mitigation


def test_edit_of_partial_summary_keeps_question_on_register_only_risk():
    previous = _state("R1", "R2")
    previous.risks = previous.risks[:1]
    proposal = _patch(previous, ("R2", "impact", "high"))
    preserve_risk_answers(proposal, previous, "R2 impact high")
    [question] = proposal.open_questions
    previous.open_questions = [question]
    after = previous.model_copy(deep=True)
    after.risks[0].impact = "medium"
    reconcile_manual_risks(previous, after)
    assert after.open_questions == [question]


def test_short_candidate_can_replace_an_oversized_saved_value():
    previous = _state("R1")
    assert isinstance(previous.extracted_fields, RiskFields)
    assert previous.extracted_fields.risks_by_category
    previous.extracted_fields.risks_by_category[0].action = previous.risks[0].action = "x" * 2001
    patch = _patch(previous, ("R1", "action", "Audit"))
    preserve_risk_answers(patch, previous, "Audit")
    [q] = patch.open_questions
    assert len(q.options) == 2
    previous.open_questions = [q]
    preserve_risk_answers(patch, previous, "", choices={q.id: chosen_answer(q, q.options[1])})
    assert patch.risks[0].action == "Audit"
    assert not patch.open_questions


def test_unrelated_edit_cannot_close_a_previous_unknown():
    previous = _state("R1", "R2")
    assert isinstance(previous.extracted_fields, RiskFields)
    assert previous.extracted_fields.risks_by_category
    previous.risks[0].impact = previous.extracted_fields.risks_by_category[0].impact = "TBD"
    previous.open_questions = [
        OpenQuestionItem(id="q", question="R1 impact?", field="risks_by_category", unknown=True),
    ]
    patch = _patch(previous, ("R2", "impact", "high"))
    patch.resolved_question_ids = ["q"]
    result = run_extract(patch, previous=previous, user_text="R2 impact high")
    assert any(q.id == "q" and q.unknown for q in result.open_questions)
    assert any(q.risk_choice and q.risk_choice.risk_id == "R2" for q in result.open_questions)
