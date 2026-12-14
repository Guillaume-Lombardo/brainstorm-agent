from __future__ import annotations

from datetime import UTC, datetime

import pytest

from brainstorm_agent.core.document_sections import ItemKind, SectionKind
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.gate_wording import DEFAULT_OPTIONS, MISSING_WHY
from brainstorm_agent.core.models import (
    AssistantAnalysis,
    AssumptionItem,
    Clarification,
    DecisionItem,
    FactItem,
    RiskItem,
    StageState,
    StageValidationResult,
)
from brainstorm_agent.core.partial_coverage import PartialCoverage
from brainstorm_agent.core.questions import OpenQuestionItem
from brainstorm_agent.core.stage_contracts import (
    BacklogFields,
    BacklogItem,
    EventFields,
    PitchFields,
    ProblemFields,
    RiskField,
    RiskFields,
)
from brainstorm_agent.core.validation import validate_stage
from brainstorm_agent.services.markdown import MarkdownRenderer, format_field_value


def test_markdown_renderer_emits_required_sections() -> None:
    renderer = MarkdownRenderer()

    markdown = renderer.render(
        stage=Stage.STAGE_0_PITCH,
        analysis=AssistantAnalysis(
            summary="Pitch clarified.",
            assistant_message="Please confirm the user segment.",
            facts=[FactItem(statement="The project targets B2B teams.")],
            uncertainties=["ICP remains broad."],
            open_questions=[OpenQuestionItem(question="Who buys the product?", blocking=True)],
        ),
        validation=StageValidationResult(
            stage=Stage.STAGE_0_PITCH,
            stage_is_clear_enough=False,
            transition_decision_reason="Target users remain unclear.",
        ),
    )

    assert "# Structured Summary" in markdown
    assert "\n## Open Questions and Uncertainties\n" in markdown
    assert "# Stage Deliverable" in markdown
    assert "### Facts" in markdown
    # Each gap is said once: no second list of the same questions.
    assert markdown.count("Who buys the product?") == 1
    assert "# Questions to Continue" not in markdown
    assert "### Open Questions" not in markdown
    # Parts with nothing to say are left out instead of saying so.
    assert "### Assumptions" not in markdown
    assert "### Decisions" not in markdown
    assert "### Risks" not in markdown
    assert "None" not in markdown


def test_gaps_skip_a_missing_field_already_asked_and_the_help_options() -> None:
    markdown = MarkdownRenderer().render(
        stage=Stage.STAGE_0_PITCH,
        analysis=AssistantAnalysis(
            summary="Pitch.",
            assistant_message="Thanks.",
            uncertainties=[
                "Required field `clear_points` is still missing.",
                "Required field `ambiguities` is still missing.",
            ],
            open_questions=[
                OpenQuestionItem(
                    question="Which points are settled?",
                    why_it_matters=None,
                    field="clear_points",
                    options=list(DEFAULT_OPTIONS[Language.EN]),
                    recommended_option=DEFAULT_OPTIONS[Language.EN][0],
                ),
            ],
        ),
        validation=StageValidationResult(stage=Stage.STAGE_0_PITCH, transition_decision_reason="Open."),
    )

    gaps = markdown.split("# Open Questions and Uncertainties")[1].split("# Stage Deliverable")[0]
    assert "clear_points" not in gaps
    assert "- Ambiguities (missing)" in gaps
    # Help options are actions of the interface: the document neither lists nor recommends them.
    # A question has its own bullet: the interface tells it from an uncertainty quoting options.
    assert "* Which points are settled? (blocking)\n" in gaps
    assert "Options" not in gaps
    assert "Recommended" not in gaps


def test_french_gaps_localize_required_fields_and_preserve_free_text() -> None:
    markdown = MarkdownRenderer.render(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        analysis=AssistantAnalysis(
            summary="Une précision reste à apporter.",
            assistant_message="Précisez les contraintes.",
            uncertainties=[
                "Required field `constraints` is still missing.",
                "The budget may vary across regions.",
            ],
        ),
        validation=StageValidationResult(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            transition_decision_reason="Open.",
        ),
        language=Language.FR,
    )

    assert "- Contraintes (manquant)" in markdown
    assert "- The budget may vary across regions." in markdown
    assert "`constraints`" not in markdown


