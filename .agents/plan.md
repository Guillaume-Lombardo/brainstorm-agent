# plan.md

## Roadmap v2: working agent, delivery slicing, Next.js application (remaining work)

- Status: `in progress` (lots 0 to 28 delivered, lot 29 under review)
- Context: the 2026-11-12 audit found a solid infrastructure layer (auth, rate limiting, metrics,
  migrations, deployment assets) but a product loop that does not work end to end:
  - in `openai` mode the prompt never states the required field names checked by the validator,
    there is no structured output, and no retry/repair on invalid JSON;
  - extracted fields are overwritten on each turn instead of accumulated;
  - the heuristic mode only parses `key: value` lines and lets a one-character pitch pass stage 0
    by injecting canned ambiguities;
  - transition validation checks field presence plus a few hard-coded rules (3 risks minimum,
    stage 3 relevance justification, no blocking question), but nothing about vagueness or
    consistency;
  - the final deliverable is a flat backlog: no vertical slices, contracts or dependency graph that
    would allow parallel, integration-testable development;
  - streaming is a single final chunk, token usage counts words, the Redis lock TTL (30 s) is
    shorter than a worst-case turn (2 LLM calls x 30 s), sessions have no owner.
- Target: a monorepo application with a `backend/` (FastAPI + LangGraph + Postgres, LLM reached
  through LiteLLM with an OpenAI-compatible API) and a `frontend/` (Next.js + shadcn/ui).
- Out of scope: OpenWebUI agent mode / Pipe Function (deferred), group or team management,
  multi-agent personas, a "quick mode" that skips gates (conflicts with the no-skip rule).
- Delivery: one PR per lot, in order. Lots 6 and 7 may overlap once the event contract of lot 6 is
  merged.

### Decisions (validated with the user)

- D1. Authentication: login/password in the frontend, plus OIDC when configured. Multi-user, every
  session has an owner, no groups for now.
- D2. Monorepo: backend moved to `backend/`, frontend in `frontend/`.
- D3. Generated stage content follows the user's language; schema keys stay in English. Since
  lot 25 the deliverable and its exports also show their headings and labels in the session
  language.
- D4. An earlier stage can be reopened; downstream stages are marked `stale` until revalidated.
- D5. Non-critical gaps may be recorded as default assumptions, always flagged "to confirm";
  critical fields can never default.
- D6. Evaluation models through LiteLLM aliases: strong model `claude-opus-5-5` (Opus 5.5), cheap
  model `glm-5.3-flash`.
- D7. A new eighth stage `stage_7_delivery_slicing` follows backlog synthesis.

### Defaults assumed (change if needed)

- Users are created by an administrator through the CLI; no self sign-up in v1.
- Password reset through the CLI only in v1.
- Existing sessions are assigned to a bootstrap user by the ownership migration.
- Prompts move to a new `v2` prompt folder (lot 1); `v1` stays untouched.

### Lot 0: Monorepo restructuring

- Objective: move the backend under `backend/` without behavior change, ready for `frontend/`.
- ADR impact: `required` (`docs/adr/0006-monorepo-layout.md`)

#### Steps

- [x] Move `src/`, `tests/`, `migrations/`, `alembic.ini`, `pyproject.toml`, `uv.lock`, `ruff.toml`,
      `.python-version`, `Dockerfile`, `docker/` and the backend env files to `backend/`.
- [x] Keep at the root: `AGENTS.md`, `agent.md`, `SKILLS.md`, `skills/`, `docs/`, `deploy/`, compose
      files, `.github/`, `.pre-commit-config.yaml`, `README.md`, `plan.md`, license and community
      files.
- [x] Merge the duplicated `.env.example` / `.env.template` into one backend `.env.template`.
- [x] Update CI (working directory, path filters per app), pre-commit hooks, compose build contexts,
      prompt base path defaults.
- [x] Update `AGENTS.md` (layout, pre-PR checklist commands), `README.md` (root overview + backend
      section), local skills that reference paths.
- [x] All existing checks green from `backend/`.

### Lot 1: Make the agent loop work with a real OpenAI-compatible model

- Objective: a free-form conversation through LiteLLM can complete every stage, with the state
  accumulating across turns and strict, typed LLM outputs.
- ADR impact: `required` (`docs/adr/0007-typed-stage-contracts-and-structured-outputs.md`)

#### Steps

- [x] Replace `extracted_fields: dict[str, Any]` with one Pydantic model per stage; the model is the
      single source for required fields, field descriptions, the prompt field list, validation and
      the JSON schema sent to the LLM.
- [x] Request structured outputs (`response_format` JSON schema, strict) generated from those models;
      add a configurable fallback (`json_object` or tool calling) for models without schema support
      (to verify for `glm-5.3-flash`).
