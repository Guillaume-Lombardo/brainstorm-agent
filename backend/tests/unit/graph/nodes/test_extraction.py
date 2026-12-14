"""Behavior of the extraction nodes."""

from __future__ import annotations

import pytest

from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.gate_questions import gate_id
from brainstorm_agent.core.gate_wording import PROPOSAL_QUESTION
from brainstorm_agent.core.models import (
    AssistantAnalysis,
    AssumptionItem,
    Clarification,
    DecisionItem,
    FactItem,
    StageState,
)
from brainstorm_agent.core.partial_coverage import PartialCoverage, PartialStatus
from brainstorm_agent.core.questions import SIMPLER_OPTION, SUGGEST_OPTION, OpenQuestionItem
from brainstorm_agent.core.stage_contracts import (
    BacklogFields,
    BacklogItem,
    PitchFields,
    ProblemFields,
    RiskFields,
    StoryMapFields,
)
from tests.unit.graph.nodes.support import (
    _confirm_with_conflict,
    _proposed_users,
    _reasons,
    _risk,
    _server_click,
    _users_questions,
)
from tests.unit.graph.support import (
    click_on,
    conflict_stage,
    run_extract,
    suggested_help,
)


def test_a_clicked_answer_records_only_the_answer_to_each_question():
    who = OpenQuestionItem(id="q-1", question="Who uses it?")
    goal = OpenQuestionItem(id="q-2", question="Which goal?")
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, open_questions=[who, goal])
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[click_on(who, "Sales teams"), click_on(goal, "More leads")],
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
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            # A model may read the help request as an answer: the click says otherwise.
            resolved_question_ids=["q-1", "q-2"],
        ),
        previous=previous,
        answers=[
            click_on(who, SUGGEST_OPTION[Language.FR]),
            click_on(goal, SIMPLER_OPTION[Language.EN]),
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
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="Guessed",
            assistant_message="",
            # Read as information, the help request would let the model fill the field.
            extracted_fields=ProblemFields(users_actors=["Who uses it?"]),
        ),
        previous=previous,
        answers=[click_on(who, SUGGEST_OPTION[Language.EN])],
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
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[click_on(who, SIMPLER_OPTION[Language.EN])],
    )
    assert analysis.decisions == decisions


def test_a_help_request_keeps_its_question_open_whatever_the_model_returns():
    who = OpenQuestionItem(id="q-1", question="Who uses it?", blocking=True)
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, open_questions=[who])
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            open_questions=[who.model_copy(update={"status": "resolved"})],
            resolved_item_ids=["q-1"],
        ),
        previous=previous,
        answers=[click_on(who, SUGGEST_OPTION[Language.EN])],
    )
    assert [(item.id, item.status) for item in analysis.open_questions] == [("q-1", "open")]


def test_typed_text_answers_what_the_model_resolved_next_to_a_click():
    who = OpenQuestionItem(id="q-1", question="Who uses it?")
    goal = OpenQuestionItem(id="q-2", question="Which goal?")
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, open_questions=[who, goal])
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            resolved_question_ids=["q-2"],
        ),
        previous=previous,
        user_text="More qualified leads",
        answers=[click_on(who, "Sales teams")],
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
    analysis = run_extract(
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
        ("q-1", "Sales teams use it."),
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
    analysis = run_extract(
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


def test_a_clicked_suggested_answer_fills_the_field_of_its_question():
    what = OpenQuestionItem(id="q-1", question="What is the problem?", field="problem_statement")
    who = OpenQuestionItem(id="q-2", question="Who uses it?", field="users_actors")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[what, who],
        extracted_fields=ProblemFields(users_actors=["Ops"]),
        question_help=[
            suggested_help(what, "Leads wait days.", "Quotes get lost."),
            suggested_help(who, "Sales teams", "Managers"),
        ],
    )
    analysis = run_extract(
        # The model read the clicks as answers but set no field.
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[click_on(what, "Leads wait days."), click_on(who, "Sales teams")],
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
        question_help=[suggested_help(what, "Leads wait days."), suggested_help(who, "Sales teams")],
    )
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(problem_statement="Slow", users_actors=[]),
            # A default the model filled the field with leaves it: the click is the user's answer.
            assumptions=[AssumptionItem(statement="Leads are slow", default_field="problem_statement")],
        ),
        previous=previous,
        answers=[click_on(what, "Leads wait days."), click_on(who, "Sales teams")],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True) == {
        "problem_statement": "Leads wait days.",
        "users_actors": ["Sales teams"],
    }


