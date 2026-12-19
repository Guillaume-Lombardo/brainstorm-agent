"""Server-side invariants the interface must not be the only one to hold."""

import asyncio
from pathlib import Path  # ruff: ignore[typing-only-standard-library-import]

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from brainstorm_agent.api.main import create_app
from brainstorm_agent.core.enums import LLMMode, Stage
from brainstorm_agent.core.models import PendingHumanReview, StageState
from brainstorm_agent.exceptions import ConflictError
from brainstorm_agent.persistence.repositories import SessionRepository
from brainstorm_agent.services.research_service import ResearchService
from brainstorm_agent.services.search import SearchProviderName
from brainstorm_agent.settings import Settings

PITCH = "pitch: A tool for teams to frame projects.\nclear: Staged workflow\nambiguities: Audience\nmissing: Adoption target"
PITCH_STAGE = Stage.STAGE_0_PITCH.value
FRAMING = Stage.STAGE_1_PROBLEM_FRAMING
STORIES = Stage.STAGE_2_USER_STORY_MAPPING


def _client(tmp_path: Path) -> TestClient:
    database_url = f"sqlite:///{tmp_path / 'invariants.db'}"
    return TestClient(
        create_app(
            Settings(
                llm_mode=LLMMode.FAKE,
                search_provider=SearchProviderName.FAKE,
                database_url=database_url,
                redis_url="redis://localhost:6399/0",
            ),
        ),
    )


def _framed(client: TestClient) -> str:
    """Create a session past the pitch, at the stage 1 framing.

    Args:
        client (TestClient): Application client.

    Returns:
        str: Session base URL.
    """
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    assert client.post(base + "/messages", json={"content": PITCH}).status_code == 200
    assert client.get(base).json()["current_stage"] == FRAMING.value
    return base


def _at_stage_two_under_review(client: TestClient, base: str) -> str:
    """Move the session to a fresh stage 2 whose review waits for the owner.

    Args:
        client (TestClient): Application client.
        base (str): Session base URL.

    Returns:
        str: `requested_at` of the review, as the interface shows it.
    """
    assert isinstance(client.app, FastAPI)
    sid = base.rsplit("/", 1)[1]
    with client.app.state.session_factory() as db:
        repository = SessionRepository(db)
        state = repository.to_state(repository.require(sid))
        state.current_stage = STORIES
        state.stage_states[STORIES.value] = StageState(stage=STORIES, stage_is_clear_enough=True)
        state.pending_human_review = PendingHumanReview(
            from_stage=STORIES,
            to_stage=Stage.STAGE_3_EVENT_STORMING,
            summary="Stories mapped.",
            transition_decision_reason="Gate passed.",
        )
        repository.save_state(sid, state)
        db.commit()
    return client.get(base).json()["pending_human_review"]["requested_at"]


def _selected(client: TestClient, base: str) -> tuple[str, list[str]]:
    """Run a benchmark and select all its features.

    Args:
        client (TestClient): Application client.
        base (str): Session base URL.

    Returns:
        tuple[str, list[str]]: Selection URL and the selected ids.
    """
    assert "event: research.completed" in client.post(base + "/research").text
    benchmark = client.get(base + "/research").json()["benchmarks"][-1]
    selected = [item["id"] for item in benchmark["synthesis"]["features"]]
    url = base + f"/research/{benchmark['id']}/selection"
    assert client.patch(url, json={"selected_ids": selected}).status_code == 200
    return url, selected


def test_an_unchanged_benchmark_selection_changes_nothing(tmp_path: Path) -> None:
    """Saving the same selection again must not version the framing nor make stage 2 stale."""
    client = _client(tmp_path)
    base = _framed(client)
    url, selected = _selected(client, base)
    shown = _at_stage_two_under_review(client, base)
    versions = client.get(base + f"/stages/{FRAMING.value}/documents").json()

    assert client.patch(url, json={"selected_ids": list(reversed(selected))}).status_code == 200

    assert client.get(base + f"/stages/{FRAMING.value}/documents").json() == versions
    session = client.get(base).json()
    assert not session["stage_states"][STORIES.value]["stale"]
    assert session["pending_human_review"]["requested_at"] == shown


def test_a_selection_saved_by_another_tab_is_not_overwritten_silently(tmp_path: Path) -> None:
    """A tab saving over a selection it did not read is refused; one that read it saves."""
    client = _client(tmp_path)
    base = _framed(client)
    url, selected = _selected(client, base)
    versions = client.get(base + f"/stages/{FRAMING.value}/documents").json()

    # Both tabs read the full selection; the first saves one feature only.
    assert client.patch(url, json={"selected_ids": selected[:1], "read_ids": selected}).status_code == 200
    saved = client.get(base + "/research").json()["benchmarks"][-1]["selected_ids"]
    stale = client.patch(url, json={"selected_ids": selected[1:], "read_ids": selected})

    assert stale.status_code == 409
    assert stale.json()["reason"] == "selection_changed"
    assert client.get(base + "/research").json()["benchmarks"][-1]["selected_ids"] == saved
    assert len(client.get(base + f"/stages/{FRAMING.value}/documents").json()) == len(versions) + 1
    # Once it read the saved selection, the second tab saves its own.
    again = client.patch(url, json={"selected_ids": selected[1:], "read_ids": saved})
    assert again.status_code == 200
    assert again.json()["selected_ids"] == selected[1:]