- [x] On schema or JSON failure, retry once with the validation error fed back; then return an
      actionable error (no silent partial state).
- [x] Patch semantics: the LLM returns field updates, new items and resolved item ids; the server
      merges them into the accumulated stage state. Stable ids for facts, assumptions, decisions,
      risks, questions and backlog items across turns.
- [x] Prompt context: stage contract (fields + descriptions), current accumulated values and
      coverage, last N transcript turns, compact summaries of previous stages (no full session JSON
      dump).
- [x] Split the turn into a bounded structured analysis call and a conversational reply call that
      can be streamed; the contradiction challenge becomes an optional pass returning findings only
      (`LLM_CHALLENGE_PASS=off|findings`).
- [x] Async LLM client and turn processing (`AsyncOpenAI`).
- [x] Remove canned stage-0 fillers; the heuristic adapter becomes an explicit deterministic test
      double (`LLM_MODE=fake`, scripted responses); `openai` becomes the documented default.
- [x] New prompt folder `v2` with the field lists and output contracts.
- [x] Real token usage from the LLM response in turn records and in the OpenAI-compatible facade.
- [x] Settings validation: session lock TTL greater than the worst-case turn duration.
- [x] Use or delete the unused Markdown rendering prompt.
- [x] LiteLLM example config with the `claude-opus-5-5` and `glm-5.3-flash` aliases.
- [x] Contract tests with recorded LLM responses (valid, invalid JSON, schema mismatch, partial
      patch, retry path).

### Lot 2: Quality gates and elicitation (patterns from Spec Kit, Rasa CALM, Kiro)

- Objective: the gate blocks vague or contradictory answers through code, and each turn asks few,
  prioritized questions.
- ADR impact: `required` (declarative stage rules; extend ADR 0007)

#### Steps

- [x] Coverage taxonomy: each stage field is `clear | partial | missing`; code is authoritative for
      `missing`, the LLM proposes `partial` with a reason.
- [x] Declarative stage rules with rejections (condition + message), e.g.:
  - [x] measurable objectives contain a metric or a target value;
  - [x] at least 3 risks across at least 2 categories, no generic mitigation (`TBD`, empty);
  - [x] MVP scope items exist in the capability list;
  - [x] every backlog item links to an existing goal, risk or hypothesis id;
  - [x] stage 3 "not relevant" requires a justification (migrate the existing rule).
- [x] Readiness checklist per stage, rendered in the stage document (`passed/total`).
- [x] Question budget: at most 3 questions per turn, prioritized (scope > security/compliance > UX >
      technical), each with `why_it_matters`, optional answer options and a recommended option.
- [x] Default assumptions for non-critical gaps (D5), flagged and listed for confirmation.
- [x] Timestamped `Clarifications` log (question -> answer) in each stage document.
- [x] Cross-stage consistency checks (impact-map actors vs stage 1 actors, backlog vs MVP scope).
- [x] Stage 6 backlog items carry objective, definition of done, link, and optional EARS acceptance
      criteria ("WHEN ... THE SYSTEM SHALL ...").
- [x] Deterministic unit tests for every rule and for the transition decision table.

### Lot 3: Evaluation harness

- Objective: measure whether the agent blocks and advances correctly, per model, before UI work
  depends on it.
- ADR impact: `none`

#### Steps

- [x] Golden scenarios in YAML: persona, hidden project facts, scripted or simulated answers, and
      expectations (must block at stage X, must flag contradiction Y, must reach the last stage).
- [x] Simulated user driven by an LLM playing the persona with only its hidden facts.
- [x] Rubric-based LLM judge for document quality (specificity, traceability, no invented facts).
- [x] `brainstorm-agent eval` CLI with a report per model (D6): transition precision/recall, turns
      per stage, schema failures, latency, token cost.
- [x] Default runs on `glm-5.3-flash`; `claude-opus-5-5` for the strong reference and the judge.
- [x] CI runs the recorded-fixture subset only; full evaluation runs on demand.

### Lot 4: Stage 7, Delivery slicing

- Objective: the final deliverable splits the product into vertical slices that can be developed in
  parallel and tested in integration.
- ADR impact: `required` (`docs/adr/0008-delivery-slicing-stage.md`; canonical workflow change)

#### Steps

- [x] Add `stage_7_delivery_slicing` to the `Stage` enum and ordering (stages are stored as strings:
      no schema migration).
- [x] Update the canonical workflow in `AGENTS.md`, `README.md`, `skills/brainstorm-workflow` and the
      ADR index.
- [x] Typed stage model:
  - [x] slice 0 "walking skeleton": cross-cutting foundation and shared contracts (API schemas,
        events, shared data model);
  - [x] per slice: goal, backlog item ids, owned domain (from stage 3 aggregates/sub-systems, or
        from stage 2 capabilities when stage 3 was declared not relevant),
        provided and consumed contracts, dependencies, integration scenarios (Given/When/Then or
        EARS), stubs needed to work without the other slices;
  - [x] delivery waves derived from the dependency graph.
