from __future__ import annotations

import pytest

from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.models import CoverageStatus, ReadinessItem
from brainstorm_agent.core.quality_rules import STAGE_RULES
from brainstorm_agent.core.questions import OpenQuestionItem
from brainstorm_agent.core.validation import validate_stage
from brainstorm_agent.core.vocabulary import check_text


def test_problem_framing_requires_all_contract_fields() -> None:
    result = validate_stage(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields={"problem_statement": "Lead qualification is too manual."},
        open_questions=[],
    )

    assert result.stage_is_clear_enough is False
    assert "users_actors" in result.missing_fields
    assert "constraints" in result.missing_fields


def test_pitch_analysis_fields_never_block_the_gate() -> None:
    result = validate_stage(
        stage=Stage.STAGE_0_PITCH,
        extracted_fields={"pitch_summary": "A weekly meal planner for families."},
        open_questions=[],
    )

    assert result.stage_is_clear_enough
    assert {item.id for item in result.readiness if item.id.startswith("field:")} == {"field:pitch_summary"}


def test_stage_with_blocking_open_questions_stays_blocked() -> None:
    result = validate_stage(
        stage=Stage.STAGE_0_PITCH,
        extracted_fields={
            "pitch_summary": "A product idea.",
            "clear_points": ["The product exists."],
            "ambiguities": ["Target users unclear."],
            "missing_information": ["Business objective unclear."],
        },
        open_questions=[OpenQuestionItem(question="Who is the target user?", blocking=True)],
    )

    assert result.stage_is_clear_enough is False
    assert "Blocking questions remain open." in result.blocking_reasons


def test_a_passed_check_says_what_holds() -> None:
    result = validate_stage(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields={"problem_statement": "Lead qualification is too manual."},
        open_questions=[],
    )
    messages = {item.id: (item.passed, item.message) for item in result.readiness}

    # Beside a tick, the failure wording would read as a problem the stage still has.
    assert messages["blocking_questions"] == (True, "No blocking question remains open.")
    assert messages["contradictions"] == (True, "No unresolved contradictions.")
    failed = validate_stage(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields={},
        open_questions=[],
        contradictions=["A vs B"],
    )
    assert "Unresolved contradictions: A vs B" in failed.blocking_reasons


def test_a_passed_business_check_says_what_holds_or_why_it_did_not_apply() -> None:
    relevant = validate_stage(
        stage=Stage.STAGE_3_EVENT_STORMING,
        extracted_fields={"event_storming_relevant": True, "domain_events": ["Quote sent"]},
        open_questions=[],
    )
    messages = {item.id: (item.passed, item.message) for item in relevant.readiness}

    # Ticked, "Justify why event storming is not relevant" would ask for what nobody has to give.
    assert messages["irrelevance_justified"] == (
        True,
        "Event storming is not declared irrelevant, so no justification is needed.",
    )
    assert messages["relevant_events"] == (True, "Relevant event storming lists domain events.")
    refused = validate_stage(
        stage=Stage.STAGE_3_EVENT_STORMING,
        extracted_fields={"event_storming_relevant": True},
        open_questions=[],
    )
    assert {item.id: item.message for item in refused.readiness}["relevant_events"] == (
        "Relevant event storming requires domain events."
    )


def test_a_passed_walking_skeleton_check_claims_no_contract_it_did_not_check() -> None:
    rule = next(item for item in STAGE_RULES[Stage.STAGE_7_DELIVERY_SLICING] if item.id == "walking_skeleton")

    # One slice-0 with no contract passes: what holds is the slice, not its contracts.
    assert "contract" not in rule.holds


@pytest.mark.parametrize("stage", list(Stage))
def test_no_check_passes_on_an_empty_stage(stage: Stage) -> None:
    result = validate_stage(stage=stage, extracted_fields={}, open_questions=[])
    passed = {item.id for item in result.readiness if item.passed}
    assert not passed


