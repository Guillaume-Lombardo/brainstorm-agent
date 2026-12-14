# 0017 - Typed coverage and turn boundaries

## Context

A localized reason doubled as the state of a proposal. The turn graph also read displayed
confirmation labels from the user's text. A change to the wording could change the decision.

## Decision

Store partial coverage as a status and an optional remaining gap. Keep the proposal language for
display. Decode old English and French reasons when loading stage state. Document versions keep
their stored Markdown. The extraction prompt still receives and returns a textual gap contract.

`partial_fields` in session responses and within the JSON export's `payload.session` uses
`{status, detail, language}` objects in place of strings. Stored legacy strings convert on read.
This narrows the export compatibility guarantee in [ADR 0010](0010-application-api-and-event-stream.md)
to routes and envelopes.

The turn API and the OpenAI-compatible facade share an input adapter. It resolves proposal
confirmations against the current stage under the session lock, then sends structured choices to
the graph. The original text stays available for conversation history and provider context.

The gate stores the full statements and the option that defers a conflict on the question.
Matching a click tells the graph whether the user deferred the choice, picked a statement or
asked for help. Rewording or shortening the question leaves those decisions intact.

When a stage is loaded, `upgrade_conflicts` reads older English and French questions once.
It restores the statements from the stage and recovers missing deferrals as described in
[ADR 0015](0015-server-applied-clicks.md). The next save keeps the typed data.
This change is forward-only because older versions of `OpenQuestionItem` reject the extra
`conflict` key, so a rollback requires restoring data from before the upgrade.

The stage 0 JSON snapshot keeps the user's pitch in `user_pitch`. The graph updates it from typed
text, comments and selected pitch answers. A direct pitch edit replaces it. This keeps validation independent
of both the generated summary and the limited conversation history, even after reopening a stage.
A missing or null value uses the stored pitch summary for older sessions. An empty string records
that no pitch wording has been supplied. No database migration is needed.

The graph package separates turn input, extraction, merging, conflicts, question help, rendering
and transitions. The session service delegates turn processing and reviews and shares an
owner-scoped store for session snapshots and documents. The deterministic provider has its own
module and still supports fake-mode runs and evaluation.

The workspace coordinates reads and writes with a request sequencer. Only the latest read can
update the workspace, and a benchmark refresh waits for writes and their final reads. A shared
pre-commit and CI check limits handwritten source files to 600 lines in both the backend and frontend.

Lot 28 lowered that limit from 900 backend and 800 frontend lines and split the files above it
by responsibility, without behaviour change: gate wording (`gate_wording`) from gate question
building (`gate_questions`); question contracts (`questions`), help attachment
(`question_help`) and answer rendering (`answer_text`) from answer handling; provider schemas
and prompt context (`llm_contracts`) from the LLM client; the internal turn pipeline
(`turn_processor`) from the session turn entry points; document versions
(`document_repository`) from the session repositories; and the workspace turn runner
(`turn-runner.ts`) from the workspace component.
