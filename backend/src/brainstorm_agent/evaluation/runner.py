"""Offline and opt-in live evaluation against the production turn graph."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from openai import AsyncOpenAI
from pydantic import ValidationError

from brainstorm_agent.core.enums import LLMMode, Stage
from brainstorm_agent.core.models import AssistantAnalysis, AssistantTurnOutput, BrainstormSessionState
from brainstorm_agent.core.stage_contracts import EventFields
from brainstorm_agent.evaluation.actors import EvaluationActors
from brainstorm_agent.evaluation.fidelity import risk_mismatches
from brainstorm_agent.evaluation.metrics import calculate_metrics
from brainstorm_agent.evaluation.models import AnswerMode, Observation, Scenario, load_scenarios
from brainstorm_agent.exceptions import LLMResponseError
from brainstorm_agent.graph.builder import build_turn_graph
from brainstorm_agent.services.llm_client import FakeBrainstormLLM, OpenAICompatibleBrainstormLLM, build_llm
from brainstorm_agent.services.llm_contracts import decode_provider_partial_fields
from brainstorm_agent.services.markdown import MarkdownRenderer
from brainstorm_agent.services.prompt_loader import PromptLoader
from brainstorm_agent.services.turn_input import proposal_turn_input
from brainstorm_agent.services.turn_state import stage_after_turn

if TYPE_CHECKING:
    from langgraph.graph.state import CompiledStateGraph

    from brainstorm_agent.evaluation.models import GoldenTurn
    from brainstorm_agent.settings import Settings

DEFAULT_MAX_FOLLOW_UPS = 3


def default_scenarios() -> Path:
    """Return the packaged golden corpus directory.

    Returns:
        Path: Installed resource directory.
    """
    return Path(__file__).parents[1] / "resources" / "evaluation"


def _recorded_analysis(data: dict[str, Any]) -> AssistantAnalysis:
    """Read an analysis recorded with either textual reasons or typed coverage.

    Args:
        data (dict[str, Any]): Recorded provider response from the scenario.

    Returns:
        AssistantAnalysis: Validated analysis for replay.
    """
    if isinstance(partials := data.get("partial_fields"), list):
        data = {**data, "partial_fields": decode_provider_partial_fields(partials)}
    return AssistantAnalysis.model_validate(data)


@dataclass
class _Conversation:
    """One graph session shared by the checkpoints and any live follow-ups."""

    graph: CompiledStateGraph
    scenario: Scenario
    actors: EvaluationActors | None
    state: BrainstormSessionState = field(
        default_factory=lambda: BrainstormSessionState(session_id=str(uuid4())),
    )
    question: str = "Please share your initial project pitch."
    completed: bool = False
    # Each live scenario owns its client. Observe usage before graph output can fail.
    adapter: OpenAICompatibleBrainstormLLM | None = None

    async def _reply(self, answer: str) -> AssistantTurnOutput:
        """Run the graph and retain the same stage context as a session turn.

        Args:
            answer (str): Scripted or simulated user message.

        Returns:
            AssistantTurnOutput: Reply shown to the user.
        """
        state = self.state
        previous = state.stage_states.get(state.current_stage.value)
        result = await self.graph.ainvoke({
            "session_id": state.session_id,
            "session_state": state.model_dump(mode="json"),
            "current_stage": state.current_stage.value,
            "user_message": answer,
            **proposal_turn_input(answer, previous, []),
        })
        output = AssistantTurnOutput.model_validate(result["assistant_output"])
        stage = output.processed_stage.value
        state.stage_states[stage] = stage_after_turn(
            result,
            output,
            previous,
            quiet=bool(result.get("said_nothing")),
        )
        state.current_stage = output.current_stage
        state.transcript.extend([
            {"role": "user", "content": answer, "typed": answer, "stage": stage},
            {"role": "assistant", "content": output.assistant_message, "stage": stage},
        ])
        self.question = "\n".join([
            output.assistant_message,
            *(item.question for item in output.open_questions),
        ])
        self.completed = (
            output.processed_stage is Stage.STAGE_7_DELIVERY_SLICING and output.stage_clear_enough
        )
        return output

    async def _measure(self, answer: str, observation: Observation) -> AssistantTurnOutput:
        """Keep known provider costs even when a later request or graph node fails.

        Args:
            answer (str): User message.
            observation (Observation): Target measurement for this attempt.

        Returns:
            AssistantTurnOutput: Successful turn output.
        """

        def count_usage(prompt: int, completion: int) -> None:
            observation.prompt_tokens += prompt
            observation.completion_tokens += completion

        if self.adapter:
            self.adapter.on_usage = count_usage
        target_start = perf_counter()
        try:
            output = await self._reply(answer)
        except Exception as exc:
            if not self.adapter:
                observation.prompt_tokens = getattr(exc, "prompt_tokens", 0)
                observation.completion_tokens = getattr(exc, "completion_tokens", 0)
            raise
        finally:
            if self.adapter:
                self.adapter.on_usage = None
            observation.target_latency_seconds = perf_counter() - target_start
        if not self.adapter:
            observation.prompt_tokens = output.prompt_tokens
            observation.completion_tokens = output.completion_tokens
        return output

    async def attempt(self, turn: GoldenTurn, *, follow_up: bool) -> Observation:
        """Measure one checkpoint or an unscored simulated follow-up.

        Args:
            turn (GoldenTurn): Oracle checkpoint for this stage.
            follow_up (bool): Whether to simulate an extra answer without scoring the gate.

        Returns:
            Observation: Gate, cost, quality and any actor or target errors.
        """
        observation = Observation(
            stage=self.state.current_stage,
            expected=None if follow_up else turn.should_advance,
        )
        start = perf_counter()
        try:
            answer = turn.answer
            if self.actors and (follow_up or self.scenario.answer_mode is AnswerMode.SIMULATED):
                try:
                    answer = await self.actors.answer(
                        self.scenario,
                        self.question,
                        stage=self.state.current_stage,
                        follow_up=follow_up,
                        previous_answers=[
                            item["content"] for item in self.state.transcript if item["role"] == "user"
                        ],
                    )
                except Exception as exc:
                    observation.actor_errors["simulator"] = type(exc).__name__
                    observation.target_attempted = False
                    return observation
            observation.user_answer = answer

            output = await self._measure(answer, observation)
            observation.actual = output.stage_clear_enough
            observation.markdown = output.step_markdown
            snapshot = self.state.stage_states[turn.stage.value]
            if isinstance(snapshot.extracted_fields, EventFields):
                observation.event_storming_relevant = snapshot.extracted_fields.event_storming_relevant
            if turn.expected_risks:
                observation.risk_mismatches = risk_mismatches(turn.expected_risks, snapshot)
            if not follow_up and turn.contradiction:
                observation.contradiction_found = any(
                    turn.contradiction.casefold() in item.casefold() for item in snapshot.contradictions
                )
            if self.actors:
                try:
                    observation.quality = await self.actors.judge(
                        [item["content"] for item in self.state.transcript if item["role"] == "user"],
                        observation.markdown,
                    )
                except Exception as exc:
                    observation.actor_errors["judge"] = type(exc).__name__
        except Exception as exc:
            observation.schema_failure = isinstance(exc, (ValidationError, LLMResponseError))
            observation.error = type(exc).__name__
        finally:
            observation.latency_seconds = perf_counter() - start
        return observation


def _expectation_failures(label: str, observation: Observation) -> list[str]:
    """Report any failed expectations without changing the graph decision.

    Args:
        label (str): Checkpoint or follow-up being measured.
        observation (Observation): Completed target attempt.

    Returns:
        list[str]: Separate gate and fidelity failures.
    """
    failures = []
    missed_gate = observation.expected is not None and observation.actual != observation.expected
    if observation.error or missed_gate or observation.contradiction_found is False:
        failures.append(f"{label}: expectation failed ({observation.error or 'gate/contradiction'})")
    if observation.risk_mismatches:
        failures.append(f"{label}: supplied risk values changed")
    return failures


async def run_scenario(
    scenario: Scenario,
    settings: Settings,
    actors: EvaluationActors | None,
    *,
    max_follow_ups: int = DEFAULT_MAX_FOLLOW_UPS,
) -> dict[str, Any]:
    """Execute oracle checkpoints without resetting a divergent workflow.

    Args:
        scenario (Scenario): Golden inputs and expected decisions.
        settings (Settings): Target adapter configuration; fake is strictly offline.
        actors (EvaluationActors | None): Live simulator/judge, absent for replay.
        max_follow_ups (int): Extra live answers allowed per stage.

    Returns:
        dict[str, Any]: Trace, expectation failures, and measured metrics.
    """
    loader = PromptLoader.from_settings(settings)
    llm = (
        FakeBrainstormLLM(prompt_loader=loader)
        if actors is None
        else build_llm(settings=settings, prompt_loader=loader)
    )
    graph = build_turn_graph(llm=llm, renderer=MarkdownRenderer())
    conversation = _Conversation(
        graph,
        scenario,
        actors,
        adapter=llm if isinstance(llm, OpenAICompatibleBrainstormLLM) else None,
    )
    observations: list[Observation] = []
    failures: list[str] = []
    try:
        for index, turn in enumerate(scenario.turns, start=1):
            checkpoint = f"turn {index}"
            if conversation.completed or conversation.state.current_stage != turn.stage:
                error = "Workflow diverged from oracle checkpoint."
                observations.append(
                    Observation(
                        stage=turn.stage,
                        expected=turn.should_advance,
                        target_attempted=False,
                        error=error,
                    ),
                )
                failures.append(f"{checkpoint}: {error}")
                continue
            if actors is None and isinstance(llm, FakeBrainstormLLM):
                # An ignored turn may leave its fixture unread.
                llm.scripted_response_loader = partial(_recorded_analysis, turn.recorded_analysis)
            budget = max_follow_ups if actors and turn.should_advance else 0
            for attempt in range(budget + 1):
                observation = await conversation.attempt(turn, follow_up=attempt > 0)
                observations.append(observation)
                label = f"{checkpoint} follow-up {attempt}" if attempt else checkpoint
                if not observation.target_attempted:
                    failures.append(f"{label}: simulator failed; target not evaluated")
                    break
                failures.extend(_expectation_failures(label, observation))
                if observation.actual or not actors or not turn.should_advance:
                    break
            else:
                failures.append(f"{checkpoint}: Workflow diverged from oracle checkpoint.")
    finally:
        if isinstance(llm, OpenAICompatibleBrainstormLLM):
            await llm.client.close()
    if scenario.must_complete and not conversation.completed:
        failures.append("Workflow did not complete stage 7.")
    return {
        "scenario": scenario.id,
        "answer_mode": scenario.answer_mode.value if actors else "recorded",
        "passed": not failures,
        "failures": failures,
        "completed": conversation.completed,
        "metrics": calculate_metrics(observations),
        "observations": [item.model_dump(mode="json") for item in observations],
    }


async def evaluate(  # ruff: ignore[too-many-parameters] - explicit CLI options
    *,
    settings: Settings,
    models: list[str],
    scenarios_dir: Path,
    output_dir: Path,
    judge_model: str,
    max_follow_ups: int = DEFAULT_MAX_FOLLOW_UPS,
) -> bool:
    """Write JSON and Markdown reports, returning whether expectations passed.

    Args:
        settings (Settings): Connection settings; fake mode prohibits network use.
        models (list[str]): Target LiteLLM aliases.
        scenarios_dir (Path): Golden corpus directory.
        output_dir (Path): User-selected artifact directory.
        judge_model (str): Strong reference alias for privileged actors.
        max_follow_ups (int): Extra live answers allowed per stage.

    Returns:
        bool: All scenarios passed for every target.
    """
    scenarios = load_scenarios(scenarios_dir)
    reports: list[dict[str, Any]] = []
    for model in models:
        target = settings.model_copy(update={"model_name": model})
        client = None
        actors = None
        if target.llm_mode is not LLMMode.FAKE:
            target.validate_provider_configuration()
            client = AsyncOpenAI(
                base_url=target.openai_base_url,
                api_key=target.openai_api_key,
                timeout=target.openai_timeout_seconds,
                max_retries=0,
            )
            actors = EvaluationActors(client, judge_model)
        try:
            results = [
                await run_scenario(scenario, target, actors, max_follow_ups=max_follow_ups)
                for scenario in scenarios
            ]
        finally:
            if client:
                await client.close()
        observations = [
            Observation.model_validate(item) for result in results for item in result["observations"]
        ]
        reports.append({
            "model": model if actors else "recorded-fixtures",
            "requested_model": model,
            "mode": target.llm_mode.value,
            "metrics": calculate_metrics(observations),
            "max_follow_ups": max_follow_ups,
            "actor_usage": {
                "model": judge_model if actors else None,
                "judge_retries": actors.judge_retries if actors else 0,
                "judge_tokens": actors.judge_tokens if actors else 0,
                "simulator_tokens": (
                    actors.prompt_tokens + actors.completion_tokens - actors.judge_tokens if actors else 0
                ),
                "prompt_tokens": actors.prompt_tokens if actors else 0,
                "completion_tokens": actors.completion_tokens if actors else 0,
            },
            "scenarios": results,
        })
    write_reports(output_dir, reports)
    return all(result["passed"] for report in reports for result in report["scenarios"])


def write_reports(output_dir: Path, reports: list[dict[str, Any]]) -> None:
    """Write reviewable machine and human reports.

    Args:
        output_dir (Path): Artifact destination.
        reports (list[dict[str, Any]]): Per-model results.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "report.json").write_text(json.dumps({"version": 1, "models": reports}, indent=2) + "\n")
    lines = [
        "# Evaluation report",
        "",
        "Token cost is reported in tokens, not currency. Replay does not measure live model quality.",
        "",
    ]
    for report in reports:
        lines.extend([
            f"## {report['model']}",
            "",
            "```json",
            json.dumps({"target": report["metrics"], "actor_usage": report["actor_usage"]}, indent=2),
            "```",
            "",
        ])
        for result in report["scenarios"]:
            lines.append(
                f"- {result['scenario']}: {'PASS' if result['passed'] else 'FAIL'} {result['failures']}",
            )
            for index, item in enumerate(result["observations"], 1):
                lines.extend(
                    f"  - Turn {index} risk mismatch: {json.dumps(mismatch)}"
                    for mismatch in item["risk_mismatches"] or []
                )
                if item["actor_errors"]:
                    lines.append(f"  - Turn {index} actor errors: {item['actor_errors']}")
                if item["quality"]:
                    lines.append(f"  - Document {index} rubric: {json.dumps(item['quality'])}")
    (output_dir / "report.md").write_text("\n".join(lines) + "\n")
