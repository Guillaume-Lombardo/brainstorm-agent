"""Owner API benchmark execution, persistence, selection and exports."""

import asyncio
import json
import os
from pathlib import Path  # ruff: ignore[typing-only-standard-library-import]

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from brainstorm_agent.api.main import create_app
from brainstorm_agent.core.enums import LLMMode, Stage
from brainstorm_agent.core.models import INVALIDATED, PendingHumanReview, StageState
from brainstorm_agent.core.research import Benchmark  # ruff: ignore[typing-only-first-party-import]
from brainstorm_agent.persistence.repositories import SessionRepository
from brainstorm_agent.persistence.session import upgrade_database
from brainstorm_agent.services.research import execute_research
from brainstorm_agent.services.search import SearchProviderName
from brainstorm_agent.services.session_service import SessionService  # ruff: ignore[typing-only-first-party-import]
from brainstorm_agent.settings import Settings


@pytest.mark.parametrize("postgres", [False, True])
def test_benchmark_flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, postgres: bool) -> None:
    if postgres and not os.environ.get("TEST_POSTGRES_URL"):
        pytest.skip("TEST_POSTGRES_URL is not configured")
    database_url = os.environ["TEST_POSTGRES_URL"] if postgres else f"sqlite:///{tmp_path / 'research.db'}"
    upgrade_database(database_url=database_url)
    settings = Settings(
        llm_mode=LLMMode.FAKE,
        search_provider=SearchProviderName.FAKE,
        database_url=database_url,
        redis_url="redis://localhost:6399/0",
    )
    client = TestClient(create_app(settings))
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    assert client.post(base + "/research").status_code == 409
    pitch = "pitch: A tool for teams to frame projects.\nclear: Staged workflow\nambiguities: Audience\nmissing: Adoption target"
    assert client.post(base + "/messages", json={"content": pitch}).status_code == 200
    assert (
        client.post(base + "/messages", json={"content": "problem: Teams need project framing"}).status_code
        == 200
    )

    async def delayed_research(service: SessionService, stages: list[StageState], version: int) -> Benchmark:
        await asyncio.sleep(0.06)
        return await execute_research(service, stages, version)

    monkeypatch.setattr("brainstorm_agent.services.research_service.execute_research", delayed_research)
    monkeypatch.setattr("brainstorm_agent.services.streaming.TURN_KEEPALIVE_SECONDS", 0.01)
    stream = client.post(base + "/research")
    assert stream.headers["content-type"].startswith("text/event-stream")
    assert stream.text.startswith("event: research.started\ndata: {}\n\n")
    assert ": keepalive\n\n" in stream.text
    completed = stream.text.split("event: research.completed\ndata: ", 1)[1].split("\n", 1)[0]
    benchmark = json.loads(completed)
    assert client.get(base + "/research").json() == {"enabled": True, "benchmarks": [benchmark]}
    selected = [item["id"] for item in benchmark["synthesis"]["features"]]
    assert len(selected) == 2
    selection_url = base + f"/research/{benchmark['id']}/selection"
    assert client.patch(selection_url, json={"selected_ids": ["unknown"]}).status_code == 409
    history_url = base + "/stages/stage_1_problem_framing/documents"
    before = client.get(history_url).json()
    assert "### Decisions (owner selected)" not in before[-1]["markdown"]
    assert client.patch(selection_url, json={"selected_ids": selected}).status_code == 200
    documents = client.get(history_url).json()
    assert documents[:-1] == before
    assert "## Benchmark" in documents[-1]["markdown"]
    assert (
        "### Decisions (owner selected)\n\n- Shared framing\n- Markdown export" in documents[-1]["markdown"]
    )
    assert client.get("/api/v1/sessions/missing/research").status_code == 404
    assert client.patch(base + "/research/missing/selection", json={"selected_ids": []}).status_code == 404
    fresh = TestClient(create_app(settings))
    assert fresh.get(base + "/research").json()["benchmarks"][-1]["selected_ids"] == selected
    assert "Shared framing" in json.dumps(client.get(base + "/export/json").json())


def test_research_runs_as_soon_as_stage_one_starts(tmp_path: Path) -> None:
    """Research uses the pitch when stage 1 has no turn yet (regression: generic stream error)."""
    database_url = f"sqlite:///{tmp_path / 'research-entry.db'}"
    upgrade_database(database_url=database_url)
    settings = Settings(
        llm_mode=LLMMode.FAKE,
        search_provider=SearchProviderName.FAKE,
        database_url=database_url,
        redis_url="redis://localhost:6399/0",
    )
    client = TestClient(create_app(settings))
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    pitch = "pitch: A tool for teams to frame projects.\nclear: Staged workflow\nambiguities: Audience\nmissing: Adoption target"
    assert client.post(base + "/messages", json={"content": pitch}).status_code == 200
    assert client.get(base).json()["current_stage"] == "stage_1_problem_framing"

    stream = client.post(base + "/research")

    assert "event: research.completed" in stream.text, stream.text
    benchmark = client.get(base + "/research").json()["benchmarks"][-1]
    assert benchmark["queries"]
    assert any("frame projects" in query for query in benchmark["queries"])
    problem = client.post(base + "/messages", json={"content": "problem: Teams need project framing"})
    assert problem.status_code == 200
    assert client.get(base + "/research").json()["benchmarks"][-1]["id"] == benchmark["id"]
    documents = client.get(base + "/stages/stage_1_problem_framing/documents").json()
    assert "## Benchmark" in documents[-1]["markdown"]


