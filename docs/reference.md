# brainstorm-agent reference

Detailed setup, configuration and API reference. The short introduction is the
[repository README](../README.md).

Structured brainstorming backend for project framing, built with FastAPI, LangGraph, SQLAlchemy, Postgres, and Redis.

## What it does

The service guides a user through a fixed workflow:

1. Initial pitch
2. Problem framing and 5W1H
3. User story mapping
4. Event storming
5. Impact mapping
6. Risk storming / pre-mortem
7. Backlog synthesis
8. Delivery slicing

On every assistant turn it returns:

- a structured summary
- explicit uncertainties and open questions
- targeted follow-up questions
- a Markdown stage document

Stage transitions are hybrid:

- Typed structured analysis and conversational replies
- deterministic code-level validation of required fields

The service does not skip stages and does not persist critical state in Redis.

## Repository layout

- `backend/`: Python source, tests, migrations, packaging and Dockerfile
- `frontend/`: Next.js workspace (see `frontend/README.md`)
- `docs/`: shared governance; `.agents/`: AI tooling (skills, plan, execution contract)
- `deploy/`, `docker-compose*.yml`, `examples/`: cross-service deployment

## Backend architecture

```text
backend/src/brainstorm_agent/
  api/          FastAPI routes and dependency wiring
  core/         enums, schemas, stage contracts, validators
  graph/        LangGraph turn orchestration
  persistence/  SQLAlchemy models and repositories
  services/     LLM adapters, Markdown rendering, session service
  settings/     environment-backed settings
```

Supporting assets:

- `backend/src/brainstorm_agent/resources/prompts/v2/`: packaged versioned prompt files
- `docs/adr/`: architecture decisions
- `examples/litellm/config.yaml`: example LiteLLM registration
- `examples/litellm/config.openwebui.yaml`: LiteLLM config for OpenWebUI-oriented deployments
- `examples/openwebui/.env.example`: OpenWebUI OpenAI-compatible connection example
- `backend/migrations/`: Alembic schema history
- `backend/tests/unit`, `backend/tests/integration`, `backend/tests/end2end`

## Local setup

```bash
cd backend
uv sync --group dev
cp .env.template .env
uv run ruff format .
uv run ruff check .
uv run ty check src tests
uv run pytest
```

Run the API directly:

```bash
uv run uvicorn brainstorm_agent.api.main:create_app --factory --host 127.0.0.1 --port 8000
```

Or via CLI:

```bash
uv run brainstorm-agent serve
```

Migration helpers:

```bash
uv run brainstorm-agent migrate --revision head
uv run brainstorm-agent hash-api-key "replace-me"
uv run brainstorm-agent hash-api-key "replace-me" --pepper "server-side-secret"
```

## Frontend

`frontend/` is a Next.js (App Router) workspace: login (password, plus SSO when OIDC is
configured), sessions list and the framing workspace (streamed chat that stops following the reply
when the reader scrolls up, a composer that turns `* `, `- ` or `1. ` typed at the start of a line
into a list (leading spaces or Tab nest it, Enter continues it, a number typed outside a list starts
one at that number), a queue for messages and
answers written while a turn runs, versioned stage documents
with diff, 8-stage stepper with readiness and coverage, open questions, review bar, delivery
slicing view, exports). On large screens the stages column (left) and the document, questions and
delivery column (right) each collapse to a rail and resize by dragging their inner edge (or, with
the edge focused, arrow keys, Home/End, Enter to collapse; double click resets). Widening one
column pushes the other down to its minimum. The conversation always keeps at least 360px: a
narrower window shrinks the columns, and a wider one restores the widths the browser remembers.
The interface is in French or English and has a light and a dark theme: it follows the browser
language and the system theme until the user picks another one (cookies `lang` and `theme`). The
conversation keeps the language the user writes in. Documents are stored in English; the workspace
shows them, and the Markdown export and archive write them, in the session language, with labels
for people instead of field names (ADR 0016). While a turn runs, a stop button next to the send
button stops waiting for its reply (one that hangs): the stored session is read again (pressed
again, it stops that read too) and a text the backend did not keep goes back to the composer; given
back because nothing told, it leaves the composer when a later read shows it stored. The browser
only calls the Next.js server, which proxies to the
backend with a short-lived signed JWT per call; passwords are checked through the backend login
bridge.
Every screen uses the generated OpenAPI types of the application API (ADR 0011).

```bash
cd frontend
pnpm install
cp .env.template .env.local   # set AUTH_SECRET
pnpm dev:backend              # real backend, fake LLM, throwaway SQLite (needs uv)
pnpm dev                      # second terminal, http://localhost:3000
```

`pnpm e2e` runs the Playwright journeys against the production build and the same fake backend.

See [frontend/README.md](../frontend/README.md) for the architecture, checks and container image.

## Docker Compose

Run Compose commands from the repository root. Docker work for this project runs on a Linux host
with Docker (BuildKit is required).

| File | Purpose |
|---|---|
| `docker-compose.yml` | Development: backend, frontend, Postgres, Redis, LiteLLM; development defaults only |
| `docker-compose.prod.yml` | Self-hosted production: Caddy, frontend, backend, Postgres, Redis, bundled LiteLLM; secrets required |
| `deploy/docker-box/compose.yaml` | The `brainstorm.g1lom.xyz` Dockhand stack, external LiteLLM (see [its README](../deploy/docker-box/README.md)) |

```bash
docker compose up --build
```

Development services (host ports bound to `127.0.0.1`, overridable with `BACKEND_PORT`,
`FRONTEND_PORT`, `LITELLM_PORT`, `POSTGRES_PORT`, `REDIS_PORT`):

- `frontend`: Next.js on `http://localhost:3000`
- `backend`: FastAPI on `http://localhost:8000`, JWT authentication, `LLM_MODE=fake` by default
- `init`: one-shot migrations and bootstrap of the demo account `demo@example.com` / `brainstorm-demo`
- `litellm`: gateway on `http://localhost:4000` (master key `sk-dev-brainstorm`) forwarding every
  model to `LLM_UPSTREAM_BASE_URL` with `LLM_UPSTREAM_API_KEY`; run with `LLM_MODE=openai` to use it
- `postgres`, `redis`

The frontend talks to the backend over the internal network (`BACKEND_URL`), with the shared
`BRAINSTORM_JWT_SECRET` and `BRAINSTORM_AUTH_BRIDGE_SECRET`.

`deploy/smoke.sh` checks a running stack end to end (login page, Auth.js, `/readyz`, bridge login of
the administrator, session creation, JSON and SSE turns):

```bash
BRAINSTORM_JWT_SECRET=dev-only-jwt-secret-0123456789abcdef \
BRAINSTORM_AUTH_BRIDGE_SECRET=dev-only-bridge-secret-0123456789abcdef \
BRAINSTORM_ADMIN_EMAIL=demo@example.com BRAINSTORM_ADMIN_PASSWORD=brainstorm-demo \
  deploy/smoke.sh http://127.0.0.1:3000 http://127.0.0.1:8000
```

Images:

