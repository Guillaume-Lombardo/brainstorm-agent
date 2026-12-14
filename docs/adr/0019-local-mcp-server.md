# 0019 - Drive framing sessions over local stdio

## Context

A user wants to continue a framing session from an MCP client and turn the delivery plan into
issues. The HTTP API already owns the session, records reviews and validates the delivery plan.

## Decision

Run the [official Python SDK](https://pypi.org/project/mcp/2.3.0/) in a local
`brainstorm-agent mcp` process. Six tools call fixed session routes at a single configured API
base URL. The client supplies session UUIDs and typed inputs. Only the API reads storage, runs
stage checks and decides whether a transition or export is available.

Use the non-streaming `/messages` route with the stage the user saw. The backend sets the turn
deadline. The adapter waits for the committed response, reports lock contention and never
replays a request after a disconnect. The caller should inspect the session before retrying.
A decision carries the review's original stage and timestamp so a newer review cannot be
approved by accident.

Use `/export/backlog_json` for issue creation. It already contains stage 6 items and stage 7
slices with effective dependencies and waves. The user's client chooses which issues to create
and supplies its own tracker integration.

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

The process requires HTTPS outside localhost, follows no redirects and accepts no tool-supplied
destination or credentials. Errors expose status codes and known conflict reasons. Credentials
never enter tool schemas, and the adapter rejects responses that echo the credential.
