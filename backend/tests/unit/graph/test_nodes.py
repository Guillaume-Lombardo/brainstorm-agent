from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator  # noqa: TC003
from typing import Any

import pytest
from pytest_mock import MockerFixture  # noqa: TC002
from sqlalchemy import String

from brainstorm_agent.core.answers import NO_HELP_REPLY, AnswerKind, ChosenAnswer
from brainstorm_agent.core.elicitation import selected_questions
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.gate_questions import (
    PROPOSAL_QUESTION,
    PROPOSED_REASON,
    SIMPLER_OPTION,
    SUGGEST_OPTION,
    gate_check,
    gate_id,
    is_proposed,
    proposal_detail,
)
from brainstorm_agent.core.models import (
    AssistantAnalysis,
    AssistantTurnOutput,
    AssumptionItem,
    BrainstormSessionState,
    Clarification,
    DecisionItem,
    FactItem,
    OpenQuestionItem,
    PartialField,
    QuestionHelp,
    StageState,
    StageValidationResult,
)
from brainstorm_agent.core.stage_contracts import (
    BacklogFields,
    BacklogItem,
    DeliveryFields,
    EventFields,
    PitchFields,
    ProblemFields,
    RiskField,
    RiskFields,
    StoryMapFields,
)
from brainstorm_agent.graph.nodes import (
    apply_stage_rules,
    decide_transition,
    make_challenge_node,
    make_extract_node,
    make_help_node,
    make_render_node,
    merge_analysis,
    turn_language,
)
from brainstorm_agent.graph.state import TurnGraphState  # noqa: TC001
from brainstorm_agent.persistence.models import OpenQuestionRecord
from brainstorm_agent.services.llm_client import FakeBrainstormLLM, OpenAICompatibleBrainstormLLM
from brainstorm_agent.services.markdown import format_field_value
from brainstorm_agent.services.prompt_loader import PromptLoader


def test_patch_preserves_fields_ids_and_resolves_questions():
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields=ProblemFields(problem_statement="Slow discovery"),
        facts=[FactItem(id="fact-1", statement="Confirmed")],
        open_questions=[OpenQuestionItem(id="question-1", question="Who?")],
    )
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="More detail",
        assistant_message="Continue",
        extracted_fields=ProblemFields(users_actors=["Teams"]),
        facts=[FactItem(id="fact-2", statement="New fact")],
        resolved_question_ids=["question-1"],
    )
    result = merge_analysis(previous=previous, patch=patch)
    assert result.extracted_fields.get("problem_statement") == "Slow discovery"
    assert result.extracted_fields.get("users_actors") == ["Teams"]
    assert [item.id for item in result.facts] == ["fact-1", "fact-2"]
    assert result.open_questions == []


def _framing(**facts: str) -> StageState:
    return StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields=ProblemFields(problem_statement="Slow discovery", five_w_one_h="Who and why"),
        facts=[
            FactItem(id="said", statement="Budget is 15k"),
            *[
                FactItem(id=f"fact-{name}", statement=f"{name}: {value}", field=name)
                for name, value in facts.items()
            ],
        ],
    )


def test_a_fact_holds_the_current_value_of_its_field():
    """A new value of a field replaces the fact that stated the old one (regression: two pitch facts)."""
    previous = _framing(problem_statement="Slow discovery", five_w_one_h="Who and why")
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        extracted_fields=ProblemFields(problem_statement="Lost leads", five_w_one_h="Who and why"),
        facts=[FactItem(id="new", statement="problem_statement: Lost leads", field="problem_statement")],
    )
    result = merge_analysis(previous=previous, patch=patch)
    assert [item.id for item in result.facts] == ["said", "fact-five_w_one_h", "new"]


def test_a_turn_that_lists_the_old_fact_again_does_not_bring_it_back():
    """A changed field keeps only its new fact, even when the turn lists the old one too."""
    previous = _framing(problem_statement="Slow discovery")
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        extracted_fields=ProblemFields(problem_statement="Lost leads", five_w_one_h="Who and why"),
        facts=[
            FactItem(id="old", statement="problem_statement: Slow discovery", field="problem_statement"),
            FactItem(id="new", statement="problem_statement: Lost leads", field="problem_statement"),
        ],
    )
    result = merge_analysis(previous=previous, patch=patch)
    assert [item.id for item in result.facts] == ["said", "new"]


def _turn(previous: StageState, fields: ProblemFields, *facts: FactItem) -> AssistantAnalysis:
    return AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        extracted_fields=fields,
        facts=list(facts),
    )


def test_two_fields_that_swap_values_keep_their_new_facts():
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields=ProblemFields(users_actors=["Ops"], constraints=["Sales"]),
        facts=[
            FactItem(id="u", statement="Ops only", field="users_actors"),
            FactItem(id="c", statement="Sales only", field="constraints"),
        ],
    )
    patch = _turn(
        previous,
        ProblemFields(users_actors=["Sales"], constraints=["Ops"]),
        FactItem(id="u2", statement="Sales only", field="users_actors"),
        FactItem(id="c2", statement="Ops only", field="constraints"),
    )
    assert [item.id for item in merge_analysis(previous=previous, patch=patch).facts] == ["u2", "c2"]


def test_a_value_changed_only_in_case_keeps_its_new_fact():
    previous = _framing(problem_statement="Code abc")
    previous.extracted_fields = ProblemFields(problem_statement="Code abc", five_w_one_h="Who and why")
    patch = _turn(
        previous,
        ProblemFields(problem_statement="Code ABC", five_w_one_h="Who and why"),
        FactItem(id="new", statement="problem_statement: Code ABC", field="problem_statement"),
    )
    assert [item.id for item in merge_analysis(previous=previous, patch=patch).facts] == ["said", "new"]


def test_an_old_fact_repeated_in_other_case_goes_when_its_field_gets_another_value():
    """Case tells a value only when the field changed only in case."""
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields=ProblemFields(users_actors=["Operations"]),
        facts=[FactItem(id="ops", statement="Operations use the tool.", field="users_actors")],
    )
    patch = _turn(
        previous,
        ProblemFields(users_actors=["Sales"]),
        FactItem(id="ops", statement="operations use the tool", field="users_actors"),
        FactItem(id="sales", statement="Sales uses the tool.", field="users_actors"),
    )
    assert [item.id for item in merge_analysis(previous=previous, patch=patch).facts] == ["sales"]


def test_a_value_corrected_in_case_and_full_stop_keeps_its_new_fact():
    previous = StageState(
        stage=Stage.STAGE_0_PITCH,
        extracted_fields=PitchFields(pitch_summary="Une équipe pilote le cadrage."),
        facts=[
            FactItem(
                id="p1",
                statement="pitch_summary: Une équipe pilote le cadrage.",
                field="pitch_summary",
            ),
        ],
    )
    merged = merge_analysis(
        previous=previous,
        patch=AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=PitchFields(pitch_summary="une équipe pilote le cadrage"),
            facts=[
                FactItem(
                    id="p2",
                    statement="pitch_summary: une équipe pilote le cadrage",
                    field="pitch_summary",
                ),
            ],
        ),
    )
    assert [item.id for item in merged.facts] == ["p2"]


def test_a_slice_goal_corrected_in_case_keeps_the_fact_written_from_the_raw_value():
    """A provider writes the fact from the value it read, before defaults fill the slice."""
    stage = Stage.STAGE_7_DELIVERY_SLICING
    previous = StageState(
        stage=stage,
        extracted_fields=DeliveryFields.model_validate({
            "slices": [{"id": "slice-0", "goal": "Export Pdf files"}],
        }),
        facts=[FactItem(id="old", statement="slices: id: slice-0, goal: Export Pdf files", field="slices")],
    )
    merged = merge_analysis(
        previous=previous,
        patch=AssistantAnalysis(
            stage=stage,
            summary="",
            assistant_message="",
            extracted_fields=DeliveryFields.model_validate({
                "slices": [{"id": "slice-0", "goal": "Export PDF files"}],
            }),
            facts=[
                FactItem(id="new", statement="slices: id: slice-0, goal: Export PDF files", field="slices"),
            ],
        ),
    )
    assert [item.id for item in merged.facts] == ["new"]


def test_a_text_corrected_to_the_spelling_of_another_item_keeps_its_new_fact():
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields=ProblemFields(users_actors=["Api export", "API export"]),
        facts=[FactItem(id="old", statement="users_actors: Api export; API export", field="users_actors")],
    )
    patch = _turn(
        previous,
        ProblemFields(users_actors=["API export", "API export"]),
        FactItem(id="new", statement="users_actors: API export; API export", field="users_actors"),
    )
    assert [item.id for item in merge_analysis(previous=previous, patch=patch).facts] == ["new"]


def test_a_case_correction_next_to_an_added_item_keeps_its_new_fact():
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields=ProblemFields(users_actors=["Platform Ops"]),
        facts=[FactItem(id="ops", statement="Platform Ops run the pilot.", field="users_actors")],
    )
    patch = _turn(
        previous,
        ProblemFields(users_actors=["Platform OPS", "Finance"]),
        FactItem(id="ops2", statement="Platform OPS run the pilot.", field="users_actors"),
        FactItem(id="fin", statement="Finance signs off.", field="users_actors"),
    )
    assert [item.id for item in merge_analysis(previous=previous, patch=patch).facts] == ["ops2", "fin"]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("Platform Ops administers the pilot.", "Platform OPS administers the pilot."),
        (
            "L\u2019équipe «Platform Ops» administre le pilote.",
            "L\u2019équipe «Platform OPS» administre le pilote.",
        ),
        ("L\u2019équipe d\u2019Ops administre le pilote.", "L\u2019équipe d\u2019OPS administre le pilote."),
    ],
)
def test_a_case_correction_inside_a_longer_value_keeps_the_fact_that_carries_it(old: str, new: str):
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields=ProblemFields(users_actors=["Platform Ops (pilot administrators)"]),
        facts=[FactItem(id="ops", statement=old, field="users_actors")],
    )
    patch = _turn(
        previous,
        ProblemFields(users_actors=["Platform OPS (pilot administrators)"]),
        FactItem(id="ops", statement=old, field="users_actors"),
        FactItem(id="ops2", statement=new, field="users_actors"),
    )
    assert [item.id for item in merge_analysis(previous=previous, patch=patch).facts] == ["ops2"]


def test_a_case_correction_that_also_changes_the_apostrophe_keeps_its_new_fact():
    old, new = (
        "L\u2019équipe d\u2019Ops administre le pilote.",
        "L\u2019équipe d\u2019OPS administre le pilote.",
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields=ProblemFields(users_actors=["Équipe d'Ops"]),
        facts=[FactItem(id="ops", statement=old, field="users_actors")],
    )
    patch = _turn(
        previous,
        ProblemFields(users_actors=["Équipe d\u2019OPS"]),
        FactItem(id="ops", statement=old, field="users_actors"),
        FactItem(id="ops2", statement=new, field="users_actors"),
    )
    assert [item.id for item in merge_analysis(previous=previous, patch=patch).facts] == ["ops2"]


def test_a_spacing_correction_keeps_the_fact_that_carries_it():
    old, new = "Réseau   OPS assure l\u2019astreinte.", "Réseau OPS assure l\u2019astreinte."
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields=ProblemFields(users_actors=["Réseau   OPS (astreinte de nuit)"]),
        facts=[FactItem(id="ops", statement=old, field="users_actors")],
    )
    patch = _turn(
        previous,
        ProblemFields(users_actors=["Réseau OPS (astreinte de nuit)"]),
        FactItem(id="ops", statement=old, field="users_actors"),
        FactItem(id="ops2", statement=new, field="users_actors"),
    )
    assert [item.id for item in merge_analysis(previous=previous, patch=patch).facts] == ["ops2"]


def test_a_fact_stated_again_with_its_field_is_bound_to_it():
    """An unbound fact given again with its field takes it, so a later change of the field drops it."""
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields=ProblemFields(users_actors=["Ops"]),
        facts=[FactItem(id="old", statement="Ops only")],
    )
    first = merge_analysis(
        previous=previous,
        patch=_turn(
            previous,
            ProblemFields(users_actors=["Ops"]),
            FactItem(id="new", statement="Ops only", field="users_actors"),
        ),
    )
    assert [(item.id, item.field) for item in first.facts] == [("new", "users_actors")]
    stored = previous.model_copy(update={"facts": first.facts})
    second = merge_analysis(previous=stored, patch=_turn(stored, ProblemFields(users_actors=["Sales"])))
    assert second.facts == []


def test_binding_a_stored_fact_to_its_field_keeps_the_other_facts_of_the_field():
    """A fact given again with the field it lacked states nothing new: the field's facts stay."""
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields=ProblemFields(users_actors=["Operations", "Sales"]),
        facts=[
            FactItem(id="ops", statement="Operations plan the work", field="users_actors"),
            FactItem(id="sales", statement="Sales follow up", field=None),
        ],
    )
    merged = merge_analysis(
        previous=previous,
        patch=_turn(
            previous,
            ProblemFields(users_actors=["Operations", "Sales"]),
            FactItem(id="sales", statement="Sales follow up", field="users_actors"),
        ),
    )
    assert [(item.id, item.field) for item in merged.facts] == [
        ("ops", "users_actors"),
        ("sales", "users_actors"),
    ]


def test_a_fact_repeated_with_other_punctuation_keeps_the_other_facts_of_the_field():
    """A repeat that only drops a full stop states nothing new on an unchanged field."""
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields=ProblemFields(users_actors=["Operations", "Sales"]),
        facts=[
            FactItem(id="ops", statement="Operations plan the work.", field="users_actors"),
            FactItem(id="sales", statement="Sales follow up.", field="users_actors"),
        ],
    )
    merged = merge_analysis(
        previous=previous,
        patch=_turn(
            previous,
            ProblemFields(users_actors=["Operations", "Sales"], constraints=["Budget"]),
            FactItem(id="ops", statement="Operations plan the work", field="users_actors"),
        ),
    )
    assert sorted(item.id for item in merged.facts) == ["ops", "sales"]


def test_the_first_turn_drops_a_fact_field_the_stage_does_not_have():
    patch = AssistantAnalysis(
        stage=Stage.STAGE_0_PITCH,
        summary="",
        assistant_message="",
        facts=[FactItem(id="f", statement="pitch_summary: Ops", field="audience")],
    )
    assert [item.field for item in merge_analysis(previous=None, patch=patch).facts] == [None]


def test_a_fact_whose_field_was_dropped_is_never_bound_again():
    """A null field once set stays null: only facts saved before fields existed are bound by text."""
    pitch = Stage.STAGE_0_PITCH
    first = merge_analysis(
        previous=None,
        patch=AssistantAnalysis(
            stage=pitch,
            summary="",
            assistant_message="",
            facts=[FactItem(id="f", statement="pitch_summary: Ops", field="audience")],
        ),
    )
    stored = StageState.model_validate({
        "stage": pitch,
        "facts": [item.model_dump(mode="json") for item in first.facts],
    })
    assert [item.field for item in stored.facts] == [None]
    again = merge_analysis(
        previous=stored,
        patch=AssistantAnalysis(stage=pitch, summary="", assistant_message=""),
    )
    assert [item.field for item in again.facts] == [None]
    legacy = StageState.model_validate({
        "stage": pitch,
        "facts": [{"id": "l", "statement": "pitch_summary: Ops"}],
    })
    assert [item.field for item in legacy.facts] == ["pitch_summary"]


def test_a_fact_on_a_field_the_stage_does_not_have_names_no_field():
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields=ProblemFields(users_actors=["Ops"]),
    )
    patch = _turn(
        previous,
        ProblemFields(users_actors=["Ops"]),
        FactItem(id="f", statement="Ops only", field="user_actors"),
    )
    assert [(item.id, item.field) for item in merge_analysis(previous=previous, patch=patch).facts] == [
        ("f", None),
    ]


def test_a_fact_repeated_as_it_was_keeps_the_other_facts_of_its_field():
    """Repeating one stored fact of an unchanged field states nothing new: its other facts stay."""
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields=ProblemFields(users_actors=["Ops", "Sales"]),
        facts=[
            FactItem(id="ops", statement="Ops plan the work", field="users_actors"),
            FactItem(id="sales", statement="Sales follow up", field="users_actors"),
        ],
    )
    patch = _turn(
        previous,
        ProblemFields(users_actors=["Ops", "Sales"], constraints=["Budget"]),
        FactItem(id="ops", statement="Ops plan the work", field="users_actors"),
    )
    assert [item.id for item in merge_analysis(previous=previous, patch=patch).facts] == ["ops", "sales"]


def test_a_stored_fact_repeated_without_its_field_keeps_it():
    """A provider repeating a fact by id and text, field left out, does not unbind it."""
    previous = _framing(problem_statement="Slow discovery")
    repeated = FactItem.model_validate({"id": "fact-problem_statement", "statement": "Discovery is slow"})
    previous.facts[-1] = previous.facts[-1].model_copy(update={"statement": "Discovery is slow"})
    patch = _turn(
        previous,
        ProblemFields(problem_statement="Slow discovery", constraints=["Budget"]),
        repeated,
    )
    merged = merge_analysis(previous=previous, patch=patch)
    assert [(item.id, item.field) for item in merged.facts] == [
        ("said", None),
        ("fact-problem_statement", "problem_statement"),
    ]
    stored = previous.model_copy(update={"facts": merged.facts})
    changed = merge_analysis(
        previous=stored,
        patch=_turn(stored, ProblemFields(problem_statement="Lost leads")),
    )
    assert [item.id for item in changed.facts] == ["said"]


def test_a_stored_fact_repeated_without_its_field_or_full_stop_keeps_it():
    """A repeat that only drops a full stop, field left out, stays bound: a later change drops it."""
    previous = StageState(
        stage=Stage.STAGE_0_PITCH,
        extracted_fields=PitchFields(clear_points=["Weekly follow-up"]),
        facts=[FactItem(id="pace", statement="Follow-up is weekly.", field="clear_points")],
    )
    repeated = FactItem.model_validate({"id": "pace", "statement": "Follow-up is weekly"})
    merged = merge_analysis(
        previous=previous,
        patch=AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=PitchFields(clear_points=["Weekly follow-up"], ambiguities=["Pricing"]),
            facts=[repeated],
        ),
    )
    assert [(item.id, item.field) for item in merged.facts] == [("pace", "clear_points")]


def test_an_old_fact_repeated_without_its_full_stop_goes_when_its_field_changes():
    """The old value repeated with other spacing or final punctuation is still the old value."""
    previous = StageState(
        stage=Stage.STAGE_0_PITCH,
        extracted_fields=PitchFields(clear_points=["Weekly follow-up"]),
        facts=[FactItem(id="pace", statement="Follow-up is weekly.", field="clear_points")],
    )
    repeated = FactItem.model_validate({"id": "pace", "statement": "Follow-up  is weekly"})
    merged = merge_analysis(
        previous=previous,
        patch=AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=PitchFields(clear_points=["Monthly follow-up"]),
            facts=[repeated, FactItem(id="new", statement="Follow-up is monthly.", field="clear_points")],
        ),
    )
    assert [item.id for item in merged.facts] == ["new"]


def test_a_stored_fact_without_field_repeated_keeps_no_field_whatever_its_text():
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields=ProblemFields(constraints=["Budget"]),
        facts=[FactItem(id="pilot", statement="constraints: no export during the pilot", field=None)],
    )
    repeated = FactItem.model_validate({
        "id": "pilot",
        "statement": "constraints: no export during the pilot",
    })
    merged = merge_analysis(
        previous=previous,
        patch=_turn(previous, ProblemFields(constraints=["Budget"]), repeated),
    )
    assert [(item.id, item.field) for item in merged.facts] == [("pilot", None)]


def test_a_turn_that_corrects_a_fact_does_not_keep_the_old_one_it_lists_again():
    """A new fact on an unchanged field replaces the stored one, even when the turn lists both."""
    previous = _framing(problem_statement="Discovery takes two days")
    patch = _turn(
        previous,
        ProblemFields(problem_statement="Slow discovery", five_w_one_h="Who and why"),
        FactItem(
            id="fact-problem_statement",
            statement="problem_statement: Discovery takes two days",
            field="problem_statement",
        ),
        FactItem(id="three", statement="Discovery takes three days", field="problem_statement"),
    )
    assert [item.id for item in merge_analysis(previous=previous, patch=patch).facts] == ["said", "three"]