- [x] Stage prompt (`v2/stages/stage-7-delivery-slicing.md`) built from the story map backbone
      (stage 2), event storming (stage 3) and impact map (stage 4).
- [x] Deterministic rules:
  - [x] every MVP backlog item belongs to exactly one slice;
  - [x] the dependency graph is acyclic;
  - [x] every contract has exactly one owning slice and every consumed contract exists;
  - [x] every slice has at least one integration scenario;
  - [x] cross-cutting work is assigned to slice 0.
- [x] Rendering: slice table, waves, contract matrix, one spec section per slice.
- [x] Export: one Markdown spec per slice and a backlog JSON with dependencies and waves (usable as
      parallel work lots).
- [x] Evaluation scenarios extended to stage 7 (golden evaluation corpus delivered in lot 3).

### Lot 5: Users, authentication and ownership

- Objective: multi-user backend with login/password and optional OIDC (D1).
- ADR impact: `required` (`docs/adr/0009-user-authentication.md`)

#### Steps

- [x] `users` table (email, display name, Argon2id password hash, OIDC issuer + subject, active
      flag, timestamps) with an Alembic migration.
- [x] `owner_id` on sessions with a migration assigning existing sessions to a bootstrap user.
- [x] Authorization enforced in the shared session service (owner only), so every route and the
      OpenAI-compatible facade are covered.
- [x] Existing API-key auth kept for service clients, with each key mapped to an owning user
      (facade sessions are owned by that user).
- [x] Recommended flow (accepted in ADR 0009): Auth.js in Next.js with a Credentials provider
      (verified against the backend) and an OIDC provider enabled only when configured; the Next.js
      server calls the backend with a short-lived signed JWT (`sub` = user id) using the existing JWT
      mode; OIDC users are linked or provisioned by issuer + subject.
- [x] Login throttling with the existing rate limiter.
- [x] CLI: `user create`, `user set-password`, `user disable`.
- [x] Tests: password hashing, login success/failure, OIDC linking, ownership isolation between two
      users.

### Lot 6: Application API and event stream

- Objective: a stable, typed contract for the Next.js frontend.
- ADR impact: `required` (`docs/adr/0010-application-api-and-event-stream.md`)

Implementation decisions (validated lot 6 scope): preserve legacy endpoints; add typed application
endpoints backed by the existing owner-only session service. Persist metadata, comments and stale
markers additively in session JSON. Generate the versioned OpenAPI snapshot and frontend types.
Reuse lot 2 validators and elicitation metadata; exports delegate to lot 4 delivery functions.

#### Steps

- [x] Typed SSE event stream per turn: `turn.started`, `analysis.status`, `message.delta`,
      `document.updated`, `coverage.updated`, `stage.changed`, `review.required`, `turn.completed`,
      `error`; documented in OpenAPI.
- [x] `GET /sessions` (paginated, owner-scoped), `PATCH /sessions/{id}` (title, archive), soft
      delete.
- [x] Reopen an earlier stage with `stale` propagation to downstream stages (D4).
- [x] Direct edits: `PATCH` stage field values or items from the UI, then re-validate; comments on a
      document section feed the next turn.
- [x] Review endpoint: approve, reject, request changes with a note.
- [x] Document version diff endpoint.
- [x] Final consolidated framing document export, slice specs and backlog JSON export.
- [x] CORS settings; OpenAPI-to-TypeScript generation script for the frontend.
- [x] Integration tests for reopen/stale, edits, event order; end-to-end SSE test.

### Lot 7: Next.js frontend

- Objective: a workspace where the user converses with the agent and sees the framing document,
  stage progress, open questions and delivery slices evolve live.
- ADR impact: ADR 0011 (frontend architecture), on top of ADR 0009 and ADR 0010

#### Steps

- [x] Scaffold `frontend/`: Next.js App Router, TypeScript strict, Tailwind, shadcn/ui, pnpm,
      ESLint, Prettier; every backend shape comes from the generated OpenAPI types.
- [x] Auth.js: login/password page through the backend login bridge, "Sign in with SSO" shown only
      when OIDC is configured (verified e-mail required), sign-out, protected routes; the backend
      login limit is shown as "too many attempts".
- [x] Server-side proxy (route handlers) to the backend: credentials stay server-side, one short
      signed JWT per call, same-origin JSON mutations only, SSE relayed unchanged; CSP headers.
