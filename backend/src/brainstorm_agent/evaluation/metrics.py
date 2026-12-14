"""Deterministic micro-averaged transition metrics."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from brainstorm_agent.evaluation.models import Observation


def calculate_metrics(observations: list[Observation]) -> dict[str, object]:
    """Calculate gate metrics; undefined precision or recall is null.

    Stage 7 acceptance counts as advancement (workflow completion).
    Failed attempts count as non-advancement and remain in the denominator.

    Args:
        observations (list[Observation]): Checkpoint and follow-up observations.

    Returns:
        dict[str, object]: Counts, precision/recall, usage and latency.
    """
    actor_failures = sum(len(item.actor_errors) for item in observations)
    observations = [item for item in observations if item.target_attempted]
    tp = sum(item.expected is True and item.actual for item in observations)
    fp = sum(item.expected is False and item.actual for item in observations)
    fn = sum(item.expected is True and not item.actual for item in observations)
    stage_tokens: Counter[str] = Counter()
    for item in observations:
        stage_tokens[item.stage.value] += item.prompt_tokens + item.completion_tokens
    checked = [item for item in observations if item.risk_mismatches is not None]
    return {
        "risk_fidelity_checks": len(checked),
        "risk_fidelity_failures": sum(bool(item.risk_mismatches) for item in checked),
        "target_latency_seconds": sum(item.target_latency_seconds for item in observations),
        "total_tokens": stage_tokens.total(),
        "tokens_per_stage": dict(stage_tokens),
        "tokens_per_turn": stage_tokens.total() / len(observations) if observations else None,
        "actor_failures": actor_failures,
        "true_positive": tp,
        "false_positive": fp,
        "false_negative": fn,
        "true_negative": sum(item.expected is False and not item.actual for item in observations),
        "transition_precision": tp / (tp + fp) if tp + fp else None,
        "transition_recall": tp / (tp + fn) if tp + fn else None,
        "turns_per_stage": dict(Counter(item.stage.value for item in observations)),
        "schema_failures": sum(item.schema_failure for item in observations),
        "latency_seconds": sum(item.latency_seconds for item in observations),
        "prompt_tokens": sum(item.prompt_tokens for item in observations),
        "completion_tokens": sum(item.completion_tokens for item in observations),
    }
