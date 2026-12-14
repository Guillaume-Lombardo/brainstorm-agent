from __future__ import annotations

from brainstorm_agent.core.enums import Stage
from brainstorm_agent.core.models import OpenQuestionItem
from brainstorm_agent.core.quality_rules import STAGE_RULES
from brainstorm_agent.core.validation import validate_stage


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
