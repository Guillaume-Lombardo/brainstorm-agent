"""Typed partial coverage and compatibility with stored reasons."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field, model_validator

from brainstorm_agent.core.enums import Language
from brainstorm_agent.core.questions import RiskGap  # ruff: ignore[typing-only-first-party-import] - Evaluated by Pydantic

if TYPE_CHECKING:
    from collections.abc import Mapping

# These historical phrases are part of the stored format and the readiness wording.
PROPOSAL_REASON_TEXT = {
    Language.EN: "proposed from the earlier stages, to confirm",
    Language.FR: "proposé à partir des étapes précédentes, à confirmer",
}


class PartialStatus(StrEnum):
    """Why a field with a value is still incomplete."""

    PARTIAL = "partial"
    PROPOSED = "proposed"


class PartialCoverage(BaseModel):
    """An incomplete field, with an optional remaining gap after confirmation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: PartialStatus = PartialStatus.PARTIAL
    detail: str | None = None
    risk_gaps: list[RiskGap] = Field(default_factory=list, exclude_if=lambda gaps: not gaps)
    language: Language | None = None

    @model_validator(mode="before")
    @classmethod
    def read_legacy_reason(cls, value: object) -> object:
        """Read a partial coverage entry from storage.

        Args:
            value (object): Typed coverage data or a reason stored before typed coverage.

        Returns:
            object: Coverage data ready for validation.
        """
        if not isinstance(value, str):
            return value
        for language, prefix in PROPOSAL_REASON_TEXT.items():
            if value == prefix or value.startswith(f"{prefix}: "):
                detail = value.removeprefix(prefix).removeprefix(": ").strip()
                return {"status": PartialStatus.PROPOSED, "detail": detail or None, "language": language}
        return {"detail": value}

    @property
    def reason(self) -> str:
        """Format the readiness reason using the proposal's original language.

        Returns:
            str: Human-readable coverage reason.
        """
        detail = " ".join(
            filter(
                None,
                [self.detail, *(f"{g.risk_id} · {g.attribute} · {g.reason}" for g in self.risk_gaps)],
            ),
        )
        if self.status is PartialStatus.PARTIAL:
            return detail
        prefix = PROPOSAL_REASON_TEXT[self.language or Language.EN]
        return f"{prefix}: {detail}" if detail else prefix


class PartialField(PartialCoverage):
    """Coverage attached to a field in a turn patch."""

    field: str

    @classmethod
    def on(cls, field: str, coverage: PartialCoverage) -> PartialField:
        """Attach coverage to a field.

        Args:
            field (str): Stage field name.
            coverage (PartialCoverage): Coverage to attach.

        Returns:
            PartialField: Coverage of the named field.
        """
        return cls(
            field=field,
            status=coverage.status,
            detail=coverage.detail,
            language=coverage.language,
            risk_gaps=coverage.risk_gaps,
        )


def proposed_fields(partial_fields: Mapping[str, PartialCoverage]) -> set[str]:
    """Return the names of fields waiting for confirmation.

    Args:
        partial_fields (Mapping[str, PartialCoverage]): Incomplete fields by name.

    Returns:
        set[str]: Names of the fields still proposed.
    """
    return {name for name, coverage in partial_fields.items() if coverage.status is PartialStatus.PROPOSED}
