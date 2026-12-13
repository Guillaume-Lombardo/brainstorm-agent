# 0014 - Typed conflicts and stage-guarded turns

## Context

A 409 only carried a message. The proxy told a pending review from an archived session by
comparing the message with a known English sentence, and every other conflict looked the same to
the interface. Two tabs on one session then broke in ways the user could not see:

- a draft typed on a stage, sent after another tab approved that stage, was stored on the next
  stage and analysed there;
- the benchmark tab replaced every refusal (session archived meanwhile, too many requests) with a
  generic "the research failed".

## Decision

- `ConflictError` carries a `ConflictReason` (`StrEnum`): `session_archived`, `review_pending`,
  `stage_changed`, `questions_closed`, `selection_changed`, or `conflict`. Each factory sets its reason, so the place
  that raises a conflict decides what it means.
- The 409 handler returns `{"detail", "reason"}`. Stream `error` events of code `conflict` (turn
  and research) carry the same `reason`. The proxy maps the reason to its error code and never
  reads the message. `session_archived` and `stage_changed` are new codes next to
  `review_pending`, each with a translated title. Every 409 code means "the stored session changed":
  the workspace reads it again and offers no retry button, since sending again needs a new reading.
- A turn names the stage shown when it was written (optional `stage` on the message body). The
  service checks it before the stream headers and again under the session lock, before anything is
  stored. A different current stage refuses the turn with `stage_changed`, checked before a
  pending review because it is what the stale tab missed. The interface keeps the draft and shows
  the stage the session moved to. Turns sent from the queue name the stage of the turn before
  them, which is only continued while the session stays on it.
- The benchmark tab shows the error it got (HTTP or stream) with the shared error component and
  reads the session again on a conflict. "Keep selected features" stays disabled while the
  selection equals the stored one, which the server would ignore anyway.
- A benchmark selection names the selection the tab read (`read_ids`). Under the lock, a different
  stored one means another tab saved meanwhile: the save is refused with `selection_changed`. The
  tab reads the benchmark again, marks the features the saved selection keeps ("kept") and keeps
  the user's picks, so a second save is a deliberate override. The tab tells a save ("Saving…") from a search ("Searching…").
  Saving the selection already stored is a no-op checked first: two tabs that agree never conflict.

## Alternatives considered

- Keep matching messages in the proxy: breaks with any rewording or translation of a backend
  message, and cannot tell a stale stage from other conflicts.
- A separate HTTP status per conflict (412, 423…): mixes transport semantics with domain reasons,
  and stream errors would still need a typed field.
- Refuse a stale draft only in the interface: two tabs cannot see each other, so only the server,
  under the session lock, knows the stage a turn will land on.

## Consequences

- Positives: the interface reacts to what changed, not to how it was worded; a stale tab cannot
  write on a stage it does not show; the benchmark tab tells why it failed.
- Negatives: clients that want the guard must send `stage`; older clients keep the previous
  behaviour.
- Risks: a new conflict site must pick its factory; the default reason `conflict` stays safe, as
  the interface reads the session again on any 409.
