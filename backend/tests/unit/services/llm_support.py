from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock

from brainstorm_agent.async_runner import run_async
from brainstorm_agent.core.enums import LLMMode, Stage, StructuredOutputMode
from brainstorm_agent.core.models import BrainstormSessionState
from brainstorm_agent.services.llm_client import OpenAICompatibleBrainstormLLM
from brainstorm_agent.services.prompt_loader import PromptLoader
from brainstorm_agent.settings import Settings

if TYPE_CHECKING:
    from openai import AsyncOpenAI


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
