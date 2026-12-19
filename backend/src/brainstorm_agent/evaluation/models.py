"""Strict golden scenario and observation contracts."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from brainstorm_agent.core.enums import Stage  # ruff: ignore[typing-only-first-party-import] - Pydantic schema


class AnswerMode(StrEnum):
    """Source of user answers in a live evaluation."""

    SCRIPTED = "scripted"
    SIMULATED = "simulated"


class RiskExpectation(BaseModel):
    """Values explicitly supplied for a named risk, independent of provider recordings."""

    model_config = ConfigDict(extra="forbid")
    impact: str = Field(min_length=1)
    probability: str = Field(min_length=1)
    mitigation: str = Field(min_length=1)
    action: str = Field(min_length=1)


class RiskMismatch(BaseModel):
    """An observable difference between supplied and stored risk values."""

    source: str
    id: str
    field: str
    expected: str
    actual: str | None


class GoldenTurn(BaseModel):
    """An oracle checkpoint, independent of the recorded provider response."""

    model_config = ConfigDict(extra="forbid")
    stage: Stage
    answer: str = Field(min_length=1)
    should_advance: bool
    contradiction: str | None = None
    recorded_analysis: dict[str, Any]
    expected_risks: dict[str, RiskExpectation] = Field(default_factory=dict)


class Scenario(BaseModel):
    """Persona and private knowledge, never passed to the evaluated adapter."""

    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z0-9-]+$")
    persona: str = Field(min_length=1)
    hidden_facts: list[str] = Field(min_length=1)
    stage_facts: dict[Stage, str] = Field(default_factory=dict)
    answer_mode: AnswerMode = AnswerMode.SCRIPTED
    turns: list[GoldenTurn] = Field(min_length=1)
    must_complete: bool = False


class QualityScore(BaseModel):
    """Rubric scores: 0 fails, 1 weak, 2 adequate, 3 strong, 4 excellent."""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    specificity: int = Field(ge=0, le=4)
    traceability: int = Field(ge=0, le=4)
    no_invented_facts: int = Field(ge=0, le=4)
    rationale: str = Field(min_length=1)


class Observation(BaseModel):
    """One attempted turn, including failed provider responses."""

    stage: Stage
    expected: bool | None  # Follow-ups have no oracle decision.
    actual: bool = False
    latency_seconds: float = 0
    target_latency_seconds: float = 0
    user_answer: str | None = None
    event_storming_relevant: bool | None = None
    risk_mismatches: list[RiskMismatch] | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    schema_failure: bool = False
    target_attempted: bool = True
    actor_errors: dict[str, str] = Field(default_factory=dict)
    error: str | None = None
    contradiction_found: bool | None = None
    markdown: str = ""
    quality: QualityScore | None = None


def load_scenarios(directory: Path) -> list[Scenario]:
    """Load sorted YAML scenarios with strict validation.

    Args:
        directory (Path): Directory containing golden YAML files.

    Returns:
        list[Scenario]: Validated scenarios with unique identifiers.

    Raises:
        ValueError: No files or duplicate identifiers were found.
    """
    scenarios = [
        Scenario.model_validate(yaml.safe_load(path.read_text())) for path in sorted(directory.glob("*.yaml"))
    ]
    if not scenarios or len({item.id for item in scenarios}) != len(scenarios):
        message = "Scenarios must be nonempty and have unique ids."
        raise ValueError(message)
    return scenarios
