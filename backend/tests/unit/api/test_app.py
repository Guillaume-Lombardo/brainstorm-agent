from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from time import perf_counter
from types import SimpleNamespace
from typing import TYPE_CHECKING

import jwt
import pytest
from fastapi.testclient import TestClient

from brainstorm_agent.api.main import create_app
from brainstorm_agent.core.enums import AuthMode, LLMMode
from brainstorm_agent.exceptions import LLMResponseError, RedisUnavailableError
from brainstorm_agent.persistence.models import BOOTSTRAP_USER_ID
from brainstorm_agent.services.auth import hash_api_key
from brainstorm_agent.services.users import UserService
from brainstorm_agent.settings import Settings

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


@pytest.fixture(autouse=True)
def _readiness_pings_finish() -> Iterator[None]:
    """Let each test's released readiness pings end, so they hold no slot in the next test.

    Yields:
        None: Control to the test.
    """
    yield
    for thread in threading.enumerate():
        if thread.name == "redis-readiness":
            thread.join(5)


def _build_settings(tmp_path: Path) -> Settings:
    return Settings(
        database_url=f"sqlite+pysqlite:///{tmp_path / 'unit-api.db'}",
        llm_mode=LLMMode.FAKE,
        redis_url="redis://localhost:6399/0",
    )


def test_healthcheck_and_session_flow(tmp_path: Path) -> None:
    client = TestClient(create_app(settings=_build_settings(tmp_path)))

    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert health.json()["database"] == "ok"
    assert health.headers["X-Request-Id"]

    created = client.post("/api/v1/sessions")
    assert created.status_code == 201
    session_id = created.json()["session_id"]

    history = client.get(f"/api/v1/sessions/{session_id}/messages")
    assert history.status_code == 200
    assert len(history.json()["items"]) == 1

    first_turn = client.post(
        f"/api/v1/sessions/{session_id}/messages",
        json={"content": "A backend that structures project framing in fixed stages."},
    )
    assert first_turn.status_code == 200

    current_document = client.get(f"/api/v1/sessions/{session_id}/document")
    assert current_document.status_code == 200
    assert current_document.json()["stage"] == "stage_0_pitch"

    documents = client.get(f"/api/v1/sessions/{session_id}/documents")
    assert documents.status_code == 200
    assert len(documents.json()["items"]) == 1

    unmatched = client.get("/definitely-missing")
    assert unmatched.status_code == 404

    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    assert "brainstorm_agent_http_requests_total" in metrics.text
    assert 'path="unmatched"' in metrics.text


def test_missing_session_returns_not_found(tmp_path: Path) -> None:
    client = TestClient(create_app(settings=_build_settings(tmp_path)))

    response = client.get("/api/v1/sessions/missing-session")

    assert response.status_code == 404
    assert "was not found" in response.json()["detail"]


def test_llm_response_errors_return_bad_gateway(tmp_path: Path) -> None:
    app = create_app(settings=_build_settings(tmp_path))

    @app.get("/boom")
    def boom() -> None:
        raise LLMResponseError(stage="stage_0_pitch", raw_output_excerpt="not-json")

    client = TestClient(app)
    response = client.get("/boom")

    assert response.status_code == 502
    assert "could not be parsed" in response.json()["detail"]


def test_auth_blocks_requests_when_enabled(tmp_path: Path) -> None:
    settings = _build_settings(tmp_path)
    settings.enable_auth = True
    settings.auth_mode = AuthMode.API_KEY
    settings.auth_api_key_hashes = [hash_api_key("secret-token")]
    settings.auth_api_key_owners = {hash_api_key("secret-token"): BOOTSTRAP_USER_ID}
    app = create_app(settings=settings)
    with app.state.session_factory() as db:
        UserService(db).ensure_bootstrap()
        db.commit()
    client = TestClient(app)

    blocked = client.post("/api/v1/sessions")
    assert blocked.status_code == 401

    allowed = client.post("/api/v1/sessions", headers={"X-API-Key": "secret-token"})
    assert allowed.status_code == 201


