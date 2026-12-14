"""HTTP boundary for the local stdio server."""

import re
from contextlib import suppress
from http import HTTPStatus
from typing import TYPE_CHECKING
from uuid import UUID

import httpx
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import AnyHttpUrl, BaseModel, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from brainstorm_agent.api.schemas import PostMessageRequest, PostMessageResponse
from brainstorm_agent.core.application import TURN_LOCKED_MESSAGE, TurnCompleted, TurnError, TurnStarted
from brainstorm_agent.core.enums import ConflictReason

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

UNKNOWN_TURN = (
    "Turn outcome unknown. "
    "Read the session (export_deliverable format=json, which lists the messages) before retrying."
)


class MCPSettings(BaseSettings):
    """Client-only environment. Never load a project's backend credentials."""

    model_config = SettingsConfigDict(env_prefix="BRAINSTORM_MCP_", env_ignore_empty=True)
    base_url: AnyHttpUrl
    api_key: SecretStr | None = None
    bearer_token: SecretStr | None = None

    @model_validator(mode="after")
    def check_destination(self) -> MCPSettings:
        """Check the destination before attaching any credentials.

        Returns:
            MCPSettings: Valid client configuration.

        Raises:
            ValueError: Ambiguous credentials or unsafe URL.
        """
        url = self.base_url
        if url.username or url.password or url.query or url.fragment:
            message = "Supply the API base URL without credentials, query or fragment."
            raise ValueError(message)
        if self.api_key and self.bearer_token:
            message = "Choose only one authentication method."
            raise ValueError(message)
        if url.scheme != "https" and url.host not in {"localhost", "127.0.0.1", "[::1]"}:
            message = "Use HTTPS outside localhost."
            raise ValueError(message)
        return self


def _failure(response: httpx.Response) -> str:
    """Expose stable status codes and known conflict reasons only.

    Args:
        response (httpx.Response): Failed HTTP request's response.

    Returns:
        str: Safe message for the caller.
    """
    status = response.status_code
    if status == HTTPStatus.SERVICE_UNAVAILABLE:
        return f"HTTP {status}. {TURN_LOCKED_MESSAGE}"
    if status == HTTPStatus.CONFLICT:
        try:
            body = response.json()
        except ValueError:
            body = None
        raw = body.get("reason") if isinstance(body, dict) else None
        reason = ConflictReason.from_string(raw) if isinstance(raw, str) else ConflictReason.CONFLICT
        return f"HTTP {status} ({reason}). Read the session again before continuing."
    return f"Session API request failed (HTTP {status})."


async def _sse_lines(response: httpx.Response) -> AsyncIterator[str]:
    """Split only on CRLF, CR and LF, preserving Unicode separators in JSON.

    Args:
        response (httpx.Response): Open turn stream.

    Yields:
        str: One complete SSE line without its terminator.
    """
    partial: list[str] = []
    after_cr = False
    async for text in response.aiter_text():
        chunk = text.removeprefix("\n") if after_cr else text
        after_cr = chunk.endswith("\r")
        *lines, tail = re.split(r"\r\n?|\n", chunk)
        for line in lines:
            partial.append(line)
            yield "".join(partial)
            partial.clear()
        if tail:
            partial.append(tail)


async def _turn_events(response: httpx.Response) -> AsyncIterator[TurnStarted | TurnCompleted | TurnError]:
    """Read the start and terminal events, ignoring comments and tentative updates.

    Args:
        response (httpx.Response): Open turn stream.

    Yields:
        TurnStarted | TurnCompleted | TurnError: Validated turn event.
    """
    event = ""
    data: list[str] = []
    async for line in _sse_lines(response):
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
        elif not line:
            if event == "turn.started":
                yield TurnStarted.model_validate_json("\n".join(data))
            elif event == "turn.completed":
                yield TurnCompleted.model_validate_json("\n".join(data))
            elif event == "error":
                yield TurnError.model_validate_json("\n".join(data))
            event = ""
            data.clear()


