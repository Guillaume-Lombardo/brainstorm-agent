"""Drive the authenticated FastAPI application through MCP without a network."""

import asyncio
from typing import Any

import httpx
from mcp import Client

from brainstorm_agent.api.main import create_app
from brainstorm_agent.core.enums import AuthMode, LLMMode
from brainstorm_agent.mcp_server import create_server
from brainstorm_agent.services.auth import hash_api_key
from brainstorm_agent.services.users import UserService
from brainstorm_agent.settings import Settings


def test_framing_session_through_mcp(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("BRAINSTORM_MCP_BASE_URL", "https://example.invalid/api/v1")
    monkeypatch.delenv("BRAINSTORM_MCP_BEARER_TOKEN", raising=False)
    keys = ["first-test-owner", "second-test-owner"]
    settings = Settings(
        database_url=f"sqlite+pysqlite:///{tmp_path / 'mcp.db'}",
        redis_url="redis://localhost:6399",
        llm_mode=LLMMode.FAKE,
        require_human_validation_for_transitions=True,
        enable_auth=True,
        auth_mode=AuthMode.API_KEY,
        auth_api_keys=keys,
    )
    app = create_app(settings)
    with app.state.session_factory() as db:
        for key in keys:
            owner = UserService(db).create(f"{key}@example.invalid", key, "test-password")
            settings.auth_api_key_owners[hash_api_key(key)] = owner.id
        db.commit()

    def connect(key: str) -> Client:
        monkeypatch.setenv("BRAINSTORM_MCP_API_KEY", key)
        return Client(create_server(transport=httpx.ASGITransport(app=app)))

    async def workflow() -> None:
        async with connect(keys[0]) as client:

            async def call(name: str, **kwargs: object) -> dict[str, Any]:
                response = await client.call_tool(name, kwargs)
                assert not response.is_error, response.content
                assert response.structured_content is not None
                return response.structured_content

            session = await call("start_session", title="Reports")
            sid = session["session_id"]
            pitch = "A tool for sales teams to export weekly reports."
            reply = await call(
                "send_turn",
                session_id=sid,
                stage=session["current_stage"],
                content=f"pitch: {pitch}\nclear: Weekly reports\nambiguities: Audience\nmissing: Adoption target",
            )
            assert reply["requires_human_review"]
            document = await call("read_document", session_id=sid)
            assert pitch in document["markdown"]
            assert document["sections"]
            review = reply["pending_review"]
            assert review == (await call("list_sessions"))["items"][0]["pending_human_review"]
            decision = {
                "stage": review["from_stage"],
                "requested_at": review["requested_at"],
                "action": "approve",
            }
            approved = await call("review_stage", session_id=sid, decision=decision)
            assert approved["current_stage"] == review["to_stage"]
            exported = await call("export_deliverable", session_id=sid, format="json")
            payload = exported["result"]["payload"]
            assert payload["documents"][0]["markdown"] == document["markdown"]
            assert len(payload["human_reviews"]) == 1
            blocked = await client.call_tool(
                "export_deliverable",
                {"session_id": sid, "format": "backlog_json"},
            )
            assert blocked.is_error
            assert "409" in blocked.model_dump_json()

        async with connect(keys[1]) as other:
            page = await other.call_tool("list_sessions")
            assert page.structured_content
            assert page.structured_content["total"] == 0
            denied = await other.call_tool("read_document", {"session_id": sid})
            assert denied.is_error
            assert "404" in denied.model_dump_json()

    try:
        asyncio.run(workflow())
    finally:
        app.state.engine.dispose()
