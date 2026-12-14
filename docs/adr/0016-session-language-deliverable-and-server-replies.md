# 0016 - Session-language deliverable and server-written click replies

## Context

ADR 0015 applied the most common clicks on the server, yet their reply was still written by the
model: a model failure aborted the turn and the click was lost, and the ADR's "no model call" was
not true. The council also found that the deliverable stayed in English with snake_case field names
(`pitch_summary`) in the exports, while the workspace translated the same document into the
interface language, from a vocabulary kept only in the frontend. A conflict deferred with "I will
explain" could be dropped by the analysis of the same turn, and a click on the question a stage
check asks about a short list did not close that check, so the gate asked it again.

## Decision

- A turn applied by the server (ADR 0015) gets a reply the server writes in the session language:
  each clicked question with the option chosen, then the help asked, or the stage verdict once the
  stage is clear, or the next open question. It calls no model for its analysis or its reply, so
  a model failure cannot lose the click. Help asked in the same turn still asks the model; when
  that call fails, the clicks are saved and the reply says the help could not be prepared.
- The graph starts with a `read_turn` node that decides once whether the turn says nothing and
  whether the server applies it; the other nodes read these flags instead of computing them again.
- A stored conflict stays while the turn defers it ("I will explain") or asks for help on its
  question, whoever reads the turn and whatever is typed beside it; naming one statement settles it.
  What was put off follows the same rule: a turn of clicks alone or help on the conflict question
  keeps it, even when the analysis marks the conflict question resolved; so does an analysis (or
  challenge) that marks it resolved yet still lists the conflict, worded the same but for case,
  spacing or final punctuation (`statement_key`).
- A click that adds an item on the gap question a stage check asks about a list field closes that
  gap; an item already in the list, an item the analysis left out of the list it set, or another
  question on the same field, leaves it open. Beside typed text, a new item the analysis read
  closes it: one neither stored nor clicked for that field, as does a stored item the merged list
  no longer holds, neither by content nor by id (a patch repeating some items of a list merged by
  id removes none; an item changed under its id is judged as a new one, by the texts it adds, so
  a click repeating a value it already held hides no typed change), and a list the typed text
  confirms as it is (clicks alone confirm nothing). Clicks alone type nothing, nor does
  the confirmation of the proposals typed instead of clicked: an item the analysis wrote from them,
  however reworded, closes no gap. A text chosen on the gate question that a stored item already
  holds adds nothing. In a turn with clicks this holds for
  every list, clicked or not, of texts or of structured items (compared by content, each text up
  to case, spacing and punctuation, whatever their ids): an analysis repeating a list does not
  close its gap, nor does an item made of a click (a structured item holding the clicked text). A
  structured item holding the text chosen on the gate question answers that gap, nested texts
  (such as acceptance criteria) included. A gap a click answered closes even when the analysis
  repeats its reason.
- French exports and the workspace translate template words only outside inline code, read as
  CommonMark does (`services/inline_code.py`, ported to `components/workspace/inline-code.ts`): an
  escaped backtick opens no code, three backticks followed by another backtick on their line open
  no fenced block, a fenced block in a list item ends with it, on a line indented less than the
  item's text (elsewhere only its closing fence ends it), its fences indented from that text, a line
  indented four spaces past that text after a blank line is indented code, a span closes on a run of its own length and may cover several
  lines of one block (a line starting with a pipe stays in its block unless it is a row of a table,
  under a header and a delimiter row as wide; an ordered item interrupts a paragraph only when
  numbered 1, as in CommonMark). The whole content of a span is moved to a
  private-use plane while the rules run, so no rule matches inside code; a span holding a bare
  name, as the template quotes field names, stays readable. Only yes or no fields get their values
  translated. The benchmark section's labels and recommendations come from the same vocabulary;
  what was sourced stays as written, and only the first recommendation of a line is the
  template's. Separators inside code are swapped for private-use characters while the
  rules run; private-use characters already in the text are escaped first.
- The parts of a structured item (a risk, a story, a slice) are written `name: value` without
  empty parts; ids stay, generated or not, as a slice refers to a story by its id;
  both localizers name them by their labels (`ITEM_FIELD_LABELS`), as they do field names, in
  nested items and on the next lines of an item's text too. Only the part names the field's items
  (and the items they nest) may have are labels (`item_keys()`, generated for the frontend): a
  story statement saying `goal: win` keeps it as written. A part name of that field written inside
  an item's text (`objective: is the CSV header`) gets a backslash before its colon from the
  renderer: Markdown still shows `objective: `, and no localizer reads it as a label. Backslashes
  the user wrote before that colon are doubled first, so no two texts are stored alike. Versions
  stored before keep their empty parts.
- A diff between versions compares the stored Markdown, escapes included: versions stored before
  the escaping hold the same text unescaped, so no decoding could read every version back exactly.
  An item whose prose names a part therefore shows its escaped colon once, in the first version
  rendered after the escaping.