def test_a_turn_that_states_an_unchanged_field_again_keeps_its_fact():
    previous = _framing(five_w_one_h="Who and why")
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        extracted_fields=ProblemFields(problem_statement="Slow discovery", five_w_one_h="Who and why"),
        facts=[FactItem(id="again", statement="five_w_one_h: Who and why", field="five_w_one_h")],
    )
    result = merge_analysis(previous=previous, patch=patch)
    assert [item.statement for item in result.facts] == ["Budget is 15k", "five_w_one_h: Who and why"]


def test_one_text_stated_by_two_fields_stays_a_fact_of_each():
    """The same words for two fields are two facts: a change of one leaves the other."""
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields=ProblemFields(users_actors=["Ops"], constraints=["Ops"]),
    )
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        extracted_fields=ProblemFields(users_actors=["Ops"], constraints=["Ops"]),
        facts=[
            FactItem(id="users", statement="Ops only", field="users_actors"),
            FactItem(id="limits", statement="Ops only", field="constraints"),
        ],
    )
    first = merge_analysis(previous=previous, patch=patch)
    assert [item.id for item in first.facts] == ["users", "limits"]
    stored = previous.model_copy(update={"facts": first.facts})
    changed = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        extracted_fields=ProblemFields(users_actors=["Sales"], constraints=["Ops"]),
    )
    assert [item.id for item in merge_analysis(previous=stored, patch=changed).facts] == ["limits"]


def test_a_changed_field_drops_its_fact_even_when_the_turn_states_none():
    previous = _framing(problem_statement="Slow discovery", five_w_one_h="Who and why")
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        # The goal comes again unchanged: its fact still holds.
        extracted_fields=ProblemFields(problem_statement="Lost leads", five_w_one_h="Who and why"),
    )
    result = merge_analysis(previous=previous, patch=patch)
    assert [item.id for item in result.facts] == ["said", "fact-five_w_one_h"]


def test_a_fact_saved_before_facts_named_their_field_still_gives_way():
    """An older generated fact `<field>: <value>` is bound to its field; a fact said is kept."""
    previous = _framing()
    previous.facts.append(FactItem(id="old", statement="problem_statement: Slow discovery"))
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        extracted_fields=ProblemFields(problem_statement="Lost leads"),
    )
    result = merge_analysis(previous=previous, patch=patch)
    assert [item.id for item in result.facts] == ["said"]


def test_retracting_the_last_item_of_a_collection_drops_its_fact():
    previous = StageState(
        stage=Stage.STAGE_6_BACKLOG_SYNTHESIS,
        extracted_fields=BacklogFields(mvp_user_stories=[BacklogItem(id="story-1", statement="Plan")]),
        facts=[FactItem(id="stories", statement="mvp_user_stories: Plan", field="mvp_user_stories")],
    )
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        resolved_item_ids=["story-1"],
    )
    result = merge_analysis(previous=previous, patch=patch)
    assert result.extracted_fields.model_dump()["mvp_user_stories"] == []
    assert result.facts == []


def test_a_story_added_to_the_backlog_keeps_the_facts_on_the_others():
    """Stories merge by id: a fact on the new story does not replace the one on the first."""
    previous = StageState(
        stage=Stage.STAGE_6_BACKLOG_SYNTHESIS,
        extracted_fields=BacklogFields(mvp_user_stories=[BacklogItem(id="story-1", statement="Plan")]),
        facts=[FactItem(id="plan", statement="mvp_user_stories: Plan", field="mvp_user_stories")],
    )
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        extracted_fields=BacklogFields(mvp_user_stories=[BacklogItem(id="story-2", statement="Launch")]),
        facts=[FactItem(id="launch", statement="mvp_user_stories: Launch", field="mvp_user_stories")],
    )
    result = merge_analysis(previous=previous, patch=patch)
    assert [item["id"] for item in result.extracted_fields.model_dump()["mvp_user_stories"]] == [
        "story-1",
        "story-2",
    ]
    assert [item.id for item in result.facts] == ["plan", "launch"]


def test_identified_backlog_patch_preserves_empty_lists_and_retracts_by_id():
    previous = StageState(
        stage=Stage.STAGE_6_BACKLOG_SYNTHESIS,
        extracted_fields=BacklogFields(
            mvp_user_stories=[
                BacklogItem(id="story-1", statement="Original"),
                BacklogItem(id="story-2", statement="Remove"),
            ],
        ),
    )
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="Update",
        assistant_message="Continue",
        extracted_fields=BacklogFields(mvp_user_stories=[]),
    )
    assert (
        len(merge_analysis(previous=previous, patch=patch).extracted_fields.model_dump()["mvp_user_stories"])
        == 2
    )
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="Update",
        assistant_message="Continue",
        extracted_fields=BacklogFields(mvp_user_stories=[BacklogItem(id="story-1", statement="Revised")]),
        resolved_item_ids=["story-2"],
    )
    result = merge_analysis(previous=previous, patch=patch).extracted_fields.model_dump()["mvp_user_stories"]
    assert [item["id"] for item in result] == ["story-1"]
    assert result[0]["statement"] == "Revised"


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


def test_clarified_uncertainty_disappears_from_current_state():
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, uncertainties=["Target users are unknown"])
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="Users clarified",
        assistant_message="Continue",
        uncertainties=[],
    )
    assert merge_analysis(previous=previous, patch=patch).uncertainties == []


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
        "answers": [_chosen(question, SUGGEST_OPTION[Language.EN]).model_dump(mode="json")],
        # Reopened: the stage waits for an analysed turn to be found ready again.
        "session_state": {"stage_states": {"stage_0_pitch": {"stage_is_clear_enough": False}}},
        "analysis": analysis.model_dump(mode="json"),
        "markdown": "",
        "validation": {"coverage": {}, "readiness": []},
    })["assistant_output"]
    output = AssistantTurnOutput.model_validate(result)
    assert (output.next_stage, output.current_stage) == (None, Stage.STAGE_0_PITCH)


def test_a_turn_that_only_asks_for_help_keeps_the_stage_verdict_in_its_document():
    question = OpenQuestionItem(id="q-1", question="Optional detail?")
    analysis = AssistantAnalysis(stage=Stage.STAGE_1_PROBLEM_FRAMING, summary="", assistant_message="")
    update = apply_stage_rules({
        "session_id": "s",
        "current_stage": Stage.STAGE_1_PROBLEM_FRAMING.value,
        "user_message": "",
        "typed_text": "",
        "answers": [_chosen(question, SUGGEST_OPTION[Language.EN]).model_dump(mode="json")],
        "session_state": {
            "stage_states": {
                "stage_1_problem_framing": {
                    "stage_is_clear_enough": True,
                    "transition_decision_reason": "Ready.",
                },
            },
        },
        "analysis": analysis.model_dump(mode="json"),
    })
    # The document is rendered from this verdict: it must be the one the stage keeps.
    validation = StageValidationResult.model_validate(update["validation"])
    assert (validation.stage_is_clear_enough, validation.transition_decision_reason) == (True, "Ready.")
    assert AssistantAnalysis.model_validate(update["analysis"]).stage_is_clear_enough


def test_a_turn_that_only_asks_for_help_is_not_challenged(mocker: MockerFixture) -> None:
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    question = OpenQuestionItem(id="q-1", question="Who uses it?")
    node = make_challenge_node(llm)

    async def run() -> dict[str, object]:
        return await node({
            "session_id": "s",
            "current_stage": Stage.STAGE_0_PITCH.value,
            "user_message": "",
            "typed_text": "",
            "answers": [_chosen(question, SIMPLER_OPTION[Language.EN]).model_dump(mode="json")],
            "session_state": {},
            "analysis": AssistantAnalysis(summary="", assistant_message="").model_dump(mode="json"),
        })

    update = asyncio.run(run())
    assert update == {}
    llm.challenge.assert_not_called()


def test_the_proposal_question_copied_alone_is_not_challenged(mocker: MockerFixture) -> None:
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    _, previous = _confirm_all()
    node = make_challenge_node(llm)
    wording = PROPOSAL_QUESTION.question[Language.EN]

    async def run() -> dict[str, object]:
        return await node({
            "session_id": "s",
            "current_stage": previous.stage.value,
            "user_message": wording,
            "typed_text": wording,
            "answers": [],
            "session_state": BrainstormSessionState(
                session_id="s",
                current_stage=previous.stage,
                stage_states={previous.stage.value: previous},
            ).model_dump(mode="json"),
            "analysis": AssistantAnalysis(stage=previous.stage, summary="", assistant_message="").model_dump(
                mode="json",
            ),
        })

    assert asyncio.run(run()) == {}
    llm.challenge.assert_not_called()


def test_render_delivers_provider_deltas_before_return(mocker: MockerFixture) -> None:

    delivered = []
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)

    async def provider_deltas(**_kwargs: object) -> AsyncIterator[str]:
        await asyncio.sleep(0)
        yield "First "
        assert delivered == ["First "]
        yield "second."

    async def consume(delta: str) -> None:
        await asyncio.sleep(0)
        delivered.append(delta)

    llm.stream_reply = provider_deltas
    renderer = mocker.Mock()
    renderer.render.return_value = "# Document"
    node = make_render_node(renderer, llm)

    async def render() -> dict[str, object]:
        return await node({
            "session_id": "session",
            "current_stage": "stage_0_pitch",
            "session_state": {},
            "user_message": "Hello",
            "on_delta": consume,
            "analysis": {"stage": "stage_0_pitch", "summary": "Summary", "assistant_message": ""},
            "validation": {"stage": "stage_0_pitch", "transition_decision_reason": "Incomplete"},
        })

    result = asyncio.run(render())
    assert delivered == ["First ", "second."]
    assert AssistantAnalysis.model_validate(result["analysis"]).assistant_message == "First second."
    llm.reply.assert_not_called()


PROPOSED = PROPOSED_REASON[Language.FR]
TODAY = "Nous voulons réduire le temps de qualification des prospects."


def _extract(  # noqa: PLR0913 - one argument per turn input
    patch: AssistantAnalysis,
    *,
    previous: StageState | None = None,
    user_text: str = "",
    opening: bool = False,
    answers: list[ChosenAnswer] | None = None,
    comment: str = "",
) -> AssistantAnalysis:
    """Run the extract node on a scripted provider answer.

    Args:
        patch (AssistantAnalysis): Provider answer.
        previous (StageState | None): Accumulated state of the stage.
        user_text (str): What the user typed.
        opening (bool): Whether the assistant opens the stage.
        answers (list[ChosenAnswer] | None): Options the user chose.
        comment (str): Section comments the analysis reads this turn.

    Returns:
        AssistantAnalysis: Merged analysis.
    """
    llm = FakeBrainstormLLM(
        prompt_loader=PromptLoader(),
        scripted_responses=[patch],
    )
    session = BrainstormSessionState(
        session_id="s",
        current_stage=patch.stage,
        stage_states={previous.stage.value: previous} if previous else {},
        transcript=[{"role": "user", "content": TODAY}],
    )

    async def run() -> dict[str, object]:
        return await make_extract_node(llm)({
            "session_id": "s",
            "session_state": session.model_dump(mode="json"),
            "current_stage": patch.stage.value,
            "user_message": user_text or "opening instructions",
            "user_text": user_text,
            "typed_text": user_text,
            "answers": [item.model_dump(mode="json") for item in answers or []],
            "comment_text": comment,
            "opening": opening,
        })

    return AssistantAnalysis.model_validate(asyncio.run(run())["analysis"])


def test_opening_keeps_only_proposals_to_confirm():
    analysis = _extract(
        AssistantAnalysis(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(
                problem_statement="Slow",
                users_actors=["Sales"],
                measurable_objectives=["100 % by June", "TBD"],
                non_goals=["TBD"],
            ),
            facts=[FactItem(statement="Invented fact")],
            decisions=[DecisionItem(statement="Invented decision")],
            assumptions=[AssumptionItem(statement="Sales qualify alone")],
            confirmed_fields=["problem_statement"],
        ),
        opening=True,
    )
    assert analysis.facts == []
    assert analysis.decisions == []
    assert analysis.confirmed_fields == []
    assert analysis.extracted_fields.model_dump(exclude_none=True) == {
        "problem_statement": "Slow",
        "users_actors": ["Sales"],
        "measurable_objectives": ["100 % by June"],
    }
    assert [item.to_confirm for item in analysis.assumptions] == [True]
    assert {item.field: item.reason for item in analysis.partial_fields} == {
        "problem_statement": PROPOSED,
        "users_actors": PROPOSED,
        "measurable_objectives": PROPOSED,
    }


def _proposed_state(**fields: object) -> StageState:
    return StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields=ProblemFields.model_validate(fields),
        partial_fields=dict.fromkeys(fields, PROPOSED),
    )


def _user_patch(**values: object) -> AssistantAnalysis:
    return AssistantAnalysis.model_validate(
        {"stage": Stage.STAGE_1_PROBLEM_FRAMING, "summary": "", "assistant_message": ""} | values,
    )


@pytest.mark.parametrize(
    ("patch", "user_text", "remaining"),
    [
        # The user talks about something else and the model repeats a value.
        (
            {"extracted_fields": ProblemFields(problem_statement="Slow")},
            "Encore une idée",
            {"problem_statement", "users_actors"},
        ),
        # The user corrects one value.
        (
            {"extracted_fields": ProblemFields(problem_statement="Costly")},
            "C'est surtout cher",
            {"users_actors"},
        ),
        # The user confirms one value in their own words.
        ({"confirmed_fields": ["users_actors"]}, "Oui pour les utilisateurs", {"problem_statement"}),
        # A repeated server reason never outlives the confirmation.
        (
            {
                "confirmed_fields": ["users_actors", "problem_statement"],
                "partial_fields": [PartialField(field="users_actors", reason=PROPOSED)],
            },
            "Oui à tout",
            set(),
        ),
        # The user picks the confirming answer: no provider judgement is needed.
        ({}, PROPOSAL_QUESTION.options[Language.FR][0], set()),
        # Clients without structured answers send the question, then the option.
        (
            {},
            (
                f"Le budget ?\nAucun\n\n{PROPOSAL_QUESTION.question[Language.FR]}\n"
                f"{PROPOSAL_QUESTION.options[Language.FR][0]}"
            ),
            set(),
        ),
        # Quoting that answer confirms nothing.
        (
            {},
            f"Je ne veux pas dire « {PROPOSAL_QUESTION.options[Language.FR][0]} », j'hésite.",
            {"problem_statement", "users_actors"},
        ),
    ],
)
def test_proposals_wait_for_the_user(patch: dict[str, object], user_text: str, remaining: set[str]):
    analysis = _extract(
        _user_patch(**patch),
        previous=_proposed_state(problem_statement="Slow", users_actors=["Sales"]),
        user_text=user_text,
    )
    assert {item.field for item in analysis.partial_fields} == remaining


def test_proposals_are_confirmed_by_a_clicked_answer_next_to_others():
    budget = OpenQuestionItem(id="q-1", question="Le budget ?")
    confirm = OpenQuestionItem(
        id=gate_id("proposal", "problem_statement"),
        question=PROPOSAL_QUESTION.question[Language.FR],
        options=list(PROPOSAL_QUESTION.options[Language.FR]),
    )
    previous = _proposed_state(problem_statement="Slow", users_actors=["Sales"])
    previous.open_questions = [budget, confirm]
    analysis = _extract(
        _user_patch(),
        previous=previous,
        answers=[
            _chosen(budget, "Aucun"),
            _chosen(confirm, PROPOSAL_QUESTION.options[Language.FR][0]),
        ],
    )
    assert analysis.partial_fields == []


def _proposal_check(**fields: object) -> str | None:
    state = _proposed_state(**fields)
    result = apply_stage_rules({
        "session_id": "s",
        "current_stage": state.stage.value,
        "user_message": TODAY,
        "session_state": {},
        "analysis": _user_patch(
            extracted_fields=state.extracted_fields,
            partial_fields=[
                PartialField(field=key, reason=reason) for key, reason in state.partial_fields.items()
            ],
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


def test_adding_an_item_does_not_confirm_a_proposed_collection():
    items = [BacklogItem(id=f"R{n}", statement=f"Risk {n}") for n in (1, 2)]
    previous = StageState(
        stage=Stage.STAGE_6_BACKLOG_SYNTHESIS,
        extracted_fields=BacklogFields(risk_spikes=items[:1]),
        partial_fields={"risk_spikes": PROPOSED},
    )
    merged = merge_analysis(
        previous=previous,
        patch=AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=BacklogFields(risk_spikes=items[1:]),
        ),
    )
    assert [item.field for item in merged.partial_fields] == ["risk_spikes"]


RISK = {
    "id": "risk-1",
    "category": "technical",
    "description": "Data loss",
    "impact": "high",
    "probability": "low",
    "mitigation": "Backup",
    "action": "Restore drill",
}


def test_confirming_a_proposed_collection_keeps_a_new_ambiguity():
    previous = StageState(
        stage=Stage.STAGE_5_RISK_STORMING,
        extracted_fields=RiskFields.model_validate({"risks_by_category": [RISK]}),
        partial_fields={"risks_by_category": PROPOSED},
    )
    merged = merge_analysis(
        previous=previous,
        patch=AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            confirmed_fields=["risks_by_category"],
            partial_fields=[PartialField(field="risks_by_category", reason="Which data?")],
        ),
    )
    assert [(item.field, item.reason) for item in merged.partial_fields] == [
        ("risks_by_category", "Which data?"),
    ]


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
                ),
                partial_fields=[PartialField(field=name, reason=PROPOSED) for name in proposed],
            ).model_dump(mode="json"),
        })
        return AssistantAnalysis.model_validate(result["analysis"])

    waiting = rules("aggregates")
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
            partial_fields=[
                PartialField(field=key, reason=reason) for key, reason in state.partial_fields.items()
            ],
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


def test_merge_keeps_one_fact_per_statement():
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        facts=[FactItem(id="fact-1", statement="Sales teams lose leads.")],
    )
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        facts=[
            FactItem(id="fact-2", statement="  sales teams   lose leads "),
            FactItem(id="fact-3", statement="Leads come from the website"),
            FactItem(id="fact-4", statement="Leads come from the website."),
        ],
        decisions=[
            DecisionItem(id="d-1", statement="Web first"),
            DecisionItem(id="d-2", statement="web first"),
        ],
    )
    first = merge_analysis(previous=None, patch=patch.model_copy(deep=True))
    merged = merge_analysis(previous=previous, patch=patch)
    assert [item.id for item in merged.facts] == ["fact-1", "fact-3"]
    assert [item.id for item in merged.decisions] == ["d-1"]
    assert [item.id for item in first.facts] == ["fact-2", "fact-3"]


def _chosen(question: OpenQuestionItem, option: str) -> ChosenAnswer:
    """Build the answer a click on an option sends for a question.

    Args:
        question (OpenQuestionItem): Question answered.
        option (str): Option chosen.

    Returns:
        ChosenAnswer: Matched answer.
    """
    return ChosenAnswer(
        question_id=question.id,
        question=question.question,
        asked=question.question,
        option=option,
        kind=AnswerKind.of(option),
        field=question.field,
    )


def test_a_clicked_answer_records_only_the_answer_to_each_question():
    who = OpenQuestionItem(id="q-1", question="Who uses it?")
    goal = OpenQuestionItem(id="q-2", question="Which goal?")
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, open_questions=[who, goal])
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[_chosen(who, "Sales teams"), _chosen(goal, "More leads")],
    )
    assert [(item.question, item.answer) for item in analysis.clarifications] == [
        ("Who uses it?", "Sales teams"),
        ("Which goal?", "More leads"),
    ]
    assert analysis.open_questions == []


def test_asking_for_help_never_answers_the_question():
    who = OpenQuestionItem(id="q-1", question="Who uses it?")
    goal = OpenQuestionItem(id="q-2", question="Which goal?")
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, open_questions=[who, goal])
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            # A model may read the help request as an answer: the click says otherwise.
            resolved_question_ids=["q-1", "q-2"],
        ),
        previous=previous,
        answers=[
            _chosen(who, SUGGEST_OPTION[Language.FR]),
            _chosen(goal, SIMPLER_OPTION[Language.EN]),
        ],
    )
    assert analysis.clarifications == []
    assert [item.id for item in analysis.open_questions] == ["q-1", "q-2"]


