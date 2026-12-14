"""Application facade for owned session use cases."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable  # noqa: TC003
from typing import TYPE_CHECKING

from brainstorm_agent.core.enums import (
    Modality,
    Stage,
)
from brainstorm_agent.graph.builder import build_turn_graph
from brainstorm_agent.services.export_service import ExportService
from brainstorm_agent.services.llm_client import BrainstormLLM, build_llm
from brainstorm_agent.services.markdown import MarkdownRenderer
from brainstorm_agent.services.prompt_loader import PromptLoader
from brainstorm_agent.services.research_service import ResearchService
from brainstorm_agent.services.session_reviews import SessionReviews
from brainstorm_agent.services.session_store import SessionStore
from brainstorm_agent.services.session_turns import SessionTurns
from brainstorm_agent.services.stage_edits import StageEditService

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.orm import Session

    from brainstorm_agent.core.answers import (
        QuestionAnswer,
    )
    from brainstorm_agent.core.application import (
        ReviewInput,
        TurnEvent,
    )
    from brainstorm_agent.core.models import (
        AssistantTurnOutput,
        HumanReviewRecord,
        SessionOverview,
    )
    from brainstorm_agent.services.locks import SessionLockManager
    from brainstorm_agent.settings import Settings


class SessionService(SessionStore):
    """Expose session use cases to the application routes."""

    @staticmethod
    def _default_prompt_loader(settings: Settings) -> PromptLoader:
        """Build the default prompt loader from settings.

        Args:
            settings (Settings): Application settings.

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
            db_session (Session): Database session.
            settings (Settings): Application settings.
            owner_id (str | None): Authenticated owner when authentication is enabled.
            llm (BrainstormLLM | None): Optional structured LLM adapter override.
            prompt_loader (PromptLoader | None): Optional prompt loader override.
            lock_manager (SessionLockManager | None): Optional session lock manager override.
        """
        super().__init__(
            db_session=db_session,
            settings=settings,
            owner_id=owner_id,
            lock_manager=lock_manager,
        )
        self.prompt_loader = prompt_loader or self._default_prompt_loader(settings)
        self.llm = llm or build_llm(settings=settings, prompt_loader=self.prompt_loader)
        self.renderer = MarkdownRenderer(self.prompt_loader)
        self.research = ResearchService(self)
        self.edits = StageEditService(self)
        self.exports = ExportService(self)
        self.graph = build_turn_graph(llm=self.llm, renderer=self.renderer)
        self.turns = SessionTurns(self, owns_llm=llm is None)
        self.reviews = SessionReviews(self)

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
        return await self.turns.aprocess_user_message(
            session_id=session_id,
            content=content,
            modality=modality,
            on_delta=on_delta,
            answers=answers,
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
        return await self.turns.aopen_stage(
            session_id=session_id,
            on_delta=on_delta,
            recorded=recorded,
            stage=stage,
        )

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
        return self.turns.process_user_message(
            session_id=session_id,
            content=content,
            modality=modality,
            answers=answers,
            stage=stage,
        )

    def prepare_turn(self, session_id: str, stage: Stage | None = None) -> None:
        """Authorize before sending stream headers.

        Args:
            session_id (str): Owned session.
            stage (Stage | None): Stage shown when the message was written, if the client named it.
        """
        self.turns.prepare_turn(session_id, stage)

    def prepare_opening(self, session_id: str, stage: Stage) -> None:
        """Authorize a stage opening before sending stream headers.

        Args:
            session_id (str): Owned session.
            stage (Stage): Stage the caller expects to open.
        """
        self.turns.prepare_opening(session_id, stage)

    def stream_turn(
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

        Returns:
            AsyncGenerator[TurnEvent]: Ordered events with one terminal event.
        """
        return self.turns.stream_turn(session_id, content, answers, stage)

    def review_pending_transition(  # noqa: PLR0913 - one decision, named by its stage and request time
        self,
        *,
        session_id: str,
        approved: bool,
        expected_stage: Stage,
        expected_requested_at: datetime,
        note: str | None = None,
        request_changes: bool = False,
    ) -> SessionOverview:
        """Approve or reject the pending human-reviewed transition.

        Args:
            session_id (str): Session identifier.
            approved (bool): Whether to approve the pending transition.
            expected_stage (Stage): Stage expected by the application caller.
            expected_requested_at (datetime): `requested_at` of the review the caller showed.
            note (str | None): Optional reviewer note.
            request_changes (bool): Record an explicit request for changes.

        Returns:
            SessionOverview: Updated session overview.
        """
        return self.reviews.review_pending_transition(
            session_id=session_id,
            approved=approved,
            note=note,
            expected_stage=expected_stage,
            request_changes=request_changes,
            expected_requested_at=expected_requested_at,
        )

    def list_human_reviews(self, session_id: str) -> list[HumanReviewRecord]:
        """Return all human review decisions for a session.

        Args:
            session_id (str): Session identifier.

        Returns:
            list[HumanReviewRecord]: Ordered review decisions.
        """
        return self.reviews.list_human_reviews(session_id)

    def submit_review(self, session_id: str, review: ReviewInput) -> SessionOverview:
        """Apply an explicit review action to the pending stage.

        Checks run under the session lock, the archive first, so a decision sent again from another
        tab learns why it is refused.

        Args:
            session_id (str): Owned session.
            review (ReviewInput): Action and note.

        Returns:
            SessionOverview: Updated session.
        """
        return self.reviews.submit_review(session_id, review)