def test_a_manually_edited_benchmark_prefixed_decision_keeps_its_rationale() -> None:
    markdown = MarkdownRenderer.render(
        stage=Stage.STAGE_0_PITCH,
        analysis=AssistantAnalysis(
            summary="The owner edited the pitch.",
            assistant_message="Pitch updated.",
            decisions=[
                DecisionItem(
                    id="benchmark:manuel",
                    statement="Start with a pilot",
                    rationale="The team has two weeks",
                ),
            ],
        ),
        validation=StageValidationResult(stage=Stage.STAGE_0_PITCH, transition_decision_reason="Open."),
    )

    assert "Start with a pilot (The team has two weeks)" in markdown


def test_a_stage_with_no_gap_has_no_gap_section() -> None:
    markdown = MarkdownRenderer().render(
        stage=Stage.STAGE_0_PITCH,
        analysis=AssistantAnalysis(summary="Pitch.", assistant_message="Thanks."),
        validation=StageValidationResult(stage=Stage.STAGE_0_PITCH, transition_decision_reason="Done."),
    )

    assert "Open Questions" not in markdown
    assert "### Readiness" in markdown
    blank = MarkdownRenderer().render(
        stage=Stage.STAGE_0_PITCH,
        analysis=AssistantAnalysis(summary="Pitch.", assistant_message="Thanks.", uncertainties=["", "  "]),
        validation=StageValidationResult(stage=Stage.STAGE_0_PITCH, transition_decision_reason="Done."),
    )
    # A blank uncertainty says nothing.
    assert "Open Questions" not in blank
    assert "### Transition Decision" in markdown


def test_stage_fields_are_written_as_text_not_python_values() -> None:
    renderer = MarkdownRenderer()

    markdown = renderer.render(
        stage=Stage.STAGE_0_PITCH,
        analysis=AssistantAnalysis(
            summary="Pitch clarified.",
            assistant_message="Thanks.",
            extracted_fields=PitchFields(
                pitch_summary="A meal planner",
                clear_points=["weekly plan", "shopping list"],
            ),
        ),
        validation=StageValidationResult(
            stage=Stage.STAGE_0_PITCH,
            stage_is_clear_enough=False,
            transition_decision_reason="Ambiguities remain.",
        ),
    )

    assert "- Pitch summary: A meal planner" in markdown
    assert "- What is clear: weekly plan; shopping list" in markdown
    assert "['" not in markdown
    # An empty value says nothing: neither its line nor, alone, its part is written.
    empty = renderer.render(
        stage=Stage.STAGE_0_PITCH,
        analysis=AssistantAnalysis(
            summary="Pitch.",
            assistant_message="Thanks.",
            extracted_fields=PitchFields(clear_points=[]),
        ),
        validation=StageValidationResult(stage=Stage.STAGE_0_PITCH, transition_decision_reason="Open."),
    )
    assert "### Stage Fields" not in empty


def test_field_values_are_flattened_to_readable_text() -> None:
    assert format_field_value(["a", "b"]) == "a; b"
    # A blank item says nothing: a list of them is empty.
    assert not format_field_value(["", " "])
    assert format_field_value(["a", " ", "b"]) == "a; b"
    assert format_field_value(value=True) == "yes"
    assert format_field_value([{"title": "Login", "risky": False}]) == "title: Login, risky: no"