def test_a_turn_that_only_asks_for_help_changes_nothing_in_the_stage():
    who = OpenQuestionItem(id="q-1", question="Who uses it?", field="users_actors")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        summary="Before",
        open_questions=[who],
        contradictions=["Sales or support?"],
        uncertainties=["Budget"],
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="Guessed",
            assistant_message="",
            # Read as information, the help request would let the model fill the field.
            extracted_fields=ProblemFields(users_actors=["Who uses it?"]),
        ),
        previous=previous,
        answers=[_chosen(who, SUGGEST_OPTION[Language.EN])],
    )
    assert analysis.extracted_fields.model_dump(exclude_defaults=True) == {}
    assert (analysis.summary, [item.id for item in analysis.open_questions]) == ("Before", ["q-1"])
    # A contradiction still blocks the gate: help cannot clear it.
    assert (analysis.contradictions, analysis.uncertainties) == (["Sales or support?"], ["Budget"])


def test_a_turn_that_only_asks_for_help_keeps_decisions_worded_alike():
    who = OpenQuestionItem(id="q-1", question="Who uses it?", field="users_actors")
    # Two decisions an edit saved with one wording and their own rationale.
    decisions = [
        DecisionItem(id="d-1", statement="Web first", rationale="Users are on desktop"),
        DecisionItem(id="d-2", statement="Web first", rationale="The team knows the web"),
    ]
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, open_questions=[who], decisions=decisions)
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[_chosen(who, SIMPLER_OPTION[Language.EN])],
    )
    assert analysis.decisions == decisions


def test_a_new_decision_repeating_another_is_dropped_even_with_the_id_of_a_fact():
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        facts=[FactItem(id="fact-1", statement="Leads come by email")],
        decisions=[DecisionItem(id="d-1", statement="Use email")],
    )
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        # Ids are per collection: this decision is new, whatever the facts hold.
        decisions=[DecisionItem(id="fact-1", statement="Use email.")],
    )
    merged = merge_analysis(previous=previous, patch=patch)
    assert [item.id for item in merged.decisions] == ["d-1"]


def test_a_fact_listed_twice_under_its_id_is_kept_once():
    patch = AssistantAnalysis(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        summary="",
        assistant_message="",
        facts=[FactItem(id="f-1", statement="Leads come by email")] * 2,
    )
    assert [item.id for item in merge_analysis(previous=None, patch=patch).facts] == ["f-1"]


def test_an_item_returned_twice_unchanged_last_does_not_drop_one_worded_alike():
    decisions = [
        DecisionItem(id="d-1", statement="Web first", rationale="Users are on desktop"),
        DecisionItem(id="d-2", statement="Web first", rationale="The team knows the web"),
    ]
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, decisions=decisions)
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        # Listed twice, the decision ends as stored: the turn did not change it.
        decisions=[decisions[0].model_copy(update={"rationale": "Changed"}), decisions[0]],
    )
    assert merge_analysis(previous=previous, patch=patch).decisions == decisions


def test_a_help_request_keeps_its_question_open_whatever_the_model_returns():
    who = OpenQuestionItem(id="q-1", question="Who uses it?", blocking=True)
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, open_questions=[who])
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            open_questions=[who.model_copy(update={"status": "resolved"})],
            resolved_item_ids=["q-1"],
        ),
        previous=previous,
        answers=[_chosen(who, SUGGEST_OPTION[Language.EN])],
    )
    assert [(item.id, item.status) for item in analysis.open_questions] == [("q-1", "open")]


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


def test_typed_text_answers_what_the_model_resolved_next_to_a_click():
    who = OpenQuestionItem(id="q-1", question="Who uses it?")
    goal = OpenQuestionItem(id="q-2", question="Which goal?")
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, open_questions=[who, goal])
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            resolved_question_ids=["q-2"],
        ),
        previous=previous,
        user_text="More qualified leads",
        answers=[_chosen(who, "Sales teams")],
    )
    assert [(item.question_id, item.answer) for item in analysis.clarifications] == [
        ("q-1", "Sales teams"),
        ("q-2", "More qualified leads"),
    ]


def test_a_typed_message_answers_each_question_with_what_it_said_about_its_field():
    who = OpenQuestionItem(id="q-1", question="Who uses it?", field="users_actors")
    what = OpenQuestionItem(id="q-2", question="What is the problem?", field="problem_statement")
    risk = OpenQuestionItem(id="q-3", question="What could go wrong?")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[who, what, risk],
        extracted_fields=ProblemFields(users_actors=["Ops"]),
    )
    typed = "Sales teams use it. Leads wait days for an answer. Adoption may be slow."
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(
                users_actors=["Ops", "Sales teams"],
                problem_statement="Leads wait days for an answer.",
            ),
            resolved_question_ids=["q-1", "q-2", "q-3"],
        ),
        previous=previous,
        user_text=typed,
    )
    # The whole message once is enough: a question of a field reads what the turn set in it.
    assert [(item.question_id, item.answer) for item in analysis.clarifications] == [
        ("q-1", "Sales teams"),
        ("q-2", "Leads wait days for an answer."),
        ("q-3", typed),
    ]


def test_a_typed_answer_that_left_its_field_as_it_was_keeps_the_message():
    who = OpenQuestionItem(id="q-1", question="Who uses it?", field="users_actors")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[who],
        extracted_fields=ProblemFields(users_actors=["Ops"]),
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Ops"]),
            resolved_question_ids=["q-1"],
        ),
        previous=previous,
        user_text="Only Ops, as said.",
    )
    assert [item.answer for item in analysis.clarifications] == ["Only Ops, as said."]


def _suggested(question: OpenQuestionItem, *candidates: str) -> QuestionHelp:
    """Build the help a request for suggested answers left on a question.

    Args:
        question (OpenQuestionItem): Question helped.
        candidates (str): Answers suggested.

    Returns:
        QuestionHelp: Help kept for the question.
    """
    return QuestionHelp(
        asked=question.question,
        question=question.question,
        options=[*candidates, SIMPLER_OPTION[Language.EN]],
        suggested=list(candidates),
        field=question.field,
        question_id=question.id,
    )


def test_a_clicked_suggested_answer_fills_the_field_of_its_question():
    what = OpenQuestionItem(id="q-1", question="What is the problem?", field="problem_statement")
    who = OpenQuestionItem(id="q-2", question="Who uses it?", field="users_actors")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[what, who],
        extracted_fields=ProblemFields(users_actors=["Ops"]),
        question_help=[
            _suggested(what, "Leads wait days.", "Quotes get lost."),
            _suggested(who, "Sales teams", "Managers"),
        ],
    )
    analysis = _extract(
        # The model read the clicks as answers but set no field.
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[_chosen(what, "Leads wait days."), _chosen(who, "Sales teams")],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True) == {
        "problem_statement": "Leads wait days.",
        "users_actors": ["Ops", "Sales teams"],
    }


def test_a_clicked_suggested_answer_fills_a_field_the_model_left_blank_or_set_by_default():
    what = OpenQuestionItem(id="q-1", question="What is the problem?", field="problem_statement")
    who = OpenQuestionItem(id="q-2", question="Who uses it?", field="users_actors")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[what, who],
        question_help=[_suggested(what, "Leads wait days."), _suggested(who, "Sales teams")],
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(problem_statement="Slow", users_actors=[]),
            # A default the model filled the field with leaves it: the click is the user's answer.
            assumptions=[AssumptionItem(statement="Leads are slow", default_field="problem_statement")],
        ),
        previous=previous,
        answers=[_chosen(what, "Leads wait days."), _chosen(who, "Sales teams")],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True) == {
        "problem_statement": "Leads wait days.",
        "users_actors": ["Sales teams"],
    }


@pytest.mark.parametrize(
    ("listed", "expected"),
    [
        ([], ["Ops"]),
        (["Managers", "TBD"], ["Managers", "Ops"]),
    ],
)
def test_a_clicked_suggested_answer_keeps_a_list_the_model_left_incomplete(
    listed: list[str],
    expected: list[str],
) -> None:
    who = OpenQuestionItem(id="q-1", question="Who uses it?", field="users_actors")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[who],
        extracted_fields=ProblemFields(users_actors=["Ops"]),
        question_help=[_suggested(who, "Ops", "Sales teams")],
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=listed),
        ),
        previous=previous,
        answers=[_chosen(who, "Ops")],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True) == {"users_actors": expected}


def test_a_clicked_suggested_answer_leaves_what_the_model_set_in_its_field():
    what = OpenQuestionItem(id="q-1", question="What is the problem?", field="problem_statement")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[what],
        question_help=[_suggested(what, "Leads wait days.")],
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(problem_statement="Leads wait days before a first call."),
        ),
        previous=previous,
        answers=[_chosen(what, "Leads wait days.")],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True) == {
        "problem_statement": "Leads wait days before a first call.",
    }


def test_a_field_filled_by_a_clicked_suggestion_is_no_longer_asked_or_missing():
    # The question was given a simpler wording on request before its suggestions were picked.
    what = OpenQuestionItem(
        id="q-1",
        question="Put simply: what goes wrong?",
        field="problem_statement",
    )
    # Another question on the same field asks something else: answering the first does not answer it.
    since = OpenQuestionItem(id="q-2", question="Since when does it happen?", field="problem_statement")
    who = OpenQuestionItem(id="q-3", question="Who uses it?", field="users_actors")
    help_given = _suggested(what, "Leads wait days.").model_copy(
        update={"asked": "What is the problem?", "question": what.question},
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[what, since, who],
        question_help=[help_given],
        facts=[FactItem(statement="users_actors: Ops", field="users_actors")],
        extracted_fields=ProblemFields(users_actors=["Ops"]),
    )
    click = _chosen(what, "Leads wait days.").model_copy(update={"asked": "What is the problem?"})
    analysis = _extract(
        # The model analysed the turn before the click filled the field: for it, the field is empty.
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            open_questions=[
                OpenQuestionItem(question="What is the problem?", field="problem_statement"),
                OpenQuestionItem(question="Which goals?", field="business_objectives"),
                # The model restates the other question on the field, no longer blocking...
                since.model_copy(update={"blocking": False}),
            ],
            # ...and settles it, though the user only clicked an answer to the first one.
            resolved_question_ids=["q-2"],
            uncertainties=[
                "Required field `problem_statement` is still missing.",
                "Required field `business_objectives` is still missing.",
            ],
            # A fact naming its field only by its form, and a reason the field is incomplete.
            facts=[FactItem(statement="problem_statement: unknown")],
            partial_fields=[PartialField(field="problem_statement", reason="No problem given yet.")],
        ),
        previous=previous,
        answers=[click],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True)["problem_statement"] == "Leads wait days."
    # The model's question on the field it saw empty goes; the stored question not answered stays
    # as it was stored.
    assert [(q.id, q.field) for q in analysis.open_questions if q.field != "business_objectives"] == [
        ("q-2", "problem_statement"),
        ("q-3", "users_actors"),
    ]
    assert next(q for q in analysis.open_questions if q.id == "q-2").blocking
    assert analysis.uncertainties == ["Required field `business_objectives` is still missing."]
    assert analysis.partial_fields == []
    assert {(fact.field, fact.statement) for fact in analysis.facts} == {
        ("users_actors", "users_actors: Ops"),
        ("problem_statement", "problem_statement: Leads wait days."),
    }
    # The answer is recorded under the question as first asked, not its simpler wording.
    assert [(item.question, item.answer) for item in analysis.clarifications] == [
        ("What is the problem?", "Leads wait days."),
    ]


def _users_questions() -> tuple[OpenQuestionItem, OpenQuestionItem, StageState]:
    who = OpenQuestionItem(id="q-1", question="Who uses it?", field="users_actors")
    validates = OpenQuestionItem(id="q-2", question="Who validates?", field="users_actors")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[who, validates],
        question_help=[_suggested(who, "Ops", "Sales")],
    )
    return who, validates, previous


def test_a_click_alone_never_settles_another_question_whatever_the_model_extracted():
    who, _, previous = _users_questions()
    analysis = _extract(
        # The model set the field itself, so the server fills nothing, and settles both questions.
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Ops"]),
            resolved_question_ids=["q-2"],
            resolved_item_ids=["q-2"],
        ),
        previous=previous,
        answers=[_chosen(who, "Ops")],
    )
    assert [q.id for q in analysis.open_questions] == ["q-2"]
    assert [(item.question_id, item.answer) for item in analysis.clarifications] == [("q-1", "Ops")]


def test_a_question_typed_text_settles_beside_a_click_is_answered_by_the_text():
    who, _, previous = _users_questions()
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            resolved_question_ids=["q-2"],
        ),
        previous=previous,
        user_text="Legal validates every request.",
        answers=[_chosen(who, "Ops")],
    )
    assert analysis.open_questions == []
    # The click filled the field after the model read the text: it is not the second answer.
    assert {(item.question_id, item.answer) for item in analysis.clarifications} == {
        ("q-1", "Ops"),
        ("q-2", "Legal validates every request."),
    }


def test_a_click_alone_keeps_the_conflict_the_proposals_and_the_other_questions_as_stored():
    who, validates, previous = _users_questions()
    previous.contradictions = ["Ops pay vs Sales pay"]
    previous.partial_fields = {"problem_statement": PROPOSED_REASON[Language.EN]}
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            # The model drops the conflict, confirms the proposal and asks "Who validates?" again.
            contradictions=[],
            confirmed_fields=["problem_statement"],
            open_questions=[OpenQuestionItem(question="Who validates?", field="users_actors")],
        ),
        previous=previous,
        answers=[_chosen(who, "Ops")],
    )
    assert analysis.contradictions == ["Ops pay vs Sales pay"]
    assert "problem_statement" in {item.field for item in analysis.partial_fields}
    assert [q.id for q in analysis.open_questions] == [validates.id]


def test_a_click_on_the_conflict_question_lets_the_model_settle_the_conflict():
    conflict = OpenQuestionItem(
        id=gate_id("contradictions", "Ops pay vs Sales pay"),
        question="These statements conflict: Ops pay vs Sales pay. Which one is correct?",
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[conflict],
        contradictions=["Ops pay vs Sales pay"],
    )
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message="", contradictions=[]),
        previous=previous,
        answers=[_chosen(conflict, "The most recent statement")],
    )
    assert analysis.contradictions == []


def _conflict(question_id: str) -> tuple[OpenQuestionItem, StageState]:
    conflict = OpenQuestionItem(
        id=question_id,
        question="These statements conflict: Ops pay vs Sales pay. Which one is correct?",
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[conflict],
        contradictions=["Ops pay vs Sales pay"],
    )
    return conflict, previous


def test_a_promise_to_explain_the_conflict_fills_no_other_field():
    conflict, previous = _conflict(gate_id("contradictions", "Ops pay vs Sales pay"))
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(constraints=["Keep data 30 days"]),
            facts=[FactItem(statement="constraints: Keep data 30 days", field="constraints")],
        ),
        previous=previous,
        answers=[_chosen(conflict, "Both, depending on the context: I will explain")],
    )
    assert _reasons(analysis)["constraints"] in PROPOSED_REASON.values()
    assert "constraints" not in {fact.field for fact in analysis.facts}


def test_a_promise_to_explain_an_older_conflict_question_fills_no_other_field():
    conflict, previous = _conflict("gate:" + "b" * 31)
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(constraints=["Keep data 30 days"]),
            facts=[FactItem(statement="constraints: Keep data 30 days", field="constraints")],
        ),
        previous=previous,
        answers=[_chosen(conflict, "Both, depending on the context: I will explain")],
    )
    assert _reasons(analysis)["constraints"] in PROPOSED_REASON.values()
    assert "constraints" not in {fact.field for fact in analysis.facts}


def test_a_promise_to_explain_the_conflict_leaves_it_standing():
    conflict, previous = _conflict(gate_id("contradictions", "Ops pay vs Sales pay"))
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message="", contradictions=[]),
        previous=previous,
        answers=[_chosen(conflict, "Both, depending on the context: I will explain")],
    )
    assert analysis.contradictions == ["Ops pay vs Sales pay"]


def test_an_answer_to_a_conflict_question_saved_by_an_older_version_settles_it():
    conflict, previous = _conflict("gate:contradictions")
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message="", contradictions=[]),
        previous=previous,
        answers=[_chosen(conflict, "The most recent statement")],
    )
    assert analysis.contradictions == []


def test_a_click_alone_keeps_to_confirm_a_proposal_it_does_not_answer_even_rewritten():
    who, _, previous = _users_questions()
    previous.extracted_fields = ProblemFields(problem_statement="Leads wait.")
    previous.partial_fields = {"problem_statement": PROPOSED_REASON[Language.EN]}
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(problem_statement="Leads wait for days."),
        ),
        previous=previous,
        answers=[_chosen(who, "Ops")],
    )
    assert {item.field: item.reason for item in analysis.partial_fields}["problem_statement"] == (
        PROPOSED_REASON[Language.EN]
    )


def _proposed_users() -> tuple[OpenQuestionItem, StageState]:
    who, _, previous = _users_questions()
    previous.extracted_fields = ProblemFields(users_actors=["Ops"])
    previous.partial_fields = {"users_actors": PROPOSED_REASON[Language.EN]}
    return who, previous


def _reasons(analysis: AssistantAnalysis) -> dict[str, str]:
    return {item.field: item.reason for item in analysis.partial_fields}


def test_a_click_alone_never_drops_an_item_of_a_proposal_it_does_not_answer():
    owner = OpenQuestionItem(id="q-r", question="Who owns the backups?")
    previous = StageState(
        stage=Stage.STAGE_5_RISK_STORMING,
        open_questions=[owner],
        extracted_fields=RiskFields.model_validate({"risks_by_category": [RISK]}),
        partial_fields={"risks_by_category": PROPOSED_REASON[Language.EN]},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            resolved_item_ids=["risk-1"],
        ),
        previous=previous,
        answers=[_chosen(owner, "Ops")],
    )
    fields = analysis.extracted_fields.model_dump(exclude_none=True)
    assert [item["id"] for item in fields["risks_by_category"]] == ["risk-1"]


def test_a_suggested_answer_added_to_a_proposed_list_keeps_it_to_confirm():
    who, previous = _proposed_users()
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[_chosen(who, "Sales")],
    )
    assert "Sales" in analysis.extracted_fields.model_dump(exclude_none=True)["users_actors"]
    assert _reasons(analysis)["users_actors"] == PROPOSED_REASON[Language.EN]


def test_a_suggested_answer_replacing_a_proposed_text_settles_it():
    what = OpenQuestionItem(id="q-p", question="What is the problem?", field="problem_statement")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[what],
        question_help=[_suggested(what, "Quotes get lost")],
        extracted_fields=ProblemFields(problem_statement="Leads wait."),
        partial_fields={"problem_statement": PROPOSED_REASON[Language.EN]},
    )
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[_chosen(what, "Quotes get lost")],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True)["problem_statement"] == "Quotes get lost"
    assert "problem_statement" not in _reasons(analysis)


def test_an_action_click_changes_a_proposed_field_and_leaves_it_to_confirm():
    add = OpenQuestionItem(
        id="q-a",
        question="Sales also uses it. Add them?",
        options=["Add them to the users"],
    )
    _, previous = _proposed_users()
    previous.open_questions = [add]
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Ops", "Sales"]),
        ),
        previous=previous,
        answers=[_chosen(add, "Add them to the users")],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True)["users_actors"] == ["Ops", "Sales"]
    assert _reasons(analysis)["users_actors"] == PROPOSED_REASON[Language.EN]


def test_a_click_confirming_every_proposal_settles_them_all():
    confirm = OpenQuestionItem(
        id=gate_id("proposal", "users_actors"),
        question=PROPOSAL_QUESTION.question[Language.EN],
        options=list(PROPOSAL_QUESTION.options[Language.EN]),
    )
    _, previous = _proposed_users()
    previous.open_questions = [confirm]
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[_chosen(confirm, PROPOSAL_QUESTION.options[Language.EN][0])],
    )
    assert "users_actors" not in _reasons(analysis)


def test_an_answer_to_another_question_saved_by_an_older_version_leaves_the_conflict():
    legacy = OpenQuestionItem(id="gate:legacy", question="Which version counts?")
    _, previous = _conflict(gate_id("contradictions", "Ops pay vs Sales pay"))
    previous.open_questions = [*previous.open_questions, legacy]
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message="", contradictions=[]),
        previous=previous,
        answers=[_chosen(legacy, "The most recent statement")],
    )
    assert analysis.contradictions == ["Ops pay vs Sales pay"]


def test_a_clicked_suggestion_names_the_field_its_help_fills():
    who = OpenQuestionItem(id="q-w", question="Who uses it?")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[who],
        question_help=[_suggested(who, "Ops").model_copy(update={"field": "users_actors"})],
    )
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[_chosen(who, "Ops")],
    )
    assert [(item.field, item.answer) for item in analysis.clarifications] == [("users_actors", "Ops")]


