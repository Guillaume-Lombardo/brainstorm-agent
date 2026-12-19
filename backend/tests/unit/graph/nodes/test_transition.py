"""Behavior of the transition nodes."""

from __future__ import annotations

from itertools import starmap

import pytest
from sqlalchemy import String

from brainstorm_agent.core.answers import chosen_answer
from brainstorm_agent.core.elicitation import selected_questions
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.gate_questions import gate_check, gate_id
from brainstorm_agent.core.gate_wording import PROPOSAL_QUESTION
from brainstorm_agent.core.models import (
    AssistantAnalysis,
    AssistantTurnOutput,
    BrainstormSessionState,
    CoverageStatus,
    ReadinessItem,
    StageValidationResult,
)
from brainstorm_agent.core.partial_coverage import PartialField
from brainstorm_agent.core.questions import SUGGEST_OPTION, OpenQuestionItem, QuestionHelp
from brainstorm_agent.core.stage_contracts import EventFields, PitchFields
from brainstorm_agent.graph.nodes import (
    apply_stage_rules,
    decide_transition,
    turn_language,
)
from brainstorm_agent.graph.state import TurnGraphState  # ruff: ignore[typing-only-first-party-import]
from brainstorm_agent.persistence.models import OpenQuestionRecord
from brainstorm_agent.services.turn_input import proposal_turn_input
from tests.unit.graph.nodes.support import PROPOSED, _proposed_state, _user_patch
from tests.unit.graph.support import (
    TODAY,
    click_on,
    confirm_all,
    copied_question_state,
)


def test_gate_questions_fit_the_persisted_open_question_id():
    analysis = AssistantAnalysis(stage=Stage.STAGE_1_PROBLEM_FRAMING, summary="", assistant_message="")
    result = apply_stage_rules({
        "session_id": "s",
        "current_stage": Stage.STAGE_1_PROBLEM_FRAMING.value,
        "user_message": "",
        "session_state": {},
        "analysis": analysis.model_dump(mode="json"),
    })
    gate_ids = [item.id for item in AssistantAnalysis.model_validate(result["analysis"]).open_questions]
    id_type = OpenQuestionRecord.__table__.c.id.type
    assert isinstance(id_type, String)
    max_length = id_type.length
    assert max_length is not None
    assert gate_ids
    assert all(item.startswith("gate:") and len(item) <= max_length for item in gate_ids)
    assert len(set(gate_ids)) == len(gate_ids)


def test_pitch_discards_questions_about_its_analysis_but_keeps_business_questions() -> None:
    pitch = Stage.STAGE_0_PITCH
    audience = OpenQuestionItem(question="Who uses the planner?", field="pitch_summary", blocking=True)
    analysis = AssistantAnalysis(
        stage=pitch,
        summary="A weekly planner",
        assistant_message="Who uses it?",
        extracted_fields=PitchFields(pitch_summary="A tool to plan weekly meals."),
        open_questions=[
            OpenQuestionItem(
                id=gate_id("field:clear_points"),
                question="Which parts are clear?",
                field="clear_points",
                blocking=True,
            ),
            OpenQuestionItem(question="What's missing?", field="missing_information", blocking=True),
            audience,
        ],
    )
    result = apply_stage_rules({
        "session_id": "s",
        "current_stage": pitch.value,
        "user_message": "We want to build a weekly meal planner.",
        "session_state": {},
        "analysis": analysis.model_dump(mode="json"),
    })

    updated = AssistantAnalysis.model_validate(result["analysis"])
    assert updated.open_questions == [audience]
    assert not updated.stage_is_clear_enough


def _gate_run(user_message: str, questions: list[OpenQuestionItem] | None = None) -> AssistantAnalysis:
    analysis = AssistantAnalysis(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        summary="",
        assistant_message="",
        open_questions=questions or [],
    )
    result = apply_stage_rules({
        "session_id": "s",
        "current_stage": Stage.STAGE_1_PROBLEM_FRAMING.value,
        "user_message": user_message,
        "session_state": {},
        "analysis": analysis.model_dump(mode="json"),
    })
    return AssistantAnalysis.model_validate(result["analysis"])


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Nous voulons réduire le temps de qualification des prospects.", "Quel problème"),
        ("We want to cut the time spent qualifying leads.", "What problem"),
    ],
)
def test_failed_gate_asks_readable_questions_in_the_session_language(message: str, expected: str):
    gate = [q for q in _gate_run(message).open_questions if q.id.startswith("gate:")]
    assert gate
    assert any(q.question.startswith(expected) for q in gate)
    assert not any("Please clarify" in q.question or "Required field" in q.question for q in gate)
    assert all(2 <= len(q.options) <= 4 and q.help_options and q.recommended_option is None for q in gate)
    assert all(q.why_it_matters and q.field for q in gate)


