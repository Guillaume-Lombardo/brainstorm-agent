import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from brainstorm_agent.async_runner import run_async
from brainstorm_agent.core.enums import Stage
from brainstorm_agent.evaluation.actors import EvaluationActors
from brainstorm_agent.evaluation.models import load_scenarios
from brainstorm_agent.evaluation.runner import default_scenarios


def test_simulator_has_no_oracle_and_judge_rubric():
    complete = AsyncMock(
        return_value=SimpleNamespace(
            usage=SimpleNamespace(prompt_tokens=5, completion_tokens=2),
            choices=[
                SimpleNamespace(
                    finish_reason="stop",
                    message=SimpleNamespace(content="I export monthly reports"),
                ),
            ],
        ),
    )
    client = MagicMock()
    client.chat.completions.create = complete
    actors = EvaluationActors(client, "reference")
    scenario = load_scenarios(default_scenarios())[0]
    assert run_async(actors.answer(scenario, "Who uses it?")) == "I export monthly reports"
    payload = json.loads(complete.call_args.kwargs["messages"][1]["content"])
    assert set(payload) == {"persona", "hidden_facts", "question"}
    complete.return_value.choices[0].message.content = json.dumps(
        {"specificity": 3, "traceability": 2, "no_invented_facts": 4, "rationale": "Supported"},
    )
    assert run_async(actors.judge(["Monthly reports"], "Document")).traceability == 2
    assert actors.prompt_tokens == 10


def _completion(content: str, reason: str = "stop") -> SimpleNamespace:
    return SimpleNamespace(
        usage=SimpleNamespace(prompt_tokens=5, completion_tokens=2),
        choices=[SimpleNamespace(finish_reason=reason, message=SimpleNamespace(content=content))],
    )


_SCORE = '{"specificity":3,"traceability":2,"no_invented_facts":4,"rationale":"Supported"}'


@pytest.mark.parametrize("fence", ["", "json"])
def test_judge_uses_json_mode_and_accepts_a_single_fenced_score(fence):
    client = MagicMock()
    complete = AsyncMock(return_value=_completion(f"  ```{fence}\n{_SCORE}\n```  "))
    client.chat.completions.create = complete
    actors = EvaluationActors(client, "reference")
    assert run_async(actors.judge(["A"], "Doc")).specificity == 3
    complete.assert_awaited_once()
    assert complete.call_args.kwargs["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize(
    "first",
    [
        _completion("preface " + _SCORE),
        _completion(_SCORE.replace(":3", ":7")),
        _completion(_SCORE.replace(":3", ":true")),
        _completion(_SCORE, reason="length"),
    ],
)
def test_judge_repairs_once_and_bills_both_responses(first):
    client = MagicMock()
    complete = AsyncMock(side_effect=[first, _completion(_SCORE)])
    client.chat.completions.create = complete
    actors = EvaluationActors(client, "reference")
    assert run_async(actors.judge(["A"], "Doc")).specificity == 3
    assert complete.await_count == 2
    assert actors.prompt_tokens == 10
    assert actors.completion_tokens == 4
    first_request, retry = [call.kwargs for call in complete.await_args_list]
    assert first_request["response_format"] == retry["response_format"] == {"type": "json_object"}
    assert first_request["messages"][0] != retry["messages"][0]
    assert first_request["messages"][1] == retry["messages"][1]


def test_judge_rejects_twice_invalid_output_and_never_relaxes_schema():
    client = MagicMock()
    complete = AsyncMock(return_value=_completion(_SCORE.replace("Supported", "")))
    client.chat.completions.create = complete
    actors = EvaluationActors(client, "reference")
    with pytest.raises(ValueError, match="rationale"):
        run_async(actors.judge(["A"], "Doc"))
    assert complete.await_count == 2


def test_simulator_gets_current_private_brief_without_future_answers_or_oracle():
    scenario = load_scenarios(default_scenarios())[0]
    scenario.turns[0].answer = "secret replay answer"
    scenario.turns[0].recorded_analysis = {"summary": "secret analysis"}
    client = MagicMock()
    complete = AsyncMock(return_value=_completion("My pitch"))
    client.chat.completions.create = complete
    actors = EvaluationActors(client, "reference")
    run_async(actors.answer(scenario, "Pitch?", stage=Stage.STAGE_0_PITCH))
    request = complete.call_args.kwargs
    assert "response_format" not in request
    payload = json.loads(request["messages"][1]["content"])
    assert "closed ledger" in str(payload)
    assert "slice-0" not in str(payload)
    assert "secret" not in str(payload)
    assert "should_advance" not in str(payload)
    assert "expected_risks" not in str(payload)


def test_simulator_remembers_prior_briefs_without_later_commitments():
    scenario = load_scenarios(default_scenarios())[0]
    client = MagicMock()
    complete = AsyncMock(return_value=_completion("The same accountants."))
    client.chat.completions.create = complete
    actors = EvaluationActors(client, "reference")
    run_async(actors.answer(scenario, "Who?", stage=Stage.STAGE_2_USER_STORY_MAPPING))
    notes = json.loads(complete.call_args.kwargs["messages"][1]["content"])
    assert "40 clients" in str(notes)
    assert "slice-0" not in str(notes)
