"""Explicit risk changes belong to one identified risk."""

from brainstorm_agent.core.enums import Stage
from brainstorm_agent.core.models import AssistantAnalysis, RiskItem, StageState
from brainstorm_agent.core.risk_answers import preserve_risk_answers
from brainstorm_agent.core.stage_contracts import RiskField, RiskFields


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


def test_inline_revisions_and_grouped_ids():
    for text, expected in [
        ("R1 impact high, R2 impact medium", ("high", "medium")),
        ("R1 : impact élevé et R2 : probabilité moyenne.", ("élevé", "low")),
        ("For R1 and R2, impact high", ("high", "high")),
    ]:
        analysis = AssistantAnalysis(summary="", assistant_message="", risks=[_risk("R1"), _risk("R2")])
        preserve_risk_answers(analysis, None, text)
        assert tuple(r.impact for r in analysis.risks) == expected
        if "moyenne" in text:
            assert [r.probability for r in analysis.risks] == ["low", "moyenne"]


def test_negated_changes_do_not_override_saved_answers():
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, risks=[_risk("R1")])
    for text in ["R1: do not change probability to high", "R1 : ne passe pas la probabilité à élevée"]:
        analysis = AssistantAnalysis(
            summary="",
            assistant_message="",
            risks=[_risk("R1").model_copy(update={"probability": "high"})],
        )
        preserve_risk_answers(analysis, previous, text)
        assert analysis.risks == previous.risks


def test_markdown_list_uses_separate_ids():
    analysis = AssistantAnalysis(summary="", assistant_message="", risks=[_risk("R1"), _risk("R2")])
    preserve_risk_answers(
        analysis,
        None,
        "- R1: Mitigation: Encrypt backups.\n- Pour R2, réduire la probabilité à faible.",
    )
    assert [r.probability for r in analysis.risks] == ["low", "faible"]


def test_complementary_saved_values_survive_but_repeated_ids_are_ambiguous():
    first = _risk("R1")
    second = _risk("R2")
    saved = RiskField.model_validate({**first.model_dump(), "impact": "high", "action": "TBD"})
    previous = StageState(
        stage=Stage.STAGE_5_RISK_STORMING,
        risks=[first, second, second],
        extracted_fields=RiskFields(risks_by_category=[saved]),
    )
    changed = second.model_copy(update={"action": "Retry."})
    analysis = AssistantAnalysis(
        summary="",
        assistant_message="",
        risks=[first.model_copy(update={"action": "Invented"}), changed],
    )
    preserve_risk_answers(analysis, previous, "Continue.")
    assert analysis.risks == [first.model_copy(update={"impact": "high"}), changed]


def test_negation_before_id_and_negative_action_are_distinct():
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, risks=[_risk("R1")])
    analysis = AssistantAnalysis(summary="", assistant_message="", risks=[_risk("R1")])
    preserve_risk_answers(
        analysis,
        previous,
        "Do not change R1 probability to high. R1: Action: Never cache a PDF.",
    )
    assert analysis.risks == [_risk("R1").model_copy(update={"action": "Never cache a PDF."})]


def test_from_to_revision_is_unambiguous_with_both_values_in_the_text():
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, risks=[_risk("R1")])
    for text, value in [
        ("R1: Raise probability from low to high.", "high"),
        ("Pour R1, la probabilité passe à faible.", "faible"),
    ]:
        analysis = AssistantAnalysis(summary="", assistant_message="", risks=[_risk("R1")])
        preserve_risk_answers(analysis, previous, text)
        assert analysis.risks[0].probability == value


