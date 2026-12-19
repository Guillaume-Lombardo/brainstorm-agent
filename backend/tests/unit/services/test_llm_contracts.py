from __future__ import annotations

import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest
from openai import pydantic_function_tool

from brainstorm_agent.async_runner import run_async
from brainstorm_agent.core.enums import Language, Stage, StructuredOutputMode
from brainstorm_agent.core.models import (
    INVALIDATED,
    AssistantAnalysis,
    BrainstormSessionState,
    Clarification,
    DecisionItem,
    RiskAnalysis,
    StageState,
)
from brainstorm_agent.core.partial_coverage import PartialField
from brainstorm_agent.services.llm_contracts import SERVER_OWNED_FIELDS, provider_schema
from tests.unit.services.llm_support import analyze, make_llm, payload

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from unittest.mock import AsyncMock


@pytest.mark.parametrize(
    "wrap",
    ["```json\n{}\n```", "```\n{}\n```\n"],
)
def test_fenced_json_needs_no_second_call(wrap):
    llm = make_llm([wrap.replace("{}", payload())], StructuredOutputMode.JSON_OBJECT)
    assert analyze(llm).extracted_fields.get("problem_statement") == "Temps perdu"
    assert cast("AsyncMock", llm.client.chat.completions.create).await_count == 1


@pytest.mark.parametrize("mode", list(StructuredOutputMode))
def test_provider_schema_leaves_out_server_owned_fields(mode):
    llm = make_llm([payload()], mode)
    analyze(llm)
    options = cast("AsyncMock", llm.client.chat.completions.create).call_args.kwargs
    prompt = " ".join(message["content"] for message in options["messages"])
    decoder = json.JSONDecoder()
    schemas = []
    if mode is StructuredOutputMode.JSON_OBJECT:
        schema, _ = decoder.raw_decode(prompt[prompt.index('{"$defs"') :])
        assert '"title":' not in json.dumps(schema)
        schemas.append(schema)
    else:
        assert '{"$defs"' not in prompt
    if mode is StructuredOutputMode.JSON_SCHEMA:
        schemas.append(options["response_format"]["json_schema"]["schema"])
    if mode is StructuredOutputMode.TOOL:
        schemas.append(options["tools"][0]["function"]["parameters"])
    for schema in schemas:
        assert set(schema["required"]) <= set(schema["properties"])
        assert not SERVER_OWNED_FIELDS & set(schema["properties"])
        assert {"summary", "extracted_fields", "open_questions"} <= set(schema["properties"])
        assert "Clarification" not in schema["$defs"]
        # Help options are derived by the server from the options: the model never writes them.
        assert not {"conflict", "help_options"} & set(schema["$defs"]["OpenQuestionItem"]["properties"])
        assert not {"HelpOption", "HelpKind", "ConflictQuestion"} & set(schema["$defs"])


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("proposed from the earlier stages, to confirm", []),
        ("proposé à partir des étapes précédentes, à confirmer", []),
        (
            "proposed from the earlier stages, to confirm: Who owns the quotes?",
            [PartialField(field="problem_statement", detail="Who owns the quotes?")],
        ),
        (
            "proposé à partir des étapes précédentes, à confirmer: Qui valide les devis ?",
            [PartialField(field="problem_statement", detail="Qui valide les devis ?")],
        ),
        (
            "Which team loses time?",
            [PartialField(field="problem_statement", detail="Which team loses time?")],
        ),
    ],
)
def test_provider_partial_fields_keep_only_the_gap(reason, expected):
    data = json.loads(payload())
    data["partial_fields"] = [{"field": "problem_statement", "reason": reason}]

    analysis = analyze(make_llm([json.dumps(data)]))

    assert analysis.partial_fields == expected


def test_analysis_without_server_owned_fields_is_accepted():
    slim = {key: value for key, value in json.loads(payload()).items() if key not in SERVER_OWNED_FIELDS}
    llm = make_llm([json.dumps(slim)])
    analysis = analyze(llm)
    assert analysis.stage is Stage.STAGE_1_PROBLEM_FRAMING
    assert not analysis.assistant_message
    assert cast("AsyncMock", llm.client.chat.completions.create).await_count == 1


def test_analysis_context_replaces_older_messages_by_the_structured_state():
    llm = make_llm([payload()])
    stage = Stage.STAGE_1_PROBLEM_FRAMING
    run_async(
        llm.analyze(
            stage=stage,
            user_message="Latest message",
            session_state=BrainstormSessionState(
                session_id="test",
                transcript=[
                    {
                        "role": role,
                        "content": f"{role} message {turn}",
                        "typed": f"{role} message {turn}",
                        "stage": stage.value,
                    }
                    for turn in range(4)
                    for role in ("user", "assistant")
                ],
            ),
            current_stage_state=StageState(
                stage=stage,
                summary="Structured summary",
                assistant_message="assistant message 3",
                clarifications=[Clarification(question_id="q", question="Who?", answer="Raw old answer")],
                decisions=[DecisionItem(id="d1", statement="Kept decision")],
                latest_markdown="# Rendered document",
            ),
        ),
    )
    prompt = cast("AsyncMock", llm.client.chat.completions.create).call_args.kwargs["messages"][-1]["content"]
    for kept in (
        "user message 2",
        "assistant message 2",
        "user message 3",
        "Structured summary",
        "Kept decision",
    ):
        assert kept in prompt
    for dropped in ("message 0", "message 1", "Raw old answer", "# Rendered document"):
        assert dropped not in prompt
    assert prompt.count("assistant message 3") == 1
    assert "Latest message" in prompt