- `backend/Dockerfile` (root context): multi-stage `uv` build, runs as uid 10001, healthcheck on
  `/readyz`; the entrypoint serves the API or runs the command it is given (`docker/init.sh`).
- `frontend/Dockerfile` (`frontend/` context): Next.js standalone output, uid 1000, healthcheck on
  `/api/health`.
- `deploy/caddy/Dockerfile`: Caddy with `deploy/caddy/Caddyfile` baked in.

Formal schema upgrades now use Alembic. For local development you can still rely on auto-creation, but for persistent environments prefer:

```bash
uv run brainstorm-agent migrate --revision head
```

All Python CLI commands below run from `backend/`. Default prompts are packaged
resources. A relative `PROMPT_BASE_PATH` override resolves from that working directory.

## Environment variables

Core configuration:

- `DATABASE_URL`
- `REDIS_URL`
- `REDIS_REQUIRED`: `true` refuses to start without Redis and fails `/readyz` when it stops
  answering (the production stacks set it). `false` runs without session locks and with login
  limits per worker, with a warning.
- `REDIS_SOCKET_TIMEOUT_SECONDS` (default 1): bounds each Redis network step, so a Redis that
  stops answering does not hang startup or a request. `/readyz` waits at most this long in all
  for Redis: keep it under the image's 4 s probe. `socket_timeout` or `socket_connect_timeout`
  set in `REDIS_URL` take precedence over the per-step bound.
- `LLM_MODE`
- `OPENAI_BASE_URL`
- `OPENAI_API_KEY`
- `MODEL_NAME`
- `OPENAI_TIMEOUT_SECONDS`
- `PROMPT_VERSION`
- `PROMPT_BASE_PATH`
- `OPENAI_FACADE_MODEL_NAME`
- `REDIS_LOCK_TIMEOUT_SECONDS`
- `REDIS_LOCK_BLOCKING_TIMEOUT_SECONDS`
- `HOST`
- `PORT`
- `ENABLE_AUTH`
- `AUTH_API_KEYS`
- `AUTH_MODE`
- `AUTH_API_KEY_HASHES`
- `AUTH_API_KEY_PEPPER`
- `JWT_SECRET_KEY`
- `JWT_ALGORITHM`
- `JWT_AUDIENCE`
- `JWT_ISSUER`
- `LOG_LEVEL`
- `LOG_JSON`
- `REQUIRE_HUMAN_VALIDATION_FOR_TRANSITIONS`
- `AUTO_CREATE_SCHEMA`
- `RUN_DB_MIGRATIONS_ON_STARTUP`
- `RATE_LIMIT_ENABLED`
- `RATE_LIMIT_REQUESTS`
- `RATE_LIMIT_WINDOW_SECONDS`
- `RATE_LIMIT_NAMESPACE`

Recommended modes:

- `LLM_MODE=fake` for deterministic tests (scripted responses; no network)
- `LLM_MODE=openai` (default) with `OPENAI_BASE_URL`, `OPENAI_API_KEY`, and `MODEL_NAME` for a real model backend or LiteLLM proxy

## API

Business API base prefix: `/api/v1`

Business endpoints:

- `POST /sessions`
- `POST /sessions/{session_id}/messages`
- `POST /sessions/{session_id}/messages/stream`
- `GET /sessions/{session_id}` (with `document_versions`: the latest document version of each
  stage that has one; the responses of the changes below that return the session carry it too,
  the session list leaves it empty)
- `GET /sessions/{session_id}/messages`
- `GET /sessions/{session_id}/document`
- `GET /sessions/{session_id}/documents`
- `GET /sessions/{session_id}/export/markdown`
- `GET /sessions/{session_id}/export/json`
- `GET /sessions/{session_id}/reviews`

Operational endpoints:

- `GET /healthz`
- `GET /readyz`
- `GET /livez`
- `GET /metrics`

### Create a session

```bash
curl -X POST http://localhost:8000/api/v1/sessions
```

### Send a user message

```bash
curl -X POST http://localhost:8000/api/v1/sessions/<session_id>/messages \
  -H "Content-Type: application/json" \
  -d '{
    "content": "A service that helps teams turn rough project ideas into structured plans.",
    "modality": "text"
  }'
```

### Example response shape

```json
{
  "session_id": "uuid",
  "current_stage": "stage_1_problem_framing",
  "processed_stage": "stage_0_pitch",
  "stage_clear_enough": true,
  "assistant_message": "Stage 0 is clear enough. We can move to the next stage.",
  "summary": "Stage 0 currently covers ...",
  "facts": [],
  "assumptions": [],
  "decisions": [],
  "uncertainties": [],
  "open_questions": [],
  "risks": [],
  "step_markdown": "# Structured Summary\n...",
  "transition_decision_reason": "All coded stage requirements are satisfied and no blocking questions remain.",
  "next_stage": "stage_1_problem_framing",
  "requires_human_review": false,
  "pending_review": null
}
```

### Session SSE example

```bash
curl -N -X POST http://localhost:8000/api/v1/sessions/<session_id>/messages/stream \
  -H "Content-Type: application/json" \
  -d '{
    "content": "A service that helps teams turn rough project ideas into structured plans.",
    "modality": "text"
  }'
```

### Human review gate

When `REQUIRE_HUMAN_VALIDATION_FOR_TRANSITIONS=true`, a stage can be clear enough without advancing immediately.
In that mode:

- turn responses may include `"requires_human_review": true`
- the session exposes `pending_human_review`
- `POST /api/v1/sessions/{session_id}/review` approves, rejects or requests changes; the decision
  names the review it read by its stage and `requested_at`

Example:

```bash
curl -X POST http://localhost:8000/api/v1/sessions/<session_id>/review \
  -H "Content-Type: application/json" \
  -d '{
    "stage": "stage_0_pitch",
    "action": "approve",
    "requested_at": "<pending_human_review.requested_at>",
    "note": "Transition accepted by project lead."
  }'
```

## OpenAI-compatible facade

The backend also exposes a minimal OpenAI-compatible surface for LiteLLM and generic clients:

- `GET /v1/models`
- `POST /v1/chat/completions`
- `POST /v1/responses`

The public alias is controlled through `OPENAI_FACADE_MODEL_NAME` and defaults to `brainstorm-agent`.

### Session continuity contract

The OpenAI-compatible facade remains stateful.

- If `metadata.session_id` is missing, the backend creates a new brainstorming session.
- If `metadata.session_id` is present, the backend continues that persisted session.
- The response includes the session id in:
  - the `brainstorm.session_id` field
  - the `X-Brainstorm-Session-Id` response header

The facade processes the latest user message from `messages[]`.
It does not attempt to reconstruct the full persistent state from client-side chat history alone.
The assistant content is the reply, then the stage document (written in the session language, as
the Markdown export is), then one line per open question that
offers help (`- <question> | Help: <option>; <option>`, `Aide :` in a French session): the
document leaves the help options out,
and a chat client shows only this text.

### Example `chat/completions` request

