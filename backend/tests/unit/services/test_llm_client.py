from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest
from openai import AsyncOpenAI

from brainstorm_agent.async_runner import run_async
from brainstorm_agent.core.answers import AnswerKind, ChosenAnswer
from brainstorm_agent.core.enums import ChallengePass, Language, Stage, StructuredOutputMode
from brainstorm_agent.core.models import (
    AssistantAnalysis,
    BrainstormSessionState,
    Clarification,
    ReadinessItem,
    RiskAnalysis,
    RiskItem,
    StageState,
)
from brainstorm_agent.exceptions import LLMResponseError
from brainstorm_agent.services.llm_client import OpenAICompatibleBrainstormLLM, build_llm
from brainstorm_agent.services.prompt_loader import PromptLoader
from brainstorm_agent.settings import Settings
from tests.unit.services.llm_support import analyze, completion, make_llm, payload

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from unittest.mock import AsyncMock

    from brainstorm_agent.services.llm_help import HelpItem


@pytest.mark.parametrize(
    "invalid",
    [
        (Path(__file__).parent / "fixtures" / "analysis-invalid.txt").read_text(),
        (Path(__file__).parent / "fixtures" / "analysis-mismatch.json").read_text(),
        '{"summary":"ok","assistant_message":"ok","extracted_fields":{"unknown":"x"}}',
    ],
)
def test_retry_invalid_json_and_schema(invalid):
    llm = make_llm([invalid, payload()])
    analysis = analyze(llm)
    assert analysis.extracted_fields.get("problem_statement") == "Temps perdu"
    assert analysis.prompt_tokens == 20
    assert cast("AsyncMock", llm.client.chat.completions.create).await_count == 2
    assert (
        "Validation error"
        in cast("AsyncMock", llm.client.chat.completions.create).call_args.kwargs["messages"][-1]["content"]
    )


def test_rejected_output_is_logged_without_its_content(mocker):
    logger = mocker.patch("brainstorm_agent.services.llm_client.get_logger").return_value
    analyze(make_llm(['{"summary": "secret project", "unknown": 1}', payload()]))
    logger.warning.assert_called_once()
    assert logger.warning.call_args.args == ("llm_output_rejected",)
    fields = logger.warning.call_args.kwargs
    assert fields["attempt"] == 1
    assert fields["errors"] == ["extra_forbidden"]
    assert "secret" not in str(fields)


def test_a_provider_question_cannot_postpone_a_conflict():
    data = json.loads(payload())
    data["open_questions"] = [
        {
            "question": "When does the pilot start?",
            "options": ["Later"],
            "conflict": {"statements": ["Q1 or Q3"], "defer_option": "Later"},
        },
    ]
    analysis = analyze(make_llm([json.dumps(data)], StructuredOutputMode.JSON_OBJECT))
    assert analysis.open_questions[0].conflict is None


def test_a_fact_whose_field_the_provider_left_out_is_still_bound_by_its_text():
    """A missing `field` is not an explicit null: the merge can still bind the fact by its text."""
    data = json.loads(payload())
    data["facts"] = [
        {"id": "left-out", "statement": "problem_statement: Teams lose time"},
        {"id": "none", "statement": "problem_statement: Teams lose time", "field": None},
    ]
    analysis = analyze(make_llm([json.dumps(data)]))
    assert [("field" in item.model_fields_set, item.field) for item in analysis.facts] == [
        (False, None),
        (True, None),
    ]
    fields = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING).extracted_fields
    assert [item.bound_to(type(fields).model_fields).field for item in analysis.facts] == [
        "problem_statement",
        None,
    ]


def test_invalid_twice_is_actionable():
    llm = make_llm(["bad", "bad"])
    with pytest.raises(LLMResponseError, match="LLM_OUTPUT_MODE") as error:
        analyze(llm)
    assert (error.value.prompt_tokens, error.value.completion_tokens) == (20, 10)
    assert cast("AsyncMock", llm.client.chat.completions.create).await_count == 2


@pytest.mark.parametrize("mode", [StructuredOutputMode.JSON_SCHEMA, StructuredOutputMode.JSON_OBJECT])
def test_partial_patch_and_output_contract(mode):
    llm = make_llm([payload()], mode)
    analysis = analyze(llm)
    assert analysis.extracted_fields.get("users_actors") is None
    options = cast("AsyncMock", llm.client.chat.completions.create).call_args.kwargs
    assert options["response_format"]["type"] == mode.value
    if mode is StructuredOutputMode.JSON_SCHEMA:
        schema = options["response_format"]["json_schema"]
        assert schema["strict"] is True
        assert schema["schema"]["additionalProperties"] is False


