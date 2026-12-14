from __future__ import annotations

from dataclasses import dataclass

import pytest

from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.models import AssistantTurnOutput
from brainstorm_agent.core.questions import SIMPLER_OPTION, SUGGEST_OPTION, OpenQuestionItem
from brainstorm_agent.core.vocabulary import document_word
from brainstorm_agent.services.openai_facade import OpenAIChatFacade


@dataclass
class _FakeSessionOverview:
    session_id: str
    language: Language = Language.EN


class _FakeSessionService:
    def __init__(self, language: Language = Language.EN) -> None:
        self.created_session_ids: list[str] = []
        self.processed_messages: list[tuple[str, str]] = []
        self.language = language

    def get_session(self, session_id: str) -> _FakeSessionOverview:
        return _FakeSessionOverview(session_id, self.language)

    def create_session(self) -> _FakeSessionOverview:
        session_id = f"session-{len(self.created_session_ids) + 1}"
        self.created_session_ids.append(session_id)
        return _FakeSessionOverview(session_id)

    def process_user_message(self, *, session_id: str, content: str) -> AssistantTurnOutput:
        self.processed_messages.append((session_id, content))
        return AssistantTurnOutput(
            prompt_tokens=123,
            completion_tokens=45,
            session_id=session_id,
            current_stage=Stage.STAGE_1_PROBLEM_FRAMING,
            processed_stage=Stage.STAGE_0_PITCH,
            stage_clear_enough=True,
            assistant_message="Stage accepted.",
            summary="Pitch clarified.",
            step_markdown=f"# {document_word('Structured Summary', self.language)}\n\nPitch clarified.",
            transition_decision_reason="Ready for the next stage.",
            next_stage=Stage.STAGE_1_PROBLEM_FRAMING,
        )


def test_openai_facade_creates_session_when_missing_metadata() -> None:
    session_service = _FakeSessionService()
    facade = OpenAIChatFacade(
        session_service=session_service,
        public_model_name="brainstorm-agent",
    )

    result = facade.process_chat_completion(
        model="brainstorm-agent",
        messages=[("system", "Ignore this"), ("user", "Clarify my project pitch")],
        metadata={},
    )

    assert result.session_id == "session-1"
    assert session_service.processed_messages == [("session-1", "Clarify my project pitch")]
    assert "# Structured Summary" in result.content
    assert result.prompt_tokens == 123
    assert result.completion_tokens == 45


def test_openai_facade_reuses_metadata_session_id() -> None:
    session_service = _FakeSessionService()
    facade = OpenAIChatFacade(
        session_service=session_service,
        public_model_name="brainstorm-agent",
    )

    result = facade.process_chat_completion(
        model="brainstorm-agent",
        messages=[("user", "Continue this brainstorm")],
        metadata={"session_id": "existing-session"},
    )

    assert result.session_id == "existing-session"
    assert session_service.created_session_ids == []
    assert session_service.processed_messages == [("existing-session", "Continue this brainstorm")]


@pytest.mark.parametrize(("language", "label"), [(Language.EN, "Help: "), (Language.FR, "Aide\u00a0: ")])
def test_openai_facade_names_the_help_a_question_offers(language: Language, label: str) -> None:
    session_service = _FakeSessionService(language)
    asked = session_service.process_user_message
    help_only = OpenQuestionItem(
        question="Who buys it?",
        options=[SUGGEST_OPTION[language], SIMPLER_OPTION[language]],
    )

    def with_question(*, session_id: str, content: str) -> AssistantTurnOutput:
        return asked(session_id=session_id, content=content).model_copy(
            update={"open_questions": [help_only]},
        )

    session_service.process_user_message = with_question  # ty: ignore[invalid-assignment]
    facade = OpenAIChatFacade(session_service=session_service, public_model_name="brainstorm-agent")

    result = facade.process_chat_completion(
        model="brainstorm-agent",
        messages=[("user", "Pitch")],
        metadata={},
    )

    # A chat client shows only this text: the help it may ask for must be in it.
    assert f"- Who buys it? | {label}{SUGGEST_OPTION[language]}; {SIMPLER_OPTION[language]}" in result.content


def test_openai_facade_writes_the_deliverable_in_the_session_language() -> None:
    facade = OpenAIChatFacade(
        session_service=_FakeSessionService(Language.FR),
        public_model_name="brainstorm-agent",
    )

    result = facade.process_chat_completion(
        model="brainstorm-agent",
        messages=[("user", "Pitch")],
        metadata={},
    )

    assert "# Synthèse" in result.content
    assert "Pitch clarified." in result.content