```bash
curl -X POST http://localhost:8000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "brainstorm-agent",
    "messages": [
      {
        "role": "user",
        "content": "I need an agent that helps teams turn vague project ideas into a structured backlog."
      }
    ],
    "metadata": {}
  }'
```

### Example OpenAI-compatible response shape

```json
{
  "id": "chatcmpl-...",
  "object": "chat.completion",
  "created": 1743360000,
  "model": "brainstorm-agent",
  "choices": [
    {
      "index": 0,
      "finish_reason": "stop",
      "message": {
        "role": "assistant",
        "content": "Please answer the blocking questions...\\n\\n# Structured Summary\\n..."
      }
    }
  ],
  "usage": {
    "prompt_tokens": 12,
    "completion_tokens": 84,
    "total_tokens": 96
  },
  "brainstorm": {
    "session_id": "uuid",
    "current_stage": "stage_0_pitch",
    "processed_stage": "stage_0_pitch",
    "next_stage": null,
    "stage_clear_enough": false,
    "summary": "Stage 0 currently covers ...",
    "open_questions": [],
    "transition_decision_reason": "Blocking questions remain open."
  }
}
```

### Example `/v1/responses` request

```bash
curl -X POST http://localhost:8000/v1/responses \
  -H "Content-Type: application/json" \
  -d '{
    "model": "brainstorm-agent",
    "input": "Help me frame a discovery workflow for product teams.",
    "metadata": {}
  }'
```

### Streaming support

The backend supports SSE-style streaming for:

- `POST /api/v1/sessions/{session_id}/messages/stream`
- `POST /v1/chat/completions` with `"stream": true`
- `POST /v1/responses` with `"stream": true`

Streaming is currently incremental at the transport layer only: the backend emits the final computed turn as SSE events once the LangGraph turn is complete.

## LiteLLM registration

LiteLLM can register this backend as an OpenAI-compatible upstream by exposing the facade endpoint through its proxy configuration.

Official LiteLLM docs show:

- `model_list` entries in `config.yaml` for model registration
- OpenAI-style proxy usage through a single `base_url`

Sources:

