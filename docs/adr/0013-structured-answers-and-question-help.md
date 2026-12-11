# 0013 - Structured answers and question help

## Context

Answer options used to reach the backend as plain text: the client wrote each question followed by
the chosen option, and the extract node cut the answer back out of the message with a heuristic
(`answer_to`). The conversation then showed every question twice, once in the reply and once in
the user bubble, and a grouped click repeated the same option under each question.

The default options on gate questions were "Suggest a few answers", "Ask a simpler question" and
"Not decided yet". The first two were only recorded as clarifications: nothing suggested anything
and nothing was simplified. "Not decided yet" read like an answer although a default never
satisfies a gate (D5), so choosing it closed nothing and misled the user.

## Decision

- A turn accepts `answers: [{question_id, question, option}]` next to the typed `content`
  (either may be empty, not both). The service matches each answer with an open question of the
  current stage by id, then by the wording shown, because gate questions get new ids every turn.
  It never parses the message text again. An answer names the stage it was chosen on: it only
  resolves a question of that stage, with an option the question offers, so a click kept in the
  queue across a stage change confirms nothing on the next stage. Clients that send no answers
  can still confirm proposals with the question and the option as two lines of text.
- An option is either a business answer (`AnswerKind.VALUE`) or a help request (`SUGGEST`,
  `SIMPLER`), recognized from the fixed help wordings in any supported language. A business answer
  resolves its question and becomes its clarification. A help request never resolves anything.
- A new graph node, `help_questions`, runs after the stage rules. For help requests on questions
  still open, it asks the model (prompt `evaluation/question-help.md`, typed `QuestionHelpBatch`)
  for 2 to 4 candidate answers or for a plainer wording. Candidates replace the help options, with
  no recommended one; a rewrite keeps the options. The help is stored in
  `StageState.question_help`, keyed by the wording first asked, applied again when the gate
  rebuilds the question, and dropped once no open question matches.
- The stored and shown user message is the typed text plus one line per distinct option
  (`option (N questions)`); the model receives each question with its answer instead.
- Default options are now only the two help options: "Not decided yet" is removed.
- When a turn fails or keeps nothing, the interface puts its clicks back in the queue, held for the
  user, and gives back only the typed text to the composer.
- Server texts a session shows (the human-validation notice, the benchmark rationale) follow the
  session language.

## Alternatives considered

- Keep text answers and improve the heuristic: still ambiguous with multi-line questions and
  answers, and it keeps the duplicated bubble.
- Let the client compute suggestions with a separate endpoint: a second round-trip outside the
  turn, the stage lock and the versioned document.
- Keep "Not decided yet" and treat it as a default: contradicts D5, where defaults stay proposals
  to confirm and never pass a gate.

## Consequences

- Positives: answers are exact; help options do what they say; the conversation shows one line
  per click.
- Negatives: one more model call on turns that ask for help; the help node and the state carry a
  small extra list.
- Risks: a wording changed by the model between turns loses its help; it is rebuilt on the next
  request. Old clients that only send `content` keep working.
