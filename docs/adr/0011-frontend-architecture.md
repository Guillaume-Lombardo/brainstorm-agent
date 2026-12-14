# ADR 0011: Frontend architecture

- Status: Accepted
- Date: 2026-11-13

## Context

Lot 7 adds a Next.js workspace on top of the application API (ADR 0010) and the user model and
login bridge (ADR 0009). The browser must never hold a backend credential, the workspace must
follow the backend contract without a hand-maintained copy, and the backend stays the only place
where stages are validated (AGENTS.md: no business rule in the UI or in prompts alone).

Lot 7a built the UI on provisional types and an in-memory mock backend. Lot 7b connects it to the
real contract.

## Decision

**Backend for frontend.** The browser only calls `/api/backend/*` route handlers on the Next.js
server. `src/lib/backend/` is the only module that talks to the backend; it is `server-only`.
Caddy does not route `/api/v1/auth/*`, so the login bridge is reachable from the frontend
container only.

**Authentication.**

- Auth.js v5 with JWT sessions (8 h). The Credentials provider calls `POST /api/v1/auth/verify`
  with `X-Auth-Bridge: AUTH_BRIDGE_SECRET`.
- The optional OIDC provider is registered only when issuer, client id and client secret are all
  set. A profile signs in only with `email_verified: true` and an e-mail address (`signIn`
  callback). It is then linked or provisioned through `POST /api/v1/auth/oidc` by issuer and
  subject.
- Every session call carries a fresh HS256 JWT (`sub` = backend user id, `iss`/`aud`, default
  60 s) signed with `BACKEND_JWT_SECRET`. Both secrets are at least 32 characters and must
  differ; they are checked on first use, so builds need no secret.

**Login attempt limiting.** The backend already limits login attempts per normalized e-mail (5
per minute by default), shared through Redis across instances. The frontend adds no limiter of its
own:

- A per-IP limit in Next.js would key on a client address that is not trustworthy behind the two
  reverse proxies (Nginx Proxy Manager, then Caddy).
- That limit would also be per-process.

The backend 429 becomes a `CredentialsSignin` subclass with `code = "rate_limited"`, shown as "Too
many sign-in attempts".

**Contract.**

- `pnpm generate:api` writes `generated/api.ts` (openapi-typescript) and `generated/stage-fields.ts`
  (the stage field contracts: name, label, gate-required flag, value kind) from the backend app.
- `types.ts` only gives short names to generated schemas and adds the iteration constants (`STAGES`,
  `TURN_EVENT_TYPES`, ...). The constants are checked against the generated unions with
  `satisfies`.
- The HTTP client derives paths, parameters, bodies and responses from the generated `paths`, so a
  contract change fails the type check.
- `components/workspace/view-model.ts` derives presentation from the backend state (stepper status,
  field coverage, editable kinds, inline-edit drafts). It never re-validates a stage.

**Turns.** `POST /api/backend/sessions/{id}/turns` relays the backend Server-Sent Events
unchanged and unbuffered, keepalive comments included (the parser ignores comments). The relay
ends a stream that stays silent for 60 seconds (four backend keepalives) with a `turn_failed`
`error` frame and cancels the backend request; the LLM timeout no longer bounds a turn there. The browser reducer applies `message.delta` as tentative text and
`coverage.updated`, `stage.changed` and `review.required` as state patches, and shows the version
`document.updated` carries without reading the documents again. It reloads the stored session
after `turn.completed`; that reload reads no document either, since the turn pushed its version.
The stream announces only the version its own turn wrote. The stored session then serves as the
check: when the latest version known on screen has gaps in its numbers, or is not the stage's
latest version in `document_versions` (another tab wrote one, maybe during a turn that only asked
for help, even with the same Markdown), the panel reads the documents again, once for each stored
version it sees. Until the version the stored session names is on screen (or while its read
fails), the review decision waits. A version newer than the stored session knows (written
meanwhile) has the session read again, so the review decided is the one of the version on
screen. A stage missing from `document_versions` counts as version 0, and the session is read
again once for each stage and stored version. Every response that returns the whole session
(reads, comments, edits, reviews, renames) carries `document_versions`, read with the state it
goes with (the read is retried when a write lands between the two). A change or a turn that
starts, or a change saved, discards a session read still running, so an older read never
replaces it. The versions pushed stay known while the workspace is open (each one is stored), so
a failed read keeps them on screen with a notice. A pushed version shows at once, even before
the history is first read. A session read the panel asked for and the workspace dropped (a
change answered meanwhile) is asked again. An open comparison belongs to the stage and version it
was opened on: another stage or a newer version shows its own document, never a comparison still
loading. Choosing the latest version in the version list follows the
latest one: a version pushed next replaces it. A request refused before it starts (the clicked questions closed in another tab, for instance)
reloads the stored session and gives back only the clicks whose question is still open. A terminal `error`, or a refused request, restores the message in
the composer, before any text typed meanwhile.

**Queued answers.** The composer and the answer options stay usable while a turn runs. The
options of the retained questions are buttons under the last assistant message; the reply itself
asks the questions without listing the options. Questions offering the same answers share one row of
buttons: one click answers each of them, in one turn. When they all share it and the reply already
words them, the buttons do not repeat the questions. Help (candidate answers, a simpler wording) is
not an answer: it is offered one question at a time, under the answers of a question asked alone or
in a quieter list named by field, never recommended and never shared by several questions. A click is sent as structured answers
(ADR 0013), and the conversation shows it as one line per option. What is sent while a turn runs
joins a queue, in browser memory only, and goes as one turn when the running one completes, so
several answers cost one turn. Answered
questions leave to the next retained ones, never more than three at a time. The queue stays for the user to send or remove when the turn
fails, a review is pending or the stage changed: an answer never moves to another stage on its own,
and later turns do not send it either. A message whose stream was cut comes back to the composer
when the stored conversation does not hold it.
The backend still processes one turn at a time per session.

