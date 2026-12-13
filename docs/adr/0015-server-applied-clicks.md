# 0015 - Server-applied clicks

## Context

A click sends a structured answer (ADR 0013), yet every turn of clicks still went through the
analysis. The model re-extracted the whole stage from a single option, and the orchestrator then
had to guess which parts of that re-extraction the click actually said: about twenty heuristics
kept proposals as shown, filtered the facts of dropped items, held conflicts open, and rebuilt what
stayed open on a field. Each review round found a new case, and two councils asked for clicks to
be applied by the server instead. A turn that said nothing (the proposal question copied alone)
also called the model and wrote a duplicate document version.

## Decision

- A turn of clicks alone is applied by the server, with no `analyze` and no `challenge` call, when
  every click is a value the server can write without interpretation:
  - the confirmation of every proposal, or its "I will say which";
  - "Both, depending on the context: I will explain" on a conflict question;
  - a suggested answer on a text or text-list field;
  - an option the analysis offered on a question about a text-list field.
- The patch of such a turn is the stored stage (`_as_stored`): the server writes the values,
  resolves the clicked questions by id, records clarifications and facts, confirms proposals, and
  computes what stays open on each field (`_clicked_reasons`).
- The analysis contract (`prompts/v2/evaluation/completeness.md`) states that an option of a
  question about a text-list field is a candidate item of that field and that actions are only
  offered on questions about no field. This makes the fourth case deterministic.
- Every other click (conflict choice, rule action, option on a text or structured field, answer on
  no field) is read by the analysis exactly like typed text. The click-only protections are
  removed.
- A turn that says nothing on an analysed stage asks the model nothing and writes no document
  version and no transition decision, as a help-only turn already did.

## Alternatives considered

- Keep the heuristics: each new combination of clicks needed another rule, and the rules kept
  interacting (design alert raised by the review loop on lot 23).
- Targeted patches by id for every typed turn: the right long-term shape, but it changes the
  analysis schema and the prompts of every stage. Deferred.
- Treat every option the analysis offers as interpretive: safe, but the most common click ("Who uses
  it?" → "Sales") would still go through a full re-extraction.

## Consequences

- Positives: the most common clicks are instant, deterministic and cost no model call; the
  extract node lost about 500 lines of heuristics; a turn that says nothing leaves no trace.
- Negatives: interpretive clicks lose their protections; the analysis may change other fields on
  a conflict choice or a rule action, as it may on typed text.
- Risks: a model that offers an action on a list-field question breaks the contract and the action
  text is added to the list; the prompt states the rule, and the user can remove the item.