def test_a_click_alone_never_empties_a_proposal_it_does_not_answer():
    audit = OpenQuestionItem(id="q-o", question="Who owns the audit?")
    _, previous = _proposed_users()
    previous.open_questions = [audit]
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=[]),
        ),
        previous=previous,
        answers=[_chosen(audit, "Ops")],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True)["users_actors"] == ["Ops"]
    assert _reasons(analysis)["users_actors"] == PROPOSED_REASON[Language.EN]


def test_a_suggested_answer_naming_one_of_the_conflicting_statements_settles_them():
    conflict, previous = _conflict(gate_id("contradictions", "Ops pay vs Sales pay"))
    previous.question_help = [_suggested(conflict, "Sales pay", "Ops pay")]
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message="", contradictions=[]),
        previous=previous,
        answers=[_chosen(conflict, "Sales pay")],
    )
    assert analysis.contradictions == []


def test_putting_the_conflict_off_among_suggested_answers_leaves_it_standing():
    conflict, previous = _conflict(gate_id("contradictions", "Ops pay vs Sales pay"))
    later = "Both, depending on the context: I will explain"
    previous.question_help = [_suggested(conflict, later, "Sales pay")]
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message="", contradictions=[]),
        previous=previous,
        answers=[_chosen(conflict, later)],
    )
    assert analysis.contradictions == ["Ops pay vs Sales pay"]


def test_putting_the_conflict_off_in_other_words_leaves_it_standing():
    conflict, previous = _conflict(gate_id("contradictions", "Ops pay vs Sales pay"))
    later = "both, depending on the context: I will explain."
    previous.question_help = [_suggested(conflict, later, "Sales pay")]
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message="", contradictions=[]),
        previous=previous,
        answers=[_chosen(conflict, later)],
    )
    assert analysis.contradictions == ["Ops pay vs Sales pay"]


def test_a_suggested_answer_for_another_field_never_settles_a_proposed_text():
    confirm = OpenQuestionItem(
        id="q-9",
        question="Is the problem manual validation?",
        field="problem_statement",
        options=["Yes", "I would rather check"],
    )
    who = OpenQuestionItem(id="q-1", question="What stays out of scope?", field="non_goals")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[confirm, who],
        question_help=[_suggested(who, "Manual validation")],
        extracted_fields=ProblemFields(problem_statement="Manual validation"),
        partial_fields={"problem_statement": PROPOSED_REASON[Language.EN]},
    )
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[_chosen(confirm, "I would rather check"), _chosen(who, "Manual validation")],
    )
    assert _reasons(analysis)["problem_statement"] == PROPOSED_REASON[Language.EN]


def test_a_suggested_answer_naming_no_conflicting_statement_leaves_the_conflict():
    conflict, previous = _conflict(gate_id("contradictions", "Ops pay vs Sales pay"))
    later = "Les deux, selon le contexte: je précise."
    previous.question_help = [_suggested(conflict, later, "Sales pay")]
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message="", contradictions=[]),
        previous=previous,
        answers=[_chosen(conflict, later)],
    )
    assert analysis.contradictions == ["Ops pay vs Sales pay"]


def test_a_section_comment_beside_a_click_answers_the_question_it_settles():
    who, _, previous = _users_questions()
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            resolved_question_ids=["q-2"],
        ),
        previous=previous,
        answers=[_chosen(who, "Ops")],
        comment="Legal validates every request.",
    )
    assert analysis.open_questions == []
    assert ("q-2", "Legal validates every request.") in {
        (item.question_id, item.answer) for item in analysis.clarifications
    }


def test_a_click_alone_only_proposes_a_field_the_user_left_unanswered():
    out = OpenQuestionItem(id="q-n", question="What stays out of scope?", field="non_goals")
    hypotheses = OpenQuestionItem(id="q-h", question="Which hypotheses hold?", field="hypotheses")
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, open_questions=[out, hypotheses])
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(non_goals=["Leave the CRM intact"], hypotheses=["The CRM stays"]),
            facts=[FactItem(statement="hypotheses: The CRM stays", field="hypotheses")],
        ),
        previous=previous,
        answers=[_chosen(out, "Leave the CRM intact")],
    )
    fields = analysis.extracted_fields.model_dump(exclude_none=True)
    assert fields["non_goals"] == ["Leave the CRM intact"]
    assert fields["hypotheses"] == ["The CRM stays"]
    assert _reasons(analysis)["hypotheses"] in PROPOSED_REASON.values()
    assert "hypotheses" not in {fact.field for fact in analysis.facts}


def test_confirming_every_proposal_only_proposes_a_field_the_user_left_unanswered():
    confirm = OpenQuestionItem(
        id=gate_id("proposal"),
        question=PROPOSAL_QUESTION.question[Language.EN],
        options=list(PROPOSAL_QUESTION.options[Language.EN]),
    )
    _, previous = _proposed_users()
    previous.open_questions = [confirm]
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(hypotheses=["The CRM stays"]),
        ),
        previous=previous,
        answers=[_chosen(confirm, PROPOSAL_QUESTION.options[Language.EN][0])],
    )
    assert _reasons(analysis)["hypotheses"] in PROPOSED_REASON.values()
    assert "users_actors" not in _reasons(analysis)


def _confirm_all() -> tuple[OpenQuestionItem, StageState]:
    confirm = OpenQuestionItem(
        id=gate_id("proposal", "users_actors"),
        question=PROPOSAL_QUESTION.question[Language.EN],
        options=list(PROPOSAL_QUESTION.options[Language.EN]),
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[confirm],
        extracted_fields=ProblemFields(users_actors=["Sales", "Ops"]),
        partial_fields={"users_actors": PROPOSED_REASON[Language.EN]},
    )
    return confirm, previous


@pytest.mark.parametrize("how", ["clicked", "typed"])
def test_confirming_every_proposal_keeps_each_value_as_it_was_shown(how: str):
    typed = how == "typed"
    confirm, previous = _confirm_all()
    option = PROPOSAL_QUESTION.options[Language.EN][0]
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Sales"]),
        ),
        previous=previous,
        user_text=option if typed else "",
        answers=[] if typed else [_chosen(confirm, option)],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True)["users_actors"] == ["Sales", "Ops"]
    assert "users_actors" not in _reasons(analysis)


def test_confirming_every_proposal_next_to_another_answer_on_it_keeps_that_answer():
    confirm, previous = _confirm_all()
    other = OpenQuestionItem(
        id="q-o",
        question="Who else uses it?",
        field="users_actors",
        options=["Support"],
    )
    previous.open_questions.append(other)
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Sales", "Ops", "Support"]),
        ),
        previous=previous,
        answers=[_chosen(confirm, PROPOSAL_QUESTION.options[Language.EN][0]), _chosen(other, "Support")],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True)["users_actors"] == [
        "Sales",
        "Ops",
        "Support",
    ]


def test_a_typed_confirmation_next_to_a_comment_keeps_what_the_comment_adds():
    _, previous = _confirm_all()
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Sales", "Ops", "Support"]),
        ),
        previous=previous,
        user_text=PROPOSAL_QUESTION.options[Language.EN][0],
        comment="Support uses it too.",
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True)["users_actors"] == [
        "Sales",
        "Ops",
        "Support",
    ]


def test_a_bare_confirmation_states_nothing_but_the_value_shown():
    confirm, previous = _confirm_all()
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Sales"]),
            facts=[FactItem(statement="users_actors: Sales", field="users_actors")],
        ),
        previous=previous,
        answers=[_chosen(confirm, PROPOSAL_QUESTION.options[Language.EN][0])],
    )
    assert "users_actors: Sales" not in {fact.statement for fact in analysis.facts}


def test_a_confirmation_that_also_settles_what_was_open_leaves_nothing_open():
    confirm, previous = _confirm_all()
    previous.partial_fields = {"users_actors": f"{PROPOSED_REASON[Language.EN]}: approver to name"}
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Sales", "Ops", "Legal"]),
        ),
        previous=previous,
        user_text="Legal validates each request.",
        answers=[_chosen(confirm, PROPOSAL_QUESTION.options[Language.EN][0])],
    )
    assert "users_actors" not in _reasons(analysis)


def test_choosing_the_proposed_text_leaves_open_what_was_still_open_on_it():
    scope = OpenQuestionItem(id="q-s", question="What is the problem?", field="problem_statement")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[scope],
        question_help=[_suggested(scope, "Quotes get lost.")],
        extracted_fields=ProblemFields(problem_statement="Quotes get lost."),
        partial_fields={"problem_statement": f"{PROPOSED_REASON[Language.EN]}: share of quotes to measure"},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(problem_statement="Quotes get lost."),
        ),
        previous=previous,
        answers=[_chosen(scope, "Quotes get lost.")],
    )
    assert _reasons(analysis)["problem_statement"] == "share of quotes to measure"


def test_confirming_every_proposal_next_to_a_rule_action_keeps_what_the_action_wrote():
    confirm = OpenQuestionItem(
        id=gate_id("proposal", "capabilities"),
        question=PROPOSAL_QUESTION.question[Language.EN],
        options=list(PROPOSAL_QUESTION.options[Language.EN]),
    )
    action = OpenQuestionItem(
        id=gate_id("mvp_capabilities", "scope"),
        question="Some MVP items are not in the capability list: should they become capabilities or leave the MVP?",
        field="mvp_scope",
        options=["Add them to the capabilities", "Remove them from the MVP"],
    )
    previous = StageState(
        stage=Stage.STAGE_2_USER_STORY_MAPPING,
        open_questions=[confirm, action],
        extracted_fields=StoryMapFields(capabilities=["Create a quote"], mvp_scope=["Export a quote"]),
        partial_fields={"capabilities": PROPOSED_REASON[Language.EN]},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=StoryMapFields(capabilities=["Create a quote", "Export a quote"]),
        ),
        previous=previous,
        answers=[
            _chosen(confirm, PROPOSAL_QUESTION.options[Language.EN][0]),
            _chosen(action, "Add them to the capabilities"),
        ],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True)["capabilities"] == [
        "Create a quote",
        "Export a quote",
    ]


def test_a_click_beside_a_confirmation_leaves_open_what_was_still_open_on_it():
    confirm, previous = _confirm_all()
    previous.partial_fields = {"users_actors": f"{PROPOSED_REASON[Language.EN]}: approver to name"}
    other = OpenQuestionItem(
        id="q-o",
        question="Who else uses it?",
        field="users_actors",
        options=["Support"],
    )
    previous.open_questions.append(other)
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Sales", "Ops", "Support"]),
        ),
        previous=previous,
        answers=[_chosen(confirm, PROPOSAL_QUESTION.options[Language.EN][0]), _chosen(other, "Support")],
    )
    assert _reasons(analysis)["users_actors"] == "approver to name"


def test_confirming_every_proposal_next_to_a_rule_action_keeps_another_proposal_as_shown():
    confirm = OpenQuestionItem(
        id=gate_id("proposal", "actors_personas"),
        question=PROPOSAL_QUESTION.question[Language.EN],
        options=list(PROPOSAL_QUESTION.options[Language.EN]),
    )
    action = OpenQuestionItem(
        id=gate_id("mvp_capabilities", "scope"),
        question="Some MVP items are not in the capability list: should they become capabilities or leave the MVP?",
        field="mvp_scope",
        options=["Add them to the capabilities", "Remove them from the MVP"],
    )
    previous = StageState(
        stage=Stage.STAGE_2_USER_STORY_MAPPING,
        open_questions=[confirm, action],
        extracted_fields=StoryMapFields(
            actors_personas=["Sales", "Ops"],
            capabilities=["Create a quote"],
            mvp_scope=["Export a quote"],
        ),
        partial_fields={"actors_personas": PROPOSED_REASON[Language.EN]},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=StoryMapFields(
                actors_personas=["Sales"],
                capabilities=["Create a quote", "Export a quote"],
            ),
        ),
        previous=previous,
        answers=[
            _chosen(confirm, PROPOSAL_QUESTION.options[Language.EN][0]),
            _chosen(action, "Add them to the capabilities"),
        ],
    )
    fields = analysis.extracted_fields.model_dump(exclude_none=True)
    assert fields["actors_personas"] == ["Sales", "Ops"]
    assert fields["capabilities"] == ["Create a quote", "Export a quote"]


def test_a_click_on_another_field_leaves_open_what_is_open_on_a_field_repeated_as_it_was():
    crm = OpenQuestionItem(id="q-c", question="What stays out?", field="non_goals", options=["Keep the CRM"])
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[crm],
        extracted_fields=ProblemFields(users_actors=["Sales", "Ops"]),
        partial_fields={"users_actors": "approver to name"},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Sales", "Ops"], non_goals=["Keep the CRM"]),
        ),
        previous=previous,
        answers=[_chosen(crm, "Keep the CRM")],
    )
    assert _reasons(analysis)["users_actors"] == "approver to name"


def _mvp_action() -> OpenQuestionItem:
    return OpenQuestionItem(
        id=gate_id("mvp_capabilities", "scope"),
        question="Some MVP items are not in the capability list: should they become capabilities or leave the MVP?",
        field="mvp_scope",
        options=["Add them to the capabilities", "Remove them from the MVP"],
    )


def test_a_rule_action_fills_no_field_beyond_its_rule():
    action = _mvp_action()
    previous = StageState(
        stage=Stage.STAGE_2_USER_STORY_MAPPING,
        open_questions=[action],
        extracted_fields=StoryMapFields(capabilities=["Create a quote"], mvp_scope=["Export a quote"]),
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=StoryMapFields(
                capabilities=["Create a quote", "Export a quote"],
                dependencies=["CRM integration"],
            ),
            facts=[FactItem(statement="dependencies: CRM integration", field="dependencies")],
        ),
        previous=previous,
        answers=[_chosen(action, "Add them to the capabilities")],
    )
    assert _reasons(analysis)["dependencies"] in PROPOSED_REASON.values()
    assert "dependencies" not in {fact.field for fact in analysis.facts}


def test_removing_items_from_the_mvp_beside_a_confirmation_keeps_the_capabilities_shown():
    confirm = OpenQuestionItem(
        id=gate_id("proposal", "capabilities"),
        question=PROPOSAL_QUESTION.question[Language.EN],
        options=list(PROPOSAL_QUESTION.options[Language.EN]),
    )
    action = _mvp_action()
    previous = StageState(
        stage=Stage.STAGE_2_USER_STORY_MAPPING,
        open_questions=[confirm, action],
        extracted_fields=StoryMapFields(
            capabilities=["Create a quote", "Send a quote"],
            mvp_scope=["Export a quote"],
        ),
        partial_fields={"capabilities": PROPOSED_REASON[Language.EN]},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=StoryMapFields(capabilities=["Create a quote"], mvp_scope=[]),
        ),
        previous=previous,
        answers=[
            _chosen(confirm, PROPOSAL_QUESTION.options[Language.EN][0]),
            _chosen(action, "Remove them from the MVP"),
        ],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True)["capabilities"] == [
        "Create a quote",
        "Send a quote",
    ]


def test_a_text_repeated_without_its_final_period_keeps_what_is_open_on_it():
    crm = OpenQuestionItem(id="q-c", question="What stays out?", field="non_goals", options=["Keep the CRM"])
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[crm],
        extracted_fields=ProblemFields(problem_statement="Quotes get lost."),
        partial_fields={"problem_statement": "share of quotes to measure"},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(problem_statement="Quotes get lost", non_goals=["Keep the CRM"]),
        ),
        previous=previous,
        answers=[_chosen(crm, "Keep the CRM")],
    )
    assert _reasons(analysis)["problem_statement"] == "share of quotes to measure"


def test_choosing_the_proposed_text_without_its_period_leaves_open_what_was_open_on_it():
    scope = OpenQuestionItem(id="q-s", question="What is the problem?", field="problem_statement")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[scope],
        question_help=[_suggested(scope, "Quotes get lost")],
        extracted_fields=ProblemFields(problem_statement="Quotes get lost."),
        partial_fields={"problem_statement": f"{PROPOSED_REASON[Language.EN]}: share of quotes to measure"},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(problem_statement="Quotes get lost"),
        ),
        previous=previous,
        answers=[_chosen(scope, "Quotes get lost")],
    )
    assert _reasons(analysis)["problem_statement"] == "share of quotes to measure"


def test_a_typed_confirmation_beside_a_click_settles_no_other_question():
    crm = OpenQuestionItem(id="q-c", question="What stays out?", field="non_goals", options=["Keep the CRM"])
    hosting = OpenQuestionItem(id="q-h", question="Where must quotes be hosted?", field="constraints")
    _, previous = _confirm_all()
    previous.open_questions = [crm, hosting]
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(non_goals=["Keep the CRM"]),
            resolved_question_ids=["q-h"],
        ),
        previous=previous,
        user_text=PROPOSAL_QUESTION.options[Language.EN][0],
        answers=[_chosen(crm, "Keep the CRM")],
    )
    assert "q-h" in [q.id for q in analysis.open_questions]


def test_removing_items_from_the_mvp_keeps_the_capabilities_as_they_were():
    action = _mvp_action()
    previous = StageState(
        stage=Stage.STAGE_2_USER_STORY_MAPPING,
        open_questions=[action],
        extracted_fields=StoryMapFields(
            capabilities=["Create a quote", "Send a quote"],
            mvp_scope=["Create a quote", "Export a quote"],
        ),
        facts=[
            FactItem(id="f-c", statement="capabilities: Create a quote; Send a quote", field="capabilities"),
        ],
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=StoryMapFields(capabilities=["Create a quote"], mvp_scope=["Create a quote"]),
            facts=[FactItem(statement="capabilities: Create a quote", field="capabilities")],
        ),
        previous=previous,
        answers=[_chosen(action, "Remove them from the MVP")],
    )
    fields = analysis.extracted_fields.model_dump(exclude_none=True)
    assert fields["capabilities"] == ["Create a quote", "Send a quote"]
    assert fields["mvp_scope"] == ["Create a quote"]
    assert [fact.statement for fact in analysis.facts if fact.field == "capabilities"] == [
        "capabilities: Create a quote; Send a quote",
    ]


@pytest.mark.parametrize("how", ["suggested", "older"])
def test_settling_a_conflict_states_what_it_settles(how: str):
    if how == "suggested":
        conflict, previous = _conflict(gate_id("contradictions", "Ops pay vs Sales pay"))
        previous.question_help = [_suggested(conflict, "Ops pay")]
        option = "Ops pay"
    else:
        conflict, previous = _conflict("gate:" + "c" * 31)
        option = "The most recent statement"
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(constraints=["Ops pay for the tool"]),
            facts=[FactItem(statement="constraints: Ops pay for the tool", field="constraints")],
        ),
        previous=previous,
        answers=[_chosen(conflict, option)],
    )
    assert "constraints" not in _reasons(analysis)
    assert "constraints" in {fact.field for fact in analysis.facts}


def test_a_typed_confirmation_with_a_blank_line_beside_a_click_confirms_every_proposal():
    crm = OpenQuestionItem(id="q-c", question="What stays out?", field="non_goals", options=["Keep the CRM"])
    _, previous = _confirm_all()
    previous.open_questions.append(crm)
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(non_goals=["Keep the CRM"]),
        ),
        previous=previous,
        user_text=f"{PROPOSAL_QUESTION.question[Language.EN]}\n\n{PROPOSAL_QUESTION.options[Language.EN][0]}",
        answers=[_chosen(crm, "Keep the CRM")],
    )
    assert "users_actors" not in _reasons(analysis)


def test_a_typed_confirmation_alone_confirms_only_the_proposals():
    _, previous = _confirm_all()
    previous.extracted_fields = ProblemFields(
        users_actors=["Sales", "Ops"],
        problem_statement="Quotes get lost.",
    )
    previous.partial_fields = {
        "users_actors": PROPOSED_REASON[Language.EN],
        "problem_statement": "share of quotes to measure",
    }
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            confirmed_fields=["users_actors", "problem_statement"],
        ),
        previous=previous,
        user_text=PROPOSAL_QUESTION.options[Language.EN][0],
    )
    assert _reasons(analysis) == {"problem_statement": "share of quotes to measure"}


def test_confirming_every_proposal_beside_a_conflict_choice_keeps_them_as_shown():
    confirm, previous = _confirm_all()
    # The conflict is about hosting, not about who uses the tool.
    conflict = OpenQuestionItem(
        id=gate_id("contradictions", "hosting"),
        question="These statements conflict: Quotes are hosted in the EU vs Quotes are hosted in the US. "
        "Which one is correct?",
    )
    previous.open_questions.append(conflict)
    previous.contradictions = ["Quotes are hosted in the EU vs Quotes are hosted in the US"]
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(
                users_actors=["Sales"],
                constraints=["Quotes are hosted in the US"],
            ),
        ),
        previous=previous,
        answers=[
            _chosen(confirm, PROPOSAL_QUESTION.options[Language.EN][0]),
            _chosen(conflict, "The most recent statement"),
        ],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True)["users_actors"] == ["Sales", "Ops"]


