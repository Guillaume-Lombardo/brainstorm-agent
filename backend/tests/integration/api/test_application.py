"""Application contract, owner isolation and persistent editing tests."""

import asyncio
import io
import json
import zipfile
from collections.abc import Iterator  # ruff: ignore[typing-only-standard-library-import]
from datetime import UTC, datetime, timedelta
from pathlib import Path  # ruff: ignore[typing-only-standard-library-import]
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx2 import Response  # ruff: ignore[typing-only-third-party-import]
from pytest_mock import MockerFixture  # ruff: ignore[typing-only-third-party-import]

from brainstorm_agent.api.dependencies import get_session_service
from brainstorm_agent.api.main import create_app
from brainstorm_agent.core.enums import Language, LLMMode, Stage
from brainstorm_agent.core.gate_wording import (
    DEFAULT_OPTIONS,
    FIELD_QUESTIONS,
    PROPOSAL_QUESTION,
    RULE_QUESTIONS,
)
from brainstorm_agent.core.language import HUMAN_VALIDATION
from brainstorm_agent.core.models import (
    BrainstormSessionState,
    ReadinessItem,
    SessionOverview,
    StageState,
    StoredDocument,
)
from brainstorm_agent.core.partial_coverage import PartialCoverage, PartialStatus
from brainstorm_agent.core.questions import SIMPLER_OPTION, SUGGEST_OPTION, OpenQuestionItem
from brainstorm_agent.persistence.document_repository import DocumentRepository
from brainstorm_agent.persistence.models import DocumentRecord, SessionRecord
from brainstorm_agent.persistence.repositories import (
    MessageRepository,
    OpenQuestionRepository,
    SessionRepository,
)
from brainstorm_agent.services.session_service import SessionService
from brainstorm_agent.services.session_turns import SessionTurns
from brainstorm_agent.services.users import UserService
from brainstorm_agent.settings import Settings

PITCH = "pitch: A tool for teams to frame projects.\nclear: Staged workflow\nambiguities: Audience\nmissing: Adoption target"
STAGE = "stage_0_pitch"
FRAMING = "stage_1_problem_framing"


def client_for(tmp_path: Path) -> TestClient:
    return TestClient(
        create_app(
            Settings(
                database_url=f"sqlite+pysqlite:///{tmp_path / 'app.db'}",
                llm_mode=LLMMode.FAKE,
                redis_url="redis://localhost:6399/0",
            ),
        ),
    )


