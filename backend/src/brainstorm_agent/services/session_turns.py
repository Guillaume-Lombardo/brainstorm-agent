"""Turn processing and streaming for a session."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable  # noqa: TC003
from contextlib import suppress
from typing import TYPE_CHECKING, Any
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
from brainstorm_agent.core.enums import (
    MessageRole,
    Modality,
    Stage,
)
from brainstorm_agent.core.facts import statement_key
from brainstorm_agent.core.language import (
    HUMAN_VALIDATION,
    LANGUAGE_MEMORY_MESSAGES,
    session_language,
)
from brainstorm_agent.core.models import (
    AssistantTurnOutput,
    BrainstormSessionState,
    ConversationTurn,
    PendingHumanReview,
    SectionComment,
    StageState,
    StoredDocument,
)
from brainstorm_agent.core.partial_coverage import PartialCoverage
from brainstorm_agent.exceptions import (
    ConflictError,
    LLMResponseError,
    LockAcquisitionError,
)
from brainstorm_agent.graph.builder import build_turn_graph
from brainstorm_agent.logging import get_logger
from brainstorm_agent.services.llm_client import OpenAICompatibleBrainstormLLM, build_llm
from brainstorm_agent.services.session_store import SessionStore
from brainstorm_agent.services.turn_input import TurnText, proposal_turn_input
from brainstorm_agent.settings.app import TURN_SAVE_SECONDS

if TYPE_CHECKING:
    from brainstorm_agent.core.answers import (
        QuestionAnswer,
    )
    from brainstorm_agent.core.enums import Language
    from brainstorm_agent.services.session_service import SessionService


def _held_comments(state: BrainstormSessionState) -> list[SectionComment]:
    """Give the section comments an analysed turn reads, and so consumes.

    A turn that only asks for help is not analysed: the comments wait for one that is. A comment on
    a later or a stale stage waits for that stage to hold again.

    Args:
        state (BrainstormSessionState): Session state.

    Returns:
        list[SectionComment]: Comments not consumed yet, on the current stage or an earlier one that
            still holds.
    """
    held = {state.current_stage.value, *state.earlier_stage_states(state.current_stage)}
    return [item for item in state.comments if not item.consumed and item.stage.value in held]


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


def _still_put_off(graph_output: dict[str, Any]) -> list[str]:
    """Give the conflicting statements still put off once the turn is applied.

    The extraction node runs on every turn and always tells them, also when it analysed nothing.

    Args:
        graph_output (dict[str, Any]): Completed graph state.

    Returns:
        list[str]: Statements put off that the stage still holds, as it holds them: a conflict
            put off under another wording (`statement_key`) stays put off.
    """
    put_off = {statement_key(item) for item in graph_output["deferred_contradictions"]}
    return [item for item in graph_output["analysis"]["contradictions"] if statement_key(item) in put_off]


class SessionTurns:
    """Process, persist and stream turns under the session lock."""

    def __init__(self, session: SessionService, *, owns_llm: bool) -> None:
        """Bind turn processing to the session and its provider.

        Args:
            session (SessionService): Session services and persistence.
            owns_llm (bool): Whether the provider client is managed by this service.
        """
        self.session = session
        self._owns_llm = owns_llm

    async def aprocess_user_message(  # noqa: PLR0913 - Keyword-only turn inputs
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
        return await self._process_turn(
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
        return await self._process_turn(
            session_id=session_id,
            content=None,
            modality=Modality.TEXT,
            on_delta=on_delta,
            answers=[],
            recorded=recorded,
            stage=stage,
        )

    @staticmethod
    def _require_turn_allowed(state: BrainstormSessionState, stage: Stage | None = None) -> None:
        """Refuse a turn on an archived session, while a review waits, or for another stage.

        Args:
            state (BrainstormSessionState): Session state.
            stage (Stage | None): Stage the turn was written for, when the client named it.

        Raises:
            pending_human_review_in_progress: A human validation decision is still pending.
            stage_changed: The session moved to another stage since the client showed it.
        """
        SessionStore.require_active(state)
        # A draft written for a stage the session left says so first: that is what the tab missed.
        if stage is not None and state.current_stage is not stage:
            message = "The session moved to another stage meanwhile. Read it again before sending."
            raise ConflictError.stage_changed(message)
        if state.pending_human_review is not None:
            raise ConflictError.pending_human_review_in_progress()

    @staticmethod
    def _require_openable(state: BrainstormSessionState, stage: Stage | None = None) -> None:
        """Allow an opening only on a started, untouched stage after the pitch.

        Args:
            state (BrainstormSessionState): Session state.
            stage (Stage | None): Stage the caller asked to open, if it named one.

        Raises:
            ConflictError: The session is archived, or the stage is the pitch or was already
                worked on.
            stage_changed: The stage asked for is no longer the current one.
        """
        SessionStore.require_active(state)
        if stage is not None and state.current_stage is not stage:
            message = "Only the current stage can be opened."
            raise ConflictError.stage_changed(message)
        if state.current_stage is Stage.STAGE_0_PITCH or state.current_stage.value in state.stage_states:
            message = "This stage cannot be opened: it already started."
            raise ConflictError(message)

    def _reopen_llm(self) -> None:
        """Rebuild the owned provider client after a previous turn closed it."""
        if (
            self._owns_llm
            and isinstance(self.session.llm, OpenAICompatibleBrainstormLLM)
            and self.session.llm.client.is_closed()
        ):
            self.session.llm = build_llm(
                settings=self.session.settings,
                prompt_loader=self.session.prompt_loader,
            )
            self.session.graph = build_turn_graph(llm=self.session.llm, renderer=self.session.renderer)

    def _turn_context(
        self,
        state: BrainstormSessionState,
        content: str | None,
        comments: list[SectionComment],
    ) -> str:
        """Join the turn input with the owner context the model must read.

        Args:
            state (BrainstormSessionState): Session state.
            content (str | None): User message, or None when the assistant opens the stage.
            comments (list[SectionComment]): Section comments not consumed yet.

        Returns:
            str: Model input for the turn.
        """
        context = self.session.prompt_loader.opening_prompt() if content is None else content
        if state.current_stage is Stage.STAGE_2_USER_STORY_MAPPING:
            context += (
                "\nOwner-selected benchmark candidates (not validated stories):\n"
                + self.session.research.benchmark_context(state.session_id)
            )
        if comments:
            context += "\n\nOwner section comments:\n" + "\n".join(
                f"[{item.stage.value}/{item.section}] {item.body}" for item in comments
            )
        return context

    def _require_turn_for(
        self,
        state: BrainstormSessionState,
        content: str | None,
        stage: Stage | None,
    ) -> None:
        """Refuse a turn the session no longer allows, under the session lock.

        Args:
            state (BrainstormSessionState): Session state read under the lock.
            content (str | None): User message, or None when the assistant opens the stage.
            stage (Stage | None): Stage the turn was asked for: the one to open, or the one shown
                when the message was written.

        """
        if content is None:
            self._require_turn_allowed(state)
            self._require_openable(state, stage)
        else:
            self._require_turn_allowed(state, stage)

    def _graph_input(
        self,
        state: BrainstormSessionState,
        turn: TurnText,
        *,
        may_open: bool,
    ) -> tuple[dict[str, Any], list[SectionComment]]:
        """Adapt incoming turn text and matched choices under the session lock.

        Args:
            state (BrainstormSessionState): Current session.
            turn (TurnText): Original text and matched choices at API ingress.
            may_open (bool): Whether the request may open an untouched stage.

        Returns:
            tuple[dict[str, Any], list[SectionComment]]: Graph input and the comments it reads.
        """
        stage = state.current_stage
        held_comments = _held_comments(state)
        proposal_input = proposal_turn_input(
            turn.typed,
            state.stage_states.get(stage.value),
            turn.answers,
            has_comments=bool(held_comments),
        )
        opens = turn.model_input is None or (
            may_open
            and stage is not Stage.STAGE_0_PITCH
            and stage.value not in state.stage_states
            and not turn.answers
            and proposal_input.get("quiet_text", False)
            and not held_comments
        )
        comments = [] if turn.asks_only_help else held_comments
        return {
            "session_id": state.session_id,
            "session_state": state.model_dump(mode="json"),
            "current_stage": stage.value,
            "user_message": self._turn_context(state, None if opens else turn.model_input, comments),
            "user_text": "" if opens else turn.shown,
            "typed_text": "" if opens else turn.typed,
            "comment_text": "\n".join(item.body for item in comments),
            **proposal_input,
            "opening": opens,
        }, comments

    async def _process_turn(  # noqa: PLR0913 - Keyword-only turn inputs
        self,
        *,
        session_id: str,
        content: str | None,
        modality: Modality,
        on_delta: Callable[[str], Awaitable[None]] | None,
        answers: list[QuestionAnswer],
        turn_id: str | None = None,
        recorded: list[str] | None = None,
        stage: Stage | None = None,
        may_open: bool = False,
    ) -> AssistantTurnOutput:
        """Run and persist one turn, from a user message or opening the stage.

        Args:
            session_id (str): Session identifier.
            content (str | None): User message, or None when the assistant opens the stage.
            modality (Modality): Input modality.
            on_delta (Callable[[str], Awaitable[None]] | None): Async reply delta consumer.
            answers (list[QuestionAnswer]): Options chosen for open questions.
            turn_id (str | None): Id the stored user message takes, as announced to the client.
            recorded (list[str] | None): Receives the id of the document version the turn writes.
            stage (Stage | None): Stage the turn was asked for, checked under the lock: the one to
                open, or the one shown when the message was written.
            may_open (bool): Whether a message that says nothing on a stage nobody worked on opens
                it, as the stage opening would.

        Returns:
            AssistantTurnOutput: Structured assistant response.

        """
        self.session.require_owned(session_id)
        with self.session.lock_manager.lock(session_id):
            record = self.session.require_owned(session_id)
            state = self.session.sessions.to_state(record)
            self._require_turn_for(state, content, stage)
            current_stage = state.current_stage
            turn = TurnText.read(state, content, answers)
            self._reopen_llm()
            graph_input, comments = self._graph_input(state, turn, may_open=may_open)
            graph_output = await self._invoke_graph({**graph_input, "on_delta": on_delta})
            output = AssistantTurnOutput.model_validate(graph_output["assistant_output"])
            previous = state.stage_states.get(output.processed_stage.value)
            # Help, or a turn that says nothing, analyses nothing on a stage already analysed.
            quiet = (turn.asks_only_help or bool(graph_output.get("said_nothing"))) and previous is not None
            processed_stage_state = StageState(
                # A stage left stale by a reopening stays stale.
                stale=quiet and previous is not None and previous.stale,
                stage=output.processed_stage,
                contradictions=graph_output["analysis"]["contradictions"],
                deferred_contradictions=_still_put_off(graph_output),
                partial_fields={
                    item["field"]: PartialCoverage.model_validate(
                        {key: value for key, value in item.items() if key != "field"},
                    )
                    for item in graph_output["analysis"]["partial_fields"]
                },
                coverage=output.coverage,
                readiness=output.readiness,
                clarifications=graph_output["analysis"]["clarifications"],
                summary=output.summary,
                assistant_message=output.assistant_message,
                extracted_fields=graph_output["analysis"]["extracted_fields"],
                facts=output.facts,
                assumptions=output.assumptions,
                decisions=output.decisions,
                uncertainties=output.uncertainties,
                open_questions=graph_output["analysis"]["open_questions"],
                question_help=graph_output.get("question_help", []),
                risks=output.risks,
                # Such a turn writes no document version (see below): the latest one stays stored.
                latest_markdown=previous.latest_markdown
                if quiet and previous is not None
                else output.step_markdown,
                stage_is_clear_enough=output.stage_clear_enough,
                transition_decision_reason=output.transition_decision_reason,
            )
            document = (
                self._turn_document(
                    output,
                    processed_stage_state,
                    session_language(turn.typed, state.transcript),
                    quiet=quiet,
                )
                if quiet or not turn.asks_only_help
                else None
            )
            state.stage_states[output.processed_stage.value] = processed_stage_state
            if (
                self.session.settings.require_human_validation_for_transitions
                and output.stage_clear_enough
                and output.next_stage is not None
            ):
                pending_review = PendingHumanReview(
                    from_stage=output.processed_stage,
                    to_stage=output.next_stage,
                    summary=output.summary,
                    transition_decision_reason=output.transition_decision_reason,
                )
                state.pending_human_review = pending_review
                state.current_stage = output.processed_stage
                output.current_stage = output.processed_stage
                output.requires_human_review = True
                output.pending_review = pending_review
                notice = HUMAN_VALIDATION[session_language(turn.typed, state.transcript)]
                output.assistant_message = f"{output.assistant_message.rstrip()}\n\n{notice}"
            else:
                state.current_stage = output.current_stage
                output.pending_review = None
            for comment in comments:
                comment.consumed = True
            if content is not None:
                state.transcript.append({
                    "role": "user",
                    "content": turn.shown,
                    "typed": turn.typed,
                    "stage": current_stage.value,
                })
                self.session.messages.add(
                    ConversationTurn(
                        id=turn_id or str(uuid4()),
                        session_id=session_id,
                        role=MessageRole.USER,
                        content=turn.shown,
                        modality=modality,
                        stage=current_stage,
                    ),
                )
            state.transcript.append({
                "role": "assistant",
                "content": output.assistant_message,
                "stage": output.processed_stage.value,
            })
            # Language detection looks further back than the model context, which is cut on use.
            state.transcript = state.transcript[
                -max(self.session.settings.llm_context_turns, LANGUAGE_MEMORY_MESSAGES) :
            ]
            assistant_id = str(uuid4())
            state.turn_usage[assistant_id] = {
                "prompt_tokens": output.prompt_tokens,
                "completion_tokens": output.completion_tokens,
            }
            self.session.sessions.save_state(session_id, state)
            self.session.messages.add(
                ConversationTurn(
                    session_id=session_id,
                    id=assistant_id,
                    role=MessageRole.ASSISTANT,
                    content=output.assistant_message,
                    modality=Modality.TEXT,
                    stage=output.processed_stage,
                ),
            )
            self.session.open_questions.sync_stage_questions(
                session_id=session_id,
                stage=output.processed_stage,
                questions=processed_stage_state.open_questions,
            )
            # A turn that only asks for help, or says nothing, changes nothing the document or the
            # gate records: the help lives in the questions, so neither a document version nor a
            # decision is written.
            if document is not None:
                self._record_turn(document, output, graph_output, recorded)
            self.session.db_session.commit()
            return output

    def _turn_document(
        self,
        output: AssistantTurnOutput,
        state: StageState,
        language: Language,
        *,
        quiet: bool,
    ) -> StoredDocument | None:
        """Capture a new version, or show the existing document on a quiet turn.

        Args:
            output (AssistantTurnOutput): Turn output, updated with the document and decisions.
            state (StageState): Stage being written.
            language (Language): Session language.
            quiet (bool): Whether the turn keeps the previous document.

        Returns:
            StoredDocument | None: New document when the turn writes one.
        """
        if quiet:
            saved = self.session.documents.get_latest_for_stage(output.session_id, output.processed_stage)
            output.step_markdown = (
                self.session.renderer.present(saved, language).markdown if saved else state.latest_markdown
            )
            return None
        benchmark = self.session.research.reconcile_framing(output.session_id, state, language)
        document = self.session.renderer.new_version(output.session_id, state, benchmark)
        if benchmark is not None:
            document = self.session.renderer.present(document, language)
            state.latest_markdown = output.step_markdown = document.markdown
            output.decisions = state.decisions
        return document

    def _record_turn(
        self,
        document: StoredDocument,
        output: AssistantTurnOutput,
        graph_output: dict[str, Any],
        recorded: list[str] | None,
    ) -> None:
        """Write the document version and the transition decision of an analysed turn.

        Args:
            document (StoredDocument): Version captured from the turn.
            output (AssistantTurnOutput): Turn output.
            graph_output (dict[str, Any]): Completed graph state.
            recorded (list[str] | None): Receives the id of the document version written.
        """
        stored = self.session.documents.create_version(document)
        self.session.transitions.add(
            session_id=document.session_id,
            from_stage=output.processed_stage,
            to_stage=output.next_stage,
            validation=graph_output["validation"],
        )
        if recorded is not None:
            recorded.append(stored.id)

    async def _invoke_graph(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Run the async graph and close owned transports in the same event loop.

        Args:
            payload (dict[str, Any]): Initial graph state.

        Returns:
            dict[str, Any]: Completed graph state.
        """
        try:
            # The session lock outlives every model call; this leaves the turn time to be saved.
            async with asyncio.timeout(self.session.settings.redis_lock_timeout_seconds - TURN_SAVE_SECONDS):
                return await self.session.graph.ainvoke(payload)
        finally:
            if self._owns_llm and isinstance(self.session.llm, OpenAICompatibleBrainstormLLM):
                await self.session.llm.client.close()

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
        current = self.session.get_session(session_id).current_stage
        turn_id = str(uuid4())
        yield TurnStarted(turn_id=turn_id, stage=current)
        yield AnalysisStatus()
        # Only the version this turn wrote is announced: none for a turn that only asks for help,
        # never one another request wrote meanwhile.
        recorded: list[str] = []
        queue: asyncio.Queue[str] = asyncio.Queue()

        async def on_delta(delta: str) -> None:
            await queue.put(delta)

        task = asyncio.create_task(
            self.aopen_stage(session_id=session_id, on_delta=on_delta, recorded=recorded, stage=stage)
            if content is None
            else self.aprocess_user_message(
                session_id=session_id,
                content=content,
                on_delta=on_delta,
                answers=answers,
                turn_id=turn_id,
                recorded=recorded,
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
            output = await task
            document = next(
                (item for item in self.session.list_documents(session_id) if item.id in recorded),
                None,
            )
            overview = self.session.get_session(session_id)
            if document is not None:
                yield DocumentUpdated(document=document)
            # The stage read before the lock may have moved meanwhile: report the one processed.
            processed = output.processed_stage
            yield CoverageUpdated(stage=overview.stage_states[processed.value])
            if output.current_stage != processed:
                yield StageChanged(from_stage=processed, to_stage=output.current_stage)
            if output.pending_review:
                yield ReviewRequired(review=output.pending_review)
            yield TurnCompleted(turn_id=turn_id, output=output)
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