def test_removing_items_from_the_mvp_states_nothing_new_of_the_capabilities():
    action = _mvp_action()
    previous = StageState(
        stage=Stage.STAGE_2_USER_STORY_MAPPING,
        open_questions=[action],
        extracted_fields=StoryMapFields(
            capabilities=["Create a quote", "Send a quote"],
            mvp_scope=["Create a quote", "Export a quote"],
        ),
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=StoryMapFields(mvp_scope=["Create a quote"]),
            facts=[FactItem(statement="One can only create a quote", field="capabilities")],
        ),
        previous=previous,
        answers=[_chosen(action, "Remove them from the MVP")],
    )
    assert "One can only create a quote" not in {fact.statement for fact in analysis.facts}


def test_choosing_a_conflicting_statement_settles_the_proposed_text_it_changes():
    conflict = OpenQuestionItem(
        id=gate_id("contradictions", "transfer"),
        question="These statements conflict: Quotes vanish before the transfer vs Quotes vanish after the "
        "transfer. Which one is correct?",
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[conflict],
        question_help=[_suggested(conflict, "Quotes vanish after the transfer")],
        contradictions=["Quotes vanish before the transfer vs Quotes vanish after the transfer"],
        extracted_fields=ProblemFields(problem_statement="Quotes vanish before the transfer."),
        partial_fields={"problem_statement": PROPOSED_REASON[Language.EN]},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(problem_statement="Quotes vanish after the transfer."),
        ),
        previous=previous,
        answers=[_chosen(conflict, "Quotes vanish after the transfer")],
    )
    assert analysis.contradictions == []
    assert "problem_statement" not in _reasons(analysis)


def test_confirming_every_proposal_beside_the_conflict_choice_on_one_keeps_the_choice():
    confirm = OpenQuestionItem(
        id=gate_id("proposal", "problem_statement"),
        question=PROPOSAL_QUESTION.question[Language.EN],
        options=list(PROPOSAL_QUESTION.options[Language.EN]),
    )
    conflict = OpenQuestionItem(
        id=gate_id("contradictions", "transfer"),
        question="These statements conflict: Quotes vanish before the transfer vs Quotes vanish after the "
        "transfer. Which one is correct?",
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[confirm, conflict],
        question_help=[_suggested(conflict, "Quotes vanish after the transfer")],
        contradictions=["Quotes vanish before the transfer vs Quotes vanish after the transfer"],
        extracted_fields=ProblemFields(problem_statement="Quotes vanish before the transfer."),
        partial_fields={"problem_statement": PROPOSED_REASON[Language.EN]},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(problem_statement="Quotes vanish after the transfer."),
        ),
        previous=previous,
        answers=[
            _chosen(confirm, PROPOSAL_QUESTION.options[Language.EN][0]),
            _chosen(conflict, "Quotes vanish after the transfer"),
        ],
    )
    fields = analysis.extracted_fields.model_dump(exclude_none=True)
    assert fields["problem_statement"] == "Quotes vanish after the transfer."
    assert analysis.contradictions == []


def test_a_typed_confirmation_alone_settles_no_other_question():
    confirm, previous = _confirm_all()
    who = OpenQuestionItem(id="q-1", question="Who uses it?", field="users_actors")
    previous.open_questions = [confirm, who]
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            resolved_question_ids=["q-1"],
        ),
        previous=previous,
        user_text=PROPOSAL_QUESTION.options[Language.EN][0],
    )
    assert "q-1" in [q.id for q in analysis.open_questions]
    assert "q-1" not in {item.question_id for item in analysis.clarifications}


def test_a_typed_confirmation_beside_a_click_confirms_the_proposals_but_no_detail_left_open():
    confirm, previous = _confirm_all()
    scope = OpenQuestionItem(
        id="q-s",
        question="Is the problem as stated?",
        field="problem_statement",
        options=["Yes", "No"],
    )
    previous.open_questions = [confirm, scope]
    previous.extracted_fields = ProblemFields(
        users_actors=["Sales", "Ops"],
        problem_statement="Quotes get lost.",
    )
    previous.partial_fields = {
        "users_actors": PROPOSED_REASON[Language.EN],
        "problem_statement": "scope to confirm",
    }
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            confirmed_fields=["problem_statement"],
        ),
        previous=previous,
        user_text=PROPOSAL_QUESTION.options[Language.EN][0],
        answers=[_chosen(scope, "Yes")],
    )
    # The proposals are confirmed; the click answers its question, not the detail open on its field.
    assert _reasons(analysis) == {"problem_statement": "scope to confirm"}


def test_a_click_keeps_the_facts_of_a_text_repeated_without_its_period():
    who = OpenQuestionItem(id="q-1", question="Who uses it?", field="users_actors", options=["Ops"])
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[who],
        extracted_fields=ProblemFields(problem_statement="Quotes get lost."),
        facts=[
            FactItem(
                id="f-p",
                statement="Quotes get lost at the handoff to Sales",
                field="problem_statement",
            ),
        ],
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Ops"], problem_statement="Quotes get lost"),
        ),
        previous=previous,
        answers=[_chosen(who, "Ops")],
    )
    assert "f-p" in {fact.id for fact in analysis.facts}
    assert analysis.extracted_fields.model_dump(exclude_none=True)["problem_statement"] == "Quotes get lost."


def test_removing_items_from_the_mvp_drops_no_stored_fact_on_the_capabilities():
    action = _mvp_action()
    previous = StageState(
        stage=Stage.STAGE_2_USER_STORY_MAPPING,
        open_questions=[action],
        extracted_fields=StoryMapFields(capabilities=["Create a quote"], mvp_scope=["Export a quote"]),
        facts=[FactItem(id="f-c", statement="Quotes are created in the tool", field="capabilities")],
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=StoryMapFields(mvp_scope=[]),
            resolved_item_ids=["f-c"],
        ),
        previous=previous,
        answers=[_chosen(action, "Remove them from the MVP")],
    )
    assert "f-c" in {fact.id for fact in analysis.facts}


def _confirm_with_conflict(
    stage_fields: object,
    proposed: str,
    conflict_text: str,
    chosen: str,
    stage: Stage | None = None,
) -> tuple[list[ChosenAnswer], StageState]:
    confirm = OpenQuestionItem(
        id=gate_id("proposal", proposed),
        question=PROPOSAL_QUESTION.question[Language.EN],
        options=list(PROPOSAL_QUESTION.options[Language.EN]),
    )
    conflict = OpenQuestionItem(
        id=gate_id("contradictions", conflict_text),
        question=f"These statements conflict: {conflict_text}. Which one is correct?",
    )
    previous = StageState.model_validate({
        "stage": stage
        or (
            Stage.STAGE_3_EVENT_STORMING
            if isinstance(stage_fields, EventFields)
            else Stage.STAGE_1_PROBLEM_FRAMING
        ),
        "open_questions": [confirm, conflict],
        "question_help": [_suggested(conflict, chosen)],
        "contradictions": [conflict_text],
        "extracted_fields": stage_fields,
        "partial_fields": {proposed: PROPOSED_REASON[Language.EN]},
    })
    return [_chosen(confirm, PROPOSAL_QUESTION.options[Language.EN][0]), _chosen(conflict, chosen)], previous


def test_a_conflict_choice_on_a_yes_or_no_field_beside_a_confirmation_keeps_the_choice():
    answers, previous = _confirm_with_conflict(
        EventFields(event_storming_relevant=True),
        "event_storming_relevant",
        "Event storming is relevant vs Event storming is not relevant",
        "Event storming is not relevant",
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=EventFields(event_storming_relevant=False),
        ),
        previous=previous,
        answers=answers,
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True)["event_storming_relevant"] is False


def test_a_conflict_choice_that_drops_an_item_beside_a_confirmation_keeps_the_choice():
    answers, previous = _confirm_with_conflict(
        ProblemFields(users_actors=["Sales", "Ops"]),
        "users_actors",
        "Sales and Ops use the tool vs Only Ops uses the tool",
        "Only Ops uses the tool",
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Ops"]),
        ),
        previous=previous,
        answers=answers,
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True)["users_actors"] == ["Ops"]


def test_a_typed_confirmation_beside_a_help_request_settles_no_other_question():
    confirm, previous = _confirm_all()
    out = OpenQuestionItem(id="q-o", question="Which tool stays out?", field="non_goals")
    approver = OpenQuestionItem(id="q-a", question="Who approves the quote?", field="constraints")
    previous.open_questions = [confirm, out, approver]
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            resolved_question_ids=["q-a"],
        ),
        previous=previous,
        user_text=PROPOSAL_QUESTION.options[Language.EN][0],
        answers=[_chosen(out, SUGGEST_OPTION[Language.EN])],
    )
    assert "q-a" in [q.id for q in analysis.open_questions]


def test_a_click_never_rewrites_a_stored_fact_on_a_field_it_does_not_write():
    action = _mvp_action()
    previous = StageState(
        stage=Stage.STAGE_2_USER_STORY_MAPPING,
        open_questions=[action],
        extracted_fields=StoryMapFields(capabilities=["Create a quote"], mvp_scope=["Export a quote"]),
        facts=[FactItem(id="f-c", statement="Quotes are created in the tool", field="capabilities")],
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=StoryMapFields(mvp_scope=[]),
            facts=[FactItem(id="f-c", statement="Nothing is exported", field="mvp_scope")],
        ),
        previous=previous,
        answers=[_chosen(action, "Remove them from the MVP")],
    )
    assert {fact.id: fact.statement for fact in analysis.facts}["f-c"] == "Quotes are created in the tool"


def test_a_typed_confirmation_alone_is_kept_as_the_answer_to_its_question():
    confirm, previous = _confirm_all()
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        user_text=PROPOSAL_QUESTION.options[Language.EN][0],
    )
    assert [(item.question_id, item.answer) for item in analysis.clarifications] == [
        (confirm.id, PROPOSAL_QUESTION.options[Language.EN][0]),
    ]


def _risk(item_id: str, description: str) -> RiskField:
    return RiskField(
        id=item_id,
        category="Compliance",
        description=description,
        impact="High",
        probability="Low",
        mitigation="Review the hosting contract",
        action="Ask legal",
    )


def test_a_conflict_choice_that_resolves_a_structured_item_beside_a_confirmation_keeps_the_choice():
    answers, previous = _confirm_with_conflict(
        RiskFields(
            risks_by_category=[
                _risk("r-eu", "Quotes are hosted in the EU"),
                _risk("r-us", "Quotes are hosted in the US"),
            ],
        ),
        "risks_by_category",
        "Quotes are hosted in the EU vs Quotes are hosted in the US",
        "Quotes are hosted in the EU",
        stage=Stage.STAGE_5_RISK_STORMING,
    )
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message="", resolved_item_ids=["r-us"]),
        previous=previous,
        answers=answers,
    )
    risks = analysis.extracted_fields.model_dump()["risks_by_category"]
    assert [item["id"] for item in risks] == ["r-eu"]


def test_a_typed_confirmation_beside_a_change_request_confirms_nothing():
    confirm, previous = _confirm_all()
    options = PROPOSAL_QUESTION.options[Language.EN]
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            confirmed_fields=["users_actors"],
        ),
        previous=previous,
        user_text=options[0],
        answers=[_chosen(confirm, options[1])],
    )
    assert "users_actors" not in analysis.confirmed_fields
    assert is_proposed({item.field: item.reason for item in analysis.partial_fields}.get("users_actors"))


def test_a_conflict_choice_beside_a_confirmation_never_rewrites_a_fact_on_a_kept_proposal():
    answers, previous = _confirm_with_conflict(
        ProblemFields(users_actors=["Sales", "Ops"], constraints=["Quotes are hosted in the US"]),
        "users_actors",
        "Quotes are hosted in the EU vs Quotes are hosted in the US",
        "Quotes are hosted in the EU",
    )
    previous.facts = [FactItem(id="f-u", statement="Sales and Ops use the tool", field="users_actors")]
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(constraints=["Quotes are hosted in the EU"]),
            facts=[FactItem(id="f-u", statement="Quotes are hosted in the EU", field="constraints")],
        ),
        previous=previous,
        answers=answers,
    )
    assert {fact.id: fact.statement for fact in analysis.facts}["f-u"] == "Sales and Ops use the tool"


def test_the_proposal_question_copied_without_its_answer_confirms_nothing():
    confirm, previous = _confirm_all()
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            confirmed_fields=["users_actors"],
            resolved_question_ids=[confirm.id],
        ),
        previous=previous,
        user_text=PROPOSAL_QUESTION.question[Language.EN],
    )
    assert confirm.id not in [item.question_id for item in analysis.clarifications]
    assert confirm.id not in analysis.resolved_question_ids
    assert is_proposed({item.field: item.reason for item in analysis.partial_fields}.get("users_actors"))


def test_the_proposal_question_copied_alone_changes_nothing():
    confirm, previous = _confirm_all()
    signer = OpenQuestionItem(id="q-s", question="Who signs the quote?", field="constraints")
    previous.open_questions = [confirm, signer]
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Finance"]),
            resolved_question_ids=["q-s"],
        ),
        previous=previous,
        user_text=PROPOSAL_QUESTION.question[Language.EN],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True)["users_actors"] == ["Sales", "Ops"]
    assert "q-s" not in analysis.resolved_question_ids


def test_the_proposal_question_copied_beside_its_confirming_click_is_answered():
    confirm, previous = _confirm_all()
    option = PROPOSAL_QUESTION.options[Language.EN][0]
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        user_text=PROPOSAL_QUESTION.question[Language.EN],
        answers=[_chosen(confirm, option)],
    )
    assert (confirm.id, option) in [(item.question_id, item.answer) for item in analysis.clarifications]


def test_a_conflict_choice_beside_a_confirmation_adds_no_item_it_is_not_about():
    answers, previous = _confirm_with_conflict(
        RiskFields(
            risks_by_category=[
                _risk("r-us", "Quotes are hosted in the US"),
                _risk("r-ex", "Exports are incomplete"),
            ],
        ),
        "risks_by_category",
        "Quotes are hosted in the EU vs Quotes are hosted in the US",
        "Quotes are hosted in the EU",
        stage=Stage.STAGE_5_RISK_STORMING,
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=RiskFields(
                risks_by_category=[
                    _risk("r-us", "Quotes are hosted in the EU"),
                    _risk("r-dup", "Refunds are paid twice"),
                ],
            ),
        ),
        previous=previous,
        answers=answers,
    )
    risks = analysis.extracted_fields.model_dump()["risks_by_category"]
    assert [(item["id"], item["description"]) for item in risks] == [
        ("r-us", "Quotes are hosted in the EU"),
        ("r-ex", "Exports are incomplete"),
    ]


def test_a_conflict_choice_beside_a_confirmation_may_write_its_statement_on_an_item():
    answers, previous = _confirm_with_conflict(
        RiskFields(risks_by_category=[_risk("r-h", "The hosting region is still to be specified")]),
        "risks_by_category",
        "Quotes are hosted in the EU vs Quotes are hosted in the US",
        "Quotes are hosted in the EU",
        stage=Stage.STAGE_5_RISK_STORMING,
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=RiskFields(risks_by_category=[_risk("r-h", "Quotes are hosted in the EU")]),
        ),
        previous=previous,
        answers=answers,
    )
    [risk] = analysis.extracted_fields.model_dump()["risks_by_category"]
    assert risk["description"] == "Quotes are hosted in the EU"


def test_the_proposal_question_copied_alone_proposes_nothing():
    _, previous = _confirm_all()
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(constraints=["Answer within 24 hours"]),
        ),
        previous=previous,
        user_text=PROPOSAL_QUESTION.question[Language.EN],
    )
    assert "constraints" not in analysis.extracted_fields.model_dump(exclude_none=True)
    assert "constraints" not in {item.field for item in analysis.partial_fields}


def test_a_stored_copy_of_the_proposal_question_leaves_with_the_confirmation():
    confirm, previous = _confirm_all()
    copy = OpenQuestionItem(id="q-c", question=confirm.question, options=list(confirm.options))
    previous.open_questions = [confirm, copy]
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[_chosen(confirm, PROPOSAL_QUESTION.options[Language.EN][0])],
    )
    assert "q-c" not in [q.id for q in analysis.open_questions]


def test_a_conflict_choice_beside_a_confirmation_states_nothing_of_an_item_it_does_not_keep():
    answers, previous = _confirm_with_conflict(
        RiskFields(risks_by_category=[_risk("r-us", "Quotes are hosted in the US")]),
        "risks_by_category",
        "Quotes are hosted in the EU vs Quotes are hosted in the US",
        "Quotes are hosted in the EU",
        stage=Stage.STAGE_5_RISK_STORMING,
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=RiskFields(
                risks_by_category=[
                    _risk("r-us", "Quotes are hosted in the EU"),
                    _risk("r-dup", "Refunds are paid twice"),
                ],
            ),
            facts=[FactItem(id="f-d", statement="Refunds are paid twice", field="risks_by_category")],
        ),
        previous=previous,
        answers=answers,
    )
    assert "f-d" not in [fact.id for fact in analysis.facts]


def test_a_conflict_choice_blocked_by_a_shared_item_id_keeps_the_conflict_open():
    conflict = "Quotes are hosted in the EU vs Quotes are hosted in the US"
    answers, previous = _confirm_with_conflict(
        BacklogFields(
            mvp_user_stories=[BacklogItem(id="1", statement="Quotes are hosted in the US")],
            risk_spikes=[BacklogItem(id="1", statement="Try the PDF export")],
        ),
        "risk_spikes",
        conflict,
        "Quotes are hosted in the EU",
        stage=Stage.STAGE_6_BACKLOG_SYNTHESIS,
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=BacklogFields(
                mvp_user_stories=[BacklogItem(id="2", statement="Quotes are hosted in the EU")],
            ),
            resolved_item_ids=["1"],
        ),
        previous=previous,
        answers=answers,
    )
    assert conflict in analysis.contradictions


def test_the_proposal_question_copied_alone_states_and_asks_nothing():
    _, previous = _confirm_all()
    previous.facts = [FactItem(id="f-b", statement="The budget is 15k")]
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            facts=[FactItem(id="f-b", statement="The budget is 30k")],
            open_questions=[
                OpenQuestionItem(id="q-p", question="Who pays the invoice?", field="constraints"),
            ],
        ),
        previous=previous,
        user_text=PROPOSAL_QUESTION.question[Language.EN],
    )
    assert {fact.id: fact.statement for fact in analysis.facts}["f-b"] == "The budget is 15k"
    assert "q-p" not in [q.id for q in analysis.open_questions]


def test_a_reworded_copy_of_the_proposal_question_leaves_with_the_confirmation():
    confirm, previous = _confirm_all()
    copy = OpenQuestionItem(id="q-c", question="Can you confirm what was prepared?")
    previous.open_questions = [confirm, copy]
    previous.question_help = [
        QuestionHelp(asked=confirm.question, question=copy.question, options=[], question_id="q-c"),
    ]
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[_chosen(confirm, PROPOSAL_QUESTION.options[Language.EN][0])],
    )
    assert "q-c" not in [q.id for q in analysis.open_questions]


def _backlog_conflict() -> tuple[list[ChosenAnswer], StageState]:
    answers, previous = _confirm_with_conflict(
        BacklogFields(
            risk_spikes=[BacklogItem(id="1", statement="Try the PDF export")],
            cross_cutting_work=[
                BacklogItem(id="c-1", statement="Log every export"),
                BacklogItem(id="c-h", statement="Quotes are hosted in the US"),
            ],
        ),
        "risk_spikes",
        "Quotes are hosted in the EU vs Quotes are hosted in the US",
        "Quotes are hosted in the EU",
        stage=Stage.STAGE_6_BACKLOG_SYNTHESIS,
    )
    previous.partial_fields["cross_cutting_work"] = PROPOSED_REASON[Language.EN]
    return answers, previous


def test_a_conflict_choice_beside_a_confirmation_keeps_each_collection_by_its_own_ids():
    answers, previous = _backlog_conflict()
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=BacklogFields(
                cross_cutting_work=[BacklogItem(id="1", statement="Quotes are hosted in the EU")],
            ),
        ),
        previous=previous,
        answers=answers,
    )
    fields = analysis.extracted_fields.model_dump()
    assert [item["statement"] for item in fields["risk_spikes"]] == ["Try the PDF export"]