- [LiteLLM getting started](https://docs.litellm.ai/)

Example config shipped in this repo:

- [examples/litellm/config.yaml](../examples/litellm/config.yaml)

Example:

```yaml
model_list:
  - model_name: brainstorm-agent
    litellm_params:
      model: openai/brainstorm-agent
      api_base: http://backend:8000/v1
      api_key: not-used
```

This works because the brainstorming backend now exposes `/v1/models` and `/v1/chat/completions`.

## Security and operations

- Auth supports:
  - `AUTH_MODE=api_key` with `AUTH_API_KEY_HASHES` or `AUTH_API_KEYS`
  - `AUTH_MODE=jwt` with `JWT_SECRET_KEY`
  - `AUTH_MODE=hybrid` to accept either
- Prefer `AUTH_API_KEY_HASHES` in production. For stronger at-rest protection, pair them with `AUTH_API_KEY_PEPPER` and generate values with:

```bash
uv run brainstorm-agent hash-api-key "replace-me" --pepper "server-side-secret"
```

- Send the raw API key through `X-API-Key`; map its normalized stored hash to an active user with `AUTH_API_KEY_OWNERS`.
- Send JWT credentials through `Authorization: Bearer <token>`.
- Enable Redis-backed throttling with `RATE_LIMIT_ENABLED=true`.
- Every HTTP response includes an `X-Request-Id` header.
- `GET /metrics` exposes Prometheus-style counters for requests, auth failures, and rate-limit rejections.
- `GET /readyz` fails with `503` when the database check does not pass, or when Redis does not
  answer and `REDIS_REQUIRED=true`.

## Production deployment

`docker-compose.prod.yml` runs the whole stack behind Caddy
([deploy/caddy/Caddyfile](../deploy/caddy/Caddyfile)):

- `/api/v1/*`, `/v1/*` and the probes (`/healthz`, `/readyz`, `/livez`) go to the backend, except
  the server-to-server login bridge `/api/v1/auth/*`, which answers 404 (the frontend reaches it on
  the internal network);
- everything else, including Auth.js `/api/auth/*` and the Next.js route handlers, goes to the
  frontend;
- responses are flushed immediately so server-sent events are never buffered;
- `BRAINSTORM_SITE_ADDRESS` defaults to `:80` (behind a TLS proxy); a domain name makes Caddy
  obtain certificates itself.

Secrets are required variables (`${VAR:?}`) with the names listed in
[deploy/docker-box/README.md](../deploy/docker-box/README.md), plus `BRAINSTORM_PUBLIC_URL`,
`BRAINSTORM_ADMIN_EMAIL` and the LiteLLM upstream (`LLM_UPSTREAM_BASE_URL`,
`LLM_UPSTREAM_API_KEY`). `BRAINSTORM_LLM_API_KEY` is also the bundled LiteLLM master key and must
start with `sk-`. Optional backend and frontend tuning goes in `backend/.env` and `frontend/.env`.

```bash
docker compose --env-file .env.prod -f docker-compose.prod.yml up --build -d
```

The one-shot `init` service applies Alembic migrations and creates the administrator before the
backend starts, so `RUN_DB_MIGRATIONS_ON_STARTUP` stays `false` in containers.

## LiteLLM and OpenWebUI

LiteLLM can also sit in front of this backend: register the facade `http://backend:8000/v1` as
shown in [examples/litellm/config.yaml](../examples/litellm/config.yaml) and
[examples/litellm/config.openwebui.yaml](../examples/litellm/config.openwebui.yaml). With
authentication enabled, give LiteLLM an API key accepted by the backend (`AUTH_MODE=hybrid`).

OpenWebUI can use LiteLLM as an OpenAI-compatible backend. The Open WebUI docs for OpenAI-compatible providers document `OPENAI_API_BASE_URL` and `OPENAI_API_KEY`; the example in [examples/openwebui/.env.example](../examples/openwebui/.env.example) uses that contract with LiteLLM in front of this backend.

## Workflow principles

- Facts, assumptions, decisions, risks, and open questions stay separated.
- A failed coded gate check becomes a question with two help options, "Suggest a few answers I
  can choose from" and "Ask me a simpler question about it" (help is never recommended), worded
  deterministically in the session language (French or English, detected from the user's
  messages; English otherwise). The gate skips a field the model already asks about (`field` on
  the question), and the workspace shows at most three questions.
- Each analysed turn creates a versioned Markdown document for the processed stage; a turn that
  only asks for help keeps the last one. What the stage still lacks is in one section, `Open
  Questions and Uncertainties` (the gaps, then the questions with their business options); parts
  with nothing to say (facts, assumptions, decisions, risks, fields, clarifications, that section)
  are left out, while the readiness checks and the transition decision are always there.
  Clarifications read `- Q: <question> / A: <answer>`, once each, without a date. A clarification
  names the field of its question (`field`, null for a question on no field or one saved before);
  an answer a current fact on a text or list field states is not listed again: the fact's text is
  the answer. An answer that is an item of the list, or a yes or no field, is still listed, since
  the item may answer another question.
  A fact that only repeats a stage field line (`<field>: <value>`), the value of the field it is on
  (with or without its `<field>: ` prefix, whatever its case or spacing, even on a fact naming no
  field; a fact naming no field that is word for word a field value or a list item too), or an item of the list
  field it is on, a structured item (a risk, a story) as its field line writes it included (such as `Sales` or `users_actors: Sales`, whatever the case, for the users), is
  listed under the fields only.
- The current session state is persisted as structured JSON plus normalized history tables.
- Redis is used only for non-critical session locking. A lock is a 30-second lease renewed until
  its request has saved its work, so a process killed mid-turn (a redeployment) blocks its session
  for at most 30 seconds; a stream that cannot get the lock says the session is still busy.

## Validation

Run Python quality gates from `backend/`:

```bash
uv run ruff format .
uv run ruff check .
uv run ty check src tests
uv run pytest -m unit --no-cov
uv run pytest -m integration --no-cov
uv run pytest -m end2end --no-cov
uv run pytest -m "unit or integration or end2end" --cov=src
cd ..
uv run --project backend pre-commit run --all-files
```

Run frontend quality gates from `frontend/`:

```bash
pnpm format:check
pnpm lint
pnpm typecheck
pnpm test
pnpm build
pnpm e2e
```

Validate the containers from the repository root (on a Docker host):

```bash
docker compose config -q
docker compose --env-file .env.test -f docker-compose.prod.yml config -q
docker compose --env-file .env.test -f deploy/docker-box/compose.yaml config -q
docker compose --env-file .env.test -f deploy/docker-box/compose.yaml build
docker compose --env-file .env.test -f deploy/docker-box/compose.yaml up -d --wait
BRAINSTORM_COMPOSE="docker compose --env-file .env.test -f deploy/docker-box/compose.yaml" \
  deploy/smoke.sh http://127.0.0.1:47280   # with the .env.test secrets exported
docker compose --env-file .env.test -f deploy/docker-box/compose.yaml down -v
```

`.env.test` holds throwaway secrets, `BRAINSTORM_BIND_ADDRESS=127.0.0.1` and
`BRAINSTORM_LLM_MODE=fake`; never commit it. CI builds the three images on every change to them.

### Typed stage contracts (prompt v2)

Each stage has one Pydantic field contract. Analysis returns a patch: null leaves a field
unchanged; a non-null value replaces it. Identified lists (including backlog and risks) merge
by id. Facts, assumptions, decisions and questions also merge by stable ids; resolving a question
requires its id in `resolved_question_ids`. Use `resolved_item_ids` to retract other identified items.
`uncertainties` is the complete current list and replaces earlier uncertainties after clarification. No model decision can bypass deterministic stage gates.

`LLM_OUTPUT_MODE=json_schema` sends a strict JSON schema, and `tool` a strict tool schema. Set
`json_object` if the selected LiteLLM model does not support strict schemas: Anthropic models reject
the stage analysis grammar as too large (400 "compiled grammar is too large"), so the docker-box
stack defaults to `json_object`. Unsupported-provider errors are
surfaced; the service does not silently downgrade. A Markdown code fence around the JSON is dropped
before validation. Invalid JSON/schema gets exactly one repair
attempt with the validation error, then an actionable error with no persisted partial turn. Each
rejected output logs `llm_output_rejected` (error types only, never the content): a repair doubles
the length of the turn. The analysis schema sent to the provider leaves out the fields the server
fills itself (reply text, readiness verdict, clarifications, usage).

The asynchronous turn has analysis (maximum two calls), an optional findings-only challenge
(`LLM_CHALLENGE_PASS=off|findings`, maximum two calls), and a conversational reply. The adapter
exposes reply deltas; current HTTP streams retain their final-result envelope until the event API
lot. Provider token counts are persisted per assistant turn in the session JSON and returned by
the facade; fake mode reports zero. No word-count estimates are used.

`LLM_MAX_TOKENS=32768` bounds each response (a detailed stage analysis needs several thousand
tokens). `LLM_CONTEXT_TURNS=4` bounds the messages sent to the provider (the last two exchanges).
Only the messages of the stage being worked on and of the earlier stages that still hold are sent:
those of a stale or a later stage are left out, like their state, and so are those saved before
exchanges carried their stage. Reopening a stage, or a benchmark that changes the framing,
marks the exchanges of the later stages invalidated: they no longer reach the model, even once
those stages hold again, and still tell the language of the session. Older messages are replaced by
the structured state the stage document is rendered from: fields,
facts, assumptions, decisions, risks, uncertainties and questions. Raw past answers
(clarifications) stay in the document and are not sent. The chat keeps the full history.
Previous stages contribute their fields and summaries only, and so do they to the stage rules:
only earlier stages that are not stale ground both. The session language is detected from
what the user typed (then from earlier turns), never from the benchmark candidates or comments sent
along, and is stated to the provider. Content follows the user's language, while headings
and schema keys remain English. Prompt `v1` remains available; `v2` is the default.

`REDIS_LOCK_TIMEOUT_SECONDS` bounds how long one request may hold its session and must exceed `OPENAI_TIMEOUT_SECONDS` times 5 (challenge off)
or 7 (findings), plus 10 seconds to save the turn: analysis, question help and the optional
challenge may each be repaired once, then the reply. The turn's model work is cut 10 seconds
before that time, and the lock is renewed until the turn is saved. SDK transport retries are disabled. The
default 240 seconds covers the 30-second per-call timeout in both modes. See [LiteLLM aliases](../examples/litellm-models.yaml).

OpenAI mode requires explicit `OPENAI_BASE_URL` and `OPENAI_API_KEY` before a provider client
can be created. There is no implicit public endpoint or placeholder credential fallback.

### Users and session ownership

Apply `uv run brainstorm-agent migrate` from `backend/`, then administer users:

```bash
uv run brainstorm-agent user create user@example.invalid --display-name "Example User"
uv run brainstorm-agent user set-password user@example.invalid
uv run brainstorm-agent user disable user@example.invalid
```

Passwords are read through a hidden terminal prompt. There is no public signup or
password-reset endpoint. Existing sessions belong to bootstrap user
`00000000-0000-0000-0000-000000000001` (`bootstrap@localhost.invalid`); set its password
through the CLI if access to historical sessions is needed.

For production enable authentication and configure JWT or hybrid mode. JWT `sub`
must be an active backend user id, with a short-lived `exp`; configure matching
`JWT_ISSUER` and `JWT_AUDIENCE`. Map every service API key to a user using
`AUTH_API_KEY_OWNERS`, a JSON object from the stored normalized hash to user id.
Keys without a mapping and disabled users are rejected. Sessions, documents,
exports, reviews and OpenAI-compatible conversations are accessible only to their
owner. A foreign session returns 404.

The recommended frontend integration uses Auth.js Credentials on the Next.js
server: POST `{email, password}` to `/api/v1/auth/verify`, with server-only
`X-Auth-Bridge: <AUTH_BRIDGE_SECRET>`. Response: `{id, email, display_name}`.
Next.js then signs short-lived backend JWTs for this user. The browser must never
receive the bridge secret or JWT signing secret. Use a high-entropy bridge secret
(at least 32 random bytes) and a signing secret dedicated to this service.

With `OIDC_ISSUER` configured, the trusted Auth.js OIDC callback verifies tokens
and email verification, then POSTs `{issuer, subject, email, display_name}` to
`/api/v1/auth/oidc` with the same bridge authentication. Repeated issuer/subject
pairs resolve the same user; email collisions return 409 and never link accounts
automatically. A missing issuer disables OIDC. Both bridge routes are limited by
`LOGIN_RATE_LIMIT_REQUESTS` (5) per `LOGIN_RATE_LIMIT_WINDOW_SECONDS` (60), per
normalized identity and flow (Credentials email or OIDC issuer/subject), returning 429 with `Retry-After`. Authentication-disabled
development uses a single bootstrap owner. See [ADR 0009](adr/0009-user-authentication.md).

### Quality gates and clarification (lot 2)

Every turn returns authoritative `coverage` (`clear`, `partial`, `missing`) and a `readiness`
checklist; the Markdown document renders its `passed/total` count. Blank values and explicit
placeholders (such as `TBD`) are missing regardless of provider approval. The provider may
propose `partial_fields` as a list of `{field, reason}` objects. Required partial fields, unresolved contradictions and
blocking questions prevent advancement. A pitch needs at least five words; objectives need
numeric targets. These deterministic checks are bounded structural checks, not semantic proof.

When a stage starts, the assistant prepares it from the earlier stages before the user writes
(see the opening endpoint below). Every prepared field, optional ones included, is partial until the user confirms it, so an
opening never passes the gate: facts, decisions and resolutions returned by the provider are
dropped, and one question asks to confirm the whole proposal. A proposal is settled by that
answer, by a name the provider returns in `confirmed_fields`, or by another value.

Stage rules enforce three concrete risks across two categories, explicit event-storming
irrelevance, MVP capabilities, known impact actors and traceable backlog items. Stage 6 items
include `objective`, `definition_of_done`, `link`, optional `ears_criteria` (WHEN ... THE SYSTEM
SHALL ...); MVP items also supply `capability` from stage 2 MVP scope. The provider context exposes
`previous_fields` and `reference_catalog`: risk ids and derived goal/hypothesis ids
`<stage>:<field>:<zero-based-index>`. Revalidate links when an upstream list changes.

At most three active questions are presented per turn, ordered scope, security/compliance, UX,
technical, with `why_it_matters`, optional `options` and `recommended_option`, and `help_options`
(`[{"kind": "suggest" | "simpler", "option": "..."}]`): the options that ask for help, derived by
the server, never written by the model nor recommended. The full unresolved
collection stays in session JSON and continues to block gates. Resolved question ids append a
question/answer entry (`Q: … / A: …`) to the document's `Clarifications` log; its server timestamp
is in `stage_states[stage].clarifications[].created_at`, not in the Markdown.

A chosen option is sent as a structured answer (ADR 0013). A business option resolves its
question and becomes the clarification. The two help options never resolve a question: the
`help_questions` graph node asks the model for 2 to 4 candidate answers (they replace the help
options, none recommended) or for a plainer wording (options kept). That help is stored in the
stage's `question_help` list, the help of the last turn first in the order it was asked, with the
id of the question it was given to. A
gate question keeps the key of its check at the start of its id, so the help finds it again when
the gate rebuilds it; help also follows a question the model words differently for the same field,
except help on a rule question (such as a dependency cycle), which stays with that rule and what
makes it fail: its help is dropped once the fields of the stage or of the earlier stages, or the
conflicting statements, change. A click on a rule question still gets its help when the same turn
changes those, prepared for the question as it is now. Help is dropped
once its question is no longer open. The model grounds candidates in the pitch and the earlier
stages, never in a later one, which a reopening may make wrong. Help the model leaves missing or
unusable (fewer than two candidates, a "simpler" question that repeats the one shown) is repaired
once, then the turn fails with a retryable error. Options saved
by older versions ("Not decided yet…") are removed when a session loads and no longer answer.

D5 defaults are proposals in assumptions (`default_field`, `to_confirm`), allowed only for stage 2
`functional_gaps`/`edge_cases` and stage 3 `complexity_hotspots`. They render as **to confirm**;
no default populates stage fields or satisfies a required gate. Critical fields never default.
Existing saved states load with empty new metadata; older incomplete backlog items need refinement
before passing the stricter gate. No database migration or new environment setting is required.

### Delivery slicing domain exports

The final eighth stage produces `DeliveryFields.slices`: a `slice-0` walking skeleton and vertical
slices with backlog ids, owned domain, provided/consumed contracts, dependencies, integration
scenarios (Given/When/Then or EARS) and stubs. Slice lists replace completely on updates.
Domain checks enforce MVP assignment, contract ownership, cross-cutting work in slice-0 and an
acyclic graph. Waves derive from explicit dependencies, contract owners and the slice-0 foundation.
The stage document writes the slice table, the waves and the contract matrix only when they have
rows, and a slice its contracts, scenarios and stubs only when it has some: a plan with no slice
yet adds nothing. When the waves cannot be computed, the document says why, in the session language.
`services.delivery.export_slice_specs(fields, previous_fields)` returns filename-to-Markdown contents;
`export_backlog_json(fields, previous_fields)` returns JSON including backlog, dependencies and waves.
Both reject invalid plans. `previous_fields` maps stage string identifiers to serialized fields.
HTTP export endpoints are exposed by lot 6. Fake mode accepts `slices: <JSON array>`
or scripted typed responses. No environment variables or SQL migration are introduced.

## Evaluation

Run the packaged golden corpus without network access (also exercised by CI):

```bash
cd backend
LLM_MODE=fake uv run brainstorm-agent eval --output ../.evaluation-reports
```

To evaluate a LiteLLM alias, configure `OPENAI_BASE_URL` and `OPENAI_API_KEY` in
`backend/.env`, then run on demand:

```bash
LLM_MODE=openai uv run brainstorm-agent eval --model glm-5.3-flash \
  --model claude-opus-5-5 --judge-model claude-opus-5-5 \
  --output ../.evaluation-reports
```

The default target is `glm-5.3-flash`; the strong reference, simulator and judge
use `claude-opus-5-5`. No live evaluation runs in tests or CI. The command returns
1 when an expectation fails, 0 when all pass. Missing provider configuration
fails before any call. Reports (`report.md`, `report.json`) are overwritten in the
selected directory, which must stay outside version control (the default
`.evaluation-reports/` is ignored). Reports contain project information.

Use `--scenarios DIRECTORY` for custom YAML scenarios. Each file contains `id`,
`persona`, `hidden_facts`, `answer_mode` (`scripted` or `simulated`), `must_complete`
and `turns`. Each turn has `stage`, `answer`, `should_advance`, optional
`contradiction` (case-insensitive expected substring), and `recorded_analysis`.
Replay uses recorded typed analysis through the production graph, never recorded
gate decisions. Live mode ignores recorded analysis. Simulated mode sends only the
persona, hidden facts and the last assistant questions to the simulator; scripted
mode sends `answer`. Oracle checkpoints bound the number of turns. Divergence is
reported as failure without resetting or skipping stages. Stage 7 must be accepted
to complete the workflow. The four bundled scenarios cover vagueness,
contradiction, all eight stages, and justified event-storming irrelevance.

Reports include micro-averaged transition precision/recall (null if undefined),
turns per oracle stage, exhausted schema failures, total wall latency, target token
usage and separate simulator/judge usage. Stage 7 acceptance is a positive gate
decision. Failed attempts count as non-advancement; divergent checkpoints fail scenario
expectations and are excluded from per-attempt transition metrics. Latency includes simulator and judge work. Token cost means
token counts, not currency; provider retries that fail before producing analysis
may not expose usage. Replay labels results `recorded-fixtures`, never a measured
model score. Live document judging scores specificity, traceability and absence
of invented facts from 0 to 4, with an evidence rationale; rubric scores are
reported separately from deterministic gate expectations.

Simulator/judge errors are reported separately as `actor_errors`. A simulator
failure excludes the unattempted target turn from transition metrics. A judge
failure leaves the measured target gate result intact and omits its quality score.

### Application API (lot 6)

All session endpoints use the authenticated owner from ADR 0009. Foreign and soft-deleted
sessions return 404. `GET /api/v1/sessions?offset=0&limit=20&include_archived=false` returns
`items,total,offset,limit` (limit 1–100). Creation accepts an optional `title` and an optional
`language` (`en|fr`, default `en`): the welcome message uses it, and so does the session until the
user writes in a clear language. Session PATCH accepts
`title,archived`; DELETE soft-deletes. An archived session is read-only: renaming, turns, openings,
reviews, reopenings, edits, comments, research and benchmark selections return 409 ("Unarchive it
before changing it") until a PATCH sets `archived` back to false (a PATCH may rename it while
unarchiving it). A PATCH that changes nothing, such as archiving it again, keeps its date. It can
still be deleted.

Every 409 that a change of the stored session causes has the body
`{"detail": "...", "reason": "..."}`. `reason` tells clients what to read again without comparing
messages: `session_archived` (archived, maybe from another tab), `review_pending` (a review waits
for the owner), `stage_changed` (the session is no longer on the stage the request was made for,
or the review shown was replaced), `questions_closed` (the questions answered are no longer open),
`selection_changed` (another tab saved a different benchmark selection), or `conflict` for anything
else. Stream `error` events of code `conflict` carry the same `reason`
(`null` for any other code), and so does a research `error` (`null` when the provider failed).

`POST /sessions/{id}/turns` (under `/api/v1`) accepts
`{"content":"...","answers":[{"question_id":"...","question":"...","option":"...","stage":"...","field":"..."}],"stage":"..."}`
(either may be empty, not both; at most 20 answers; `stage` and `field` optional; the legacy message endpoints
accept the same body). The top-level `stage` is the stage shown when the message was written: once
the session is on another stage, the turn is refused with a 409 of reason `stage_changed`, before
the stream starts or, when another request moved the session meanwhile, as the stream's `error`;
nothing is stored. Without it, the turn goes to the current stage. The endpoint returns
`text/event-stream`. Named events carry JSON with a `type` discriminator: `turn.started`,
`analysis.status`, live `message.delta`, committed `document.updated` (with the new version;
absent on a turn that only asks for help, which writes none), `coverage.updated`,
optional `stage.changed`/`review.required`, then `turn.completed` or a sanitized `error` (code
`turn_failed`, or `conflict` when the request cannot succeed as sent, such as answers to questions
that are no longer open, with its `reason`). `coverage.updated` and `stage.changed` name the stage the turn processed,
even if another request moved the session between `turn.started` and the turn taking the lock. The user message is stored under the `turn_id` of `turn.started`, so a
client whose stream broke can tell from the session whether its turn was kept.
Answers are matched with the open (not resolved) questions of the current stage by id, then, for
an answer that names its stage, by the wording shown when exactly one open question of the same
`field` has it and that wording was not cut to the display limit. An answer counts only on the stage it names and with an
option its question offers (help options always count); any other answer is dropped and never
reaches the model. When several answers reach the same question, the last one wins. A turn with
nothing typed and no answer left is refused with a `conflict`. A turn that only asks for help
leaves the stage as it was: the model does not analyse nor challenge it, and it never moves the
session to the next stage; the stage keeps its last readiness verdict and its document, with no
new version nor transition record. The server words its reply from the help given, without a model
call; when no help could be given (the question changed since it was shown, or nothing usable came
back), the reply says so and asks to read the questions again. Questions given help are shown first among the three shown, the help of the last turn first,
in the order it was asked. Shown questions and options are cut to 2,000 characters (the
full contradictions stay in the document); the wordings sent back are limited to 20,000
characters each. Text in the form
`question` then `option` on the next line still confirms proposals for clients that send no answers.
A turn of clicks alone (nothing typed but the confirmation of every proposal, no section comment)
is applied by the server, with no analysis and no conflict check, when every click is one of:

- the confirmation of every proposal, or its "I want to change some: I will say which";
- "Both, depending on the context: I will explain" on a conflict question, also under an id saved
  by an older version (also when "Simpler question" reworded it): the conflict stays until the
  explanation comes, also on a turn the analysis reads and beside typed text; only naming one
  statement, or a later turn the analysis reads that resolves the conflict question and no longer
  lists it (neither the extraction nor the conflict check), settles it. Clicks alone that name no
  statement, or help asked on the conflict question, never do;
- a suggested answer (one of the candidates "Suggest a few answers" gave the question) on a text or
  text-list field: a text field takes it, a list gets it added;
- an option the analysis offered on a question about a text-list field that it marked
  `options_are_items` (every option is a candidate item of the field): the list gets it added. An
  unmarked question, as one stored by an older version or one whose options are actions, is read
  by the analysis.

Two different suggested values chosen for one text field (two queued questions about it) are read
by the analysis: the server fills nothing in that field and closes neither question itself; the
analysis tells which one holds or what both say, and which questions that answers; the questions
it leaves open keep their suggestions. Options the help replaced ("Put it more simply") are never
items the analysis marked; a simpler wording around the same options keeps them as items.

Such a turn calls no model for its analysis or its reply: the server writes the reply in the
session language, listing each clicked question with the option chosen, then the help asked, or
the stage verdict once the stage is clear, or the next open question. A model outage does not lose
the click. Help asked beside the clicks still asks the model; if that fails, the clicks are kept
and the reply says the help could not be prepared. A click that adds an item on the gap question a
stage check asks about a list field closes that gap; an item already in the list (up to case,
spacing and final punctuation, and never added twice), an item the analysis left out of the list
it set, or another question on the same field, leaves it open, also beside typed text the analysis
reads, unless that text adds an item neither stored nor clicked for the field, removes a stored
one, or confirms the list as it is. Beside clicks, an
analysis that repeats any list as it was (structured items compared by content) does not close
its gap either, and a gap a click answered closes even when the analysis repeats its reason. Help asked on the conflict question
picks no statement: the conflict stays.

Such a turn changes nothing else. It resolves the clicked questions and records their
clarifications; a field it fills gets a fact stating its new value, and the questions and the
missing-field note about that field are dropped. Other questions, even on the same field ("Who
validates?" next to "Who uses it?"), other fields, facts and conflicts stay as stored. The summary
is rewritten by the server from the checks it just ran: the fields that are clear, those still to
clarify and the other checks that fail, in the session language. A conflict deferred with "I will
explain" stays open, on later turns too, until an option names a statement or the analysis marks
its question resolved on a turn that may explain it (not clicks alone on other questions, nor help
on the conflict question) and no longer lists it (`StageState.deferred_contradictions` lists what
was put off; `null` for a
stage stored before it existed, whose last conflict answer tells).
The confirmation confirms every proposal; what was left open on a proposal stays as its partial
reason. A suggested answer that replaces a proposed text settles it, and so does choosing the
proposed text itself; a proposed list a click adds to stays to confirm unless the turn also
confirms every proposal, and no fact states it until then, also when the click comes with typed
text and the analysis leaves the list as it was (a gap the analysis finds on it joins what is
left open on the proposal). Every other click (a conflict choice, the action of a rule question, an
option offered on a text or structured field or on a question about no field, a suggested answer
on a structured field or on no field), and any click beside typed text or a section comment, is
read by the analysis like typed text, and the conflict check runs. A turn that says nothing (help
only, or the proposal question copied alone, as written or as reworded on request) asks the model
nothing, writes no document version and no transition decision, and leaves the stage, its verdict,
its checks, the questions they asked and its staleness as stored (ADR 0015); a stage stored before
its checks were kept is checked again. The proposal question copied alone gets a fixed reply in
the session language ("Nothing changes for now…"); copied beside a help request, the help is the
reply.

The question confirming every proposal is named by the fields it proposes and their values: a
confirmation chosen while it proposed something else, as in another tab before a proposal was added
or changed, confirms nothing, nor answers another question worded the same way. The proposal
question is known by its id: the analysis may not ask it, as written or as reworded on request, and
another question worded the same way neither confirms nor blocks the proposals; one stored earlier
leaves at the next turn, and a click on it answers nothing. The confirmation typed alone counts as
its click, even beside a request for help or other clicks, and is recorded as its answer; with no
proposal question open it says nothing, even on a stage never analysed. Typed beside another option
chosen for that question, such as changing some, or beside help asked on it, it confirms nothing
and is not recorded as its answer. A clicked suggestion's clarification names the field its help
fills. When typed text settles another question on a field a click answered, its clarification is
the typed text, not the clicked value.
Each question a turn resolves gets a clarification, under the question as first asked (not a
simpler wording given on request): the option chosen, or, for typed text, what the
turn set in the question's field (the whole message when the question has no field or the turn
left it as it was). The document lists each distinct answer once, after the questions it answered.
The stored user message is the typed text plus one line per chosen option (`option (N questions)`)
and one line per help request naming its question: `<help option>: <field>`, or the question's
wording on one line when it has no field, another help request of the turn shares that field, or
another open question asks about it. The interface shows it as the short help label and the
field's label ("Simpler question: What is clear").
Deltas are tentative until completion. While the turn is silent, the stream sends a
`: keepalive` SSE comment every 15 seconds; clients ignore it. Reconnect/replay is not supported. Legacy message endpoints
are unchanged. OpenAPI documents the full event union.

`POST /sessions/{id}/stages/{stage}/opening` takes no body and streams the same events: the
assistant starts the current stage without any user message. It works once per stage, on a stage
after the pitch that nobody worked on yet; otherwise, or while a review is pending, it returns 409.
If the session moved to another stage after the request was accepted, the stream ends with an
`error` of code `conflict` instead of opening that other stage.
The workspace calls it after each move to a new stage. A message streamed by the workspace (`POST /sessions/{id}/turns`) that only copies the proposal
question or its confirmation on such a stage says nothing: the turn opens the stage as this endpoint
would, and the message is kept in the conversation, unless a section comment is pending: the turn
is then analysed with it. The legacy message endpoints and the facade do not open it: there, such a
message says nothing. The legacy message endpoints and the
OpenAI-compatible facade do not: there, a new stage starts with the next user message.

- POST `/sessions/{id}/stages/{stage}/reopen`: earlier visited stage; downstream state becomes stale,
  and a review pending on a stage that became stale is dropped (a session saved with one by an
  older version loads without it).
- PATCH `/sessions/{id}/stages/{stage}`: `fields` maps field names to typed JSON values;
  `items` maps facts/assumptions/decisions/risks to replacement collections.
- A fact may name the stage `field` whose value it states. It holds the current value of that field:
  a turn or an edit that changes the field (retracting its last item included), or a turn that
  states it in another fact (not one repeated as stored, whatever its case, spacing or final
  punctuation, nor one given the field it lacked), replaces it, even when the turn lists the old
  fact again. Earlier document versions keep the older fact. A fact saved before facts named their
  field, or given by a provider without a `field` key, counts as naming the field of its generated
  form `<field>: <value>` (a stored fact sent back or repeated by id and words, whatever its case,
  spacing or final punctuation, its field left out, keeps the field it was stored with, null
  included); once saved, every fact names its field, in the stage state and in stage documents
  alike, `null` included, and a `null` field is never inferred again. Facts sent back in `items` as
  read, or listed again by the turn, do not bring back the fact of a field the same edit or turn
  changes (the same field and the same words, whatever the id, case, spacing or final punctuation;
  on a field the change only retouched (same words, even next to added items), a fact other than the
  old one sent back as it was states the new value when it carries a word whose case changed, as
  written, or when the field changed only spacing, apostrophes or punctuation; the old fact sent
  back as it was stays old); a fact naming a field the stage does not have is refused by an edit and
  names no field from a turn (from its first turn on, whatever its text says). The facts of
  unchanged fields stay. The same words stating two fields are two facts, and a fact given again
  with its field replaces the same words saved without one, in turns and edits alike. A turn merges
  stories, risks, spikes and cross-cutting work by item id; an edit replaces each list it sends, so
  send it whole. Either way their facts give way only when a stored item changes or leaves, not when
  an item is added.
  Only the active stage is editable; validation and a new document version follow every edit.
  A field an edit fills with a usable value, where it held none or a placeholder such as `TBD`, is
  answered as a turn would answer it: the open questions on it (by their own field or the one their
  help names), its missing-field note and the facts
  the stage held on it while it had no value go. A partly covered field the edit rewrites with a
  usable value no longer needs its open questions either. A
  field an edit changes loses its partial-coverage reason and, when its value is usable, gets a
  fact `<field>: <value>` stating it; a fact in that form with another value, or on a field left
  with no usable value, gives way, and one stating it in other words is kept instead. A collection
  an edit or a turn only adds to keeps the facts on its items, and the fact stating its whole
  former value follows the new one (an edit states it when no fact on it remains); an empty
  collection states nothing.
- PATCH `/sessions/{id}/stages/{stage}/fields/{field}`: `{"value": ...}`.
- POST `/sessions/{id}/comments`: `stage,section,body`; feeds the next successful analysis (a turn
  that only asks for help on questions is not analysed and leaves them pending). A comment on a
  later or a stale stage waits until that stage holds again.
- POST `/sessions/{id}/review`: `stage,action,requested_at,note?`; actions are
  `approve|reject|request_changes`. `requested_at` is the `pending_human_review.requested_at` the
  user reviewed: a 409 refuses the decision when an edit or a turn replaced that review since.
- GET `/sessions/{id}/stages/{stage}/documents`: immutable versions.
- GET `/sessions/{id}/stages/{stage}/documents/diff?from_version=1&to_version=2`: unified diff.
- GET `/sessions/{id}/export/markdown|json|backlog_json|slice_specs`: consolidated document,
  snapshot, backlog with slice assignments, dependencies and waves, or validated slice specifications. `backlog_json` and `slice_specs` return 409 for a missing, invalid or stale delivery plan, or one whose stage gate still fails; `json` is always available, and `markdown` returns 409 only
  when the session is written to during every reading of it (export it again).
- GET `/sessions/{id}/export/archive`: ZIP of every document: `framing.md` (consolidated),
  `stages/<stage>.md` (latest version of each visited stage) and, when the delivery plan is
  exportable, `delivery/slices/<slice>.md` and `delivery/backlog.json`. An unready plan returns no
  409: the delivery files are left out until it is ready. Like `markdown`, it returns 409 only when
  the session is written to during every reading of it (export it again). The chat and older versions stay in the
  JSON export. `markdown`, `slice_specs` and the archive's `framing.md`, `stages/*.md` and
  `delivery/slices/*.md` are written in the session language (`SessionOverview.language`, `en|fr`), with field labels such as "Pitch
  summary" instead of `pitch_summary`, the parts of structured items (stories, risks, slices)
  named the same way, and the values of yes or no fields in that language; only
  template words are translated (benchmark labels and recommendations included), never what was
  said, sourced nor quoted as inline code (read as CommonMark reads it). A part named like a part
  of another field's items stays as written, and the renderer escapes the colon of one written in the
  prose of an item's text (`objective\: `), never in its code (fenced, indented, inline or in a
  quote, also one opening a list item or nested with an indented marker), after doubling the backslashes the user wrote before it. A document diff compares the
  stored Markdown, escapes included. A passed check an older version wrote with its failure
  message reads as what holds.
  Both exports, the backlog and the slice specifications are written from one reading of the
  session, with the document version it names for each stage; Markdown indentation counts a tab up to the next multiple of four columns, also after a quote marker. A passed check says what holds, or why it did not apply. A stale stage (an earlier stage reopened or a new benchmark saved
  since) is marked "(to review)" after its heading in `markdown` and opens with a "To review" banner
  in the archive. The JSON
  exports keep the stored English documents; `json` reads the session on its own, outside that
  single reading, so a turn stored meanwhile may show in it.

