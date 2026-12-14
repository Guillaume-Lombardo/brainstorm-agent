"""Discover the installed CLI's tools over real stdio."""

import asyncio
import sys

from mcp import Client, StdioServerParameters


def test_mcp_cli_stdio() -> None:
    command = StdioServerParameters(
        command=sys.executable,
        args=["-m", "brainstorm_agent.cli", "mcp"],
        env={"BRAINSTORM_MCP_BASE_URL": "http://127.0.0.1:8000/api/v1", "LLM_MODE": "invalid"},
    )

    async def discover() -> None:
        async with Client(command) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert set(tools) == {
                "list_sessions",
                "start_session",
                "send_turn",
                "read_document",
                "review_stage",
                "export_deliverable",
            }
            assert "user's decision" in (tools["review_stage"].description or "")
            assert "export_deliverable format=json" in (tools["send_turn"].description or "")
            for name in ("list_sessions", "read_document", "export_deliverable"):
                hints = tools[name].annotations
                assert hints is not None
                assert hints.read_only_hint is True
            review = tools["review_stage"].annotations
            assert review is not None
            assert review.destructive_hint is True
            assert all(tool.output_schema for tool in tools.values())

    asyncio.run(discover())