def test_a_conflict_choice_beside_a_confirmation_drops_a_fact_by_the_collection_it_is_on():
    answers, previous = _backlog_conflict()
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=BacklogFields(
                cross_cutting_work=[
                    BacklogItem(id="c-h", statement="Quotes are hosted in the EU"),
                    BacklogItem(id="c-2", statement="Try the PDF export"),
                ],
            ),
            facts=[FactItem(id="f-x", statement="Try the PDF export", field="cross_cutting_work")],
        ),
        previous=previous,
        answers=answers,
    )
    assert "f-x" not in [fact.id for fact in analysis.facts]


def test_the_proposal_question_copied_as_reworded_on_request_changes_nothing():
    confirm, previous = _confirm_all()
    previous.question_help = [
        QuestionHelp(
            asked=confirm.question,
            question="Are the proposals OK?",
            options=[],
            question_id=confirm.id,
        ),
    ]
    previous.summary = "Sales and Ops quote."
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="Finance quotes.",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Finance"]),
            confirmed_fields=["users_actors"],
        ),
        previous=previous,
        user_text="Are the proposals OK?",
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True)["users_actors"] == ["Sales", "Ops"]
    assert is_proposed({item.field: item.reason for item in analysis.partial_fields}.get("users_actors"))
    assert analysis.summary == "Sales and Ops quote."


def test_a_conflict_choice_keeps_a_fact_a_kept_item_still_states():
    answers, previous = _confirm_with_conflict(
        RiskFields(risks_by_category=[_risk("r-us", "Quotes are hosted in the US")]),
        "risks_by_category",
        "Quotes are hosted in the EU vs Quotes are hosted in the US",
        "Quotes are hosted in the EU",
        stage=Stage.STAGE_5_RISK_STORMING,
    )
    eu = _risk("r-us", "Quotes are hosted in the EU").model_copy(
        update={"mitigation": "Review the EU contract"},
    )
    vendor = _risk("r-v", "Vendor lock-in").model_copy(update={"mitigation": "Review the EU contract"})
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=RiskFields(risks_by_category=[eu, vendor]),
            facts=[FactItem(id="f-m", statement="Review the EU contract", field="risks_by_category")],
        ),
        previous=previous,
        answers=answers,
    )
    assert "f-m" in [fact.id for fact in analysis.facts]


def test_the_proposal_question_copied_alone_writes_no_partial_list():
    _, previous = _confirm_all()
    previous.extracted_fields = ProblemFields(users_actors=["Sales", "TBD"])
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Finance", "TBD"]),
        ),
        previous=previous,
        user_text=PROPOSAL_QUESTION.question[Language.EN],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True)["users_actors"] == ["Sales", "TBD"]


def test_the_analysis_may_not_ask_the_proposal_question_as_reworded_on_request():
    confirm, previous = _confirm_all()
    previous.question_help = [
        QuestionHelp(
            asked=confirm.question,
            question="Are the proposals OK?",
            options=[],
            question_id=confirm.id,
        ),
    ]
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            open_questions=[OpenQuestionItem(id="q-n", question="Are the proposals OK?")],
        ),
        previous=previous,
        user_text="Sales teams quote every day",
    )
    assert "Are the proposals OK?" not in [q.question for q in analysis.open_questions]


def test_a_click_on_another_question_of_a_field_keeps_what_is_still_open_on_it():
    metric = OpenQuestionItem(
        id="q-m",
        question="Which metric to display?",
        field="measurable_objectives",
        options=["Turnaround time", "Quote count"],
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[metric],
        extracted_fields=ProblemFields(measurable_objectives=["Quotes within 2 days"]),
        partial_fields={"measurable_objectives": "The peak-time target is unknown."},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(measurable_objectives=["Quotes within 2 days"]),
        ),
        previous=previous,
        answers=[_chosen(metric, "Turnaround time")],
    )
    reasons = {item.field: item.reason for item in analysis.partial_fields}
    assert reasons.get("measurable_objectives") == "The peak-time target is unknown."


def test_a_conflict_choice_drops_a_fact_only_a_resolved_item_stated():
    answers, previous = _confirm_with_conflict(
        RiskFields(
            risks_by_category=[
                _risk("r-us", "Quotes are hosted in the US").model_copy(
                    update={"mitigation": "Replicate the US database"},
                ),
            ],
        ),
        "risks_by_category",
        "Quotes are hosted in the EU vs Quotes are hosted in the US",
        "Quotes are hosted in the EU",
        stage=Stage.STAGE_5_RISK_STORMING,
    )
    vendor = _risk("r-v", "Vendor lock-in").model_copy(update={"mitigation": "Replicate the US database"})
    us = _risk("r-us", "Quotes are hosted in the US").model_copy(
        update={"mitigation": "Replicate the US database"},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=RiskFields(
                risks_by_category=[us, vendor],
            ),
            resolved_item_ids=["r-us"],
            facts=[FactItem(id="f-r", statement="Replicate the US database", field="risks_by_category")],
        ),
        previous=previous,
        answers=answers,
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True).get("risks_by_category") in (None, [])
    assert "f-r" not in [fact.id for fact in analysis.facts]


def test_another_question_worded_as_the_proposal_question_neither_confirms_nor_blocks():
    confirm, previous = _confirm_all()
    options = PROPOSAL_QUESTION.options[Language.EN]
    twin = OpenQuestionItem(id="q-m", question=confirm.question, options=list(options))
    previous.open_questions = [confirm, twin]
    clicked = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message="", open_questions=[twin]),
        previous=previous,
        answers=[_chosen(twin, options[0])],
    )
    assert is_proposed({item.field: item.reason for item in clicked.partial_fields}.get("users_actors"))
    # The analysis may not ask the proposal question itself.
    assert [q.id for q in clicked.open_questions].count("q-m") == 0
    typed = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        user_text=options[0],
        answers=[_chosen(twin, options[1])],
    )
    assert "users_actors" not in {item.field for item in typed.partial_fields}


def test_a_conflict_choice_beside_a_confirmation_drops_only_the_items_it_is_about():
    answers, previous = _confirm_with_conflict(
        RiskFields(
            risks_by_category=[
                _risk("r-eu", "Quotes are hosted in the EU"),
                _risk("r-us", "Quotes are hosted in the US"),
                _risk("r-ex", "Exports are incomplete"),
            ],
        ),
        "risks_by_category",
        "Quotes are hosted in the EU vs Quotes are hosted in the US",
        "Quotes are hosted in the EU",
        stage=Stage.STAGE_5_RISK_STORMING,
    )
    changed = _risk("r-ex", "Exports never fail")
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=RiskFields(risks_by_category=[changed]),
            resolved_item_ids=["r-us", "r-ex"],
        ),
        previous=previous,
        answers=answers,
    )
    risks = analysis.extracted_fields.model_dump()["risks_by_category"]
    assert [(item["id"], item["description"]) for item in risks] == [
        ("r-eu", "Quotes are hosted in the EU"),
        ("r-ex", "Exports are incomplete"),
    ]


def test_a_conflict_choice_beside_a_confirmation_settles_a_nested_acceptance_criterion():
    answers, previous = _confirm_with_conflict(
        BacklogFields(
            mvp_user_stories=[
                BacklogItem(
                    id="s-1",
                    statement="Approve a quote",
                    ears_criteria=["The quote is approved automatically"],
                ),
            ],
        ),
        "mvp_user_stories",
        "A manager approves the quote vs The quote is approved automatically",
        "A manager approves the quote",
        stage=Stage.STAGE_6_BACKLOG_SYNTHESIS,
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=BacklogFields(
                mvp_user_stories=[
                    BacklogItem(
                        id="s-1",
                        statement="Approve a quote",
                        ears_criteria=["A manager approves the quote"],
                    ),
                ],
            ),
        ),
        previous=previous,
        answers=answers,
    )
    [story] = analysis.extracted_fields.model_dump()["mvp_user_stories"]
    assert story["ears_criteria"] == ["A manager approves the quote"]


def test_a_typed_confirmation_beside_another_click_is_kept_as_the_answer_to_its_question():
    confirm, previous = _confirm_all()
    out = OpenQuestionItem(id="q-o", question="Which tool stays out?", field="non_goals")
    previous.open_questions = [confirm, out]
    option = PROPOSAL_QUESTION.options[Language.EN][0]
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        user_text=option,
        answers=[_chosen(out, "The CRM")],
    )
    assert (confirm.id, option) in [(item.question_id, item.answer) for item in analysis.clarifications]


def test_confirming_a_proposal_leaves_open_what_was_still_open_on_it():
    confirm, previous = _confirm_all()
    previous.partial_fields = {"users_actors": f"{PROPOSED_REASON[Language.EN]}: approver to name"}
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[_chosen(confirm, PROPOSAL_QUESTION.options[Language.EN][0])],
    )
    assert _reasons(analysis)["users_actors"] == "approver to name"


def test_confirming_every_proposal_from_an_older_question_only_proposes_an_unanswered_field():
    confirm = OpenQuestionItem(
        id="gate:" + "a" * 31,
        question=PROPOSAL_QUESTION.question[Language.EN],
        options=list(PROPOSAL_QUESTION.options[Language.EN]),
    )
    _, previous = _proposed_users()
    previous.open_questions = [confirm]
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(hypotheses=["The CRM stays"]),
        ),
        previous=previous,
        answers=[_chosen(confirm, PROPOSAL_QUESTION.options[Language.EN][0])],
    )
    assert _reasons(analysis)["hypotheses"] in PROPOSED_REASON.values()
    assert "users_actors" not in _reasons(analysis)


def test_a_suggested_answer_that_leaves_the_proposed_text_as_it_was_keeps_it_to_confirm():
    scope = OpenQuestionItem(id="q-s", question="Does it cover renewals too?", field="problem_statement")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[scope],
        question_help=[_suggested(scope, "Only new quotes")],
        extracted_fields=ProblemFields(problem_statement="Sales retype new quotes."),
        partial_fields={"problem_statement": PROPOSED_REASON[Language.EN]},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(problem_statement="Sales retype new quotes."),
        ),
        previous=previous,
        answers=[_chosen(scope, "Only new quotes")],
    )
    assert _reasons(analysis)["problem_statement"] == PROPOSED_REASON[Language.EN]


def test_text_back_without_its_final_period_settles_no_proposal():
    scope = OpenQuestionItem(id="q-s", question="Does it cover renewals too?", field="problem_statement")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[scope],
        question_help=[_suggested(scope, "Only new quotes")],
        extracted_fields=ProblemFields(problem_statement="Sales retype new quotes."),
        partial_fields={"problem_statement": PROPOSED_REASON[Language.EN]},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(problem_statement="Sales retype new quotes"),
        ),
        previous=previous,
        answers=[_chosen(scope, "Only new quotes")],
    )
    assert _reasons(analysis)["problem_statement"] == PROPOSED_REASON[Language.EN]


def test_an_answer_beyond_the_field_of_its_question_is_kept_to_confirm():
    pilot = OpenQuestionItem(
        id="q-x",
        question="Who runs it, and where must data stay?",
        field="users_actors",
    )
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, open_questions=[pilot])
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Ops"], constraints=["Data stays in France"]),
        ),
        previous=previous,
        answers=[_chosen(pilot, "Ops runs it and data stays in France")],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True)["constraints"] == ["Data stays in France"]
    assert _reasons(analysis)["constraints"] in PROPOSED_REASON.values()


def test_a_suggested_answer_to_a_rule_question_fills_no_other_field():
    figures = OpenQuestionItem(
        id=gate_id("measurable_objectives", "objectives"),
        question="Which figure or target value makes each objective measurable?",
        field="measurable_objectives",
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[figures],
        question_help=[_suggested(figures, "Halve the quote time")],
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(
                measurable_objectives=["Halve the quote time"],
                initial_risks=["Sales ignore the tool"],
            ),
            facts=[FactItem(statement="initial_risks: Sales ignore the tool", field="initial_risks")],
        ),
        previous=previous,
        answers=[_chosen(figures, "Halve the quote time")],
    )
    assert _reasons(analysis)["initial_risks"] in PROPOSED_REASON.values()
    assert "initial_risks" not in {fact.field for fact in analysis.facts}


def test_a_field_a_click_fills_unasked_stays_a_proposal_with_the_reason_the_model_gave_it():
    who, previous = _proposed_users()
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Ops"], constraints=["Keep data for a while"]),
            partial_fields=[PartialField(field="constraints", reason="retention duration to set")],
        ),
        previous=previous,
        answers=[_chosen(who, "Ops")],
    )
    assert _reasons(analysis)["constraints"] == f"{PROPOSED}: retention duration to set"


def test_an_optional_field_a_click_fills_unasked_keeps_its_stage_open():
    relevant = OpenQuestionItem(
        id="q-e",
        question="Is event storming relevant here?",
        field="event_storming_relevant",
        options=["Yes", "No"],
    )
    previous = StageState(stage=Stage.STAGE_3_EVENT_STORMING, open_questions=[relevant])
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=EventFields(event_storming_relevant=True, commands=["Approve the quote"]),
            partial_fields=[PartialField(field="commands", reason="approver to set")],
        ),
        previous=previous,
        answers=[_chosen(relevant, "Yes")],
    )
    result = apply_stage_rules({
        "session_id": "s",
        "current_stage": previous.stage.value,
        "user_message": TODAY,
        "session_state": {},
        "analysis": analysis.model_dump(mode="json"),
    })
    validation = StageValidationResult.model_validate(result["validation"])
    assert not next(item for item in validation.readiness if item.id == "field:commands").passed


def test_an_answer_to_a_question_on_several_fields_fills_them():
    pilot = OpenQuestionItem(id="q-x", question="Who runs the pilot, and where is its data hosted?")
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, open_questions=[pilot])
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Ops"], constraints=["EU hosting only"]),
        ),
        previous=previous,
        answers=[_chosen(pilot, "Ops, EU hosting only")],
    )
    fields = analysis.extracted_fields.model_dump(exclude_none=True)
    assert fields["users_actors"] == ["Ops"]
    assert fields["constraints"] == ["EU hosting only"]


def test_a_suggested_answer_the_model_rewords_still_replaces_the_proposed_text():
    what = OpenQuestionItem(id="q-p", question="What is the problem?", field="problem_statement")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[what],
        question_help=[_suggested(what, "Quotes get lost")],
        extracted_fields=ProblemFields(problem_statement="Leads wait."),
        partial_fields={"problem_statement": PROPOSED_REASON[Language.EN]},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(problem_statement="The team loses track of quotes"),
        ),
        previous=previous,
        answers=[_chosen(what, "Quotes get lost")],
    )
    assert "problem_statement" not in _reasons(analysis)


def test_a_comment_and_typed_text_beside_a_click_both_answer():
    who, _, previous = _users_questions()
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            resolved_question_ids=["q-2"],
        ),
        previous=previous,
        user_text="Keep an audit log.",
        answers=[_chosen(who, "Ops")],
        comment="Legal validates every request.",
    )
    [answer] = [item.answer for item in analysis.clarifications if item.question_id == "q-2"]
    assert "Legal validates every request." in answer


def test_the_fact_on_a_whole_collection_follows_an_item_a_turn_adds():
    plan = {**RISK, "id": "risk-1"}
    launch = {**RISK, "id": "risk-2", "description": "Outage"}
    summary = f"risks_by_category: {format_field_value([plan])}"
    previous = StageState(
        stage=Stage.STAGE_5_RISK_STORMING,
        extracted_fields=RiskFields.model_validate({"risks_by_category": [plan]}),
        facts=[FactItem(statement=summary, field="risks_by_category")],
    )
    merged = merge_analysis(
        previous=previous,
        patch=AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=RiskFields.model_validate({"risks_by_category": [launch]}),
        ),
    )
    assert [fact.statement for fact in merged.facts] == [
        f"risks_by_category: {format_field_value([plan, launch])}",
    ]


def test_choosing_the_proposed_text_among_suggested_answers_settles_it():
    what = OpenQuestionItem(id="q-p", question="Which problem should we keep?", field="problem_statement")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[what],
        question_help=[_suggested(what, "Leads wait.", "Quotes get lost")],
        extracted_fields=ProblemFields(problem_statement="Leads wait."),
        partial_fields={"problem_statement": PROPOSED_REASON[Language.EN]},
    )
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[_chosen(what, "Leads wait.")],
    )
    assert "problem_statement" not in _reasons(analysis)


def test_a_suggested_answer_the_model_writes_without_its_final_period_still_replaces_the_proposal():
    what = OpenQuestionItem(id="q-p", question="What is the problem?", field="problem_statement")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[what],
        question_help=[_suggested(what, "Quotes get lost.")],
        extracted_fields=ProblemFields(problem_statement="Leads wait."),
        partial_fields={"problem_statement": PROPOSED_REASON[Language.EN]},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(problem_statement="Quotes get lost"),
        ),
        previous=previous,
        answers=[_chosen(what, "Quotes get lost.")],
    )
    assert "problem_statement" not in _reasons(analysis)


def test_no_to_a_proposal_copied_into_its_field_leaves_it_to_confirm():
    confirm = OpenQuestionItem(
        id="q-9",
        question="Is the problem that leads wait?",
        field="problem_statement",
        options=["Yes", "No"],
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[confirm],
        extracted_fields=ProblemFields(problem_statement="Leads wait."),
        partial_fields={"problem_statement": PROPOSED_REASON[Language.EN]},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(problem_statement="No"),
        ),
        previous=previous,
        answers=[_chosen(confirm, "No")],
    )
    assert _reasons(analysis)["problem_statement"] == PROPOSED_REASON[Language.EN]


def test_a_click_alone_never_asks_again_a_question_whose_field_only_its_help_knows():
    what = OpenQuestionItem(id="q-p", question="What is the problem?", field="problem_statement")
    approves = OpenQuestionItem(id="q-3", question="Who approves requests?")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[what, approves],
        question_help=[_suggested(approves, "Legal").model_copy(update={"field": "users_actors"})],
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            open_questions=[OpenQuestionItem(question="Who approves requests?", field="users_actors")],
        ),
        previous=previous,
        answers=[_chosen(what, "Leads wait")],
    )
    assert [q.id for q in analysis.open_questions] == ["q-3"]


def test_a_click_confirming_the_value_of_its_own_field_confirms_it():
    confirm = OpenQuestionItem(
        id="q-9",
        question="Is the problem that leads wait?",
        field="problem_statement",
        options=["Yes", "No"],
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[confirm],
        extracted_fields=ProblemFields(problem_statement="Leads wait."),
        partial_fields={"problem_statement": PROPOSED_REASON[Language.EN]},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            confirmed_fields=["problem_statement", "users_actors"],
        ),
        previous=previous,
        answers=[_chosen(confirm, "Yes")],
    )
    assert "problem_statement" not in {item.field for item in analysis.partial_fields}


def test_a_click_alone_drops_a_question_asked_again_on_its_field_only():
    who, validates, previous = _users_questions()
    previous.question_help = [
        *previous.question_help,
        QuestionHelp(
            question_id=validates.id,
            asked="Which people approve each request?",
            question=validates.question,
            options=[SIMPLER_OPTION[Language.EN]],
            field="users_actors",
        ),
    ]
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            open_questions=[
                # The first wording of the question, under a new id: a repeat.
                OpenQuestionItem(question="Which people approve each request?", field="users_actors"),
                # The same words on another field ask something else.
                OpenQuestionItem(question="Who validates?", field="constraints"),
            ],
        ),
        previous=previous,
        answers=[_chosen(who, "Ops")],
    )
    assert sorted((q.field, q.question) for q in analysis.open_questions) == [
        ("constraints", "Who validates?"),
        ("users_actors", "Who validates?"),
    ]


def test_text_beside_a_click_whose_field_comes_from_its_help_answers_the_other_question():
    who = OpenQuestionItem(id="q-1", question="Who uses it?")
    validates = OpenQuestionItem(id="q-2", question="Who validates?", field="users_actors")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[who, validates],
        question_help=[_suggested(who, "Ops", "Sales").model_copy(update={"field": "users_actors"})],
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Ops"]),
            resolved_question_ids=["q-2"],
        ),
        previous=previous,
        user_text="Legal validates every request.",
        answers=[_chosen(who, "Ops")],
    )
    assert {(item.question_id, item.answer) for item in analysis.clarifications} == {
        ("q-1", "Ops"),
        ("q-2", "Legal validates every request."),
    }


