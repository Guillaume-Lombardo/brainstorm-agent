from __future__ import annotations

from datetime import UTC, datetime

from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.gate_questions import MISSING_WHY
from brainstorm_agent.core.models import (
    AssistantAnalysis,
    Clarification,
    FactItem,
    OpenQuestionItem,
    StageValidationResult,
)
from brainstorm_agent.core.stage_contracts import PitchFields
from brainstorm_agent.services.markdown import MarkdownRenderer, format_field_value
from brainstorm_agent.services.prompt_loader import PromptLoader


def test_markdown_renderer_emits_required_sections() -> None:
    loader = PromptLoader()
    renderer = MarkdownRenderer(loader)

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
    assert "# Open Questions and Uncertainties" in markdown
    assert "# Questions to Continue" in markdown
    assert "# Stage Deliverable" in markdown
    assert "### Facts" in markdown
    assert "### Assumptions" in markdown
    assert "### Decisions" in markdown
    assert "### Risks" in markdown
    assert "### Open Questions" in markdown


def test_stage_fields_are_written_as_text_not_python_values() -> None:
    renderer = MarkdownRenderer(PromptLoader())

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

    assert "- pitch_summary: A meal planner" in markdown
    assert "- clear_points: weekly plan; shopping list" in markdown
    assert "['" not in markdown


def test_field_values_are_flattened_to_readable_text() -> None:
    assert format_field_value(["a", "b"]) == "a; b"
    assert format_field_value(value=True) == "yes"
    assert format_field_value([{"title": "Login", "risky": False}]) == "title: Login, risky: no"


def test_question_lines_skip_the_generic_reason_and_python_lists() -> None:
    markdown = MarkdownRenderer(PromptLoader()).render(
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
            ],
        ),
        validation=StageValidationResult(
            stage=Stage.STAGE_0_PITCH,
            transition_decision_reason="Open.",
        ),
    )

    assert "- Who buys it? (blocking) | Options: Teams; Shops | Recommended: Teams" in markdown
    assert "- Which price?: Sets the margin. | Options: none | Recommended: none" in markdown
    assert "- 2026-12-11 21:05: Who uses it? -> Sales" in markdown
