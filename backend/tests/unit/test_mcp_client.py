"""Client configuration and HTTP behaviour independent of tool dispatch."""

import asyncio

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import AnyHttpUrl, ValidationError

from brainstorm_agent.api.schemas import ExportMarkdownResponse
from brainstorm_agent.mcp_client import MCPSettings, SessionAPI

BASE = AnyHttpUrl("https://example.invalid/custom/")


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    monkeypatch.delenv("BRAINSTORM_MCP_API_KEY", raising=False)
    monkeypatch.delenv("BRAINSTORM_MCP_BEARER_TOKEN", raising=False)


def test_ipv6_loopback_allows_http():
    assert MCPSettings(base_url=AnyHttpUrl("http://[::1]:8000/api/v1")).base_url.host == "[::1]"


def test_localhost_subdomain_requires_https():
    with pytest.raises(ValidationError, match="Use HTTPS"):
        MCPSettings(base_url=AnyHttpUrl("http://localhost.example"))


def test_environment_proxies_cannot_receive_credentials(monkeypatch):
    for name in ("http_proxy", "all_proxy", "no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BRAINSTORM_MCP_API_KEY", "local-test-key")

    async def fetch() -> None:
        requests = []

        async def receive(reader, writer) -> None:
            requests.append(await reader.readuntil(b"\r\n\r\n"))
            writer.write(b'HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n{"session_id":"s","markdown":"ok"}')
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        async with await asyncio.start_server(receive, "127.0.0.1", 0) as server:
            base = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            settings = MCPSettings(base_url=AnyHttpUrl(f"{base}/custom"))
            monkeypatch.setenv("HTTP_PROXY", base)
            monkeypatch.setenv("ALL_PROXY", base)
            await SessionAPI(settings).request("/s/export/markdown", ExportMarkdownResponse)
        # A proxy would receive the absolute URL instead of the origin path.
        (request,) = requests
        assert request.startswith(b"GET /custom/sessions/s/export/markdown HTTP/1.1")
        assert b"X-API-Key: local-test-key" in request

    asyncio.run(fetch())


def test_bearer_auth_preserves_user_text(monkeypatch):
    monkeypatch.setenv("BRAINSTORM_MCP_BEARER_TOKEN", "local-test-key")

    def send(request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer local-test-key"
        assert "X-API-Key" not in request.headers
        return httpx.Response(200, json={"session_id": "s", "markdown": "Note: local-test-key"})

    api = SessionAPI(MCPSettings(base_url=BASE), httpx.MockTransport(send))
    result = asyncio.run(api.request("/s/export/markdown", ExportMarkdownResponse))
    assert result.markdown == "Note: local-test-key"


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(409, json={"detail": "local-test-key", "reason": "stage_changed"}), "stage_changed"),
        (httpx.Response(401, text="local-test-key"), "401"),
        (httpx.ReadError("local-test-key"), "connection"),
        (httpx.Response(307, headers={"Location": "https://other.invalid"}), "307"),
    ],
)
def test_safe_failures_without_retries(response, message, caplog):
    requests = []

    def send(request) -> httpx.Response:
        requests.append(request)
        if isinstance(response, Exception):
            raise response
        return response

    api = SessionAPI(MCPSettings(base_url=BASE), httpx.MockTransport(send))
    with pytest.raises(ToolError, match=message) as error:
        asyncio.run(api.request("/s/export/markdown", ExportMarkdownResponse))
    (request,) = requests
    assert request.url == "https://example.invalid/custom/sessions/s/export/markdown"
    assert "local-test-key" not in str(error.value)
    assert "local-test-key" not in caplog.text