@pytest.mark.parametrize("listed", [[], ["Managers", "TBD"]])
def test_a_clicked_suggested_answer_adds_to_the_stored_list_whatever_the_model_says(
    listed: list[str],
) -> None:
    who = OpenQuestionItem(id="q-1", question="Who uses it?", field="users_actors")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[who],
        extracted_fields=ProblemFields(users_actors=["Managers"]),
        question_help=[suggested_help(who, "Ops", "Sales teams")],
    )
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=listed),
        ),
        previous=previous,
        answers=[click_on(who, "Ops")],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True) == {"users_actors": ["Managers", "Ops"]}


def test_a_clicked_suggested_answer_writes_its_field_whatever_the_model_says():
    what = OpenQuestionItem(id="q-1", question="What is the problem?", field="problem_statement")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[what],
        question_help=[suggested_help(what, "Leads wait days.")],
    )
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(problem_statement="Leads wait days before a first call."),
        ),
        previous=previous,
        answers=[click_on(what, "Leads wait days.")],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True) == {
        "problem_statement": "Leads wait days.",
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
    help_given = suggested_help(what, "Leads wait days.").model_copy(
        update={"asked": "What is the problem?", "question": what.question},
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[what, since, who],
        question_help=[help_given],
        facts=[FactItem(statement="users_actors: Ops", field="users_actors")],
        extracted_fields=ProblemFields(users_actors=["Ops"]),
        uncertainties=["Required field `problem_statement` is still missing."],
        partial_fields={"problem_statement": PartialCoverage(detail="No problem given yet.")},
    )
    click = click_on(what, "Leads wait days.").model_copy(update={"asked": "What is the problem?"})
    analysis = run_extract(
        # The server applies the click itself: whatever the model would say is never read.
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            open_questions=[OpenQuestionItem(question="Which goals?", field="business_objectives")],
            resolved_question_ids=["q-2"],
        ),
        previous=previous,
        answers=[click],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True)["problem_statement"] == "Leads wait days."
    # The question clicked goes; the other questions stay as they were stored.
    assert [(q.id, q.field, q.blocking) for q in analysis.open_questions] == [
        ("q-2", "problem_statement", True),
        ("q-3", "users_actors", True),
    ]
    assert analysis.uncertainties == []
    assert analysis.partial_fields == []
    assert {(fact.field, fact.statement) for fact in analysis.facts} == {
        ("users_actors", "users_actors: Ops"),
        ("problem_statement", "problem_statement: Leads wait days."),
    }
    # The answer is recorded under the question as first asked, not its simpler wording.
    assert [(item.question, item.answer) for item in analysis.clarifications] == [
        ("What is the problem?", "Leads wait days."),
    ]


def test_a_click_alone_never_settles_another_question_whatever_the_model_extracted():
    who, _, previous = _users_questions()
    analysis = run_extract(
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
        answers=[click_on(who, "Ops")],
    )
    assert [q.id for q in analysis.open_questions] == ["q-2"]
    assert [(item.question_id, item.answer) for item in analysis.clarifications] == [("q-1", "Ops")]


def test_a_question_typed_text_settles_beside_a_click_is_answered_by_the_text():
    who, _, previous = _users_questions()
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            resolved_question_ids=["q-2"],
        ),
        previous=previous,
        user_text="Legal validates every request.",
        answers=[click_on(who, "Ops")],
    )
    assert analysis.open_questions == []
    # The click filled the field after the model read the text: it is not the second answer.
    assert {(item.question_id, item.answer) for item in analysis.clarifications} == {
        ("q-1", "Ops"),
        ("q-2", "Legal validates every request."),
    }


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
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message="", contradictions=[]),
        previous=previous,
        answers=[click_on(conflict, "The most recent statement")],
    )
    assert analysis.contradictions == []


def test_a_promise_to_explain_the_conflict_fills_no_field():
    conflict, previous = conflict_stage(gate_id("contradictions", "Ops pay vs Sales pay"))
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(constraints=["Keep data 30 days"]),
            facts=[FactItem(statement="constraints: Keep data 30 days", field="constraints")],
        ),
        previous=previous,
        answers=[click_on(conflict, "Both, depending on the context: I will explain")],
    )
    assert "constraints" not in analysis.extracted_fields.model_dump(exclude_none=True)
    assert "constraints" not in {fact.field for fact in analysis.facts}
    assert analysis.contradictions == previous.contradictions


