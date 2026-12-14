"""Behavior of the merge facts nodes."""

from __future__ import annotations

import pytest

from brainstorm_agent.core.enums import Stage
from brainstorm_agent.core.models import (
    AssistantAnalysis,
    DecisionItem,
    FactItem,
    StageState,
)
from brainstorm_agent.core.stage_contracts import (
    BacklogFields,
    BacklogItem,
    DeliveryFields,
    PitchFields,
    ProblemFields,
    RiskFields,
)
from brainstorm_agent.graph.nodes import (
    merge_analysis,
)
from brainstorm_agent.services.markdown import format_field_value
from tests.unit.graph.nodes.support import RISK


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
