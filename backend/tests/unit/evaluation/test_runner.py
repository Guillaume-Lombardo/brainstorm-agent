from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from brainstorm_agent.async_runner import run_async
from brainstorm_agent.core.enums import Language, LLMMode, Stage
from brainstorm_agent.core.gate_wording import PROPOSAL_QUESTION
from brainstorm_agent.core.models import AssistantAnalysis
from brainstorm_agent.core.partial_coverage import PROPOSAL_REASON_TEXT
from brainstorm_agent.evaluation.actors import EvaluationActors
from brainstorm_agent.evaluation.models import AnswerMode, load_scenarios
from brainstorm_agent.evaluation.runner import default_scenarios, run_scenario
from brainstorm_agent.exceptions import LLMResponseError
from brainstorm_agent.services.llm_client import FakeBrainstormLLM, OpenAICompatibleBrainstormLLM, build_llm
from brainstorm_agent.services.prompt_loader import PromptLoader
from brainstorm_agent.settings import Settings
from tests.unit.services.llm_support import completion, make_llm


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
    actors.answer = AsyncMock(side_effect=[turn.answer for turn in scenario.turns])
    actors.judge = AsyncMock(side_effect=ValueError("invalid judge JSON"))
    with patch(
        "brainstorm_agent.evaluation.runner.build_llm",
        return_value=FakeBrainstormLLM(
            prompt_loader=PromptLoader(),
            scripted_responses=[
                AssistantAnalysis.model_validate(turn.recorded_analysis) for turn in scenario.turns
            ],
        ),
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


def test_follow_up_recovers_the_workflow_but_not_checkpoint_recall():
    scenario = load_scenarios(default_scenarios())[0]
    scenario.answer_mode = AnswerMode.SCRIPTED
    scenario.turns = scenario.turns[:2]
    scenario.must_complete = False
    pitch, framing = scenario.turns
    blocked = next(s for s in load_scenarios(default_scenarios()) if s.id == "vague-pitch").turns[0]
    pitch_answer = pitch.answer
    pitch.answer = blocked.answer
    responses = [
        AssistantAnalysis.model_validate(turn.recorded_analysis) for turn in (blocked, pitch, framing)
    ]
    responses[1].prompt_tokens = 13
    responses[1].completion_tokens = 7
    actors = MagicMock(spec=EvaluationActors)
    actors.answer = AsyncMock(return_value=pitch_answer)
    actors.judge = AsyncMock(return_value=None)
    with (
        patch("brainstorm_agent.evaluation.runner.build_llm", return_value=FakeBrainstormLLM(PromptLoader())),
        patch.object(FakeBrainstormLLM, "analyze", side_effect=responses) as analyze,
    ):
        result = run_async(run_scenario(scenario, Settings(llm_mode=LLMMode.FAKE), actors))

    assert not result["passed"]
    assert result["failures"] == ["turn 1: expectation failed (gate/contradiction)"]
    assert [(o["expected"], o["actual"]) for o in result["observations"]] == [
        (True, False),
        (None, True),
        (True, True),
    ]
    metrics = result["metrics"]
    assert metrics["transition_recall"] == pytest.approx(0.5)
    assert metrics["transition_precision"] == 1
    assert metrics["false_negative"] == 1
    assert metrics["turns_per_stage"] == {pitch.stage.value: 2, framing.stage.value: 1}
    assert metrics["prompt_tokens"] == 13
    assert metrics["completion_tokens"] == 7
    actors.answer.assert_awaited_once()
    assert actors.answer.await_args_list[0].kwargs["previous_answers"] == [blocked.answer]
    previous = analyze.await_args_list[1].kwargs["current_stage_state"]
    assert previous.readiness
    assert previous.open_questions[0].question in actors.answer.await_args_list[0].args[1]
    assert analyze.await_args_list[2].kwargs["session_state"].stage_states[pitch.stage.value].coverage


@pytest.mark.parametrize("limit", [1, 2])
def test_target_errors_share_the_follow_up_budget(limit: int) -> None:
    scenario = load_scenarios(default_scenarios())[0]
    scenario.answer_mode = AnswerMode.SCRIPTED
    scenario.turns = scenario.turns[:1]
    scenario.must_complete = False
    pitch = scenario.turns[0]
    actors = MagicMock(spec=EvaluationActors)
    actors.answer = AsyncMock(return_value=pitch.answer)
    actors.judge = AsyncMock(return_value=None)
    with patch.object(
        FakeBrainstormLLM,
        "analyze",
        side_effect=[
            LLMResponseError(stage=pitch.stage.value, prompt_tokens=20, completion_tokens=10),
            TimeoutError(),
            AssistantAnalysis.model_validate(pitch.recorded_analysis),
        ],
    ):
        result = run_async(
            run_scenario(scenario, Settings(llm_mode=LLMMode.FAKE), actors, max_follow_ups=limit),
        )

    assert actors.answer.await_count == limit
    assert result["metrics"]["total_tokens"] == 30
    assert result["metrics"]["schema_failures"] == 1
    assert result["metrics"]["false_negative"] == 1
    assert [item["expected"] for item in result["observations"]] == [True, *([None] * limit)]
    assert result["observations"][-1]["actual"] is (limit == 2)
    failures = [
        "turn 1: expectation failed (LLMResponseError)",
        "turn 1 follow-up 1: expectation failed (TimeoutError)",
    ]
    if limit == 1:
        failures.append("turn 1: Workflow diverged from oracle checkpoint.")
    assert result["failures"] == failures


@pytest.mark.parametrize("limit", [0, 2])
def test_live_divergence_after_follow_up_budget(limit: int):
    scenario = load_scenarios(default_scenarios())[0]
    scenario.answer_mode = AnswerMode.SCRIPTED
    scenario.turns = scenario.turns[:2]
    scenario.must_complete = False
    blocked = next(s for s in load_scenarios(default_scenarios()) if s.id == "vague-pitch").turns[0]
    actors = MagicMock(spec=EvaluationActors)
    scenario.turns[0].answer = blocked.answer
    actors.answer = AsyncMock(return_value=blocked.answer)
    actors.judge = AsyncMock(return_value=None)
    with (
        patch("brainstorm_agent.evaluation.runner.build_llm", return_value=FakeBrainstormLLM(PromptLoader())),
        patch.object(
            FakeBrainstormLLM,
            "analyze",
            return_value=AssistantAnalysis.model_validate(blocked.recorded_analysis),
        ),
    ):
        result = run_async(
            run_scenario(scenario, Settings(llm_mode=LLMMode.FAKE), actors, max_follow_ups=limit),
        )

    assert actors.answer.await_count == limit
    assert result["metrics"]["turns_per_stage"] == {"stage_0_pitch": limit + 1}
    assert result["metrics"]["false_negative"] == 1
    assert result["metrics"]["true_negative"] == 0
    skipped = result["observations"][-1]
    assert skipped["stage"] == scenario.turns[1].stage.value
    assert not skipped["target_attempted"]
    assert skipped["error"] == "Workflow diverged from oracle checkpoint."
    assert result["failures"] == [
        "turn 1: expectation failed (gate/contradiction)",
        "turn 1: Workflow diverged from oracle checkpoint.",
        "turn 2: Workflow diverged from oracle checkpoint.",
    ]


def test_offline_replay_never_adds_follow_ups():
    scenario = load_scenarios(default_scenarios())[0]
    scenario.answer_mode = AnswerMode.SIMULATED
    blocked = next(s for s in load_scenarios(default_scenarios()) if s.id == "vague-pitch").turns[0]
    scenario.turns[0] = blocked.model_copy(update={"should_advance": True})
    result = run_async(run_scenario(scenario, Settings(llm_mode=LLMMode.FAKE), None))

    assert result["metrics"]["turns_per_stage"] == {"stage_0_pitch": 1}
    assert all(o["expected"] is True for o in result["observations"])
    assert not result["observations"][1]["target_attempted"]


@pytest.mark.parametrize("attribute", ["impact", "probability", "mitigation", "action"])
def test_replay_detects_drift_even_when_the_risk_gate_passes(attribute):
    scenario = load_scenarios(default_scenarios())[0]
    original = getattr(scenario.turns[5].expected_risks["R1"], attribute)
    changed = "medium" if attribute in {"impact", "probability"} else "Review logs on Fridays."

    setattr(scenario.turns[5].expected_risks["R1"], attribute, changed)
    result = run_async(run_scenario(scenario, Settings(llm_mode=LLMMode.FAKE), None))

    assert result["completed"]
    assert result["metrics"]["transition_recall"] == 1
    assert not result["passed"]
    assert result["metrics"]["risk_fidelity_failures"] == 1
    assert result["observations"][5]["risk_mismatches"] == [
        {
            "source": "risks_by_category",
            "id": "R1",
            "field": attribute,
            "expected": changed,
            "actual": original,
        },
    ]


@pytest.mark.parametrize("scenario_id", ["complete-report-workflow", "event-storming-not-relevant"])
def test_simulation_reaches_delivery_with_only_current_brief_and_disclosed_evidence(scenario_id):
    scenario = next(s for s in load_scenarios(default_scenarios()) if s.id == scenario_id)
    assert scenario.answer_mode is AnswerMode.SIMULATED
    answers = [turn.answer for turn in scenario.turns]
    for turn in scenario.turns:
        turn.answer = "private replay sentinel"
    actors = MagicMock(spec=EvaluationActors)
    actors.answer = AsyncMock(side_effect=answers)
    actors.judge = AsyncMock(return_value=None)
    with patch(
        "brainstorm_agent.evaluation.runner.build_llm",
        return_value=FakeBrainstormLLM(
            prompt_loader=PromptLoader(),
            scripted_responses=[
                AssistantAnalysis.model_validate(turn.recorded_analysis) for turn in scenario.turns
            ],
        ),
    ):
        result = run_async(run_scenario(scenario, Settings(llm_mode=LLMMode.FAKE), actors))
    assert result["passed"]
    assert result["completed"]
    assert [call.kwargs["stage"] for call in actors.answer.await_args_list] == list(Stage.ordered())
    assert [item["user_answer"] for item in result["observations"]] == answers
    assert actors.judge.await_args_list[0].args[0] == answers[:1]
    assert result["metrics"]["risk_fidelity_checks"] == 1
    assert result["metrics"]["risk_fidelity_failures"] == 0


def test_timeout_after_a_billed_invalid_attempt_keeps_known_usage():
    scenario = load_scenarios(default_scenarios())[0]
    scenario.answer_mode = AnswerMode.SCRIPTED
    scenario.turns = scenario.turns[:1]
    actors = MagicMock(spec=EvaluationActors)
    llm = make_llm([])
    client = MagicMock()
    client.close = AsyncMock()
    client.chat.completions.create = AsyncMock(side_effect=[completion("bad"), TimeoutError()])
    llm.client = client
    with patch("brainstorm_agent.evaluation.runner.build_llm", return_value=llm):
        result = run_async(run_scenario(scenario, Settings(llm_mode=LLMMode.FAKE), actors, max_follow_ups=0))
    assert result["observations"][0]["error"] == "TimeoutError"
    assert result["metrics"]["total_tokens"] == 15
