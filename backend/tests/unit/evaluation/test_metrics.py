import pytest

from brainstorm_agent.core.enums import Stage
from brainstorm_agent.evaluation.metrics import calculate_metrics
from brainstorm_agent.evaluation.models import Observation


def test_confusion_matrix_and_cost():
    observations = [
        Observation(
            stage=Stage.STAGE_0_PITCH,
            expected=expected,
            actual=actual,
            prompt_tokens=10,
            completion_tokens=2,
            latency_seconds=0.5,
        )
        for expected, actual in [(True, True), (False, True), (True, False), (False, False)]
    ]
    observations[2].schema_failure = True
    result = calculate_metrics(observations)
    assert result["transition_precision"] == pytest.approx(0.5)
    assert result["transition_recall"] == pytest.approx(0.5)
    assert result["true_negative"] == 1
    assert result["schema_failures"] == 1
    assert result["prompt_tokens"] == 40
    assert result["completion_tokens"] == 8
    assert result["latency_seconds"] == 2
    assert result["turns_per_stage"] == {"stage_0_pitch": 4}


def test_undefined_metrics_are_null():
    assert calculate_metrics([])["transition_precision"] is None
    assert calculate_metrics([])["transition_recall"] is None


def test_cost_includes_follow_ups_but_excludes_skipped_checkpoints():
    stage = Stage.STAGE_1_PROBLEM_FRAMING
    result = calculate_metrics([
        Observation(
            stage=stage,
            expected=True,
            prompt_tokens=8,
            completion_tokens=4,
            target_latency_seconds=1,
        ),
        Observation(
            stage=stage,
            expected=None,
            prompt_tokens=10,
            completion_tokens=8,
            target_latency_seconds=2,
        ),
        Observation(stage=Stage.STAGE_2_USER_STORY_MAPPING, expected=True, target_attempted=False),
    ])
    assert result["target_latency_seconds"] == 3
    assert result["tokens_per_stage"] == {stage.value: 30}
    assert result["tokens_per_turn"] == 15
    assert result["total_tokens"] == 30
    assert calculate_metrics([])["tokens_per_turn"] is None
