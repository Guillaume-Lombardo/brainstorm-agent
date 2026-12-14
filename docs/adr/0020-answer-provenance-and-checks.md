# 0020. Answer provenance and localized stage checks

Accepted for lot 29.

## Context

A proposed clarification could replace the user's answer to the same question. Users also had
to type uncertainty as prose, leaving the extractor to decide whether it was a business answer.
Translating the English explanation of a failed check made wording changes affect the interface.

## Decision

Represent an explicit unknown on the open question. The question stays available for a later
answer. A required gap still blocks advancement. Never store the button label as a field value.
Existing clients can continue sending an option and older snapshots default to an unmarked
question. Keep user clarifications ahead of generated interpretations and check explicit risk
commitments against the resulting register in the evaluation.

Identify checks by stable outcomes and translate them with the shared vocabulary. Keep details
such as item IDs separate from the translated label. The active workspace follows the session
language. User text and historical documents retain their original wording.

Send the extraction schema once, through the selected structured output mechanism or in the
system message for plain JSON mode. The reply needs the summary, uncertainties, contradictions
and selected questions. Only extraction and validation need the complete structured fields.

## Consequences

The wire changes are additive. No new database table or service is required. An explicit unknown
cannot silently count as approval. A free-text description can still be ambiguous, so live
evaluation checks the persisted values independently of the judge's narrative score.

For a clear stage, the extraction summary doubles as the user-facing reply. The workspace
presents the separate review action. This saves one generation without implying approval.
Old snapshots without check codes use the current wording for recognized checks, including
the stricter risk and backlog descriptions. Their stored outcomes are never recomputed.

Risk preservation relies on distinct identifiers and explicit English or French labels.
It handles common prose edits when the extracted replacement occurs in the relevant passage.
It cannot disambiguate arbitrary paraphrases or match a renamed risk reliably.