def test_gate_and_model_questions_share_the_three_question_budget():
    model = [
        OpenQuestionItem(question="Qui utilise le service ?", field="users_actors"),
        OpenQuestionItem(question="Quelles contraintes ?", field="constraints"),
    ]
    analysis = _gate_run("Nous voulons un outil de cadrage pour les équipes.", model)
    shown = selected_questions(analysis.open_questions)
    assert len(shown) == 3
    assert [q.field for q in shown][:2] == ["users_actors", "constraints"]
    fields = [q.field for q in analysis.open_questions]
    assert len(fields) == len(set(fields))


@pytest.mark.parametrize("stage", Stage.ordered())
@pytest.mark.parametrize("ready", [False, True])
def test_transition_table_respects_order_and_terminal_stage(stage, ready):
    analysis = AssistantAnalysis(stage=stage, summary="", assistant_message="", stage_is_clear_enough=ready)
    result = decide_transition({
        "session_id": "s",
        "current_stage": stage.value,
        "user_message": "",
        "session_state": {},
        "analysis": analysis.model_dump(mode="json"),
        "markdown": "",
        "validation": {"coverage": {}, "readiness": []},
    })["assistant_output"]
    result = AssistantTurnOutput.model_validate(result)
    assert result.next_stage == (stage.next_stage() if ready else None)
    assert result.current_stage == ((stage.next_stage() or stage) if ready else stage)


def test_a_turn_that_only_asks_for_help_never_moves_the_session_on():
    question = OpenQuestionItem(id="q-1", question="Optional detail?")
    analysis = AssistantAnalysis(
        stage=Stage.STAGE_0_PITCH,
        summary="",
        assistant_message="",
        stage_is_clear_enough=True,
    )
    result = decide_transition({
        "session_id": "s",
        "current_stage": Stage.STAGE_0_PITCH.value,
        "user_message": "",
        "typed_text": "",
        "answers": [click_on(question, SUGGEST_OPTION[Language.EN]).model_dump(mode="json")],
        # Reopened: the stage waits for an analysed turn to be found ready again.
        "session_state": {"stage_states": {"stage_0_pitch": {"stage_is_clear_enough": False}}},
        "analysis": analysis.model_dump(mode="json"),
        "markdown": "",
        "validation": {"coverage": {}, "readiness": []},
    })["assistant_output"]
    output = AssistantTurnOutput.model_validate(result)
    assert (output.next_stage, output.current_stage) == (None, Stage.STAGE_0_PITCH)


def _help_only_rules(stored: dict[str, object]) -> dict[str, object]:
    question = OpenQuestionItem(id="q-1", question="Optional detail?")
    analysis = AssistantAnalysis(stage=Stage.STAGE_1_PROBLEM_FRAMING, summary="", assistant_message="")
    return apply_stage_rules({
        "session_id": "s",
        "current_stage": Stage.STAGE_1_PROBLEM_FRAMING.value,
        "user_message": "",
        "typed_text": "",
        "answers": [click_on(question, SUGGEST_OPTION[Language.EN]).model_dump(mode="json")],
        "session_state": {"stage_states": {"stage_1_problem_framing": stored}},
        "analysis": analysis.model_dump(mode="json"),
    })


def test_a_turn_that_only_asks_for_help_keeps_the_stage_verdict_in_its_document():
    update = _help_only_rules({
        "stage_is_clear_enough": True,
        "transition_decision_reason": "Ready.",
        "readiness": [{"id": "users", "passed": True, "message": "Users are named."}],
    })
    # The document is rendered from this verdict: it must be the one the stage keeps.
    validation = StageValidationResult.model_validate(update["validation"])
    assert (validation.stage_is_clear_enough, validation.transition_decision_reason) == (True, "Ready.")
    assert AssistantAnalysis.model_validate(update["analysis"]).stage_is_clear_enough


