"""Bounded questions and safe default assumptions."""

from __future__ import annotations

from typing import TYPE_CHECKING

from brainstorm_agent.core.enums import OpenQuestionStatus, Stage
from brainstorm_agent.core.questions import OpenQuestionItem, QuestionPriority

if TYPE_CHECKING:
    from collections.abc import Sequence

    from brainstorm_agent.core.models import AssistantAnalysis

QUESTION_BUDGET = 3
# Only optional analytical gaps may be defaults; business-critical fields never default.
DEFAULTABLE_FIELDS = {
    Stage.STAGE_2_USER_STORY_MAPPING: frozenset({"functional_gaps", "edge_cases"}),
    Stage.STAGE_3_EVENT_STORMING: frozenset({"complexity_hotspots"}),
}


def selected_questions(
    questions: list[OpenQuestionItem],
    first: Sequence[str] = (),
) -> list[OpenQuestionItem]:
    """Show explicit help first, then fresh questions, then unknowns in domain priority order.

    Args:
        questions (list[OpenQuestionItem]): Full retained question collection.
        first (Sequence[str]): Ids of questions shown before the others in this order, such as
            those the user asked help for, most recent first, so the help just given is seen.

    Returns:
        list[OpenQuestionItem]: Stable, prioritized selection.
    """
    priorities = list(QuestionPriority)
    return sorted(
        (q for q in questions if q.status is OpenQuestionStatus.OPEN),
        key=lambda q: (
            first.index(q.id) if q.id in first else len(first),
            q.unknown,
            priorities.index(q.priority),
        ),
    )[:QUESTION_BUDGET]


def filter_defaults(analysis: AssistantAnalysis) -> None:
    """Discard unsafe default proposals and flag allowed ones for confirmation.

    Defaults remain assumptions; they never populate required business fields.

    Args:
        analysis (AssistantAnalysis): Mutable accumulated analysis.
    """
    fields = analysis.extracted_fields.model_dump(exclude_none=True)
    for assumption in analysis.assumptions:
        if assumption.default_field:
            fields.pop(assumption.default_field, None)
    analysis.extracted_fields = type(analysis.extracted_fields).model_validate(fields)
    analysis.assumptions = [
        a
        for a in analysis.assumptions
        if a.default_field is None or a.default_field in DEFAULTABLE_FIELDS.get(analysis.stage, ())
    ]
    for assumption in analysis.assumptions:
        if assumption.default_field:
            assumption.to_confirm = True