- [x] Sessions page: list, create, rename, archive.
- [x] Session workspace on the lot 6 application API:
  - [x] chat panel with token streaming and status events;
  - [x] document panel: rendered Markdown per stage, version history, diff view;
  - [x] stage stepper (8 stages) with readiness checklist, coverage per field and `stale` markers;
  - [x] open questions panel: answer options as buttons, recommended option highlighted;
  - [x] review bar: approve, reject, request changes, reopen stage;
  - [x] inline field edit and section comments;
  - [x] delivery slicing view: slice cards, dependency graph, waves, contract matrix;
  - [x] export menu (Markdown, JSON, slice specs, backlog JSON).
- [x] Loading, empty and error states (LLM error, 401/403, 409 pending review, 429 rate limit).
- [x] Tests: Vitest + Testing Library for components; Playwright end-to-end against the real backend
      in `fake` LLM mode on SQLite (login, session, streamed turn, document, review, approval).
- [x] 7b: wire the real API (generated OpenAPI types, endpoints and SSE contract from lot 6); the
      in-memory mock backend is removed.
- [x] Frontend lint, type check, tests, build and end-to-end tests in CI and pre-commit; GitHub
      actions pinned by commit SHA.

### Lot 8: Packaging and deployment

- ADR impact: `none` (extends ADR 0005, amendment recorded there)

#### Steps

- [x] Frontend Dockerfile (Next.js standalone output), built and healthy as uid 1000; backend image
      rebuilt multi-stage as uid 10001 with a `/readyz` healthcheck.
- [x] Dev compose: backend, frontend, Postgres, Redis, LiteLLM (Docker work runs on `codex-dev`).
- [x] Prod compose and Caddy: `/api/v1` and `/v1` to the backend, everything else (including
      Auth.js `/api/auth/*` and Next.js route handlers) to the frontend; SSE flushed immediately.
- [x] docker-box Dockhand stack `deploy/docker-box/compose.yaml` (single port 47280, external
      LiteLLM, secrets as stack variables, one-shot migrations and idempotent admin bootstrap).
- [x] Root `README.md`, backend and frontend `.env.template`, validation commands updated;
      `deploy/smoke.sh` end-to-end check and a CI job building the images.
  The frontend login and pages use the real backend since lot 7b.

### Lot 9: Finishing touches

- ADR impact: `none` for the wording and configuration; ADR 0010 and 0011 updated for the
  turn stream keepalive

#### Steps

- [x] Gate questions phrased per field and rule in the session language (French or English),
      with 2 to 4 options, a recommended option and a readable reason; `gate:` ids kept within 36
      characters; no gate question on a field the model already asks about. The fake model uses
      the same wording.
- [x] Assistant messages rendered as Markdown in the chat (raw HTML never interpreted); user
      messages stay plain text.
- [x] `LLM_MAX_TOKENS` defaults to 32768.
- [x] docker-box defaults to `claude-opus-5-5` (later `GLM-5.3-Flash`) with a 300-second LLM
      timeout and a 1800-second session lock.
- [x] Turn streams send a `: keepalive` SSE comment every 15 seconds while the turn is silent;
      the frontend proxy relays it and ends a stream only after 60 silent seconds, so slow
      provider calls and their retries are no longer cut by the proxies.

### Delivered integrations

- [x] Local MCP session tools for listing, starting, answering, reading, reviewing and exporting.
- [x] Structured backlog and slice export for GitHub Issues and Linear through the client's own tools.

### Later (not scheduled)

- [ ] OpenWebUI Pipe Function / agent mode, with facade session continuity fixed.
- [ ] Groups / teams and shared sessions.
- [ ] Project-type templates (stage depth presets).

### Validation (every lot)

- [ ] Backend (from `backend/` after lot 0): `uv run ruff format .`, `uv run ruff check .`,
      `uv run ty check src tests`, `uv run pytest -m unit`, `uv run pytest -m integration`,
      `uv run pytest -m end2end`
- [ ] Frontend (lot 7+): `pnpm lint`, `pnpm typecheck`, `pnpm test`, `pnpm build`, `pnpm e2e`
- [ ] `pre-commit run --all-files`
- [ ] Dead-code pass, docs and `.env.template` in sync, ADR written when required

### Lot 10: Similar products research

Validated scope: optional owner-triggered benchmark from stage 1, unchanged gates and stage order.
Snippet-only search through a configurable provider port; bounded typed query generation and synthesis;
strict evidence allowlist; versioned persistence and explicit feature selection; stage 2 context,
Markdown/JSON exports, French workspace panel and internal SearXNG deployment.

- [x] Implement and test all provider adapters and startup configuration validation.
- [x] Persist benchmark versions, owner-scoped streaming API and explicit selection.
- [x] Render Benchmark, export it, and supply selected candidates to stage 2.
- [x] Deliver frontend panel and fake end-to-end coverage.
- [x] Configure pinned internal SearXNG, document settings and run Docker smoke.
- [x] Complete checks, review loop, rebase and ready PR (no merge).

