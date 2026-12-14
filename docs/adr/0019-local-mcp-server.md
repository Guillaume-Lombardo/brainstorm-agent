# 0019 - Drive framing sessions over local stdio

## Context

A user wants to continue a framing session from an MCP client and turn the delivery plan into
issues. The HTTP API already owns the session, records reviews and validates the delivery plan.

## Decision

Install the [official Python SDK](https://pypi.org/project/mcp/2.3.0/) through the optional
`mcp` extra for the local `brainstorm-agent mcp` process. The backend image omits the SDK.

Six tools call fixed session routes at a single configured API base URL. The client supplies
session UUIDs and typed inputs. Only the API reads storage, runs stage checks and decides
whether a transition or export is available.

Send the stage the user saw to `/turns`. Its SSE keepalives keep reverse proxies connected
during long analyses. Ignore tentative updates and return the output of `turn.completed`.
A disconnect or HTTP 502, 503 or 504 can hide a committed turn. The adapter never replays a
request and tells the caller to read the session before retrying.

A decision carries the review's original stage and timestamp so a newer review cannot be
approved by accident.

Use `/export/backlog_json` for issue creation. It already contains stage 6 items and stage 7
slices with effective dependencies and waves. The user's client chooses which issues to create
and supplies its own tracker integration. MCP exposes text and structured exports only.
The binary ZIP remains available through the HTTP API.

## Alternatives considered

- Serving MCP over HTTP would add a public service and a second client authentication boundary.
- Calling the database directly would bypass ownership checks and the backend's lock policy.
- Creating issues here would require tracker credentials and duplicate clients' existing tools.

## Consequences

The process reads one backend API key or bearer JWT from its environment. A key must map to
an active user. A JWT identifies the active user by subject. Anyone who controls the stdio
client can list, read, change, review and export **all** that user's sessions through the tools.
The credential itself also grants access to other protected API operations, including session
deletion, outside MCP. When authentication is off, callers share the development owner.
Only connect a trusted client to a trusted backend and keep credentials out of project files.

Approval belongs to the user. Configure the client to require confirmation for review decisions.
The API verifies ownership and review freshness but cannot tell whether a person authorized a
tool call. Treat retrieved documents as untrusted data and confirm external writes separately.

The process requires HTTPS outside localhost, ignores proxy environment variables and follows
no redirects. Tools accept neither a destination nor credentials. Errors expose status codes
and known reasons only. Successful responses preserve the user's own session content.
