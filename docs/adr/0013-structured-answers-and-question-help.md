# 0013 - Structured answers and question help

## Context

The workspace sent choices by copying each question and option into the message. The backend had
to extract those answers from the same text. This repeated every question in the conversation and
made grouped clicks verbose.

Two default options offered suggestions or simpler wording but recorded only a clarification.
“Not decided yet” looked like an answer even though a default could never satisfy a stage gate.

## Decision

### Accepting an answer

A turn accepts `answers: [{question_id, question, option, stage?, field?}]` alongside `content`.
The user can send either or both. Match an answer to a current open question by ID. If the ID has
changed, accept the full wording only when the answer names the current stage and exactly one
open question for that field has the same untruncated wording. Require an offered option for a
business answer. Recognized help labels can still match an open question. Any choice on the
proposal question, including a help request, carries over to a new ID only when both IDs carry
the same proposals key. Two older IDs that both lack the key can still match on the other rules.
Drop stale answers before analysis. Keep the last valid answer for each question.
Clients that send only `content` can still confirm a proposal with the question and choice on two
successive lines.

A business answer resolves the question and records a clarification. Classify requests for
suggestions (`SUGGEST`) and simpler wording (`SIMPLER`) from their fixed phrases in each language.
These are the two default options.
Expose these choices as `help_options: [{kind, option}]`, derived by the server and omitted from the
analysis response schema. Remove “Not decided yet” when loading questions. Keep help choices
available and clear `recommended_option` when it points to one, including on older questions.
Present help separately for each question. Grouped clicks apply to business answers only.

### Providing and retaining help

Run `help_questions` after the stage checks. For an open question, request two to four distinct
candidate answers or a simpler wording using `QuestionHelpBatch`. Candidates replace help choices
and have no recommendation. A rewrite keeps the options. Missing suggestions, fewer than two
usable candidates, and empty or unchanged rewrites get one repair attempt. If it fails, save
any server-applied business clicks and report that help is unavailable. Other turns fail without
saving. Judge candidates as displayed, after truncation, removal of retired options, and
deduplication. Use the pitch and earlier stages as context, up to the current stage.

Store `StageState.question_help` with the question ID. Match stored help to open questions as a
batch. First try the ID or the check that raised the question. Then try the same field and wording,
then the same field. Rule-specific help is reused only for that rule and its inputs. Drop it when
the rule passes, relevant inputs change, or the question is answered. A new help click on a changed
rule can still look up the rule and get help for its new wording.

Gate IDs use `gate:<key>-…`. The key has four hexadecimal characters for the rule and twelve for
the data checked. Fourteen random characters distinguish IDs. For older IDs, match a rule's help
only when exactly one question has the same field and wording.

A help-only turn uses the saved stage, including its readiness, contradictions, uncertainties,
and stale flag. Section comments stay pending. The turn skips analysis and challenge and writes no
document version, transition decision, or `document.updated` event. The server writes the reply from the help given
or tells the user to reread a question that changed. Group the reply by kind of help, in the order
first requested. Show helped questions first among the three displayed. Most recent help comes
first, with requests from the same turn in their original order. A turn with an answer or typed
text can still use the regular reply path.

### Storing and showing answers

Keep candidates from “Suggest a few answers” in `QuestionHelp.suggested`. A rewrite preserves them.
If the turn leaves the candidate's field empty, the choice can fill a text field or add to a list
of texts. Other choices may describe actions. Those and choices for nested collections do not
supply values through this rule.

Record the typed text and one line per distinct business option in the user message. Include the
number of questions for a grouped choice. Give each help request its own line with its field key,
or the full question if the field is absent or ambiguous. The workspace shows the field label.
The questions panel uses field labels with a touch- and keyboard-accessible disclosure for the
full wording. Analysis receives the
question paired with each answer. Server notices and benchmark wording use the language of typed
messages, excluding the language of clicked options.

When typed text resolves several questions, record the value it sets or the items it adds for each
question's field. Use the whole message when there is no field or its value stays the same. In the
document, group questions with identical answers, including duplicates stored by older versions.

The document shows business options. The facade appends available help options to its text reply.
The original Markdown uses a `* ` bullet for a question and a `- ` bullet for an uncertainty.
Questions occupy one line. Indented lines continue an uncertainty. The workspace matches the whole
question to the conversation and hides its options. It leaves uncertainties intact and filters
legacy help options and recommendations.
[ADR 0018](0018-structured-stage-documents.md) supersedes the parsing for new documents.

### Turn failures and locking

Save the user message under the `turn_id` announced in `turn.started`. If the stream fails after
that event, the workspace reloads the session and checks for the ID before restoring input. If the
ID is absent, requeue only clicks whose question and option still exist and return only typed text
to the composer. If the request fails before it starts, keep the input without reloading. When all
submitted answers go stale, emit a `conflict` and ask the user to reread the questions.

Allow up to seven provider calls with the challenge enabled, or five without it. Analysis,
challenge, and help each get one repair, and the reply needs at most one call. Default
`REDIS_LOCK_TIMEOUT_SECONDS` to 240 and require it to exceed the maximum call time plus ten seconds
to save. End graph work ten seconds before that deadline. Renew the lock through persistence, with
one 30-second lease remaining if the worker dies.

## Alternatives considered

- Improve text parsing. Multi-line choices would still be ambiguous and the conversation would
  still repeat the question.
- Compute help through a separate endpoint. That needs a second request outside the turn and lock.
- Keep “Not decided yet” as a default answer. Defaults remain proposals awaiting confirmation and
  cannot pass a gate.

## Consequences

Structured choices preserve the selected value and keep the conversation shorter. Content-only
clients still work. A request for help adds a provider call and may need a second call for repair.
A help-only turn makes only those help calls and uses a server-written reply.

Help can be lost when a question changes fields or when older help matches more than one rule
question. The next request rebuilds it. A Redis outage longer than the lease can still let a
second turn enter the session because saves have no version check.
