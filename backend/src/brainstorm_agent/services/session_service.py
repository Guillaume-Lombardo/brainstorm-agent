"""Application service for session lifecycle and conversation turns."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import AsyncGenerator, Awaitable, Callable  # noqa: TC003
from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from pydantic import ValidationError

from brainstorm_agent.async_runner import run_async
from brainstorm_agent.core.answers import (
    ChosenAnswer,
    QuestionAnswer,
    answers_context,
    answers_text,
    apply_help,
    asks_only_help,
    match_answers,
)
from brainstorm_agent.core.application import (
    TURN_LOCKED_MESSAGE,
    AnalysisStatus,
    CommentInput,
    CoverageUpdated,
    DocumentUpdated,
    MessageDelta,
    ReviewAction,
    ReviewInput,
    ReviewRequired,
    SessionPage,
    SessionPatch,
    StageChanged,
    StagePatch,
    TurnCompleted,
    TurnError,
    TurnEvent,
    TurnStarted,
)
from brainstorm_agent.core.enums import (
    HumanReviewDecision,
    Language,
    MessageRole,
    Modality,
    OpenQuestionStatus,
    Stage,
)
from brainstorm_agent.core.language import (
    HUMAN_VALIDATION,
    LANGUAGE_MEMORY_MESSAGES,
    WELCOME,
    session_language,
)
from brainstorm_agent.core.models import (
    AssistantAnalysis,
    AssistantTurnOutput,
    BrainstormSessionState,
    ConversationTurn,
    FactItem,
    HumanReviewRecord,
    OpenQuestionItem,
    PendingHumanReview,
    SectionComment,
    SessionOverview,
    StageState,
    StageValidationResult,
    StepDocument,
)
from brainstorm_agent.core.stage_contracts import STAGE_MODELS
from brainstorm_agent.exceptions import (
    ConflictError,
    LLMResponseError,
    LockAcquisitionError,
    NotFoundError,
)
from brainstorm_agent.graph.builder import build_turn_graph
from brainstorm_agent.graph.nodes import (
    apply_stage_rules,
    changed_fields,
    current_facts,
    distinct_facts,
    retouched_fields,
    statement_key,
    without_outdated,
)
from brainstorm_agent.logging import get_logger
from brainstorm_agent.persistence.models import BOOTSTRAP_USER_ID, SessionRecord
from brainstorm_agent.persistence.repositories import (
    DocumentRepository,
    HumanReviewRepository,
    MessageRepository,
    OpenQuestionRepository,
    SessionRepository,
    TransitionRepository,
)
from brainstorm_agent.services.export_service import ExportService
from brainstorm_agent.services.llm_client import BrainstormLLM, OpenAICompatibleBrainstormLLM, build_llm
from brainstorm_agent.services.locks import NoopSessionLockManager, SessionLockManager
from brainstorm_agent.services.markdown import MarkdownRenderer
from brainstorm_agent.services.prompt_loader import PromptLoader
from brainstorm_agent.services.research_service import ResearchService
from brainstorm_agent.services.users import UserService
from brainstorm_agent.settings.app import TURN_SAVE_SECONDS

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.orm import Session

    from brainstorm_agent.settings import Settings


@dataclass(frozen=True)
class TurnText:
    """What a turn shows in the conversation and what the model reads."""

    answers: list[ChosenAnswer]
    # What the user typed.
    typed: str
    # The typed text, then one line per chosen option.
    shown: str
    # The typed text and each chosen answer with its question; None when the assistant opens.
    model_input: str | None

    @classmethod
    def read(
        cls,
        state: BrainstormSessionState,
        content: str | None,
        answers: list[QuestionAnswer],
    ) -> TurnText:
        """Match the chosen options with the open questions of the current stage.

        Args:
            state (BrainstormSessionState): Session state.
            content (str | None): Typed text, or None when the assistant opens the stage.
            answers (list[QuestionAnswer]): Options chosen for open questions.

        Returns:
            TurnText: Texts of the turn.

        Raises:
            ConflictError: The turn only answers questions that are no longer open.
        """
        stage_state = state.stage_states.get(state.current_stage.value)
        chosen = match_answers(
            answers,
            stage_state.open_questions if stage_state else [],
            stage_state.question_help if stage_state else [],
            state.current_stage,
        )
        typed = (content or "").strip()
        # Fields several open questions ask about: a help line names its question by its wording.
        fields = Counter(
            item.field
            for item in (stage_state.open_questions if stage_state else [])
            if item.field and item.status is not OpenQuestionStatus.RESOLVED
        )
        shared = {field for field, count in fields.items() if count > 1}
        shown = "\n\n".join(part for part in (typed, answers_text(chosen, shared)) if part)
        if answers and not shown:
            message = "These questions are no longer open. Read the latest questions before answering."
            raise ConflictError(message)
        model_input = (
            None
            if content is None
            else "\n\n".join(part for part in (typed, answers_context(chosen)) if part)
        )
        return cls(answers=chosen, typed=typed, shown=shown, model_input=model_input)

    @property
    def asks_only_help(self) -> bool:
        """Whether the user typed nothing and only asked for help on questions.

        Returns:
            bool: True when the turn has nothing for the model to analyse.
        """
        return asks_only_help(self.typed, self.answers)


# Attempts to read a session state and its document versions with no write in between.
SNAPSHOT_READS = 3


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
        return TurnError(code="conflict", message=str(exc))
    return TurnError()


class SessionService:  # noqa: PLR0904 - Shared owner authorization boundary
    """Orchestrate session creation and message processing."""

    @staticmethod
    def _default_prompt_loader(settings: Settings) -> PromptLoader:
        """Build the default prompt loader from settings.

        Args:
            settings: Application settings.

        Returns:
            PromptLoader: Prompt loader configured for packaged resources.
        """
        return PromptLoader.from_settings(settings)

    def __init__(  # noqa: PLR0913 - Explicit application dependencies
        self,
        *,
        db_session: Session,
        settings: Settings,
        owner_id: str | None = None,
        llm: BrainstormLLM | None = None,
        prompt_loader: PromptLoader | None = None,
        lock_manager: SessionLockManager | None = None,
    ) -> None:
        """Initialize the session service.

        Args:
            db_session: Database session.
            settings: Application settings.
            owner_id: Authenticated owner; required when authentication is enabled.
            llm: Optional structured LLM adapter override.
            prompt_loader: Optional prompt loader override.
            lock_manager: Optional session lock manager override.

        Raises:
            ValueError: Authentication is enabled but no owner was supplied.
        """
        self.db_session = db_session
        self.settings = settings
        if owner_id is None and settings.enable_auth:
            message = "An authenticated owner is required."
            raise ValueError(message)
        self.owner_id = owner_id or BOOTSTRAP_USER_ID
        if not settings.enable_auth and owner_id is None:
            UserService(db_session).ensure_bootstrap()
        self.prompt_loader = prompt_loader or self._default_prompt_loader(settings)
        self._owns_llm = llm is None
        self.llm = llm or build_llm(settings=settings, prompt_loader=self.prompt_loader)
        self.renderer = MarkdownRenderer(self.prompt_loader)
        self.lock_manager = lock_manager or NoopSessionLockManager()
        self.sessions = SessionRepository(db_session)
        self.messages = MessageRepository(db_session)
        self.documents = DocumentRepository(db_session)
        self.transitions = TransitionRepository(db_session)
        self.open_questions = OpenQuestionRepository(db_session)
        self.human_reviews = HumanReviewRepository(db_session)
        self.research = ResearchService(self)
        self.exports = ExportService(self)
        self.graph = build_turn_graph(llm=self.llm, renderer=self.renderer)

    def require_owned(self, session_id: str) -> SessionRecord:
        """Require an active owner and hide sessions belonging to other users.

        Args:
            session_id (str): Requested session identifier.

        Returns:
            SessionRecord: Authorized row.

        Raises:
            missing_session: The session is missing, deleted, or inaccessible to the owner.
        """
        record = self.sessions.get(session_id)
        user = UserService(self.db_session).get_active(self.owner_id)
        if (
            record is None
            or record.owner_id != self.owner_id
            or user is None
            or self.sessions.to_state(record).deleted
        ):
            raise NotFoundError.missing_session(session_id)
        return record

    def create_session(
        self,
        title: str = "Untitled session",
        language: Language = Language.EN,
    ) -> SessionOverview:
        """Create a new brainstorming session.

        Args:
            title (str): Initial session title.
            language (Language): Interface language of the welcome message.

        Returns:
            SessionOverview: Created session overview.

        Raises:
            ValueError: The owner is missing or inactive.
        """
        if UserService(self.db_session).get_active(self.owner_id) is None:
            message = "An active owner is required."
            raise ValueError(message)
        session_id = str(uuid4())
        # Kept in the transcript so a first message in no clear language follows the interface.
        state = BrainstormSessionState(
            session_id=session_id,
            title=title,
            transcript=[
                {"role": "assistant", "content": WELCOME[language], "stage": Stage.STAGE_0_PITCH.value},
            ],
        )
        self.sessions.create(state, owner_id=self.owner_id)
        welcome_turn = ConversationTurn(
            session_id=session_id,
            role=MessageRole.ASSISTANT,
            content=WELCOME[language],
            modality=Modality.TEXT,
            stage=Stage.STAGE_0_PITCH,
        )
        self.messages.add(welcome_turn)
        self.db_session.commit()
        record = self.require_owned(session_id)
        return self.sessions.overview(record, self.sessions.to_state(record), [])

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
    ) -> AssistantTurnOutput:
        """Process one user message through the orchestration graph.

        Args:
            session_id: Session identifier.
            content: User message content.
            modality: Input modality.
            on_delta: Optional async reply delta consumer.
            answers (list[QuestionAnswer] | None): Options chosen for open questions.
            turn_id (str | None): Id the stored user message takes, as announced to the client.
            recorded (list[str] | None): Receives the id of the document version the turn
                writes, if it writes one.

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
            stage (Stage | None): Stage the caller asked to open; it must still be the current one.

        Returns:
            AssistantTurnOutput: Prepared proposals and first questions; never a transition.
        """
        return await self._process_turn(
            session_id=session_id,
            content=None,
            modality=Modality.TEXT,
            on_delta=on_delta,
            answers=[],
            recorded=recorded,
            opening=stage,
        )

    @staticmethod
    def _require_active(state: BrainstormSessionState) -> None:
        """Refuse any change to an archived session: it is read-only until unarchived.

        Args:
            state (BrainstormSessionState): Session state.

        Raises:
            archived_session: The session is archived.
        """
        if state.archived:
            raise ConflictError.archived_session()

    @staticmethod
    def _require_turn_allowed(state: BrainstormSessionState) -> None:
        """Refuse a turn on an archived session or while a review waits for the owner.

        Args:
            state (BrainstormSessionState): Session state.

        Raises:
            pending_human_review_in_progress: A human validation decision is still pending.
        """
        SessionService._require_active(state)
        if state.pending_human_review is not None:
            raise ConflictError.pending_human_review_in_progress()

    @staticmethod
    def _require_openable(state: BrainstormSessionState, stage: Stage | None = None) -> None:
        """Allow an opening only on a started, untouched stage after the pitch.

        Args:
            state (BrainstormSessionState): Session state.
            stage (Stage | None): Stage the caller asked to open, if it named one.

        Raises:
            ConflictError: The session is archived, the stage asked for is no longer the current
                one, or the stage is the pitch or was already worked on.
        """
        SessionService._require_active(state)
        if stage is not None and state.current_stage is not stage:
            message = "Only the current stage can be opened."
            raise ConflictError(message)
        if state.current_stage is Stage.STAGE_0_PITCH or state.current_stage.value in state.stage_states:
            message = "This stage cannot be opened: it already started."
            raise ConflictError(message)

    def _reopen_llm(self) -> None:
        """Rebuild the owned provider client after a previous turn closed it."""
        if (
            self._owns_llm
            and isinstance(self.llm, OpenAICompatibleBrainstormLLM)
            and self.llm.client.is_closed()
        ):
            self.llm = build_llm(settings=self.settings, prompt_loader=self.prompt_loader)
            self.graph = build_turn_graph(llm=self.llm, renderer=self.renderer)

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
        context = self.prompt_loader.opening_prompt() if content is None else content
        if state.current_stage is Stage.STAGE_2_USER_STORY_MAPPING:
            context += (
                "\nOwner-selected benchmark candidates (not validated stories):\n"
                + self.research.benchmark_context(state.session_id)
            )
        if comments:
            context += "\n\nOwner section comments:\n" + "\n".join(
                f"[{item.stage.value}/{item.section}] {item.body}" for item in comments
            )
        return context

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
        opening: Stage | None = None,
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
            opening (Stage | None): Stage an opening was asked for, checked under the lock.

        Returns:
            AssistantTurnOutput: Structured assistant response.

        """
        self.require_owned(session_id)
        with self.lock_manager.lock(session_id):
            record = self.require_owned(session_id)
            state = self.sessions.to_state(record)
            self._require_turn_allowed(state)
            if content is None:
                self._require_openable(state, opening)
            current_stage = state.current_stage
            turn = TurnText.read(state, content, answers)
            self._reopen_llm()
            comments = [] if turn.asks_only_help else _held_comments(state)
            graph_output = await self._invoke_graph(
                {
                    "session_id": session_id,
                    "session_state": state.model_dump(mode="json"),
                    "current_stage": current_stage.value,
                    "user_message": self._turn_context(state, turn.model_input, comments),
                    "user_text": turn.shown,
                    "typed_text": turn.typed,
                    "answers": [item.model_dump(mode="json") for item in turn.answers],
                    "opening": content is None,
                    "on_delta": on_delta,
                },
            )
            output = AssistantTurnOutput.model_validate(graph_output["assistant_output"])
            previous = state.stage_states.get(output.processed_stage.value)
            processed_stage_state = StageState(
                # Help analyses nothing: a stage left stale by a reopening stays stale.
                stale=turn.asks_only_help and previous is not None and previous.stale,
                stage=output.processed_stage,
                contradictions=graph_output["analysis"]["contradictions"],
                partial_fields={
                    item["field"]: item["reason"] for item in graph_output["analysis"]["partial_fields"]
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
                # Help writes no document version (see below): the latest one stays the stored one.
                latest_markdown=previous.latest_markdown
                if turn.asks_only_help and previous is not None
                else output.step_markdown,
                stage_is_clear_enough=output.stage_clear_enough,
                transition_decision_reason=output.transition_decision_reason,
            )
            if turn.asks_only_help and previous is not None:
                # The reply shows the stored document: help gives it no new content.
                output.step_markdown = previous.latest_markdown
            elif output.processed_stage is Stage.STAGE_1_PROBLEM_FRAMING:
                self.research.render_benchmark_stage(
                    processed_stage_state,
                    self.research.list_benchmarks(session_id),
                    session_language(turn.typed, state.transcript),
                )
                output.decisions, output.step_markdown = (
                    processed_stage_state.decisions,
                    processed_stage_state.latest_markdown,
                )
            state.stage_states[output.processed_stage.value] = processed_stage_state
            proposed_next_stage = output.next_stage
            if (
                self.settings.require_human_validation_for_transitions
                and output.stage_clear_enough
                and proposed_next_stage is not None
            ):
                pending_review = PendingHumanReview(
                    from_stage=output.processed_stage,
                    to_stage=proposed_next_stage,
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
                self.messages.add(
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
                -max(self.settings.llm_context_turns, LANGUAGE_MEMORY_MESSAGES) :
            ]
            assistant_id = str(uuid4())
            state.turn_usage[assistant_id] = {
                "prompt_tokens": output.prompt_tokens,
                "completion_tokens": output.completion_tokens,
            }
            self.sessions.save_state(session_id, state)
            self.messages.add(
                ConversationTurn(
                    session_id=session_id,
                    id=assistant_id,
                    role=MessageRole.ASSISTANT,
                    content=output.assistant_message,
                    modality=Modality.TEXT,
                    stage=output.processed_stage,
                ),
            )
            self.open_questions.sync_stage_questions(
                session_id=session_id,
                stage=output.processed_stage,
                questions=processed_stage_state.open_questions,
            )
            # A turn that only asks for help changes nothing the document or the gate records: the
            # help lives in the questions, so neither a document version nor a decision is written.
            if not turn.asks_only_help:
                self._record_turn(session_id, output, graph_output, recorded)
            self.db_session.commit()
            return output

    def _record_turn(
        self,
        session_id: str,
        output: AssistantTurnOutput,
        graph_output: dict[str, Any],
        recorded: list[str] | None,
    ) -> None:
        """Write the document version and the transition decision of an analysed turn.

        Args:
            session_id (str): Session the turn belongs to.
            output (AssistantTurnOutput): Turn output.
            graph_output (dict[str, Any]): Completed graph state.
            recorded (list[str] | None): Receives the id of the document version written.
        """
        version = (
            len([
                item for item in self.documents.list_all(session_id) if item.stage is output.processed_stage
            ])
            + 1
        )
        document = self.documents.create_version(
            StepDocument(
                session_id=session_id,
                stage=output.processed_stage,
                version=version,
                markdown=output.step_markdown,
                summary=output.summary,
                facts=output.facts,
                assumptions=output.assumptions,
                decisions=output.decisions,
                uncertainties=output.uncertainties,
                open_questions=graph_output["analysis"]["open_questions"],
                risks=output.risks,
            ),
        )
        self.transitions.add(
            session_id=session_id,
            from_stage=output.processed_stage,
            to_stage=output.next_stage,
            validation=graph_output["validation"],
        )
        if recorded is not None:
            recorded.append(document.id)

    async def _invoke_graph(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Run the async graph and close owned transports in the same event loop.

        Args:
            payload (dict[str, Any]): Initial graph state.

        Returns:
            dict[str, Any]: Completed graph state.
        """
        try:
            # The session lock outlives every model call; this leaves the turn time to be saved.
            async with asyncio.timeout(self.settings.redis_lock_timeout_seconds - TURN_SAVE_SECONDS):
                return await self.graph.ainvoke(payload)
        finally:
            if self._owns_llm and isinstance(self.llm, OpenAICompatibleBrainstormLLM):
                await self.llm.client.close()

    def process_user_message(
        self,
        *,
        session_id: str,
        content: str,
        modality: Modality = Modality.TEXT,
        answers: list[QuestionAnswer] | None = None,
    ) -> AssistantTurnOutput:
        """Process a turn for synchronous API callers.

        Args:
            session_id (str): Session id.
            content (str): User input.
            modality (Modality): Input modality.
            answers (list[QuestionAnswer] | None): Options chosen for open questions.

        Returns:
            AssistantTurnOutput: Committed assistant response.
        """
        return run_async(
            self.aprocess_user_message(
                session_id=session_id,
                content=content,
                modality=modality,
                answers=answers,
            ),
        )

    def get_session(self, session_id: str) -> SessionOverview:
        """Return the current session overview.

        Args:
            session_id: Session identifier.

        Returns:
            SessionOverview: Current session overview.

        """
        record = self.require_owned(session_id)
        for _ in range(SNAPSHOT_READS):
            read_at = record.updated_at
            state = self.sessions.to_state(record)
            questions = self.open_questions.list_open(session_id)
            versions = self.documents.latest_versions(session_id)
            # Every write of a document saves the session row in the same commit: an unchanged
            # row means the versions read belong to the state read, not to a later one.
            self.db_session.refresh(record)
            if record.updated_at == read_at:
                break
        else:
            # Still written to: versions read after the state can only be newer, which a review
            # decision then refuses instead of approving a version nobody read.
            state = self.sessions.to_state(record)
            questions = self.open_questions.list_open(session_id)
            versions = self.documents.latest_versions(session_id)
        overview = self._overview_with_question_metadata(record, state, questions)
        overview.document_versions = versions
        return overview

    def _overview_with_question_metadata(
        self,
        record: SessionRecord,
        state: BrainstormSessionState,
        open_questions: list[OpenQuestionItem],
    ) -> SessionOverview:
        """Build an overview with the state metadata for each persisted open question.

        Args:
            record (SessionRecord): Session row.
            state (BrainstormSessionState): Parsed state of that row.
            open_questions (list[OpenQuestionItem]): Currently open question rows as domain items.

        Returns:
            SessionOverview: Session snapshot with ordered, enriched open questions.
        """
        metadata = {
            question.id: question
            for stage_state in state.stage_states.values()
            for question in stage_state.open_questions
        }
        questions = [metadata.get(question.id, question) for question in open_questions]
        return self.sessions.overview(record, state, questions)

    def list_messages(self, session_id: str) -> list[ConversationTurn]:
        """Return ordered message history for a session.

        Args:
            session_id: Session identifier.

        Returns:
            list[ConversationTurn]: Session message history.
        """
        usage = self.sessions.to_state(self.require_owned(session_id)).turn_usage
        turns = self.messages.list_for_session(session_id)
        for turn in turns:
            counts = usage.get(turn.id, {})
            turn.prompt_tokens = counts.get("prompt_tokens", 0)
            turn.completion_tokens = counts.get("completion_tokens", 0)
        return turns

    def get_current_document(self, session_id: str) -> StepDocument:
        """Return the latest current document for a session.

        Args:
            session_id: Session identifier.

        Returns:
            StepDocument: Latest current document.

        Raises:
            missing_document: If no document exists yet.
        """
        state = self.sessions.to_state(self.require_owned(session_id))
        document = self.documents.get_current(
            session_id,
            excluded_stages=[item.stage for item in state.stage_states.values() if item.stale],
        )
        if document is None:
            raise NotFoundError.missing_document(session_id)
        return document

    def list_documents(self, session_id: str) -> list[StepDocument]:
        """Return all documents for a session.

        Args:
            session_id: Session identifier.

        Returns:
            list[StepDocument]: Versioned documents.
        """
        self.require_owned(session_id)
        return self.documents.list_all(session_id)

    def review_pending_transition(  # noqa: PLR0913 - Legacy and application review routes share it
        self,
        *,
        session_id: str,
        approved: bool,
        note: str | None = None,
        expected_stage: Stage | None = None,
        request_changes: bool = False,
        expected_requested_at: datetime | None = None,
    ) -> SessionOverview:
        """Approve or reject the pending human-reviewed transition.

        Args:
            session_id: Session identifier.
            approved: Whether to approve the pending transition.
            note: Optional reviewer note.
            expected_stage: Stage expected by the application caller.
            request_changes: Record an explicit request for changes.
            expected_requested_at: `requested_at` of the review the caller showed.

        Returns:
            SessionOverview: Updated session overview.

        Raises:
            no_pending_human_review: If the session has no pending human review.
            ConflictError: The session is archived or the review no longer matches.
        """
        self.require_owned(session_id)
        with self.lock_manager.lock(session_id):
            record = self.require_owned(session_id)
            state = self.sessions.to_state(record)
            self._require_active(state)
            pending = state.pending_human_review
            if pending is None:
                raise ConflictError.no_pending_human_review()
            if expected_stage is not None and pending.from_stage != expected_stage:
                message = "Review does not match the pending stage."
                raise ConflictError(message)
            if expected_requested_at is not None and pending.requested_at != expected_requested_at:
                # An edit or a turn replaced the review: deciding now would validate unread content.
                message = "The stage changed since this review was shown. Read it again before deciding."
                raise ConflictError(message)
            if note:
                state.comments.append(SectionComment(stage=pending.from_stage, section="Review", body=note))
            review = HumanReviewRecord(
                session_id=session_id,
                from_stage=pending.from_stage,
                proposed_next_stage=pending.to_stage,
                decision=(
                    HumanReviewDecision.APPROVED
                    if approved
                    else HumanReviewDecision.REQUEST_CHANGES
                    if request_changes
                    else HumanReviewDecision.REJECTED
                ),
                note=note,
            )
            self.human_reviews.add(review)
            if approved and pending.to_stage is not None:
                state.current_stage = pending.to_stage
            state.pending_human_review = None
            self.sessions.save_state(session_id, state)
            self.db_session.commit()
        return self.get_session(session_id)

    def list_human_reviews(self, session_id: str) -> list[HumanReviewRecord]:
        """Return all human review decisions for a session.

        Args:
            session_id: Session identifier.

        Returns:
            list[HumanReviewRecord]: Ordered review decisions.
        """
        self.require_owned(session_id)
        return self.human_reviews.list_for_session(session_id)

    def list_sessions(self, *, offset: int, limit: int, include_archived: bool) -> SessionPage:
        """List live sessions for the active owner.

        Args:
            offset (int): Number of records to skip.
            limit (int): Page size.
            include_archived (bool): Include archived sessions.

        Returns:
            SessionPage: Owner-scoped page and total.
        """
        if UserService(self.db_session).get_active(self.owner_id) is None:
            return SessionPage(items=[], total=0, offset=offset, limit=limit)

        page = []
        total = 0
        for record in self.sessions.list_for_owner(self.owner_id):
            state = self.sessions.to_state(record)
            if state.deleted or (state.archived and not include_archived):
                continue
            if offset <= total < offset + limit:
                page.append((record, state))
            total += 1

        questions = self.open_questions.list_open_for_sessions([record.id for record, _ in page])
        return SessionPage(
            items=[
                self._overview_with_question_metadata(record, state, questions.get(record.id, []))
                for record, state in page
            ],
            total=total,
            offset=offset,
            limit=limit,
        )

    def update_session(
        self,
        session_id: str,
        patch: SessionPatch,
        *,
        delete: bool = False,
    ) -> SessionOverview:
        """Update metadata or soft-delete an owned session.

        Args:
            session_id (str): Session id.
            patch (SessionPatch): Metadata changes.
            delete (bool): Hide session from every access path.

        Returns:
            SessionOverview: Committed metadata.

        Raises:
            archived_session: Renaming a session that stays archived.
        """
        self.require_owned(session_id)
        with self.lock_manager.lock(session_id):
            record = self.require_owned(session_id)
            state = self.sessions.to_state(record)
            changes = {
                key: value
                for key, value in patch.model_dump(exclude_none=True).items()
                if getattr(state, key) != value
            }
            if not delete and not changes:
                # Nothing to change, such as archiving an archived session: keep its date.
                return self.get_session(session_id)
            if not delete and state.archived and "title" in changes and patch.archived is not False:
                raise ConflictError.archived_session()
            for key, value in patch.model_dump(exclude_none=True).items():
                setattr(state, key, value)
            state.deleted = delete
            self.sessions.save_state(session_id, state)
            self.db_session.commit()
            if delete:
                return self.sessions.overview(record, self.sessions.to_state(record), [])
            return self.get_session(session_id)

    def reopen_stage(self, session_id: str, stage: Stage) -> SessionOverview:
        """Reopen an earlier visited stage and invalidate all downstream state.

        Args:
            session_id (str): Owned session.
            stage (Stage): Previously visited stage.

        Returns:
            SessionOverview: Reopened state.

        Raises:
            ConflictError: The session is archived or the target is not an earlier visited stage.
        """
        self.require_owned(session_id)
        with self.lock_manager.lock(session_id):
            record = self.require_owned(session_id)
            state = self.sessions.to_state(record)
            self._require_active(state)
            ordered = Stage.ordered()
            if stage.value not in state.stage_states or ordered.index(stage) >= ordered.index(
                state.current_stage,
            ):
                message = "Only an earlier visited stage can be reopened."
                raise ConflictError(message)
            state.invalidate_after(stage)
            state.current_stage = stage
            state.pending_human_review = None
            state.stage_states[stage.value].stage_is_clear_enough = False
            self.sessions.save_state(session_id, state)
            self.db_session.commit()
            return self.get_session(session_id)

    @staticmethod
    def _check_sent_facts(current: StageState, patch: StagePatch) -> None:
        """Check the facts an edit sends, before the state reads them.

        A fact naming a field the stage does not have is refused. A fact sent back by id and text,
        its field left out, gets the field it was stored with.

        Args:
            current (StageState): Stage before the edit.
            patch (StagePatch): The edit, its facts updated in place.

        Raises:
            ConflictError: A fact sent names a field the stage does not have.
        """
        names = STAGE_MODELS[current.stage].model_fields
        stored = {(item.id, statement_key(item.statement)): item.field for item in current.facts}
        for item in patch.items.get("facts", []):
            if not isinstance(item, dict):
                continue
            if "field" not in item:
                fact_id, statement = item.get("id"), item.get("statement")
                if isinstance(fact_id, str) and isinstance(statement, str):
                    key = (fact_id, statement_key(statement))
                    if key in stored:
                        item["field"] = stored[key]
                continue
            field = item["field"]
            if field is not None and (not isinstance(field, str) or field not in names):
                message = "A fact names a field the stage does not have."
                raise ConflictError(message)

    @staticmethod
    def _edited_facts(before: StageState, after: StageState, *, sent: bool) -> list[FactItem]:
        """Keep the facts that still state the current value of their field after an edit.

        A fact on a field the edit changes goes, even when the client sends the facts back as it
        read them. Fields change as for a turn (`changed_fields`): adding an item to a collection
        merged by id keeps the facts on the others.

        Args:
            before (StageState): Stage before the edit.
            after (StageState): Validated stage after the edit.
            sent (bool): Whether the edit replaces the facts.

        Returns:
            list[FactItem]: Facts to store.
        """
        names = type(before.extracted_fields).model_fields
        changed = changed_fields(before.extracted_fields, after.extracted_fields)
        if not sent:
            return current_facts(before.facts, names, changed)
        retouched = retouched_fields(before.extracted_fields, after.extracted_fields)
        return distinct_facts(without_outdated(after.facts, before.facts, names, changed, retouched))

    def edit_stage(self, session_id: str, stage: Stage, patch: StagePatch) -> SessionOverview:
        """Edit current stage fields/items and regenerate a validated document.

        Args:
            session_id (str): Owned session.
            stage (Stage): Active stage; reopen earlier stages first.
            patch (StagePatch): Supplied field values and replacement collections.

        Returns:
            SessionOverview: Revalidated state.

        Raises:
            ConflictError: The session is archived, the stage is inactive or an edit violates the
                typed contract.
        """
        self.require_owned(session_id)
        with self.lock_manager.lock(session_id):
            record = self.require_owned(session_id)
            state = self.sessions.to_state(record)
            self._require_active(state)
            if stage != state.current_stage:
                message = "Reopen the stage before editing it."
                raise ConflictError(message)
            current = state.stage_states.get(stage.value, StageState(stage=stage))
            previous_fields = current.extracted_fields.model_dump()
            data = current.model_dump()
            data["extracted_fields"] = previous_fields | patch.fields
            allowed = {"facts", "assumptions", "decisions", "risks"}
            if patch.items.keys() - allowed:
                message = "Unknown item collection."
                raise ConflictError(message)
            self._check_sent_facts(current, patch)
            data.update(patch.items)
            before = current
            try:
                current = StageState.model_validate(data)
            except ValidationError as exc:
                message = "Edit does not match the stage contract."
                raise ConflictError(message) from exc
            current.facts = self._edited_facts(before, current, sent="facts" in patch.items)
            current.partial_fields = {
                key: value
                for key, value in current.partial_fields.items()
                if key not in patch.fields or patch.fields[key] == previous_fields.get(key)
            }
            analysis_data = {
                key: value
                for key, value in current.model_dump().items()
                if key in AssistantAnalysis.model_fields and key != "partial_fields"
            }
            analysis_data["partial_fields"] = [
                {"field": key, "reason": value} for key, value in current.partial_fields.items()
            ]
            validated = apply_stage_rules({
                "session_id": session_id,
                "current_stage": stage.value,
                "session_state": state.model_dump(mode="json"),
                "user_message": "",
                "analysis": analysis_data,
            })
            analysis = AssistantAnalysis.model_validate(validated["analysis"])
            validation = StageValidationResult.model_validate(validated["validation"])
            # Rebuilt gate questions get the help the user already asked for.
            current.question_help = apply_help(analysis.open_questions, current.question_help)
            current.open_questions = analysis.open_questions
            current.coverage = validation.coverage
            current.readiness = validation.readiness
            current.stage_is_clear_enough = validation.stage_is_clear_enough
            current.transition_decision_reason = validation.transition_decision_reason
            current.stale = False
            current.latest_markdown = self.renderer.render(
                stage=stage,
                analysis=analysis,
                validation=validation,
            )
            if stage is Stage.STAGE_1_PROBLEM_FRAMING:
                self.research.render_benchmark_stage(
                    current,
                    self.research.list_benchmarks(session_id),
                    session_language("", state.transcript),
                )
            state.stage_states[stage.value] = current
            state.pending_human_review = (
                PendingHumanReview(
                    from_stage=stage,
                    to_stage=stage.next_stage(),
                    summary=current.summary,
                    transition_decision_reason=current.transition_decision_reason,
                )
                if self.settings.require_human_validation_for_transitions
                and current.stage_is_clear_enough
                and stage.next_stage() is not None
                else None
            )
            versions = [item.version for item in self.documents.list_all(session_id) if item.stage == stage]
            document = StepDocument(
                session_id=session_id,
                stage=stage,
                version=max(versions, default=0) + 1,
                markdown=current.latest_markdown,
                summary=current.summary,
                facts=current.facts,
                assumptions=current.assumptions,
                decisions=current.decisions,
                uncertainties=current.uncertainties,
                open_questions=current.open_questions,
                risks=current.risks,
            )
            self.documents.create_version(document)
            self.open_questions.sync_stage_questions(
                session_id=session_id,
                stage=stage,
                questions=current.open_questions,
            )
            self.sessions.save_state(session_id, state)
            self.db_session.commit()
            return self.get_session(session_id)

    def add_comment(self, session_id: str, comment: CommentInput) -> SessionOverview:
        """Persist section feedback for the next successful turn.

        Args:
            session_id (str): Owned session.
            comment (CommentInput): Section and feedback.

        Returns:
            SessionOverview: State including the comment.
        """
        self.require_owned(session_id)
        with self.lock_manager.lock(session_id):
            record = self.require_owned(session_id)
            state = self.sessions.to_state(record)
            self._require_active(state)
            state.comments.append(SectionComment(**comment.model_dump()))
            self.sessions.save_state(session_id, state)
            self.db_session.commit()
            return self.get_session(session_id)

    def submit_review(self, session_id: str, review: ReviewInput) -> SessionOverview:
        """Apply an explicit review action to the pending stage.

        Args:
            session_id (str): Owned session.
            review (ReviewInput): Action and note.

        Returns:
            SessionOverview: Updated session.

        Raises:
            ConflictError: Review stage does not match pending review.
        """
        overview = self.get_session(session_id)
        if overview.pending_human_review is None or overview.pending_human_review.from_stage != review.stage:
            message = "Review does not match the pending stage."
            raise ConflictError(message)
        return self.review_pending_transition(
            session_id=session_id,
            approved=review.action == ReviewAction.APPROVE,
            note=review.note,
            expected_stage=review.stage,
            request_changes=review.action == ReviewAction.REQUEST_CHANGES,
            expected_requested_at=review.requested_at,
        )

    def prepare_turn(self, session_id: str) -> None:
        """Authorize before sending stream headers.

        Args:
            session_id (str): Owned session.

        """
        self._require_turn_allowed(self.sessions.to_state(self.require_owned(session_id)))

    def prepare_opening(self, session_id: str, stage: Stage) -> None:
        """Authorize a stage opening before sending stream headers.

        Args:
            session_id (str): Owned session.
            stage (Stage): Stage the caller expects to open; `_require_openable` refuses another one.
        """
        self.prepare_turn(session_id)
        self._require_openable(self.sessions.to_state(self.require_owned(session_id)), stage)

    async def stream_turn(
        self,
        session_id: str,
        content: str | None,
        answers: list[QuestionAnswer] | None = None,
        opening: Stage | None = None,
    ) -> AsyncGenerator[TurnEvent]:
        """Stream tentative provider deltas then committed state or terminal error.

        Args:
            session_id (str): Authorized session.
            content (str | None): User message, or None when the assistant opens the stage.
            answers (list[QuestionAnswer] | None): Options chosen for open questions.
            opening (Stage | None): Stage an opening was asked for: it must still be the current one.

        Yields:
            TurnEvent: Ordered typed event, exactly one terminal event.
        """
        stage = self.get_session(session_id).current_stage
        turn_id = str(uuid4())
        yield TurnStarted(turn_id=turn_id, stage=stage)
        yield AnalysisStatus()
        # Only the version this turn wrote is announced: none for a turn that only asks for help,
        # never one another request wrote meanwhile.
        recorded: list[str] = []
        queue: asyncio.Queue[str] = asyncio.Queue()

        async def on_delta(delta: str) -> None:
            await queue.put(delta)

        task = asyncio.create_task(
            self.aopen_stage(session_id=session_id, on_delta=on_delta, recorded=recorded, stage=opening)
            if content is None
            else self.aprocess_user_message(
                session_id=session_id,
                content=content,
                on_delta=on_delta,
                answers=answers,
                turn_id=turn_id,
                recorded=recorded,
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
                (item for item in self.list_documents(session_id) if item.id in recorded),
                None,
            )
            overview = self.get_session(session_id)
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
            self.db_session.rollback()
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
