"""Risk fidelity is independent of the transition decision and the judge."""

from brainstorm_agent.core.enums import Stage
from brainstorm_agent.core.models import RiskItem, StageState
from brainstorm_agent.evaluation.fidelity import risk_mismatches
from brainstorm_agent.evaluation.models import load_scenarios
from brainstorm_agent.evaluation.runner import default_scenarios


def test_fidelity_checks_both_views_by_id_and_flags_missing_or_duplicate_risks():
    checkpoint = load_scenarios(default_scenarios())[0].turns[5]
    fields = checkpoint.recorded_analysis["extracted_fields"]
    first, second, third = [RiskItem.model_validate(item) for item in fields["risks_by_category"]]
    state = StageState(
        stage=Stage.STAGE_5_RISK_STORMING,
        extracted_fields=fields,
        risks=[third, second, first],
    )
    state.risks[0].probability = " Medium. "
    assert not risk_mismatches(checkpoint.expected_risks, state)
    state.risks = [third, third, first.model_copy(update={"probability": "high"})]
    changes = risk_mismatches(checkpoint.expected_risks, state)
    assert [(item.source, item.id, item.field, item.actual) for item in changes] == [
        ("risks", "R1", "probability", "high"),
        ("risks", "R2", "count", "0"),
        ("risks", "R3", "count", "2"),
    ]