class SessionAPI:
    """Send only fixed session requests to the configured backend."""

    def __init__(self, settings: MCPSettings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        """Bind credentials once, outside the tool arguments.

        Args:
            settings (MCPSettings): Local process configuration.
            transport (httpx.AsyncBaseTransport | None): Optional in-process transport.
        """
        self.settings = settings
        self.transport = transport

    async def request[T: BaseModel](
        self,
        path: str,
        schema: type[T],
        *,
        params: dict[str, int | bool] | None = None,
        payload: BaseModel | None = None,
    ) -> T:
        """Read a resource or post a JSON command once.

        Args:
            path (str): Relative session route.
            schema (type[T]): Expected response shape.
            params (dict[str, int | bool] | None): List filters.
            payload (BaseModel | None): Request body for a POST.

        Returns:
            T: Validated tool output.

        Raises:
            ToolError: HTTP failure, unexpected response or lost connection.
        """
        try:
            async with self._client() as client:
                response = await client.request(
                    "POST" if payload is not None else "GET",
                    f"sessions{path}",
                    params=params,
                    json=payload.model_dump(mode="json", exclude_none=True, exclude_unset=True)
                    if payload
                    else None,
                )
        except httpx.HTTPError, ValueError, OSError:
            message = "Session API connection failed. Check the session before retrying."
            raise ToolError(message) from None
        if not response.is_success:
            raise ToolError(_failure(response))
        try:
            return schema.model_validate_json(response.content)
        except ValueError:
            message = "Unexpected session API response."
            raise ToolError(message) from None

    async def send_turn(self, session_id: UUID, payload: PostMessageRequest) -> PostMessageResponse:
        """Submit one turn over the backend's live stream without replaying it.

        Args:
            session_id (UUID): Session to continue.
            payload (PostMessageRequest): Stage and user input.

        Returns:
            PostMessageResponse: Committed turn.

        Raises:
            ToolError: The request failed or its outcome is unknown.
        """
        turn_id = None
        with suppress(httpx.HTTPError, ValueError, OSError):
            async with (
                self._client() as client,
                client.stream(
                    "POST",
                    f"sessions/{session_id}/turns",
                    headers={"Accept": "text/event-stream"},
                    json=payload.model_dump(mode="json", exclude_none=True, exclude_unset=True),
                    timeout=httpx.Timeout(10, read=60),
                ) as response,
            ):
                if response.status_code in {
                    HTTPStatus.BAD_GATEWAY,
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    HTTPStatus.GATEWAY_TIMEOUT,
                }:
                    message = f"HTTP {response.status_code}. {UNKNOWN_TURN}"
                    raise ToolError(message)
                if not response.is_success:
                    await response.aread()
                    raise ToolError(_failure(response))
                async for event in _turn_events(response):
                    if isinstance(event, TurnStarted):
                        turn_id = UUID(event.turn_id)
                    elif isinstance(event, TurnCompleted):
                        return PostMessageResponse.model_validate(event.output, from_attributes=True)
                    elif event.message == TURN_LOCKED_MESSAGE:
                        raise ToolError(TURN_LOCKED_MESSAGE)
                    else:
                        message = (
                            f"Turn failed ({event.reason or event.code}). "
                            "Read the session (export_deliverable format=json) before retrying."
                        )
                        raise ToolError(message)
        message = f"Turn ID {turn_id}. {UNKNOWN_TURN}" if turn_id else UNKNOWN_TURN
        raise ToolError(message)

    def _client(self) -> httpx.AsyncClient:
        """Create a direct connection to the configured destination.

        Returns:
            httpx.AsyncClient: Client with the owner's authentication headers.
        """
        headers = {}
        credential = self.settings.api_key or self.settings.bearer_token
        if credential:
            value = credential.get_secret_value()
            headers = {"X-API-Key": value} if self.settings.api_key else {"Authorization": f"Bearer {value}"}
        return httpx.AsyncClient(
            base_url=str(self.settings.base_url),
            transport=self.transport,
            headers=headers,
            timeout=httpx.Timeout(10, read=30),
            trust_env=False,
        )