def test_saving_the_selection_another_tab_already_saved_is_not_a_conflict(tmp_path: Path) -> None:
    """Two tabs that save the same selection agree: the second save is a no-op, not a 409."""
    client = _client(tmp_path)
    base = _framed(client)
    url, selected = _selected(client, base)
    versions = client.get(base + f"/stages/{FRAMING.value}/documents").json()

    assert client.patch(url, json={"selected_ids": selected[:1], "read_ids": selected}).status_code == 200
    same = client.patch(url, json={"selected_ids": selected[:1], "read_ids": selected})

    assert same.status_code == 200
    assert same.json()["selected_ids"] == selected[:1]
    assert len(client.get(base + f"/stages/{FRAMING.value}/documents").json()) == len(versions) + 1


def test_a_benchmark_drops_the_review_of_a_stage_it_makes_stale(tmp_path: Path) -> None:
    """A review shown before the framing changed cannot move the session past a stale stage."""
    client = _client(tmp_path)
    base = _framed(client)
    url, selected = _selected(client, base)
    shown = _at_stage_two_under_review(client, base)

    assert client.patch(url, json={"selected_ids": selected[:1]}).status_code == 200

    session = client.get(base).json()
    assert session["stage_states"][STORIES.value]["stale"]
    assert session["pending_human_review"] is None
    approval = {"stage": STORIES.value, "action": "approve", "requested_at": shown}
    assert client.post(base + "/review", json=approval).status_code == 409
    assert client.get(base).json()["current_stage"] == STORIES.value


def test_a_review_of_a_stale_stage_neither_advances_nor_blocks_the_chat(tmp_path: Path) -> None:
    """A session saved with a review on a stage made stale since then can go on by the chat."""
    client = _client(tmp_path)
    base = _framed(client)
    shown = _at_stage_two_under_review(client, base)
    assert isinstance(client.app, FastAPI)
    sid = base.rsplit("/", 1)[1]
    with client.app.state.session_factory() as db:
        repository = SessionRepository(db)
        state = repository.to_state(repository.require(sid))
        state.stage_states[STORIES.value].stale = True
        # Saved as an older version would have: the review kept on the stale stage.
        record = repository.require(sid)
        record.state_payload = state.model_dump(mode="json")
        db.commit()

    assert client.get(base).json()["pending_human_review"] is None
    approval = {"stage": STORIES.value, "action": "approve", "requested_at": shown}
    refused = client.post(base + "/review", json=approval)
    assert refused.status_code == 409
    assert refused.json()["reason"] == "stage_changed"
    assert client.get(base).json()["current_stage"] == STORIES.value
    assert client.post(base + "/messages", json={"content": "Teams map their stories."}).status_code == 200


def test_a_review_decides_only_the_review_it_names(tmp_path: Path) -> None:
    """A decision must name the review it read: an unnamed one, or the old route, decides nothing."""
    client = _client(tmp_path)
    base = _framed(client)
    _at_stage_two_under_review(client, base)
    pending = client.get(base).json()["pending_human_review"]

    unnamed = client.post(base + "/review", json={"stage": STORIES.value, "action": "approve"})

    assert unnamed.status_code == 422
    assert client.post(base + "/reviews", json={"decision": "approved"}).status_code == 405
    assert client.get(base).json()["pending_human_review"] == pending


@pytest.mark.parametrize("path", ["/messages", "/messages/stream", "/turns"])
def test_a_message_written_for_a_stage_the_session_left_is_refused(tmp_path: Path, path: str) -> None:
    """A tab still showing an earlier stage cannot send its draft to the stage the session moved to."""
    client = _client(tmp_path)
    base = _framed(client)
    _at_stage_two_under_review(client, base)
    stored = client.get(base).json()

    response = client.post(base + path, json={"content": "problem: Teams lose time.", "stage": FRAMING.value})

    assert response.status_code == 409
    assert response.json()["reason"] == "stage_changed"
    after = client.get(base).json()
    assert after["current_stage"] == STORIES.value
    assert after["updated_at"] == stored["updated_at"]


def test_a_message_written_for_the_current_stage_goes_through(tmp_path: Path) -> None:
    """Naming the stage shown changes nothing while the session is still on it."""
    client = _client(tmp_path)
    base = _framed(client)

    response = client.post(
        base + "/messages",
        json={"content": "problem: Teams lose time.", "stage": FRAMING.value},
    )

    assert response.status_code == 200