def test_headers_do_not_split_references_or_drop_negated_commands():
    for text, expected in [
        ("R1: impact high. Do not change R2 probability to high.", {"impact": "high"}),
        (
            "R1: Mitigation: Apply the mitigation of R2. Action: Audit both.",
            {"mitigation": "Apply the mitigation of R2.", "action": "Audit both."},
        ),
        ("R1: Action: Prioritize high impact cases.", {"action": "Prioritize high impact cases."}),
        (
            "R1: Action: Verify the checks. Do not retain client data.",
            {"action": "Verify the checks. Do not retain client data."},
        ),
    ]:
        first, second = _risk("R1"), _risk("R2")
        previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, risks=[first, second])
        analysis = AssistantAnalysis(
            summary="",
            assistant_message="",
            risks=[
                first.model_copy(update={"impact": "high"}),
                second.model_copy(update={"probability": "high"}),
            ],
        )
        preserve_risk_answers(analysis, previous, text)
        assert analysis.risks == [first.model_copy(update=expected), second], text


def test_french_enumeration_and_separate_clauses():
    analysis = AssistantAnalysis(
        summary="",
        assistant_message="",
        risks=[_risk("R1"), _risk("R2"), _risk("R3")],
    )
    preserve_risk_answers(analysis, None, "R1, R2 et R3 : impact élevé.")
    assert [r.impact for r in analysis.risks] == ["élevé"] * 3
    preserve_risk_answers(analysis, None, "Pour R1, impact faible, pour R2, probabilité moyenne.")
    assert [(r.impact, r.probability) for r in analysis.risks] == [
        ("faible", "low"),
        ("élevé", "moyenne"),
        ("élevé", "low"),
    ]


def test_joint_ids_and_separate_negative_clause():
    for text in [
        "R1 & R2: impact high",
        "R1/R2: impact high",
        "R1, R2: impact high, but don't change probability",
        "R1 et R2 : impact high, mais ne change pas la probabilité",
    ]:
        risks = [_risk("R1"), _risk("R2")]
        analysis = AssistantAnalysis(summary="", assistant_message="", risks=risks)
        preserve_risk_answers(analysis, StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, risks=risks), text)
        assert [r.impact for r in analysis.risks] == ["high", "high"], text


def test_preamble_and_references_cannot_override_the_next_risk():
    for text in [
        "Impact high for R2. R1: probability medium.",
        "R2: use the mitigation of R1, impact high. R1: probability medium.",
    ]:
        risks = [_risk("R1"), _risk("R2")]
        analysis = AssistantAnalysis(
            summary="",
            assistant_message="",
            risks=[risks[0], risks[1].model_copy(update={"impact": "high"})],
        )
        preserve_risk_answers(analysis, StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, risks=risks), text)
        assert [(r.impact, r.probability) for r in analysis.risks] == [("low", "medium"), ("high", "low")]


def test_change_from_old_to_new_selects_the_destination_for_both_registers():
    old = _risk("R1").model_copy(update={"mitigation": "weekly backups"})
    saved = RiskFields(risks_by_category=[RiskField.model_validate(old.model_dump())])
    previous = StageState(stage=Stage.STAGE_5_RISK_STORMING, risks=[old], extracted_fields=saved)
    new = old.model_copy(update={"mitigation": "daily backups"})
    analysis = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        risks=[new],
        extracted_fields=saved,
    )
    preserve_risk_answers(
        analysis,
        previous,
        "R1: Change the mitigation from weekly backups to daily backups.",
    )
    assert analysis.risks == [new]
    assert isinstance(analysis.extracted_fields, RiskFields)
    assert [r.mitigation for r in analysis.extracted_fields.risks_by_category or []] == ["daily backups"]


def test_equivalent_candidate_spellings_are_one_edit():
    old = _risk("R1")
    previous = StageState(stage=Stage.STAGE_5_RISK_STORMING, risks=[old])
    for text, value in [
        ("Pour R1, la parade devient Ne jamais stocker de PDF.", "Ne jamais stocker de PDF"),
        ("R1 mitigation becomes Encrypt disks.", "Encrypt disks"),
    ]:
        new = old.model_copy(update={"mitigation": value})
        register = RiskField.model_validate({**new.model_dump(), "mitigation": value + "."})
        analysis = AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            risks=[new],
            extracted_fields=RiskFields(risks_by_category=[register]),
        )
        preserve_risk_answers(analysis, previous, text)
        assert analysis.risks[0].mitigation.rstrip(".") == value
