"""LangGraph state definitions."""

from __future__ import annotations

from typing import Any, NotRequired, TypedDict


class ProposalTurnInput(TypedDict, total=False):
    """Choices and proposal input classified by the API adapter."""

    answers: list[dict[str, Any]]
    quiet_text: bool
    typed_confirmation: dict[str, Any] | None


class TurnGraphState(ProposalTurnInput):
    """Graph state for one processed assistant turn."""

    on_delta: NotRequired[Any]
    session_id: str
    session_state: dict[str, Any]
    current_stage: str
    user_message: str
    # What the user typed, when `user_message` also carries server context (candidates, comments).
    user_text: NotRequired[str]
    # What the user typed, without the options chosen in the interface.
    typed_text: NotRequired[str]
    # Owner section comments the analysis reads this turn, one per line.
    comment_text: NotRequired[str]
    # Help given to the open questions, kept on the stage state (`QuestionHelp` dumps).
    question_help: NotRequired[list[dict[str, Any]]]
    # Help prepared in this turn, in the order it was asked: `{"question_id", "kind"}`.
    help_given: NotRequired[list[dict[str, str]]]
    # The assistant opens the stage: there is no user message.
    opening: NotRequired[bool]
    analysis: NotRequired[dict[str, Any]]
    # Conflicting statements put off with "I will explain" that still wait for it.
    deferred_contradictions: NotRequired[list[str]]
    # The turn says nothing of the project, as the proposal question copied alone.
    said_nothing: NotRequired[bool]
    # The server applies the turn itself, with no model call: clicks it applies, or nothing said.
    server_applied: NotRequired[bool]
    help_failed: NotRequired[bool]
    user_pitch: NotRequired[str | None]
    validation: NotRequired[dict[str, Any]]
    markdown: NotRequired[str]
    assistant_output: NotRequired[dict[str, Any]]
