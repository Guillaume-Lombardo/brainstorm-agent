"""Compare the risk register with explicit scenario commitments after a graph turn."""

from __future__ import annotations

from typing import TYPE_CHECKING

from brainstorm_agent.core.facts import statement_key
from brainstorm_agent.core.stage_contracts import RiskFields
from brainstorm_agent.evaluation.models import RiskMismatch

if TYPE_CHECKING:
    from brainstorm_agent.core.models import StageState
    from brainstorm_agent.evaluation.models import RiskExpectation


def risk_mismatches(
    expected: dict[str, RiskExpectation],
    state: StageState,
) -> list[RiskMismatch]:
    """Check the stored stage fields and any separately displayed risk register.

    Args:
        expected (dict[str, RiskExpectation]): User-specified commitments by risk ID.
        state (StageState): Actual accumulated snapshot following the turn.

    Returns:
        list[RiskMismatch]: Missing, duplicated or changed commitments, ignoring case,
            whitespace and final punctuation.
    """
    fields = state.extracted_fields
    register = fields.risks_by_category if isinstance(fields, RiskFields) else None
    sources = {"risks_by_category": register or []}
    if state.risks:
        sources["risks"] = state.risks
    differences = []
    for source, risks in sources.items():
        for risk_id, values in expected.items():
            matches = [risk for risk in risks if risk.id == risk_id]
            if len(matches) != 1:
                differences.append(
                    RiskMismatch(
                        source=source,
                        id=risk_id,
                        field="count",
                        expected="1",
                        actual=str(len(matches)),
                    ),
                )
                continue
            for key, value in values.model_dump().items():
                actual = getattr(matches[0], key)
                if statement_key(value) != statement_key(actual):
                    differences.append(
                        RiskMismatch(source=source, id=risk_id, field=key, expected=value, actual=actual),
                    )
    return differences
