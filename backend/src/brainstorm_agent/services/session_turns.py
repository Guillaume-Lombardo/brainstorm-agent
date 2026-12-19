"""Turn processing and streaming for a session."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable  # ruff: ignore[typing-only-standard-library-import]
from contextlib import suppress
from typing import TYPE_CHECKING
from uuid import uuid4

from brainstorm_agent.async_runner import run_async
from brainstorm_agent.core.application import (
    TURN_LOCKED_MESSAGE,
    AnalysisStatus,
    CoverageUpdated,
    DocumentUpdated,
    MessageDelta,
    ReviewRequired,
    StageChanged,
    TurnCompleted,
    TurnError,
    TurnEvent,
    TurnStarted,
)
from brainstorm_agent.core.enums import Modality, Stage
from brainstorm_agent.exceptions import ConflictError, LLMResponseError, LockAcquisitionError
from brainstorm_agent.logging import get_logger
from brainstorm_agent.services.turn_processor import TurnProcessor

if TYPE_CHECKING:
    from brainstorm_agent.core.answers import QuestionAnswer
    from brainstorm_agent.core.models import AssistantTurnOutput


def _turn_error(exc: Exception, session_id: str, turn_id: str) -> TurnError:
    """Log why a streamed turn failed and build the error the client may see.

    Args:
        exc (Exception): Failure of the turn.
        session_id (str): Session identifier.
        turn_id (str): Turn identifier.

    Returns:
        TurnError: Terminal event; generic unless the client can act on the cause.
    """
    # The client only gets a generic error: keep the cause in the server logs.
    logger = get_logger(__name__)
    if isinstance(exc, LLMResponseError):
        # The chained validation error quotes model output, hence user content: log
        # controlled fields only (the plain ValueError messages are the adapter's own).
        cause = exc.__cause__
        # No traceback: it would quote model output.
        logger.error(
            "turn_failed",
            session_id=session_id,
            turn_id=turn_id,
            error="LLMResponseError",
            stage=exc.stage,
            reason=exc.message,
            cause=type(cause).__name__ if cause else None,
            cause_message=str(cause) if type(cause) is ValueError else None,
        )
    else:
        logger.error("turn_failed", session_id=session_id, turn_id=turn_id, exc_info=exc)
    if isinstance(exc, LockAcquisitionError):
        return TurnError(message=TURN_LOCKED_MESSAGE)
    if isinstance(exc, ConflictError):
        # Retrying the same request cannot help: the user must read the current state.
        return TurnError(code="conflict", reason=exc.reason, message=str(exc))
    return TurnError()


class SessionTurns(TurnProcessor):
    """Process, persist and stream turns under the session lock."""

    async def aprocess_user_message(  # ruff: ignore[too-many-parameters] - Keyword-only turn inputs
        self,
        *,
        session_id: str,
        content: str,
        modality: Modality = Modality.TEXT,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
        answers: list[QuestionAnswer] | None = None,
        turn_id: str | None = None,
        recorded: list[str] | None = None,
        stage: Stage | None = None,
        may_open: bool = False,
    ) -> AssistantTurnOutput:
        """Process one user message through the orchestration graph.

        Args:
            session_id (str): Session identifier.
            content (str): User message content.
            modality (Modality): Input modality.
            on_delta (Callable[[str], Awaitable[None]] | None): Optional async reply delta consumer.
            answers (list[QuestionAnswer] | None): Options chosen for open questions.
            turn_id (str | None): Id the stored user message takes, as announced to the client.
            recorded (list[str] | None): Receives the id of the document version the turn
                writes, if it writes one.
            stage (Stage | None): Stage shown when the message was written, checked under the lock.
            may_open (bool): Whether a message that says nothing on a stage nobody worked on opens
                it, as the workspace does.

        Returns:
            AssistantTurnOutput: Structured assistant response.
        """
        committed = await self._process_turn(
            session_id=session_id,
            content=content,
            modality=modality,
            on_delta=on_delta,
            answers=answers or [],
            turn_id=turn_id,
            recorded=recorded,
            stage=stage,
            may_open=may_open,
        )
        return committed.output

    async def aopen_stage(
        self,
        *,
        session_id: str,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
        recorded: list[str] | None = None,
        stage: Stage | None = None,
    ) -> AssistantTurnOutput:
        """Let the assistant start the current stage from what earlier stages established.

        Args:
            session_id (str): Session identifier.
            on_delta (Callable[[str], Awaitable[None]] | None): Async reply delta consumer.
            recorded (list[str] | None): Receives the id of the document version written.
            stage (Stage | None): Stage the caller expects to open.

        Returns:
            AssistantTurnOutput: Prepared proposals and first questions.
        """
        committed = await self._process_turn(
            session_id=session_id,
            content=None,
            modality=Modality.TEXT,
            on_delta=on_delta,
            answers=[],
            recorded=recorded,
            stage=stage,
        )
        return committed.output

    def process_user_message(
        self,
        *,
        session_id: str,
        content: str,
        modality: Modality = Modality.TEXT,
        answers: list[QuestionAnswer] | None = None,
        stage: Stage | None = None,
    ) -> AssistantTurnOutput:
        """Process a turn for synchronous API callers.

        Args:
            session_id (str): Session id.
            content (str): User input.
            modality (Modality): Input modality.
            answers (list[QuestionAnswer] | None): Options chosen for open questions.
            stage (Stage | None): Stage shown when the message was written, checked under the lock.

        Returns:
            AssistantTurnOutput: Committed assistant response.
        """
        return run_async(
            self.aprocess_user_message(
                session_id=session_id,
                content=content,
                modality=modality,
                answers=answers,
                stage=stage,
            ),
        )

    def prepare_turn(self, session_id: str, stage: Stage | None = None) -> None:
        """Authorize before sending stream headers.

        Args:
            session_id (str): Owned session.
            stage (Stage | None): Stage shown when the message was written, if the client named it.
        """
        self._require_turn_allowed(
            self.session.sessions.to_state(self.session.require_owned(session_id)),
            stage,
        )

    def prepare_opening(self, session_id: str, stage: Stage) -> None:
        """Authorize a stage opening before sending stream headers.

        Args:
            session_id (str): Owned session.
            stage (Stage): Stage the caller expects to open.
        """
        self.prepare_turn(session_id)
        self._require_openable(self.session.sessions.to_state(self.session.require_owned(session_id)), stage)

    async def stream_turn(
        self,
        session_id: str,
        content: str | None,
        answers: list[QuestionAnswer] | None = None,
        stage: Stage | None = None,
    ) -> AsyncGenerator[TurnEvent]:
        """Stream tentative provider deltas then committed state or terminal error.

        Args:
            session_id (str): Authorized session.
            content (str | None): User message, or None when the assistant opens the stage.
            answers (list[QuestionAnswer] | None): Options chosen for open questions.
            stage (Stage | None): Stage the request was made for: the one to open, or the one shown
                when the message was written. It must still be the current one.

        Yields:
            TurnEvent: Ordered typed event, exactly one terminal event.
        """
        current = Stage(self.session.require_owned(session_id).current_stage)
        turn_id = str(uuid4())
        yield TurnStarted(turn_id=turn_id, stage=current)
        yield AnalysisStatus()
        queue: asyncio.Queue[str] = asyncio.Queue()

        async def on_delta(delta: str) -> None:
            await queue.put(delta)

        task = asyncio.create_task(
            self._process_turn(
                session_id=session_id,
                content=content,
                modality=Modality.TEXT,
                on_delta=on_delta,
                answers=answers or [],
                turn_id=turn_id,
                stage=stage,
                may_open=True,
            ),
        )
        waiter: asyncio.Task[str] | None = None
        try:
            while not task.done() or not queue.empty():
                waiter = asyncio.create_task(queue.get())
                await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
                if waiter.done():
                    yield MessageDelta(delta=waiter.result())
                else:
                    waiter.cancel()
                    with suppress(asyncio.CancelledError):
                        await waiter
            committed = await task
            output = committed.output
            if committed.document is not None:
                yield DocumentUpdated(document=committed.document)
            # The stage read before the lock may have moved meanwhile: report the one processed.
            processed = output.processed_stage
            yield CoverageUpdated(stage=committed.stage)
            if output.current_stage != processed:
                yield StageChanged(from_stage=processed, to_stage=output.current_stage)
            if output.pending_review:
                yield ReviewRequired(review=output.pending_review)
            yield TurnCompleted(turn_id=turn_id, language=committed.language, output=output)
        except Exception as exc:
            self.session.db_session.rollback()
            yield _turn_error(exc, session_id, turn_id)
        finally:
            if waiter is not None and not waiter.done():
                waiter.cancel()
                with suppress(asyncio.CancelledError):
                    await waiter
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
