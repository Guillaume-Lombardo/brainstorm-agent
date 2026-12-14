"""Public MCP tools exercised through a recording HTTP transport."""

import asyncio
import json
from base64 import b64decode
from uuid import uuid4

import httpx
import pytest
from mcp import Client
from mcp.types import CallToolResult  # noqa: TC002

from brainstorm_agent.mcp_server import create_server

SID = str(uuid4())
PITCH = "stage_0_pitch"
SESSION = {
    "session_id": SID,
    "title": "Reports",
    "archived": False,
    "current_stage": PITCH,
    "pending_human_review": None,
}
BASE = "https://example.invalid/custom/sessions"
REVIEW = {"stage": PITCH, "requested_at": "2026-01-02T03:04:05.123456Z", "note": "Scope checked"}


@pytest.fixture
def call(monkeypatch):
    monkeypatch.setenv("BRAINSTORM_MCP_BASE_URL", "https://example.invalid/custom/")
    monkeypatch.setenv("BRAINSTORM_MCP_API_KEY", "local-test-key")
    monkeypatch.delenv("BRAINSTORM_MCP_BEARER_TOKEN", raising=False)

    async def invoke(name, arguments, response) -> tuple[list[httpx.Request], CallToolResult]:
        requests = []

        def send(request) -> httpx.Response:
            requests.append(request)
            if isinstance(response, Exception):
                raise response
            return response

        server = create_server(transport=httpx.MockTransport(send))
        async with Client(server) as client:
            result = await client.call_tool(name, arguments)
        assert "local-test-key" not in result.model_dump_json()
        return requests, result

    return lambda *args: asyncio.run(invoke(*args))


def test_list_sessions_with_pagination(call):
    page = {"items": [SESSION], "total": 3, "offset": 1, "limit": 1}
    (request,), result = call(
        "list_sessions",
        {"offset": 1, "limit": 1, "include_archived": True},
        httpx.Response(200, json=page),
    )
    assert request.method == "GET"
    assert request.url.path == "/custom/sessions"
    assert dict(request.url.params) == {"offset": "1", "limit": "1", "include_archived": "true"}
    assert request.headers["X-API-Key"] == "local-test-key"
    assert result.structured_content == page


def test_start_session_with_bearer(call, monkeypatch):
    monkeypatch.delenv("BRAINSTORM_MCP_API_KEY")
    monkeypatch.setenv("BRAINSTORM_MCP_BEARER_TOKEN", "local-test-key")
    metadata = {"title": "Reports", "language": "fr"}
    (request,), result = call(
        "start_session",
        metadata,
        httpx.Response(201, json={**SESSION, "message": "Bonjour"}),
    )
    assert request.method == "POST"
    assert request.url == BASE
    assert request.headers["Authorization"] == "Bearer local-test-key"
    assert "X-API-Key" not in request.headers
    assert json.loads(request.content) == metadata
    assert result.structured_content["message"] == "Bonjour"


def test_send_turn_preserves_guard_and_questions(call):
    answer = {"question_id": "q", "question": "Who?", "option": "Staff", "stage": PITCH}
    turn = {"stage": PITCH, "answers": [answer], "content": "Staff need reports"}
    reply = {
        **SESSION,
        "processed_stage": PITCH,
        "stage_clear_enough": False,
        "assistant_message": "When?",
        "summary": "Reports",
        "facts": [],
        "assumptions": [],
        "decisions": [],
        "uncertainties": [],
        "open_questions": [{"question": "When?", "id": "q2"}],
        "risks": [],
        "step_markdown": "# Reports",
        "transition_decision_reason": "Missing schedule",
        "next_stage": None,
    }
    (request,), result = call("send_turn", {"session_id": SID, **turn}, httpx.Response(200, json=reply))
    assert request.url == f"{BASE}/{SID}/messages"
    assert request.method == "POST"
    assert request.extensions["timeout"]["read"] is None
    assert json.loads(request.content) == turn
    assert result.structured_content["open_questions"][0]["id"] == "q2"
    assert result.structured_content["assistant_message"] == "When?"
    assert not result.structured_content["stage_clear_enough"]