### Lot 11: Faster turns and queued answers

Validated scope: shorten the wait between two inputs and let the user answer meanwhile. Same model,
same gates, same three-question budget.
ADR impact: ADR 0007 and ADR 0011 updated.

- [x] Accept JSON wrapped in a Markdown fence: every Opus analysis was rejected and generated twice.
- [x] Stop asking the provider for fields the server overwrites; log rejected outputs.
- [x] Queue messages and answers written while a turn runs and send them as one turn.

### Lot 12: Bounded model context

Validated scope: never send the conversation since the pitch; older messages are replaced by the
structured state of the stage document. The chat keeps every message.
ADR impact: ADR 0007 updated.

- [x] Send the last two exchanges instead of four; keep the stored window for language detection.
- [x] Leave raw clarifications, rendered text and gate verdicts out of the provider context.

### Lot 13: Stage openings and markers

Validated scope: the assistant starts each new stage by itself from the earlier stages, without
weakening the gates; the conversation shows where the stage changed. Questions keep the language of
the session (delivered separately).
ADR impact: ADR 0007, ADR 0010 and ADR 0011 updated.

- [x] Stream a turn without user message; keep its output to proposals the user must confirm.
- [x] Open the new stage after an automatic transition or an approval, with a manual fallback.
- [x] Mark stage changes in the conversation.

### Lot 14: Documents archive

Validated scope: one download with every document of a session.
ADR impact: ADR 0010 updated.

- [x] Serve a ZIP with the consolidated document, one file per stage and the exportable delivery plan.
- [x] Offer it first in the Export menu.

### Lot 15: Theme, languages and visual refresh

Validated scope: dark mode that follows the system, French and English interface, sober look close
to the owner's other tools, less text on screen. No change to the backend, gates or exports.
ADR impact: ADR 0011 updated.

- [x] Light, dark and system themes from shared color tokens.
- [x] French and English dictionaries, language switch that keeps the running work.
- [x] Restyled sign-in, sessions and workspace, usable on phones.

### Production cross-path acceptance fixes

Validated scope: reproduce the deployed expense-sharing journey; correct the Questions panel's
English chrome and exposed internal priority codes without changing question content or gates.
Add a failing regression test first, verify the frontend, run the requested review loop, and open
an unmerged ready PR. Report ambiguous model behavior separately; do not change production.

### Lot 16: UX review follow-up

Validated scope: the three most profitable changes of the UX and generic-look review. No change to
gates, stages or the API contract; the reply no longer lists answer options.
ADR impact: ADR 0011 updated.

- [x] Human labels for every field, document values written as text, plainer English copy, a
      "Try again" button on errors.
- [x] Answer options as buttons under the assistant reply instead of a Questions tab; the document
      stays shown while a newer version loads.
- [x] One panel at a time on phones with the composer in view, flush panes on desktop, brand mark
      and tagline on sign-in and on the empty sessions list.

### Lot 17: Lighter questions, safer reviews

Validated scope: steps 1 to 3 of the project-state review. Answer options and documents read
lighter, a review decision and the delivery exports can only use what was validated, and a new
session speaks the interface language.
ADR impact: ADR 0011 updated.

- [x] Questions with the same options share one row of buttons; facts are not repeated; clarified
      answers keep only the answer, with a readable date; question lines drop the generic reason and
      Python lists; the document panel names its stage.
- [x] A review decision is bound to the review shown (`requested_at`); delivery exports require a
      passing stage gate; mutations must prove they are same-origin; a phone review leads to the
      document.
- [x] Session creation takes the interface language for its welcome message; the research error
      is English like the rest of the API.

### Lot 18: Structured answers, localized server text, smaller session service

Validated scope: steps 1 to 3 of the third project-state review.
ADR impact: ADR 0013 added (structured answers and question help); ADR 0011 and ADR 0012 updated.

- [x] A clicked option travels as a structured answer (`answers: [{question_id, question, option}]`),
      not as text the server cuts up again: a business option is recorded as the clarification as
      is; "Suggest a few answers" asks a bounded model task for 2 to 4 candidate answers that become
      the question's options; "Ask me a simpler question" rewrites the question. Neither help request
      resolves the question nor is recorded as an answer. The "Not decided yet" option is dropped: a
      default never satisfies a gate (D5), so it never moved a stage forward. The chat shows one
      line per chosen option, and the questions panel no longer repeats the questions the reply lists.
- [x] Server sentences shown to the user follow the session language: the human validation notice
      and the rationale of decisions kept from the benchmark, now marked by their id instead of an
      English sentence. The phone "Read the document" button hides once the document is shown, and
      the research panel uses English punctuation in English.
- [x] `SessionService` hands research and exports to their own services; the sessions list reads
      its rows without one query per session; the research API is typed end to end (history
      response, SSE events in OpenAPI, the research panel on the typed client and SSE parser).