def test_a_click_alone_leaves_the_conflict_for_the_challenge_too(mocker: MockerFixture) -> None:
    question = OpenQuestionItem(id="q-1", question="Who uses it?", field="users_actors")
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    llm.challenge = mocker.AsyncMock(return_value=AssistantAnalysis(summary="", assistant_message=""))
    node = make_challenge_node(llm)

    async def run() -> dict[str, object]:
        return await node({
            "session_id": "s",
            "current_stage": Stage.STAGE_0_PITCH.value,
            "user_message": "",
            "typed_text": "",
            "answers": [_chosen(question, "Ops").model_dump(mode="json")],
            "session_state": BrainstormSessionState(session_id="s").model_dump(mode="json"),
            "analysis": AssistantAnalysis(
                summary="",
                assistant_message="",
                contradictions=["Ops pay vs Sales pay"],
            ).model_dump(mode="json"),
        })

    update = asyncio.run(run())
    assert AssistantAnalysis.model_validate(update["analysis"]).contradictions == ["Ops pay vs Sales pay"]


def test_a_question_typed_text_settles_on_the_clicked_field_is_answered_by_the_text():
    who, _, previous = _users_questions()
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            # The model read the clicked option in the message and set it in the field.
            extracted_fields=ProblemFields(users_actors=["Ops"]),
            resolved_question_ids=["q-2"],
        ),
        previous=previous,
        user_text="Legal validates every request.",
        answers=[_chosen(who, "Ops")],
    )
    assert {(item.question_id, item.answer) for item in analysis.clarifications} == {
        ("q-1", "Ops"),
        ("q-2", "Legal validates every request."),
    }


def test_an_action_option_of_a_question_fills_no_field():
    scope = OpenQuestionItem(
        id="q-1",
        question="These stories are not capabilities yet.",
        field="mvp_scope",
        options=["Add them to the capabilities", "Drop them from the scope"],
    )
    previous = StageState(stage=Stage.STAGE_2_USER_STORY_MAPPING, open_questions=[scope])
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[_chosen(scope, "Add them to the capabilities")],
    )
    assert analysis.extracted_fields == StoryMapFields()


def test_an_answer_to_a_closed_question_resolves_nothing():
    who = OpenQuestionItem(id="q-1", question="Who uses it?")
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, open_questions=[who])
    gone = OpenQuestionItem(id="q-9", question="Which goal?")
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[_chosen(gone, "More leads")],
    )
    assert analysis.clarifications == []
    assert [item.id for item in analysis.open_questions] == ["q-1"]


def _help(
    open_questions: list[OpenQuestionItem],
    answers: list[ChosenAnswer],
    *,
    kept: list[QuestionHelp] | None = None,
    language: str = "Je réponds en français.",
    others: list[StageState] | None = None,
) -> dict[str, Any]:
    """Run the help node on the open questions a turn left.

    Args:
        open_questions (list[OpenQuestionItem]): Open questions after the stage rules.
        answers (list[ChosenAnswer]): Options the user chose.
        kept (list[QuestionHelp] | None): Help kept from earlier turns.
        language (str): Text deciding the session language.
        others (list[StageState] | None): States of the other stages.

    Returns:
        dict[str, Any]: Node update.
    """
    stage = Stage.STAGE_1_PROBLEM_FRAMING
    session = BrainstormSessionState(
        session_id="s",
        current_stage=stage,
        stage_states={
            **{item.stage.value: item for item in others or []},
            stage.value: StageState(stage=stage, question_help=kept or []),
        },
        transcript=[{"role": "user", "content": language}],
    )
    analysis = AssistantAnalysis(
        stage=stage,
        summary="",
        assistant_message="",
        open_questions=open_questions,
    )
    llm = FakeBrainstormLLM(prompt_loader=PromptLoader())

    async def run() -> dict[str, Any]:
        return await make_help_node(llm)({
            "session_id": "s",
            "session_state": session.model_dump(mode="json"),
            "current_stage": stage.value,
            "user_message": language,
            "user_text": language,
            "answers": [item.model_dump(mode="json") for item in answers],
            "analysis": analysis.model_dump(mode="json"),
        })

    return asyncio.run(run())


def _questions(update: dict[str, Any]) -> list[OpenQuestionItem]:
    """Read the open questions of a help node update.

    Args:
        update (dict[str, Any]): Node update.

    Returns:
        list[OpenQuestionItem]: Open questions.
    """
    return AssistantAnalysis.model_validate(update["analysis"]).open_questions


def test_suggesting_answers_offers_candidates_instead_of_the_help_options():
    question = OpenQuestionItem(
        id="gate:1",
        question="Qui utilise le produit ?",
        options=[SUGGEST_OPTION[Language.FR], SIMPLER_OPTION[Language.FR]],
    )
    update = _help([question], [_chosen(question, SUGGEST_OPTION[Language.FR])])
    [helped] = _questions(update)
    assert helped.question == "Qui utilise le produit ?"
    assert helped.options == [
        "Réponse proposée 1",
        "Réponse proposée 2",
        "Réponse proposée 3",
        SIMPLER_OPTION[Language.FR],
    ]
    assert helped.recommended_option is None
    assert [item["asked"] for item in update["question_help"]] == ["Qui utilise le produit ?"]
    # Only the candidates are answers to the question: a click on one fills its field.
    assert update["question_help"][0]["suggested"] == [
        "Réponse proposée 1",
        "Réponse proposée 2",
        "Réponse proposée 3",
    ]


def test_a_simpler_question_rewrites_the_wording_and_keeps_the_options():
    question = OpenQuestionItem(
        id="gate:1",
        question="Who uses it?",
        options=["Sales", "Support"],
        recommended_option="Sales",
    )
    update = _help(
        [question],
        [_chosen(question, SIMPLER_OPTION[Language.EN])],
        language="I answer in English.",
    )
    [helped] = _questions(update)
    assert helped.question == "Simply put: Who uses it?"
    assert (helped.options, helped.recommended_option) == (["Sales", "Support"], "Sales")


def test_help_follows_a_gate_question_rebuilt_with_a_new_id_and_is_dropped_once_answered():
    kept = [
        QuestionHelp(
            asked="Who uses it?",
            question="Simply put: Who uses it?",
            options=["Sales", "Support"],
        ),
    ]
    rebuilt = OpenQuestionItem(id="gate:2", question="Who uses it?", options=["A", "B"])
    update = _help([rebuilt], [], kept=kept)
    [helped] = _questions(update)
    assert (helped.id, helped.question, helped.options) == (
        "gate:2",
        "Simply put: Who uses it?",
        ["Sales", "Support"],
    )
    assert _help([], [], kept=kept)["question_help"] == []


def test_a_second_rewrite_replaces_the_first_and_keeps_the_help():
    kept = [QuestionHelp(asked="Who uses it?", question="Simply put: Who uses it?", options=["A", "B"])]
    # A model question keeps its id and carries the first rewrite.
    shown = OpenQuestionItem(id="q-1", question="Simply put: Who uses it?", options=["A", "B"])
    again = ChosenAnswer(
        question_id="q-1",
        question=shown.question,
        asked="Who uses it?",
        option=SIMPLER_OPTION[Language.EN],
        kind=AnswerKind.SIMPLER,
    )
    update = _help([shown], [again], kept=kept, language="I answer in English.")
    [helped] = _questions(update)
    second = "Simply put: Simply put: Who uses it?"
    assert (helped.question, helped.options) == (second, ["A", "B"])
    assert [(item["asked"], item["question"]) for item in update["question_help"]] == [
        ("Who uses it?", second),
    ]


def test_help_follows_a_question_the_model_reworded_for_the_same_field():
    asked = OpenQuestionItem(id="q-1", question="Who uses it?", field="users_actors")
    reworded = OpenQuestionItem(
        id="gate:3",
        question="Who are the users?",
        options=["A", "B"],
        field="users_actors",
    )
    update = _help([reworded], [_chosen(asked, SIMPLER_OPTION[Language.EN])], language="I answer in English.")
    [helped] = _questions(update)
    assert (helped.id, helped.question, helped.options) == ("gate:3", "Simply put: Who uses it?", ["A", "B"])
    assert [item["asked"] for item in update["question_help"]] == ["Who uses it?"]


def test_help_after_a_reopening_sees_only_the_stages_before(mocker: MockerFixture) -> None:
    # Stage 1 was reopened: the user stories of stage 2 rest on answers that may change.
    question = OpenQuestionItem(id="gate:1", question="Who uses it?")
    spy = mocker.spy(FakeBrainstormLLM, "help_questions")
    _help(
        [question],
        [_chosen(question, SUGGEST_OPTION[Language.EN])],
        others=[
            StageState(stage=Stage.STAGE_0_PITCH, summary="A CRM for field sales teams"),
            StageState(stage=Stage.STAGE_2_USER_STORY_MAPPING, summary="Old users", stale=True),
            StageState(stage=Stage.STAGE_3_EVENT_STORMING, summary="Old events"),
        ],
    )
    assert set(spy.call_args.kwargs["previous_stages"]) == {Stage.STAGE_0_PITCH.value}


def test_help_asked_in_a_turn_that_changes_what_its_rule_was_checked_on_is_given():
    # The user fills in the users while asking for suggestions on the objectives rule.
    clicked = OpenQuestionItem(id=gate_id("measurable_objectives", "before"), question="Which figure?")
    now = OpenQuestionItem(id=gate_id("measurable_objectives", "after"), question="Which figure?")
    update = _help([now], [_chosen(clicked, SUGGEST_OPTION[Language.FR])])
    [helped] = _questions(update)
    assert helped.options[0] == "Réponse proposée 1"
    assert [item["question_id"] for item in update["question_help"]] == [now.id]


def test_help_on_a_conflict_replaced_in_its_turn_is_prepared_for_the_new_one():
    # The user's text settles one conflict and raises another while asking for a simpler question.
    clicked = OpenQuestionItem(
        id=gate_id("contradictions", "couriers"),
        question="Couriers: staff or freelance?",
    )
    now = OpenQuestionItem(id=gate_id("contradictions", "delay"), question="Delivery: 24 h or 48 h?")
    update = _help([now], [_chosen(clicked, SIMPLER_OPTION[Language.EN])], language="I answer in English.")
    [helped] = _questions(update)
    assert helped.question == "Simply put: Delivery: 24 h or 48 h?"
    assert [item["asked"] for item in update["question_help"]] == ["Delivery: 24 h or 48 h?"]


def test_help_on_a_question_that_left_is_not_requested(mocker: MockerFixture) -> None:
    gone = OpenQuestionItem(id="gate:1", question="Who uses it?")
    spy = mocker.spy(FakeBrainstormLLM, "help_questions")
    update = _help([], [_chosen(gone, SUGGEST_OPTION[Language.EN])])
    assert update["question_help"] == []
    spy.assert_not_called()


def test_an_item_updated_into_a_duplicate_keeps_its_update():
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        assumptions=[
            AssumptionItem(id="a-1", statement="Teams pay", to_confirm=True),
            AssumptionItem(id="a-2", statement="Shops pay", to_confirm=True),
        ],
    )
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        assumptions=[AssumptionItem(id="a-2", statement="Teams pay", to_confirm=False)],
    )
    merged = merge_analysis(previous=previous, patch=patch)
    assert [(item.id, item.to_confirm) for item in merged.assumptions] == [("a-2", False)]


def test_a_repeated_item_does_not_hide_a_real_update_with_its_text():
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        assumptions=[
            AssumptionItem(id="a-1", statement="Teams pay", to_confirm=True),
            AssumptionItem(id="a-2", statement="Shops pay", to_confirm=True),
        ],
    )
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        assumptions=[
            AssumptionItem(id="a-1", statement="Teams pay", to_confirm=True),
            AssumptionItem(id="a-2", statement="Teams pay", to_confirm=False),
        ],
    )
    merged = merge_analysis(previous=previous, patch=patch)
    assert [(item.id, item.to_confirm) for item in merged.assumptions] == [("a-2", False)]


def test_help_goes_to_the_question_clicked_when_two_share_a_wording():
    first = OpenQuestionItem(id="q-1", question="Who decides?", options=["A", "B"], field="stakeholders")
    second = OpenQuestionItem(id="q-2", question="Who decides?", options=["C", "D"], field="constraints")
    update = _help(
        [first, second],
        [_chosen(second, SIMPLER_OPTION[Language.EN])],
        language="I answer in English.",
    )
    assert [(item.id, item.question) for item in _questions(update)] == [
        ("q-1", "Who decides?"),
        ("q-2", "Simply put: Who decides?"),
    ]
    assert [item["field"] for item in update["question_help"]] == ["constraints"]


def test_help_given_last_is_shown_first_even_after_three_others():
    questions = [OpenQuestionItem(id=f"q-{n}", question=f"Q{n}?", options=["A", "B"]) for n in range(4)]
    kept = [QuestionHelp(asked=f"Q{n}?", question=f"Simply put: Q{n}?", options=["A", "B"]) for n in range(3)]
    update = _help(
        questions,
        [_chosen(questions[3], SIMPLER_OPTION[Language.EN])],
        kept=kept,
        language="In English.",
    )
    assert [item["asked"] for item in update["question_help"]] == ["Q3?", "Q0?", "Q1?", "Q2?"]
    analysis = AssistantAnalysis.model_validate(update["analysis"])
    output = decide_transition({
        "session_id": "s",
        "current_stage": Stage.STAGE_1_PROBLEM_FRAMING.value,
        "user_message": "",
        "typed_text": "",
        "answers": [],
        "session_state": {},
        "analysis": analysis.model_dump(mode="json"),
        "question_help": update["question_help"],
        "markdown": "",
        "validation": {"coverage": {}, "readiness": []},
    })["assistant_output"]
    shown = AssistantTurnOutput.model_validate(output).open_questions
    assert [item.id for item in shown] == ["q-3", "q-0", "q-1"]


def test_help_goes_to_the_question_clicked_and_not_to_an_earlier_one_worded_alike():
    first = OpenQuestionItem(id="q-1", question="Who decides?", options=["A", "B"])
    second = OpenQuestionItem(id="q-2", question="Who decides?", options=["C", "D"], field="constraints")
    update = _help([first, second], [_chosen(second, SIMPLER_OPTION[Language.EN])], language="In English.")
    assert [(item.id, item.question, item.options) for item in _questions(update)] == [
        ("q-1", "Who decides?", ["A", "B"]),
        ("q-2", "Simply put: Who decides?", ["C", "D"]),
    ]
    assert [item["question_id"] for item in update["question_help"]] == ["q-2"]


def test_a_rewrite_keeps_the_options_of_its_own_question_beside_a_twin():
    first = OpenQuestionItem(id="q-1", question="Who decides?", options=["A", "B"], field="budget")
    second = OpenQuestionItem(id="q-2", question="Who decides?", options=["C", "D"], field="budget")
    kept = [
        QuestionHelp(
            asked="Who decides?",
            question="Who decides?",
            options=["C", "D"],
            field="budget",
            question_id="q-2",
        ),
        QuestionHelp(
            asked="Who decides?",
            question="Who decides?",
            options=["A", "B"],
            field="budget",
            question_id="q-1",
        ),
    ]
    update = _help(
        [first, second],
        [_chosen(first, SIMPLER_OPTION[Language.EN])],
        kept=kept,
        language="In English.",
    )
    assert [(item.id, item.question, item.options) for item in _questions(update)] == [
        ("q-1", "Simply put: Who decides?", ["A", "B"]),
        ("q-2", "Who decides?", ["C", "D"]),
    ]
    assert [item["question_id"] for item in update["question_help"]] == ["q-1", "q-2"]


def test_the_help_of_an_answered_question_does_not_move_to_another_of_its_field():
    support = OpenQuestionItem(
        id="q-1",
        question="Who runs support?",
        options=["Operations"],
        field="constraints",
    )
    budget = OpenQuestionItem(
        id="q-2",
        question="Which hosting budget?",
        options=["Low", "High"],
        field="constraints",
    )
    kept = [
        QuestionHelp(
            asked="Who runs support?",
            question="Who runs support?",
            options=["Operations", "Vendor"],
            field="constraints",
            question_id="q-1",
        ),
    ]
    update = _help([budget], [_chosen(support, "Operations")], kept=kept, language="In English.")
    assert [(item.question, item.options) for item in _questions(update)] == [
        ("Which hosting budget?", ["Low", "High"]),
    ]
    assert update["question_help"] == []


def test_help_on_a_gate_question_saved_by_an_older_version_is_given():
    legacy = OpenQuestionItem(id="gate:" + "b" * 31, question="Who uses it?", field="users_actors")
    rebuilt = legacy.model_copy(update={"id": gate_id("field:users_actors")})
    update = _help([rebuilt], [_chosen(legacy, SIMPLER_OPTION[Language.EN])], language="In English.")
    assert [item.question for item in _questions(update)] == ["Simply put: Who uses it?"]


def test_help_on_several_questions_keeps_the_order_they_were_asked_in():
    first = OpenQuestionItem(id="gate:1", question="Who uses it?", options=["Sales", "Support"])
    second = OpenQuestionItem(id="gate:2", question="Which goal?", options=["Leads", "Margin"])
    update = _help(
        [first, second],
        [_chosen(first, SIMPLER_OPTION[Language.EN]), _chosen(second, SIMPLER_OPTION[Language.EN])],
        language="I answer in English.",
    )
    assert [item["asked"] for item in update["question_help"]] == ["Who uses it?", "Which goal?"]
    assert update["help_given"] == [
        {"question_id": "gate:1", "kind": "simpler"},
        {"question_id": "gate:2", "kind": "simpler"},
    ]


def test_a_help_only_turn_is_answered_without_a_model_reply(mocker: MockerFixture) -> None:
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    renderer = mocker.Mock()
    renderer.render.return_value = "# Document"
    delivered: list[str] = []

    async def consume(delta: str) -> None:
        await asyncio.sleep(0)
        delivered.append(delta)

    simpler = OpenQuestionItem(id="gate:1", question="Simply put: Who uses it?", options=["Sales"])
    suggested = OpenQuestionItem(id="gate:2", question="Which goal?", options=["Leads"])
    answers = [
        _chosen(simpler, SIMPLER_OPTION[Language.EN]),
        _chosen(suggested, SUGGEST_OPTION[Language.EN]),
    ]

    async def render() -> dict[str, object]:
        return await make_render_node(renderer, llm)({
            "session_id": "session",
            "current_stage": "stage_1_problem_framing",
            "session_state": {},
            "user_message": "",
            "user_text": "",
            "answers": [item.model_dump(mode="json") for item in answers],
            "help_given": [
                {"question_id": "gate:1", "kind": "simpler"},
                {"question_id": "gate:2", "kind": "suggest"},
            ],
            "on_delta": consume,
            "analysis": AssistantAnalysis(
                stage=Stage.STAGE_1_PROBLEM_FRAMING,
                summary="",
                assistant_message="",
                open_questions=[simpler, suggested],
            ).model_dump(mode="json"),
            "validation": {"stage": "stage_1_problem_framing", "transition_decision_reason": "Incomplete"},
        })

    result = asyncio.run(render())
    message = AssistantAnalysis.model_validate(result["analysis"]).assistant_message
    assert message == (
        "Put more simply:\n\n- **Simply put: Who uses it?**\n\n"
        "A few possible answers are below: pick one, or write your own."
    )
    assert "".join(delivered) == message
    llm.reply.assert_not_called()
    llm.stream_reply.assert_not_called()


def test_help_on_a_question_that_is_gone_is_answered_without_a_model_reply(mocker: MockerFixture) -> None:
    llm = mocker.Mock(spec=OpenAICompatibleBrainstormLLM)
    renderer = mocker.Mock()
    renderer.render.return_value = "# Document"
    gone = OpenQuestionItem(id="gate:gone", question="Who uses it?", options=["Sales"])
    kept = OpenQuestionItem(id="gate:2", question="Which goal?", options=["Leads"])

    async def render() -> dict[str, object]:
        return await make_render_node(renderer, llm)({
            "session_id": "session",
            "current_stage": "stage_1_problem_framing",
            "session_state": {},
            "user_message": "",
            "user_text": "",
            "answers": [_chosen(gone, SUGGEST_OPTION[Language.EN]).model_dump(mode="json")],
            "help_given": [],
            "analysis": AssistantAnalysis(
                stage=Stage.STAGE_1_PROBLEM_FRAMING,
                summary="",
                assistant_message="",
                open_questions=[kept],
            ).model_dump(mode="json"),
            "validation": {"stage": "stage_1_problem_framing", "transition_decision_reason": "Incomplete"},
        })

    result = asyncio.run(render())

    assert (
        AssistantAnalysis.model_validate(result["analysis"]).assistant_message == NO_HELP_REPLY[Language.EN]
    )
    llm.reply.assert_not_called()
    llm.stream_reply.assert_not_called()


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