def test_read_document(call):
    document = {
        "session_id": SID,
        "stage": PITCH,
        "version": 1,
        "summary": "Reports",
        "markdown": "# Reports",
        "sections": [{"kind": "summary", "heading": "Reports"}],
    }
    (request,), result = call("read_document", {"session_id": SID}, httpx.Response(200, json=document))
    assert request.method == "GET"
    assert request.url == f"{BASE}/{SID}/document"
    assert result.structured_content["sections"][0]["heading"] == "Reports"
    assert result.structured_content["markdown"] == "# Reports"


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_review_targets_only_the_decision_shown(call, action):
    decision = {**REVIEW, "action": action}
    (request,), result = call(
        "review_stage",
        {"session_id": SID, "decision": decision},
        httpx.Response(200, json=SESSION),
    )
    assert request.url == f"{BASE}/{SID}/review"
    assert request.method == "POST"
    assert json.loads(request.content) == decision
    assert result.structured_content["pending_human_review"] is None


@pytest.mark.parametrize(
    ("format", "payload"),
    [
        ("markdown", {"session_id": SID, "markdown": "# Reports"}),
        ("json", {"session_id": SID, "payload": {"messages": []}}),
        ("slice_specs", {"available": True, "specs": {"reports.md": "# Reports"}}),
    ],
)
def test_export_formats(call, format, payload):
    (request,), result = call(
        "export_deliverable",
        {"session_id": SID, "format": format},
        httpx.Response(200, json=payload),
    )
    assert request.method == "GET"
    assert request.url == f"{BASE}/{SID}/export/{format}"
    assert result.structured_content["result"] == payload


def test_export_validated_delivery_plan(call):
    plan = {
        "backlog": {"mvp_user_stories": [{"id": "story", "statement": "Export CSV"}]},
        "slices": [
            {
                "id": "reports",
                "goal": "CSV",
                "wave": 1,
                "backlog_item_ids": ["story"],
                "dependencies": ["slice-0"],
            },
        ],
        "waves": [["slice-0"], ["reports"]],
    }
    (request,), result = call(
        "export_deliverable",
        {"session_id": SID, "format": "backlog_json"},
        httpx.Response(200, json=plan),
    )
    assert request.url == f"{BASE}/{SID}/export/backlog_json"
    exported = result.structured_content["result"]
    assert exported["backlog"]["mvp_user_stories"][0]["id"] == exported["slices"][0]["backlog_item_ids"][0]
    assert exported["waves"] == plan["waves"]
    assert exported["slices"][0]["dependencies"] == ["slice-0"]


def test_export_archive(call):
    (request,), result = call(
        "export_deliverable",
        {"session_id": SID, "format": "archive"},
        httpx.Response(200, content=b"PK\xff"),
    )
    assert request.url == f"{BASE}/{SID}/export/archive"
    assert b64decode(result.structured_content["result"]["zip_base64"]) == b"PK\xff"


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(409, json={"detail": "local-test-key", "reason": "stage_changed"}), "stage_changed"),
        (httpx.Response(401, text="local-test-key"), "401"),
        (httpx.ReadError("local-test-key"), "connection"),
        (httpx.Response(200, json={**SESSION, "message": "local-test-key"}), "response"),
        (httpx.Response(307, headers={"Location": "https://other.invalid"}), "307"),
    ],
)
def test_safe_failures_without_retries(call, response, message, caplog):
    (request,), result = call("start_session", {"title": "Reports"}, response)
    assert request.url == BASE
    assert result.is_error
    assert message in result.content[0].text
    assert "local-test-key" not in caplog.text


def test_locked_turn_reports_contention_without_replaying(call):
    (request,), result = call(
        "send_turn",
        {"session_id": SID, "stage": PITCH, "content": "Staff need reports"},
        httpx.Response(503, text="local-test-key"),
    )
    assert request.url == f"{BASE}/{SID}/messages"
    assert result.is_error
    assert "busy" in result.content[0].text


def test_invalid_session_cannot_change_route(call):
    requests, result = call("read_document", {"session_id": "../../metrics"}, httpx.Response(200))
    assert not requests
    assert result.is_error