### Lot 19: Quieter help, lighter document, roomier workspace

Validated scope: steps 1 to 3 of the fourth project-state review. Help on questions is offered
per question and has no side effect, the stage document says each gap once, and the workspace
keeps the conversation at full height.
ADR impact: ADR 0013 and ADR 0011 updated.

- [x] Help options are typed (`help_options`) and never recommended; the interface offers them per
      question under short labels, apart from the answers; help given to several questions keeps
      their order; a turn that only asks for help writes no document version nor transition
      record, and its reply is composed by the server without a model call.
- [x] The stage document lists uncertainties and open questions in one section, without help
      options, and leaves out the parts that have nothing to say.
- [x] The benchmark moves to a tab of the document column; a turn's document is shown from its
      `document.updated` event without a second fetch; the analysis only reads earlier stages that
      are not stale.

### Lot 20: Server invariants, readable history, current facts

Validated scope: steps 1 to 3 of the fifth project-state review. The server holds the invariants
the interface assumed, the conversation and the document read without noise, and a fact shows the
current value of its field.
ADR impact: ADR 0010 and ADR 0013 updated.

- [x] An unchanged benchmark selection writes nothing; whatever makes a stage stale drops its
      pending review, and a review of a stale stage cannot advance; an archived session is
      read-only on the server; the stage rules read only earlier stages that are not stale; the
      turn stream reports the stage it processed.
- [x] A help request in the conversation names its question by its field label; the questions
      panel always uses the short field label; clarifications read `Q: … / A: …` once each,
      without a date; the "Analysis running" notice ends with the turn, not with the reload after it.
- [x] A fact names the field it states (`FactItem.field`); a turn or an edit that changes the field
      replaces the fact, earlier document versions keep the older one.

### Lot 21: Typed conflicts, cross-tab safety, answers that fill their field, smaller modules

Validated scope: steps 1 to 4 of the sixth project-state review. A refusal says what changed in a
machine-readable way, a stale tab cannot act on a stage it no longer shows, a chosen answer
counts for its field and is recorded once, and the fact and edit logic leave the graph nodes and
the session service.
ADR impact: ADR 0014 added; ADR 0002 and ADR 0013 updated.

- [x] Every 409 carries a typed `reason` (`session_archived`, `review_pending`, `stage_changed`,
      `questions_closed`, `conflict`); the proxy and the interface switch on it, never on the
      message text, and show a translated title for each.
- [x] A typed turn names the stage it was written for; the server refuses it under the lock when
      that stage is no longer current (`stage_changed`), the interface reloads the session and
      keeps the draft. The benchmark tab shows the refusal it gets (HTTP or stream) and reloads
      the session on a conflict; "Keep selected features" stays disabled until the selection
      changes.
- [x] A candidate answer the user picks fills the field of its question when the turn left that
      field empty; a typed message that answers several questions records, for each, the value
      of its field, and the document lists one clarification per distinct answer.
- [x] Fact reconciliation moves from `graph/nodes.py` to `core/facts.py`; direct stage edits move
      from `SessionService` to their own service.

### Lot 22: Answered fields close their questions, guarded benchmark selection

Validated scope: steps 1 and 2 of the seventh project-state review. A field a chosen suggestion
filled counts as answered everywhere, and two tabs cannot silently overwrite each other's
benchmark selection.
ADR impact: ADR 0014 updated.

- [x] A field filled by a chosen suggested answer is answered: the analysis' questions and
      missing-field note on it go, the stored questions on it are resolved, a fact states the new
      value, and the clarification is recorded under the question as first asked.
- [x] A benchmark selection sends the selection the tab read (`read_ids`); a different stored one
      is refused under the lock with 409 `selection_changed`, the tab marks the saved features
      ("kept") and keeps the user's picks. The tab says "Saving…" for a save, "Searching…" only for a search.

### Lot 23: Precise question closure, edits answer fields, lean clarifications

Validated scope: steps 1, 2, 3 and 5 of the eighth project-state review. Answering one question
closes that question only, a field written by hand is answered as a turn would answer it, the
benchmark never refuses a selection both tabs agree on, and the document no longer repeats an
answer a fact states.
ADR impact: ADR 0014 updated.

- [x] Saving the benchmark selection already stored is a no-op checked before `read_ids`: no 409
      `selection_changed` when another tab saved the same set.
- [x] A chosen suggested answer resolves its own question only: another stored question on the
      same field stays open (on a click alone the analysis can neither resolve nor restate it);
      the analysis' questions on the field it saw empty still go.
- [x] An edit that fills an empty or placeholder field with a usable value drops the open questions
      and missing-field note on it; a changed field loses its partial reason and gets a fact
      stating its new value, replacing a sent `<field>: <value>` fact with another value.
