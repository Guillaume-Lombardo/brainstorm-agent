"""Explicit risk changes belong to one identified risk."""

import pytest

from brainstorm_agent.core.answers import chosen_answer
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.models import RiskAnalysis, RiskItem, StageState
from brainstorm_agent.core.questions import RiskAttribute, RiskEdit
from brainstorm_agent.core.risk_answers import guard_risk_choices, preserve_risk_answers
from brainstorm_agent.core.stage_contracts import RiskField, RiskFields
from brainstorm_agent.graph.nodes.merge import merge_analysis
from brainstorm_agent.services.stage_edits import StageEditService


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
    StageEditService.settle_edited_fields(previous, after)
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
