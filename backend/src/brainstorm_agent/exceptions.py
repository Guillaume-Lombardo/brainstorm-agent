"""Package exceptions."""

from __future__ import annotations

from dataclasses import dataclass

from brainstorm_agent.core.enums import ConflictReason

MISSING_USER_MESSAGE_ERROR = "The request must include at least one user message with text content."


class PackageError(Exception):
    """Root exception for the package."""


@dataclass
class NotFoundError(PackageError):
    """Raised when a requested resource does not exist."""

    message: str

    @classmethod
    def missing_session(cls, session_id: str) -> NotFoundError:
        """Build a missing-session error.

        Args:
            session_id: Session identifier.

        Returns:
            NotFoundError: Session-specific not found error.
        """
        return cls(message=f"Session '{session_id}' was not found.")

    @classmethod
    def missing_document(cls, session_id: str) -> NotFoundError:
        """Build a missing-document error.

        Args:
            session_id: Session identifier.

        Returns:
            NotFoundError: Session document not found error.
        """
        return cls(message=f"Session '{session_id}' has no document yet.")

    def __str__(self) -> str:
        """Return error message payload."""
        return self.message


@dataclass
class ConflictError(PackageError):
    """Raised when the requested operation conflicts with current state."""

    message: str
    # What changed, so clients react without reading the message.
    reason: ConflictReason = ConflictReason.CONFLICT

    @classmethod
    def no_pending_human_review(cls) -> ConflictError:
        """Build a missing-pending-review conflict error: the review was decided elsewhere.

        Returns:
            ConflictError: Conflict for absent pending review.
        """
        return cls(message="This session has no pending human review.", reason=ConflictReason.STAGE_CHANGED)

    @classmethod
    def pending_human_review_in_progress(cls) -> ConflictError:
        """Build a conflict error for a pending human review gate.

        Returns:
            ConflictError: Conflict for an unresolved pending review.
        """
        return cls(
            message="Cannot process a new user message while a human review is pending.",
            reason=ConflictReason.REVIEW_PENDING,
        )

    @classmethod
    def archived_session(cls) -> ConflictError:
        """Build a conflict error for a change to an archived session.

        Returns:
            ConflictError: Conflict for a read-only archived session.
        """
        return cls(
            message="This session is archived. Unarchive it before changing it.",
            reason=ConflictReason.SESSION_ARCHIVED,
        )

    @classmethod
    def stage_changed(cls, message: str) -> ConflictError:
        """Build a conflict error for a request about a stage the session no longer is at.

        Args:
            message (str): What changed, for the user.

        Returns:
            ConflictError: Conflict telling the client to read the session again.
        """
        return cls(message=message, reason=ConflictReason.STAGE_CHANGED)

    @classmethod
    def questions_closed(cls) -> ConflictError:
        """Build a conflict error for answers to questions no longer open.

        Returns:
            ConflictError: Conflict telling the client to read the current questions.
        """
        return cls(
            message="These questions are no longer open. Read the latest questions before answering.",
            reason=ConflictReason.QUESTIONS_CLOSED,
        )

    @classmethod
    def selection_changed(cls) -> ConflictError:
        """Build a conflict error for a benchmark selection another tab saved meanwhile.

        Returns:
            ConflictError: Conflict telling the client to read the saved selection again.
        """
        return cls(
            message="Another tab saved a different selection meanwhile. Check it before saving yours.",
            reason=ConflictReason.SELECTION_CHANGED,
        )

    def __str__(self) -> str:
        """Return error message payload."""
        return self.message


@dataclass
class SettingsError(PackageError):
    """Raised when settings cannot be loaded or validated."""

    message: str = "Failed to load settings"
    exc: Exception | None = None

    def __str__(self) -> str:
        """Return error message payload."""
        return f"{self.message}: {self.exc}" if self.exc else self.message


@dataclass
class LLMResponseError(PackageError):
    """Raised when an LLM response cannot be parsed into the expected schema."""

    stage: str
    message: str = "The LLM response could not be parsed."
    raw_output_excerpt: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0

    def __str__(self) -> str:
        """Return error message payload."""
        if self.raw_output_excerpt:
            return f"{self.message} stage={self.stage} raw_output_excerpt={self.raw_output_excerpt!r}"
        return f"{self.message} stage={self.stage}"


@dataclass
class LockAcquisitionError(PackageError):
    """Raised when a session-scoped lock cannot be acquired in time."""

    session_id: str
    message: str = "Timed out while waiting for the session lock."

    def __str__(self) -> str:
        """Return error message payload."""
        return f"{self.message} session_id={self.session_id}"


class RedisUnavailableError(PackageError):
    """Raised at startup when Redis is required (`REDIS_REQUIRED`) but does not answer."""

    def __init__(self) -> None:
        """Build the startup error."""
        super().__init__(
            "Redis does not answer and REDIS_REQUIRED is set: without it, session locks and "
            "login limits would only hold inside one worker.",
        )


@dataclass
class UnsupportedOpenAIModelError(PackageError):
    """Raised when the OpenAI-compatible facade receives an unknown model alias."""

    requested_model: str
    available_model: str
    message: str = "The requested OpenAI-compatible model is not available."

    def __str__(self) -> str:
        """Return error message payload."""
        return (
            f"{self.message} requested_model={self.requested_model!r} "
            f"available_model={self.available_model!r}"
        )


@dataclass
class InvalidOpenAIRequestError(PackageError):
    """Raised when the OpenAI-compatible facade request payload is invalid."""

    message: str = "The OpenAI-compatible request payload is invalid."

    @classmethod
    def missing_user_message(cls) -> InvalidOpenAIRequestError:
        """Build a missing-user-message error.

        Returns:
            InvalidOpenAIRequestError: Request validation error.
        """
        return cls(message=MISSING_USER_MESSAGE_ERROR)

    def __str__(self) -> str:
        """Return error message payload."""
        return self.message


@dataclass
class AsyncExecutionError(PackageError):
    """Raised when an async operation fails in compatibility runner."""

    result: BaseException
    message: str = "Async operation failed"

    def __str__(self) -> str:
        """Return error message payload."""
        return f"{self.message}: {self.result}"
