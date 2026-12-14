"""Build the stored stage snapshot from a completed graph turn."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from brainstorm_agent.core.facts import statement_key
from brainstorm_agent.core.models import StageState
from brainstorm_agent.core.partial_coverage import PartialCoverage

if TYPE_CHECKING:
    from brainstorm_agent.core.models import AssistantTurnOutput


def _still_put_off(graph_output: dict[str, Any]) -> list[str]:
    """Give the conflicting statements still put off once the turn is applied.

    The extraction node runs on every turn and always tells them, also when it analysed nothing.

    Args:
        graph_output (dict[str, Any]): Completed graph state.

    Returns:
        list[str]: Statements put off that the stage still holds, as it holds them: a conflict
            put off under another wording (`statement_key`) stays put off.
    """
    put_off = {statement_key(item) for item in graph_output["deferred_contradictions"]}
    return [item for item in graph_output["analysis"]["contradictions"] if statement_key(item) in put_off]


def stage_after_turn(
    graph_output: dict[str, Any],
    output: AssistantTurnOutput,
    previous: StageState | None,
    *,
    quiet: bool,
) -> StageState:
    """Keep the same stage snapshot for stored sessions and evaluation turns.

    Args:
        graph_output (dict[str, Any]): Completed graph state, including all open questions.
        output (AssistantTurnOutput): Validated assistant reply and gate decision.
        previous (StageState | None): Stage before this turn.
        quiet (bool): Whether the turn leaves the previous document in place.

    Returns:
        StageState: Snapshot used as context on subsequent turns.
    """
    # The graph also writes stage fields outside the analysis, such as question help.
    graph_fields = {key: graph_output[key] for key in StageState.model_fields.keys() & graph_output.keys()}
    graph_fields["deferred_contradictions"] = _still_put_off(graph_output)
    return StageState(
        # A stage left stale by a reopening stays stale.
        stale=quiet and previous is not None and previous.stale,
        stage=output.processed_stage,
        contradictions=graph_output["analysis"]["contradictions"],
        partial_fields={
            item["field"]: PartialCoverage.model_validate(
                {key: value for key, value in item.items() if key != "field"},
            )
            for item in graph_output["analysis"]["partial_fields"]
        },
        coverage=output.coverage,
        readiness=output.readiness,
        clarifications=graph_output["analysis"]["clarifications"],
        summary=output.summary,
        assistant_message=output.assistant_message,
        extracted_fields=graph_output["analysis"]["extracted_fields"],
        facts=output.facts,
        assumptions=output.assumptions,
        decisions=output.decisions,
        uncertainties=output.uncertainties,
        open_questions=graph_output["analysis"]["open_questions"],
        risks=output.risks,
        # Quiet turns leave the latest document version in place.
        latest_markdown=previous.latest_markdown if quiet and previous is not None else output.step_markdown,
        stage_is_clear_enough=output.stage_clear_enough,
        transition_decision_reason=output.transition_decision_reason,
        **graph_fields,
    )