def test_relevant_event_storming_needs_aggregates_for_delivery() -> None:
    fields = {"event_storming_relevant": True, "domain_events": ["Order placed"]}
    stage = Stage.STAGE_3_EVENT_STORMING
    result = validate_stage(stage=stage, extracted_fields=fields, open_questions=[])
    assert not result.stage_is_clear_enough
    assert result.missing_fields == ["aggregates"]
    assert validate_stage(
        stage=stage,
        extracted_fields={**fields, "aggregates": ["Order"]},
        open_questions=[],
    ).stage_is_clear_enough


def test_a_short_pitch_is_partial_in_coverage_and_in_the_field_check() -> None:
    result = validate_stage(
        stage=Stage.STAGE_0_PITCH,
        extracted_fields={"pitch_summary": "Planificateur de repas"},
        open_questions=[],
    )
    assert result.coverage["pitch_summary"] is CoverageStatus.PARTIAL
    assert not result.missing_fields
    assert {item.id for item in result.readiness if not item.passed} == {
        "field:pitch_summary",
        "specific_pitch",
    }


def test_an_empty_pitch_does_not_pass_even_when_the_user_sent_a_long_message() -> None:
    result = validate_stage(
        stage=Stage.STAGE_0_PITCH,
        extracted_fields={},
        pitch_text="Can you tell me what to write?",
        open_questions=[],
    )
    assert not any(check.passed for check in result.readiness)


def test_localization_uses_codes_and_keeps_details_independent_of_english_copy() -> None:
    result = validate_stage(
        stage=Stage.STAGE_3_EVENT_STORMING,
        extracted_fields={"event_storming_relevant": True},
        contradictions=["A: B", "C"],
        open_questions=[],
    )
    checks = {item.id: item for item in result.readiness}
    assert all(item.code for item in checks.values())
    for item in checks.values():
        item.message = "Reworded"
    assert check_text(checks["contradictions"], Language.FR) == "Contradictions non résolues\u00a0: A: B; C"
    assert check_text(checks["irrelevance_justified"], Language.FR).startswith(
        "L'event storming n'est pas déclaré",
    )
    assert check_text(checks["relevant_events"], Language.FR).endswith("demande des événements métier.")
    assert check_text(checks["field:domain_events"], Language.FR).endswith("(manquant)")


@pytest.mark.parametrize(
    ("identifier", "passed", "message", "expected"),
    [
        (
            "field:constraints",
            False,
            "Required field constraints: partial (A: B)",
            "Contraintes (partiel) (A: B)",
        ),
        (
            "blocking_questions",
            True,
            "Blocking questions remain open.",
            "Aucune question bloquante ne reste ouverte.",
        ),
        (
            "contradictions",
            False,
            "Unresolved contradictions: A: B",
            "Contradictions non résolues\u00a0: A: B",
        ),
        ("relevant_events", True, "Relevant event storming requires domain events.", "Contrôle validé."),
        ("concrete_risks", True, "Old rule without ratings", "Contrôle validé."),
        (
            "backlog_references",
            False,
            "Fix duplicate backlog IDs in stage 6: B1",
            "Corrigez les identifiants en double du backlog à l'étape 6\u00a0: B1",
        ),
        ("legacy", False, "Legacy text", "Legacy text"),
    ],
)
def test_legacy_checks_preserve_details_and_do_not_claim_new_guarantees(
    identifier: str,
    *,
    passed: bool,
    message: str,
    expected: str,
) -> None:
    item = ReadinessItem.model_validate({"id": identifier, "passed": passed, "message": message})
    assert check_text(item, Language.FR) == expected
    assert item.message == message


def test_unknown_check_codes_use_the_fallback_verbatim() -> None:
    item = ReadinessItem(
        id="specific_pitch",
        code="new.failed",
        passed=False,
        message="New: needs clarification",
    )
    assert check_text(item, Language.FR) == item.message
