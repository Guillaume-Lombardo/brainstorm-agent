# 0021. Confirm changes to recorded risk attributes

Accepted for lot 29. Supersedes the risk parser in [0020](0020-answer-provenance-and-checks.md).

## Context

A sentence can name several risks, quote another risk's mitigation or negate a change.
Splitting prose into clauses could change the wrong risk even when extraction was correct.
A provider can also misinterpret a sentence or repeat an old value.

## Decision

When the current stage contains risks, extraction can return `risk_edits`. Each edit
names one risk ID, one of impact, probability, mitigation and action, and a proposed
value. The provider cannot supply the server's choice metadata. Edits are transient.
A full record with a changed value copied from the user's text can also propose that
value. Neither path authorizes a change to an already recorded concrete attribute.

The server groups candidates by ID and attribute. A single value for a missing
attribute or an opening suggestion supplies an initial answer. Competing values
require confirmation even when the previous attribute was empty. For a revision
to a concrete commitment, the server always asks the user. It stores a blocking question with
the old value and the alternatives. The user can keep the old value, accept one option
or leave the decision open. Replacing the alternatives creates a new question ID.
A click must match an open question on this stage and its stored options. The server
rechecks the original value and applies the selected value to both representations
by ID. Unrecognized targets and duplicate revisions require clarification. A direct
stage edit remains an explicit write and invalidates superseded choices, including
when the user clears a value. An additional change written alongside a click is
offered against the newly selected value. Superseded facts bound to a changed
register are replaced by its current representation.

## Consequences

The normal answer endpoint and the existing option buttons suffice. Old snapshots
default to no choice metadata. No database migration or provider-specific API is needed.
Clients that only send prose must use the workspace or answer endpoint to confirm edits.
Each independent change requires a decision. A missed extraction can still omit a
proposal. Users should inspect the complete wording, especially multi-sentence measures.

The first extraction, unconfirmed suggestions, risk descriptions, categories and
retractions are outside this per-attribute confirmation protocol. The typed stage
register takes precedence when a summary disagrees. A new risk still needs review
before its initial values can be trusted.
