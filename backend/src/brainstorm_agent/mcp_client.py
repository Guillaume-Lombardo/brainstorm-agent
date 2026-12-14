"""HTTP boundary for the local stdio server."""

from base64 import b64encode
from http import HTTPStatus

import httpx
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import AnyHttpUrl, BaseModel, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from brainstorm_agent.api.schemas import PostMessageRequest
from brainstorm_agent.core.application import TURN_LOCKED_MESSAGE
from brainstorm_agent.core.enums import ConflictReason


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


class Archive(BaseModel):
    """ZIP bytes encoded for JSON transport."""

    zip_base64: str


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
        """Read a resource or post a command once, leaving the turn deadline to the API.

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
        headers = {}
        credential = self.settings.api_key or self.settings.bearer_token
        if credential:
            value = credential.get_secret_value()
            headers = {"X-API-Key": value} if self.settings.api_key else {"Authorization": f"Bearer {value}"}
        timeout = httpx.Timeout(10, read=None if isinstance(payload, PostMessageRequest) else 30)
        try:
            async with httpx.AsyncClient(
                base_url=str(self.settings.base_url),
                transport=self.transport,
                timeout=timeout,
            ) as client:
                response = await client.request(
                    "POST" if payload is not None else "GET",
                    f"sessions{path}",
                    headers=headers,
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
            if schema is Archive:
                result = schema.model_validate({"zip_base64": b64encode(response.content).decode("ascii")})
            else:
                result = schema.model_validate_json(response.content)
        except ValueError:
            message = "Unexpected session API response."
            raise ToolError(message) from None
        if credential and (
            credential.get_secret_value().encode() in response.content
            or credential.get_secret_value() in result.model_dump_json()
        ):
            message = "Unsafe session API response."
            raise ToolError(message)
        return result