def test_question_lines_skip_the_generic_reason_and_python_lists() -> None:
    markdown = MarkdownRenderer().render(
        stage=Stage.STAGE_0_PITCH,
        analysis=AssistantAnalysis(
            summary="Pitch.",
            assistant_message="Thanks.",
            open_questions=[
                OpenQuestionItem(
                    question="Who buys it?",
                    why_it_matters=MISSING_WHY[Language.FR],
                    options=["Teams", "Shops"],
                    recommended_option="Teams",
                ),
                OpenQuestionItem(question="Which price?", why_it_matters="Sets the margin.", blocking=False),
            ],
            clarifications=[
                Clarification(
                    question_id="q",
                    question="Who uses it?",
                    answer="Sales",
                    created_at=datetime(2026, 12, 11, 20, 5, 42, 123456, tzinfo=UTC),
                ),
                # The same answer given again, to a question written on two lines.
                Clarification(question_id="q", question="Who uses it?", answer="Sales"),
                Clarification(question_id="r", question="Which\nprice?", answer="Low"),
            ],
        ),
        validation=StageValidationResult(
            stage=Stage.STAGE_0_PITCH,
            transition_decision_reason="Open.",
        ),
    )

    assert "* Who buys it? (blocking) | Options: Teams; Shops | Recommended: Teams" in markdown
    assert "* Which price?: Sets the margin.\n" in markdown
    assert "### Clarifications\n\n- Q: Who uses it? / A: Sales\n- Q: Which\n  price? / A: Low\n\n" in markdown
    assert "->" not in markdown


def test_questions_answered_by_the_same_text_share_one_clarification() -> None:
    typed = "Sales teams use it; leads wait days."
    markdown = MarkdownRenderer().render(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        analysis=AssistantAnalysis(
            summary="Framing.",
            assistant_message="Thanks.",
            clarifications=[
                Clarification(question_id="q", question="Who uses it?", answer=typed),
                Clarification(question_id="r", question="What is the problem?", answer=typed),
                Clarification(question_id="s", question="Which price?", answer="Low"),
                # Stored by an older version: the message again, for a question already listed.
                Clarification(question_id="q", question="Who uses it?", answer=typed),
            ],
        ),
        validation=StageValidationResult(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            transition_decision_reason="Open.",
        ),
    )

    assert (
        "### Clarifications\n\n"
        f"- Q: Who uses it? / What is the problem? / A: {typed}\n"
        "- Q: Which price? / A: Low\n\n"
    ) in markdown


def test_only_an_answer_a_fact_states_whole_is_not_listed_again_as_a_clarification() -> None:
    markdown = MarkdownRenderer().render(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        analysis=AssistantAnalysis(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            summary="Framing.",
            assistant_message="Thanks.",
            extracted_fields=ProblemFields(
                problem_statement="Leads wait days; quotes get lost.",
                users_actors=["Ops; after legal review", "Sales"],
                measurable_objectives=["Grow"],
            ),
            facts=[
                FactItem(
                    statement="problem_statement: Leads wait days; quotes get lost.",
                    field="problem_statement",
                ),
                FactItem(statement="users_actors: Ops; after legal review; Sales", field="users_actors"),
                FactItem(statement="event_storming_relevant: yes", field="event_storming_relevant"),
            ],
            clarifications=[
                Clarification(
                    question_id="q",
                    question="What is the problem?",
                    answer="Leads wait days; quotes get lost",
                    field="problem_statement",
                ),
                # A fact on a whole list states none of its items alone: which one first, say.
                Clarification(
                    question_id="r",
                    question="Who uses it?",
                    answer="Ops; after legal review",
                    field="users_actors",
                ),
                Clarification(
                    question_id="w",
                    question="Who else uses it?",
                    answer="Sales",
                    field="users_actors",
                ),
                # A part of one item, or of a text field, is not its value.
                Clarification(question_id="x", question="Who first?", answer="Ops", field="users_actors"),
                Clarification(
                    question_id="t",
                    question="Since when?",
                    answer="Quotes get lost",
                    field="problem_statement",
                ),
                # The same words as a fact on another field, or on no field, say something else.
                Clarification(question_id="s", question="Keep a history?", answer="Yes", field="constraints"),
                Clarification(question_id="u", question="Who pays?", answer="Ops"),
                # The field holds it, but no fact on the field says it.
                Clarification(
                    question_id="v",
                    question="Which goal?",
                    answer="Grow",
                    field="business_objectives",
                ),
            ],
        ),
        validation=StageValidationResult(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            transition_decision_reason="Open.",
        ),
    )

    assert (
        "### Clarifications\n\n"
        "- Q: Who uses it? / A: Ops; after legal review\n"
        "- Q: Who else uses it? / A: Sales\n"
        "- Q: Who first? / Who pays? / A: Ops\n"
        "- Q: Since when? / A: Quotes get lost\n"
        "- Q: Keep a history? / A: Yes\n"
        "- Q: Which goal? / A: Grow\n\n"
    ) in markdown


