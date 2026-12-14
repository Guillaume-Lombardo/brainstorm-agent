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
