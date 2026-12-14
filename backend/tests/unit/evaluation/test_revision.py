"""Replay the captured risk revisions through the production extraction node."""

import json
from pathlib import Path

from brainstorm_agent.core.enums import Language
from brainstorm_agent.core.gate_questions import gate_questions
from brainstorm_agent.core.models import RiskAnalysis, StageState
from brainstorm_agent.core.risk_provenance import REGISTER, coverage_choices
from brainstorm_agent.core.validation import validate_stage
from tests.unit.graph.support import run_extract


def test_captured_edits_preserve_negative_instructions_and_wait_for_confirmation():
    case = json.loads(Path(__file__).with_name("revision.json").read_text())
    assert set(case["outputs"]) == {"GLM-5.3-Flash", "claude-opus-5-5"}
    for model, raw in case["outputs"].items():
        previous = StageState.model_validate(case["previous"])
        result = run_extract(RiskAnalysis.model_validate(raw), previous=previous, user_text=case["input"])
        assert result.risks == previous.risks, model
        assert result.extracted_fields == previous.extracted_fields, model
        choices = [q.risk_choice for q in result.open_questions if q.blocking and q.risk_choice]
        assert len(choices) == 2, model
        assert {(c.risk_id, c.attribute): c.candidates for c in choices} == {
            ("R1", "impact"): ["high"],
            ("R1", "action"): ["Verify the checks. Do not retain client data."],
        }, model


def test_captured_risk_evidence_and_gaps_are_independent():
    case = json.loads(Path(__file__).with_name("risk-provenance.json").read_text())
    assert set(case["outputs"]) == {"GLM-5.3-Flash", "claude-opus-5-5"}
    for model, raw in case["outputs"].items():
        previous = StageState.model_validate(case["previous"])
        result = run_extract(RiskAnalysis.model_validate(raw), previous=previous, user_text=case["input"])
        assert result.extracted_fields == previous.extracted_fields, model
        assert {
            (ref.risk_id, ref.attribute, ref.value) for fact in result.facts if (ref := fact.risk_ref)
        } == {
            ("R1", "impact", "low"),
            ("R2", "probability", "low"),
        }, model
        assert {(g.risk_id, g.attribute) for p in result.partial_fields for g in p.risk_gaps} == {
            ("R1", "mitigation"),
            ("R2", "action"),
        }, model

        partial = {p.field: p for p in result.partial_fields}
        validation = validate_stage(
            stage=result.stage,
            extracted_fields=result.extracted_fields.model_dump(),
            partial_fields=partial,
            open_questions=result.open_questions,
        )
        gates = gate_questions(
            validation,
            language=Language.EN,
            partial_fields=partial,
            contradictions=[],
            model_questions=result.open_questions,
        )
        coverage_choices(gates, partial[REGISTER], Language.EN)
        options = [opt for q in gates for opt in q.options]
        for gap in partial[REGISTER].risk_gaps:
            assert f"Resolved · {gap.risk_id} · {gap.attribute} · {gap.reason}" in options, model