def test_rate_limit_returns_too_many_requests(tmp_path: Path) -> None:
    settings = _build_settings(tmp_path)
    settings.rate_limit_enabled = True
    settings.rate_limit_requests = 1
    settings.rate_limit_window_seconds = 60
    client = TestClient(create_app(settings=settings))

    first = client.post("/api/v1/sessions")
    second = client.post("/api/v1/sessions")

    assert first.status_code == 201
    assert second.status_code == 429
    assert second.headers["Retry-After"]


def test_jwt_auth_allows_requests_when_enabled(tmp_path: Path) -> None:
    jwt_secret = "0123456789abcdef0123456789abcdef"  # ruff: ignore[hardcoded-password-string]  # pragma: allowlist secret
    settings = _build_settings(tmp_path)
    settings.enable_auth = True
    settings.auth_mode = AuthMode.JWT
    settings.jwt_secret_key = jwt_secret
    settings.jwt_audience = "brainstorm-users"
    settings.jwt_issuer = "brainstorm-agent"
    app = create_app(settings=settings)
    with app.state.session_factory() as db:
        UserService(db).ensure_bootstrap()
        db.commit()
    client = TestClient(app)
    token = jwt.encode(
        {
            "sub": BOOTSTRAP_USER_ID,
            "exp": datetime.now(tz=UTC) + timedelta(minutes=5),
            "aud": "brainstorm-users",
            "iss": "brainstorm-agent",
        },
        key=jwt_secret,
        algorithm="HS256",
    )

    response = client.post("/api/v1/sessions", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 201


def test_healthcheck_reports_degraded_database_when_connectivity_fails(tmp_path: Path) -> None:
    app = create_app(settings=_build_settings(tmp_path))

    class _BrokenEngine:
        @staticmethod
        def connect() -> None:
            raise RuntimeError

    app.state.engine = _BrokenEngine()
    client = TestClient(app)

    health = client.get("/healthz")

    assert health.status_code == 200
    assert health.json()["database"] == "degraded"


def test_optional_redis_falls_back_and_stays_ready(tmp_path: Path) -> None:
    client = TestClient(create_app(settings=_build_settings(tmp_path)))

    ready = client.get("/readyz")

    assert ready.status_code == 200
    assert ready.json()["redis"] == "degraded"


def test_required_redis_refuses_to_start_without_it(tmp_path: Path) -> None:
    settings = _build_settings(tmp_path).model_copy(update={"redis_required": True})

    with pytest.raises(RedisUnavailableError, match="REDIS_REQUIRED"):
        create_app(settings=settings)


def test_required_redis_lost_after_start_fails_readiness(tmp_path: Path, mocker) -> None:
    redis = mocker.Mock()
    connect = mocker.patch("brainstorm_agent.api.dependencies.Redis.from_url", return_value=redis)
    app = create_app(settings=_build_settings(tmp_path).model_copy(update={"redis_required": True}))
    client = TestClient(app)
    assert client.get("/readyz").status_code == 200

    redis.ping.side_effect = ConnectionError
    pings = redis.ping.call_count
    assert client.get("/healthz").status_code == 200
    assert redis.ping.call_count == pings
    ready = client.get("/readyz")

    assert ready.status_code == 503
    assert ready.json()["redis"] == "degraded"
    # A Redis that stops answering must not hang the probe or the startup check.
    assert connect.call_args.kwargs == {"socket_connect_timeout": 1.0, "socket_timeout": 1.0}


def test_readiness_stops_waiting_for_a_redis_that_stops_mid_reply(tmp_path: Path, mocker) -> None:
    redis = mocker.Mock()
    mocker.patch("brainstorm_agent.api.dependencies.Redis.from_url", return_value=redis)
    settings = _build_settings(tmp_path).model_copy(
        update={"redis_required": True, "redis_socket_timeout_seconds": 0.2},
    )
    client = TestClient(create_app(settings=settings))
    release = threading.Event()
    redis.ping.side_effect = lambda: release.wait(5)

    started = perf_counter()
    ready = client.get("/readyz")
    elapsed = perf_counter() - started
    release.set()

    assert ready.status_code == 503
    assert ready.json()["redis"] == "degraded"
    assert elapsed < 1


def test_a_stuck_readiness_ping_does_not_delay_the_next_probe(tmp_path: Path, mocker) -> None:
    redis = mocker.Mock()
    mocker.patch("brainstorm_agent.api.dependencies.Redis.from_url", return_value=redis)
    settings = _build_settings(tmp_path).model_copy(
        update={"redis_required": True, "redis_socket_timeout_seconds": 0.5},
    )
    client = TestClient(create_app(settings=settings))
    release = threading.Event()
    redis.ping.side_effect = lambda: release.wait(5)
    assert client.get("/readyz").status_code == 503

    redis.ping.side_effect = None
    ready = client.get("/readyz")
    release.set()

    assert ready.status_code == 200


def test_a_failing_readiness_ping_answers_at_once(tmp_path: Path, mocker) -> None:
    redis = mocker.Mock()
    mocker.patch("brainstorm_agent.api.dependencies.Redis.from_url", return_value=redis)
    settings = _build_settings(tmp_path).model_copy(
        update={"redis_required": True, "redis_socket_timeout_seconds": 5.0},
    )
    client = TestClient(create_app(settings=settings))
    redis.ping.side_effect = ConnectionError

    started = perf_counter()
    ready = client.get("/readyz")

    assert ready.status_code == 503
    assert perf_counter() - started < 1


def test_stuck_readiness_pings_are_capped_per_process(tmp_path: Path, mocker) -> None:
    redis = mocker.Mock()
    mocker.patch("brainstorm_agent.api.dependencies.Redis.from_url", return_value=redis)
    settings = _build_settings(tmp_path).model_copy(
        update={"redis_required": True, "redis_socket_timeout_seconds": 0.1},
    )
    client = TestClient(create_app(settings=settings))
    release = threading.Event()
    redis.ping.side_effect = lambda: release.wait(5)
    pings_at_start = redis.ping.call_count

    statuses = [client.get("/readyz").status_code for _ in range(4)]
    pings = redis.ping.call_count - pings_at_start
    release.set()

    assert statuses == [503, 503, 503, 503]
    assert pings == 2


def test_a_readiness_ping_that_cannot_start_gives_its_slot_back(tmp_path: Path, mocker) -> None:
    redis = mocker.Mock()
    mocker.patch("brainstorm_agent.api.dependencies.Redis.from_url", return_value=redis)
    app = create_app(settings=_build_settings(tmp_path).model_copy(update={"redis_required": True}))
    client = TestClient(app)
    # Only the readiness ping loses its threads: the test client still needs its own.
    no_threads = SimpleNamespace(Event=threading.Event, Thread=mocker.Mock(side_effect=RuntimeError))
    patched = mocker.patch("brainstorm_agent.api.main.threading", no_threads)
    assert [client.get("/readyz").status_code for _ in range(3)] == [503, 503, 503]
    mocker.stop(patched)

    assert client.get("/readyz").status_code == 200


def test_a_probe_waits_for_a_slot_freed_within_its_deadline(tmp_path: Path, mocker) -> None:
    redis = mocker.Mock()
    mocker.patch("brainstorm_agent.api.dependencies.Redis.from_url", return_value=redis)
    settings = _build_settings(tmp_path).model_copy(
        update={"redis_required": True, "redis_socket_timeout_seconds": 0.5},
    )
    client = TestClient(create_app(settings=settings))
    release = threading.Event()
    redis.ping.side_effect = lambda: release.wait(5)
    assert [client.get("/readyz").status_code for _ in range(2)] == [503, 503]

    redis.ping.side_effect = None
    threading.Timer(0.1, release.set).start()

    assert client.get("/readyz").status_code == 200