def test_a_promise_to_explain_an_older_conflict_question_fills_no_field():
    conflict, previous = conflict_stage("gate:" + "b" * 31)
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(constraints=["Keep data 30 days"]),
            facts=[FactItem(statement="constraints: Keep data 30 days", field="constraints")],
        ),
        previous=previous,
        answers=[click_on(conflict, "Both, depending on the context: I will explain")],
    )
    assert "constraints" not in analysis.extracted_fields.model_dump(exclude_none=True)
    assert "constraints" not in {fact.field for fact in analysis.facts}
    assert analysis.contradictions == previous.contradictions


def test_a_promise_to_explain_the_conflict_leaves_it_standing():
    conflict, previous = conflict_stage(gate_id("contradictions", "Ops pay vs Sales pay"))
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message="", contradictions=[]),
        previous=previous,
        answers=[click_on(conflict, "Both, depending on the context: I will explain")],
    )
    assert analysis.contradictions == ["Ops pay vs Sales pay"]


def test_an_answer_to_a_conflict_question_saved_by_an_older_version_settles_it():
    conflict, previous = conflict_stage("gate:contradictions")
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message="", contradictions=[]),
        previous=previous,
        answers=[click_on(conflict, "The most recent statement")],
    )
    assert analysis.contradictions == []


def test_a_suggested_answer_added_to_a_proposed_list_keeps_it_to_confirm():
    who, previous = _proposed_users()
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[click_on(who, "Sales")],
    )
    assert "Sales" in analysis.extracted_fields.model_dump(exclude_none=True)["users_actors"]
    assert _reasons(analysis)["users_actors"] == PartialCoverage(status=PartialStatus.PROPOSED).reason


def test_a_suggested_answer_replacing_a_proposed_text_settles_it():
    what = OpenQuestionItem(id="q-p", question="What is the problem?", field="problem_statement")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[what],
        question_help=[suggested_help(what, "Quotes get lost")],
        extracted_fields=ProblemFields(problem_statement="Leads wait."),
        partial_fields={"problem_statement": PartialCoverage(status=PartialStatus.PROPOSED)},
    )
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[click_on(what, "Quotes get lost")],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True)["problem_statement"] == "Quotes get lost"
    assert "problem_statement" not in _reasons(analysis)


def test_a_clicked_suggestion_names_the_field_its_help_fills():
    who = OpenQuestionItem(id="q-w", question="Who uses it?")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[who],
        question_help=[suggested_help(who, "Ops").model_copy(update={"field": "users_actors"})],
    )
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[click_on(who, "Ops")],
    )
    assert [(item.field, item.answer) for item in analysis.clarifications] == [("users_actors", "Ops")]


def test_a_suggested_answer_naming_one_of_the_conflicting_statements_settles_them():
    conflict, previous = conflict_stage(gate_id("contradictions", "Ops pay vs Sales pay"))
    previous.question_help = [suggested_help(conflict, "Sales pay", "Ops pay")]
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message="", contradictions=[]),
        previous=previous,
        answers=[click_on(conflict, "Sales pay")],
    )
    assert analysis.contradictions == []


def test_putting_the_conflict_off_among_suggested_answers_leaves_it_standing():
    conflict, previous = conflict_stage(gate_id("contradictions", "Ops pay vs Sales pay"))
    later = "Both, depending on the context: I will explain"
    previous.question_help = [suggested_help(conflict, later, "Sales pay")]
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message="", contradictions=[]),
        previous=previous,
        answers=[click_on(conflict, later)],
    )
    assert analysis.contradictions == ["Ops pay vs Sales pay"]


def test_putting_the_conflict_off_in_other_words_leaves_it_standing():
    conflict, previous = conflict_stage(gate_id("contradictions", "Ops pay vs Sales pay"))
    later = "both, depending on the context: I will explain."
    previous.question_help = [suggested_help(conflict, later, "Sales pay")]
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message="", contradictions=[]),
        previous=previous,
        answers=[click_on(conflict, later)],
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
        question_help=[suggested_help(who, "Manual validation")],
        extracted_fields=ProblemFields(problem_statement="Manual validation"),
        partial_fields={"problem_statement": PartialCoverage(status=PartialStatus.PROPOSED)},
    )
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[click_on(confirm, "I would rather check"), click_on(who, "Manual validation")],
    )
    assert _reasons(analysis)["problem_statement"] == PartialCoverage(status=PartialStatus.PROPOSED).reason