def test_metadata_pagination_soft_delete(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    ids = [client.post("/api/v1/sessions", json={"title": name}).json()["session_id"] for name in ["A", "B"]]
    page = client.get("/api/v1/sessions?limit=1").json()
    assert page["total"] == 2
    assert len(page["items"]) == 1
    assert (
        client.get("/api/v1/sessions?offset=1&limit=1").json()["items"][0]["session_id"]
        != page["items"][0]["session_id"]
    )
    base = f"/api/v1/sessions/{ids[0]}"
    assert client.patch(base, json={"title": "Renamed", "archived": True}).json()["title"] == "Renamed"
    assert client.get("/api/v1/sessions").json()["total"] == 1
    assert client.get("/api/v1/sessions?include_archived=true").json()["total"] == 2
    assert client.delete(base).status_code == 204
    assert client.get(base).status_code == 404
    assert client.post(base + "/turns", json={"content": "hello"}).status_code == 404
    assert client.get("/api/v1/sessions?include_archived=true").json()["total"] == 1


def test_pitch_survives_reopening_and_only_pitch_edits_replace_it(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    stage = base + f"/stages/{STAGE}"
    client.post(base + "/messages", json={"content": PITCH}).raise_for_status()
    for _ in range(5):
        client.post(base + "/messages", json={"content": "problem: Slow reporting"}).raise_for_status()
    client.post(stage + "/reopen").raise_for_status()

    def edit(fields: dict[str, Any]) -> bool:
        snapshot = client.patch(stage, json={"fields": fields}).raise_for_status().json()
        return snapshot["stage_states"][STAGE]["stage_is_clear_enough"]

    assert edit({"clear_points": ["Teams"]})
    assert not edit({"pitch_summary": "An app"})
    assert not edit({"clear_points": ["App"]})
    assert edit({"pitch_summary": "Export payroll reports for accountants"})
    assert edit({"clear_points": ["Payroll"]})


@pytest.mark.parametrize(
    "content",
    [
        "clear: Benefits\npitch: Export payroll reports for accountants",
        "Pitch:\nA web app for monthly payroll",
    ],
)
def test_pitch_labels_are_read_line_by_line(tmp_path: Path, content: str) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    result = client.post(f"/api/v1/sessions/{sid}/messages", json={"content": content})
    assert result.raise_for_status().json()["stage_clear_enough"]


def test_reopen_edits_versions_comments_and_exports(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    assert client.post(base + "/messages", json={"content": PITCH}).status_code == 200
    assert (
        client.post(base + "/messages", json={"content": "problem: Teams need framing."}).status_code == 200
    )
    reopened = client.post(base + f"/stages/{STAGE}/reopen").json()
    assert reopened["stage_states"]["stage_1_problem_framing"]["stale"]
    assert reopened["current_stage"] == STAGE
    assert client.get(base + "/document").json()["stage"] == STAGE
    edited = client.patch(
        base + f"/stages/{STAGE}",
        json={
            "fields": {"pitch_summary": "A revised project pitch"},
            "items": {"facts": [{"id": "fact-1", "statement": "Owner correction"}]},
        },
    )
    assert edited.status_code == 200
    state = edited.json()["stage_states"][STAGE]
    assert state["coverage"]["pitch_summary"] == "partial"
    assert not next(item["passed"] for item in state["readiness"] if item["id"] == "specific_pitch")
    persisted = client.get(base).raise_for_status().json()["stage_states"][STAGE]
    codes = {item["id"]: item["code"] for item in persisted["readiness"]}
    assert codes["specific_pitch"] == "specific_pitch.failed"
    assert codes["field:pitch_summary"] == "field.partial"
    assert state["facts"][0]["id"] == "fact-1"
    versions = client.get(base + f"/stages/{STAGE}/documents").json()
    assert len(versions) == 2
    diff = client.get(base + f"/stages/{STAGE}/documents/diff?from_version=1&to_version=2")
    assert "A revised project pitch" in diff.json()["diff"]
    assert client.patch(base + f"/stages/{STAGE}", json={"fields": {"unknown": "bad"}}).status_code == 409
    assert client.patch(base + f"/stages/{STAGE}/fields/clear_points", json={"value": 42}).status_code == 409
    comment = client.post(
        base + "/comments",
        json={"stage": STAGE, "section": "Facts", "body": "Check adoption"},
    )
    assert not comment.json()["comments"][0]["consumed"]
    assert (
        client.post(base + "/messages", json={"content": "pitch: Confirm revised pitch"}).status_code == 200
    )
    assert client.get(base).json()["comments"][0]["consumed"]
    assert client.get(base + "/export/slice_specs").status_code == 409
    assert client.get(base + "/export/backlog_json").status_code == 409
    assert client.get(base + "/export/markdown").status_code == 200


def test_document_versions_and_exports_follow_session_language(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    original = "Devis pour les artisans."
    assert client.post(base + "/messages", json={"content": f"pitch: {original}"}).is_success
    assert client.get(base).json()["language"] == "fr"
    first = client.get(base + "/document").json()
    assert first["sections"]
    assert "### Champs" in first["markdown"]
    assert f"Résumé du pitch\u00a0: {original}" in first["markdown"]

    revised = "Keep `objective: raw` and | Options: verbatim."
    assert client.patch(base + f"/stages/{STAGE}/fields/pitch_summary", json={"value": revised}).is_success
    versions = client.get(base + f"/stages/{STAGE}/documents").json()
    assert versions[0] == first
    latest = versions[-1]
    assert f"Résumé du pitch\u00a0: {revised}" in latest["markdown"]
    diff = client.get(base + f"/stages/{STAGE}/documents/diff?from_version=1&to_version=2").json()["diff"]
    assert f"-- Résumé du pitch\u00a0: {original}" in diff
    assert f"+- Résumé du pitch\u00a0: {revised}" in diff
    exported = client.get(base + "/export/markdown").json()["markdown"]
    assert latest["markdown"].strip() in exported
    with zipfile.ZipFile(io.BytesIO(client.get(base + "/export/archive").content)) as archive:
        assert archive.read(f"stages/{STAGE}.md").decode() == latest["markdown"]
    assert client.get(base + "/export/json").json()["payload"]["documents"] == versions

    assert client.post(
        base + "/messages",
        json={"content": "pitch: This is a tool for making quotes."},
    ).is_success
    assert client.get(base).json()["language"] == "en"
    earlier = client.get(base + f"/stages/{STAGE}/documents").json()[0]
    assert earlier["id"] == first["id"]
    assert f"Pitch summary: {original}" in earlier["markdown"]


def test_legacy_document_without_snapshot_stays_readable(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    assert isinstance(client.app, FastAPI)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    assert client.post(base + "/messages", json={"content": "pitch: Nous faisons des devis."}).is_success
    stored = "# Stage Deliverable\n\n- pitch_summary: Historical document."
    with client.app.state.session_factory() as db:
        row = db.query(DocumentRecord).filter_by(session_id=sid).one()
        row.markdown = stored
        row.risks_payload = []
        db.commit()

    legacy = client.get(base + "/document").json()
    assert legacy["sections"] is None
    assert legacy["markdown"] == stored
    assert stored in client.get(base + "/export/markdown").json()["markdown"]

    assert client.patch(base + f"/stages/{STAGE}/fields/pitch_summary", json={"value": "Revised"}).is_success
    diff = client.get(base + f"/stages/{STAGE}/documents/diff?from_version=1&to_version=2").json()["diff"]
    assert "-- pitch_summary: Historical document." in diff
    assert "+- Pitch summary: Revised" in diff


def test_exports_write_the_version_the_session_read_names_whatever_their_dates(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    assert isinstance(client.app, FastAPI)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    assert client.post(base + "/messages", json={"content": PITCH}).status_code == 200
    assert client.post(base + f"/stages/{STAGE}/reopen").status_code == 200
    edited = client.patch(base + f"/stages/{STAGE}", json={"fields": {"pitch_summary": "A revised pitch"}})
    assert edited.status_code == 200, edited.json()
    assert client.get(base).json()["document_versions"][STAGE] == 2
    # The clock moved back between the two versions: the latest is dated before the first.
    with client.app.state.session_factory() as db:
        for record in db.query(DocumentRecord).filter(DocumentRecord.session_id == sid):
            record.created_at = datetime(2026, 1, 3 - record.version, tzinfo=UTC)
        db.commit()
    markdown = client.get(base + "/export/markdown").json()["markdown"]
    assert "A revised pitch" in markdown
    with zipfile.ZipFile(io.BytesIO(client.get(base + "/export/archive").content)) as archive:
        assert "A revised pitch" in archive.read(f"stages/{STAGE}.md").decode()


def test_exports_mark_a_stage_a_reopening_left_stale(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    assert client.post(base + "/messages", json={"content": PITCH}).status_code == 200
    assert (
        client.post(base + "/messages", json={"content": "problem: Teams need framing."}).status_code == 200
    )
    assert client.post(base + f"/stages/{STAGE}/reopen").json()["stage_states"]["stage_1_problem_framing"][
        "stale"
    ]
    markdown = client.get(base + "/export/markdown").json()["markdown"]
    # The pitch holds; the problem framing written on the old pitch is marked, not shown as current.
    pitch, _, framing = markdown.partition("## Stage 1 - Problem framing (to review)")
    assert framing.lstrip().startswith("> To review: ")
    assert "(to review)" not in pitch
    assert "> To review: " not in pitch
    with zipfile.ZipFile(io.BytesIO(client.get(base + "/export/archive").content)) as archive:
        assert archive.read("stages/stage_1_problem_framing.md").decode().startswith("> To review: ")
        assert not archive.read(f"stages/{STAGE}.md").decode().startswith("> To review: ")


def test_an_archive_built_while_a_stage_is_reopened_agrees_with_itself(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    assert client.post(base + "/messages", json={"content": PITCH}).status_code == 200
    assert (
        client.post(base + "/messages", json={"content": "problem: Teams need framing."}).status_code == 200
    )
    # The pitch is reopened, and its document rewritten, right after the export first reads the
    # session: any later reading sees the framing stale, the pitch current and a newer pitch.
    read_session = SessionService.get_session
    read_state = SessionRepository.to_state
    list_documents = DocumentRepository.list_all
    reopened = False

    def first_read(self: SessionService, session_id: str) -> SessionOverview:
        nonlocal reopened
        overview = read_session(self, session_id)
        reopened = True
        return overview

    def state_read(record: SessionRecord) -> BrainstormSessionState:
        state = read_state(record)
        if reopened:
            state.stage_states[Stage.STAGE_1_PROBLEM_FRAMING.value].stale = True
            record.current_stage = STAGE
        return state

    def documents_read(self: DocumentRepository, session_id: str) -> list[StoredDocument]:
        documents = list_documents(self, session_id)
        if not reopened:
            return documents
        pitch = next(item for item in documents if item.stage.value == STAGE)
        return [*documents, pitch.model_copy(update={"version": 99, "markdown": "# Rewritten pitch"})]

    monkeypatch.setattr(SessionService, "get_session", first_read)
    monkeypatch.setattr(SessionRepository, "to_state", staticmethod(state_read))
    monkeypatch.setattr(DocumentRepository, "list_all", documents_read)
    with zipfile.ZipFile(io.BytesIO(client.get(base + "/export/archive").content)) as archive:
        framing = archive.read("framing.md").decode()
        stage = archive.read("stages/stage_1_problem_framing.md").decode()
        pitch = archive.read(f"stages/{STAGE}.md").decode()
    assert "(to review)" not in framing
    assert not stage.startswith("> To review: ")
    assert "- Current stage: Stage 1 - Problem framing" in framing
    assert "Rewritten pitch" not in framing + pitch


def test_an_archive_built_while_a_turn_is_stored_holds_the_session_before_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for(tmp_path)
    app = client.app
    assert isinstance(app, FastAPI)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    before = client.get(base).json()
    messages = len(client.get(base + "/messages").json()["items"])
    read_session = SessionService.read_session
    read_overview = SessionService.get_session
    stored = False

    def store_a_turn(service: SessionService) -> None:
        nonlocal stored
        if stored:
            return
        stored = True
        # The pitch turn, stored by another request right after the export read the session.
        with app.state.session_factory() as db:
            other = SessionService(
                db_session=db,
                settings=app.state.settings,
                owner_id=service.owner_id,
                lock_manager=service.lock_manager,
            )
            asyncio.run(other.aprocess_user_message(session_id=sid, content=PITCH))

    def snapshot_read(self: SessionService, session_id: str) -> tuple[SessionOverview, int]:
        read = read_session(self, session_id)
        store_a_turn(self)
        return read

    def overview_read(self: SessionService, session_id: str) -> SessionOverview:
        overview = read_overview(self, session_id)
        store_a_turn(self)
        return overview

    monkeypatch.setattr(SessionService, "read_session", snapshot_read)
    monkeypatch.setattr(SessionService, "get_session", overview_read)
    with zipfile.ZipFile(io.BytesIO(client.get(base + "/export/archive").content)) as archive:
        framing = archive.read("framing.md").decode()
        names = archive.namelist()
    monkeypatch.undo()
    assert stored
    assert len(client.get(base + "/messages").json()["items"]) > messages
    # Every part of the archive is the session as it was read: the turn stored after is in none.
    assert f"- Messages: {messages}\n" in framing
    assert f"- Open questions: {len(before['open_questions'])}\n" in framing
    assert names == ["framing.md", *[f"stages/{stage}.md" for stage in before["document_versions"]]]


@pytest.mark.parametrize("path", ["/export/archive", "/export/markdown"])
def test_an_export_of_a_session_written_during_every_reading_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    client = client_for(tmp_path)
    app = client.app
    assert isinstance(app, FastAPI)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    assert client.post(f"/api/v1/sessions/{sid}/messages", json={"content": PITCH}).status_code == 200
    read_versions = DocumentRepository.latest_versions
    writes = 0

    def written_meanwhile(self: DocumentRepository, session_id: str) -> dict[str, int]:
        nonlocal writes
        writes += 1
        # Another request stores something while this reading runs.
        with app.state.session_factory() as db:
            record = db.get(SessionRecord, session_id)
            assert record is not None
            record.updated_at = datetime.now(UTC) + timedelta(seconds=writes)
            db.commit()
        return read_versions(self, session_id)

    monkeypatch.setattr(DocumentRepository, "latest_versions", written_meanwhile)
    response = client.get(f"/api/v1/sessions/{sid}{path}")
    # What was read may mix two states: the export is refused rather than written from them.
    assert response.status_code == 409
    assert writes >= 3


def test_reading_a_session_reads_none_of_its_messages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    assert client.post(f"/api/v1/sessions/{sid}/messages", json={"content": PITCH}).status_code == 200

    def unread(_repository: MessageRepository, session_id: str) -> None:
        raise AssertionError(session_id)

    # The workspace asks for the messages on their own: the session read leaves them out.
    monkeypatch.setattr(MessageRepository, "list_for_session", unread)
    monkeypatch.setattr(MessageRepository, "count_for_session", unread)
    assert client.get(f"/api/v1/sessions/{sid}").status_code == 200


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("patch", "", {"title": "Hijacked"}),
        ("delete", "", None),
        ("post", "/turns", {"content": "hello"}),
        ("post", f"/stages/{STAGE}/reopen", None),
        ("patch", f"/stages/{STAGE}", {"fields": {}}),
        ("patch", f"/stages/{STAGE}/fields/pitch_summary", {"value": "bad"}),
        ("post", "/comments", {"stage": STAGE, "section": "Facts", "body": "bad"}),
        ("post", "/review", {"stage": STAGE, "action": "approve", "requested_at": "2026-01-01T00:00:00Z"}),
        ("get", f"/stages/{STAGE}/documents", None),
        ("get", f"/stages/{STAGE}/documents/diff?from_version=1&to_version=2", None),
        ("get", "/export/slice_specs", None),
        ("get", "/export/backlog_json", None),
        ("get", "/export/archive", None),
        ("get", "/research", None),
        ("post", "/research", None),
        ("patch", "/research/unknown/selection", {"selected_ids": []}),
    ],
)
def test_new_endpoints_hide_other_owners(tmp_path: Path, method: str, path: str, body: dict | None) -> None:

    client = client_for(tmp_path)
    app = client.app
    assert isinstance(app, FastAPI)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    with app.state.session_factory() as db:
        user = UserService(db).create(
            email="other@example.com",
            display_name="Other",
            password="strong-password",  # ruff: ignore[hardcoded-password-argument]  # pragma: allowlist secret
        )
        db.commit()
        other_id = user.id

    def other_service() -> Iterator[SessionService]:
        with app.state.session_factory() as db:
            yield SessionService(db_session=db, settings=app.state.settings, owner_id=other_id)

    app.dependency_overrides[get_session_service] = other_service
    assert client.request(method, f"/api/v1/sessions/{sid}{path}", json=body).status_code == 404
    assert client.get("/api/v1/sessions").json()["items"] == []


def test_every_change_answers_with_the_stored_document_versions(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    assert isinstance(client.app, FastAPI)
    client.app.state.settings.require_human_validation_for_transitions = True
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    assert client.post(base + "/messages", json={"content": PITCH}).json()["requires_human_review"]
    stored = client.get(base).json()["document_versions"]
    assert stored == {STAGE: 1}
    # The client compares the document on screen with these versions after every change.
    assert client.patch(base, json={"title": "Renamed"}).json()["document_versions"] == stored
    comment = {"stage": STAGE, "section": "Facts", "body": "Name the teams."}
    assert client.post(base + "/comments", json=comment).json()["document_versions"] == stored
    shown = client.get(base).json()["pending_human_review"]["requested_at"]
    reviewed = client.post(base + "/review", json={"stage": STAGE, "action": "reject", "requested_at": shown})
    assert reviewed.json()["document_versions"] == stored
    assert client.delete(base).status_code == 204


@pytest.mark.parametrize("action", ["approve", "reject", "request_changes"])
def test_explicit_reviews_persist_action_and_note(tmp_path: Path, action: str) -> None:
    client = client_for(tmp_path)
    assert isinstance(client.app, FastAPI)
    client.app.state.settings.require_human_validation_for_transitions = True
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    assert client.post(base + "/messages", json={"content": PITCH}).json()["requires_human_review"]
    assert client.post(base + "/turns", json={"content": "continue"}).status_code == 409
    shown = client.get(base).json()["pending_human_review"]["requested_at"]
    other_stage = {"stage": "stage_1_problem_framing", "action": action, "requested_at": shown}
    assert client.post(base + "/review", json=other_stage).status_code == 409
    decision = {"stage": STAGE, "action": action, "note": "Review feedback", "requested_at": shown}
    result = client.post(base + "/review", json=decision)
    assert result.status_code == 200
    assert result.json()["pending_human_review"] is None
    assert result.json()["comments"][-1]["body"] == "Review feedback"
    assert (result.json()["current_stage"] != STAGE) == (action == "approve")
    stored = client.get(base + "/reviews").json()["items"][-1]
    assert (
        stored["decision"]
        == {"approve": "approved", "reject": "rejected", "request_changes": "request_changes"}[action]
    )


def _document_items(sections: list[dict[str, Any]], kind: str) -> Iterator[dict[str, Any]]:
    """Find items by their section kind in a versioned API document.

    Args:
        sections (list[dict[str, Any]]): Sections from the API.
        kind (str): Section kind to inspect.

    Yields:
        dict[str, Any]: A document item of a matching section.
    """
    for section in sections:
        if section["kind"] == kind:
            yield from section["items"]
        yield from _document_items(section["children"], kind)


def test_direct_edit_rechecks_gate_questions(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    client.post(base + "/messages", json={"content": "pitch: Framing service"})
    before = client.get(base).json()["stage_states"][STAGE]
    assert not before["stage_is_clear_enough"]
    assert {q["field"] for q in before["open_questions"]} == {"pitch_summary"}
    document = client.get(base + "/document").json()
    assert "- What is clear: Framing service" in {
        item["markdown"] for item in _document_items(document["sections"], "fields")
    }
    result = client.patch(
        base + f"/stages/{STAGE}",
        json={
            "fields": {
                "pitch_summary": "A project framing service for teams.",
                "clear_points": ["Guided framing"],
                "ambiguities": ["Audience"],
                "missing_information": ["Adoption target"],
            },
        },
    )
    assert result.status_code == 200
    edited = result.json()["stage_states"][STAGE]
    assert edited["stage_is_clear_enough"]
    assert client.patch(base + f"/stages/{STAGE}", json={"items": {"open_questions": []}}).status_code == 409
    assert all(check["passed"] for check in edited["readiness"])
    assert not any(question["id"].startswith("gate:") for question in edited["open_questions"])
    assert edited["extracted_fields"]["ambiguities"] == ["Audience"]
    document = client.get(base + "/document").json()
    assert "- Ambiguities: Audience" in {
        item["markdown"] for item in _document_items(document["sections"], "fields")
    }


def test_an_edit_that_fills_an_empty_field_answers_it_as_a_turn_would(tmp_path: Path) -> None:
    """A field written by hand is no longer asked or missing, and a fact states its value."""
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    client.post(base + "/messages", json={"content": PITCH})
    client.post(base + "/messages", json={"content": "problem: Teams need guidance."})
    before = client.get(base).json()["stage_states"][FRAMING]
    assert [item for item in before["open_questions"] if item["field"] == "users_actors"]
    assert "Required field `users_actors` is still missing." in before["uncertainties"]

    edited = client.patch(base + f"/stages/{FRAMING}", json={"fields": {"users_actors": ["Product teams"]}})

    assert edited.status_code == 200
    stage = edited.json()["stage_states"][FRAMING]
    assert not [item for item in stage["open_questions"] if item["field"] == "users_actors"]
    assert "Required field `users_actors` is still missing." not in stage["uncertainties"]
    assert "Required field `constraints` is still missing." in stage["uncertainties"]
    assert ("users_actors", "users_actors: Product teams") in {
        (item["field"], item["statement"]) for item in stage["facts"]
    }
    document = client.get(base + "/document").json()
    assert FIELD_QUESTIONS["users_actors"].question[Language.EN] not in {
        item["question"] for item in _document_items(document["sections"], "open_questions")
    }


def test_edit_rebuilds_pending_review(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    assert isinstance(client.app, FastAPI)
    client.app.state.settings.require_human_validation_for_transitions = True
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    shown = client.post(base + "/messages", json={"content": PITCH})
    reviewed = client.get(base).json()["pending_human_review"]["requested_at"]
    assert shown.json()["requires_human_review"]
    edited = client.patch(
        base + f"/stages/{STAGE}/fields/pitch_summary",
        json={"value": "Updated project framing service for teams"},
    )
    pending = edited.json()["pending_human_review"]
    assert pending is not None
    # Approving what was shown before the edit would validate a document nobody reviewed.
    stale = client.post(
        base + "/review",
        json={"stage": STAGE, "action": "approve", "requested_at": reviewed},
    )
    assert stale.status_code == 409
    assert (
        stale.json()["detail"]
        == "The stage changed since this review was shown. Read it again before deciding."
    )
    current = {"stage": STAGE, "action": "approve", "requested_at": pending["requested_at"]}
    assert client.post(base + "/review", json=current).status_code == 200


def test_identical_edit_preserves_partial_coverage(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    assert isinstance(client.app, FastAPI)
    client.app.state.settings.require_human_validation_for_transitions = True
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    client.post(base + "/messages", json={"content": PITCH})
    with client.app.state.session_factory() as db:
        repository = SessionRepository(db)
        state = repository.to_state(repository.require(sid))
        stage = state.stage_states[STAGE]
        original = stage.extracted_fields.get("pitch_summary")
        stage.partial_fields["pitch_summary"] = PartialCoverage(detail="Audience remains vague.")
        repository.save_state(sid, state)
        db.commit()
    result = client.patch(base + f"/stages/{STAGE}/fields/pitch_summary", json={"value": original}).json()
    assert result["stage_states"][STAGE]["coverage"]["pitch_summary"] == "partial"
    assert result["pending_human_review"] is None
    expected = {"pitch_summary": {"status": "partial", "detail": "Audience remains vague.", "language": None}}
    assert client.get(base).json()["stage_states"][STAGE]["partial_fields"] == expected
    export = client.get(base + "/export/json").json()["payload"]["session"]
    assert export["stage_states"][STAGE]["partial_fields"] == expected


def _set_ready(client: TestClient, sid: str, *, ready: bool) -> None:
    assert isinstance(client.app, FastAPI)
    with client.app.state.session_factory() as db:
        repository = SessionRepository(db)
        state = repository.to_state(repository.require(sid))
        state.stage_states[Stage.STAGE_7_DELIVERY_SLICING].stage_is_clear_enough = ready
        repository.save_state(sid, state)
        db.commit()


def _set_partial(client: TestClient, sid: str, partial_fields: dict[str, PartialCoverage]) -> None:
    assert isinstance(client.app, FastAPI)
    with client.app.state.session_factory() as db:
        repository = SessionRepository(db)
        state = repository.to_state(repository.require(sid))
        state.stage_states[Stage.STAGE_7_DELIVERY_SLICING].partial_fields = partial_fields
        repository.save_state(sid, state)
        db.commit()


def _archive(client: TestClient, sid: str) -> dict[str, str]:
    response = client.get(f"/api/v1/sessions/{sid}/export/archive")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        return {name: archive.read(name).decode() for name in archive.namelist()}


def test_archive_holds_the_latest_document_of_every_visited_stage(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    assert set(_archive(client, sid)) == {"framing.md"}
    assert client.post(base + "/messages", json={"content": PITCH}).status_code == 200
    assert client.post(base + f"/stages/{STAGE}/reopen").status_code == 200
    edit = client.patch(base + f"/stages/{STAGE}/fields/pitch_summary", json={"value": "Projet révisé"})
    assert edit.status_code == 200
    files = _archive(client, sid)
    latest = client.get(base + f"/stages/{STAGE}/documents").json()[-1]
    assert latest["version"] == 2
    assert set(files) == {"framing.md", f"stages/{STAGE}.md"}
    # The stored document, read in the session language with labels for people.
    assert files[f"stages/{STAGE}.md"] == latest["markdown"]
    assert "- Pitch summary: Projet révisé" in files[f"stages/{STAGE}.md"]
    assert "pitch_summary" not in files[f"stages/{STAGE}.md"]
    assert files["framing.md"] == client.get(base + "/export/markdown").json()["markdown"]


@pytest.mark.parametrize("language", ["en", "fr"])
def test_delivery_exports_use_domain_plan_and_reject_stale_or_invalid(tmp_path: Path, language: str) -> None:
    client = client_for(tmp_path)
    assert isinstance(client.app, FastAPI)
    sid = client.post("/api/v1/sessions", json={"language": language}).json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    with client.app.state.session_factory() as db:
        repository = SessionRepository(db)
        state = repository.to_state(repository.require(sid))
        for stage, fields in {
            "stage_2_user_story_mapping": {"capabilities": ["Reporting"]},
            "stage_3_event_storming": {"event_storming_relevant": False},
            "stage_6_backlog_synthesis": {
                "mvp_user_stories": [{"id": "story", "statement": "Export reports"}],
                "cross_cutting_work": [{"id": "health", "statement": "Expose service health"}],
            },
            "stage_7_delivery_slicing": {
                "slices": [
                    {
                        "id": "slice-0",
                        "goal": "Walking skeleton",
                        "backlog_item_ids": ["health"],
                        "provided_contracts": [{"id": "api", "specification": "GET /reports"}],
                        "integration_scenarios": [
                            {"given": "Running", "when": "Health requested", "then": "Ready"},
                        ],
                    },
                    {
                        "id": "reports",
                        "goal": "Export reports",
                        "owned_domain": ["Reporting"],
                        "backlog_item_ids": ["story"],
                        "consumed_contracts": ["api"],
                        "integration_scenarios": [
                            {"ears": "WHEN export requested THE SYSTEM SHALL return CSV"},
                        ],
                    },
                ],
            },
        }.items():
            state.stage_states[stage] = StageState.model_validate({
                "stage": stage,
                "extracted_fields": fields,
                "stage_is_clear_enough": stage == "stage_7_delivery_slicing",
            })
        state.current_stage = Stage.STAGE_7_DELIVERY_SLICING
        repository.save_state(sid, state)
        db.commit()
    specs = client.get(base + "/export/slice_specs").json()
    assert set(specs["specs"]) == {"slice-0.md", "reports.md"}
    # The slice sheets read in the session language, as the stage documents do.
    sheet = specs["specs"]["reports.md"]
    if language == "fr":
        assert "## Lot reports" in sheet
        assert "### Objectif\n\nExport reports" in sheet
        assert "### Dépendances effectives\n\nslice-0" in sheet
        assert "### Vague\n\n1" in sheet
        assert "Effective dependencies" not in sheet
    else:
        assert "### Effective dependencies\n\nslice-0" in sheet
    backlog = client.get(base + "/export/backlog_json").json()
    assert backlog["waves"] == [["slice-0"], ["reports"]]
    assert backlog["slices"][1]["dependencies"] == ["slice-0"]
    assert backlog["backlog"]["mvp_user_stories"][0]["id"] == "story"
    files = _archive(client, sid)
    assert set(files) == {
        "framing.md",
        "delivery/slices/slice-0.md",
        "delivery/slices/reports.md",
        "delivery/backlog.json",
    }
    assert files["delivery/slices/reports.md"] == specs["specs"]["reports.md"]
    assert json.loads(files["delivery/backlog.json"]) == backlog
    _set_partial(client, sid, {"slices": PartialCoverage(status=PartialStatus.PROPOSED)})
    # A proposed plan is not exported before the user confirms it.
    assert client.get(base + "/export/slice_specs").status_code == 409
    assert client.get(base + "/export/backlog_json").status_code == 409
    assert set(_archive(client, sid)) == {"framing.md"}
    _set_partial(client, sid, {})
    # A plan whose stage gate still fails is not a delivery plan yet.
    _set_ready(client, sid, ready=False)
    assert client.get(base + "/export/slice_specs").status_code == 409
    assert client.get(base + "/export/backlog_json").status_code == 409
    _set_ready(client, sid, ready=True)
    assert client.get(base + "/export/slice_specs").status_code == 200
    assert (
        client.patch(base + "/stages/stage_7_delivery_slicing", json={"fields": {"slices": []}}).status_code
        == 200
    )
    assert client.get(base + "/export/slice_specs").status_code == 409
    assert client.post(base + "/stages/stage_6_backlog_synthesis/reopen").status_code == 200
    assert client.get(base + "/export/backlog_json").status_code == 409


def test_stage_opening_streams_one_assistant_turn_without_user_message(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    opening = base + "/stages/stage_1_problem_framing/opening"
    assert client.post(base + f"/stages/{STAGE}/opening").status_code == 409
    assert client.post(opening).status_code == 409
    assert client.post(base + "/messages", json={"content": PITCH}).status_code == 200
    before = client.get(base + "/messages").json()["items"]

    response = client.post(opening)

    assert response.status_code == 200
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
    assert events[0]["type"] == "turn.started"
    assert events[-1]["type"] == "turn.completed"
    assert events[-1]["output"]["processed_stage"] == "stage_1_problem_framing"
    assert events[-1]["output"]["current_stage"] == "stage_1_problem_framing"
    added = client.get(base + "/messages").json()["items"][len(before) :]
    assert [(item["role"], item["stage"]) for item in added] == [("assistant", "stage_1_problem_framing")]
    assert len(client.get(base + "/documents").json()["items"]) == 2
    # One opening per stage; the conversation then continues as usual.
    assert client.post(opening).status_code == 409
    assert client.post(base + "/messages", json={"content": "problem: slow framing"}).status_code == 200


@pytest.mark.parametrize(
    "said",
    [PROPOSAL_QUESTION.question[Language.EN], PROPOSAL_QUESTION.options[Language.EN][0]],
    ids=["question", "confirmation"],
)
def test_a_turn_that_says_nothing_on_a_stage_nobody_worked_on_opens_it(tmp_path: Path, said: str) -> None:
    client = client_for(tmp_path)
    opened, quiet = (client.post("/api/v1/sessions").json()["session_id"] for _ in range(2))
    for sid in (opened, quiet):
        assert client.post(f"/api/v1/sessions/{sid}/messages", json={"content": PITCH}).status_code == 200
    assert client.post(f"/api/v1/sessions/{opened}/stages/stage_1_problem_framing/opening").status_code == 200
    before = client.get(f"/api/v1/sessions/{quiet}/messages").json()["items"]

    assert client.post(f"/api/v1/sessions/{quiet}/turns", json={"content": said}).status_code == 200

    # In the workspace, the stage opens as its opening would, and the message is kept.
    stages = [
        client.get(f"/api/v1/sessions/{sid}").json()["stage_states"]["stage_1_problem_framing"]
        for sid in (opened, quiet)
    ]
    for key in ("extracted_fields", "partial_fields", "summary"):
        assert stages[0][key] == stages[1][key]
    added = client.get(f"/api/v1/sessions/{quiet}/messages").json()["items"][len(before) :]
    assert [(item["role"], item["content"]) for item in added] == [
        ("user", said),
        ("assistant", stages[1]["assistant_message"]),
    ]


def test_a_streamed_message_that_says_nothing_beside_a_comment_is_analysed_with_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    assert client.post(base + "/messages", json={"content": PITCH}).status_code == 200
    client.post(base + "/comments", json={"stage": STAGE, "section": "Facts", "body": "Only Sales use it"})
    client.post(base + "/comments", json={"stage": STAGE, "section": "Facts", "body": "Missing:\n- Region"})
    payloads: list[dict[str, object]] = []
    invoke = SessionTurns._invoke_graph

    async def spy(self: SessionTurns, payload: dict[str, object]) -> dict[str, object]:
        payloads.append(payload)
        return await invoke(self, payload)

    monkeypatch.setattr(SessionTurns, "_invoke_graph", spy)

    said = PROPOSAL_QUESTION.options[Language.EN][0]
    assert client.post(base + "/turns", json={"content": said}).status_code == 200

    # The comment says something: the turn is analysed with it rather than opening the stage.
    assert [(item["opening"], item["typed_text"]) for item in payloads] == [(False, said)]
    # Each comment stays a separate block, so a label in one does not absorb the next.
    assert payloads[0]["comment_text"] == "Only Sales use it\n\nMissing:\n- Region"


@pytest.mark.parametrize(
    "said",
    [PROPOSAL_QUESTION.question[Language.EN], PROPOSAL_QUESTION.options[Language.EN][0]],
    ids=["question", "confirmation"],
)
def test_a_legacy_message_that_says_nothing_never_opens_a_stage(tmp_path: Path, said: str) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    assert client.post(base + "/messages", json={"content": PITCH}).status_code == 200

    assert client.post(base + "/messages", json={"content": said}).status_code == 200

    stage = client.get(base).json()["stage_states"]["stage_1_problem_framing"]
    # Nothing was said and nothing opened the stage: no summary of it, no field, no proposal.
    assert not stage["summary"]
    assert not any(stage["extracted_fields"].values())
    assert stage["partial_fields"] == {}


def test_stage_opening_is_refused_while_a_review_is_pending(tmp_path: Path) -> None:
    client = TestClient(
        create_app(
            Settings(
                database_url=f"sqlite+pysqlite:///{tmp_path / 'review.db'}",
                llm_mode=LLMMode.FAKE,
                redis_url="redis://localhost:6399/0",
                require_human_validation_for_transitions=True,
            ),
        ),
    )
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    assert client.post(base + "/messages", json={"content": PITCH}).status_code == 200
    opening = base + "/stages/stage_1_problem_framing/opening"
    assert client.post(opening).status_code == 409
    shown = client.get(base).json()["pending_human_review"]["requested_at"]
    client.post(base + "/review", json={"stage": STAGE, "action": "approve", "requested_at": shown})
    assert client.post(opening).status_code == 200


def test_new_session_welcomes_in_the_interface_language(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    created = client.post("/api/v1/sessions", json={"language": "fr"})
    assert created.json()["message"].startswith("Présentez votre projet")
    sid = created.json()["session_id"]
    messages = client.get(f"/api/v1/sessions/{sid}/messages").json()["items"]
    assert messages[0]["content"] == created.json()["message"]
    # A first message in no clear language follows the interface instead of English.
    client.post(f"/api/v1/sessions/{sid}/messages", json={"content": "pitch: SaaS B2B"})
    questions = client.get(f"/api/v1/sessions/{sid}").json()["stage_states"][STAGE]["open_questions"]
    assert RULE_QUESTIONS["specific_pitch"].question[Language.FR] in {item["question"] for item in questions}
    english = client.post("/api/v1/sessions").json()["message"]
    assert english.startswith("Describe your project")


def _open_questions(client: TestClient, sid: str) -> list[dict[str, object]]:
    session = client.get(f"/api/v1/sessions/{sid}").json()
    return session["stage_states"][session["current_stage"]]["open_questions"]


def _answer(question: dict[str, object], option: str) -> dict[str, object]:
    return {"question_id": question["id"], "question": question["question"], "option": option}


def _start_framing_in_french(client: TestClient, base: str) -> None:
    """Give stage 1 a French problem statement and leave its other fields open.

    Args:
        client (TestClient): Client of the fake-mode API.
        base (str): Session URL.
    """
    client.post(base + "/messages", json={"content": "pitch: Un outil de cadrage pour aider les équipes."})
    client.post(
        base + "/messages",
        json={"content": "problem: Nos équipes ont du mal à cadrer leurs projets."},
    )


def test_chosen_answers_drive_a_turn_without_typed_text(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions", json={"language": "fr"}).json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    _start_framing_in_french(client, base)
    first, second, *_ = _open_questions(client, sid)
    assert first["options"] == list(DEFAULT_OPTIONS[Language.FR])

    suggest = SUGGEST_OPTION[Language.FR]
    response = client.post(
        base + "/messages",
        json={"answers": [_answer(first, suggest), _answer(second, suggest)]},
    )
    assert response.status_code == 200
    # Each help request names the question it is about, by its field.
    shown = client.get(base + "/messages").json()["items"][-2]
    assert shown["content"] == f"{suggest}: {first['field']}\n{suggest}: {second['field']}"
    helped = {item["question"]: item for item in _open_questions(client, sid)}
    assert helped[first["question"]]["options"] == [
        "Réponse proposée 1",
        "Réponse proposée 2",
        "Réponse proposée 3",
        SIMPLER_OPTION[Language.FR],
    ]
    assert helped[first["question"]]["recommended_option"] is None
    session = client.get(base).json()
    assert len(session["stage_states"][FRAMING]["question_help"]) == 2

    candidate = helped[first["question"]]
    client.post(base + "/messages", json={"answers": [_answer(candidate, "Réponse proposée 2")]})
    stage = client.get(base).json()["stage_states"][FRAMING]
    # The fake model fills no field: the suggested answer chosen fills the field of its question.
    assert [(item["question"], item["answer"]) for item in stage["clarifications"]] == [
        (first["question"], "Réponse proposée 2"),
    ]
    assert "Réponse proposée 2" in str(stage["extracted_fields"][str(first["field"])])
    # The field is answered: nothing asks for it again or calls it missing, and a fact states it.
    assert all(item["field"] != first["field"] for item in stage["open_questions"])
    assert not [note for note in stage["uncertainties"] if f"`{first['field']}`" in note]
    assert any(
        fact["field"] == first["field"] and "Réponse proposée 2" in fact["statement"]
        for fact in stage["facts"]
    )


def test_the_last_answer_chosen_for_a_question_is_the_one_kept(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions", json={"language": "fr"}).json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    client.post(base + "/messages", json={"content": "pitch: SaaS B2B"})
    first, *_ = _open_questions(client, sid)
    changed = [_answer(first, SUGGEST_OPTION[Language.FR]), _answer(first, SIMPLER_OPTION[Language.FR])]
    assert client.post(base + "/messages", json={"answers": changed}).status_code == 200
    shown = client.get(base + "/messages").json()["items"][-2]
    assert shown["content"] == f"{SIMPLER_OPTION[Language.FR]}: {first['field']}"


def _events(response: Response) -> list[dict[str, Any]]:
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]


def test_a_streamed_turn_stores_the_user_message_under_the_announced_turn_id(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    events = _events(client.post(base + "/turns", json={"content": "pitch: SaaS B2B"}))
    assert events[-1]["type"] == "turn.completed"
    stored = client.get(base + "/messages").json()["items"]
    # The client recognises its own turn after a cut stream, even if another tab posted.
    assert stored[-2]["id"] == events[0]["turn_id"]


def test_a_streamed_turn_on_closed_questions_says_to_read_them_again(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    gone = {"question_id": "gone", "question": "Gone?", "option": SUGGEST_OPTION[Language.EN]}
    events = _events(client.post(f"/api/v1/sessions/{sid}/turns", json={"answers": [gone]}))
    assert events[-1] == {
        "type": "error",
        "code": "conflict",
        "reason": "questions_closed",
        "message": "These questions are no longer open. Read the latest questions before answering.",
    }


def test_a_turn_that_only_asks_for_help_leaves_the_comments_for_the_next_analysis(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions", json={"language": "fr"}).json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    client.post(base + "/messages", json={"content": "pitch: SaaS B2B"})
    client.post(base + "/comments", json={"stage": STAGE, "section": "Facts", "body": "Check adoption"})
    first, *_ = _open_questions(client, sid)
    client.post(base + "/messages", json={"answers": [_answer(first, SUGGEST_OPTION[Language.FR])]})
    assert not client.get(base).json()["comments"][0]["consumed"]
    client.post(base + "/messages", json={"content": "Les équipes de vente"})
    assert client.get(base).json()["comments"][0]["consumed"]


def test_a_click_turn_hands_the_comments_it_consumes_to_the_analysis(
    tmp_path: Path,
    mocker: MockerFixture,
) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions", json={"language": "fr"}).json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    client.post(base + "/messages", json={"content": "pitch: SaaS B2B"})
    client.post(base + "/comments", json={"stage": STAGE, "section": "Facts", "body": "Check adoption"})
    first, *_ = _open_questions(client, sid)
    client.post(base + "/messages", json={"answers": [_answer(first, SUGGEST_OPTION[Language.FR])]})
    helped = next(item for item in _open_questions(client, sid) if item["id"] == first["id"])
    graph = mocker.spy(SessionTurns, "_invoke_graph")

    client.post(base + "/messages", json={"answers": [_answer(helped, "Réponse proposée 1")]})

    assert graph.call_args.args[1]["comment_text"] == "Check adoption"
    assert client.get(base).json()["comments"][0]["consumed"]


def test_a_turn_needs_text_or_a_question_still_open(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    assert client.post(base + "/turns", json={"content": " "}).status_code == 422
    gone = {"question_id": "gone", "question": "Gone?", "option": SUGGEST_OPTION[Language.EN]}
    assert client.post(base + "/messages", json={"answers": [gone]}).status_code == 409
    assert client.get(base + "/messages").json()["items"][-1]["role"] == "assistant"


def test_the_review_notice_speaks_the_session_language(tmp_path: Path) -> None:
    client = TestClient(
        create_app(
            Settings(
                database_url=f"sqlite+pysqlite:///{tmp_path / 'review.db'}",
                llm_mode=LLMMode.FAKE,
                redis_url="redis://localhost:6399/0",
                require_human_validation_for_transitions=True,
            ),
        ),
    )
    sid = client.post("/api/v1/sessions", json={"language": "fr"}).json()["session_id"]
    output = client.post(
        f"/api/v1/sessions/{sid}/messages",
        json={
            "content": "pitch: Un outil pour aider les équipes à cadrer leurs projets.\n"
            "clear: Un parcours par étapes\nambiguities: Le public visé\n"
            "missing: L'objectif d'adoption",
        },
    ).json()
    assert output["requires_human_review"]
    assert output["assistant_message"].endswith(HUMAN_VALIDATION[Language.FR])


def test_legacy_pitch_analysis_questions_are_retired_for_existing_sessions(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    client.post(base + "/messages", json={"content": "pitch: SaaS B2B"})
    obsolete = OpenQuestionItem(question="Which parts are clear?", field="clear_points")
    assert isinstance(client.app, FastAPI)
    with client.app.state.session_factory() as db:
        sessions = SessionRepository(db)
        state = sessions.to_state(sessions.require(sid))
        questions = state.stage_states[STAGE].open_questions
        questions.append(obsolete)
        sessions.save_state(sid, state)
        OpenQuestionRepository(db).sync_stage_questions(
            session_id=sid,
            stage=Stage.STAGE_0_PITCH,
            questions=questions,
        )
        db.commit()

    snapshot = client.get(base).json()
    assert {q["field"] for q in snapshot["stage_states"][STAGE]["open_questions"]} == {"pitch_summary"}
    assert obsolete.id not in {q["id"] for q in snapshot["open_questions"]}
    result = client.post(
        base + "/messages",
        json={"answers": [_answer(obsolete.model_dump(), SUGGEST_OPTION[Language.EN])]},
    )
    assert result.status_code == 409


def test_legacy_pitch_overview_rechecks_readiness_and_keeps_review_history(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    assert isinstance(client.app, FastAPI)
    client.app.state.settings.require_human_validation_for_transitions = True
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    review = client.post(base + "/messages", json={"content": PITCH}).json()["pending_review"]
    approved = client.post(
        base + "/review",
        json={"stage": STAGE, "action": "approve", "requested_at": review["requested_at"]},
    )
    assert approved.status_code == 200
    history = client.get(base + "/reviews").json()["items"]

    with client.app.state.session_factory() as db:
        sessions = SessionRepository(db)
        state = sessions.to_state(sessions.require(sid))
        pitch = state.stage_states[STAGE]
        state.transcript = []
        pitch.open_questions = [OpenQuestionItem(question="Which parts are clear?", field="clear_points")]
        pitch.coverage = {}
        pitch.readiness = [
            ReadinessItem(id="field:clear_points", passed=False, message="Required field clear_points"),
            ReadinessItem(id="blocking_questions", passed=False, message="Blocking questions remain open."),
        ]
        pitch.stage_is_clear_enough = False
        pitch.transition_decision_reason = "Blocking questions remain open."
        record = sessions.save_state(sid, state)
        legacy = state.model_dump(mode="json")
        legacy["stage_states"][STAGE].pop("user_pitch", None)
        record.state_payload = legacy
        OpenQuestionRepository(db).sync_stage_questions(
            session_id=sid,
            stage=Stage.STAGE_0_PITCH,
            questions=pitch.open_questions,
        )
        db.commit()

    snapshot = client.get(base).json()
    pitch = snapshot["stage_states"][STAGE]
    assert pitch["open_questions"] == snapshot["open_questions"] == []
    assert pitch["coverage"]["pitch_summary"] == "clear"
    checks = {item["id"]: item["passed"] for item in pitch["readiness"]}
    assert "field:clear_points" not in checks
    assert checks["blocking_questions"]
    assert pitch["stage_is_clear_enough"]
    assert "Blocking questions remain open" not in pitch["transition_decision_reason"]
    assert STAGE in snapshot["completed_stages"]
    assert snapshot["current_stage"] == FRAMING
    assert history
    assert client.get(base + "/reviews").json()["items"] == history


def test_a_direct_edit_keeps_the_help_given_to_questions_still_open(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions", json={"language": "fr"}).json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    _start_framing_in_french(client, base)
    question = next(item for item in _open_questions(client, sid) if item["field"] == "users_actors")
    client.post(base + "/messages", json={"answers": [_answer(question, SUGGEST_OPTION[Language.FR])]})

    edited = client.patch(base + f"/stages/{FRAMING}", json={"fields": {"constraints": ["Le budget"]}})

    assert edited.status_code == 200
    stage = edited.json()["stage_states"][FRAMING]
    helped = next(item for item in stage["open_questions"] if item["question"] == question["question"])
    assert helped["options"][0] == "Réponse proposée 1"
    assert len(stage["question_help"]) == 1


def test_a_help_click_on_a_stage_left_stale_by_a_reopening_keeps_it_stale(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    client.post(base + "/messages", json={"content": PITCH})
    client.post(base + "/messages", json={"content": "problem: Teams need framing."})
    client.post(base + f"/stages/{STAGE}/reopen")
    client.post(base + "/messages", json={"content": PITCH})
    session = client.get(base).json()
    assert session["current_stage"] == "stage_1_problem_framing"
    assert session["stage_states"]["stage_1_problem_framing"]["stale"]
    first, *_ = _open_questions(client, sid)
    client.post(base + "/messages", json={"answers": [_answer(first, SUGGEST_OPTION[Language.EN])]})
    # Help analyses nothing: the stage still rests on the pitch it was framed from.
    assert client.get(base).json()["stage_states"]["stage_1_problem_framing"]["stale"]


@pytest.mark.parametrize(
    "said",
    [PROPOSAL_QUESTION.question[Language.EN], PROPOSAL_QUESTION.options[Language.EN][0]],
    ids=["question", "confirmation"],
)
def test_a_turn_that_says_nothing_on_a_stage_left_stale_keeps_it_stale(tmp_path: Path, said: str) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    client.post(base + "/messages", json={"content": PITCH})
    client.post(base + "/messages", json={"content": "problem: Teams need framing."})
    client.post(base + f"/stages/{STAGE}/reopen")
    client.post(base + "/messages", json={"content": PITCH})
    framing = client.get(base).json()["stage_states"]["stage_1_problem_framing"]
    assert framing["stale"]
    assert not any(
        item["question"] == PROPOSAL_QUESTION.question[Language.EN] for item in framing["open_questions"]
    )
    client.post(base + "/messages", json={"content": said})
    # The proposal question copied, or its confirmation with nothing to confirm, analyses nothing.
    assert client.get(base).json()["stage_states"]["stage_1_problem_framing"]["stale"]


def test_an_edit_that_sends_the_facts_back_drops_the_fact_of_the_changed_field(tmp_path: Path) -> None:
    """Facts sent back as read do not bring back the fact of the field the same edit changes."""
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    client.post(base + "/messages", json={"content": "pitch: A tool for teams to frame projects."})
    client.post(base + f"/stages/{STAGE}/reopen")
    facts = client.get(base).json()["stage_states"][STAGE]["facts"]
    assert [item for item in facts if item["field"] == "pitch_summary"]

    edited = client.patch(
        base + f"/stages/{STAGE}",
        json={"fields": {"pitch_summary": "A coach for project framing."}, "items": {"facts": facts}},
    )
    assert edited.status_code == 200
    kept = edited.json()["stage_states"][STAGE]["facts"]
    # The old fact goes; the fact of the field states the value the edit wrote.
    assert [item["statement"] for item in kept if item["field"] == "pitch_summary"] == [
        "pitch_summary: A coach for project framing.",
    ]
    assert len(kept) == len(facts)


def test_an_edit_that_sends_the_facts_back_keeps_those_of_unchanged_fields(tmp_path: Path) -> None:
    """Facts saved before they named their field stay when the edit leaves their field alone."""
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    client.post(
        base + "/messages",
        json={
            "content": "pitch: A tool for teams to frame projects.\nclear: Staged workflow\nmissing: Adoption target",
        },
    )
    client.post(base + f"/stages/{STAGE}/reopen")
    assert isinstance(client.app, FastAPI)
    with client.app.state.session_factory() as db:
        repository = SessionRepository(db)
        record = repository.require(sid)
        payload = repository.to_state(record).model_dump(mode="json")
        # As saved before facts named their field: no `field` at all.
        for item in payload["stage_states"][STAGE]["facts"]:
            del item["field"]
        record.state_payload = payload
        db.commit()
    facts = client.get(base).json()["stage_states"][STAGE]["facts"]
    others = [item["statement"] for item in facts if not item["statement"].startswith("pitch_summary: ")]
    assert others

    edited = client.patch(
        base + f"/stages/{STAGE}",
        json={"fields": {"pitch_summary": "A coach for project framing."}, "items": {"facts": facts}},
    )

    assert edited.status_code == 200
    # The old fact of the changed field goes; a new one states the value written.
    assert [item["statement"] for item in edited.json()["stage_states"][STAGE]["facts"]] == [
        *others,
        "pitch_summary: A coach for project framing.",
    ]


def test_a_document_saved_before_facts_named_their_field_serves_them_bound(tmp_path: Path) -> None:
    """Facts read back from an older document and sent in an edit keep their field."""
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    client.post(
        base + "/messages",
        json={
            "content": "pitch: A tool for teams to frame projects.\nclear: Staged workflow\nmissing: Adoption target",
        },
    )
    client.post(base + f"/stages/{STAGE}/reopen")
    assert isinstance(client.app, FastAPI)
    with client.app.state.session_factory() as db:
        for record in db.query(DocumentRecord).filter(DocumentRecord.session_id == sid):
            # As saved before facts named their field: no `field` at all.
            record.facts_payload = [
                {k: v for k, v in item.items() if k != "field"} for item in record.facts_payload
            ]
        db.commit()
    documents = client.get(base + f"/stages/{STAGE}/documents").json()
    facts = documents[-1]["facts"]
    assert [item["field"] for item in facts if item["statement"].startswith("pitch_summary: ")] == [
        "pitch_summary",
    ]

    client.patch(
        base + f"/stages/{STAGE}",
        json={"fields": {"missing_information": ["Budget"]}, "items": {"facts": facts}},
    )
    edited = client.patch(
        base + f"/stages/{STAGE}",
        json={"fields": {"pitch_summary": "A coach for project framing."}},
    )

    statements = [item["statement"] for item in edited.json()["stage_states"][STAGE]["facts"]]
    assert not [item for item in statements if item.startswith("pitch_summary: A tool")]


def _at_framing(
    client: TestClient,
    facts: list[dict[str, str]],
    fields: dict[str, object] | None = None,
) -> str:
    """Seed a session at the stage 1 framing, users Ops and constraint Budget, with these facts.

    Args:
        client (TestClient): Application client.
        facts (list[dict[str, str]]): Stored facts.
        fields (dict[str, object] | None): Stored fields, users Ops and constraint Budget by default.

    Returns:
        str: Session base URL.
    """
    sid = client.post("/api/v1/sessions").json()["session_id"]
    framing = Stage.STAGE_1_PROBLEM_FRAMING
    assert isinstance(client.app, FastAPI)
    with client.app.state.session_factory() as db:
        repository = SessionRepository(db)
        state = repository.to_state(repository.require(sid))
        state.current_stage = framing
        state.stage_states[framing.value] = StageState.model_validate({
            "stage": framing,
            "extracted_fields": fields or {"users_actors": ["Ops"], "constraints": ["Budget"]},
            "facts": facts,
        })
        repository.save_state(sid, state)
        db.commit()
    return f"/api/v1/sessions/{sid}"


def test_an_edit_drops_the_old_fact_of_its_field_by_field_and_words(tmp_path: Path) -> None:
    """Edits tell an old fact as turns do: by its field and its very words, not by its id."""
    client = client_for(tmp_path)
    framing = Stage.STAGE_1_PROBLEM_FRAMING.value
    base = _at_framing(client, [{"id": "f1", "statement": "Ops only", "field": "users_actors"}])
    sent = [
        {"id": "again", "statement": "Ops only", "field": "users_actors"},
        {"id": "new", "statement": "Sales only", "field": "users_actors"},
    ]

    edited = client.patch(
        base + f"/stages/{framing}",
        json={"fields": {"users_actors": ["Sales"]}, "items": {"facts": sent}},
    )

    assert edited.status_code == 200
    assert [item["id"] for item in edited.json()["stage_states"][framing]["facts"]] == ["new"]
    # The same words moved to another field, under the same id, state that field now.
    moved = [{"id": "f1", "statement": "Ops only", "field": "constraints"}]
    edited = client.patch(
        base + f"/stages/{framing}",
        json={"fields": {"users_actors": ["Ops"], "constraints": ["Ops"]}, "items": {"facts": moved}},
    )
    assert edited.status_code == 200
    facts = edited.json()["stage_states"][framing]["facts"]
    assert facts[0]["id"] == "f1"
    assert [(item["field"], item["statement"]) for item in facts] == [
        ("constraints", "Ops only"),
        ("users_actors", "users_actors: Ops"),
    ]


def test_an_edit_keeps_the_fact_bound_to_its_field_over_the_same_words_unbound(tmp_path: Path) -> None:
    """Edits bind facts as turns do, so a later change of the field drops the fact for good."""
    client = client_for(tmp_path)
    framing = Stage.STAGE_1_PROBLEM_FRAMING.value
    base = _at_framing(client, [{"id": "a", "statement": "Ops is the audience"}])
    url = base + f"/stages/{framing}"
    facts = [
        {"id": "a", "statement": "Ops is the audience"},
        {"id": "b", "statement": "Ops is the audience", "field": "users_actors"},
    ]

    bound = client.patch(url, json={"items": {"facts": facts}})

    assert [item["id"] for item in bound.json()["stage_states"][framing]["facts"]] == ["b"]
    changed = client.patch(url, json={"fields": {"users_actors": ["Sales"]}})
    assert [item["statement"] for item in changed.json()["stage_states"][framing]["facts"]] == [
        "users_actors: Sales",
    ]


@pytest.mark.parametrize("sent_statement", ["Operations use the tool", "operations use the tool."])
def test_an_edit_that_sends_a_fact_back_without_its_field_keeps_it_bound(
    tmp_path: Path,
    sent_statement: str,
) -> None:
    """A fact sent back by id and text, field left out, keeps its field: a later change drops it.

    Case, spacing and final punctuation do not make it another fact.
    """
    client = client_for(tmp_path)
    framing = Stage.STAGE_1_PROBLEM_FRAMING.value
    base = _at_framing(
        client,
        [{"id": "ops", "statement": "Operations use the tool", "field": "users_actors"}],
    )
    url = base + f"/stages/{framing}"
    sent = [{"id": "ops", "statement": sent_statement}]

    edited = client.patch(url, json={"fields": {"constraints": ["Time"]}, "items": {"facts": sent}})

    assert [item["field"] for item in edited.json()["stage_states"][framing]["facts"]] == [
        "users_actors",
        "constraints",
    ]
    changed = client.patch(url, json={"fields": {"users_actors": ["Sales"]}})
    assert [item["statement"] for item in changed.json()["stage_states"][framing]["facts"]] == [
        "constraints: Time",
        "users_actors: Sales",
    ]


@pytest.mark.parametrize("sent_statement", ["Operations use the tool", "operations use the tool"])
def test_an_edit_drops_the_old_fact_sent_back_without_its_full_stop(
    tmp_path: Path,
    sent_statement: str,
) -> None:
    """The old value sent back in other case, spacing or final punctuation goes with its field."""
    client = client_for(tmp_path)
    framing = Stage.STAGE_1_PROBLEM_FRAMING.value
    base = _at_framing(
        client,
        [{"id": "ops", "statement": "Operations use the tool.", "field": "users_actors"}],
    )
    sent = [
        {"id": "ops", "statement": sent_statement},
        {"id": "sales", "statement": "Sales uses the tool.", "field": "users_actors"},
    ]

    edited = client.patch(
        base + f"/stages/{framing}",
        json={"fields": {"users_actors": ["Sales"]}, "items": {"facts": sent}},
    )

    assert [item["id"] for item in edited.json()["stage_states"][framing]["facts"]] == ["sales"]


@pytest.mark.parametrize(("old", "new"), [("Ops", "OPS"), ("Équipe Ops", "équipe Ops")])
def test_an_edit_that_corrects_a_value_only_in_case_keeps_the_corrected_fact(
    tmp_path: Path,
    old: str,
    new: str,
) -> None:
    client = client_for(tmp_path)
    framing = Stage.STAGE_1_PROBLEM_FRAMING.value
    base = _at_framing(client, [{"id": "ops", "statement": f"users_actors: {old}", "field": "users_actors"}])
    sent = [{"id": "ops2", "statement": f"users_actors: {new}", "field": "users_actors"}]
    assert isinstance(client.app, FastAPI)
    with client.app.state.session_factory() as db:
        repository = SessionRepository(db)
        record = repository.require(base.rsplit("/", 1)[-1])
        payload = repository.to_state(record).model_dump(mode="json")
        payload["stage_states"][framing]["extracted_fields"]["users_actors"] = [old]
        record.state_payload = payload
        db.commit()

    edited = client.patch(
        base + f"/stages/{framing}",
        json={"fields": {"users_actors": [new]}, "items": {"facts": sent}},
    )

    assert [item["id"] for item in edited.json()["stage_states"][framing]["facts"]] == ["ops2"]


def test_an_edit_that_corrects_a_value_in_case_keeps_the_fact_stating_it_over_an_old_variant(
    tmp_path: Path,
) -> None:
    client = client_for(tmp_path)
    framing = Stage.STAGE_1_PROBLEM_FRAMING.value
    base = _at_framing(client, [{"id": "ops", "statement": "Ops run the pilot.", "field": "users_actors"}])
    sent = [
        {"id": "ops", "statement": "ops run the pilot.", "field": "users_actors"},
        {"id": "ops2", "statement": "OPS run the pilot.", "field": "users_actors"},
    ]

    edited = client.patch(
        base + f"/stages/{framing}",
        json={"fields": {"users_actors": ["OPS"]}, "items": {"facts": sent}},
    )

    assert [item["id"] for item in edited.json()["stage_states"][framing]["facts"]] == ["ops2"]


@pytest.mark.parametrize(
    ("before", "after", "stored", "corrected"),
    [
        (["Ops", "Sales"], ["OPS", "Sales"], "Ops and Sales run the pilot.", "OPS and Sales run the pilot."),
        (
            "Slow discovery.",
            "Slow discovery",
            "problem_statement: Slow discovery.",
            "problem_statement: Slow discovery",
        ),
    ],
)
def test_an_edit_that_retouches_a_value_drops_the_old_fact_sent_back_before_the_corrected_one(
    tmp_path: Path,
    before: object,
    after: object,
    stored: str,
    corrected: str,
) -> None:
    client = client_for(tmp_path)
    framing = Stage.STAGE_1_PROBLEM_FRAMING.value
    field = "users_actors" if isinstance(before, list) else "problem_statement"
    base = _at_framing(client, [{"id": "old", "statement": stored, "field": field}], {field: before})
    read = client.get(base).json()["stage_states"][framing]["facts"]
    sent = [*read, {"id": "new", "statement": corrected, "field": field}]

    edited = client.patch(
        base + f"/stages/{framing}",
        json={"fields": {field: after}, "items": {"facts": sent}},
    )

    assert [item["id"] for item in edited.json()["stage_states"][framing]["facts"]] == ["new"]


def test_an_edit_refuses_a_fact_on_an_unknown_field(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    framing = Stage.STAGE_1_PROBLEM_FRAMING.value
    base = _at_framing(client, [])
    facts = [{"id": "f1", "statement": "Ops only", "field": "user_actors"}]

    edited = client.patch(base + f"/stages/{framing}", json={"items": {"facts": facts}})

    assert edited.status_code == 409


def test_an_edit_that_adds_a_story_keeps_the_facts_on_the_others(tmp_path: Path) -> None:
    """An edit adds an item as a turn does: the facts on the stories kept stay."""
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    backlog = Stage.STAGE_6_BACKLOG_SYNTHESIS
    assert isinstance(client.app, FastAPI)
    with client.app.state.session_factory() as db:
        repository = SessionRepository(db)
        state = repository.to_state(repository.require(sid))
        state.current_stage = backlog
        state.stage_states[backlog.value] = StageState.model_validate({
            "stage": backlog,
            "extracted_fields": {"mvp_user_stories": [{"id": "s1", "statement": "Plan"}]},
            "facts": [{"id": "f1", "statement": "mvp_user_stories: Plan", "field": "mvp_user_stories"}],
        })
        repository.save_state(sid, state)
        db.commit()
    stories = [{"id": "s1", "statement": "Plan"}, {"id": "s2", "statement": "Launch"}]

    edited = client.patch(base + f"/stages/{backlog.value}", json={"fields": {"mvp_user_stories": stories}})

    assert edited.status_code == 200
    assert [item["id"] for item in edited.json()["stage_states"][backlog.value]["facts"]] == ["f1"]


def test_an_edit_with_a_malformed_fact_is_refused(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    client.post(base + "/messages", json={"content": "pitch: A tool for teams to frame projects."})
    client.post(base + f"/stages/{STAGE}/reopen")

    edited = client.patch(
        base + f"/stages/{STAGE}",
        json={"fields": {"pitch_summary": "A coach."}, "items": {"facts": [{"id": "x", "statement": ["a"]}]}},
    )
    assert edited.status_code == 409
    # The stale fact of the edited field, sent back with a wrong field, is refused too.
    before = client.get(base).json()["stage_states"][STAGE]
    stale = next(item for item in before["facts"] if item["field"] == "pitch_summary")
    edited = client.patch(
        base + f"/stages/{STAGE}",
        json={"fields": {"pitch_summary": "A coach."}, "items": {"facts": [{**stale, "field": []}]}},
    )
    assert edited.status_code == 409
    assert client.get(base).json()["stage_states"][STAGE] == before


def test_a_fact_shows_the_current_value_of_its_field(tmp_path: Path) -> None:
    """A changed field leaves one fact, with its new value; the older version keeps the old one."""
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    client.post(base + "/messages", json={"content": "pitch: A tool for teams to frame projects."})
    client.post(base + f"/stages/{STAGE}/reopen")
    client.post(base + "/messages", json={"content": "pitch: Project framing coach."})
    facts = client.get(base).json()["stage_states"][STAGE]["facts"]
    assert [item["statement"] for item in facts if item["field"] == "pitch_summary"] == [
        "pitch_summary: Project framing coach.",
    ]

    edited = client.patch(
        base + f"/stages/{STAGE}/fields/pitch_summary",
        json={"value": "A framing coach for teams."},
    )
    assert edited.status_code == 200
    facts = edited.json()["stage_states"][STAGE]["facts"]
    assert [item["statement"] for item in facts if item["field"] == "pitch_summary"] == [
        "pitch_summary: A framing coach for teams.",
    ]
    versions = client.get(base + f"/stages/{STAGE}/documents").json()
    assert "Pitch summary: A tool for teams to frame projects." in versions[0]["markdown"]
    assert "Pitch summary: A tool for teams" not in versions[-1]["markdown"]


def test_unknown_is_persisted_on_the_open_question_only(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    sid = client.post("/api/v1/sessions", json={"language": "fr"}).json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    _start_framing_in_french(client, base)
    before = client.get(base).json()["stage_states"][FRAMING]
    question = next(q for q in before["open_questions"] if q["field"] == "users_actors")
    answer = {"question_id": question["id"], "unknown": True}
    response = client.post(base + "/messages", json={"answers": [answer]})
    assert response.status_code == 200
    after = client.get(base).json()["stage_states"][FRAMING]
    assert [q["field"] for q in after["open_questions"] if q["unknown"]] == ["users_actors"]
    for key in ("facts", "extracted_fields", "clarifications", "question_help"):
        assert after[key] == before[key]
    assert not after["stage_is_clear_enough"]
    assert "Je ne sais pas encore" in client.get(base + "/messages").json()["items"][-2]["content"]
    assert (
        client.post(base + "/messages", json={"answers": [{**answer, "question_id": "gone"}]}).status_code
        == 409
    )
    # An unrelated answer must not become a clarification of the missing users.
    client.post(base + "/messages", json={"content": "constraints: Données en France."})
    updated = client.get(base).json()["stage_states"][FRAMING]
    assert [q["field"] for q in updated["open_questions"] if q["unknown"]] == ["users_actors"]
    assert not [item for item in updated["clarifications"] if item["field"] == "users_actors"]
    client.post(base + "/messages", json={"content": "users: Comptables"})
    answered = client.get(base).json()["stage_states"][FRAMING]
    assert not any(q["unknown"] for q in answered["open_questions"])
    assert answered["extracted_fields"]["users_actors"] == ["Comptables"]