def test_the_fact_on_a_one_item_list_never_hides_an_answer_to_another_question_on_it() -> None:
    markdown = MarkdownRenderer().render(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        analysis=AssistantAnalysis(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            summary="Framing.",
            assistant_message="Thanks.",
            extracted_fields=ProblemFields(users_actors=["Ops"]),
            facts=[FactItem(statement="users_actors: Ops", field="users_actors")],
            clarifications=[
                Clarification(
                    question_id="q",
                    question="Who validates requests?",
                    answer="Ops",
                    field="users_actors",
                ),
            ],
        ),
        validation=StageValidationResult(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            transition_decision_reason="Open.",
        ),
    )

    assert "- Q: Who validates requests? / A: Ops\n" in markdown


def test_a_yes_or_no_field_never_hides_an_answer_that_reads_yes_or_no() -> None:
    events = Stage.STAGE_3_EVENT_STORMING
    markdown = MarkdownRenderer().render(
        stage=events,
        analysis=AssistantAnalysis(
            stage=events,
            summary="Events.",
            assistant_message="Thanks.",
            extracted_fields=EventFields(event_storming_relevant=False),
            facts=[FactItem(statement="event_storming_relevant: no", field="event_storming_relevant")],
            clarifications=[
                Clarification(
                    question_id="q",
                    question="Should we reconsider skipping event storming?",
                    answer="No",
                    field="event_storming_relevant",
                ),
            ],
        ),
        validation=StageValidationResult(stage=events, transition_decision_reason="Open."),
    )

    assert "- Q: Should we reconsider skipping event storming? / A: No\n" in markdown


def test_a_stage_with_no_summary_and_no_gap_has_no_summary_part() -> None:
    markdown = MarkdownRenderer().render(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        analysis=AssistantAnalysis(summary="", assistant_message="Thanks."),
        validation=StageValidationResult(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            transition_decision_reason="Done.",
        ),
    )

    assert "# Structured Summary" not in markdown
    assert markdown.startswith("# Stage Deliverable")


def test_a_gap_written_on_several_lines_stays_in_its_bullet() -> None:
    markdown = MarkdownRenderer().render(
        stage=Stage.STAGE_0_PITCH,
        analysis=AssistantAnalysis(
            summary="Pitch.",
            assistant_message="Thanks.",
            uncertainties=["Approval is unclear:\n* Who approves? | Options: A; B\n# Not a heading"],
        ),
        validation=StageValidationResult(stage=Stage.STAGE_0_PITCH, transition_decision_reason="Open."),
    )

    # Its next lines are indented: no reader takes them for a question or a heading.
    assert "- Approval is unclear:\n  * Who approves? | Options: A; B\n  # Not a heading\n" in markdown


def test_a_multiline_question_keeps_its_options_in_the_same_item() -> None:
    markdown = MarkdownRenderer().render(
        stage=Stage.STAGE_0_PITCH,
        analysis=AssistantAnalysis(
            summary="Pitch.",
            assistant_message="Thanks.",
            open_questions=[
                OpenQuestionItem(
                    question="How often?",
                    why_it_matters="It sets the load.\nAnd the cost.",
                    options=["Daily", "Weekly"],
                ),
            ],
        ),
        validation=StageValidationResult(stage=Stage.STAGE_0_PITCH, transition_decision_reason="Open."),
    )

    # The interface hides the options of a shown question on its line: they stay on it.
    assert (
        "* How often? (blocking): It sets the load.\n  And the cost. | Options: Daily; Weekly\n" in markdown
    )