def test_a_section_comment_beside_a_click_answers_the_question_it_settles():
    who, _, previous = _users_questions()
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            resolved_question_ids=["q-2"],
        ),
        previous=previous,
        answers=[click_on(who, "Ops")],
        comment="Legal validates every request.",
    )
    assert analysis.open_questions == []
    assert ("q-2", "Legal validates every request.") in {
        (item.question_id, item.answer) for item in analysis.clarifications
    }


def test_choosing_the_proposed_text_leaves_open_what_was_still_open_on_it():
    scope = OpenQuestionItem(id="q-s", question="What is the problem?", field="problem_statement")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[scope],
        question_help=[suggested_help(scope, "Quotes get lost.")],
        extracted_fields=ProblemFields(problem_statement="Quotes get lost."),
        partial_fields={
            "problem_statement": PartialCoverage(
                status=PartialStatus.PROPOSED,
                detail="share of quotes to measure",
            ),
        },
    )
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(problem_statement="Quotes get lost."),
        ),
        previous=previous,
        answers=[click_on(scope, "Quotes get lost.")],
    )
    assert _reasons(analysis)["problem_statement"] == "share of quotes to measure"


def test_a_click_on_another_field_leaves_open_what_is_open_on_a_field_repeated_as_it_was():
    crm = OpenQuestionItem(
        id="q-c",
        question="What stays out?",
        field="non_goals",
        options=["Keep the CRM"],
        options_are_items=True,
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[crm],
        extracted_fields=ProblemFields(users_actors=["Sales", "Ops"]),
        partial_fields={"users_actors": PartialCoverage(detail="approver to name")},
    )
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Sales", "Ops"], non_goals=["Keep the CRM"]),
        ),
        previous=previous,
        answers=[click_on(crm, "Keep the CRM")],
    )
    assert _reasons(analysis)["users_actors"] == "approver to name"


def test_a_text_repeated_without_its_final_period_keeps_what_is_open_on_it():
    crm = OpenQuestionItem(
        id="q-c",
        question="What stays out?",
        field="non_goals",
        options=["Keep the CRM"],
        options_are_items=True,
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[crm],
        extracted_fields=ProblemFields(problem_statement="Quotes get lost."),
        partial_fields={"problem_statement": PartialCoverage(detail="share of quotes to measure")},
    )
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(problem_statement="Quotes get lost", non_goals=["Keep the CRM"]),
        ),
        previous=previous,
        answers=[click_on(crm, "Keep the CRM")],
    )
    assert _reasons(analysis)["problem_statement"] == "share of quotes to measure"


def test_choosing_the_proposed_text_without_its_period_leaves_open_what_was_open_on_it():
    scope = OpenQuestionItem(id="q-s", question="What is the problem?", field="problem_statement")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[scope],
        question_help=[suggested_help(scope, "Quotes get lost")],
        extracted_fields=ProblemFields(problem_statement="Quotes get lost."),
        partial_fields={
            "problem_statement": PartialCoverage(
                status=PartialStatus.PROPOSED,
                detail="share of quotes to measure",
            ),
        },
    )
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(problem_statement="Quotes get lost"),
        ),
        previous=previous,
        answers=[click_on(scope, "Quotes get lost")],
    )
    assert _reasons(analysis)["problem_statement"] == "share of quotes to measure"


@pytest.mark.parametrize("how", ["suggested", "older"])
def test_settling_a_conflict_states_what_it_settles(how: str):
    if how == "suggested":
        conflict, previous = conflict_stage(gate_id("contradictions", "Ops pay vs Sales pay"))
        previous.question_help = [suggested_help(conflict, "Ops pay")]
        option = "Ops pay"
    else:
        conflict, previous = conflict_stage("gate:" + "c" * 31)
        option = "The most recent statement"
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(constraints=["Ops pay for the tool"]),
            facts=[FactItem(statement="constraints: Ops pay for the tool", field="constraints")],
        ),
        previous=previous,
        answers=[click_on(conflict, option)],
    )
    assert "constraints" not in _reasons(analysis)
    assert "constraints" in {fact.field for fact in analysis.facts}


def test_choosing_a_conflicting_statement_settles_the_proposed_text_it_changes():
    conflict = OpenQuestionItem(
        id=gate_id("contradictions", "transfer"),
        question="These statements conflict: Quotes vanish before the transfer vs Quotes vanish after the "
        "transfer. Which one is correct?",
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[conflict],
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
        answers=[click_on(conflict, "Quotes vanish after the transfer")],
    )
    assert analysis.contradictions == []
    assert "problem_statement" not in _reasons(analysis)


