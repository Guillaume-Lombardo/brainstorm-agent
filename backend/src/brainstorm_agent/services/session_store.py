"""Owned sessions and their stored snapshots."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import uuid4

from brainstorm_agent.core.application import (
    CommentInput,
    SessionPage,
    SessionPatch,
)
from brainstorm_agent.core.enums import (
    Language,
    MessageRole,
    Modality,
    Stage,
)
from brainstorm_agent.core.language import (
    WELCOME,
    session_language,
)
from brainstorm_agent.core.models import (
    BrainstormSessionState,
    ConversationTurn,
    SectionComment,
    SessionOverview,
    StepDocument,
)
from brainstorm_agent.core.stage_contracts import PITCH_ANALYSIS_FIELDS
from brainstorm_agent.core.validation import validate_stage
from brainstorm_agent.exceptions import (
    ConflictError,
    NotFoundError,
)
from brainstorm_agent.persistence.document_repository import DocumentRepository
from brainstorm_agent.persistence.models import BOOTSTRAP_USER_ID, SessionRecord
from brainstorm_agent.persistence.repositories import (
    HumanReviewRepository,
    MessageRepository,
    OpenQuestionRepository,
    SessionRepository,
    TransitionRepository,
)
from brainstorm_agent.services.locks import NoopSessionLockManager, SessionLockManager
from brainstorm_agent.services.markdown import MarkdownRenderer
from brainstorm_agent.services.users import UserService

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from brainstorm_agent.core.models import StageState, StoredDocument
    from brainstorm_agent.core.questions import OpenQuestionItem
    from brainstorm_agent.core.research import Benchmark
    from brainstorm_agent.settings import Settings


SNAPSHOT_READS = 3


class SessionStore:
    """Owner-scoped session snapshots, lifecycle and document access."""

    def __init__(
        self,
        *,
        db_session: Session,
        settings: Settings,
        owner_id: str | None,
        lock_manager: SessionLockManager | None,
    ) -> None:
        """Bind the owner and repositories for one application request.

        Args:
            db_session (Session): Database session.
            settings (Settings): Application settings.
            owner_id (str | None): Authenticated owner.
            lock_manager (SessionLockManager | None): Session lock manager override.

        Raises:
            ValueError: Authentication is enabled and no owner was supplied.
        """
        self.db_session = db_session
        self.settings = settings
        if owner_id is None and settings.enable_auth:
            message = "An authenticated owner is required."
            raise ValueError(message)
        self.owner_id = owner_id or BOOTSTRAP_USER_ID
        if not settings.enable_auth and owner_id is None:
            UserService(db_session).ensure_bootstrap()
        self.lock_manager = lock_manager or NoopSessionLockManager()
        self.sessions = SessionRepository(db_session)
        self.messages = MessageRepository(db_session)
        self.documents = DocumentRepository(db_session)
        self.renderer = MarkdownRenderer()
        self.transitions = TransitionRepository(db_session)
        self.open_questions = OpenQuestionRepository(db_session)
        self.human_reviews = HumanReviewRepository(db_session)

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

    @staticmethod
    def require_active(state: BrainstormSessionState) -> None:
        """Refuse any change to an archived session: it is read-only until unarchived.

        Args:
            state (BrainstormSessionState): Session state.

        Raises:
            archived_session: The session is archived.
        """
        if state.archived:
            raise ConflictError.archived_session()

    def get_session(self, session_id: str) -> SessionOverview:
        """Return the current session overview.

        Args:
            session_id: Session identifier.

        Returns:
            SessionOverview: Current session overview.

        """
        return self._read_snapshot(session_id, count_messages=False)[0]

    def read_session(self, session_id: str) -> tuple[SessionOverview, int]:
        """Return the session overview and its number of messages, read together.

        Args:
            session_id (str): Session identifier.

        Returns:
            tuple[SessionOverview, int]: Overview with its document versions, and the number of
                messages of the same state.

        Raises:
            ConflictError: The session was written to during every reading: what was read may
                mix two states.
        """
        overview, messages, settled = self._read_snapshot(session_id, count_messages=True)
        if not settled:
            message = "The session is being written to; export it again."
            raise ConflictError(message=message)
        return overview, messages

    def _read_snapshot(self, session_id: str, *, count_messages: bool) -> tuple[SessionOverview, int, bool]:
        """Read the session state, its open questions, document versions and messages together.

        Args:
            session_id (str): Session identifier.
            count_messages (bool): Whether to count the messages too (0 otherwise).

        Returns:
            tuple[SessionOverview, int, bool]: Overview with its document versions, the number of
                messages, and whether no write landed while they were read.
        """
        record = self.require_owned(session_id)
        settled = False
        for _ in range(SNAPSHOT_READS):
            read_at = record.updated_at
            state = self.sessions.to_state(record)
            questions = self.open_questions.list_open(session_id)
            versions = self.documents.latest_versions(session_id)
            messages = self.messages.count_for_session(session_id) if count_messages else 0
            # Every write of a document or a message saves the session row in the same commit: an
            # unchanged row means what was read belongs to the state read, not to a later one.
            self.db_session.refresh(record)
            if record.updated_at == read_at:
                settled = True
                break
        else:
            # Still written to: versions read after the state can only be newer, which a review
            # decision then refuses instead of approving a version nobody read.
            state = self.sessions.to_state(record)
            questions = self.open_questions.list_open(session_id)
            versions = self.documents.latest_versions(session_id)
            messages = self.messages.count_for_session(session_id) if count_messages else 0
        overview = self._overview_with_question_metadata(record, state, questions)
        overview.document_versions = versions
        return overview, messages, settled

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
        # Older sessions may still have these questions stored in both the pitch and its rows.
        retired: set[str] = set()
        if (pitch := state.stage_states.get(Stage.STAGE_0_PITCH.value)) is not None:
            retired = {q.id for q in pitch.open_questions if q.field in PITCH_ANALYSIS_FIELDS}
            pitch.open_questions = [q for q in pitch.open_questions if q.id not in retired]
            pitch.question_help = [
                item
                for item in pitch.question_help
                if item.question_id not in retired and item.field not in PITCH_ANALYSIS_FIELDS
            ]
            if retired or any(
                check.id.removeprefix("field:") in PITCH_ANALYSIS_FIELDS for check in pitch.readiness
            ):
                validation = validate_stage(
                    stage=pitch.stage,
                    pitch_text=pitch.user_pitch,
                    extracted_fields=pitch.extracted_fields.model_dump(exclude_none=True),
                    open_questions=pitch.open_questions,
                    partial_fields=pitch.partial_fields,
                    contradictions=pitch.contradictions,
                )
                pitch.coverage = validation.coverage
                pitch.readiness = validation.readiness
                pitch.stage_is_clear_enough = validation.stage_is_clear_enough
                pitch.transition_decision_reason = validation.transition_decision_reason
        metadata = {
            question.id: question
            for stage_state in state.stage_states.values()
            for question in stage_state.open_questions
        }
        questions = [
            metadata.get(question.id, question) for question in open_questions if question.id not in retired
        ]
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
        return self.renderer.present(document, session_language("", state.transcript))

    def latest_stage_markdown(
        self,
        state: BrainstormSessionState,
        stage: StageState,
        language: Language,
        *,
        fallback: str,
    ) -> str:
        """Present the latest document of the stage in the requested language.

        Args:
            state (BrainstormSessionState): Session that owns the stage.
            stage (StageState): Stage with its cached Markdown.
            language (Language): Requested document language.
            fallback (str): Turn Markdown if no document has been written.

        Returns:
            str: Latest document Markdown, or the fallback.
        """
        if state.document_render_keys.get(stage.stage) == self.renderer.render_key(language):
            return stage.latest_markdown
        document = self.documents.get_current(state.session_id, stage=stage.stage)
        return self.renderer.present(document, language).markdown if document is not None else fallback

    def render_new_document(
        self,
        state: BrainstormSessionState,
        stage: StageState,
        language: Language,
        benchmark: Benchmark | None,
    ) -> StoredDocument:
        """Prepare a new version and update the stage's cached presentation.

        Args:
            state (BrainstormSessionState): Session that owns the stage.
            stage (StageState): Stage being written.
            language (Language): Session language.
            benchmark (Benchmark | None): Benchmark as of this version.

        Returns:
            StoredDocument: New document ready to persist with the session state.
        """
        version = self.renderer.new_version(state.session_id, stage, benchmark)
        document = self.renderer.present(version, language)
        stage.latest_markdown = document.markdown
        state.document_render_keys[stage.stage] = self.renderer.render_key(language)
        return document

    def list_documents(
        self,
        session_id: str,
        *,
        stage: Stage | None = None,
        language: Language | None = None,
    ) -> list[StepDocument]:
        """Return all documents for a session.

        Args:
            session_id (str): Session identifier.
            stage (Stage | None): Optional stage filter.
            language (Language | None): Language from a prior session read, when available.

        Returns:
            list[StepDocument]: Versioned documents in the session language.
        """
        record = self.require_owned(session_id)
        if language is None:
            language = session_language("", self.sessions.to_state(record).transcript)
        return [
            self.renderer.present(item, language)
            for item in self.documents.list_all(session_id)
            if stage is None or item.stage is stage
        ]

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
            self.require_active(state)
            state.comments.append(SectionComment(**comment.model_dump()))
            self.sessions.save_state(session_id, state)
            self.db_session.commit()
            return self.get_session(session_id)
