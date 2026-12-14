# brainstorm-agent reference

## What it does

A session takes a project through eight stages in a fixed order. The API uses these identifiers in
turns, document URLs, and exports.

| Stage | Deliverable |
|---|---|
| `stage_0_pitch` | Project pitch, what is clear, and what needs clarification |
| `stage_1_problem_framing` | Problem, actors, objectives, boundaries, and success criteria |
| `stage_2_user_story_mapping` | Workflow, capabilities, stories, and MVP scope |
| `stage_3_event_storming` | Events, commands, actors, and aggregates, or a reason to omit the exercise |
| `stage_4_impact_mapping` | Goals, actors, impacts, and the deliverables that support them |
| `stage_5_risk_storming` | Risks and the investigations that address them |
| `stage_6_backlog_synthesis` | Actionable backlog based on the earlier stages |
| `stage_7_delivery_slicing` | Walking skeleton, delivery slices, dependency waves, and integration scenarios |

Each substantive turn updates the stage summary, facts, assumptions, decisions, risks,
uncertainties, and questions. Stage checks determine readiness from the stored answers.
Unconfirmed proposals, unresolved contradictions, and blocking questions can keep a gate open.
At the pitch stage the assistant derives what is clear, ambiguous, and missing from the pitch and
records these fields for the user to correct. The five-word minimum counts the user's own
words typed, added in comments, or selected as pitch answers. Stage 0 keeps this wording in
`user_pitch` across turns and reopenings. Free text and selected pitch answers add to it.
A direct edit of `pitch_summary` or a line labelled `pitch:` or `summary:` replaces it.
A label on its own takes the following lines up to the next recognized label or the first
blank line after its content starts. Analysis fields, recognized help requests and copied
confirmation questions add no words. Older sessions without `user_pitch` use the saved pitch
summary. Assistant text pasted into a longer message and differently phrased help requests
can still count, but a gap the assistant reports in the audience, problem, or outcome keeps
the stage open. File layout, separators and other implementation details can wait if the
audience, problem and desired outcome are clear and consistent.

Each objective needs a numeric target, such as a 20% drop in delays, a reduction from 8 to 3
errors per month, or a wait below 5 minutes. A common unit can follow a number without a
space, as in `200ms`, `24h` or `10k`. Dates, fiscal years, quarters, half-years, marked
versions such as `v2`, ordinals, and digits in names like `B2B`, `OAuth2` or `2FA` do not
qualify. An incidental group size such as “the 4 accountants” is not a target. A standalone
quantity with a unit or an explicit threshold can qualify. This heuristic can miss counts
that resemble years.

Relevant event storming requires both domain events and aggregates. At risk storming, supply
impact and probability for each risk alongside mitigation and follow-up. Empty backlog items
cannot satisfy the backlog checks. A backlog link to a duplicated
risk ID names the ID to fix in stage 5. Each backlog item needs a distinct ID across MVP stories,
risk spikes, and cross-cutting work. To fix a collision, retract the old ID and give the affected
items distinct IDs. When several lists share the ID, only lists supplied in the update lose it.
An ID confined to a single list can be retracted without resending the list.
When correcting a saved risk, name its ID and the desired change, for example
`Raise R2 impact to high. Keep its probability unchanged.` Check the proposed wording
and choose whether to keep or replace each recorded impact, probability, mitigation
or action. A pending change blocks advancement. Free text can propose a value.
Confirm each change explicitly, even for an empty attribute or a suggested register.
Ambiguous targets require clarification. Resolve duplicate IDs before editing them.
For a question previously marked unknown, acknowledge that specific question once
you have checked the register. This supplies no missing values and cannot bypass
a required check.

A question with `risk_choice` includes the risk ID, attribute, current value and
candidates. Send the exact displayed option, question and current question ID in
`answers`. The first option keeps the saved value. Sending `unknown: true` without
an option leaves the question open. A replacement question needs a fresh choice.
Direct stage edits remain available. Check initial records and new risks before
approval, as their first values still depend on extraction.

A register question can carry a `risk_ref` identifying its `risk_id` and
`attribute`. Use the exact question ID for ordinary register questions, including
older questions without a reference. Editing that attribute
directly can settle the question. Unassigned questions and explicit unknowns
still require an answer.

Risk facts can include `risk_ref` with `risk_id`, `attribute` and the recorded
`value`. A fact about R1's impact survives a change to its probability or
the removal of R4. In `partial_fields.risks_by_category`, each `risk_gaps`
entry identifies its risk, attribute and reason. Older, unassigned reasons
remain in `detail`. Both kinds of gap block approval. Choose the matching
**Resolved** option on the current coverage question to close one gap.
Send its exact question ID and option. An unrelated answer, a repeated
register or an additional risk cannot confirm an older gap on your behalf.
A change to the specific attribute or withdrawing that risk retires its
associated gaps. The server still checks required values independently.