def test_a_click_adding_an_item_to_a_list_field_keeps_what_is_still_open_on_it():
    clear = OpenQuestionItem(
        id="q-c",
        question="Which point is also clear?",
        field="clear_points",
        options=["Quotes are emailed"],
    )
    previous = StageState(
        stage=Stage.STAGE_0_PITCH,
        open_questions=[clear],
        extracted_fields=PitchFields(pitch_summary="Quote tool", clear_points=["Sales use it"]),
        partial_fields={"clear_points": "Who signs the quotes is unknown."},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=PitchFields(
                pitch_summary="Quote tool",
                clear_points=["Sales use it", "Quotes are emailed"],
            ),
        ),
        previous=previous,
        answers=[_chosen(clear, "Quotes are emailed")],
    )
    reasons = {item.field: item.reason for item in analysis.partial_fields}
    assert reasons.get("clear_points") == "Who signs the quotes is unknown."


def test_a_typed_confirmation_with_no_proposal_open_settles_no_question():
    who = OpenQuestionItem(id="q-1", question="Who uses it?", field="users_actors")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[who],
        extracted_fields=ProblemFields(problem_statement="Quotes get lost."),
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(problem_statement="Quotes get lost.", users_actors=["Sales"]),
            resolved_question_ids=["q-1"],
        ),
        previous=previous,
        user_text=PROPOSAL_QUESTION.options[Language.EN][0],
    )
    assert "q-1" in [q.id for q in analysis.open_questions]
    assert analysis.extracted_fields.model_dump(exclude_none=True).get("users_actors") is None


def _copied_question_state(previous: StageState) -> TurnGraphState:
    wording = PROPOSAL_QUESTION.question[Language.EN]
    previous.stage_is_clear_enough = False
    previous.transition_decision_reason = "Reopened."
    return {
        "session_id": "s",
        "current_stage": previous.stage.value,
        "user_message": wording,
        "typed_text": wording,
        "answers": [],
        "session_state": BrainstormSessionState(
            session_id="s",
            current_stage=previous.stage,
            stage_states={previous.stage.value: previous},
        ).model_dump(mode="json"),
        "analysis": AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            stage_is_clear_enough=True,
        ).model_dump(mode="json"),
        "markdown": "",
        "validation": {"coverage": {}, "readiness": []},
    }


def test_the_proposal_question_copied_alone_never_moves_a_reopened_stage_on():
    _, previous = _confirm_all()
    output = AssistantTurnOutput.model_validate(
        decide_transition(_copied_question_state(previous))["assistant_output"],
    )
    assert (output.next_stage, output.current_stage) == (None, previous.stage)


def test_the_proposal_question_copied_alone_keeps_the_stage_verdict():
    _, previous = _confirm_all()
    update = apply_stage_rules(_copied_question_state(previous))
    validation = StageValidationResult.model_validate(update["validation"])
    assert (validation.stage_is_clear_enough, validation.transition_decision_reason) == (False, "Reopened.")


def test_a_conflict_choice_drops_a_fact_only_the_replaced_version_of_an_item_stated():
    answers, previous = _confirm_with_conflict(
        RiskFields(
            risks_by_category=[
                _risk("r-us", "Quotes are hosted in the US").model_copy(
                    update={"mitigation": "Replicate the US database"},
                ),
            ],
        ),
        "risks_by_category",
        "Quotes are hosted in the EU vs Quotes are hosted in the US",
        "Quotes are hosted in the EU",
        stage=Stage.STAGE_5_RISK_STORMING,
    )
    eu = _risk("r-us", "Quotes are hosted in the EU").model_copy(update={"mitigation": "Use the EU region"})
    vendor = _risk("r-v", "Vendor lock-in").model_copy(update={"mitigation": "Replicate the US database"})
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=RiskFields(risks_by_category=[eu, vendor]),
            facts=[FactItem(id="f-r", statement="Replicate the US database", field="risks_by_category")],
        ),
        previous=previous,
        answers=answers,
    )
    risks = analysis.extracted_fields.model_dump(exclude_none=True).get("risks_by_category") or []
    assert [item["description"] for item in risks] == ["Quotes are hosted in the EU"]
    assert "f-r" not in [fact.id for fact in analysis.facts]


@pytest.mark.parametrize(
    "said",
    [PROPOSAL_QUESTION.question[Language.EN], PROPOSAL_QUESTION.options[Language.EN][0]],
    ids=["question", "confirmation"],
)
def test_a_turn_that_says_nothing_on_a_stage_never_analysed_writes_nothing(said: str):
    analysis = _extract(
        AssistantAnalysis(
            stage=Stage.STAGE_0_PITCH,
            summary="A pitch.",
            assistant_message="",
            extracted_fields=PitchFields(pitch_summary="Quote tool"),
            facts=[FactItem(statement="Quote tool", field="pitch_summary")],
            clarifications=[Clarification(question_id="q", question="What is it?", answer="Quote tool")],
        ),
        user_text=said,
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True) == {}
    assert analysis.facts == []
    assert analysis.clarifications == []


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
        "answers": [],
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


def test_a_conflict_choice_drops_a_fact_a_resolved_item_left_out_of_the_list_stated():
    answers, previous = _confirm_with_conflict(
        RiskFields(
            risks_by_category=[
                _risk("r-us", "Quotes are hosted in the US").model_copy(
                    update={"mitigation": "Replicate the US database"},
                ),
            ],
        ),
        "risks_by_category",
        "Quotes are hosted in the EU vs Quotes are hosted in the US",
        "Quotes are hosted in the EU",
        stage=Stage.STAGE_5_RISK_STORMING,
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            resolved_item_ids=["r-us"],
            facts=[FactItem(id="f-r", statement="Replicate the US database", field="risks_by_category")],
        ),
        previous=previous,
        answers=answers,
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True).get("risks_by_category") in (None, [])
    assert "f-r" not in [fact.id for fact in analysis.facts]


def test_a_click_is_not_asked_again_under_another_id():
    owner = OpenQuestionItem(
        id="q-o",
        question="Who owns the process?",
        field="users_actors",
        options=["Sales team", "Ops team"],
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[owner],
        extracted_fields=ProblemFields(problem_statement="Quotes get lost."),
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(problem_statement="Quotes get lost.", users_actors=["Sales team"]),
            open_questions=[
                OpenQuestionItem(id="q-new", question="Who owns the process?", field="users_actors"),
            ],
        ),
        previous=previous,
        answers=[_chosen(owner, "Sales team")],
    )
    assert "Who owns the process?" not in [q.question for q in analysis.open_questions]


def test_a_click_adding_an_item_never_confirms_what_is_still_open_on_its_list():
    clear = OpenQuestionItem(
        id="q-c",
        question="Which point is also clear?",
        field="clear_points",
        options=["Quotes are emailed"],
    )
    previous = StageState(
        stage=Stage.STAGE_0_PITCH,
        open_questions=[clear],
        extracted_fields=PitchFields(pitch_summary="Quote tool", clear_points=["Sales use it"]),
        partial_fields={"clear_points": "Who signs the quotes is unknown."},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=PitchFields(
                pitch_summary="Quote tool",
                clear_points=["Sales use it", "Quotes are emailed"],
            ),
            confirmed_fields=["clear_points"],
        ),
        previous=previous,
        answers=[_chosen(clear, "Quotes are emailed")],
    )
    reasons = {item.field: item.reason for item in analysis.partial_fields}
    assert reasons.get("clear_points") == "Who signs the quotes is unknown."


def test_a_conflict_choice_drops_a_fact_a_revised_resolved_item_stated():
    answers, previous = _confirm_with_conflict(
        RiskFields(
            risks_by_category=[
                _risk("r-us", "Quotes are hosted in the US").model_copy(
                    update={"mitigation": "Replicate the US database"},
                ),
            ],
        ),
        "risks_by_category",
        "Quotes are hosted in the EU vs Quotes are hosted in the US",
        "Quotes are hosted in the EU",
        stage=Stage.STAGE_5_RISK_STORMING,
    )
    revised = _risk("r-us", "Quotes are hosted in the US").model_copy(
        update={"mitigation": "Mirror the US database daily"},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=RiskFields(risks_by_category=[revised]),
            resolved_item_ids=["r-us"],
            facts=[FactItem(id="f-r", statement="Mirror the US database daily", field="risks_by_category")],
        ),
        previous=previous,
        answers=answers,
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True).get("risks_by_category") in (None, [])
    assert "f-r" not in [fact.id for fact in analysis.facts]


def test_a_suggested_answer_the_analysis_leaves_out_never_confirms_what_is_still_open_on_its_list():
    clear = OpenQuestionItem(
        id="q-c",
        question="Which point is also clear?",
        field="clear_points",
        options=["Quotes are emailed", SIMPLER_OPTION[Language.EN]],
    )
    previous = StageState(
        stage=Stage.STAGE_0_PITCH,
        open_questions=[clear],
        question_help=[_suggested(clear, "Quotes are emailed")],
        extracted_fields=PitchFields(pitch_summary="Quote tool", clear_points=["Sales use it"]),
        partial_fields={"clear_points": "Who signs the quotes is unknown."},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            confirmed_fields=["clear_points"],
        ),
        previous=previous,
        answers=[_chosen(clear, "Quotes are emailed")],
    )
    assert "Quotes are emailed" in (analysis.extracted_fields.model_dump().get("clear_points") or [])
    reasons = {item.field: item.reason for item in analysis.partial_fields}
    assert reasons.get("clear_points") == "Who signs the quotes is unknown."


def test_a_click_adds_a_gap_found_on_its_field_to_what_was_still_open_on_it():
    clear = OpenQuestionItem(
        id="q-c",
        question="Which point is also clear?",
        field="clear_points",
        options=["Quotes are emailed"],
    )
    previous = StageState(
        stage=Stage.STAGE_0_PITCH,
        open_questions=[clear],
        extracted_fields=PitchFields(pitch_summary="Quote tool", clear_points=["Sales use it"]),
        partial_fields={"clear_points": "Who signs the quotes is unknown."},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=PitchFields(
                pitch_summary="Quote tool",
                clear_points=["Sales use it", "Quotes are emailed"],
            ),
            partial_fields=[PartialField(field="clear_points", reason="The email template is unknown.")],
        ),
        previous=previous,
        answers=[_chosen(clear, "Quotes are emailed")],
    )
    reason = {item.field: item.reason for item in analysis.partial_fields}.get("clear_points") or ""
    assert "Who signs the quotes is unknown." in reason
    assert "The email template is unknown." in reason


def test_a_conflict_choice_drops_a_fact_only_the_old_version_of_a_revised_item_stated():
    answers, previous = _confirm_with_conflict(
        RiskFields(
            risks_by_category=[
                _risk("r-us", "Quotes are hosted in the US").model_copy(
                    update={"mitigation": "Replicate the US database"},
                ),
            ],
        ),
        "risks_by_category",
        "Quotes are hosted in the EU vs Quotes are hosted in the US",
        "Quotes are hosted in the EU",
        stage=Stage.STAGE_5_RISK_STORMING,
    )
    eu = _risk("r-us", "Quotes are hosted in the EU").model_copy(update={"mitigation": "Use the EU region"})
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=RiskFields(risks_by_category=[eu]),
            facts=[
                FactItem(id="f-r", statement="Replicate the US database", field="risks_by_category"),
                FactItem(id="f-eu", statement="Use the EU region", field="risks_by_category"),
            ],
        ),
        previous=previous,
        answers=answers,
    )
    assert [fact.id for fact in analysis.facts if fact.id in {"f-r", "f-eu"}] == ["f-eu"]


def test_a_typed_confirmation_beside_help_on_the_proposal_question_is_not_recorded():
    confirm, previous = _confirm_all()
    analysis = _extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        user_text=PROPOSAL_QUESTION.options[Language.EN][0],
        answers=[_chosen(confirm, SUGGEST_OPTION[Language.EN])],
    )
    assert confirm.id not in {item.question_id for item in analysis.clarifications}


def test_a_click_adding_an_item_to_a_proposed_list_never_confirms_the_rest_of_it():
    confirm, previous = _confirm_all()
    other = OpenQuestionItem(
        id="q-o",
        question="Who else uses it?",
        field="users_actors",
        options=["Support"],
    )
    previous.open_questions = [confirm, other]
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Sales", "Ops", "Support"]),
            confirmed_fields=["users_actors"],
        ),
        previous=previous,
        answers=[_chosen(other, "Support")],
    )
    assert is_proposed({item.field: item.reason for item in analysis.partial_fields}.get("users_actors"))


def test_a_suggestion_the_server_adds_keeps_the_gap_the_analysis_found_on_its_list():
    clear = OpenQuestionItem(
        id="q-c",
        question="Which point is also clear?",
        field="clear_points",
        options=["Quotes are emailed", SIMPLER_OPTION[Language.EN]],
    )
    previous = StageState(
        stage=Stage.STAGE_0_PITCH,
        open_questions=[clear],
        question_help=[_suggested(clear, "Quotes are emailed")],
        extracted_fields=PitchFields(pitch_summary="Quote tool", clear_points=["Sales use it"]),
        partial_fields={"clear_points": "Who signs the quotes is unknown."},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            partial_fields=[PartialField(field="clear_points", reason="The email template is unknown.")],
        ),
        previous=previous,
        answers=[_chosen(clear, "Quotes are emailed")],
    )
    reason = {item.field: item.reason for item in analysis.partial_fields}.get("clear_points") or ""
    assert "Who signs the quotes is unknown." in reason
    assert "The email template is unknown." in reason


def test_a_conflict_choice_drops_a_stored_fact_naming_no_field_that_a_dropped_item_stated():
    answers, previous = _confirm_with_conflict(
        RiskFields(
            risks_by_category=[
                _risk("r-us", "Quotes are hosted in the US").model_copy(
                    update={"mitigation": "Replicate the US database"},
                ),
            ],
        ),
        "risks_by_category",
        "Quotes are hosted in the EU vs Quotes are hosted in the US",
        "Quotes are hosted in the EU",
        stage=Stage.STAGE_5_RISK_STORMING,
    )
    previous.facts = [
        FactItem(id="f-r", statement="Replicate the US database"),
        FactItem(id="f-k", statement="Sales retype every quote."),
    ]
    eu = _risk("r-us", "Quotes are hosted in the EU").model_copy(update={"mitigation": "Use the EU region"})
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=RiskFields(risks_by_category=[eu]),
        ),
        previous=previous,
        answers=answers,
    )
    assert [fact.id for fact in analysis.facts] == ["f-k"]


def test_a_click_leaving_a_list_as_stored_never_confirms_the_detail_open_on_it():
    team = OpenQuestionItem(
        id="q-t",
        question="Which team uses it?",
        field="clear_points",
        options=["Sales use it"],
    )
    previous = StageState(
        stage=Stage.STAGE_0_PITCH,
        open_questions=[team],
        extracted_fields=PitchFields(pitch_summary="Quote tool", clear_points=["Sales use it"]),
        partial_fields={"clear_points": "Who signs the quotes is unknown."},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            confirmed_fields=["clear_points"],
        ),
        previous=previous,
        answers=[_chosen(team, "Sales use it")],
    )
    reasons = {item.field: item.reason for item in analysis.partial_fields}
    assert reasons.get("clear_points") == "Who signs the quotes is unknown."


def test_a_suggestion_added_to_a_proposed_list_keeps_the_gap_found_on_it():
    confirm, previous = _confirm_all()
    other = OpenQuestionItem(
        id="q-o",
        question="Who else uses it?",
        field="users_actors",
        options=["Support", SIMPLER_OPTION[Language.EN]],
    )
    previous.open_questions = [confirm, other]
    previous.question_help = [_suggested(other, "Support")]
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            partial_fields=[PartialField(field="users_actors", reason="What Support does is unknown.")],
        ),
        previous=previous,
        answers=[_chosen(other, "Support")],
    )
    reason = {item.field: item.reason for item in analysis.partial_fields}.get("users_actors")
    assert "Support" in (analysis.extracted_fields.model_dump().get("users_actors") or [])
    assert is_proposed(reason)
    assert proposal_detail(reason) == "What Support does is unknown."


def test_a_conflict_choice_blocked_by_a_shared_id_keeps_a_fact_the_item_left_in_place_states():
    conflict = "Quotes are hosted in the EU vs Quotes are hosted in the US"
    answers, previous = _confirm_with_conflict(
        BacklogFields(
            mvp_user_stories=[BacklogItem(id="1", statement="Quotes are hosted in the US")],
            risk_spikes=[BacklogItem(id="1", statement="Try the PDF export")],
        ),
        "risk_spikes",
        conflict,
        "Quotes are hosted in the EU",
        stage=Stage.STAGE_6_BACKLOG_SYNTHESIS,
    )
    previous.partial_fields["mvp_user_stories"] = PROPOSED_REASON[Language.EN]
    previous.facts = [FactItem(id="f-us", statement="Quotes are hosted in the US")]
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=BacklogFields(
                mvp_user_stories=[BacklogItem(id="2", statement="Quotes are hosted in the EU")],
            ),
            resolved_item_ids=["1"],
        ),
        previous=previous,
        answers=answers,
    )
    assert conflict in analysis.contradictions
    assert "f-us" in [fact.id for fact in analysis.facts]


def test_a_click_rewriting_an_item_with_other_punctuation_never_confirms_the_detail_open_on_it():
    team = OpenQuestionItem(
        id="q-t",
        question="Which team uses it?",
        field="clear_points",
        options=["Sales use it"],
    )
    previous = StageState(
        stage=Stage.STAGE_0_PITCH,
        open_questions=[team],
        extracted_fields=PitchFields(pitch_summary="Quote tool", clear_points=["Sales use it"]),
        partial_fields={"clear_points": "Who signs the quotes is unknown."},
    )
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=PitchFields(clear_points=["sales use it."]),
            confirmed_fields=["clear_points"],
        ),
        previous=previous,
        answers=[_chosen(team, "Sales use it")],
    )
    reasons = {item.field: item.reason for item in analysis.partial_fields}
    assert reasons.get("clear_points") == "Who signs the quotes is unknown."


def test_a_gap_found_on_a_proposal_still_to_confirm_is_kept_at_merge():
    _, previous = _confirm_all()
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        extracted_fields=ProblemFields(users_actors=["Sales", "Ops"]),
        partial_fields=[PartialField(field="users_actors", reason="What Ops does is unknown.")],
    )
    merged = merge_analysis(previous=previous, patch=patch)
    reason = {item.field: item.reason for item in merged.partial_fields}.get("users_actors")
    assert is_proposed(reason)
    assert proposal_detail(reason) == "What Ops does is unknown."


def test_a_gap_found_on_a_proposal_already_joined_is_not_repeated_at_merge():
    _, previous = _confirm_all()
    previous.partial_fields["users_actors"] = f"{PROPOSED_REASON[Language.EN]}: Who signs is unknown."
    patch = AssistantAnalysis(
        stage=previous.stage,
        summary="",
        assistant_message="",
        partial_fields=[
            PartialField(
                field="users_actors",
                reason=f"{PROPOSED_REASON[Language.EN]}: Who signs is unknown. What Ops does is unknown.",
            ),
        ],
    )
    merged = merge_analysis(previous=previous, patch=patch)
    reason = {item.field: item.reason for item in merged.partial_fields}.get("users_actors")
    assert proposal_detail(reason) == "Who signs is unknown. What Ops does is unknown."


def test_a_conflict_choice_keeps_a_fact_naming_no_field_that_another_collection_still_states():
    answers, previous = _confirm_with_conflict(
        BacklogFields(
            mvp_user_stories=[BacklogItem(id="s-1", statement="Quotes are hosted in the US")],
            risk_spikes=[BacklogItem(id="p-1", statement="Quotes are hosted in the US")],
        ),
        "mvp_user_stories",
        "Quotes are hosted in the EU vs Quotes are hosted in the US",
        "Quotes are hosted in the EU",
        stage=Stage.STAGE_6_BACKLOG_SYNTHESIS,
    )
    previous.facts = [FactItem(id="f-us", statement="Quotes are hosted in the US")]
    analysis = _extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=BacklogFields(
                mvp_user_stories=[BacklogItem(id="s-1", statement="Quotes are hosted in the EU")],
            ),
        ),
        previous=previous,
        answers=answers,
    )
    spikes = analysis.extracted_fields.model_dump().get("risk_spikes") or []
    assert [item["statement"] for item in spikes] == ["Quotes are hosted in the US"]
    assert "f-us" not in analysis.resolved_item_ids
    assert "f-us" in [fact.id for fact in analysis.facts]