def test_build_llm_returns_async_adapter():
    llm = build_llm(
        settings=Settings(openai_api_key="test", openai_base_url="https://provider.invalid/v1"),
        prompt_loader=PromptLoader(),
    )
    assert isinstance(llm, OpenAICompatibleBrainstormLLM)
    assert isinstance(llm.client, AsyncOpenAI)


def test_tool_fallback_parses_arguments():
    llm = make_llm([], StructuredOutputMode.TOOL)
    result = completion("")
    result.choices[0].message.tool_calls = [SimpleNamespace(function=SimpleNamespace(arguments=payload()))]
    cast("AsyncMock", llm.client.chat.completions.create).side_effect = [result]
    assert analyze(llm).summary == "Les équipes perdent du temps"
    assert (
        cast("AsyncMock", llm.client.chat.completions.create).call_args.kwargs["tool_choice"]["function"][
            "name"
        ]
        == "submit_analysis"
    )


def test_reply_stream_accounts_usage():
    llm = make_llm([payload()])
    analysis = analyze(llm)

    async def chunks() -> AsyncIterator[SimpleNamespace]:  # ruff: ignore[unused-async]
        yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="Bonjour"))], usage=None)
        yield SimpleNamespace(choices=[], usage=SimpleNamespace(prompt_tokens=20, completion_tokens=3))

    cast("AsyncMock", llm.client.chat.completions.create).side_effect = None
    cast("AsyncMock", llm.client.chat.completions.create).return_value = chunks()
    assert run_async(llm.reply(stage=analysis.stage, analysis=analysis, user_message="Bonjour")) == "Bonjour"
    assert analysis.prompt_tokens == 30
    assert analysis.completion_tokens == 8


def test_reply_keeps_the_analysis_as_internal_context():
    llm = make_llm([payload()])
    analysis = analyze(llm)
    analysis.clarifications = [Clarification(question_id="q", question="Who?", answer="Raw old answer")]

    async def chunks() -> AsyncIterator[SimpleNamespace]:  # ruff: ignore[unused-async]
        yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="Bonjour"))], usage=None)

    create = cast("AsyncMock", llm.client.chat.completions.create)
    create.side_effect = None
    create.return_value = chunks()
    run_async(llm.reply(stage=analysis.stage, analysis=analysis, user_message="Mon pitch"))
    system, user = create.call_args.kwargs["messages"]
    # The shared system prompt asks for JSON on structured tasks: the reply must not echo it.
    assert "never output json" in system["content"].lower()
    assert user["content"].startswith("User message:\nMon pitch\n\n")
    internal = user["content"].split("Internal analysis", 1)[1]
    assert analysis.summary in internal
    assert "extracted_fields" not in internal
    assert "prompt_tokens" not in internal
    assert "Raw old answer" not in internal


def test_challenge_only_appends_findings():
    llm = make_llm([payload(), '{"findings":["Contradiction"]}'])
    analysis = analyze(llm)
    llm.settings.llm_challenge_pass = ChallengePass.FINDINGS
    fields = analysis.extracted_fields.model_dump()
    result = run_async(llm.challenge(stage=analysis.stage, analysis=analysis))
    assert result.extracted_fields.model_dump() == fields
    assert result.contradictions == ["Contradiction"]


def test_missing_provider_configuration_fails_before_client_creation(mocker):
    client = mocker.patch("brainstorm_agent.services.llm_client.AsyncOpenAI")
    with pytest.raises(ValueError, match=r"OPENAI_BASE_URL.*OPENAI_API_KEY"):
        build_llm(settings=Settings(openai_api_key=None, openai_base_url=None), prompt_loader=PromptLoader())
    client.assert_not_called()


def _help(
    llm: OpenAICompatibleBrainstormLLM,
    previous_stages: dict[str, object] | None = None,
) -> list[HelpItem]:
    request = ChosenAnswer(
        question_id="q-1",
        question="Who uses it?",
        asked="Who uses it?",
        option="Suggest a few answers",
        kind=AnswerKind.SUGGEST,
    )
    return run_async(
        llm.help_questions(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            requests=[request],
            analysis=AssistantAnalysis(summary="", assistant_message=""),
            language=Language.EN,
            previous_stages=previous_stages,
        ),
    )