- [x] Clarifications name their question's field; the `Clarifications` part leaves out an answer
      that is the value (or one list item) of a field a current fact states.

### Lot 24: Server-applied clicks, workspace error states, polish

Validated scope: steps 1, 2 and 3 of the ninth project-state review. Clicks the server can apply
alone no longer go through the model, the workspace shows the errors it used to swallow, and a few
labels read better.
ADR impact: ADR 0015 added.

- [x] A turn of clicks alone made of the proposal confirmation (either option), the conflict
      "I will explain", suggested answers on text or text-list fields, or options offered on
      text-list questions the analysis marked `options_are_items` is applied by the server: no
      `analyze`, no `challenge`, questions closed by id. Every other click is read by the analysis
      like typed text; the click-only heuristics are removed. Two different values for one text
      field are read by the analysis.
- [x] A turn that says nothing on an analysed stage writes no document version and no transition,
      keeps the stored checks and their questions, and gets a fixed reply.
- [x] The benchmark shows a failed reload after a conflict, with a Reload action; picks are kept
      and saving stays locked until the benchmark and the session are both read again.
- [x] No "Updating the document…" after a model error on an empty stage.
- [x] Queued help requests show their short localized label.
- [x] The stepper says "N/M checks"; phones get one Help button per question opening both help
      actions; French field labels get a non-breaking space before ":".

### Lot 25: Model-free clicks, session-language deliverable, benchmark reloads

Validated scope: steps 1 to 5 proposed after the tenth project-state review. Clicks the server
applies call no model, the deliverable and the exports follow the session language, and the
benchmark tells a failed save from a failed reload.
ADR impact: ADR 0015 corrected, ADR 0016 added.

- [x] A conflict deferred with "I will explain" stays, also on a turn the analysis reads and
      beside typed text.
- [x] Server-applied clicks get a server-written reply: no model call, and the click survives a
      model failure, also when help asked beside it fails. A click that adds an item on a list
      field's gap question closes that gap.
- [x] Markdown export and archive in the session language, with labels for people; the workspace
      shows the document in the session language; one backend vocabulary generated for the
      frontend; `SessionOverview.language`.
- [x] Benchmark: a failed read after a successful save no longer says the save failed; a session
      that cannot be read after a search or a save locks the panel as stale; an SSE conflict stops
      the search spinner; a session read started meanwhile decides the unlock. The phone Help
      button looks pressed while open.
- [x] `read_turn` computes once whether a turn says nothing and whether the server applies it; the
      extract node and the node tests are split.

### Lot 26: Server summary after clicks, kept deferred conflicts, honest exports

Validated scope: steps 1 to 5 proposed after the eleventh project-state review. The summary
follows what a click changed, a deferred conflict waits for its answer, exports flag stale stages,
the benchmark waits for a running turn, and screen and exports read a document the same way.
ADR impact: ADR 0015 and ADR 0016 updated.

- [x] A server-applied turn rewrites the summary from the checks it ran (clear fields, those still
      to clarify, other failing checks), in the session language.
- [x] A conflict deferred with "I will explain" stays on later turns, clicked or typed, until the
      analysis of a turn that may explain them (not clicks alone, nor help) resolves its question;
      only the statements put off are kept, and a stage stored
      before they were kept reads them from its last conflict answer.
- [x] The Markdown export and the archive (one reading of the session) mark a stale stage; a passed
      check, business rules included, says what holds or why it did not apply; the Readiness part
      repeats no field coverage a check states; the stage panel no longer claims a reopening.
- [x] The benchmark reads the session only after a turn already running ended, whichever started
      first, and reads it again when that turn could not; it gives up after three minutes and offers
      to read again, and a read that succeeds clears the error of the failed one. A hanging turn
      can be stopped from the composer; a replaced read that fails shows no error; a text given back
      after a stopped read leaves the composer once a read shows it stored.
- [x] Shared stored-document examples checked by the Python and the TypeScript tests; only the part
      names a field's items may have are translated, and the renderer escapes one written inside an
      item's prose (never in its code; diffs compare the stored Markdown); stage headings and the checks total read the same on screen; the frontend CI job
      fails on a stale generated copy.

### Lot 27: Project health review follow-up

Validated scope: recommendations 2 to 5 of the 2026-12-14 project health review (three reviewers:
UX, machine-written slop, product, code), plus its points on the Markdown parsed twice, the
complexity hotspots, and the prompts and docs. One PR per part, in order: A and B in parallel, then
C, then D, then E.

- [x] A. Fail closed and prune: `REDIS_REQUIRED` (production stacks) refuses to start without
      Redis and fails `/readyz` when it stops answering; the legacy `POST /reviews` route is
      removed and a review decision must name the review it read (`requested_at`); the unused
      `v1` prompts are removed, `completeness.md` no longer asks for what the server decides, and
      question help no longer falls back to answers that fit any project.