def test_a_stage_stored_before_its_checks_were_kept_shows_no_clear_verdict_beside_a_failing_check():
    update = _help_only_rules({"stage_is_clear_enough": True, "transition_decision_reason": "Ready."})
    validation = StageValidationResult.model_validate(update["validation"])
    assert not all(item.passed for item in validation.readiness)
    assert not validation.stage_is_clear_enough
    assert validation.transition_decision_reason != "Ready."
    assert not AssistantAnalysis.model_validate(update["analysis"]).stage_is_clear_enough


def _proposal_check(**fields: object) -> str | None:
    state = _proposed_state(**fields)
    result = apply_stage_rules({
        "session_id": "s",
        "current_stage": state.stage.value,
        "user_message": TODAY,
        "session_state": {},
        "analysis": _user_patch(
            extracted_fields=state.extracted_fields,
            partial_fields=list(starmap(PartialField.on, state.partial_fields.items())),
        ).model_dump(mode="json"),
    })
    questions = AssistantAnalysis.model_validate(result["analysis"]).open_questions
    return next(gate_check(q.id) for q in questions if q.question == PROPOSAL_QUESTION.question[Language.FR])


def test_the_proposal_question_is_named_by_what_it_proposes():
    # A confirmation chosen before another proposal came must not find the new question again.
    one = _proposal_check(problem_statement="Slow", users_actors=["Sales"])
    assert one == _proposal_check(problem_statement="Slow", users_actors=["Sales"])
    assert one != _proposal_check(problem_statement="Slow", users_actors=["Sales"], constraints=["EU only"])
    # Nor before a proposed value changed.
    assert one != _proposal_check(problem_statement="Quotes take three days", users_actors=["Sales"])


def test_an_optional_proposal_never_leaves_its_stage_unconfirmed():
    def rules(*proposed: str) -> AssistantAnalysis:
        result = apply_stage_rules({
            "session_id": "s",
            "current_stage": Stage.STAGE_3_EVENT_STORMING.value,
            "user_message": TODAY,
            "session_state": {},
            "analysis": AssistantAnalysis(
                stage=Stage.STAGE_3_EVENT_STORMING,
                summary="",
                assistant_message="",
                extracted_fields=EventFields(
                    event_storming_relevant=True,
                    domain_events=["Order placed"],
                    aggregates=["Order"],
                    commands=["Place order"],
                ),
                partial_fields=[PartialField.on(name, PROPOSED) for name in proposed],
            ).model_dump(mode="json"),
        })
        return AssistantAnalysis.model_validate(result["analysis"])

    waiting = rules("commands")
    assert not waiting.stage_is_clear_enough
    assert [q.question for q in waiting.open_questions] == [PROPOSAL_QUESTION.question[Language.FR]]
    assert rules().stage_is_clear_enough


def test_proposals_are_confirmed_with_one_question():
    state = _proposed_state(problem_statement="Slow", users_actors=["Sales"])
    result = apply_stage_rules({
        "session_id": "s",
        "current_stage": state.stage.value,
        "user_message": TODAY,
        "session_state": {},
        "analysis": _user_patch(
            extracted_fields=state.extracted_fields,
            partial_fields=list(starmap(PartialField.on, state.partial_fields.items())),
            open_questions=[OpenQuestionItem(question=f"Question {n}?") for n in range(3)],
        ).model_dump(mode="json"),
    })
    gate = [
        q
        for q in AssistantAnalysis.model_validate(result["analysis"]).open_questions
        if q.id.startswith("gate:")
    ]
    # The question budget keeps it even when the provider asks three questions of the first topic.
    assert (
        selected_questions(
            AssistantAnalysis.model_validate(result["analysis"]).open_questions,
        )[0].question
        == PROPOSAL_QUESTION.question[Language.FR]
    )
    assert gate[0].question == PROPOSAL_QUESTION.question[Language.FR]
    assert gate[0].options == list(PROPOSAL_QUESTION.options[Language.FR])
    assert not {"problem_statement", "users_actors"} & {q.field for q in gate}


def test_a_click_alone_keeps_the_session_language():
    session = BrainstormSessionState(
        session_id="s",
        current_stage=Stage.STAGE_0_PITCH,
        transcript=[{"role": "user", "content": "Je veux cadrer un outil pour les équipes de vente."}],
    )
    state: TurnGraphState = {
        "session_id": "s",
        "current_stage": Stage.STAGE_0_PITCH.value,
        "session_state": session.model_dump(mode="json"),
        "user_message": "Suggest a few answers I can choose from",
        "user_text": "Suggest a few answers I can choose from",
        "typed_text": "",
    }
    assert turn_language(state) is Language.FR


