"""Owner-scoped benchmark research and its framing documents."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from sqlalchemy import select

from brainstorm_agent.core.enums import Stage
from brainstorm_agent.core.language import BENCHMARK_RATIONALE, session_language
from brainstorm_agent.core.models import (
    AssistantAnalysis,
    DecisionItem,
    StageState,
    StageValidationResult,
    StepDocument,
    utc_now,
)
from brainstorm_agent.core.research import Benchmark, escape_markdown, render_benchmark
from brainstorm_agent.exceptions import ConflictError, NotFoundError
from brainstorm_agent.persistence.models import BenchmarkRecord
from brainstorm_agent.services.research import execute_research, framing_context
from brainstorm_agent.services.search import SearchProviderName

if TYPE_CHECKING:
    from brainstorm_agent.core.enums import Language
    from brainstorm_agent.core.models import BrainstormSessionState
    from brainstorm_agent.core.research import FeatureSelection
    from brainstorm_agent.services.session_service import SessionService


# Decisions kept from the benchmark carry the feature id under this prefix.
BENCHMARK_DECISION_PREFIX = "benchmark:"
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
        self.render_benchmark_stage(current, history, session_language("", state.transcript))
        state.invalidate_after(stage)
        versions = [
            item.version for item in self.session.documents.list_all(session_id) if item.stage is stage
        ]
        self.session.documents.create_version(
            StepDocument(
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
            ),
        )
        if state.pending_human_review is not None and state.pending_human_review.from_stage is stage:
            # The review now covers a new document version: a decision on the older one is refused.
            state.pending_human_review = state.pending_human_review.model_copy(
                update={"requested_at": utc_now()},
            )
        self.session.sessions.save_state(session_id, state)

    def render_benchmark_stage(
        self,
        current: StageState,
        history: list[Benchmark],
        language: Language,
    ) -> None:
        """Reconcile explicit selections and regenerate the complete framing document.

        Args:
            current (StageState): Mutable framing state.
            history (list[Benchmark]): Ordered benchmark versions.
            language (Language): Session language of the decision rationale.
        """
        if not history:
            return
        latest = history[-1]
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
        analysis = AssistantAnalysis.model_validate({
            key: value
            for key, value in current.model_dump().items()
            if key in AssistantAnalysis.model_fields and key != "partial_fields"
        })
        analysis.decisions = [
            item.model_copy(update={"statement": escape_markdown(item.statement)})
            if _from_benchmark(item)
            else item
            for item in analysis.decisions
        ]
        validation = StageValidationResult(
            stage=current.stage,
            coverage=current.coverage,
            readiness=current.readiness,
            stage_is_clear_enough=current.stage_is_clear_enough,
            transition_decision_reason=current.transition_decision_reason,
        )
        current.latest_markdown = self.session.renderer.render(
            stage=current.stage,
            analysis=analysis,
            validation=validation,
        ) + render_benchmark(history)