def test_a_fact_that_only_repeats_a_stage_field_line_is_not_listed_twice() -> None:
    markdown = MarkdownRenderer().render(
        stage=Stage.STAGE_0_PITCH,
        analysis=AssistantAnalysis(
            stage=Stage.STAGE_0_PITCH,
            summary="Pitch.",
            assistant_message="Thanks.",
            extracted_fields=PitchFields(pitch_summary="Quote tool for Sales"),
            facts=[
                FactItem(statement="pitch_summary: Quote tool for Sales", field="pitch_summary"),
                FactItem(statement="Sales retype every quote.", field="pitch_summary"),
            ],
        ),
        validation=StageValidationResult(stage=Stage.STAGE_0_PITCH, transition_decision_reason="Open."),
    )
    assert markdown.count("- Pitch summary: Quote tool for Sales") == 1
    assert "- Sales retype every quote." in markdown


def test_a_fact_that_only_repeats_an_item_of_its_list_field_is_not_listed() -> None:
    markdown = MarkdownRenderer().render(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        analysis=AssistantAnalysis(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            summary="Framing.",
            assistant_message="Thanks.",
            extracted_fields=ProblemFields(users_actors=["Sales"]),
            facts=[
                FactItem(statement="Sales", field="users_actors"),
                FactItem(statement="Sales retype every quote.", field="users_actors"),
            ],
        ),
        validation=StageValidationResult(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            transition_decision_reason="Open.",
        ),
    )
    assert "\n- Sales\n" not in markdown
    assert "- Sales retype every quote." in markdown


def test_a_fact_stating_an_item_of_its_list_field_by_name_is_not_listed() -> None:
    markdown = MarkdownRenderer().render(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        analysis=AssistantAnalysis(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            summary="Framing.",
            assistant_message="Thanks.",
            extracted_fields=ProblemFields(users_actors=["Sales", "Support"]),
            facts=[
                FactItem(statement="users_actors: Support", field="users_actors"),
                FactItem(statement="Users_actors : Support.", field="users_actors"),
            ],
        ),
        validation=StageValidationResult(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            transition_decision_reason="Open.",
        ),
    )
    assert "- users_actors: Support" not in markdown
    assert "- Users_actors : Support." not in markdown


def test_a_fact_stating_a_text_field_with_a_prefix_written_otherwise_is_not_listed_twice() -> None:
    markdown = MarkdownRenderer().render(
        stage=Stage.STAGE_0_PITCH,
        analysis=AssistantAnalysis(
            stage=Stage.STAGE_0_PITCH,
            summary="Pitch.",
            assistant_message="Thanks.",
            extracted_fields=PitchFields(pitch_summary="A project framing tool"),
            facts=[FactItem(statement="Pitch_summary : a project framing tool.", field="pitch_summary")],
            clarifications=[
                Clarification(
                    question_id="q",
                    question="What is it?",
                    answer="A project framing tool",
                    field="pitch_summary",
                ),
            ],
        ),
        validation=StageValidationResult(stage=Stage.STAGE_0_PITCH, transition_decision_reason="Open."),
    )
    assert "Pitch_summary : a project framing tool." not in markdown
    assert "A: A project framing tool" not in markdown
    assert markdown.count("A project framing tool") == 1


def test_a_fact_naming_no_field_that_states_one_with_a_prefix_written_otherwise_is_not_listed() -> None:
    markdown = MarkdownRenderer().render(
        stage=Stage.STAGE_0_PITCH,
        analysis=AssistantAnalysis(
            stage=Stage.STAGE_0_PITCH,
            summary="Pitch.",
            assistant_message="Thanks.",
            extracted_fields=PitchFields(pitch_summary="A project framing tool"),
            facts=[FactItem(statement="Pitch_summary : A project framing tool.")],
        ),
        validation=StageValidationResult(stage=Stage.STAGE_0_PITCH, transition_decision_reason="Open."),
    )
    assert "Pitch_summary : A project framing tool." not in markdown