- The renderer indents the next lines of a value under its bullet, so a line of a value that looks
  like a bullet or a field (`- users_actors: support`) is never read as a line the template wrote.
  A part of a list or an item holding a fenced code block (a slice stub) is set on its own lines,
  its label (or the field name, for a list opening with one) ending the line before, and the slice sheets indent stubs and contract specifications
  under their bullet, a fenced specification starting on the line after its contract id (the
  sheets, exported alone or in the archive, read in the session language too): the block opens and closes on its own lines and keeps what it says.
- A benchmark saved while a change (a comment, a decision) is still running reads the session only
  once that change answered: the change answers with the session from before the benchmark. A
  turn sent while the benchmark reads the session counts as work still running: the benchmark
  unlocks once the turn's final read shows the stored session. A turn whose reply hangs can be
  stopped from the composer; the session is then read again (that read can be stopped too, and a
  text the backend kept is not given back to the composer; one given back because nothing told
  leaves the composer when a later read shows it stored, even after other turns or clicks, what
  was typed beside it or an edit kept; sent again or cleared, it is no longer tracked) and the
  benchmark can read it too. A
  read replaced by a newer read or change shows no error when it fails.
- A passed check that an older document wrote with its failure message reads as what holds (or
  "Check passed." when the rule may not have applied), on screen and in the exports; the stored
  versions stay as written (`legacy_passed_checks()`, generated for the frontend), the passed
  contradictions check (`Unresolved contradictions:`) included.
- Markdown indentation is counted in columns by both readers: a tab moves to the next multiple of
  four, also after a quote marker. An archive is read from one settled snapshot of the session or refused (409), and both
  exports write the document version that snapshot names, whatever the versions' dates.
- Stored stage documents stay canonical English Markdown: their headings are parsed by the
  workspace and diffed between versions. The Markdown export and the archive's stage files are
  localized on the server (`services/document_language.py`) into the session language, as is
  the document in the OpenAI-compatible reply, with labels
  for people instead of field names. `SessionOverview.language` exposes that language, and the
  workspace shows the document in it, whatever the interface language.
- One vocabulary (`core/vocabulary.py`: field labels, stage names, French document lines and check
  texts) is the source for both: the backend uses it for exports, and `pnpm generate:api` writes it
  to `frontend/src/lib/backend/generated/vocabulary.ts`, which the i18n dictionaries import.
  The frontend CI job runs the generator and fails when the committed copy differs.
- A part name the user wrote in the prose of an item's text has its colon escaped by the renderer
  (`objective\: `), its code (inline, fenced or indented, read where the document holds the text)
  is left as written, as the localizers read it. Code in a quote (`> ```yaml`, or `- > ```yaml`
  opening a list item, or a nested marker indented up to three spaces, `>   > ```yaml`) is code
  too: the block ends with the quote, in both readers.
- The workspace and the exports write a stored document the same way, stage headings and the
  checks total included. `backend/tests/fixtures/localized_documents.json` holds stored documents
  with their English and French readings; the Python and the TypeScript tests both check it.
- The Readiness part lists the checks; the coverage of a field is written under them only for an
  optional field left partial, which no check states (older versions list every field and are still
  read). A passed check says what holds ("No unresolved contradictions."), or why it did not apply
  ("Event storming is not declared relevant, so no domain events are needed.").
- A stale stage (an earlier stage reopened, or a new benchmark saved, after it was written) is
  marked in both exports: "(to review)" after its heading in the Markdown export, a banner at the
  top of its file in the archive. Both exports, the backlog and the slice specifications are written
  from one reading of the session (state, document versions and message count read together): a
  document version or a message written after it is left out.
  Its document is kept: it is what was written, and the user decides what still holds when the
  stage is validated again.

## Alternatives considered

- Store the documents in the session language: the workspace parsing, the diffs between versions
  and older sessions would all depend on the language; rejected.
- Keep a model-written reply with a fixed fallback on failure: the click would survive, but the
  turn would still wait for a model and cost a call for a text the server already knows.
- Keep two vocabularies in sync by tests: each new field would still need two edits.

## Consequences

- Positives: server-applied clicks are instant and survive a model outage; the exports read like
  the workspace; one place names every field.
- Negatives: the reply to a click is plainer than a model-written one; the French translation of
  documents is rule-based and leaves unknown lines as they are.
- Risks: a heading added to the documents without its French line is exported in English; the
  generated vocabulary must be regenerated with `pnpm generate:api` when the backend one changes,
  as the OpenAPI types must; the CI catches a stale copy.
- Known limit: the gap rule guards against the server's own additions and against an analysis
  that repeats a list unchanged; when the analysis changes a list with typed text, its judgement
  on what stays open is kept, as on a turn of typed text alone. A field a click fills from nothing
  drops the reasons the analysis gave on it (the analysis read it empty), so a new gap told in the
  same turn is asked again only once the gate checks the stage.
- Known limit: both code readers follow one container per line (a list item, quote markers, or a
  quote opening a list item). A quote inside a list inside a quote, or indented code opening a
  quote right after an item's text, would need a Markdown parser that tracks every container; such
  code may get its part names escaped and translated like prose.
