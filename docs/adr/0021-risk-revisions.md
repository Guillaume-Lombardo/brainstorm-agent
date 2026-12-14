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

The server groups candidates by ID and attribute. A single explicit answer can
fill a missing attribute. An unquoted full-record echo cannot restore a cleared
value. Competing candidates require clarification. A later unambiguous answer
can fill the blank. Replacing an existing concrete value requires a choice even
when the register as a whole is still a suggestion. The server stores a blocking question with
the old value and the alternatives. The user can keep the old value, accept one option
or leave the decision open. Replacing the alternatives creates a new question ID.
A click must match an open question on this stage and its stored options. The server
rechecks the original value and applies the selected value to both representations
by ID. Unrecognized targets and duplicate revisions require clarification. A direct
stage edit remains an explicit write and invalidates superseded choices, including
when the user clears a value. An additional change written alongside a click is
offered against the newly selected value. Manual changes propagate only
the attributes actually edited. An untouched placeholder in one view cannot
erase an answer in the other. When a change is proposed or settled, keep bound
statements that the register still states verbatim. Replace other bound prose
with the authoritative register, unless the register itself is still proposed.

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
