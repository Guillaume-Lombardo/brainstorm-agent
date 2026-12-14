"""Explicit risk changes belong to one identified risk."""

from brainstorm_agent.core.enums import Stage
from brainstorm_agent.core.models import AssistantAnalysis, RiskItem, StageState
from brainstorm_agent.core.risk_answers import preserve_risk_answers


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


def test_several_risks_in_one_message_bind_by_id_not_model_order():
    analysis = AssistantAnalysis(summary="", assistant_message="", risks=[_risk("R10"), _risk("R1")])
    preserve_risk_answers(
        analysis,
        None,
        "R1: High impact and 3% probability. Mitigation: Delete the file. Action: Inspect logs. R10: Impact: medium. Probability: 1/5. Mitigation: Encrypt the disk.",
    )
    other, first = analysis.risks
    assert (first.impact, first.probability, first.mitigation, first.action) == (
        "High",
        "3%",
        "Delete the file.",
        "Inspect logs.",
    )
    assert (other.impact, other.probability, other.mitigation) == ("medium", "1/5", "Encrypt the disk.")


def test_a_rating_revision_changes_only_that_rating():
    saved = _risk("R5")
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, risks=[saved])
    rewritten = saved.model_copy(update={"impact": "high", "probability": "medium", "mitigation": "Monitor."})
    analysis = AssistantAnalysis(summary="", assistant_message="", risks=[rewritten])
    preserve_risk_answers(analysis, previous, "R5: probability is high.")
    assert analysis.risks == [saved.model_copy(update={"probability": "high"})]
    assert previous.risks == [saved]


def test_another_risk_even_if_omitted_by_the_model_cannot_supply_a_rating():
    analysis = AssistantAnalysis(summary="", assistant_message="", risks=[_risk("R1")])
    preserve_risk_answers(analysis, None, "R1: low probability. R2: high impact. Mitigation: Backup.")
    assert analysis.risks == [_risk("R1")]


def test_a_revision_cannot_leak_into_another_risk_or_wipe_a_saved_value():
    first = _risk("R1").model_copy(update={"probability": "high"})
    second = _risk("R2")
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, risks=[first, second])
    changed = first.model_copy(update={"probability": "low", "mitigation": "", "action": " "})
    analysis = AssistantAnalysis(summary="", assistant_message="", risks=[changed, second])
    preserve_risk_answers(
        analysis,
        previous,
        "R2: low probability. Mitigation: Encrypt, verify, then archive. Action: Audit the logs.",
    )
    assert analysis.risks == [
        first,
        second.model_copy(
            update={"mitigation": "Encrypt, verify, then archive.", "action": "Audit the logs."},
        ),
    ]
    assert previous.risks[1] == _risk("R2")


def test_an_action_referring_to_high_impact_cases_does_not_rate_the_risk():
    item = _risk("R5")
    analysis = AssistantAnalysis(summary="", assistant_message="", risks=[item])
    preserve_risk_answers(analysis, None, "R5: Action: Prioritize high impact cases.")
    assert analysis.risks == [item.model_copy(update={"action": "Prioritize high impact cases."})]


def test_cross_reference_inside_mitigation_does_not_change_action_owner():
    analysis = AssistantAnalysis(summary="", assistant_message="", risks=[_risk("R1"), _risk("R2")])
    preserve_risk_answers(
        analysis,
        None,
        "R1: Mitigation: Apply controls for R2 as well. Action: Audit both.",
    )
    assert analysis.risks[0].mitigation == "Apply controls for R2 as well."
    assert analysis.risks[0].action == "Audit both."
    assert analysis.risks[1] == _risk("R2")


def test_risk_corrections_in_prose_and_local_labels():
    saved = _risk("R1").model_copy(update={"probability": "high"})
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, risks=[saved])
    for text, key, value in [
        ("Lower R1's probability to low, we added MFA.", "probability", "low"),
        ("R1 mitigation should be weekly backups instead", "mitigation", "weekly backups"),
        (
            "Pour r1, remplace la mitigation par une rotation hebdomadaire",
            "mitigation",
            "une rotation hebdomadaire",
        ),
        ("r1 : parade : Chiffrer les disques.", "mitigation", "Chiffrer les disques."),
    ]:
        analysis = AssistantAnalysis(
            summary="",
            assistant_message="",
            risks=[_risk("R1").model_copy(update={key: value})],
        )
        preserve_risk_answers(analysis, previous, text)
        assert analysis.risks == [saved.model_copy(update={key: value})]


def test_markdown_labels_do_not_become_part_of_the_answer():
    analysis = AssistantAnalysis(summary="", assistant_message="", risks=[_risk("R1")])
    preserve_risk_answers(
        analysis,
        None,
        "- **R1:** *Mitigation:* Compare totals. **Action:** Test the export.",
    )
    assert analysis.risks[0].mitigation == "Compare totals."
    assert analysis.risks[0].action == "Test the export."
