"""Behavior of the extraction proposals nodes."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.gate_questions import gate_id
from brainstorm_agent.core.gate_wording import PROPOSAL_QUESTION
from brainstorm_agent.core.models import AssistantAnalysis, AssumptionItem, DecisionItem, FactItem, StageState
from brainstorm_agent.core.partial_coverage import PartialCoverage, PartialField, PartialStatus
from brainstorm_agent.core.questions import SIMPLER_OPTION, SUGGEST_OPTION, OpenQuestionItem, QuestionHelp
from brainstorm_agent.core.stage_contracts import (
    BacklogFields,
    BacklogItem,
    EventFields,
    PitchFields,
    ProblemFields,
    RiskFields,
    StoryMapFields,
)
from tests.unit.graph.nodes.support import (
    PROPOSED,
    _confirm_with_conflict,
    _proposed_state,
    _proposed_users,
    _reasons,
    _risk,
    _user_patch,
    _users_questions,
)
from tests.unit.graph.support import (
    click_on,
    confirm_all,
    run_extract,
    suggested_help,
)

if TYPE_CHECKING:
    from brainstorm_agent.core.answers import (
        ChosenAnswer,
    )


def test_opening_keeps_only_proposals_to_confirm():
    analysis = run_extract(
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
        "problem_statement": PROPOSED.reason,
        "users_actors": PROPOSED.reason,
        "measurable_objectives": PROPOSED.reason,
    }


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
                "partial_fields": [PartialField.on("users_actors", PROPOSED)],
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
    analysis = run_extract(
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
    analysis = run_extract(
        _user_patch(),
        previous=previous,
        answers=[
            click_on(budget, "Aucun"),
            click_on(confirm, PROPOSAL_QUESTION.options[Language.FR][0]),
        ],
    )
    assert analysis.partial_fields == []


def test_a_click_alone_keeps_the_conflict_the_proposals_and_the_other_questions_as_stored():
    who, validates, previous = _users_questions()
    previous.contradictions = ["Ops pay vs Sales pay"]
    previous.partial_fields = {"problem_statement": PartialCoverage(status=PartialStatus.PROPOSED)}
    analysis = run_extract(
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
        answers=[click_on(who, "Ops")],
    )
    assert analysis.contradictions == ["Ops pay vs Sales pay"]
    assert "problem_statement" in {item.field for item in analysis.partial_fields}
    assert [q.id for q in analysis.open_questions] == [validates.id]


def test_a_click_alone_keeps_to_confirm_a_proposal_it_does_not_answer_even_rewritten():
    who, _, previous = _users_questions()
    previous.extracted_fields = ProblemFields(problem_statement="Leads wait.")
    previous.partial_fields = {"problem_statement": PartialCoverage(status=PartialStatus.PROPOSED)}
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(problem_statement="Leads wait for days."),
        ),
        previous=previous,
        answers=[click_on(who, "Ops")],
    )
    assert {item.field: item.reason for item in analysis.partial_fields}["problem_statement"] == (
        PartialCoverage(status=PartialStatus.PROPOSED).reason
    )


def test_a_click_confirming_every_proposal_settles_them_all():
    confirm = OpenQuestionItem(
        id=gate_id("proposal", "users_actors"),
        question=PROPOSAL_QUESTION.question[Language.EN],
        options=list(PROPOSAL_QUESTION.options[Language.EN]),
    )
    _, previous = _proposed_users()
    previous.open_questions = [confirm]
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[click_on(confirm, PROPOSAL_QUESTION.options[Language.EN][0])],
    )
    assert "users_actors" not in _reasons(analysis)


def test_confirming_every_proposal_confirms_them_and_writes_nothing_else():
    confirm = OpenQuestionItem(
        id=gate_id("proposal"),
        question=PROPOSAL_QUESTION.question[Language.EN],
        options=list(PROPOSAL_QUESTION.options[Language.EN]),
    )
    _, previous = _proposed_users()
    previous.open_questions = [confirm]
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(hypotheses=["The CRM stays"]),
        ),
        previous=previous,
        answers=[click_on(confirm, PROPOSAL_QUESTION.options[Language.EN][0])],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True) == {"users_actors": ["Ops"]}
    assert _reasons(analysis) == {}


@pytest.mark.parametrize("how", ["clicked", "typed"])
def test_confirming_every_proposal_keeps_each_value_as_it_was_shown(how: str):
    typed = how == "typed"
    confirm, previous = confirm_all()
    option = PROPOSAL_QUESTION.options[Language.EN][0]
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Sales"]),
        ),
        previous=previous,
        user_text=option if typed else "",
        answers=[] if typed else [click_on(confirm, option)],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True)["users_actors"] == ["Sales", "Ops"]
    assert "users_actors" not in _reasons(analysis)


def test_a_typed_confirmation_next_to_a_comment_keeps_what_the_comment_adds():
    _, previous = confirm_all()
    analysis = run_extract(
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
    confirm, previous = confirm_all()
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Sales"]),
            facts=[FactItem(statement="users_actors: Sales", field="users_actors")],
        ),
        previous=previous,
        answers=[click_on(confirm, PROPOSAL_QUESTION.options[Language.EN][0])],
    )
    assert "users_actors: Sales" not in {fact.statement for fact in analysis.facts}


def test_a_confirmation_that_also_settles_what_was_open_leaves_nothing_open():
    confirm, previous = confirm_all()
    previous.partial_fields = {
        "users_actors": PartialCoverage(status=PartialStatus.PROPOSED, detail="approver to name"),
    }
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Sales", "Ops", "Legal"]),
        ),
        previous=previous,
        user_text="Legal validates each request.",
        answers=[click_on(confirm, PROPOSAL_QUESTION.options[Language.EN][0])],
    )
    assert "users_actors" not in _reasons(analysis)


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
        partial_fields={"capabilities": PartialCoverage(status=PartialStatus.PROPOSED)},
    )
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=StoryMapFields(capabilities=["Create a quote", "Export a quote"]),
        ),
        previous=previous,
        answers=[
            click_on(confirm, PROPOSAL_QUESTION.options[Language.EN][0]),
            click_on(action, "Add them to the capabilities"),
        ],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True)["capabilities"] == [
        "Create a quote",
        "Export a quote",
    ]


def test_a_click_beside_a_confirmation_leaves_open_what_was_still_open_on_it():
    confirm, previous = confirm_all()
    previous.partial_fields = {
        "users_actors": PartialCoverage(status=PartialStatus.PROPOSED, detail="approver to name"),
    }
    other = OpenQuestionItem(
        id="q-o",
        question="Who else uses it?",
        field="users_actors",
        options=["Support"],
        options_are_items=True,
    )
    previous.open_questions.append(other)
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Sales", "Ops", "Support"]),
        ),
        previous=previous,
        answers=[click_on(confirm, PROPOSAL_QUESTION.options[Language.EN][0]), click_on(other, "Support")],
    )
    assert _reasons(analysis)["users_actors"] == "approver to name"


def test_a_typed_confirmation_beside_a_click_settles_no_other_question():
    crm = OpenQuestionItem(
        id="q-c",
        question="What stays out?",
        field="non_goals",
        options=["Keep the CRM"],
        options_are_items=True,
    )
    hosting = OpenQuestionItem(id="q-h", question="Where must quotes be hosted?", field="constraints")
    _, previous = confirm_all()
    previous.open_questions = [crm, hosting]
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(non_goals=["Keep the CRM"]),
            resolved_question_ids=["q-h"],
        ),
        previous=previous,
        user_text=PROPOSAL_QUESTION.options[Language.EN][0],
        answers=[click_on(crm, "Keep the CRM")],
    )
    assert "q-h" in [q.id for q in analysis.open_questions]


def test_a_typed_confirmation_with_a_blank_line_beside_a_click_confirms_every_proposal():
    crm = OpenQuestionItem(id="q-c", question="What stays out?", field="non_goals", options=["Keep the CRM"])
    _, previous = confirm_all()
    previous.open_questions.append(crm)
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(non_goals=["Keep the CRM"]),
        ),
        previous=previous,
        user_text=f"{PROPOSAL_QUESTION.question[Language.EN]}\n\n{PROPOSAL_QUESTION.options[Language.EN][0]}",
        answers=[click_on(crm, "Keep the CRM")],
    )
    assert "users_actors" not in _reasons(analysis)


def test_a_typed_confirmation_alone_confirms_only_the_proposals():
    _, previous = confirm_all()
    previous.extracted_fields = ProblemFields(
        users_actors=["Sales", "Ops"],
        problem_statement="Quotes get lost.",
    )
    previous.partial_fields = {
        "users_actors": PartialCoverage(status=PartialStatus.PROPOSED),
        "problem_statement": PartialCoverage(detail="share of quotes to measure"),
    }
    analysis = run_extract(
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
        question_help=[suggested_help(conflict, "Quotes vanish after the transfer")],
        contradictions=["Quotes vanish before the transfer vs Quotes vanish after the transfer"],
        extracted_fields=ProblemFields(problem_statement="Quotes vanish before the transfer."),
        partial_fields={"problem_statement": PartialCoverage(status=PartialStatus.PROPOSED)},
    )
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(problem_statement="Quotes vanish after the transfer."),
        ),
        previous=previous,
        answers=[
            click_on(confirm, PROPOSAL_QUESTION.options[Language.EN][0]),
            click_on(conflict, "Quotes vanish after the transfer"),
        ],
    )
    fields = analysis.extracted_fields.model_dump(exclude_none=True)
    assert fields["problem_statement"] == "Quotes vanish after the transfer."
    assert analysis.contradictions == []


def test_a_typed_confirmation_alone_settles_no_other_question():
    confirm, previous = confirm_all()
    who = OpenQuestionItem(id="q-1", question="Who uses it?", field="users_actors")
    previous.open_questions = [confirm, who]
    analysis = run_extract(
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


def test_a_conflict_choice_on_a_yes_or_no_field_beside_a_confirmation_keeps_the_choice():
    answers, previous = _confirm_with_conflict(
        EventFields(event_storming_relevant=True),
        "event_storming_relevant",
        "Event storming is relevant vs Event storming is not relevant",
        "Event storming is not relevant",
    )
    analysis = run_extract(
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
    analysis = run_extract(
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
    confirm, previous = confirm_all()
    out = OpenQuestionItem(id="q-o", question="Which tool stays out?", field="non_goals")
    approver = OpenQuestionItem(id="q-a", question="Who approves the quote?", field="constraints")
    previous.open_questions = [confirm, out, approver]
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            resolved_question_ids=["q-a"],
        ),
        previous=previous,
        user_text=PROPOSAL_QUESTION.options[Language.EN][0],
        answers=[click_on(out, SUGGEST_OPTION[Language.EN])],
    )
    assert "q-a" in [q.id for q in analysis.open_questions]


def test_a_typed_confirmation_alone_is_kept_as_the_answer_to_its_question():
    confirm, previous = confirm_all()
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        user_text=PROPOSAL_QUESTION.options[Language.EN][0],
    )
    assert [(item.question_id, item.answer) for item in analysis.clarifications] == [
        (confirm.id, PROPOSAL_QUESTION.options[Language.EN][0]),
    ]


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
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message="", resolved_item_ids=["r-us"]),
        previous=previous,
        answers=answers,
    )
    risks = analysis.extracted_fields.model_dump()["risks_by_category"]
    assert [item["id"] for item in risks] == ["r-eu"]


def test_a_typed_confirmation_beside_a_change_request_confirms_nothing():
    confirm, previous = confirm_all()
    options = PROPOSAL_QUESTION.options[Language.EN]
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            confirmed_fields=["users_actors"],
        ),
        previous=previous,
        user_text=options[0],
        answers=[click_on(confirm, options[1])],
    )
    assert "users_actors" not in analysis.confirmed_fields
    assert {item.field: item.status for item in analysis.partial_fields}[
        "users_actors"
    ] is PartialStatus.PROPOSED


def test_the_proposal_question_copied_without_its_answer_confirms_nothing():
    confirm, previous = confirm_all()
    analysis = run_extract(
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
    assert {item.field: item.status for item in analysis.partial_fields}[
        "users_actors"
    ] is PartialStatus.PROPOSED


def test_the_proposal_question_copied_alone_changes_nothing():
    confirm, previous = confirm_all()
    signer = OpenQuestionItem(id="q-s", question="Who signs the quote?", field="constraints")
    previous.open_questions = [confirm, signer]
    analysis = run_extract(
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
    confirm, previous = confirm_all()
    option = PROPOSAL_QUESTION.options[Language.EN][0]
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        user_text=PROPOSAL_QUESTION.question[Language.EN],
        answers=[click_on(confirm, option)],
    )
    assert (confirm.id, option) in [(item.question_id, item.answer) for item in analysis.clarifications]


def test_a_conflict_choice_beside_a_confirmation_may_write_its_statement_on_an_item():
    answers, previous = _confirm_with_conflict(
        RiskFields(risks_by_category=[_risk("r-h", "The hosting region is still to be specified")]),
        "risks_by_category",
        "Quotes are hosted in the EU vs Quotes are hosted in the US",
        "Quotes are hosted in the EU",
        stage=Stage.STAGE_5_RISK_STORMING,
    )
    analysis = run_extract(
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
    _, previous = confirm_all()
    analysis = run_extract(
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
    confirm, previous = confirm_all()
    copy = OpenQuestionItem(id="q-c", question=confirm.question, options=list(confirm.options))
    previous.open_questions = [confirm, copy]
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[click_on(confirm, PROPOSAL_QUESTION.options[Language.EN][0])],
    )
    assert "q-c" not in [q.id for q in analysis.open_questions]


def test_the_proposal_question_copied_alone_states_and_asks_nothing():
    _, previous = confirm_all()
    previous.facts = [FactItem(id="f-b", statement="The budget is 15k")]
    analysis = run_extract(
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
    confirm, previous = confirm_all()
    copy = OpenQuestionItem(id="q-c", question="Can you confirm what was prepared?")
    previous.open_questions = [confirm, copy]
    previous.question_help = [
        QuestionHelp(asked=confirm.question, question=copy.question, options=[], question_id="q-c"),
    ]
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[click_on(confirm, PROPOSAL_QUESTION.options[Language.EN][0])],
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
    previous.partial_fields["cross_cutting_work"] = PartialCoverage(status=PartialStatus.PROPOSED)
    return answers, previous


def test_a_conflict_choice_beside_a_confirmation_keeps_each_collection_by_its_own_ids():
    answers, previous = _backlog_conflict()
    analysis = run_extract(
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


def test_the_proposal_question_copied_as_reworded_on_request_changes_nothing():
    confirm, previous = confirm_all()
    previous.question_help = [
        QuestionHelp(
            asked=confirm.question,
            question="Are the proposals OK?",
            options=[],
            question_id=confirm.id,
        ),
    ]
    previous.summary = "Sales and Ops quote."
    analysis = run_extract(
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
    assert {item.field: item.status for item in analysis.partial_fields}[
        "users_actors"
    ] is PartialStatus.PROPOSED
    assert analysis.summary == "Sales and Ops quote."


def test_the_proposal_question_copied_alone_writes_no_partial_list():
    _, previous = confirm_all()
    previous.extracted_fields = ProblemFields(users_actors=["Sales", "TBD"])
    analysis = run_extract(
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
    confirm, previous = confirm_all()
    previous.question_help = [
        QuestionHelp(
            asked=confirm.question,
            question="Are the proposals OK?",
            options=[],
            question_id=confirm.id,
        ),
    ]
    analysis = run_extract(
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


def test_another_question_worded_as_the_proposal_question_neither_confirms_nor_blocks():
    confirm, previous = confirm_all()
    options = PROPOSAL_QUESTION.options[Language.EN]
    twin = OpenQuestionItem(id="q-m", question=confirm.question, options=list(options))
    previous.open_questions = [confirm, twin]
    clicked = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message="", open_questions=[twin]),
        previous=previous,
        answers=[click_on(twin, options[0])],
    )
    assert {item.field: item.status for item in clicked.partial_fields}[
        "users_actors"
    ] is PartialStatus.PROPOSED
    # The analysis may not ask the proposal question itself.
    assert [q.id for q in clicked.open_questions].count("q-m") == 0
    typed = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        user_text=options[0],
        answers=[click_on(twin, options[1])],
    )
    assert "users_actors" not in {item.field for item in typed.partial_fields}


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
    analysis = run_extract(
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
    confirm, previous = confirm_all()
    out = OpenQuestionItem(id="q-o", question="Which tool stays out?", field="non_goals")
    previous.open_questions = [confirm, out]
    option = PROPOSAL_QUESTION.options[Language.EN][0]
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        user_text=option,
        answers=[click_on(out, "The CRM")],
    )
    assert (confirm.id, option) in [(item.question_id, item.answer) for item in analysis.clarifications]


def test_confirming_a_proposal_leaves_open_what_was_still_open_on_it():
    confirm, previous = confirm_all()
    previous.partial_fields = {
        "users_actors": PartialCoverage(status=PartialStatus.PROPOSED, detail="approver to name"),
    }
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[click_on(confirm, PROPOSAL_QUESTION.options[Language.EN][0])],
    )
    assert _reasons(analysis)["users_actors"] == "approver to name"


def test_confirming_every_proposal_from_an_older_question_writes_nothing_else():
    confirm = OpenQuestionItem(
        id="gate:" + "a" * 31,
        question=PROPOSAL_QUESTION.question[Language.EN],
        options=list(PROPOSAL_QUESTION.options[Language.EN]),
    )
    _, previous = _proposed_users()
    previous.open_questions = [confirm]
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(hypotheses=["The CRM stays"]),
        ),
        previous=previous,
        answers=[click_on(confirm, PROPOSAL_QUESTION.options[Language.EN][0])],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True) == {"users_actors": ["Ops"]}
    assert _reasons(analysis) == {}


def test_a_suggested_answer_the_model_writes_without_its_final_period_still_replaces_the_proposal():
    what = OpenQuestionItem(id="q-p", question="What is the problem?", field="problem_statement")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[what],
        question_help=[suggested_help(what, "Quotes get lost.")],
        extracted_fields=ProblemFields(problem_statement="Leads wait."),
        partial_fields={"problem_statement": PartialCoverage(status=PartialStatus.PROPOSED)},
    )
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(problem_statement="Quotes get lost"),
        ),
        previous=previous,
        answers=[click_on(what, "Quotes get lost.")],
    )
    assert "problem_statement" not in _reasons(analysis)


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
        partial_fields={"problem_statement": PartialCoverage(status=PartialStatus.PROPOSED)},
    )
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            confirmed_fields=["problem_statement", "users_actors"],
        ),
        previous=previous,
        answers=[click_on(confirm, "Yes")],
    )
    assert "problem_statement" not in {item.field for item in analysis.partial_fields}


def test_a_typed_confirmation_with_no_proposal_open_settles_no_question():
    who = OpenQuestionItem(id="q-1", question="Who uses it?", field="users_actors")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[who],
        extracted_fields=ProblemFields(problem_statement="Quotes get lost."),
    )
    analysis = run_extract(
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


def test_a_click_adding_an_item_never_confirms_what_is_still_open_on_its_list():
    clear = OpenQuestionItem(
        id="q-c",
        question="Which point is also clear?",
        field="clear_points",
        options=["Quotes are emailed"],
        options_are_items=True,
    )
    previous = StageState(
        stage=Stage.STAGE_0_PITCH,
        open_questions=[clear],
        extracted_fields=PitchFields(pitch_summary="Quote tool", clear_points=["Sales use it"]),
        partial_fields={"clear_points": PartialCoverage(detail="Who signs the quotes is unknown.")},
    )
    analysis = run_extract(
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
        answers=[click_on(clear, "Quotes are emailed")],
    )
    reasons = {item.field: item.reason for item in analysis.partial_fields}
    assert reasons.get("clear_points") == "Who signs the quotes is unknown."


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
        question_help=[suggested_help(clear, "Quotes are emailed")],
        extracted_fields=PitchFields(pitch_summary="Quote tool", clear_points=["Sales use it"]),
        partial_fields={"clear_points": PartialCoverage(detail="Who signs the quotes is unknown.")},
    )
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            confirmed_fields=["clear_points"],
        ),
        previous=previous,
        answers=[click_on(clear, "Quotes are emailed")],
    )
    assert "Quotes are emailed" in (analysis.extracted_fields.model_dump().get("clear_points") or [])
    reasons = {item.field: item.reason for item in analysis.partial_fields}
    assert reasons.get("clear_points") == "Who signs the quotes is unknown."


def test_a_typed_confirmation_beside_help_on_the_proposal_question_is_not_recorded():
    confirm, previous = confirm_all()
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        user_text=PROPOSAL_QUESTION.options[Language.EN][0],
        answers=[click_on(confirm, SUGGEST_OPTION[Language.EN])],
    )
    assert confirm.id not in {item.question_id for item in analysis.clarifications}


def test_a_click_rewriting_an_item_with_other_punctuation_never_confirms_the_detail_open_on_it():
    team = OpenQuestionItem(
        id="q-t",
        question="Which team uses it?",
        field="clear_points",
        options=["Sales use it"],
        options_are_items=True,
    )
    previous = StageState(
        stage=Stage.STAGE_0_PITCH,
        open_questions=[team],
        extracted_fields=PitchFields(pitch_summary="Quote tool", clear_points=["Sales use it"]),
        partial_fields={"clear_points": PartialCoverage(detail="Who signs the quotes is unknown.")},
    )
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=PitchFields(clear_points=["sales use it."]),
            confirmed_fields=["clear_points"],
        ),
        previous=previous,
        answers=[click_on(team, "Sales use it")],
    )
    reasons = {item.field: item.reason for item in analysis.partial_fields}
    assert reasons.get("clear_points") == "Who signs the quotes is unknown."


def test_a_structured_confirmation_survives_a_label_change(monkeypatch: pytest.MonkeyPatch):
    confirm, previous = confirm_all()
    option = confirm.options[0]
    answer = click_on(confirm, option)
    monkeypatch.setitem(PROPOSAL_QUESTION.options, Language.EN, ("Approve all these values", "Revise them"))
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[answer],
    )
    assert analysis.partial_fields == []
