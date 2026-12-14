# 0015 - Server-applied clicks

## Context

[ADR 0013](0013-structured-answers-and-question-help.md) gives each click a question ID and an
option. A turn of clicks still ran full stage analysis. The server then had to infer which changes
the user had authorized. It used rules to restore proposals and conflicts and to remove unrelated
facts. Copying the proposal question alone also ran analysis and added a duplicate document version.

## Decision

With saved stage state, the server can apply business choices directly if the turn has no
substantive typed text or pending comment to analyze. The turn may also request help. The server
skips `analyze` and `challenge` when every business choice meets the rules below.

- Confirm every proposal, or choose to explain which proposals should change.
- Defer a conflict with “Both, depending on the context: I will explain”.
- Choose a suggested answer for a text or text-list field.
- Choose an option on a text-list question marked `options_are_items`.

`OpenQuestionItem.options_are_items` is set only when every option is a candidate item for the
list. Older questions and questions whose options describe actions go through analysis. Replacing
options through question help removes the marker from those options.

Start with the stored stage (`_as_stored`). Write the chosen values, resolve clicked questions by
ID, and record clarifications and facts. Confirm proposals when the user chose that action. Compute
which questions and gaps remain (`_clicked_reasons`). A proposed list stays unconfirmed if the
turn only adds to it, including on an analyzed turn. It gains a fact once it is confirmed.

The server rewrites the summary from the current checks in the session language (`covered_summary`).
It names the clear fields, the fields that need clarification, and other failed checks. It reruns
the blocking-question check after adding questions. The summary calls every field clear only if
all checks pass.

Keep a deferred conflict open, including on later turns of unrelated clicks. It closes when a
choice names a statement or analysis resolves the question. Store the deferred statements in
`StageState.deferred_contradictions`. Analysis decides what to do with new conflicts. When a
stored stage omits this field or has a `null` value, [the upgrade on read](0017-typed-coverage-and-turn-boundaries.md)
infers deferrals from the last answered conflict question. If the wording is clipped or cannot
identify one set of statements, keep all of them.

Two different suggestions for one text field go through analysis. Analysis decides which value and
questions the turn resolves. Conflict choices, rule actions, and other options that need
interpretation follow the same path as typed text. That path can update any stage field.

With saved stage state and no pending comment to analyze, copying only the proposal question
keeps the stage data and summary. The turn keeps the saved checks and questions, then applies
any help the user asked for. If the stage has no saved checks, as can happen after a benchmark,
the turn computes checks and questions. In both
cases it keeps the document version and writes no transition decision. It returns a fixed reply,
or the help reply if the user also asked for help.

[ADR 0016](0016-session-language-deliverable-and-server-replies.md) makes the server write replies
to these clicks and refines the rules for deferred conflicts and list questions.

## Alternatives considered

- Keep the existing rules. Each new combination of clicks required more interactions to account for.
- Use targeted patches by ID for every typed turn. This would change the analysis contract of every
  stage, so it was deferred.
- Send every choice through analysis. Even a direct answer such as “Sales” to “Who uses it?” would
  still reprocess the whole stage.

## Consequences

Common clicks update the stage deterministically. This removes the correction rules that tried to
recover the clicked values after full analysis. Turns that need interpretation can still change
other fields, as typed turns can.

An incorrect `options_are_items` marker can add action text to a list. The analysis contract defines
when to set it, and the user can remove an incorrect item. Omitting the marker sends the option
through regular analysis.
