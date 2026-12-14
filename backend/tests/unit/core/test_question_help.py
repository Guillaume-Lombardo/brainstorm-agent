from __future__ import annotations

from brainstorm_agent.core.enums import Language, OpenQuestionStatus
from brainstorm_agent.core.gate_questions import gate_check, gate_id
from brainstorm_agent.core.question_help import apply_help, assign_help, helped_question
from brainstorm_agent.core.questions import (
    RISK_ACKNOWLEDGEMENT,
    SIMPLER_OPTION,
    HelpKind,
    OpenQuestionItem,
    QuestionHelp,
)


def test_help_follows_its_question_reworded_for_the_same_field():
    given = QuestionHelp(asked="Who uses it?", question="Simply put: who?", options=["A", "B"], field="users")
    reworded = OpenQuestionItem(id="gate:4", question="Who are the users?", field="users")
    # Another question already carries the wording the help was given under.
    other = OpenQuestionItem(id="gate:5", question="Which goal?", field="goals")
    assert apply_help([reworded, other], [given]) == [given.model_copy(update={"question_id": "gate:4"})]
    assert (reworded.question, reworded.options) == ("Simply put: who?", ["A", "B"])
    assert other.options == []
    twice = [
        OpenQuestionItem(id="a", question="Who uses it?", field="users"),
        OpenQuestionItem(id="b", question="Who else?", field="users"),
    ]
    apply_help(twice, [given])
    # The help goes to the question it was given to, once.
    assert [item.question for item in twice] == ["Simply put: who?", "Who else?"]


def test_options_the_help_wrote_are_never_items_the_analysis_marked():
    given = QuestionHelp(
        asked="Who uses it?",
        question="Simply put: who?",
        options=["Add them all"],
        field="users",
    )
    marked = OpenQuestionItem(
        id="q-1",
        question="Who uses it?",
        field="users",
        options=["Ops", "Sales"],
        options_are_items=True,
    )
    apply_help([marked], [given])
    assert (marked.options, marked.options_are_items) == (["Add them all"], False)
    simpler = QuestionHelp(
        asked="Who uses it?",
        question="Simply put: who?",
        options=["Ops", "Sales "],
        field="users",
    )
    kept = OpenQuestionItem(
        id="q-1",
        question="Who uses it?",
        field="users",
        options=["Ops", "Sales"],
        options_are_items=True,
    )
    apply_help([kept], [simpler])
    # Reworded around the same options: they are still the items the analysis offered.
    assert kept.options_are_items


def test_help_given_to_a_rebuilt_question_keeps_its_help_typed():
    simpler = SIMPLER_OPTION[Language.EN]
    given = QuestionHelp(
        asked="Who uses it?",
        question="Who uses it?",
        options=["Sales", simpler],
        field="users",
    )
    rebuilt = OpenQuestionItem(id="gate:4", question="Who uses it?", field="users", options=["Yes", "No"])
    apply_help([rebuilt], [given])
    # The candidates replace the options: the help among them stays help, never an answer.
    assert rebuilt.options == ["Sales", simpler]
    assert [(item.kind, item.option) for item in rebuilt.help_options] == [(HelpKind.SIMPLER, simpler)]


def test_help_goes_only_to_the_question_of_its_field():
    first = OpenQuestionItem(id="q-1", question="Who decides?", options=["A"], field="stakeholders")
    second = OpenQuestionItem(id="q-2", question="Who decides?", options=["B"], field="budget")
    given = QuestionHelp(
        asked="Who decides?",
        question="Simply put: who pays?",
        options=["B"],
        field="budget",
    )
    assert [item.question_id for item in apply_help([first, second], [given])] == ["q-2"]
    assert [item.question for item in (first, second)] == ["Who decides?", "Simply put: who pays?"]


def test_help_is_kept_in_the_order_given():
    help_items = [
        QuestionHelp(asked=f"Q{n}?", question=f"Simply put: Q{n}?", options=["A"]) for n in (3, 1, 2)
    ]
    questions = [OpenQuestionItem(id=f"q-{n}", question=f"Q{n}?") for n in (1, 2, 3)]
    assert [item.asked for item in apply_help(questions, help_items)] == ["Q3?", "Q1?", "Q2?"]