def test_failed_research_reports_an_english_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The API speaks English; the interface translates its own error text."""
    database_url = f"sqlite:///{tmp_path / 'research-error.db'}"
    upgrade_database(database_url=database_url)
    settings = Settings(
        llm_mode=LLMMode.FAKE,
        search_provider=SearchProviderName.FAKE,
        database_url=database_url,
        redis_url="redis://localhost:6399/0",
    )
    client = TestClient(create_app(settings))
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    pitch = "pitch: A tool for teams to frame projects.\nclear: Staged workflow\nambiguities: Audience\nmissing: Adoption target"
    assert client.post(base + "/messages", json={"content": pitch}).status_code == 200

    async def failing_research(*_: object) -> Benchmark:
        await asyncio.sleep(0)
        message = "provider down"
        raise RuntimeError(message)

    monkeypatch.setattr("brainstorm_agent.services.research_service.execute_research", failing_research)
    stream = client.post(base + "/research")

    error = stream.text.split("event: error\ndata: ", 1)[1].split("\n", 1)[0]
    assert json.loads(error) == {
        "message": "Research failed. Check the search provider or try again.",
        "reason": None,
    }


def test_a_benchmark_version_renews_the_pending_review_of_its_stage(tmp_path: Path) -> None:
    """Approving what was shown before the benchmark would validate a document nobody read."""
    database_url = f"sqlite:///{tmp_path / 'research-review.db'}"
    upgrade_database(database_url=database_url)
    settings = Settings(
        llm_mode=LLMMode.FAKE,
        search_provider=SearchProviderName.FAKE,
        database_url=database_url,
        redis_url="redis://localhost:6399/0",
    )
    client = TestClient(create_app(settings))
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    pitch = "pitch: A tool for teams to frame projects.\nclear: Staged workflow\nambiguities: Audience\nmissing: Adoption target"
    assert client.post(base + "/messages", json={"content": pitch}).status_code == 200
    assert isinstance(client.app, FastAPI)
    with client.app.state.session_factory() as db:
        repository = SessionRepository(db)
        state = repository.to_state(repository.require(sid))
        state.pending_human_review = PendingHumanReview(
            from_stage=Stage.STAGE_1_PROBLEM_FRAMING,
            to_stage=Stage.STAGE_2_USER_STORY_MAPPING,
            summary="Framed.",
            transition_decision_reason="Gate passed.",
        )
        repository.save_state(sid, state)
        db.commit()
    shown = client.get(base).json()["pending_human_review"]["requested_at"]

    assert "event: research.completed" in client.post(base + "/research").text

    renewed = client.get(base).json()["pending_human_review"]["requested_at"]
    assert renewed != shown
    stale = {"stage": "stage_1_problem_framing", "action": "reject", "requested_at": shown}
    assert client.post(base + "/review", json=stale).status_code == 409


def test_a_benchmark_forgets_the_exchanges_of_the_stages_it_invalidates(tmp_path: Path) -> None:
    """Later answers were given on the framing as it was: they must not reach the model again."""
    database_url = f"sqlite:///{tmp_path / 'research-stale.db'}"
    upgrade_database(database_url=database_url)
    settings = Settings(
        llm_mode=LLMMode.FAKE,
        search_provider=SearchProviderName.FAKE,
        database_url=database_url,
        redis_url="redis://localhost:6399/0",
    )
    client = TestClient(create_app(settings))
    sid = client.post("/api/v1/sessions").json()["session_id"]
    base = f"/api/v1/sessions/{sid}"
    pitch = "pitch: A tool for teams to frame projects.\nclear: Staged workflow\nambiguities: Audience\nmissing: Adoption target"
    assert client.post(base + "/messages", json={"content": pitch}).status_code == 200
    assert isinstance(client.app, FastAPI)
    later = Stage.STAGE_2_USER_STORY_MAPPING
    with client.app.state.session_factory() as db:
        repository = SessionRepository(db)
        state = repository.to_state(repository.require(sid))
        state.stage_states[later.value] = StageState(stage=later)
        state.transcript.append({"role": "user", "content": "Story map answer", "stage": later.value})
        repository.save_state(sid, state)
        db.commit()

    assert "event: research.completed" in client.post(base + "/research").text

    with client.app.state.session_factory() as db:
        repository = SessionRepository(db)
        state = repository.to_state(repository.require(sid))
    assert state.stage_states[later.value].stale
    # Kept for the language of the session, out of the model's context once the stage holds again.
    invalidated = [item for item in state.transcript if item.get("stage") == later.value]
    assert invalidated
    assert all(INVALIDATED in item for item in invalidated)
