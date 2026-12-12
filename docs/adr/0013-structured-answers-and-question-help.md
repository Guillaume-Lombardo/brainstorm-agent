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

- A turn accepts `answers: [{question_id, question, option, stage?, field?}]` next to the typed
  `content` (either may be empty, not both). The service matches each answer with an open question
  of the current stage by id, then by the wording shown, because gate questions get new ids every
  turn; the wording is only trusted for an answer that names the stage it was chosen on, for an
  open question of the same stage field, shown whole (not cut to the display limit, where a change
  could hide), and only when exactly one open question has it. It never parses
  the message text again. An answer counts only on that stage, with an option the question
  offers: any other answer is dropped before the model sees it, so a click kept in the queue
  across a stage change confirms nothing on the next stage. One answer per question is kept, the
  last chosen, so "confirm all" then "change some" cannot both apply. Clients that send no answers
  can still confirm proposals with the question and the option as two lines of text.
- An option is either a business answer (`AnswerKind.VALUE`) or a help request (`SUGGEST`,
  `SIMPLER`), recognized from the fixed help wordings in any supported language. A business answer
  resolves its question and becomes its clarification. A help request never resolves anything,
  and a turn made only of help requests skips the model's analysis, so nothing in the stage can
  change on it: contradictions and uncertainties are carried over, the contradiction challenge
  does not run, the stage keeps the readiness verdict of its last analysed turn, the turn never
  moves the session to the next stage nor asks for a review, and pending section comments wait
  for the next analysed turn. A stage left stale by a reopening stays stale on such a turn. The kept verdict is set before the document is rendered, so the
  document and the transition agree. Such a turn writes no document version and no transition
  record, and the stream sends no `document.updated`: the stage document stays the one of the last
  analysed turn. Its reply is worded by the server from the help given (the simpler wordings, a
  pointer to the candidates, each kind told once, in the order it was first asked for: one block
  per kind reads better than a block per question), without a model call, and says so when no help could be given
  (the question changed since it was shown); a turn that also brings an answer or typed
  text gets a model reply as before. Questions given help are shown first in the reply and the
  panel (within the three shown), the help of the last turn first, in the order it was asked, so
  the help just asked for is always in sight.
- Help options are typed: each question carries `help_options` (`[{kind, option}]`, `kind` being
  `suggest` or `simpler`), derived by the server from its options and left out of the schema the
  model answers. Help is never recommended: a question recommending a help option, as older
  versions stored them, loads without a recommendation. The interface offers help one question at
  a time, apart from the answers and quieter than them; one click answers several questions only
  with a business option. The document lists the answers only; the OpenAI-compatible facade,
  whose clients show only the text, names the help each question offers after the document.
  In the gaps section, a question is a `* ` bullet and an uncertainty a `- ` one: the document
  panel hides and translates the options of question lines only, and only for the questions the
  conversation shows (matched on the whole question, not a longer one that starts alike), so
  an uncertainty quoting ` | Options: ` is shown whole. A question is written on one line, with its
  options; the next lines of an uncertainty are indented, so they stay in its bullet. The panel also leaves
  out the help options that older versions listed, or recommended, as answers. A help-only turn keeps the stage as stored, down to two decisions an
  edit saved with one wording.
