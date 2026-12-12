from __future__ import annotations

from brainstorm_agent.core.facts import (
    Retouch,
    changed_fields,
    current_facts,
    distinct_facts,
    retouched_fields,
    stated_fields,
    statement_key,
    without_outdated,
)
from brainstorm_agent.core.models import FactItem
from brainstorm_agent.core.stage_contracts import PitchFields

NAMES = set(PitchFields.model_fields)


def test_statement_key_ignores_case_spacing_and_final_punctuation():
    assert statement_key("  Weekly   plan. ") == statement_key("weekly plan")
    assert statement_key("Weekly plan") != statement_key("Monthly plan")


def test_distinct_facts_keeps_the_fact_bound_to_its_field_over_the_same_words_unbound():
    unbound = FactItem(id="a", statement="Weekly plan")
    bound = FactItem(id="b", statement="weekly plan.", field="pitch_summary")

    assert distinct_facts([unbound, bound]) == [bound]


def test_current_facts_binds_the_generated_form_and_drops_superseded_fields():
    facts = [
        FactItem(id="a", statement="pitch_summary: A planner"),
        FactItem(id="b", statement="Families cook at home", field="clear_points"),
    ]

    kept = current_facts(facts, NAMES, {"clear_points"})

    assert [(item.id, item.field) for item in kept] == [("a", "pitch_summary")]


def test_changed_and_retouched_fields_tell_a_new_value_from_a_correction():
    before = PitchFields(pitch_summary="A planner for ops", clear_points=["Weekly plan"])
    after = PitchFields(pitch_summary="A planner for OPS", clear_points=["Monthly plan"])

    assert changed_fields(before, after) == {"pitch_summary", "clear_points"}
    assert retouched_fields(before, after) == {"pitch_summary": Retouch(words={"OPS"}, marks=False)}


def test_without_outdated_drops_the_old_value_and_keeps_the_corrected_one():
    old = FactItem(id="old", statement="A planner for ops", field="pitch_summary")
    corrected = FactItem(id="new", statement="A planner for OPS", field="pitch_summary")
    retouched = {"pitch_summary": Retouch(words={"OPS"}, marks=False)}

    kept = without_outdated([old, corrected], [old], NAMES, {"pitch_summary"}, retouched)

    assert [item.id for item in kept] == ["new"]


def test_stated_fields_names_only_the_fields_a_new_fact_states():
    stored = [FactItem(id="a", statement="A planner", field="pitch_summary")]
    facts = [
        FactItem(id="a", statement="a planner.", field="pitch_summary"),
        FactItem(id="b", statement="Budget is unclear", field="ambiguities"),
    ]

    assert stated_fields(facts, stored) == {"ambiguities"}