An accepted stage advances to the next one in order. Accepting delivery slicing completes the
workflow. A [human review](#human-review-gate) can be required before each transition.

The workspace requests an automatic opening only for a stage after the pitch with no saved state.
That rule also applies when an earlier stage is reapproved. A benchmark run from problem framing
can save that stage's state before its first turn, so the workspace skips its opening.

An opening can propose answers based on earlier stages. A proposal becomes part of the confirmed
framing only when the user confirms or replaces it. Reopening an earlier stage marks downstream
stages stale and preserves their documents for review.

## Setup

### Run the backend directly

Run the Python CLI from `backend/`. It reads `.env` in the working directory. Start with the
[environment template](../backend/.env.template) for a Compose-like configuration, or use these
overrides to run with SQLite and the deterministic offline provider.

```bash
cd backend
uv sync --group dev
LLM_MODE=fake DATABASE_URL=sqlite+pysqlite:///./brainstorm_agent.db uv run brainstorm-agent serve
```

Without Redis, keep local development to a single worker. See [health and logs](#health-and-logs)
for the degraded behavior. To serve through Uvicorn directly, use the factory
`brainstorm_agent.api.main:create_app` with `--factory` and set the bind address on its CLI.

Use `uv run brainstorm-agent migrate --revision head` with `AUTO_CREATE_SCHEMA=false` for an
existing database managed by Alembic. Follow the [frontend guide](../frontend/README.md) to start
the workspace without Docker or regenerate its API types with `pnpm generate:api` from `frontend/`.
See [Contributing](../CONTRIBUTING.md) for the repository's validation workflow.

### Local MCP server

Run `uv sync --locked --extra mcp` in `backend/` and let a trusted MCP client launch
`brainstorm-agent mcp` over stdio. Replace the executable path below with the absolute path in
that checkout. The command reads the process environment only. Set `BRAINSTORM_MCP_BASE_URL`
to the application API, including its prefix (e.g. `http://127.0.0.1:8000/api/v1`). Use HTTPS
outside localhost. Forward either `BRAINSTORM_MCP_API_KEY` for a key mapped to your active user
or `BRAINSTORM_MCP_BEARER_TOKEN` for an existing backend JWT without the Bearer prefix.
Omit both for local development with authentication off. Keep secrets out of configuration files.
The MCP process connects directly to the configured URL and ignores proxy environment variables.
The development dependency group includes the MCP extra. The backend image omits it.

Example [project configuration in `.mcp.json`](https://code.claude.com/docs/en/mcp#environment-variable-expansion-in-mcpjson)
with an API key supplied by the environment.

```json
{
  "mcpServers": {
    "brainstorm": {
      "type": "stdio",
      "command": "/path/to/backend/.venv/bin/brainstorm-agent",
      "args": ["mcp"],
      "env": {
        "BRAINSTORM_MCP_BASE_URL": "${BRAINSTORM_MCP_BASE_URL}",
        "BRAINSTORM_MCP_API_KEY": "${BRAINSTORM_MCP_API_KEY}"
      }
    }
  }
}
```

Equivalent [`config.toml` configuration](https://developers.openai.com/codex/mcp/).

```toml
[mcp_servers.brainstorm]
command = "/path/to/backend/.venv/bin/brainstorm-agent"
args = ["mcp"]
env_vars = ["BRAINSTORM_MCP_BASE_URL", "BRAINSTORM_MCP_API_KEY"]
tool_timeout_sec = 2700
```

Keep the client's tool timeout above the backend's turn budget. The example allows 2,700 seconds
to cover both Compose (960 seconds) and [docker-box](../deploy/docker-box/README.md) (2,400 seconds).

Use `list_sessions` or `start_session`, then `send_turn` with the stage shown to the user.
The tool consumes the [live stream](#server-sent-events) and returns the committed output.
The server sends a keepalive every 15 seconds during quiet periods. The tool stops waiting after
60 seconds without data. A timeout, a dropped stream or an HTTP 502, 503 or 504 can hide a saved
turn. Before retrying, call `export_deliverable` in `json` format. If the error includes a turn ID,
look for it in the `id` field of a user message in `result.payload.messages`.

Show the result of `read_document` before calling `review_stage`. Only the user decides whether
to approve. The client can act on all sessions of the configured owner
(see [ADR 0019](adr/0019-local-mcp-server.md)).

`export_deliverable` returns the [selected export](#structured-documents-and-exports) in
`result`. Choose `backlog_json` for stage 6 items, stage 7 slices and dependency waves, then
use your own GitHub Issues or Linear tools. The other formats are `markdown`, `json` and `slice_specs`.

### Development Compose

Follow the [quick start](../README.md#-try-it-in-two-minutes) for the demo account and first session.
Use a Linux host with Docker Compose v2 and BuildKit. The stack starts the workspace, API,
PostgreSQL, Redis, and a LiteLLM gateway. The `init` service applies migrations and creates the
demo account before the API starts. The API uses JWT authentication and the offline provider by
default. The workspace calls it over the Compose network.

| Service | Host port override | Default port |
|---|---|---|
| Frontend | `FRONTEND_PORT` | `3000` |
| Backend | `BACKEND_PORT` | `8000` |
| LiteLLM | `LITELLM_PORT` | `4000` |
| PostgreSQL | `POSTGRES_PORT` | `5432` |
| Redis | `REDIS_PORT` | `6379` |

These host ports bind to `127.0.0.1`. To test snippet search locally, launch with
`SEARCH_PROVIDER=searxng docker compose --profile search up --build`. The development stack
provides a development SearXNG secret and connects to the search service over its internal network.

## Configuration

The tables show backend defaults from [Settings](../backend/src/brainstorm_agent/settings/app.py)
and the [init script](../backend/docker/init.sh). Environment variables override `.env`. The
[template](../backend/.env.template) provides different connection values for PostgreSQL and
LiteLLM, selects `glm-5.3-flash`, and suggests local SearXNG and LiteLLM search URLs. Compose
service settings can override the file again. See
[production deployment](#production-deployment) for stack-level settings.

### Server and logging

| Variable | Default | Purpose |
|---|---|---|
| `PROJECT_NAME` | `brainstorm-agent` | Reserved project name setting. |
| `APP_ENV` | `dev` | Reserved deployment environment setting. |
| `API_V1_PREFIX` | `/api/v1` | Prefix for application and login bridge routes. The workspace and provided proxies expect the default. |
| `HOST` | `127.0.0.1` | Bind address for `brainstorm-agent serve`. |
| `PORT` | `8000` | Bind port for `brainstorm-agent serve`. |
| `CORS_ORIGINS` | `[]` | JSON array of explicit HTTP(S) origins without paths or wildcards. Empty disables CORS. |
| `LOG_LEVEL` | `INFO` | Logging level. |
| `LOG_JSON` | `true` | JSON logs when enabled, console output otherwise. |
| `LOG_FILE` | unset | Optional log file path. |

### Storage, locks, and request limits

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | `sqlite+pysqlite:///./brainstorm_agent.db` | SQLAlchemy URL. The template and Compose stacks use PostgreSQL. |
| `AUTO_CREATE_SCHEMA` | `true` | Create missing tables at startup. Use Alembic for schema upgrades. |
| `RUN_DB_MIGRATIONS_ON_STARTUP` | `false` | Upgrade to Alembic head before serving. |
| `REDIS_URL` | `redis://redis:6379/0` | Redis connection for session locks and request/login limits. |
| `REDIS_REQUIRED` | `false` | Fail startup when Redis is unavailable and fail readiness when Redis stops responding. |
| `REDIS_SOCKET_TIMEOUT_SECONDS` | `1` | Positive Redis connect/read timeout and total wait budget for the readiness ping. |
| `REDIS_LOCK_TIMEOUT_SECONDS` | `240` | Turn processing timeout in seconds, with a 10-second reserve for saving. |
| `REDIS_LOCK_BLOCKING_TIMEOUT_SECONDS` | `5` | Maximum wait in seconds to acquire a session lock. |
| `RATE_LIMIT_ENABLED` | `false` | Enable throttling on protected routes. The login bridge has its own budget. |
| `RATE_LIMIT_REQUESTS` | `60` | Requests allowed per window and principal, or per client host without authentication. Must be positive when enabled. |
| `RATE_LIMIT_WINDOW_SECONDS` | `60` | Request limit window in seconds. |
| `RATE_LIMIT_NAMESPACE` | `brainstorm-agent` | Prefix for Redis rate-limit keys. |

Set `REDIS_LOCK_TIMEOUT_SECONDS` above five `OPENAI_TIMEOUT_SECONDS` plus 10 seconds for saving.
Use seven call timeouts with `LLM_CHALLENGE_PASS=findings`. Redis renews the session lock through
the save, even if saving runs past the configured timeout. If Redis fails during lock release,
the worker logs a warning and preserves the turn result. Any remaining lock expires within
30 seconds, just as it does when a worker dies.

### Authentication and account bootstrap

| Variable | Default | Purpose |
|---|---|---|
| `ENABLE_AUTH` | `false` | Require credentials on protected routes. |
| `AUTH_MODE` | `none` | `api_key`, `jwt`, or `hybrid` when auth is enabled. |
| `AUTH_API_KEYS` | empty | Comma-separated raw API keys. Prefer hashes for persistent deployments. |
| `AUTH_API_KEY_HASHES` | empty | Comma-separated API-key hashes. Use `brainstorm-agent hash-api-key` to generate them. |
| `AUTH_API_KEY_PEPPER` | unset | Optional secret for keyed `v1$` API-key hashes. Unkeyed hashes use `sha256$`. |
| `AUTH_API_KEY_OWNERS` | `{}` | JSON map from normalized hashes to active backend user IDs. Required to use the configured keys on protected routes. |
| `JWT_SECRET_KEY` | unset | Signing secret required for `jwt` and `hybrid`. |
| `JWT_ALGORITHM` | `HS256` | Accepted JWT signing algorithm. |
| `JWT_AUDIENCE` | unset | Expected JWT `aud` claim. |
| `JWT_ISSUER` | unset | Expected JWT `iss` claim. |
| `AUTH_BRIDGE_SECRET` | unset | Secret shared with the frontend server. An empty value disables the login bridge. Use a separate secret of at least 32 random bytes. |
| `OIDC_ISSUER` | unset | Trusted issuer for the OIDC bridge. An empty value disables OIDC provisioning. |
| `LOGIN_RATE_LIMIT_REQUESTS` | `5` | Login attempts allowed per normalized identity and flow. |
| `LOGIN_RATE_LIMIT_WINDOW_SECONDS` | `60` | Login rate-limit window in seconds. |
| `BOOTSTRAP_ADMIN_EMAIL` | unset | `init` creates this user if the email is absent. Empty skips bootstrap. |
| `BOOTSTRAP_ADMIN_DISPLAY_NAME` | `Administrator` | Display name for the new user. |
| `BOOTSTRAP_ADMIN_PASSWORD` | unset | Required when `init` creates the user. Changes here leave existing passwords intact. |

### Provider and workflow

| Variable | Default | Purpose |
|---|---|---|
| `LLM_MODE` | `openai` | `openai` uses an explicitly configured compatible endpoint. `fake` runs offline. |
| `LLM_OUTPUT_MODE` | `json_schema` | Structured output via `json_schema`, `json_object`, or `tool`. |
| `LLM_CHALLENGE_PASS` | `off` | Set to `findings` to run a contradiction challenge during analysis. |
| `LLM_CONTEXT_TURNS` | `4` | Maximum recent transcript messages sent as conversation context. `0` omits this context. |
| `LLM_MAX_TOKENS` | `32768` | Positive output token budget per provider call. |
| `OPENAI_BASE_URL` | unset | Explicit provider API base URL, required in `openai` mode. |
| `OPENAI_API_KEY` | unset | Upstream credential, required in `openai` mode. |
| `MODEL_NAME` | `gpt-4.1-mini` | Upstream alias for normal turns. The evaluation CLI selects its targets separately. |
| `OPENAI_TIMEOUT_SECONDS` | `30` | Positive per-call provider timeout in seconds. |
| `OPENAI_FACADE_MODEL_NAME` | `brainstorm-agent` | Public alias exposed through `/v1/models`. |
| `REQUIRE_HUMAN_VALIDATION_FOR_TRANSITIONS` | `false` | Wait for the owner's decision before advancing to the next stage. |
| `PROMPT_VERSION` | `v2` | Version directory to load from the packaged resources or override path. |
| `PROMPT_BASE_PATH` | unset | Optional prompt root. Relative paths resolve from the working directory. |

The packaged prompt directory is `v2`. Choose `json_object` for providers that reject strict
schemas. Structured responses that fail validation get one repair attempt. If that fails, the
turn normally returns an error without saving. When the server applied clicks and only the
requested help fails, it saves the clicks and reports that help is unavailable.

The request context uses the current stage and still-valid earlier stages. Reopening excludes
exchanges from stages invalidated by that change while retaining them in the conversation.

### Search providers

| Variable | Default | Purpose |
|---|---|---|
| `SEARCH_PROVIDER` | `none` | `none`, `searxng`, `tavily`, `brave`, `litellm`, or `fake`. `fake` requires `LLM_MODE=fake`. |
| `SEARXNG_BASE_URL` | empty | HTTP(S) base URL required for SearXNG, with JSON search enabled. |
| `TAVILY_API_KEY` | unset | Required for Tavily. |
| `TAVILY_SEARCH_URL` | `https://api.tavily.com/search` | Tavily HTTP(S) search endpoint. |
| `BRAVE_API_KEY` | unset | Required for Brave. |
| `BRAVE_SEARCH_URL` | `https://api.search.brave.com/res/v1/web/search` | Brave HTTP(S) search endpoint. |
| `LITELLM_SEARCH_API_KEY` | unset | Required for LiteLLM search. |
| `LITELLM_SEARCH_URL` | empty | HTTP(S) endpoint required for LiteLLM search. |
| `SEARCH_TOOL_NAME` | empty | Search tool name required for LiteLLM search. |
| `SEARCH_TIMEOUT_SECONDS` | `20` | Timeout per search call in seconds, greater than 0 and at most 60. |

## API

Use the backend's `/openapi.json` or `/docs` for request and JSON response schemas and the event
unions for application turns, openings, and research. The sections below describe the legacy
message stream and facade events.
Paths below use the default application prefix `/api/v1`. The facade sits at `/v1`.

### Authentication and ownership

| Routes | Access |
|---|---|
| `GET /healthz`, `/livez`, `/readyz`, `/docs`, `/redoc`, `/openapi.json` | Public on the backend. The bundled production proxy forwards only the health probes from this group. |
| `POST /api/v1/auth/verify`, `/api/v1/auth/oidc` | Server-to-server only. Requires `X-Auth-Bridge`. The OIDC route also checks the configured issuer. |
| `/api/v1/sessions` and its subroutes, `/v1/*`, `GET /metrics` | Protected by the configured API authentication and rate limit. |

Send a signed JWT in `Authorization: Bearer <token>` for `jwt`, a raw key in `X-API-Key` for
`api_key`, or either for `hybrid`. The JWT needs `sub` and `exp`. Its subject, or the user ID
mapped from the API-key hash, must identify an active backend user. Invalid credentials return
`401`. Throttled requests return `429` with `Retry-After`. With auth disabled, sessions use the
same bootstrap owner (`bootstrap@localhost.invalid`). A foreign or soft-deleted session returns
`404`. See [ADR 0009](adr/0009-user-authentication.md) for user identity and existing sessions.

The frontend server uses the bridge to verify passwords or resolve OIDC identities. It signs
short-lived backend JWTs after login. The bridge's rate limit applies per identity and login flow
even with the general request limit disabled.

### Application API

The routes below are relative to `/api/v1/sessions`. `{id}` is the `session_id` returned on
creation and `{stage}` is a workflow stage identifier.

| Method and route | Behavior |
|---|---|
| `POST` (collection) | Create a session with optional `title` and `language`. |
| `GET` (collection) | List sessions with `offset` (0), `limit` (20, up to 100), and `include_archived` (false). |
| `GET /{id}` | Read the current stage, language, coverage, pending review, stale stages, and latest version number per stage. |
| `PATCH /{id}` | Set `title` or `archived`. Unarchive before editing a session, or rename in the same patch. |
| `DELETE /{id}` | Soft-delete, including when archived. Returns `204`. |
| `GET /{id}/messages` | Read stored conversation history. |
| `POST /{id}/messages` | Submit a turn and receive a JSON response. |
| `POST /{id}/messages/stream` | Submit a turn and receive the final result over SSE for older clients. |
| `POST /{id}/turns` | Submit a turn over the [live event stream](#server-sent-events). |
| `POST /{id}/stages/{stage}/opening` | Stream the opening of an untouched current stage after the pitch. No request body. |
| `POST /{id}/stages/{stage}/reopen` | Return to a previously visited stage and mark later stages stale. |
| `PATCH /{id}/stages/{stage}` | Edit the active stage. `fields` sets typed values and `items` replaces supplied fact, assumption, decision, or risk collections. |
| `PATCH /{id}/stages/{stage}/fields/{field}` | Set one active-stage field with `{"value": ...}`. |
| `POST /{id}/comments` | Add a `stage`, `section`, and `body`. The next successful analysis that includes the commented stage in its context consumes the comment. |
| `POST /{id}/review` | Submit a decision for a [pending review](#human-review-gate). |
| `GET /{id}/reviews` | Read the history of review decisions. |

Create a session against a local backend with auth disabled.

```bash
curl -fsS http://127.0.0.1:8000/api/v1/sessions \
  -H 'Content-Type: application/json' -d '{"title":"Weekly meal planner","language":"en"}'
```

An archived session remains readable and exportable. Changes return `409` until it is unarchived.
A session conflict returns `detail` and a stable `reason`. Read the current session on
`session_archived`, `review_pending`, `stage_changed`, or `questions_closed`. The research API
can also return `selection_changed`. Other conflicts use `conflict`. Lock acquisition failure
returns `503` on endpoints that finish processing before sending a response.

A stage edit validates and versions the result. Send the whole new list when replacing a stage
field. Stage turns can merge identified records such as stories or risks by ID. When a stage
field changes, facts that state its old value are updated or removed from the current stage.
Earlier document versions retain their facts. In a session snapshot or JSON export,
`partial_fields` maps field names to coverage entries. `proposed` entries await confirmation and
can record the original language. A `partial` entry can carry the remaining gap in `detail`.
A failed rule also marks the affected values as `partial` in `coverage`. Its explanation appears
in `readiness` and is recalculated whenever the stage is checked.

### Turn input

Send typed `content`, up to 20 structured `answers`, or both. Include the top-level `stage` the
user saw. A mismatched stage returns `stage_changed` before streaming or in the terminal error
if the session moves between acceptance and lock acquisition. Omit it to address whichever stage
is current when the turn runs.

Readiness checks carry an outcome `code` and optional `detail` alongside the existing
`id`, `passed` and `message`. Translate the code and preserve detail verbatim. Display the
message when an old or unknown check has no translation.

In the stage state and turn output, a conflict question carries the full `conflict.statements`
even when the wording is shortened. `conflict.defer_option` names the choice that leaves the
conflict open. Only a click from a `gate:` question can act on a conflict. Session overview and
list responses match top-level `open_questions` from SQL to stage questions by ID. Questions
rebuilt from SQL alone have `conflict: null`, as do questions about other topics.

To indicate an unknown, send an answer such as `{"question_id":"q1","unknown":true}` without
an option. Use the actual ID of the open question. The question remains open with `unknown: true`
until answered. This does not confirm a proposal, resolve a conflict or fill a required field.

Use the question ID, wording, and chosen option from an open question. Send its `stage` and, when
present, its `field`. If the ID has changed, the server can match a unique full wording for the same
stage and field. A business answer must still be offered. A matched open question accepts
recognized help labels. Any choice on the proposal question, including a help request, carries
over to a new question ID only if both IDs carry the same proposals key. Two older IDs that
both lack the key can still match on the other rules; an old ID never matches a new one. The last valid choice for a question
wins. If every answer is stale and there is no typed text, reread the questions before submitting
again. For clients without structured answers, the proposal question followed by its confirmation
on the next line also confirms the proposals.

The server can apply supported choices directly on a turn of clicks. These include confirming
proposals, deferring a conflict, and choosing a value for a text or text-list field where the
question supports it. A deferred conflict stays open until it is resolved. Other choices and typed
explanations go through analysis. A help request can offer candidate answers or simpler wording.
A help-only turn leaves the stage, readiness, review status, and document version intact. Pending
comments wait for the next analysis that includes them. If no comment is pending for analysis,
copying only the proposal question keeps the existing stage data and document version. The turn
keeps the saved checks and questions. If the stage has no saved checks, as can happen after a
benchmark, the turn computes checks and questions. An eligible comment makes the turn go through
analysis.

On an untouched stage after the pitch, `/turns` can treat a bare copy as an opening if no comment
is pending for analysis. For the same input, the legacy message routes and the facade save the
stage without running analysis or generating opening proposals. A later `/opening` request for
that stage returns `409`.

### Server-sent events

This example streams a turn on the pitch stage. Set `session_id` from the create response and add
credentials when the backend requires them.

```bash
curl -fsSN "http://127.0.0.1:8000/api/v1/sessions/${session_id}/turns" \
  -H 'Content-Type: application/json' \
  -d '{"stage":"stage_0_pitch","content":"pitch: A meal planner for busy parents"}'
```

Turn and opening events are named and carry JSON with a `type` discriminator. `turn.started`
announces the `turn_id`. The stream can send `analysis.status` and live `message.delta` events.
Treat deltas as tentative until `turn.completed`, which carries the session `language`. `document.updated` carries the committed version
when one was written. `coverage.updated` follows with the processed stage's saved state. A
transition can also emit `stage.changed` or `review.required`.

A terminal `error` carries `turn_failed` or `conflict`. For a conflict, `reason` matches the HTTP
`409` contract. Discard tentative deltas on failure. If a user-message stream is interrupted,
look for its announced `turn_id` among stored user messages before resubmitting. After an
interrupted request to the opening route, reread the stage state. Turn and research streams send
`: keepalive` comments after 15 seconds of silence. Clients can ignore the comments. Streams have
no reconnect or replay protocol.

The legacy `/messages/stream` returns `session.message.completed` and `done` after computing the
turn. Use the opening route to begin the untouched current stage without a user message. A stage
that was already opened, the pitch stage, and a pending review each prevent an opening.

### Human review gate

With `REQUIRE_HUMAN_VALIDATION_FOR_TRANSITIONS=true`, passing the stage checks creates a
`pending_human_review` when a next stage exists. A turn reports `requires_human_review` and the
active stage stays in place until the owner decides. New turns and openings are blocked while that
review is pending. The final stage completes when its checks pass.

Send `stage`, `action` (`approve`, `reject`, or `request_changes`), the pending review's exact
`requested_at`, and an optional `note` to `POST /api/v1/sessions/{id}/review`. Approval accepts the
stage and advances when a next stage exists. Rejection and change requests clear the review and
leave the stage active. Reopening or saving a benchmark update cancels a pending review if its
stage becomes stale. A benchmark update also refreshes `requested_at` on a pending problem-framing
review. A decision with the old timestamp returns `409` with reason `stage_changed`.

### Session language

The optional creation `language` (`en` or `fr`, default `en`) sets the welcome message. The backend
uses the newest text with a detectable language, looking at typed user messages before previous
replies. Structured clicks do not supply user language. When detection is inconclusive, the
welcome message can provide the initial language. `GET /api/v1/sessions/{id}` exposes the current
language. The active workspace follows the session language. Historical text and user-supplied
answers are preserved in their original language.
Question help and the help requests shown in the conversation use the session language. The
workspace's fields and checks toggle, review notes, and stage comment action use the interface
language.

### Structured documents and exports

New versions snapshot their rendering data, including stage fields, checks, clarifications, and
benchmark content and selection when present. The API renders `markdown` and ordered `sections`
from the snapshot in the session language. Template labels are localized. Project text and sourced
snippets retain their wording. Sections expose `heading`, `kind`, `level`, `items`, and `children`.
Question items expose their question and answer options separately. Use the stable `anchor` of a
commentable section for the `section` in a comment.

[ADR 0018](adr/0018-structured-stage-documents.md) defines the format. Legacy versions have
`sections: null` and return their stored Markdown. Their comments appear in the review notes.
When the latest document has no section data, the workspace supports a note for the whole stage.
A diff that includes a legacy version renders both sides in English where rendering is possible.

The routes below use `/api/v1/sessions/{id}` as their base.

| GET route | Result |
|---|---|
| `/document` | Latest document from a non-stale stage, or `404` if none exists. |
| `/documents` | Version history across the session. |
| `/stages/{stage}/documents` | Version history for the selected stage. |
| `/stages/{stage}/documents/diff` | Unified diff for `from_version` and `to_version`. |
| `/export/markdown` | Consolidated framing from the latest stage documents. |
| `/export/json` | Session snapshot with conversation and every document version. |
| `/export/backlog_json` | Validated backlog, slice assignments, dependencies, and waves. |
| `/export/slice_specs` | Localized slice specifications keyed by filename. |
| `/export/archive` | ZIP with `framing.md`, `stages/<stage>.md`, and delivery artifacts when available. |

The consolidated Markdown and per-stage archive files identify stale stages. These exports use
the document versions from a consistent read of the session and can return `409` under concurrent
writes. Delivery exports require a valid, current plan and a passing stage 7 gate with no pending
proposals. If any requirement fails, the delivery routes return `409` and the archive omits the
unavailable delivery artifacts. A valid plan gives each MVP backlog item one slice and places
cross-cutting work in slice-0. The backend derives waves from slice dependencies and from the owners
of consumed contracts. See [ADR 0008](adr/0008-delivery-slicing-stage.md) for the delivery rules.

### Similar products research

From problem framing onward, the owner can explicitly request a search based on the pitch and
available framing. The backend summarizes snippets and keeps their sources. It never fetches
result pages. A run can return no candidates. Runs are versioned, and the user's selection supplies
benchmark decisions and story-mapping context. The Markdown and JSON exports include the benchmark.

Use these owner-scoped routes under `/api/v1/sessions/{id}`.

| Method and route | Behavior |
|---|---|
| `GET /research` | Read availability (`enabled`) and benchmark history. |
| `POST /research` | Run research and stream `research.started`, followed by `research.completed` or `error`. |
| `PATCH /research/{benchmark_id}/selection` | Replace `selected_ids`, optionally guarded by the `read_ids` the user last saw. |

In each research frame, `event:` holds the `ResearchEvent.type` and `data:` contains only the JSON
payload from `ResearchEvent.data`.

Search is disabled with `SEARCH_PROVIDER=none`. Each completed run or changed selection versions
the framing and marks later stages stale. Edit selections on the latest benchmark. If `read_ids`
no longer matches the stored selection, a different selection returns `409` with
`selection_changed`. Saving the same selection succeeds without a new version.
See [search configuration](#search-providers) and [ADR 0012](adr/0012-similar-products-research.md).

### OpenAI-compatible facade

`GET /v1/models` lists the configured public alias. Both `POST /v1/chat/completions` and the list
form of `POST /v1/responses` use only the last non-empty user message. A string `input` on
`/v1/responses` supplies that message directly.

Continuity comes from the stored session identified by `metadata.session_id`. Omit it to create
a session, then send it on later requests to continue. Read the ID from `brainstorm.session_id`
or `X-Brainstorm-Session-Id`.

```bash
curl -fsS http://127.0.0.1:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"brainstorm-agent","messages":[{"role":"user","content":"Frame a weekly meal planner."}]}'
```

The response combines the conversational reply, the stage document, and question help labels.
With `stream: true`, both endpoints send SSE after computing the turn. Chat completions emit one
chunk and `[DONE]`. Responses emit `response.created`, `response.output_text.delta`, and
`response.completed`. Send the same API authentication as for the application routes when enabled.

### LiteLLM and OpenWebUI

LiteLLM can expose the facade to other clients. Use the backend's `/v1` base URL and its public alias.

```yaml
model_list:
  - model_name: brainstorm-agent
    litellm_params:
      model: openai/brainstorm-agent
      api_base: http://backend:8000/v1
      api_key: not-used
```

The example assumes backend auth is disabled. With backend API-key auth enabled, configure the
integration to send `X-API-Key` for a key mapped to an active user. With JWT auth, send the backend
JWT as the bearer credential. A gateway's own credential does not authenticate it to this backend.
Clients must forward `metadata.session_id` to preserve continuity.

The [LiteLLM example for OpenWebUI](../examples/litellm/config.openwebui.yaml) configures the gateway
and its master key. Set OpenWebUI's `OPENAI_API_BASE_URL` to the gateway's `/v1` URL and its
`OPENAI_API_KEY` to the gateway credential, as in the
[OpenWebUI environment example](../examples/openwebui/.env.example).

## Operations

### Production deployment

[`docker-compose.prod.yml`](../docker-compose.prod.yml) runs Caddy, the workspace, the API,
PostgreSQL, Redis, and bundled LiteLLM. Run from the repository root. Put Compose variables in
the protected file passed to `--env-file`. Put optional service settings in `backend/.env` and
`frontend/.env`, respectively.

Compose overrides `OPENAI_TIMEOUT_SECONDS` with `BRAINSTORM_LLM_TIMEOUT_SECONDS` (120 seconds by
default) and `REDIS_LOCK_TIMEOUT_SECONDS` with `BRAINSTORM_REDIS_LOCK_TIMEOUT_SECONDS` (960 seconds
by default).

```bash
docker compose --env-file .env.prod -f docker-compose.prod.yml up --build -d
```

Set `BRAINSTORM_PUBLIC_URL`, `BRAINSTORM_ADMIN_EMAIL`, `BRAINSTORM_POSTGRES_PASSWORD`,
`BRAINSTORM_JWT_SECRET`, `BRAINSTORM_AUTH_BRIDGE_SECRET`, `BRAINSTORM_AUTH_SECRET`, and
`BRAINSTORM_LLM_API_KEY`. The last value is the bundled LiteLLM master key and must start with
`sk-`. Configure `LLM_UPSTREAM_BASE_URL` and `LLM_UPSTREAM_API_KEY` for live calls. Supply
`BRAINSTORM_ADMIN_PASSWORD` when the administrator is first created. The `init` service applies
migrations before startup and creates the administrator if absent. Production requires Redis,
turns off schema auto-creation, and leaves startup migrations to `init`.

[Caddy](../deploy/caddy/Caddyfile) exposes `/api/v1/*`, `/v1/*`, and the health probes. It returns
`404` for `/api/v1/auth/*` and routes other traffic to the workspace. It flushes SSE immediately.
`BRAINSTORM_SITE_ADDRESS` defaults to `:80` behind a TLS proxy. Set a domain for Caddy-managed TLS.
Reach the API schema, login bridge, and metrics on the internal backend address.

The [Dockhand deployment](../deploy/docker-box/README.md) uses an external LiteLLM gateway and
internal SearXNG. Its guide covers secrets, operating defaults, and the smoke check. For that
stack, provision `BRAINSTORM_SEARXNG_SECRET` and restart SearXNG when changing its
[settings](../deploy/searxng/settings.yml). SearXNG reads its JSON-enabled configuration on startup.
Use [`deploy/smoke.sh`](../deploy/smoke.sh) against a running stack to check login, readiness, and
a JSON and a streamed turn.

For user management, the CLI provides `brainstorm-agent user create`, `set-password`, and
`disable`. It prompts for passwords without echoing them. Use `set-password` to change the password
of an existing administrator.

### Health and logs

- `/livez` checks that the process responds.
- `/healthz` probes the database and reports whether Redis was configured successfully at startup.
- `/readyz` probes the database and pings Redis. It returns `503` when the database fails, or when
  Redis fails and `REDIS_REQUIRED=true`. Check the dependency fields even when `status` is `ok`.
- `/metrics` publishes Prometheus counters for requests, auth failures, and rate-limit rejections,
  along with request-duration metrics. HTTP responses carry `X-Request-Id` for log correlation.

If Redis is optional and unreachable at startup, the backend starts without session locks. The
request and login limits then hold only within each worker. In production, require Redis so a
worker cannot serve in that mode. Keep the Redis readiness budget below the image's four-second
probe deadline. Socket timeout parameters in `REDIS_URL` override per-step client settings.

With `CORS_ORIGINS` configured, the backend permits `GET`,
`POST`, `PATCH`, and `DELETE` from those origins with `Authorization`, `Content-Type`, or
`X-API-Key` headers. The production workspace uses same-origin routes.

## Evaluation

Run the packaged scenarios offline from `backend/`.

```bash
LLM_MODE=fake uv run brainstorm-agent eval --output ../.evaluation-reports
```

Offline replay uses recorded analysis and runs the same stage checks as production. The four
bundled scenarios cover a vague pitch, contradictory confidentiality requirements, the complete
workflow, and justified omission of event storming. Offline runs label their results
`recorded-fixtures`. CI exercises replay. Run the [live check](evaluation/README.md) separately at the end of each lot.

For a live run, configure `OPENAI_BASE_URL` and `OPENAI_API_KEY`, set `LLM_MODE=openai`, and run
`brainstorm-agent eval`. Repeat `--model` to compare aliases and use `--judge-model` to select the
shared simulator and judge alias. The target defaults to `glm-5.3-flash` and the judge to
`claude-opus-5-5`. Live runs use the configured provider and disregard recorded analysis.

Point `--scenarios` to a directory of YAML files. See the
[packaged scenarios](../backend/src/brainstorm_agent/resources/evaluation/) for the schema. Each
case specifies a persona, hidden facts, an answer mode, and ordered turn checkpoints. Each turn
requires `stage`, `answer`, `should_advance`, and `recorded_analysis`, including in live mode.

Offline replay always sends the written answers and adds no turns. In live mode, scripted
checkpoints use the written answer and simulated checkpoints use the persona and hidden facts.
The simulator receives the last assistant reply with its open questions, starting with a request
for the pitch. Both complete workflows use simulated answers in live mode. Optional `stage_facts` supply
topic-specific notes to the simulator. The target receives only the conversation and its
normal state. Checkpoint `expected_risks` are reserved for comparison with the stored register.

When a checkpoint expects advancement and the stage stays open, the first answer counts as a
recall miss. In live mode the simulator then answers for up to three extra turns per stage,
including in scripted cases. Schema and provider errors on the target use the same follow-up
budget as a blocked stage. Set `--max-follow-ups N` to change this limit or use `0` to disable
follow-ups. Each extra turn has `expected: null` in the JSON report and contributes to turns per stage,
latency and token counts. It has no effect on precision or recall. The runner
continues to the next checkpoint as soon as the stage advances. If the stage stays open after
the last follow-up, the runner reports divergence and records subsequent checkpoints for
unreached stages as unattempted. Failure labels count checkpoints from 1 and number follow-ups
within each checkpoint (for example, `turn 1 follow-up 2`). Acceptance of stage 7 marks completion
even if an earlier checkpoint failed.

Reports include transition precision and recall, turns per stage, schema failures, latency, and
token counts. Live judging reports specificity, traceability, and absence of invented facts on a
0–4 scale with a rationale. Judge scores are separate from gate expectations. `actor_errors`
records simulator and judge failures. A simulator failure leaves that target turn unattempted.
The judge requests JSON, accepts fenced JSON and retries an invalid response once. A final
judge failure leaves the measured gate outcome available without a score. Reports contain
user answers and documents. Use synthetic data for shared reports.

From `backend/`, run `uv run python -m brainstorm_agent.evaluation.check_lot ../docs/evaluation/report.json`
to check both live targets, scenario coverage, stage 3 branches, risk fidelity, judge coverage
and reported costs. It also accepts two paths if the targets ran separately.

The evaluation command returns `0` if all expectations pass and `1` if any fail. It overwrites `report.md`
and `report.json` in `--output`, which defaults to the ignored `.evaluation-reports/` directory.
The maintained live baseline for the packaged scenarios lives in `docs/evaluation/`. Keep
ad-hoc reports on private projects outside version control.