Session snapshots expose stage coverage, readiness, prioritized question options, clarifications
and stale markers. In `GET /api/v1/sessions/{id}` and other session responses, each
`stage_states[stage].partial_fields` maps field names to objects. The JSON export at
`GET /api/v1/sessions/{id}/export/json` uses the same shape under
`payload.session.stage_states[stage].partial_fields`.

```json
{
  "users_actors": {"status": "proposed", "detail": null, "language": "en"},
  "problem_statement": {"status": "partial", "detail": "Which teams are affected?", "language": null}
}
```

A `proposed` field has a value awaiting confirmation. A `partial` field still needs
clarification. `detail` holds any remaining gap and can be null. `language` records the
proposal's original language (`en` or `fr`) when known and is null otherwise.
`CORS_ORIGINS` is an explicit JSON allowlist, empty by default.
Run `cd frontend && pnpm generate:api` to regenerate the committed OpenAPI and TypeScript in
`src/lib/backend/generated/` (including the stage field specs used by the coverage panel).

The CI quality job also runs the application persistence regression on an isolated PostgreSQL 17
database: Alembic upgrades, bounded question/review identifiers, streamed turns, review persistence
and soft deletion. For an equivalent local check, set `TEST_POSTGRES_URL` to an isolated database
named `brainstorm_test` and run `tests/integration/persistence/test_application_postgres.py`.
The test is skipped when that variable is absent.