@pytest.mark.parametrize(
    ("stage_states", "consistent"),
    [
        ({Stage.STAGE_1_PROBLEM_FRAMING.value: {"users_actors": ["Ops"]}}, True),
        ({Stage.STAGE_1_PROBLEM_FRAMING.value: {"users_actors": ["Ops"], "stale": True}}, False),
    ],
)
def test_stage_rules_read_only_earlier_stages_that_still_hold(stage_states: dict, *, consistent: bool):
    """A stale stage no longer says who the actors are (regression: nodes.py previous_fields)."""
    stage = Stage.STAGE_4_IMPACT_MAPPING
    analysis = AssistantAnalysis.model_validate({
        "stage": stage,
        "summary": "",
        "assistant_message": "",
        "extracted_fields": {"influential_actors": ["Ops"]},
    })
    result = apply_stage_rules({
        "session_id": "s",
        "current_stage": stage.value,
        "user_message": "",
        "session_state": {
            "stage_states": {
                key: {
                    "extracted_fields": {"users_actors": value["users_actors"]},
                    "stale": value.get("stale", False),
                }
                for key, value in stage_states.items()
            },
        },
        "analysis": analysis.model_dump(mode="json"),
    })
    reasons = StageValidationResult.model_validate(result["validation"]).blocking_reasons
    assert ("Impact actors must exist in stage 1 users/actors." not in reasons) is consistent


def test_the_proposal_question_copied_alone_never_moves_a_reopened_stage_on():
    _, previous = confirm_all()
    output = AssistantTurnOutput.model_validate(
        decide_transition(copied_question_state(previous))["assistant_output"],
    )
    assert (output.next_stage, output.current_stage) == (None, previous.stage)


def test_the_proposal_question_copied_alone_keeps_the_stage_verdict():
    _, previous = confirm_all()
    update = apply_stage_rules(copied_question_state(previous))
    validation = StageValidationResult.model_validate(update["validation"])
    assert (validation.stage_is_clear_enough, validation.transition_decision_reason) == (False, "Reopened.")


@pytest.mark.parametrize(
    "said",
    [PROPOSAL_QUESTION.question[Language.EN], PROPOSAL_QUESTION.options[Language.EN][0]],
    ids=["question", "confirmation"],
)
def test_a_turn_that_says_nothing_on_a_stage_never_analysed_never_moves_on(said: str):
    output = decide_transition({
        "session_id": "s",
        "current_stage": Stage.STAGE_0_PITCH.value,
        "user_message": said,
        "typed_text": said,
        **proposal_turn_input(said, None, []),
        "session_state": {},
        "analysis": AssistantAnalysis(
            stage=Stage.STAGE_0_PITCH,
            summary="",
            assistant_message="",
            stage_is_clear_enough=True,
        ).model_dump(mode="json"),
        "markdown": "",
        "validation": {"coverage": {}, "readiness": []},
    })["assistant_output"]
    result = AssistantTurnOutput.model_validate(output)
    assert (result.next_stage, result.current_stage) == (None, Stage.STAGE_0_PITCH)


def test_a_turn_that_says_nothing_keeps_the_checks_the_document_shows():
    _, previous = confirm_all()
    previous.readiness = [ReadinessItem(id="users", passed=True, message="Users are named.")]
    previous.coverage = {"users_actors": CoverageStatus.CLEAR}
    update = apply_stage_rules(copied_question_state(previous))
    validation = StageValidationResult.model_validate(update["validation"])
    assert validation.readiness == previous.readiness
    assert validation.coverage == previous.coverage


def test_a_turn_that_says_nothing_keeps_the_questions_its_checks_asked():
    _, previous = confirm_all()
    previous.readiness = [ReadinessItem(id="users", passed=True, message="Users are named.")]
    asked = OpenQuestionItem(id=gate_id("consistency", "Ops"), question="Does Ops still apply?")
    previous.open_questions = [*previous.open_questions, asked]
    update = apply_stage_rules(copied_question_state(previous))
    analysis = AssistantAnalysis.model_validate(update["analysis"])
    assert analysis.open_questions == previous.open_questions


def test_a_turn_that_says_nothing_on_a_stage_stored_without_checks_checks_it_again():
    _, previous = confirm_all()
    update = apply_stage_rules(copied_question_state(previous))
    assert StageValidationResult.model_validate(update["validation"]).readiness != []


