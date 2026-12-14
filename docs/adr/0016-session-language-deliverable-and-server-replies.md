# 0016 - Session-language deliverable and server-written click replies

## Context

[ADR 0015](0015-server-applied-clicks.md) lets the server apply common clicks directly. Generating
the reply could still fail the turn and lose the click. A conflict deferred during a mixed turn
could be dropped in that turn, and adding an item through a list's gate question could leave the
same question open. Exports used English field keys while the workspace translated those documents
into the interface language with a separate vocabulary.

## Decision

### Click replies and conflicts

The server writes the reply for a server-applied turn in the session language. It lists each clicked
question with its answer. It follows with any help requested, the verdict if the stage is ready, or
the next open question. The reply and stage update can complete during a provider outage. If the
turn also requests help and it fails, save the clicks and report that help is unavailable.

The `read_turn` node decides whether the turn says nothing and whether the server can apply it.
Each later node uses those flags.

A conflict stays open when the user defers it or asks for help with it, even with typed text in
the same turn. Naming a statement settles the conflict. A later analyzed turn settles a deferred
conflict when it resolves the question and both analysis and challenge omit the conflict. Compare
statements with `statement_key`, which ignores case, spacing, and final punctuation. Clicks alone
and help on the conflict question preserve the deferred conflict.

### List questions

A click on a stage check's list question answers that gap if it adds a new item that the final list
contains. Repeating an item, clicking an option omitted from the final list, or answering a different
question on the same field keeps the gap open. A structured item can include the chosen text in a
nested part, such as an acceptance criterion, and still answer the gate question. If a stored
item already contains the chosen text, the click leaves the gap open even if analysis rewords the
item. When a click answers the gap, close it even if analysis repeats its previous reason.

In a mixed turn, typed text can address a list gap by adding a value beyond the stored items and
clicked values, removing a stored item, or confirming the list as it stands. A removal counts
only when the merged list retains neither the item's content nor its ID. A patch that only repeats
some items in a list merged by ID removes nothing. For an edit to an existing item's ID,
check the text it adds. Compare structured items by content, normalizing the case, spacing, and
punctuation of the text in each item. A repeated click cannot hide a separate change made by typing.

Apply the mixed-turn rule to every list. An unchanged list or an item drawn only from a click is
insufficient evidence that the typed text addressed a gap. A typed confirmation of all proposals
counts as a click for these checks.

### Document rendering

[ADR 0018](0018-structured-stage-documents.md) supersedes this section's decisions on parsing and localization.

Store stage versions as canonical English Markdown. The workspace parses the headings and displays
the document in `SessionOverview.language`. The server uses the same language for the facade,
Markdown export, archive stage files, and slice specifications. These use readable labels for stage
fields and structured item parts. Use `core/vocabulary.py` as the shared vocabulary and generate
`vocabulary.ts` with `pnpm generate:api`. CI checks the generated copy.

Translate template labels, yes/no values for boolean fields, and the benchmark labels and first
recommendation on each line. Keep sourced text and code as written. Display checks with what passed
or why the rule did not apply. If an old version has a passed check with a failure message, use the
known passing message or “Check passed.” Leave the stored version as it was. List field coverage
separately only for optional fields left partial.

Write structured item parts as `name: value`. Omit empty parts from new versions and keep their
IDs, including generated IDs used by slices. Limit each label to keys valid for that field or its
nested parts. Escape a label-like colon in prose and double existing backslashes at that position
before escaping. Indent continuation lines under their bullets. Put fences on separate lines under
their list labels, including slice stubs and contract specifications. Compare stored Markdown in
version diffs, including escapes. Earlier versions retain their original text and can show the new
escape on the first version that uses it.

Use the same code rules in both readers. Match inline backtick runs of the same length across a
block, ignoring escaped openers. A backtick fence opener cannot have another backtick after its
opening run. Recognize fences inside quotes and list items, including an indented quote marker
within a quote. A fence in a list or quote ends with its container or a matching closing fence.
After a blank line, code indented four spaces past the list's text starts an indented block. A
tab advances to the next four-column stop. A pipe starts a table row only under a header and
matching delimiter row. An ordered list interrupts a paragraph only at item `1`.

A bare field identifier inside inline code can still act as a template label. Mask other code and
separators inside it with private-use characters during localization, escaping any such
characters in the input first. Use the same English and French document fixtures to test both
readers.

### Workspace reads and exports

Wait for an in-flight workspace change before reading the session again after a benchmark save.
The earlier change can return a snapshot from before the benchmark. If a turn overlaps the
benchmark read, keep the benchmark locked until the turn's final session read settles. Suppress
errors from reads superseded by newer reads or changes.

Let the composer stop waiting for a turn or its follow-up read. Restore the typed text only if the
turn was not found or the read could not determine the result. If a later read finds the stored
turn, remove the restored text alone. Preserve other draft text and clicks. Stop tracking the
restored text when it is cleared or sent again.

Build Markdown, archive, backlog, and slice exports from one session read that captures state,
document versions, and message count. Use the versions named in that read. Refuse an inconsistent
read with `409`. Mark stale stage headings in the consolidated export and add a banner to their
archive files. Keep those documents so the owner can review them during revalidation.

## Alternatives considered

- Store Markdown in the session language. This would make the existing parsing and diff rules depend
  on that language.
- Keep provider-written click replies with a fixed fallback. Clicks would survive a failure, but
  their replies would still wait on an avoidable call.
- Keep a vocabulary in each application. New fields would require edits in both places.

## Consequences

Server-applied clicks survive a provider failure and get a shorter, fixed reply. The list gate uses
analysis to decide what stays open when typed text changes a list. If a click fills an empty field,
its old reasons are dropped and the gate checks for any remaining or new gap.

The Markdown approach gave the workspace and exports the same labels, headings, and check totals.
Unknown labels could remain English. Adding a label required regenerating the frontend vocabulary.
The two readers handled one Markdown container per line, so deeply nested quote and list code could
be treated as prose.
