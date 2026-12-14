from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from brainstorm_agent.async_runner import run_async
from brainstorm_agent.core.enums import Language, LLMMode
from brainstorm_agent.core.gate_questions import PROPOSAL_QUESTION
from brainstorm_agent.core.partial_coverage import PROPOSAL_REASON_TEXT
from brainstorm_agent.evaluation.actors import EvaluationActors
from brainstorm_agent.evaluation.models import AnswerMode, load_scenarios
from brainstorm_agent.evaluation.runner import default_scenarios, run_scenario
from brainstorm_agent.services.llm_client import FakeBrainstormLLM, OpenAICompatibleBrainstormLLM, build_llm
from brainstorm_agent.services.prompt_loader import PromptLoader
from brainstorm_agent.settings import Settings


def test_live_adapter_constructs_without_network():
    llm = build_llm(
        settings=Settings(
            llm_mode=LLMMode.OPENAI,
            openai_base_url="https://example.invalid/v1",
            openai_api_key="fixture",  # pragma: allowlist secret
        ),
        prompt_loader=PromptLoader(),
    )
    assert isinstance(llm, OpenAICompatibleBrainstormLLM)
    run_async(llm.client.close())


def test_judge_failure_does_not_change_target_result():
    scenario = load_scenarios(default_scenarios())[0]
    actors = MagicMock(spec=EvaluationActors)
    actors.judge = AsyncMock(side_effect=ValueError("invalid judge JSON"))
    with patch(
        "brainstorm_agent.evaluation.runner.build_llm",
        return_value=FakeBrainstormLLM(prompt_loader=PromptLoader()),
    ):
        result = run_async(run_scenario(scenario, Settings(llm_mode=LLMMode.FAKE), actors))
    assert result["passed"]
    assert result["completed"]
    assert result["metrics"]["schema_failures"] == 0
    assert result["metrics"]["actor_failures"] == 8
    assert result["observations"][0]["actor_errors"] == {"judge": "ValueError"}


def test_simulator_failure_is_not_target_schema_failure():
    scenario = load_scenarios(default_scenarios())[0]
    scenario.answer_mode = AnswerMode.SIMULATED
    actors = MagicMock(spec=EvaluationActors)
    actors.answer = AsyncMock(side_effect=ValueError("invalid simulator"))
    with patch(
        "brainstorm_agent.evaluation.runner.build_llm",
        return_value=FakeBrainstormLLM(prompt_loader=PromptLoader()),
    ):
        result = run_async(run_scenario(scenario, Settings(llm_mode=LLMMode.FAKE), actors))
    assert not result["passed"]
    assert result["metrics"]["schema_failures"] == 0
    assert result["observations"][0]["target_attempted"] is False

    assert result["metrics"]["false_negative"] == 0
    assert result["metrics"]["transition_recall"] is None
    assert all(not item["target_attempted"] for item in result["observations"])


def test_replay_reads_legacy_partial_fields():
    scenario = next(item for item in load_scenarios(default_scenarios()) if item.id == "vague-pitch")
    turn = scenario.turns[0]
    turn.recorded_analysis["partial_fields"] = [
        {"field": "pitch_summary", "reason": "The intended audience is missing."},
    ]

    result = run_async(run_scenario(scenario, Settings(llm_mode=LLMMode.FAKE), None))

    assert result["passed"]
    assert result["metrics"]["schema_failures"] == 0
    assert "The intended audience is missing." in result["observations"][0]["markdown"]


@pytest.mark.parametrize("reason", PROPOSAL_REASON_TEXT.values())
def test_replay_drops_bare_proposal_markers_before_the_gate(reason: str):
    scenario = next(
        item for item in load_scenarios(default_scenarios()) if item.id == "complete-report-workflow"
    )
    scenario.turns[0].recorded_analysis["partial_fields"] = [
        {"field": "pitch_summary", "reason": reason},
    ]

    result = run_async(run_scenario(scenario, Settings(llm_mode=LLMMode.FAKE), None))

    assert result["observations"][0]["actual"] is True
    assert result["passed"]


def test_replay_ignores_an_empty_fixture_for_a_copied_proposal_question():
    scenario = next(item for item in load_scenarios(default_scenarios()) if item.id == "vague-pitch")
    first = scenario.turns[0]
    copied = first.model_copy(
        update={
            "answer": PROPOSAL_QUESTION.question[Language.EN],
            "recorded_analysis": {},
        },
    )
    next_turn = first.model_copy(
        update={
            "answer": "for monthly reporting.",
            "should_advance": True,
            "recorded_analysis": {**first.recorded_analysis, "summary": "Reports for accountants"},
        },
    )
    scenario.turns.extend([copied, next_turn])

    result = run_async(run_scenario(scenario, Settings(llm_mode=LLMMode.FAKE), None))

    assert result["passed"]
    initial, ignored, continued = (item["markdown"] for item in result["observations"])
    assert "An app" in initial
    assert "An app" in ignored
    assert "Reports for accountants" in continued
