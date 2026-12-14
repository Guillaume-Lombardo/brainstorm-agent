"""Storage and retrieval of versioned stage documents."""

from __future__ import annotations

from datetime import UTC
from typing import TYPE_CHECKING

from sqlalchemy import desc, func, select, update

from brainstorm_agent.core.models import StoredDocument
from brainstorm_agent.persistence.models import DocumentRecord

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from brainstorm_agent.core.enums import Stage


class DocumentRepository:
    """Persistence operations for stage documents."""

    def __init__(self, db_session: Session) -> None:
        """Initialize the repository.

        Args:
            db_session: Database session.
        """
        self.db_session = db_session

    def _next_version(self, session_id: str, stage: Stage) -> int:
        query = select(func.max(DocumentRecord.version)).where(
            DocumentRecord.session_id == session_id,
            DocumentRecord.stage == stage.value,
        )
        current = self.db_session.execute(query).scalar_one()
        return 1 if current is None else current + 1

    def create_version(self, document: StoredDocument) -> DocumentRecord:
        """Persist a new current document version.

        Args:
            document: Domain document to store.

        Returns:
            DocumentRecord: Created ORM row.
        """
        self.db_session.execute(
            update(DocumentRecord)
            .where(
                DocumentRecord.session_id == document.session_id,
                DocumentRecord.stage == document.stage.value,
                DocumentRecord.is_current.is_(True),
            )
            .values(is_current=False),
        )
        risks = [item.model_dump(mode="json") for item in document.risks]
        record = DocumentRecord(
            id=document.id,
            session_id=document.session_id,
            stage=document.stage.value,
            version=document.version or self._next_version(document.session_id, document.stage),
            markdown=document.markdown,
            summary=document.summary,
            facts_payload=[item.model_dump(mode="json") for item in document.facts],
            assumptions_payload=[item.model_dump(mode="json") for item in document.assumptions],
            decisions_payload=[item.model_dump(mode="json") for item in document.decisions],
            uncertainties_payload=document.uncertainties,
            open_questions_payload=[item.model_dump(mode="json") for item in document.open_questions],
            risks_payload=risks
            if document.snapshot is None
            else {"risks": risks, "snapshot": document.snapshot.model_dump(mode="json")},
            is_current=True,
            created_at=document.created_at,
        )
        self.db_session.add(record)
        self.db_session.flush()
        return record

    def get_current(
        self,
        session_id: str,
        *,
        excluded_stages: list[Stage] | None = None,
        stage: Stage | None = None,
    ) -> StoredDocument | None:
        """Return the latest current stage document for a session.

        Args:
            session_id: Session identifier.
            excluded_stages (list[Stage] | None): Stages invalidated by reopening.
            stage (Stage | None): Restrict the read to this stage.

        Returns:
            StoredDocument | None: Current document if one exists.
        """
        query = (
            select(DocumentRecord)
            .where(
                DocumentRecord.session_id == session_id,
                DocumentRecord.is_current.is_(True),
                DocumentRecord.stage.not_in([stage.value for stage in excluded_stages or []]),
            )
            .order_by(desc(DocumentRecord.created_at))
            .limit(1)
        )
        if stage is not None:
            query = query.where(DocumentRecord.stage == stage.value)
        record = self.db_session.execute(query).scalar_one_or_none()
        if record is None:
            return None
        return self._to_model(record)

    def latest_versions(self, session_id: str) -> dict[str, int]:
        """Give the number of the latest document version of each stage.

        Args:
            session_id (str): Session identifier.

        Returns:
            dict[str, int]: Latest version by stage key, for the stages with a document.
        """
        query = (
            select(DocumentRecord.stage, func.max(DocumentRecord.version))
            .where(DocumentRecord.session_id == session_id)
            .group_by(DocumentRecord.stage)
        )
        return dict(self.db_session.execute(query).tuples().all())

    def list_all(self, session_id: str) -> list[StoredDocument]:
        """List all versioned documents for a session.

        Args:
            session_id: Session identifier.

        Returns:
            list[StoredDocument]: All documents ordered by creation time.
        """
        query = (
            select(DocumentRecord)
            .where(DocumentRecord.session_id == session_id)
            .order_by(DocumentRecord.created_at.asc())
        )
        rows = self.db_session.execute(query).scalars().all()
        return [self._to_model(row) for row in rows]

    @staticmethod
    def _to_model(record: DocumentRecord) -> StoredDocument:
        payload = record.risks_payload
        # Older rows store only the risk list in this JSON column.
        risks, snapshot = (
            (payload["risks"], payload["snapshot"]) if isinstance(payload, dict) else (payload, None)
        )
        created_at = record.created_at
        # SQLite drops the timezone; PostgreSQL uses the connection's timezone.
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=UTC)
        else:
            created_at = created_at.astimezone(UTC)
        return StoredDocument.model_validate(
            {
                "id": record.id,
                "session_id": record.session_id,
                "stage": record.stage,
                "version": record.version,
                "markdown": record.markdown,
                "summary": record.summary,
                "facts": record.facts_payload,
                "assumptions": record.assumptions_payload,
                "decisions": record.decisions_payload,
                "uncertainties": record.uncertainties_payload,
                "open_questions": record.open_questions_payload,
                "risks": risks,
                "snapshot": snapshot,
                "created_at": created_at,
            },
        )