def test_a_click_keeps_the_facts_of_a_text_repeated_without_its_period():
    who = OpenQuestionItem(
        id="q-1",
        question="Who uses it?",
        field="users_actors",
        options=["Ops"],
        options_are_items=True,
    )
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
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Ops"], problem_statement="Quotes get lost"),
        ),
        previous=previous,
        answers=[click_on(who, "Ops")],
    )
    assert "f-p" in {fact.id for fact in analysis.facts}
    assert analysis.extracted_fields.model_dump(exclude_none=True)["problem_statement"] == "Quotes get lost."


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
    analysis = run_extract(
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


def test_a_click_on_another_question_of_a_field_keeps_what_is_still_open_on_it():
    metric = OpenQuestionItem(
        id="q-m",
        question="Which metric to display?",
        field="measurable_objectives",
        options=["Turnaround time", "Quote count"],
        options_are_items=True,
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[metric],
        extracted_fields=ProblemFields(measurable_objectives=["Quotes within 2 days"]),
        partial_fields={"measurable_objectives": PartialCoverage(detail="The peak-time target is unknown.")},
    )
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(measurable_objectives=["Quotes within 2 days"]),
        ),
        previous=previous,
        answers=[click_on(metric, "Turnaround time")],
    )
    reasons = {item.field: item.reason for item in analysis.partial_fields}
    assert reasons.get("measurable_objectives") == "The peak-time target is unknown."


def test_a_suggested_answer_to_a_rule_question_fills_no_other_field():
    figures = OpenQuestionItem(
        id=gate_id("measurable_objectives", "objectives"),
        question="Which figure or target value makes each objective measurable?",
        field="measurable_objectives",
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[figures],
        question_help=[suggested_help(figures, "Halve the quote time")],
    )
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(initial_risks=["Sales ignore the tool"]),
            facts=[FactItem(statement="initial_risks: Sales ignore the tool", field="initial_risks")],
        ),
        previous=previous,
        answers=[click_on(figures, "Halve the quote time")],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True) == {
        "measurable_objectives": ["Halve the quote time"],
    }
    assert "initial_risks" not in {fact.field for fact in analysis.facts}


def test_an_answer_to_a_question_on_several_fields_fills_them():
    pilot = OpenQuestionItem(id="q-x", question="Who runs the pilot, and where is its data hosted?")
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, open_questions=[pilot])
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Ops"], constraints=["EU hosting only"]),
        ),
        previous=previous,
        answers=[click_on(pilot, "Ops, EU hosting only")],
    )
    fields = analysis.extracted_fields.model_dump(exclude_none=True)
    assert fields["users_actors"] == ["Ops"]
    assert fields["constraints"] == ["EU hosting only"]


def test_a_suggested_answer_the_model_rewords_still_replaces_the_proposed_text():
    what = OpenQuestionItem(id="q-p", question="What is the problem?", field="problem_statement")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[what],
        question_help=[suggested_help(what, "Quotes get lost")],
        extracted_fields=ProblemFields(problem_statement="Leads wait."),
        partial_fields={"problem_statement": PartialCoverage(status=PartialStatus.PROPOSED)},
    )
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(problem_statement="The team loses track of quotes"),
        ),
        previous=previous,
        answers=[click_on(what, "Quotes get lost")],
    )
    assert "problem_statement" not in _reasons(analysis)


def test_a_comment_and_typed_text_beside_a_click_both_answer():
    who, _, previous = _users_questions()
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            resolved_question_ids=["q-2"],
        ),
        previous=previous,
        user_text="Keep an audit log.",
        answers=[click_on(who, "Ops")],
        comment="Legal validates every request.",
    )
    [answer] = [item.answer for item in analysis.clarifications if item.question_id == "q-2"]
    assert "Legal validates every request." in answer


def test_choosing_the_proposed_text_among_suggested_answers_settles_it():
    what = OpenQuestionItem(id="q-p", question="Which problem should we keep?", field="problem_statement")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[what],
        question_help=[suggested_help(what, "Leads wait.", "Quotes get lost")],
        extracted_fields=ProblemFields(problem_statement="Leads wait."),
        partial_fields={"problem_statement": PartialCoverage(status=PartialStatus.PROPOSED)},
    )
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[click_on(what, "Leads wait.")],
    )
    assert "problem_statement" not in _reasons(analysis)