- A new graph node, `help_questions`, runs after the stage rules. For help requests on questions
  still open, it asks the model (prompt `evaluation/question-help.md`, typed `QuestionHelpBatch`)
  for 2 to 4 candidate answers or for a plainer wording. Candidates replace the help options, with
  no recommended one; a rewrite keeps the options. Help the model leaves missing or unusable (fewer
  than two distinct candidates, an empty wording or one that repeats the question shown) gets the one bounded repair of any structured
  output, then fails the turn, to be retried: a help click never succeeds without help. It is
  stored in `StageState.question_help`, the help of the last turn first in the order it was
  asked, with the id of the open question it was given to. Gate question ids start with a key of the check that raised them (`gate:<key>-…`),
  so a question is found again under the next turn's id. Help is matched with the open questions
  all at once, in three steps: the question it was given to or the same check raised again, then a
  question worded alike for the same field, then a question about the same field. Help on a rule
  question (a dependency cycle, contract ownership, contradictions…) never moves to another
  question: it is dropped once its rule passes. The key of a rule question has two parts, the
  rule and what it was checked on (the fields of the stage and of the earlier stages, the
  contradictions), so its help is dropped once those change (objectives reworded, an aggregate
  replaced, other statements in conflict), while a click made in a turn that changes them still
  finds its rule and gets help prepared for its new wording. The rule part is 4 hex characters,
  distinct for every known check, the data part 12, and 14 random ones keep ids unique. The help of a question answered in the turn is
  dropped with it. Help kept by an older version, without a check in its id, finds its rule
  question again by exact wording and field when only one has them. Candidates count as shown
  (one line, cut to the display limit, retired options removed, duplicates merged), and the
  model gets the pitch and earlier stages to ground them, never a later stage: after a reopening
  those rest on answers that may change.
- A turn makes up to seven model calls with the challenge pass on (analysis, challenge and help,
  each repaired once, then the reply), five otherwise: `REDIS_LOCK_TIMEOUT_SECONDS` must exceed
  that many call timeouts plus 10 seconds to save the turn, and defaults to 240 seconds. The graph
  is cut 10 seconds before it, and the lock is renewed until the turn is saved, however long the
  save takes: a killed process still frees its session after one 30-second lease.
- The stored and shown user message is the typed text plus one line per distinct option
  (`option (N questions)`); the model receives each question with its answer instead. A help
  request has its own line naming its question (`<help option>: <field>`, or its wording without a
  field or when another help request of the turn or another open question shares the field): two help clicks on two
  questions are told apart, and the interface shows the short help label with the
  field's label. The questions panel names a question by its field label wherever it shows it,
  and the short label opens the full wording (a disclosure, reachable by touch and keyboard).
- Default options are now only the two help options: "Not decided yet" is removed, and the copies
  stored in older sessions are dropped when a question loads, so they no longer answer anything.
- The user message of a streamed turn is stored under the `turn_id` that `turn.started` announces.
  When a turn fails or its stream breaks, the interface reloads the session; unless that id is
  stored, it puts back in the queue the clicks whose question is still open and still offers the
  option, held for the user, and gives back only the typed text to the composer; a failure after
  the turn was announced waits for that check before giving the text back. A turn refused
  before it started keeps everything without a reload. A turn whose answers all went stale ends
  with an `error` of code `conflict`, which asks the user to read the questions, not to retry.
- Server texts a session shows (the human-validation notice, the benchmark rationale) follow the
  session language, which is read from what the user typed, never from the options chosen.
- The candidates of a "Suggest a few answers" help are kept apart from its other options
  (`QuestionHelp.suggested`; a simpler wording keeps them). A click on one is a value of the
  question's field: when the turn leaves that field empty, the extract node puts it in a text field
  or adds it to a list of texts. The other options of a question are not values (a gate question
  may offer actions such as "Add them to the capabilities") and fill nothing; nested collections
  are never filled this way.
- A typed message that resolves several questions records, for each, what the turn set in the
  question's field (the items it added to a list, the new text of a text field), and the whole
  message only for a question without a field or whose field the turn left as it was. The document
  lists each distinct answer once, after the questions it answered, which also merges the copies
  older versions stored.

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
- Negatives: one more model call (two with its repair) on turns that ask for help, hence a longer
  session lock; the help node and the state carry a small extra list. A turn that only asks for
  help makes that call alone: no analysis, no reply.
- Risks: a question reworded for another field, two questions on one field, or a rule question
  worded alike to another one when its help was kept by an older version may lose their help; it
  is rebuilt on the next request. A Redis outage longer than one lease still lets a second turn
  into the session, as before this change: saves carry no version check. Old clients that only
  send `content` keep working.
