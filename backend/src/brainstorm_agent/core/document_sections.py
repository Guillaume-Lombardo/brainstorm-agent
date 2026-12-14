"""Presentation contract for versioned stage documents."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field


class SectionKind(StrEnum):
    """Role of a section in the stage document."""

    SUMMARY = "summary"
    STAGE = "stage"
    OPEN_QUESTIONS = "open_questions"
    DELIVERABLE = "deliverable"
    FACTS = "facts"
    ASSUMPTIONS = "assumptions"
    DECISIONS = "decisions"
    RISKS = "risks"
    FIELDS = "fields"
    CHECKS = "checks"
    CLARIFICATIONS = "clarifications"
    TRANSITION = "transition"
    BENCHMARK = "benchmark"
    DELIVERY = "delivery"
    SLICE = "slice"


class ItemKind(StrEnum):
    """Role of a rendered item within a section."""

    TEXT = "text"
    BULLET = "bullet"
    QUESTION = "question"
    CHECK = "check"
    TABLE = "table"
    TRANSITION_REASON = "transition_reason"


class DocumentItem(BaseModel):
    """One localized Markdown fragment with metadata for display."""

    kind: ItemKind
    markdown: str
    question: str | None = None
    answer_options: str | None = None


class DocumentSection(BaseModel):
    """A heading and its contents, in document order."""

    kind: SectionKind
    heading: str
    level: Literal[1, 2, 3] = 3
    # The original section key used by persisted review comments.
    anchor: str | None = None
    items: list[DocumentItem] = Field(default_factory=list)
    children: list[DocumentSection] = Field(default_factory=list)
