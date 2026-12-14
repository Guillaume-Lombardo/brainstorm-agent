from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from brainstorm_agent.core.application import DocumentUpdated
from brainstorm_agent.core.enums import Stage
from brainstorm_agent.core.models import StoredDocument
from brainstorm_agent.persistence.document_repository import DocumentRepository
from brainstorm_agent.persistence.models import DocumentRecord


@pytest.mark.parametrize("timezone", [None, ZoneInfo("Europe/Paris")], ids=["naive-utc", "paris"])
def test_document_repository_serializes_timestamp_like_sse(timezone: ZoneInfo | None) -> None:
    created_at = datetime(2026, 7, 1, 12, 0, 0, 123456, tzinfo=UTC)
    document = StoredDocument(
        session_id="session-1",
        stage=Stage.STAGE_0_PITCH,
        version=1,
        markdown="# Pitch",
        summary="A weekly meal planner",
        created_at=created_at,
    )
    record = DocumentRecord(
        id=document.id,
        session_id=document.session_id,
        stage=document.stage.value,
        version=document.version,
        markdown=document.markdown,
        summary=document.summary,
        facts_payload=[],
        assumptions_payload=[],
        decisions_payload=[],
        uncertainties_payload=[],
        open_questions_payload=[],
        risks_payload=[],
        created_at=created_at.replace(tzinfo=None) if timezone is None else created_at.astimezone(timezone),
    )

    read = DocumentRepository._to_model(record)

    assert (
        read.model_dump(mode="json") == DocumentUpdated(document=document).model_dump(mode="json")["document"]
    )
