# 0022. Track evidence and coverage by risk attribute

Accepted for lot 29. Extends [0021](0021-risk-revisions.md) and supersedes its
field-wide reconciliation for facts and gaps carrying an explicit reference.

## Context

A single coverage reason for the entire register cannot distinguish a missing
owner for R1 from an unrelated withdrawal of R4. Statement deduplication can
also collapse identical explanations of different risks. Existing documents
contain no reliable attribute identity for these statements.

## Decision

An extracted risk fact may carry `risk_ref` with the exact `risk_id`, `attribute`
and `value` it explains. The server checks the value against the unique final
attribute after resolving any choices. A pending candidate provides no evidence.
The reference and statement together identify a repeated claim. The first
stored ID wins. Changing an attribute invalidates evidence for its old value.
Manual edits use the same value comparison.

An extraction can send separate partial reasons with a `risk_ref` naming a risk
and attribute. The server stores them in `risk_gaps` on the register coverage
entry, alongside any unassigned `detail`. It captures these entries before the
generic merge reduces coverage to one record per field. Exact duplicate gaps
coalesce. Equal prose on different attributes remains independent. The gate
stays partial while a reason remains. An explicit choice or manual edit that
changes the relevant attribute to a concrete value settles its previous gap.
Withdrawing a risk retires its gaps. Repeating an old gap in the same patch
does not undo a decision.

Each coverage option identifies one stored gap. Resolution requires an exact
question ID and displayed option. The user can also answer the field gate
directly. Choosing a value on a different question or simply typing a new risk
does not settle old unassigned coverage. Only the register coverage question
can confirm that detail. Ordinary checks for required values, valid identifiers
and complete risks remain independent.

## Compatibility and limits

Older sessions have no scoped entries. No SQL migration or inference from
identifiers in prose is needed. Earlier unscoped facts retain the conservative
replacement behavior of 0021 when the register changes. Their previous wording
remains in document history. New evidence cannot disambiguate a duplicated
register ID. The server verifies the reference and value, but cannot prove
that arbitrary prose accurately explains that value. Review the initial
extraction and resolve ambiguous targets before approval.

Stage openings carry proposals and outstanding gaps only. They cannot establish
evidence. References outside the risk register are ignored without discarding the
underlying statement. Closing a gap suppresses a repeat in that turn, not a new
report of the same problem in a later turn.

A register coverage question stays available alongside other questions on
individual risks. Confirming the opening proposal leaves unassigned detail
open. Withdrawing a register row retires its summary copy, evidence and gaps.
A summary-only risk remains until withdrawn from that view. New evidence may
reuse an invalidated ID only for the same risk and attribute.

Open gaps are questions, so a proposal can carry them while its evidence
remains unconfirmed. A direct edit replaces the proposal status with partial
coverage if questions remain. Clearing the register retires its rows but does
not confirm any unassigned detail. New gaps require an existing risk ID.

Manual edits settle ordinary questions only when their explicit `risk_ref`
points to the changed attribute or withdrawn risk. An older question without
a reference stays open for an explicit answer, even if its wording mentions
the edited attribute. An explicit unknown still requires acknowledgement.
A pending proposal does not store evidence for later promotion. Withdrawing
a summary-only row leaves confirmation of an unchanged proposal pending.

The original question ID fixes the risk reference, including its absence.
A subsequent extraction cannot reuse that ID to change the target. An answer
to an ordinary register question must match its exact ID even if only one
older question with identical wording remains. Automatic gate questions
retain their existing check-based renewal rules.

When a provider reuses an existing ID for a different risk target, the
stored question keeps its identity. A differently worded question with an
explicit, unambiguous active target can be kept separately under a new ID.
Repeating that collision does not create another copy. A changed reference
alone or an omitted reference cannot move the original question.

For a repeated targeted question under a fresh ID, the stored ID takes
priority. Copy detection ignores case and spacing within the same risk and
attribute. A different set of offered answers or a different blocking
requirement remains distinct so an optional question cannot hide a required one.
