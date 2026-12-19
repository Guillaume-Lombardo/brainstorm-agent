"""Human review decisions on session transitions."""

from __future__ import annotations

from typing import TYPE_CHECKING

from brainstorm_agent.core.application import (
    ReviewAction,
    ReviewInput,
)
from brainstorm_agent.core.enums import (
    HumanReviewDecision,
    Stage,
)
from brainstorm_agent.core.models import (
    HumanReviewRecord,
    SectionComment,
    SessionOverview,
)
from brainstorm_agent.exceptions import (
    ConflictError,
)

if TYPE_CHECKING:
    from datetime import datetime

    from brainstorm_agent.services.session_store import SessionStore


class SessionReviews:
    """Apply and read human decisions under the session lock."""

    def __init__(self, session: SessionStore) -> None:
        """Bind reviews to owned session storage.

        Args:
            session (SessionStore): Session storage and locking.
        """
        self.session = session

    def review_pending_transition(  # ruff: ignore[too-many-parameters] - one decision, named by its stage and request time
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

        Raises:
            no_pending_human_review: If the session has no pending human review.
            stage_changed: The review no longer matches the pending one.
        """
        self.session.require_owned(session_id)
        with self.session.lock_manager.lock(session_id):
            record = self.session.require_owned(session_id)
            state = self.session.sessions.to_state(record)
            self.session.require_active(state)
            pending = state.pending_human_review
            if pending is None:
                raise ConflictError.no_pending_human_review()
            if pending.from_stage != expected_stage:
                message = "Review does not match the pending stage."
                raise ConflictError.stage_changed(message)
            if pending.requested_at != expected_requested_at:
                # An edit or a turn replaced the review: deciding now would validate unread content.
                message = "The stage changed since this review was shown. Read it again before deciding."
                raise ConflictError.stage_changed(message)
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
            self.session.human_reviews.add(review)
            if approved and pending.to_stage is not None:
                state.current_stage = pending.to_stage
            state.pending_human_review = None
            self.session.sessions.save_state(session_id, state)
            self.session.db_session.commit()
        return self.session.get_session(session_id)

    def list_human_reviews(self, session_id: str) -> list[HumanReviewRecord]:
        """Return all human review decisions for a session.

        Args:
            session_id (str): Session identifier.

        Returns:
            list[HumanReviewRecord]: Ordered review decisions.
        """
        self.session.require_owned(session_id)
        return self.session.human_reviews.list_for_session(session_id)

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
        return self.review_pending_transition(
            session_id=session_id,
            approved=review.action == ReviewAction.APPROVE,
            note=review.note,
            expected_stage=review.stage,
            request_changes=review.action == ReviewAction.REQUEST_CHANGES,
            expected_requested_at=review.requested_at,
        )
