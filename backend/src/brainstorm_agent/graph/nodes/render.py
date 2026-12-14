"""Compose the conversation reply and render the stage document."""

from __future__ import annotations

from typing import TYPE_CHECKING

from brainstorm_agent.core.answer_text import HELP_FAILED_REPLY, click_reply, help_reply
from brainstorm_agent.core.elicitation import selected_questions
from brainstorm_agent.core.enums import Stage
from brainstorm_agent.core.models import (
    AssistantAnalysis,
    StageValidationResult,
)
from brainstorm_agent.graph.nodes.questions import _given_help, _help_reply, _helped
from brainstorm_agent.graph.nodes.turn import (
    TurnNode,
    _said_nothing,
    _server_applied,
    _turn_clicks,
    turn_language,
)
from brainstorm_agent.services.llm_client import StreamingReply

if TYPE_CHECKING:
    from brainstorm_agent.graph.state import TurnGraphState
    from brainstorm_agent.services.llm_client import BrainstormLLM
    from brainstorm_agent.services.markdown import MarkdownRenderer


def _composed_reply(
    state: TurnGraphState,
    analysis: AssistantAnalysis,
    shown: AssistantAnalysis,
) -> str | None:
    """Write the reply of a turn the server handled alone: help, nothing said, or applied clicks.

    Args:
        state (TurnGraphState): Current graph state, after the help node.
        analysis (AssistantAnalysis): Analysis carrying the questions with their help.
        shown (AssistantAnalysis): Analysis as the reply shows it, its questions in display order.

    Returns:
        str | None: The reply, or None when a model writes it.
    """
    if (composed := _help_reply(state, analysis)) is not None:
        return composed
    if not _server_applied(state) or _said_nothing(state):
        return None
    language = turn_language(state)
    given = _given_help(state, analysis)
    help_text = help_reply(language, given) if given else None
    return click_reply(
        language,
        # The confirmation typed alone is told as the click it stands for.
        _turn_clicks(state) or [],
        help_text=HELP_FAILED_REPLY[language] if state.get("help_failed") else help_text,
        questions=shown.open_questions,
        clear=analysis.stage_is_clear_enough,
    )


def make_render_node(renderer: MarkdownRenderer, llm: BrainstormLLM) -> TurnNode:
    """Create the Markdown rendering node closure.

    Args:
        renderer (MarkdownRenderer): Markdown renderer.
        llm (BrainstormLLM): Conversational reply adapter.

    Returns:
        TurnNode: Graph node that renders Markdown.
    """

    async def render_step_markdown(state: TurnGraphState) -> dict[str, object]:
        analysis = AssistantAnalysis.model_validate(state["analysis"])
        validation = StageValidationResult.model_validate(state["validation"])
        stage = Stage(state["current_stage"])
        reply_analysis = analysis.model_copy(
            update={"open_questions": selected_questions(analysis.open_questions, _helped(state))},
        )
        callback = state.get("on_delta")
        composed = _composed_reply(state, analysis, reply_analysis)
        if composed is not None:
            # Help, a turn that says nothing or clicks the server applied: the server words the
            # reply, with no model call, so no model failure can lose the turn.
            analysis.assistant_message = composed
            if callback is not None:
                for part in composed.splitlines(keepends=True):
                    await callback(part)
        elif callback is not None and isinstance(llm, StreamingReply):
            parts = []
            async for part in llm.stream_reply(
                stage=stage,
                analysis=reply_analysis,
                user_message=state["user_message"],
                language=turn_language(state),
            ):
                parts.append(part)
                await callback(part)
            analysis.assistant_message = "".join(parts)
        else:
            analysis.assistant_message = await llm.reply(
                stage=stage,
                analysis=reply_analysis,
                user_message=state["user_message"],
                language=turn_language(state),
            )
            if callback is not None:
                for part in analysis.assistant_message.splitlines(keepends=True):
                    await callback(part)

        # The provider saw only selected questions. Return its cumulative usage with the full analysis.
        analysis.prompt_tokens = reply_analysis.prompt_tokens
        analysis.completion_tokens = reply_analysis.completion_tokens
        markdown = renderer.render(
            stage=stage,
            analysis=analysis,
            validation=validation,
            language=turn_language(state),
        )
        return {"markdown": markdown, "analysis": analysis.model_dump(mode="json")}

    return render_step_markdown
