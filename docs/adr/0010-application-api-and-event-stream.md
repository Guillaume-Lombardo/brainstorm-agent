# ADR 0010: Application API and event stream

- Status: Accepted
- Date: 2026-11-13

## Context

The Next.js workspace needs a stable contract for session management, incremental turns,
document editing and review. Authentication and tenant isolation already belong to the session
service (ADR 0009); stage validation belongs to the domain (ADR 0007 and lot 2).

## Decision

Keep legacy message and export endpoints compatible. Add an application router under
`/api/v1/sessions`, delegating every operation to the same owner-only service.

Session title, archive, soft deletion, section comments and downstream stale markers use additive
fields in the existing JSON state. Existing rows acquire defaults when deserialized; no relational
migration is needed. Deleted sessions return 404 on every access path and are excluded from lists.
Pagination uses offset/limit with a deterministic creation-time/id order.
An archived session is read-only on the server, not only in the interface: every change to its
content or title returns 409, checked under the session lock, and the interface offers no rename
for it. The metadata PATCH that unarchives it (renaming it at once if asked) and the deletion stay
allowed: archiving keeps the work, it does not forbid discarding it.

Only earlier visited stages may be reopened. This clears pending review and marks every visited
downstream stage stale. Whatever makes a stage stale (a reopening, a new benchmark selection) drops
a review pending on it: approving it would move the session past a stage that no longer holds. A
session saved with such a review by an older version loads without it, so the chat goes on.
Research that meets such a conflict while it runs (the session archived meanwhile) ends its stream
with that conflict's message, not the generic provider error. A completed turn carries the stage it
left the session on, which the interface applies even when its reload fails. Direct edits require the active stage, replace supplied field values or
item collections, run the shared deterministic gate and create an immutable document version.
Edits never advance the workflow. A fact may name the field whose value it states; an edit or a
turn that changes that field (retracting its last item included) replaces the fact, so the document
shows the current value and earlier versions keep the older one. An edit that sends the facts back
as read, or a turn that lists it again with the same field and words, does not bring that fact
back; one text stating two fields stays a fact of each. Turns and edits share the rule that tells a
field changed. Collections merged by item id (stories, risks, spikes,
cross-cutting work) replace their facts only when a stored item changes or leaves: an added item
keeps the facts on the others. Facts saved before that rule are
bound to their field when they have the generated form `<field>: <value>`, once, when the stage
state or a stage document loads; from then on every stored fact names its field, `null` included, and a `null` is
never inferred again. An edit replaces each list it sends; a turn merges collections by id. Complete edits rebuild pending human review when configured.
Blocking questions cannot be removed through direct edits; they require a conversational answer.
Unchanged values retain partial-coverage findings. Section comments enter the next analysis context and are marked
consumed only when that turn commits.

The turn endpoint streams named SSE events containing discriminated JSON payloads:
`turn.started`, `analysis.status`, `message.delta`, `document.updated`, `coverage.updated`,
optional `stage.changed` and `review.required`, then `turn.completed`.
A dedicated worker thread owns each turn's synchronous SQL/Redis operations and provider loop,
relaying events to the HTTP loop without blocking other requests.
Failures terminate with a sanitized `error`, whose message says so when another request still holds the session. Deltas come from the conversational provider stream
and remain tentative until commit. Cancellation of the stream generator cancels its turn task. Transport disconnect detection is
best effort; a turn already entering persistence can commit in full after a disconnect. There is no event replay,
Last-Event-ID recovery or automatic retry contract. HTTP authorization and pending-review errors
occur before stream headers; runtime failures use the terminal error event.
`POST /sessions/{id}/stages/{stage}/opening` streams the same events for a turn the assistant
starts: no user message is stored. The stage in the path travels with the turn and is checked
again under the lock, so a session moved on meanwhile is never opened on another stage. The client requests it instead of the server chaining it to the
transition, so that a transition commits on its own, a failed opening can be retried, and a review
decision stays a short request. The stage in the path must be the current one, unopened; the check
runs before the headers and again under the session lock, so two tabs cannot open it twice.
While the worker stays silent (a long provider call or its retries), the stream sends a
`: keepalive` SSE comment every 15 seconds. It is transport only, outside the event union, and
keeps the frontend proxy and the reverse proxies from closing a turn that is still running.

Coverage, readiness, question priorities/options and clarifications reuse the lot 2 models.
The OpenAPI SSE response references the discriminated event union. The generated snapshot and
TypeScript are committed under `frontend/src/lib/backend/generated/`; `pnpm generate:api`
regenerates both without starting an HTTP server. The mock UI keeps its presentation types where
the shapes differ; real HTTP wiring is lot 7b.

Consolidated Markdown and JSON exports remain available. Backlog JSON and slice specifications delegate to the delivery export functions introduced in
lot 4. Backlog exports include effective dependencies, full items and delivery waves; slice specs
map safe filenames to Markdown. Missing, invalid or stale delivery plans return 409.
The archive export bundles the same documents, one Markdown file per stage, as a ZIP built in memory
by the service, so that authorization and delivery rules stay in one place. It leaves the delivery
files out instead of failing while the plan is not exportable.
CORS is disabled by default and accepts an explicit configured origin allowlist.

## Consequences

Application authorization stays centralized and routes contain transport mapping only.
JSON additions avoid a migration while preserving persistent annotations across restarts.
Offset pagination can shift under concurrent creation; consumers should refresh lists.
SSE consumers must discard tentative content after a terminal failure.