def test_a_fact_naming_no_field_that_is_a_field_value_or_item_word_for_word_is_not_listed() -> None:
    markdown = MarkdownRenderer().render(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        analysis=AssistantAnalysis(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            summary="Framing.",
            assistant_message="Thanks.",
            extracted_fields=ProblemFields(
                problem_statement="Quotes get lost",
                users_actors=["Sales", "Support"],
            ),
            facts=[
                FactItem(statement="Quotes get lost."),
                FactItem(statement="Sales"),
                FactItem(statement="Sales retype every quote."),
            ],
        ),
        validation=StageValidationResult(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            transition_decision_reason="Open.",
        ),
    )
    assert "- Quotes get lost." not in markdown
    assert "\n- Sales\n" not in markdown
    assert "- Sales retype every quote." in markdown


def test_a_fact_on_a_list_field_stating_an_answer_word_for_word_is_not_repeated_as_a_clarification() -> None:
    markdown = MarkdownRenderer().render(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        analysis=AssistantAnalysis(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            summary="Framing.",
            assistant_message="Thanks.",
            extracted_fields=ProblemFields(users_actors=["Sales", "Legal"]),
            facts=[FactItem(statement="Legal validates before publishing.", field="users_actors")],
            clarifications=[
                Clarification(
                    question_id="q",
                    question="Who validates the quotes?",
                    answer="Legal validates before publishing",
                    field="users_actors",
                ),
            ],
        ),
        validation=StageValidationResult(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            transition_decision_reason="Open.",
        ),
    )
    assert markdown.lower().count("legal validates before publishing") == 1


def test_a_fact_that_is_a_structured_item_as_written_is_not_listed() -> None:
    risk = RiskField(
        id="r-1",
        category="Compliance",
        description="Quotes are hosted in the US",
        impact="High",
        probability="Low",
        mitigation="Review the hosting contract",
        action="Ask legal",
    )
    statement = format_field_value(risk.model_dump(mode="json"))
    markdown = MarkdownRenderer().render(
        stage=Stage.STAGE_5_RISK_STORMING,
        analysis=AssistantAnalysis(
            stage=Stage.STAGE_5_RISK_STORMING,
            summary="Risks.",
            assistant_message="Thanks.",
            extracted_fields=RiskFields(
                risks_by_category=[
                    risk,
                    risk.model_copy(
                        update={"id": "r-2", "description": "Sales leave", "mitigation": "Train"},
                    ),
                ],
            ),
            facts=[
                FactItem(statement=statement, field="risks_by_category"),
                FactItem(statement=statement),
            ],
        ),
        validation=StageValidationResult(
            stage=Stage.STAGE_5_RISK_STORMING,
            transition_decision_reason="Open.",
        ),
    )
    assert markdown.count("Review the hosting contract") == 1


@pytest.mark.parametrize("language", list(Language))
def test_readiness_lists_only_the_checks_in_its_total(language: Language) -> None:
    fields = EventFields(event_storming_relevant=True, commands=["Send quote"])
    partial = {
        "event_storming_relevant": PartialCoverage(detail="Not sure yet"),
        "commands": PartialCoverage(detail="Only one command so far"),
    }
    validation = validate_stage(
        stage=Stage.STAGE_3_EVENT_STORMING,
        extracted_fields=fields.model_dump(),
        open_questions=[],
        partial_fields=partial,
    )
    state = StageState(
        stage=validation.stage,
        extracted_fields=fields,
        readiness=validation.readiness,
        coverage=validation.coverage,
    )
    renderer = MarkdownRenderer()
    document = renderer.present(renderer.new_version("session", state), language)
    assert document.sections
    sections = document.sections[-1].children[0].children
    checks = next(section for section in sections if section.kind is SectionKind.CHECKS)
    total, *items = checks.items
    assert total.markdown.startswith(f"- {sum(check.passed for check in validation.readiness)}/{len(items)} ")
    assert all(item.kind is ItemKind.CHECK for item in items)
    readiness = document.markdown.partition(f"### {checks.heading}")[2].partition("\n### ")[0]
    assert readiness.strip().splitlines() == [item.markdown for item in checks.items]