def test_pitch_counts_only_user_words_from_this_stage_across_turns() -> None:
    pitch = Stage.STAGE_0_PITCH
    transcript = [
        {"stage": pitch.value, "role": "user", "content": "Can you give me an example?"},
        {"stage": pitch.value, "role": "assistant", "content": "Who will use the app?"},
        {"stage": pitch.value, "role": "user", "typed": "", "content": "Suggest a few answers"},
        {"stage": Stage.STAGE_1_PROBLEM_FRAMING.value, "role": "user", "content": "Three more words"},
    ]
    analysis = AssistantAnalysis(
        stage=pitch,
        summary="",
        assistant_message="",
        extracted_fields=PitchFields(pitch_summary="An application that exports monthly reports"),
    )
    state: TurnGraphState = {
        "session_id": "s",
        "current_stage": pitch.value,
        "session_state": {
            "stage_states": {pitch.value: {"stage": pitch.value, "user_pitch": "An app"}},
            "transcript": transcript,
        },
        "user_message": "Extra context supplied by the server",
        "typed_text": "for accountants",
        "analysis": analysis.model_dump(mode="json"),
    }
    blocked = StageValidationResult.model_validate(apply_stage_rules(state)["validation"])
    assert blocked.coverage["pitch_summary"] is CoverageStatus.PARTIAL
    state["typed_text"] = (
        "summary: Meal planner\nmissing:\nHow often do users cook?\nHelp me clarify my idea."
    )
    assert apply_stage_rules(state)["user_pitch"] == "Meal planner"
    state["typed_text"] = "for independent accountants"
    assert StageValidationResult.model_validate(apply_stage_rules(state)["validation"]).stage_is_clear_enough


@pytest.mark.parametrize(
    ("typed", "comment", "expected", "passed"),
    [
        (
            "",
            "Export payroll reports for independent accountants",
            "Export payroll reports for independent accountants",
            True,
        ),
        ("An app", "for independent accountants", "An app for independent accountants", True),
        ("An app", "Pitch: Meal planner\nMissing:\n- users\n- number of meals", "Meal planner", False),
        ("An app", "pitch: Can you give me an example?", "An app", False),
        (
            "An app",
            "Missing:\n- Region\n\nfor independent payroll managers",
            "An app for independent payroll managers",
            True,
        ),
        ("An app\npitch: Can you give me an example?", "", "An app", False),
        (f"An app\nsummary: {SUGGEST_OPTION[Language.EN]}", "", "An app", False),
    ],
)
def test_pitch_counts_typed_text_and_comments_with_the_same_rules(
    typed: str,
    comment: str,
    expected: str,
    *,
    passed: bool,
) -> None:
    pitch = Stage.STAGE_0_PITCH
    update = apply_stage_rules({
        "session_id": "s",
        "current_stage": pitch.value,
        "session_state": {},
        "user_message": "Server context",
        "typed_text": typed,
        "comment_text": comment,
        "analysis": AssistantAnalysis(
            stage=pitch,
            summary="",
            assistant_message="",
            extracted_fields=PitchFields(pitch_summary="An application that exports monthly reports"),
        ).model_dump(mode="json"),
    })
    assert update["user_pitch"] == expected
    validation = StageValidationResult.model_validate(update["validation"])
    assert next(item.passed for item in validation.readiness if item.id == "specific_pitch") is passed


def test_selected_suggestion_uses_the_pitch_field_kept_on_its_help() -> None:
    pitch = Stage.STAGE_0_PITCH
    question = OpenQuestionItem(question="Who uses it?")
    option = "for independent accountants"
    help_item = QuestionHelp(
        question_id=question.id,
        question=question.question,
        asked=question.question,
        field="pitch_summary",
        options=[option],
        suggested=[option],
    )
    analysis = AssistantAnalysis(
        stage=pitch,
        summary="",
        assistant_message="",
        extracted_fields=PitchFields(pitch_summary="An app for independent accountants"),
    )
    update = apply_stage_rules({
        "session_id": "s",
        "current_stage": pitch.value,
        "session_state": {
            "stage_states": {
                pitch.value: {
                    "stage": pitch.value,
                    "user_pitch": "An app",
                    "question_help": [help_item.model_dump(mode="json")],
                },
            },
        },
        "user_message": "",
        "answers": [chosen_answer(question, option).model_dump(mode="json")],
        "analysis": analysis.model_dump(mode="json"),
    })
    assert StageValidationResult.model_validate(update["validation"]).stage_is_clear_enough