def test_help_on_a_rule_never_goes_to_another_rule_of_the_same_field():
    cycle = OpenQuestionItem(id=gate_id("acyclic_dependencies"), question="Which cycle?", field="slices")
    given = QuestionHelp(
        asked="Which cycle?",
        question="Simply put?",
        options=["S1 first"],
        field="slices",
        question_id=cycle.id,
    )
    [kept] = apply_help([cycle], [given])
    assert kept.question_id == cycle.id
    # The cycle is fixed: the contract check, on the same field, must not take its help.
    contracts = OpenQuestionItem(id=gate_id("contract_ownership"), question="Who owns C1?", field="slices")
    assert apply_help([contracts], [kept]) == []
    assert (contracts.question, contracts.options) == ("Who owns C1?", [])
    # The same check raised again next turn, under a new id and another wording, keeps it.
    again = OpenQuestionItem(id=gate_id("acyclic_dependencies"), question="Which cycle now?", field="slices")
    assert [item.question_id for item in apply_help([contracts, again], [kept])] == [again.id]


def test_a_resolved_question_takes_no_help():
    resolved = OpenQuestionItem(
        id="q-1",
        question="Who decides?",
        field="budget",
        status=OpenQuestionStatus.RESOLVED,
    )
    open_one = OpenQuestionItem(id="q-2", question="Who decides?", field="budget")
    given = QuestionHelp(asked="Who decides?", question="Simply put?", options=["A"], field="budget")
    assert [item.question_id for item in apply_help([resolved, open_one], [given])] == ["q-2"]
    assert resolved.question == "Who decides?"


def test_a_gate_question_saved_by_an_older_version_is_found_again():
    # Older gate ids were random: they name no check.
    legacy = "gate:" + "a" * 31
    assert gate_check(legacy) is None
    assert gate_check(gate_id("acyclic_dependencies")) is not None
    rebuilt = OpenQuestionItem(id=gate_id("acyclic_dependencies"), question="Which cycle?", field="slices")
    request = QuestionHelp(
        asked="Which cycle?",
        question="Which cycle?",
        options=[],
        field="slices",
        question_id=legacy,
    )
    assert helped_question(request, [rebuilt]) is rebuilt
    twin = OpenQuestionItem(id=gate_id("contract_ownership"), question="Which cycle?", field="slices")
    # Two rule questions with the wording: the old id cannot tell which one it was.
    assert helped_question(request, [rebuilt, twin]) is None


def test_help_given_to_a_question_is_not_taken_by_its_twin():
    first = OpenQuestionItem(id="q-1", question="Who decides?", field="budget")
    second = OpenQuestionItem(id="q-2", question="Who decides?", field="budget")
    older = QuestionHelp(
        asked="Who decides?",
        question="Who decides?",
        options=["A", "B"],
        field="budget",
        question_id="q-1",
    )
    newer = QuestionHelp(
        asked="Who decides?",
        question="Who decides?",
        options=["C", "D"],
        field="budget",
        question_id="q-2",
    )
    # The most recent help comes first, yet each keeps the question it was given to.
    assert [
        (item.options, question.id) for item, question in assign_help([first, second], [newer, older])
    ] == [
        (["C", "D"], "q-2"),
        (["A", "B"], "q-1"),
    ]


def test_reapplying_help_keeps_one_localized_risk_acknowledgement():
    option = SIMPLER_OPTION[Language.EN]
    q = OpenQuestionItem(
        id="q",
        question="Impact?",
        field="risks_by_category",
        unknown=True,
        options=[option, RISK_ACKNOWLEDGEMENT[Language.EN]],
    )
    given = QuestionHelp(
        asked=q.question,
        question="How severe?",
        field=q.field,
        question_id=q.id,
        options=[option],
    )
    apply_help([q], [given])
    assert q.options == [option, RISK_ACKNOWLEDGEMENT[Language.EN]]
    apply_help([q], [], language=Language.FR)
    assert q.options == [option, RISK_ACKNOWLEDGEMENT[Language.FR]]


def test_register_coverage_help_never_transfers_to_another_risk_question():
    field = "risks_by_category"
    help_item = QuestionHelp(
        question_id=gate_id(f"field:{field}"),
        asked="Check coverage?",
        question="All covered?",
        options=["Resolved · R1 · impact · Owner missing"],
        field=field,
    )
    other = OpenQuestionItem(field=field, question="Who owns R2?", unknown=True)
    assert not apply_help([other], [help_item])
    assert other.question == "Who owns R2?"
    assert other.options == [RISK_ACKNOWLEDGEMENT[Language.EN]]