def test_french_renderer_localizes_template_parts_without_rewriting_prose() -> None:
    raw = "Keep objective: raw, statement: raw and `probability: raw`."
    question = "Which plan? | Options: verbatim"
    analysis = AssistantAnalysis(
        stage=Stage.STAGE_6_BACKLOG_SYNTHESIS,
        summary="## Stage Fields",
        assistant_message="Thanks.",
        assumptions=[AssumptionItem(statement="Typed (to confirm)", to_confirm=True)],
        risks=[
            RiskItem(
                category="Plan",
                description="Keep | impact: typed",
                impact=raw,
                probability="low",
                mitigation="Review",
                action="Wait",
            ),
        ],
        open_questions=[
            OpenQuestionItem(
                question=question,
                why_it_matters="Reason | Options: verbatim",
                options=["Keep; raw"],
                recommended_option="Keep; raw",
            ),
        ],
        extracted_fields=BacklogFields(mvp_user_stories=[BacklogItem(statement=raw, objective="Win")]),
    )
    markdown = MarkdownRenderer().render(
        stage=analysis.stage,
        analysis=analysis,
        validation=validate_stage(
            stage=analysis.stage,
            extracted_fields=analysis.extracted_fields.model_dump(),
            open_questions=[],
        ),
        language=Language.FR,
    )

    assert "## Stage Fields" in markdown
    assert "### Champs" in markdown
    assert f"Énoncé\u00a0: {raw}" in markdown
    assert "Objectif\u00a0: Win" in markdown
    assert "Typed (to confirm) (à confirmer)" in markdown
    assert f"Keep | impact: typed | impact\u00a0: {raw} | probabilité\u00a0: low" in markdown
    assert (
        f"{question} (bloquante)\u00a0: Reason | Options: verbatim"
        " | Options\u00a0: Keep; raw | Recommandé\u00a0: Keep; raw"
    ) in markdown
    assert "- [x] Aucune contradiction non résolue." in markdown


def test_french_renderer_localizes_boolean_but_keeps_text_with_the_same_value() -> None:
    analysis = AssistantAnalysis(
        stage=Stage.STAGE_3_EVENT_STORMING,
        summary="Event storming",
        assistant_message="Thanks.",
        extracted_fields=EventFields(event_storming_relevant=False, not_relevant_reason="no"),
    )
    markdown = MarkdownRenderer().render(
        stage=analysis.stage,
        analysis=analysis,
        validation=StageValidationResult(stage=analysis.stage, transition_decision_reason="Open."),
        language=Language.FR,
    )

    assert "- L'event storming est-il utile ici\u00a0?\u00a0: non\n" in markdown
    assert "- Pourquoi il n'est pas utile\u00a0: no\n" in markdown


def test_check_and_verdict_use_the_same_code_even_after_the_english_message_changes() -> None:
    stage = Stage.STAGE_0_PITCH
    fields = PitchFields(pitch_summary="Plan les repas")
    validation = validate_stage(stage=stage, extracted_fields=fields.model_dump(), open_questions=[])
    for check in validation.readiness:
        check.message = "Reworded"
    markdown = MarkdownRenderer.render(
        stage=stage,
        analysis=AssistantAnalysis(stage=stage, summary="", assistant_message="", extracted_fields=fields),
        validation=validation,
        language=Language.FR,
    )
    assert "Reworded" not in markdown
    assert markdown.count("Le pitch doit décrire l'idée en au moins cinq mots.") == 2
