from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

from openai import pydantic_function_tool

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
from unittest.mock import AsyncMock

import pytest
from openai import AsyncOpenAI

from brainstorm_agent.async_runner import run_async
from brainstorm_agent.core.answers import AnswerKind, ChosenAnswer
from brainstorm_agent.core.enums import ChallengePass, Language, LLMMode, Stage, StructuredOutputMode
from brainstorm_agent.core.models import (
    INVALIDATED,
    AssistantAnalysis,
    BrainstormSessionState,
    Clarification,
    DecisionItem,
    StageState,
)
from brainstorm_agent.core.partial_coverage import PartialField
from brainstorm_agent.exceptions import LLMResponseError
from brainstorm_agent.services.llm_client import (
    SERVER_OWNED_FIELDS,
    HelpItem,
    OpenAICompatibleBrainstormLLM,
    build_llm,
)
from brainstorm_agent.services.prompt_loader import PromptLoader
from brainstorm_agent.settings import Settings


def completion(content: str):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=None), finish_reason="stop"),
        ],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
    )


def make_llm(responses, mode=StructuredOutputMode.JSON_SCHEMA):
    client = cast(
        "AsyncOpenAI",
        SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=AsyncMock(side_effect=[completion(item) for item in responses]),
                ),
            ),
        ),
    )
    return OpenAICompatibleBrainstormLLM(
        client=client,
        settings=Settings(llm_mode=LLMMode.OPENAI, llm_output_mode=mode),
        prompt_loader=PromptLoader(),
    )


def analyze(llm):
    return run_async(
        llm.analyze(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            user_message="Les équipes perdent du temps",
            session_state=BrainstormSessionState(session_id="test"),
            current_stage_state=None,
        ),
    )


def payload():
    return (Path(__file__).parent / "fixtures" / "analysis-valid.json").read_text()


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


@pytest.mark.parametrize(
    "wrap",
    ["```json\n{}\n```", "```\n{}\n```\n"],
)
def test_fenced_json_needs_no_second_call(wrap):
    llm = make_llm([wrap.replace("{}", payload())], StructuredOutputMode.JSON_OBJECT)
    assert analyze(llm).extracted_fields.get("problem_statement") == "Temps perdu"
    assert cast("AsyncMock", llm.client.chat.completions.create).await_count == 1


def test_rejected_output_is_logged_without_its_content(mocker):
    logger = mocker.patch("brainstorm_agent.services.llm_client.get_logger").return_value
    analyze(make_llm(['{"summary": "secret project", "unknown": 1}', payload()]))
    logger.warning.assert_called_once()
    assert logger.warning.call_args.args == ("llm_output_rejected",)
    fields = logger.warning.call_args.kwargs
    assert fields["attempt"] == 1
    assert fields["errors"] == ["extra_forbidden"]
    assert "secret" not in str(fields)


@pytest.mark.parametrize("mode", list(StructuredOutputMode))
def test_provider_schema_leaves_out_server_owned_fields(mode):
    llm = make_llm([payload()], mode)
    analyze(llm)
    options = cast("AsyncMock", llm.client.chat.completions.create).call_args.kwargs
    prompt = options["messages"][-1]["content"]
    decoder = json.JSONDecoder()
    schemas = [decoder.raw_decode(prompt[prompt.index('{"$defs"') :])[0]]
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
                    {"role": role, "content": f"{role} message {turn}", "stage": stage.value}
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

    async def chunks() -> AsyncIterator[SimpleNamespace]:  # noqa: RUF029
        yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="Bonjour"))], usage=None)

    create.side_effect = None
    create.return_value = chunks()
    run_async(
        llm.reply(stage=analysis.stage, analysis=analysis, user_message="ok", language=Language.FR),
    )
    assert "Session language: French" in create.call_args.kwargs["messages"][0]["content"]


def test_invalid_twice_is_actionable():
    llm = make_llm(["bad", "bad"])
    with pytest.raises(LLMResponseError, match="LLM_OUTPUT_MODE"):
        analyze(llm)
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

    async def chunks() -> AsyncIterator[SimpleNamespace]:  # noqa: RUF029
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

    async def chunks() -> AsyncIterator[SimpleNamespace]:  # noqa: RUF029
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
    assert analysis.model_dump_json(exclude={"clarifications"}) in internal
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