def test_a_review_sent_again_after_archiving_tells_the_session_is_archived(tmp_path: Path) -> None:
    """A second tab that sends a decision already made learns the session is archived."""
    client = _client(tmp_path)
    base = _framed(client)
    assert isinstance(client.app, FastAPI)
    sid = base.rsplit("/", 1)[1]
    with client.app.state.session_factory() as db:
        repository = SessionRepository(db)
        state = repository.to_state(repository.require(sid))
        state.pending_human_review = PendingHumanReview(
            from_stage=FRAMING,
            to_stage=STORIES,
            summary="Framed.",
            transition_decision_reason="Gate passed.",
        )
        repository.save_state(sid, state)
        db.commit()
    shown = client.get(base).json()["pending_human_review"]["requested_at"]
    decision = {"stage": FRAMING.value, "action": "approve", "requested_at": shown}
    assert client.post(base + "/review", json=decision).status_code == 200
    assert client.patch(base, json={"archived": True}).status_code == 200

    response = client.post(base + "/review", json=decision)

    assert response.status_code == 409
    assert "Unarchive" in response.text


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("post", "/messages", {"content": "problem: Teams need framing."}),
        ("post", "/messages/stream", {"content": "problem: Teams need framing."}),
        ("post", "/turns", {"content": "problem: Teams need framing."}),
        ("post", f"/stages/{PITCH_STAGE}/reopen", None),
        ("patch", f"/stages/{FRAMING.value}", {"fields": {}}),
        ("patch", f"/stages/{FRAMING.value}/fields/problem_statement", {"value": "Teams lose time."}),
        ("post", "/comments", {"stage": FRAMING.value, "section": "Facts", "body": "Check adoption"}),
        (
            "post",
            "/review",
            {"stage": FRAMING.value, "action": "approve", "requested_at": "2026-01-01T00:00:00Z"},
        ),
        ("post", "/research", None),
        ("patch", "", {"title": "Renamed"}),
    ],
)
def test_an_archived_session_is_read_only(
    tmp_path: Path,
    method: str,
    path: str,
    body: dict | None,
) -> None:
    client = _client(tmp_path)
    base = _framed(client)
    assert isinstance(client.app, FastAPI)
    sid = base.rsplit("/", 1)[1]
    with client.app.state.session_factory() as db:
        repository = SessionRepository(db)
        state = repository.to_state(repository.require(sid))
        state.pending_human_review = PendingHumanReview(
            from_stage=FRAMING,
            to_stage=STORIES,
            summary="Framed.",
            transition_decision_reason="Gate passed.",
        )
        repository.save_state(sid, state)
        db.commit()
    if not path.endswith("review"):
        shown = client.get(base).json()["pending_human_review"]["requested_at"]
        client.post(
            base + "/review",
            json={"stage": FRAMING.value, "action": "reject", "requested_at": shown},
        )
    before = client.get(base).json()
    assert client.patch(base, json={"archived": True}).status_code == 200

    response = client.request(method, base + path, json=body)

    assert response.status_code == 409
    assert "Unarchive" in response.text
    if not path.endswith("/stream"):
        assert response.json()["reason"] == "session_archived"
    after = client.get(base).json()
    assert after["stage_states"] == before["stage_states"]
    assert after["comments"] == before["comments"]
    assert after["current_stage"] == before["current_stage"]
    assert after["title"] == before["title"]
    # Unarchiving gives the session back.
    assert client.patch(base, json={"archived": False}).status_code == 200


def test_archiving_an_archived_session_again_changes_nothing(tmp_path: Path) -> None:
    client = _client(tmp_path)
    base = _framed(client)
    archived = client.patch(base, json={"archived": True}).json()

    again = client.patch(base, json={"archived": True})

    assert again.status_code == 200
    assert again.json()["updated_at"] == archived["updated_at"]
    # Unarchiving may rename it in the same request.
    restored = client.patch(base, json={"archived": False, "title": "Renamed"})
    assert restored.status_code == 200
    assert (restored.json()["archived"], restored.json()["title"]) == (False, "Renamed")


def test_an_archived_session_keeps_its_benchmark_selection(tmp_path: Path) -> None:
    client = _client(tmp_path)
    base = _framed(client)
    url, selected = _selected(client, base)
    assert client.patch(base, json={"archived": True}).status_code == 200

    assert client.patch(url, json={"selected_ids": selected[:1]}).status_code == 409

    assert client.get(base + "/research").json()["benchmarks"][-1]["selected_ids"] == selected


def test_research_tells_why_it_stopped_when_the_session_is_archived_meanwhile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An archive that lands while research runs ends the stream with its own reason."""

    async def archived(_service: ResearchService, _session_id: str) -> None:
        await asyncio.sleep(0)
        raise ConflictError.archived_session()

    monkeypatch.setattr(ResearchService, "run", archived)
    client = _client(tmp_path)
    base = _framed(client)

    stream = client.post(base + "/research").text

    assert "event: error" in stream
    assert "Unarchive it before changing it." in stream
    assert '"reason":"session_archived"' in stream.replace(" ", "")
    assert "Check the search provider" not in stream
