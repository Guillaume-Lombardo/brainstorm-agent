"""Public MCP tools exercised through a recording HTTP transport."""

import asyncio
import json
from collections.abc import AsyncIterator  # ruff: ignore[typing-only-standard-library-import]
from uuid import uuid4

import httpx
import pytest
from mcp import Client
from mcp.types import CallToolResult  # ruff: ignore[typing-only-third-party-import]

from brainstorm_agent.core.application import TURN_LOCKED_MESSAGE
from brainstorm_agent.mcp_server import create_server

SID = str(uuid4())
TURN_ID = str(uuid4())
RETRY_GUIDANCE = (
    "Read the session (export_deliverable format=json, which lists the messages) before retrying."
)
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


@pytest.mark.parametrize("arguments", [{"offset": -1}, {"limit": 0}, {"limit": 101}])
def test_invalid_pagination_never_reaches_api(call, arguments):
    requests, result = call("list_sessions", arguments, httpx.Response(422))
    assert not requests
    assert result.is_error


def test_start_session(call):
    metadata = {"title": "Reports", "language": "fr"}
    (request,), result = call(
        "start_session",
        metadata,
        httpx.Response(201, json={**SESSION, "message": "Bonjour"}),
    )
    assert request.method == "POST"
    assert request.url == BASE
    assert json.loads(request.content) == metadata
    assert result.structured_content["message"] == "Bonjour"


async def _fragmented_stream(stream: str) -> AsyncIterator[bytes]:  # ruff: ignore[unused-async]
    # Split both CRLF and multibyte UTF-8 characters across reads.
    for byte in stream.encode():
        yield bytes([byte])


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_send_turn_preserves_guard_and_questions(call, newline):
    answer = {"question_id": "q", "question": "Who?", "option": "Staff", "stage": PITCH}
    turn = {"stage": PITCH, "answers": [answer], "content": "Staff need reports"}
    reply = {
        **SESSION,
        "processed_stage": PITCH,
        "stage_clear_enough": False,
        "assistant_message": "When?",
        "summary": "Reports\u2028weekly\u2029for\u0085staff",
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
    event = {"type": "turn.completed", "turn_id": "t1", "language": "en", "output": reply}
    delta = {"type": "message.delta", "delta": "draft\u2028\u2029event: error\u0085\u0085"}
    stream = (
        f"event: message.delta\ndata: {json.dumps(delta, ensure_ascii=False)}\n\n: keepalive\n\n"
        f"event: turn.completed\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
    ).replace("\n", newline)
    response = httpx.Response(200, content=_fragmented_stream(stream))
    (request,), result = call("send_turn", {"session_id": SID, **turn}, response)
    assert request.url == f"{BASE}/{SID}/turns"
    assert request.headers["accept"] == "text/event-stream"
    assert request.method == "POST"
    assert json.loads(request.content) == turn
    assert not result.is_error
    assert result.structured_content["summary"] == reply["summary"]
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


def test_archive_is_not_an_mcp_export(call):
    requests, result = call(
        "export_deliverable",
        {"session_id": SID, "format": "archive"},
        httpx.Response(200, content=b"PK"),
    )
    assert not requests
    assert result.is_error


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"code": "conflict", "reason": "stage_changed", "message": "local-test-key"}, "stage_changed"),
        ({"code": "turn_failed", "message": "local-test-key"}, "turn_failed"),
        ({"code": "turn_failed", "message": TURN_LOCKED_MESSAGE}, "busy"),
    ],
)
def test_turn_error_discards_untrusted_detail(call, caplog, payload, expected):
    error = {"type": "error", **payload}
    (_,), result = call(
        "send_turn",
        {"session_id": SID, "stage": PITCH, "content": "Staff need reports"},
        httpx.Response(200, text=f"event: error\ndata: {json.dumps(error)}\n\n"),
    )
    assert result.is_error
    assert expected in result.content[0].text
    assert "local-test-key" not in caplog.text


async def _interrupted_stream(failure) -> AsyncIterator[bytes]:  # ruff: ignore[unused-async]
    started = {"type": "turn.started", "turn_id": TURN_ID, "stage": PITCH}
    yield f"event: turn.started\ndata: {json.dumps(started)}\n\n".encode()
    if failure:
        raise failure("local-test-key")


@pytest.mark.parametrize("failure", [httpx.ReadError, httpx.ReadTimeout, None])
def test_interrupted_turn_reports_started_id(call, failure):
    (request,), result = call(
        "send_turn",
        {"session_id": SID, "stage": PITCH, "content": "Staff need reports"},
        httpx.Response(200, content=_interrupted_stream(failure)),
    )
    assert result.is_error
    assert "unknown" in result.content[0].text
    assert TURN_ID in result.content[0].text
    assert RETRY_GUIDANCE in result.content[0].text
    assert request.extensions["timeout"]["connect"] == 10
    assert request.extensions["timeout"]["read"] == 60


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(
            200,
            text='event: turn.started\ndata: {"turn_id":"local-test-key","stage":"stage_0_pitch"}\n\n',
        ),
        httpx.Response(200, text=": keepalive\n\n"),
        *[httpx.Response(status, text="local-test-key") for status in (502, 503, 504)],
    ],
)
def test_unknown_turn_outcome_requires_read_before_retry(call, response):
    (request,), result = call(
        "send_turn",
        {"session_id": SID, "stage": PITCH, "content": "Staff need reports"},
        response,
    )
    assert result.is_error
    assert "unknown" in result.content[0].text
    assert RETRY_GUIDANCE in result.content[0].text
    assert request.url == f"{BASE}/{SID}/turns"


def test_invalid_session_cannot_change_route(call):
    requests, result = call("read_document", {"session_id": "../../metrics"}, httpx.Response(200))
    assert not requests
    assert result.is_error