### Similar products research

Stage 1 and later expose an optional, explicitly triggered snippet benchmark, built from the pitch
and from the stage 1 framing once answered (it can run right after the pitch). Users select features;
only selected candidates become benchmark decisions and stage 2 context. Reruns are versioned.
Markdown and JSON exports include Benchmark. Apply migration 0003 through the init service.

`SEARCH_PROVIDER=none|searxng|tavily|brave|litellm|fake` defaults to `none` (control hidden).
SearXNG requires `SEARXNG_BASE_URL`; Tavily/Brave require their `*_API_KEY`, with configurable
`*_SEARCH_URL`. LiteLLM requires `LITELLM_SEARCH_URL`, `LITELLM_SEARCH_API_KEY`, `SEARCH_TOOL_NAME`.
`SEARCH_TIMEOUT_SECONDS` bounds each call. `fake` requires `LLM_MODE=fake`. See backend/.env.template.

The deployment uses internal SearXNG with no published port and versioned JSON-enabled settings in
`deploy/searxng/settings.yml`. Provision `BRAINSTORM_SEARXNG_SECRET` in 1Password and Dockhand before
merging; Compose requires it. The image consumes `SEARXNG_SECRET`. Never commit its value.
The settings enable only Yahoo: from the homelab egress IP, DuckDuckGo, Brave, Google and Qwant
are blocked and Bing returns off-topic pages. SearXNG reads them at startup, so restart the
`searxng` container after changing them (a Dockhand redeploy does not recreate it).
For dev, set the secret, `SEARCH_PROVIDER=searxng`, and use `docker compose --profile search`.

Owner-scoped API: `GET /api/v1/sessions/{id}/research` returns `ResearchHistory`
(`{"enabled": bool, "benchmarks": [...]}`); `POST` streams `research.started` and
`research.completed` (its data is the new benchmark) or `error` (`{"message": ...}`; a conflict met
while running, such as the session archived meanwhile, gives its own message), all described
in OpenAPI as the `ResearchEvent` union; `PATCH /research/{benchmark_id}/selection`
replaces `selected_ids`. The optional `read_ids` is the selection the client showed as kept: when
the stored one differs, another tab saved meanwhile and the save is refused with a 409 of reason
`selection_changed`; the client reads it again before saving over it. Saving the set already
stored changes nothing and is never refused, even when another tab saved it first: no framing
version, no stale stage. A new selection versions the framing and makes later stages stale, dropping a review pending
on one of them. Empty results are valid. No search result page is downloaded.