def test_help_with_too_few_candidates_is_repaired():
    one = json.dumps({"items": [{"question_id": "q-1", "question": "", "options": ["Sales", " Sales "]}]})
    two = json.dumps({"items": [{"question_id": "q-1", "question": "", "options": ["Sales", "Support"]}]})
    llm = make_llm([one, two])
    [item] = _help(llm)
    assert item.options == ["Sales", "Support"]
    create = cast("AsyncMock", llm.client.chat.completions.create)
    assert create.await_count == 2
    assert "missing or unusable" in create.call_args.kwargs["messages"][-1]["content"]


def test_a_simpler_question_that_repeats_the_question_is_repaired():
    request = ChosenAnswer(
        question_id="q-1",
        question="Who uses it?",
        asked="Who uses it?",
        option="Ask me a simpler question about it",
        kind=AnswerKind.SIMPLER,
    )
    same = json.dumps({"items": [{"question_id": "q-1", "question": " Who uses  it? ", "options": []}]})
    new = json.dumps({"items": [{"question_id": "q-1", "question": "Who is it for?", "options": []}]})
    llm = make_llm([same, new])
    [item] = run_async(
        llm.help_questions(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            requests=[request],
            analysis=AssistantAnalysis(summary="", assistant_message=""),
            language=Language.EN,
        ),
    )
    assert item.question == "Who is it for?"
    assert cast("AsyncMock", llm.client.chat.completions.create).await_count == 2


def test_help_still_missing_after_the_repair_fails_the_turn():
    empty = json.dumps({"items": []})
    llm = make_llm([empty, empty])
    with pytest.raises(LLMResponseError):
        _help(llm)


def test_help_is_grounded_in_the_pitch():
    two = json.dumps({"items": [{"question_id": "q-1", "question": "", "options": ["Sales", "Support"]}]})
    llm = make_llm([two])
    _help(llm, {"stage_0_pitch": {"summary": "A CRM for field sales teams", "fields": {}}})
    prompt = cast("AsyncMock", llm.client.chat.completions.create).call_args.kwargs["messages"][-1]["content"]
    assert "A CRM for field sales teams" in prompt


def test_clear_stage_without_questions_reuses_summary_without_a_reply_call():
    llm = make_llm([payload()])
    analysis = analyze(llm)
    analysis.stage_is_clear_enough = True
    analysis.open_questions = []
    analysis.contradictions = []
    analysis.uncertainties = []
    reply = run_async(llm.reply(stage=analysis.stage, analysis=analysis, user_message="Oui"))
    assert reply == analysis.summary
    assert cast("AsyncMock", llm.client.chat.completions.create).await_count == 1


def test_extraction_context_only_adds_unresolved_non_field_checks():
    llm = make_llm([payload()])
    stage = Stage.STAGE_1_PROBLEM_FRAMING
    current = StageState(
        stage=stage,
        readiness=[
            ReadinessItem(id="field:users_actors", passed=False, message="Missing users"),
            ReadinessItem(id="complete", passed=True, message="Complete"),
            ReadinessItem(id="numeric", passed=False, message="Missing target"),
        ],
    )
    run_async(
        llm.analyze(
            stage=stage,
            user_message="Update",
            session_state=BrainstormSessionState(session_id="test"),
            current_stage_state=current,
        ),
    )
    messages = cast("AsyncMock", llm.client.chat.completions.create).call_args.kwargs["messages"]
    context = next(
        json.loads(line) for line in messages[-1]["content"].splitlines() if line.startswith('{"current":')
    )
    assert context["current"]["failed_checks"] == ["Missing target"]


def test_typed_risk_edits_survive_provider_validation_without_granting_authority():
    stage = Stage.STAGE_1_PROBLEM_FRAMING
    saved = RiskItem(
        id="R1",
        category="privacy",
        description="Leak",
        impact="low",
        probability="low",
        action="Audit",
        mitigation="Encrypt",
    )
    data = json.loads(payload())
    data["risk_edits"] = [{"risk_id": "R1", "attribute": "impact", "value": "high"}]
    data["open_questions"] = [
        {
            "question": "Approved?",
            "risk_choice": {"risk_id": "R1", "attribute": "impact", "current": "low", "candidates": ["high"]},
        },
    ]
    llm = make_llm([json.dumps(data)])
    result = run_async(
        llm.analyze(
            stage=stage,
            user_message="R1 impact high",
            session_state=BrainstormSessionState(session_id="test"),
            current_stage_state=StageState(stage=stage, risks=[saved]),
        ),
    )
    assert isinstance(result, RiskAnalysis)
    assert result.risk_edits[0].model_dump(mode="json") == data["risk_edits"][0]
    assert result.open_questions[0].risk_choice is None