def test_text_beside_a_click_whose_field_comes_from_its_help_answers_the_other_question():
    who = OpenQuestionItem(id="q-1", question="Who uses it?")
    validates = OpenQuestionItem(id="q-2", question="Who validates?", field="users_actors")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[who, validates],
        question_help=[suggested_help(who, "Ops", "Sales").model_copy(update={"field": "users_actors"})],
    )
    analysis = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            extracted_fields=ProblemFields(users_actors=["Ops"]),
            resolved_question_ids=["q-2"],
        ),
        previous=previous,
        user_text="Legal validates every request.",
        answers=[click_on(who, "Ops")],
    )
    assert {(item.question_id, item.answer) for item in analysis.clarifications} == {
        ("q-1", "Ops"),
        ("q-2", "Legal validates every request."),
    }


def test_a_question_typed_text_settles_on_the_clicked_field_is_answered_by_the_text():
    who, _, previous = _users_questions()
    analysis = run_extract(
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
        answers=[click_on(who, "Ops")],
    )
    assert {(item.question_id, item.answer) for item in analysis.clarifications} == {
        ("q-1", "Ops"),
        ("q-2", "Legal validates every request."),
    }


def test_an_action_option_of_a_question_about_no_field_fills_no_field():
    scope = OpenQuestionItem(
        id="q-1",
        question="These stories are not capabilities yet.",
        options=["Add them to the capabilities", "Drop them from the scope"],
    )
    previous = StageState(stage=Stage.STAGE_2_USER_STORY_MAPPING, open_questions=[scope])
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[click_on(scope, "Add them to the capabilities")],
    )
    assert analysis.extracted_fields == StoryMapFields()


def test_an_answer_to_a_closed_question_resolves_nothing():
    who = OpenQuestionItem(id="q-1", question="Who uses it?")
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, open_questions=[who])
    gone = OpenQuestionItem(id="q-9", question="Which goal?")
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[click_on(gone, "More leads")],
    )
    assert analysis.clarifications == []
    assert [item.id for item in analysis.open_questions] == ["q-1"]


def test_a_click_adding_an_item_to_a_list_field_keeps_what_is_still_open_on_it():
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
        ),
        previous=previous,
        answers=[click_on(clear, "Quotes are emailed")],
    )
    reasons = {item.field: item.reason for item in analysis.partial_fields}
    assert reasons.get("clear_points") == "Who signs the quotes is unknown."


@pytest.mark.parametrize(
    "said",
    [PROPOSAL_QUESTION.question[Language.EN], PROPOSAL_QUESTION.options[Language.EN][0]],
    ids=["question", "confirmation"],
)
def test_a_turn_that_says_nothing_on_a_stage_never_analysed_writes_nothing(said: str):
    analysis = run_extract(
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


def test_a_click_is_not_asked_again_under_another_id():
    owner = OpenQuestionItem(
        id="q-o",
        question="Who owns the process?",
        field="users_actors",
        options=["Sales team", "Ops team"],
        options_are_items=True,
    )
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[owner],
        extracted_fields=ProblemFields(problem_statement="Quotes get lost."),
    )
    analysis = run_extract(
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
        answers=[click_on(owner, "Sales team")],
    )
    assert "Who owns the process?" not in [q.question for q in analysis.open_questions]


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
    analysis = run_extract(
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


def test_an_item_added_to_a_proposed_list_states_no_fact_on_the_list():
    previous, click = _server_click("offered")
    previous.extracted_fields = ProblemFields(users_actors=["Ops"])
    previous.partial_fields = {"users_actors": PartialCoverage(status=PartialStatus.PROPOSED)}
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        answers=[click],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True) == {"users_actors": ["Ops", "Sales"]}
    assert {item.field: item.status for item in analysis.partial_fields}[
        "users_actors"
    ] is PartialStatus.PROPOSED
    assert [fact.statement for fact in analysis.facts if fact.field == "users_actors"] == []


def test_an_item_clicked_beside_typed_text_leaves_its_proposed_list_to_confirm():
    previous, click = _server_click("offered")
    previous.extracted_fields = ProblemFields(users_actors=["Ops"])
    previous.partial_fields = {"users_actors": PartialCoverage(status=PartialStatus.PROPOSED)}
    analysis = run_extract(
        AssistantAnalysis(stage=previous.stage, summary="", assistant_message=""),
        previous=previous,
        user_text="The budget is 15k.",
        answers=[click],
    )
    assert analysis.extracted_fields.model_dump(exclude_none=True) == {"users_actors": ["Ops", "Sales"]}
    assert {item.field: item.status for item in analysis.partial_fields}[
        "users_actors"
    ] is PartialStatus.PROPOSED
    assert [fact.statement for fact in analysis.facts if fact.field == "users_actors"] == []
