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
  - an option the analysis offered on a question about a text-list field that it marked
    `options_are_items`.
- The patch of such a turn is the stored stage (`_as_stored`): the server writes the values,
  resolves the clicked questions by id, records clarifications and facts, confirms proposals, and
  computes what stays open on each field (`_clicked_reasons`).
- The fourth case rests on an explicit marker, not on the wording of the options: the analysis
  sets `OpenQuestionItem.options_are_items` only when every option of the question is a candidate
  item of its text-list field (`prompts/v2/evaluation/completeness.md`). Questions stored by an
  older version, or whose options are actions, have no marker and are read by the analysis.
- The summary the analysis wrote before such a turn no longer describes the stage: the server
  rewrites it from the checks it just ran, naming the fields that are clear, those still to
  clarify and the other checks that fail, in the session language (`covered_summary`); it says
  every field is clear only when no check fails. A turn that says nothing keeps it.
- A conflict deferred with "I will explain" stays open on every later turn, clicked or typed,
  until an option names a statement or the analysis marks its question resolved; a turn of other
  clicks alone keeps it too. The stage stores the statements put off
  (`StageState.deferred_contradictions`): a conflict found after the deferral is the analysis's to
  keep or drop. A stage stored before that field existed holds `null`: the last conflict question
  it answered tells whether the statements that question listed were put off; when that question
  was stored clipped, or its list reads back into the stored statements in no way or in more than
  one, every statement is kept. The blocking-questions check is run again on the questions the server adds, so the
  verdict and the summary never claim none is open beside them: the summary says a blocking
  question stays open instead of calling every field clear.
- Two different suggested values chosen for one text field are read by the analysis, which also
  decides which questions they answer; the server fills nothing in that field. A proposed list a
  click adds to stays to confirm, and no fact states it until it is confirmed, also in a turn the
  analysis reads. Options the help replaced lose the marker.
- Every other click (conflict choice, rule action, option on a text or structured field, answer on
  no field) is read by the analysis exactly like typed text. The click-only protections are
  removed.
- A turn that says nothing on an analysed stage asks the model nothing and writes no document
  version and no transition decision, as a help-only turn already did. It keeps the stored checks
  and the questions they asked, as the kept document shows them, and gets a fixed reply instead of
  a model-written one (the help reply when help was asked too).

## Alternatives considered

- Keep the heuristics: each new combination of clicks needed another rule, and the rules kept
  interacting (design alert raised by the review loop on lot 23).
- Targeted patches by id for every typed turn: the right long-term shape, but it changes the
  analysis schema and the prompts of every stage. Deferred.
- Treat every option the analysis offers as interpretive: safe, but the most common click ("Who uses
  it?" → "Sales") would still go through a full re-extraction.

## Consequences

- Positives: the most common clicks are instant and deterministic, and need no analysis and no
  conflict check; the extract node lost about 500 lines of heuristics; a turn that says nothing
  leaves no trace. Until lot 25 their reply was still written by the model, so a model failure lost
  the click: the server now writes that reply too, and only help asked beside the clicks still
  calls a model (ADR 0016).
- Negatives: interpretive clicks lose their protections; the analysis may change other fields on
  a conflict choice or a rule action, as it may on typed text.
- Risks: a model that marks a question whose options are actions breaks the contract, and the
  action text is added to the list; the prompt states the rule, and the user can remove the item.
  Without the marker, the click only costs a model call.
