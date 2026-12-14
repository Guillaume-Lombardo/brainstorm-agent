"""Owner-scoped benchmark research and its framing documents."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from sqlalchemy import select

from brainstorm_agent.core.enums import Stage
from brainstorm_agent.core.language import BENCHMARK_RATIONALE, session_language
from brainstorm_agent.core.models import (
    DecisionItem,
    StageState,
    utc_now,
)
from brainstorm_agent.core.research import BENCHMARK_DECISION_PREFIX, Benchmark
from brainstorm_agent.exceptions import ConflictError, NotFoundError
from brainstorm_agent.persistence.models import BenchmarkRecord
from brainstorm_agent.services.research import execute_research, framing_context
from brainstorm_agent.services.search import SearchProviderName

if TYPE_CHECKING:
    from brainstorm_agent.core.enums import Language
    from brainstorm_agent.core.models import BrainstormSessionState
    from brainstorm_agent.core.research import FeatureSelection
    from brainstorm_agent.services.session_service import SessionService


# Before the prefix, the English rationale marked them; stored documents still carry it.
LEGACY_BENCHMARK_RATIONALE = "Owner-selected benchmark candidate"


def _from_benchmark(item: DecisionItem) -> bool:
    return item.id.startswith(BENCHMARK_DECISION_PREFIX) or item.rationale == LEGACY_BENCHMARK_RATIONALE


class ResearchService:
    """Run and apply benchmarks within the owner's session."""

    def __init__(self, session: SessionService) -> None:
        """Share the session's authorization, repositories and lock.

        Args:
            session (SessionService): Owner-scoped application service.
        """
        self.session = session

    @property
    def enabled(self) -> bool:
        """Return whether a search provider is configured."""
        return self.session.settings.search_provider is not SearchProviderName.NONE

    def list_benchmarks(self, session_id: str) -> list[Benchmark]:
        """Read owner-scoped execution history.

        Args:
            session_id (str): Owned session.

        Returns:
            list[Benchmark]: Ordered versions.
        """
        self.session.require_owned(session_id)
        rows = self.session.db_session.scalars(
            select(BenchmarkRecord)
            .where(BenchmarkRecord.session_id == session_id)
            .order_by(BenchmarkRecord.version),
        ).all()
        return [Benchmark.model_validate(row.payload) for row in rows]

    def benchmark_context(self, session_id: str) -> str:
        """Return only explicitly selected candidate descriptions.

        Args:
            session_id (str): Owned session.

        Returns:
            str: Candidate context for stage 2.
        """
        history = self.list_benchmarks(session_id)
        if not history:
            return ""
        latest = history[-1]
        return "\n".join(item.feature for item in latest.synthesis.features if item.id in latest.selected_ids)

    def prepare_research(self, session_id: str) -> None:
        """Require an active owned framing session and configured search.

        Args:
            session_id (str): Owned session.

        Raises:
            archived_session: The session is archived.
            ConflictError: Search is unavailable or framing has not begun.
        """
        state = self.session.sessions.to_state(self.session.require_owned(session_id))
        if state.archived:
            raise ConflictError.archived_session()
        if state.current_stage is Stage.STAGE_0_PITCH or not self.enabled:
            raise ConflictError(  # noqa: TRY003 - Actionable application error
                "Research requires a session at stage 1 or later and a search provider.",
            )

    async def run(self, session_id: str) -> Benchmark:
        """Run a bounded execution under the existing session lock.

        Args:
            session_id (str): Owned session.

        Returns:
            Benchmark: Committed evidence and synthesis.

        Raises:
            ConflictError: Stage 1 has no framing yet.
        """
        self.prepare_research(session_id)
        with self.session.lock_manager.lock(session_id):
            self.prepare_research(session_id)
            state = self.session.sessions.to_state(self.session.require_owned(session_id))
            # Stage 1 has no snapshot until its first turn: the pitch alone is enough to search.
            stages = [
                snapshot
                for name in (Stage.STAGE_0_PITCH, Stage.STAGE_1_PROBLEM_FRAMING)
                if (snapshot := state.stage_states.get(name.value)) is not None
            ]
            if not framing_context(stages):
                raise ConflictError("Provide a pitch or stage 1 framing before researching products.")  # noqa: TRY003 - Sanitized actionable application error
            history = self.list_benchmarks(session_id)
            # Reserve time for persistence and release before the Redis lease can expire.
            async with asyncio.timeout(self.session.settings.redis_lock_timeout_seconds * 0.8):
                benchmark = await execute_research(self.session, stages, len(history) + 1)
            self.session.db_session.add(
                BenchmarkRecord(
                    id=benchmark.id,
                    session_id=session_id,
                    version=benchmark.version,
                    payload=benchmark.model_dump(mode="json"),
                ),
            )
            self._benchmark_document(session_id, state, [*history, benchmark])
            self.session.db_session.commit()
            return benchmark

    def select_features(self, session_id: str, benchmark_id: str, selection: FeatureSelection) -> Benchmark:
        """Replace the latest execution's owner selection atomically.

        Args:
            session_id (str): Owned session.
            benchmark_id (str): Latest execution identifier.
            selection (FeatureSelection): Explicit candidate ids.

        Returns:
            Benchmark: Persisted selection.

        Raises:
            NotFoundError: Execution is absent or belongs to another session.
            ConflictError: Stale version or unknown candidate ids.
            selection_changed: A selection other than the one the client read was saved meanwhile.
        """
        self.prepare_research(session_id)
        with self.session.lock_manager.lock(session_id):
            self.prepare_research(session_id)
            history = self.list_benchmarks(session_id)
            if not any(item.id == benchmark_id for item in history):
                raise NotFoundError("Benchmark not found.")  # noqa: TRY003 - Sanitized actionable application error
            latest = history[-1]
            if latest.id != benchmark_id or not set(selection.selected_ids) <= {
                item.id for item in latest.synthesis.features
            }:
                raise ConflictError("Select known features from the latest benchmark version.")  # noqa: TRY003 - Sanitized actionable application error
            selected_ids = list(dict.fromkeys(selection.selected_ids))
            if set(selected_ids) == set(latest.selected_ids):
                # Saving the same selection changes nothing: no framing version, no stale stage,
                # and nothing to refuse even if another tab saved it first.
                return latest
            if selection.read_ids is not None and set(selection.read_ids) != set(latest.selected_ids):
                raise ConflictError.selection_changed()
            latest.selected_ids = selected_ids
            row = self.session.db_session.get(BenchmarkRecord, benchmark_id)
            if row is None:
                message = "Benchmark not found."
                raise NotFoundError(message)
            row.payload = latest.model_dump(mode="json")
            state = self.session.sessions.to_state(self.session.require_owned(session_id))
            self._benchmark_document(session_id, state, history)
            self.session.db_session.commit()
            return latest

    def _benchmark_document(
        self,
        session_id: str,
        state: BrainstormSessionState,
        history: list[Benchmark],
    ) -> None:
        """Create an immutable framing document version without changing its gate.

        Args:
            session_id (str): Owned session.
            state (BrainstormSessionState): Current state.
            history (list[Benchmark]): Execution history including new selection.
        """
        stage = Stage.STAGE_1_PROBLEM_FRAMING
        # Research may run before the first stage 1 turn: start that stage's snapshot.
        current = state.stage_states.setdefault(stage.value, StageState(stage=stage))
        latest = history[-1]
        language = session_language("", state.transcript)
        self._apply_benchmark_selection(current, latest, language)
        document = self.session.renderer.present(
            self.session.renderer.new_version(session_id, current, latest),
            language,
        )
        current.latest_markdown = document.markdown
        state.invalidate_after(stage)
        self.session.documents.create_version(document)
        if state.pending_human_review is not None and state.pending_human_review.from_stage is stage:
            # The review now covers a new document version: a decision on the older one is refused.
            state.pending_human_review = state.pending_human_review.model_copy(
                update={"requested_at": utc_now()},
            )
        self.session.sessions.save_state(session_id, state)

    def reconcile_framing(
        self,
        session_id: str,
        current: StageState,
        language: Language,
    ) -> Benchmark | None:
        """Apply the latest benchmark selection to a framing edit or turn.

        Args:
            session_id (str): Owned session.
            current (StageState): Stage being written.
            language (Language): Session language of the decision rationale.

        Returns:
            Benchmark | None: Benchmark captured for the framing document, when available.
        """
        if current.stage is not Stage.STAGE_1_PROBLEM_FRAMING or not (
            history := self.list_benchmarks(session_id)
        ):
            return None
        latest = history[-1]
        self._apply_benchmark_selection(current, latest, language)
        return latest

    @staticmethod
    def _apply_benchmark_selection(current: StageState, latest: Benchmark, language: Language) -> None:
        """Reconcile the framing stage's decisions with the current benchmark selection.

        Args:
            current (StageState): Mutable framing state.
            latest (Benchmark): Benchmark and its owner selection.
            language (Language): Session language of the decision rationale.
        """
        current.decisions = [item for item in current.decisions if not _from_benchmark(item)]
        current.decisions.extend(
            DecisionItem(
                id=f"{BENCHMARK_DECISION_PREFIX}{item.id}",
                statement=item.feature,
                rationale=BENCHMARK_RATIONALE[language],
            )
            for item in latest.synthesis.features
            if item.id in latest.selected_ids
        )