- [x] B. Typed state and smaller modules: proposals and confirmations are typed values, not
      localized strings read back; typed text becomes a structured answer at the transport
      boundary; `graph/nodes.py`, `session_service.py`, the fake model and `workspace.tsx`
      request sequencing are split; a file-size guard runs in CI.
- [x] C. One structured document: the backend renders each stage document from its structured
      state in the language asked for, the screen reads typed sections instead of parsing
      Markdown, and the Python and TypeScript Markdown readers and translators are removed
      (older versions stay readable). The typed snapshot is stored in the document's existing
      JSON payload. See [ADR 0018](../docs/adr/0018-structured-stage-documents.md).
- [x] D. UX: open questions shown in one place, help in the session language, the language known
      at the end of a turn, a bounded composer on phones, filled fields visible during a review,
      and stage 0 deduces what is clear, unclear and missing instead of asking the user.
- [x] E. Docs: [reference](../docs/reference.md) trimmed to the current behaviour, recent ADRs
      rewritten in plain sentences.

### Lot 28: Second project health review follow-up

Validated scope: recommendations 1 to 5 of the second 2026-12-14 project health review (main
`24e6d38`). One PR per part: A, B, C and D in parallel, then E, then F.

- [x] A. Gates that refuse vague or broken work: backlog item ids are unique across the stage 6
      lists, relevant event storming requires aggregates (stage 7 slices must own them), an empty
      objective list fails instead of passing, the pitch and objective rules reject realistic vague
      answers (a year is not a target), and a field's mark agrees with the checks on that field.
- [x] B. Small fixes and docs: the phone layout can switch between the document and the other
      tabs, a Redis error while releasing a session lock no longer fails a committed turn, and
      ADR 0011, ADR 0016 and this plan's status describe today's behaviour.
- [x] C. Typed conflicts end to end: a conflict question carries its statements as data; older
      questions are upgraded once when read, so nothing else parses the question text.
- [x] D. MCP server: an agent can start a session, answer, read the document, approve a stage and
      export the backlog and slices, so the deliverable reaches an issue tracker through the
      agent's own tools.
- [x] E. Smaller modules: the file-size guard drops to 600 lines and the files above it are split
      by responsibility, without behaviour change.
- [x] F. Live baseline: the four packaged scenarios run against `GLM-5.3-Flash` and
      `claude-opus-5-5`, and the report (turns per stage, gates passed or blocked wrongly,
      completion, judge scores) is kept in `docs/evaluation/`.

## Lot 29 — Reliable framing from pitch through delivery (approved)

- Fix the roadmap status, answer attribution, judge parsing and validation of quantified
  objectives, rated risks and actionable backlog entries. Start with regression tests.
- Keep the pitch focused on framing. Exercise realistic facts through stage 7 on both live
  targets each lot, reporting failures and costs without relaxing gates or leaking the oracle.
- Preserve explicit user answers, ratings and mitigations. Persist typed unknown answers
  separately from facts, with required gaps still visible and blocking.
- Use one UI language per workspace, one question surface and unambiguous status and mobile tabs.
- Reduce turn cost and use stable validation codes with localized presentation. Keep legacy
  documents readable. Verify contracts, journey, performance and screenshots before review.

### Lot 29 follow-up — user-approved risk correction redesign

1. Extract changes to existing risks as typed proposals keyed by ID and attribute.
2. Validate deterministically, retain committed values and block on ambiguous edits until
   the user explicitly chooses. Bind choices to this session, stage and stored value.
3. Remove free-form risk parsing. Keep the two risk representations consistent.
4. Repeat both live evaluations, publish all outcomes and request an independent council
   on the redesign with each score strictly above 9.5.
5. After approval, open the PR, verify checks, squash merge and recheck the journey.

### Lot 29 follow-up — explicit choices only (approved)

- Keep existing data structures. Any conversational change to a recorded risk attribute,
  including a blank, requires the exact stored choice. Block ambiguous targets.
- Leave unrelated unknowns and established facts intact on proposals and refusals.
  Keep older options usable without broad matching. Verify all round 6 reproductions.
- Repeat checks and the independent review before shipment under the existing threshold.

### Lot 29 follow-up — attribute-level provenance (approved)

- Give newly extracted risk facts and coverage gaps a typed risk ID and attribute.
  Keep separate gaps even when the wording matches, including R1 and R10.
- Resolve only the affected scope on explicit edits, confirmation or withdrawal.
  Keep unassigned gaps until explicit confirmation. Never infer identity from prose.
- Cover R9 reproductions, duplicate IDs, stored sessions, manual edits and provider
  contracts. Regenerate clients, update the ADR and repeat checks and council.