**Stage openings and markers.** After a turn or an approval moves the session to a stage nobody
worked on, the workspace holds the queue, asks the backend to open that stage, then sends what the
user queued meanwhile. Loading a page never starts an opening: a "Start this stage" button does,
after a failure for instance. Messages carry their stage; the conversation shows a marker wherever
it changes, in another color when the session went back to an earlier stage.

**Theme and language.** Both are display preferences of the browser, not of the account: cookies
`theme` (`light` or `dark`; absent means the system) and `lang` (`fr` or `en`; absent means the
browser language, then English). The root layout reads them on the server, so the first paint is
already right and needs no inline script. Colors are tokens written once with `light-dark()` and
follow `color-scheme`; components use tokens only, never a per-theme variant. Texts are two typed
dictionaries in `lib/i18n/` (`fr` must have every key of `en`), without a library. Switching
language renders the server components again and keeps the client state, a running turn included.

Changing the interface language leaves the conversation, documents and exports in the session
language. The workspace translates known readiness messages and errors for display. It preserves
details after a recognized label and shows unknown text as received.

The backend renders each new document version from a typed snapshot in the session language
([ADR 0018](0018-structured-stage-documents.md)). The document tab reads the typed sections
directly and displays stored Markdown for older versions without a snapshot. It folds the stage
assessment (fields, checks, transition) and hides sections left empty; exports keep everything.

**Benchmark.** From stage 1, where the deployment searches the web, the benchmark has its own tab
in the right column, beside the document and the delivery plan, instead of a band above the
conversation: the conversation keeps its height, and the benchmark its room. The tab stays
mounted when another one is shown, so a selection or a search in progress survives a look at the
document.

**Errors.** Every proxy error is `{"error": {"code", "message", "retryAfterSeconds?"}}` with the
status relayed:

| Status | Code |
|---|---|
| 401 | `unauthorized` |
| 403 | `forbidden` |
| 404 | `not_found` |
| 409 | `conflict`, or `review_pending` before a turn stream |
| 422 | `validation_error` |
| 429 | `rate_limited`, with `Retry-After` |
| 502/504 | `llm_error` |
| 503 | `backend_unavailable` |

Details of 5xx responses are never relayed. `BackendError` is recognised by a registered symbol
brand: Next.js bundles the module more than once (route handlers, Auth.js callbacks).

**Browser hardening.**

- Mutating proxy requests are rejected unless they prove they are same-origin
  (`Sec-Fetch-Site: same-origin`, else an `Origin` equal to `AUTH_URL` or the request host; one
  of them is required, and a present `Origin` must match) and carry a JSON body, on top of the
  `SameSite=Lax` session cookie.
- A review decision names the `requested_at` of the review on screen; the backend refuses it
  once an edit, a turn or a benchmark replaced that review. When the document of the stage under
  review is on screen, the decision buttons wait while its latest version loads or an older one
  is read; without it on screen (chat on a phone, collapsed column, other tab or stage), the
  user decides without reading, and reopening a stage never waits.
- Identifiers are validated before they become URL segments.
- Pages send a Content Security Policy:
  - `default-src 'self'`;
  - `img-src 'self' data: blob:`, so stage Markdown cannot load remote images;
  - `connect-src 'self'`;
  - `frame-ancestors 'none'` and `object-src 'none'`;
  - inline scripts allowed, because Next.js hydration needs them (`eval` in development only);
  - no `form-action`, because SSO redirects to the identity provider.

**Tests.**

- Vitest and Testing Library cover the view-model, the reducer, the components, the HTTP client and
  the route guards, with fixtures typed against the generated contract.
- Playwright runs the production build against the real backend in `fake` LLM mode on SQLite
  (`scripts/e2e-backend.mjs`), with no Docker and no Redis. It runs locally and in the
  `frontend-e2e` CI job.
- The in-memory mock backend is removed: one contract and one implementation.

## Alternatives considered

- Browser calls to the backend with CORS and a browser-held token: exposes a backend credential
  and duplicates authorization logic.
- Keeping the mock backend for UI work: a second implementation that drifts from the contract. The
  fake LLM mode gives deterministic data without it.
- A per-IP login limiter in Next.js: see above. The backend's per-identity limit is shared and
  already enforced.
- An i18n library and localized routes: the interface is private, has two languages and no text to
  index; a typed dictionary is enough.
- Identifying readiness messages by code would change the API contract. A changed English
  message stays in English until the dictionary includes it.
- Nonce-based CSP: requires dynamic rendering of every page and middleware; deferred until scripts
  from other origins are needed.

## Consequences

- Positives:
  - A contract change breaks `pnpm typecheck`.
  - No secret reaches the browser.
  - The end-to-end tests exercise the real auth, proxy and stream path.
- Negatives:
  - UI development needs `uv` to run the backend (`pnpm dev:backend`).
  - `'unsafe-inline'` scripts stay allowed.
- Risks:
  - The JWT secret and the bridge secret are shared between two services. Rotation needs both to be
    redeployed together.