def test_analysis_context_holds_only_the_earlier_stages_that_still_hold():
    stage = Stage.STAGE_2_USER_STORY_MAPPING
    llm = make_llm([json.dumps({"stage": stage.value, "summary": "Map", "assistant_message": ""})])
    states = {
        Stage.STAGE_0_PITCH: StageState(stage=Stage.STAGE_0_PITCH, summary="Pitch summary"),
        Stage.STAGE_1_PROBLEM_FRAMING: StageState(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            summary="Stale framing summary",
            stale=True,
        ),
        Stage.STAGE_3_EVENT_STORMING: StageState(
            stage=Stage.STAGE_3_EVENT_STORMING,
            summary="Later events summary",
        ),
    }
    run_async(
        llm.analyze(
            stage=stage,
            user_message="Latest message",
            session_state=BrainstormSessionState(
                session_id="test",
                stage_states={stage.value: state for stage, state in states.items()},
                transcript=[
                    {"role": "user", "content": "Untagged pitch words"},
                    {"role": "user", "content": "Pitch words", "stage": Stage.STAGE_0_PITCH.value},
                    {
                        "role": "user",
                        "content": "Stale framing words",
                        "stage": Stage.STAGE_1_PROBLEM_FRAMING.value,
                    },
                    {"role": "user", "content": "Story words", "stage": stage.value},
                    {
                        "role": "user",
                        "content": "Invalidated story words",
                        "stage": stage.value,
                        INVALIDATED: "true",
                    },
                    {
                        "role": "user",
                        "content": "Later event words",
                        "stage": Stage.STAGE_3_EVENT_STORMING.value,
                    },
                ],
            ),
            current_stage_state=None,
        ),
    )
    prompt = cast("AsyncMock", llm.client.chat.completions.create).call_args.kwargs["messages"][-1]["content"]
    assert "Pitch summary" in prompt
    assert "Stale framing summary" not in prompt
    assert "Later events summary" not in prompt
    # The exchanges of a stale or a later stage do not reach the model either.
    assert all(words in prompt for words in ("Pitch words", "Story words"))
    # An exchange saved before exchanges carried their stage may belong to any of them.
    assert "Untagged pitch words" not in prompt
    assert "Stale framing words" not in prompt
    assert "Later event words" not in prompt
    # Nor does one a reopening invalidated, though its stage is worked on again.
    assert "Invalidated story words" not in prompt


def test_prompts_state_the_session_language():
    llm = make_llm([payload()])
    analysis = run_async(
        llm.analyze(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            user_message="ok",
            session_state=BrainstormSessionState(session_id="test"),
            current_stage_state=None,
            language=Language.FR,
        ),
    )
    create = cast("AsyncMock", llm.client.chat.completions.create)
    assert "Session language: French" in create.call_args.kwargs["messages"][-1]["content"]

    async def chunks() -> AsyncIterator[SimpleNamespace]:  # ruff: ignore[unused-async]
        yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="Bonjour"))], usage=None)

    create.side_effect = None
    create.return_value = chunks()
    run_async(
        llm.reply(stage=analysis.stage, analysis=analysis, user_message="ok", language=Language.FR),
    )
    assert "Session language: French" in create.call_args.kwargs["messages"][0]["content"]


def test_analysis_provider_schema_has_no_open_objects():

    schema = pydantic_function_tool(AssistantAnalysis)["function"]["parameters"]

    def check(node) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node.get("additionalProperties") is False
            for child in node.values():
                check(child)
        elif isinstance(node, list):
            for child in node:
                check(child)

    check(schema)


def test_pitch_defers_implementation_details_and_keeps_user_evidence():
    stage = Stage.STAGE_0_PITCH
    llm = make_llm(['{"summary":"CSV import","extracted_fields":{}}'], StructuredOutputMode.JSON_OBJECT)
    run_async(
        llm.analyze(
            stage=stage,
            user_message="Import CSV",
            session_state=BrainstormSessionState(session_id="test"),
            current_stage_state=None,
        ),
    )
    system, request = cast("AsyncMock", llm.client.chat.completions.create).call_args.kwargs["messages"]
    assert "delimiter" in request["content"]
    assert "mitigations" in system["content"]
    assert "backlog item" not in request["content"]


def test_framing_distinguishes_targets_from_measurement_and_risk_plans():
    llm = make_llm([payload()])
    analyze(llm)
    prompt = cast("AsyncMock", llm.client.chat.completions.create).call_args.kwargs["messages"][-1]["content"]
    assert "write numeric targets as digits" in prompt
    assert "ratings and mitigations belong to stage 5" in prompt


@pytest.mark.parametrize(
    ("stage", "source"),
    [
        (Stage.STAGE_2_USER_STORY_MAPPING, "capabilities"),
        (Stage.STAGE_4_IMPACT_MAPPING, "users_actors"),
        (Stage.STAGE_7_DELIVERY_SLICING, "aggregates"),
    ],
)
def test_stage_references_require_exact_labels(stage, source):
    prompt = make_llm([]).prompt_loader.stage_prompt(stage)
    assert f"exactly from {source}" in prompt


def test_fact_references_need_the_risk_attribute_enum_even_on_initial_extraction():
    for model in (AssistantAnalysis, RiskAnalysis):
        definitions = provider_schema(model.model_json_schema(), model)["$defs"]
        assert "RiskChoice" not in definitions
        assert "RiskAttribute" in definitions
        assert "RiskEvidence" in definitions
        assert ("RiskEdit" in definitions) == (model is RiskAnalysis)
