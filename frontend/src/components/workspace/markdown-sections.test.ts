import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { describe, expect, it } from "vitest";

import { MESSAGES } from "@/lib/i18n";

import {
  headingStage,
  readableDocument,
  splitSections,
  translateDocument,
} from "./markdown-sections";

/** Stored documents as the exports write them: the backend tests read the same examples. */
const LOCALIZED = (
  JSON.parse(
    readFileSync(
      // Vitest runs from the frontend folder.
      resolve("../backend/tests/fixtures/localized_documents.json"),
      "utf8",
    ),
  ) as { cases: { name: string; markdown: string; en: string; fr: string }[] }
).cases;

describe("splitSections", () => {
  it("splits on level-2 headings and keeps the preamble", () => {
    expect(splitSections("# Title\n\n## Facts\n- a\n## Risks\n- b")).toEqual([
      { heading: null, markdown: "# Title\n\n" },
      { heading: "Facts", markdown: "## Facts\n- a\n" },
      { heading: "Risks", markdown: "## Risks\n- b\n" },
    ]);
  });

  it("keeps a following level-1 heading out of the section", () => {
    expect(splitSections("## A\ntext\n# B\nmore").map((section) => section.heading)).toEqual([
      "A",
      null,
    ]);
  });

  it("ignores level-3 headings", () => {
    expect(splitSections("## A\n### Sub\ntext").map((section) => section.heading)).toEqual(["A"]);
  });
});

const DOCUMENT = `# Structured Summary

## Stage 0 - Initial Pitch

A planner.

# Open Questions and Uncertainties

- None currently identified.

## Open Questions

- Who pays? (blocking): It changes the scope. | Options: ['Users | teams', 'Ads'] | Recommended: Ads

# Questions to Continue

- Who pays?

# Stage Deliverable

## Stage 0 - Initial Pitch

### Facts

- None of this is a placeholder.

### Assumptions

- Weekly use (to confirm)

### Open Questions

- Who pays?

### Readiness

- 1/2 passed/total
- [x] field:pitch_summary: Required field pitch_summary: clear
- [ ] blocking_questions: Blocking questions remain open.
- ambiguities: missing

### Clarifications

### Transition Decision

- Stage clear enough: no
- Reason: Required field ambiguities: partial (later); Blocking questions remain open.

### Delivery waves

- Wave 0: slice-0`;

describe("readableDocument", () => {
  it("drops the repeated and empty parts, and sets the assessment apart", () => {
    const { body: shown, record } = readableDocument(DOCUMENT);
    expect(shown.split("\n").filter((line) => line.startsWith("#"))).toEqual([
      "# Structured Summary",
      "## Stage 0 - Initial Pitch",
      "# Open Questions and Uncertainties",
      "## Open Questions",
      "# Stage Deliverable",
      "## Stage 0 - Initial Pitch",
      "### Facts",
      "### Assumptions",
      "### Delivery waves",
    ]);
    expect(shown).toContain("A planner.");
    expect(shown).toContain("- Wave 0: slice-0");
    expect(shown).not.toContain("passed/total");
    expect(record).toContain("### Readiness\n\n- 1/2 passed/total");
    expect(translateDocument(record, MESSAGES.fr)).toBe(`### Contrôles

- 1/2 contrôles validés
- [x] Résumé du pitch (clair)
- [ ] Des questions bloquantes restent ouvertes.
- Ambiguïtés (manquant)

### Décision de passage

- Étape assez claire\u00a0: non
`);
    expect(record).toContain("- Stage clear enough: no");
  });

  it("drops a list of open questions that only says there is none", () => {
    const markdown = [
      "# Open Questions and Uncertainties",
      "",
      "- budget handling",
      "",
      "## Open Questions",
      "",
      "- None.",
      "",
      "# Stage Deliverable",
      "",
      "### Facts",
      "",
      "- None.",
    ].join("\n");
    const { body } = readableDocument(markdown);
    expect(body).not.toContain("## Open Questions");
    expect(body).toContain("- budget handling");
    // Elsewhere, "None." is what the section has to say.
    expect(body).toContain("### Facts\n\n- None.");
  });

  it("drops a heading whose parts all moved or were empty", () => {
    const markdown = [
      "# Structured Summary",
      "",
      "A planner.",
      "",
      "# Stage Deliverable",
      "",
      "## Stage 0 - Initial Pitch",
      "",
      "### Readiness",
      "",
      "- 1/2 passed/total",
      "",
      "### Transition Decision",
      "",
      "- Stage clear enough: no",
    ].join("\n");
    const { body, record } = readableDocument(markdown);
    expect(body).not.toContain("Stage Deliverable");
    expect(body).not.toContain("## Stage 0");
    expect(record).toContain("### Readiness");
  });

  it("leaves code blocks as they are", () => {
    const code = "# A\n\n```sh\n# Questions to Continue\n## Facts\n- None.\n```";
    expect(readableDocument(code)).toEqual({ body: code, record: "" });
    expect(splitSections(code)).toHaveLength(1);
    expect(translateDocument(code, MESSAGES.fr)).toBe(code);
  });
});

describe("headingStage", () => {
  it("knows the template headings, not the user's", () => {
    expect(headingStage("Stage 2 - User Story Mapping")).toBe("stage_2_user_story_mapping");
    expect(headingStage("Stage 2 - Checkout pilot")).toBeUndefined();
    expect(headingStage(null)).toBeUndefined();
  });
});

describe("translateDocument", () => {
  it("translates the template, not what was said", () => {
    const shown = translateDocument(DOCUMENT, MESSAGES.fr);
    expect(shown).toContain("# Synthèse");
    expect(shown).toContain("- Aucune incertitude identifiée.");
    expect(shown).toContain("- None of this is a placeholder.");
    expect(shown).toContain("- Weekly use (à confirmer)");
    expect(shown).toContain("A planner.");
    expect(shown).toContain("- Vague 0\u00a0: slice-0");
    expect(shown).toContain("(bloquante)\u00a0: It changes the scope. | Options\u00a0: [");
  });

  it("keeps the keys of a code block in a slice stub", () => {
    const stub = "    ```yaml\n    id: quote\n  \n    action: send\n    ```";
    const shown = translateDocument(
      `### Stage Fields\n\n- slices: id: slice-0, goal: Base, stubs: Stub config:\n  \n${stub}`,
      MESSAGES.fr,
    );
    expect(shown).toContain(stub);
    expect(shown).toContain("Identifiant\u00a0: slice-0");
  });

  it("keeps the keys of an indented code block in a slice stub", () => {
    const stub = "      id: quote\n      action: send";
    const shown = translateDocument(
      `### Stage Fields\n\n- slices: id: slice-0, goal: Base, stubs: Stub config:\n  \n${stub}`,
      MESSAGES.fr,
    );
    expect(shown).toContain(stub);
    expect(shown).toContain("Identifiant\u00a0: slice-0");
  });

  it("names the part a fenced stub starts under, keeps its keys and reads the next slice", () => {
    const stub = "  ```yaml\n  id: quote\n  action: send\n  ```";
    const shown = translateDocument(
      `### Stage Fields\n\n- slices: id: slice-0, goal: Base, stubs:\n${stub}\n  ; id: slice-1, goal: Next`,
      MESSAGES.fr,
    );
    expect(shown).toContain(
      `Bouchons\u00a0:\n${stub}\n  ; Identifiant\u00a0: slice-1, But\u00a0: Next`,
    );
  });

  it("names a field whose list opens with a code block and keeps the block", () => {
    const block = "  ```yaml\n  id: quote\n  ```\n  ; On premises";
    expect(translateDocument(`### Stage Fields\n\n- constraints:\n${block}`, MESSAGES.fr)).toBe(
      `### Champs\n\n- Contraintes\u00a0:\n${block}`,
    );
  });

  it("says in French why the delivery waves are unavailable", () => {
    expect(
      translateDocument(
        "### Delivery waves\n\n- Unavailable: Unknown slice dependency.",
        MESSAGES.fr,
      ),
    ).toBe("### Vagues de livraison\n\n- Indisponible\u00a0: Un lot dépend d'un lot inconnu.");
  });

  it("only rewrites template words in their own section", () => {
    const said =
      "### Facts\n\n- toString\n- Wave 2: later | Options: [a, b]\n\nGiven up.  \nEnd.\n\n### Open Questions\n\n- Is `?: ` fine";
    expect(translateDocument(said, MESSAGES.fr, { hideOptionsOf: ["Is `?: ` fine"] })).toBe(
      said.replace("Facts", "Faits").replace("Open Questions", "Questions ouvertes"),
    );
  });

  it("leaves the code a question quotes as written", () => {
    const said =
      "## Open Questions and Uncertainties\n\n* Which format? (blocking): It reads `source | Options: raw`. | Options: CSV; JSON";
    expect(translateDocument(said, MESSAGES.fr)).toContain(
      "* Which format? (bloquante)\u00a0: It reads `source | Options: raw`. | Options\u00a0: CSV; JSON",
    );
  });

  it("reads a backtick escaped by a backslash as no code, and keeps a quoted separator", () => {
    const said =
      "## Open Questions and Uncertainties\n\n* Which format?: A \\` sign, then `source | Options: raw`. | Options: CSV";
    expect(translateDocument(said, MESSAGES.fr)).toContain(
      "then `source | Options: raw`. | Options\u00a0: CSV",
    );
    // Shown in the conversation, the question keeps its reason whole: it has no options.
    const asked =
      "## Open Questions and Uncertainties\n\n* Which format?: It reads `source | Options: raw`.";
    expect(translateDocument(asked, MESSAGES.en, { hideOptionsOf: ["Which format?"] })).toContain(
      "* Which format?: It reads `source | Options: raw`.",
    );
  });

  it("keeps code after two backslashes, over two lines, and private characters as written", () => {
    const said =
      "## Open Questions and Uncertainties\n\n* Which format?: A \\\\`source | Options: raw` sign \ue001. | Options: CSV\n- It reads `a |\nOptions: b` today";
    const shown = translateDocument(said, MESSAGES.fr);
    expect(shown).toContain("\\\\`source | Options: raw` sign \ue001. | Options\u00a0: CSV");
    expect(shown).toContain("`a |\nOptions: b`");
  });

  it("reads yes and no fields and an older passed conflict check in French", () => {
    const said =
      "### Stage Fields\n\n- event_storming_relevant: no\n- pitch_summary: yes\n\n### Readiness\n\n- [x] contradictions: Unresolved contradictions:";
    const shown = translateDocument(said, MESSAGES.fr);
    expect(shown).toContain("\u00a0: non");
    // A text field saying "yes" keeps what was said.
    expect(shown).toContain("Résumé du pitch\u00a0: yes");
    // An older document wrote the passed check with its failure label: it says what holds.
    expect(shown).toContain("- [x] Aucune contradiction non résolue.");
    expect(shown).not.toContain("Unresolved");
  });

  it("keeps code running onto a pipe line of a risk as written", () => {
    const said = "### Risks\n\n- Data loss `sample\n  | sample | impact: kept` | impact: high";
    expect(translateDocument(said, MESSAGES.fr)).toContain(
      "  | sample | impact: kept` | impact\u00a0: high",
    );
  });

  it("reads the benchmark labels and recommendations in French, sourced text as written", () => {
    const said =
      "## Benchmark\n\nVersion: 2\n\n### Facts (sourced snippets)\n- [Quotr](<https://quotr.example>): Quotes: fast\n  - Evidence: https://quotr.example/a\n  - Pricing (as reported): 10 USD\n\n### Assumptions (to confirm)\n- Templates: adopt — Existing guidance: adapt — widely used";
    const shown = translateDocument(said, MESSAGES.fr);
    expect(shown).toContain("Version\u00a0: 2");
    expect(shown).toContain("  - Source\u00a0: https://quotr.example/a");
    expect(shown).toContain("  - Prix (annoncé)\u00a0: 10 USD");
    expect(shown).toContain(
      "- Templates\u00a0: à reprendre — Existing guidance: adapt — widely used",
    );
    expect(shown).toContain("Quotes: fast");
  });

  it("keeps template words inside code over two lines as written", () => {
    const said =
      "### Assumptions\n\n- Logs `message (to confirm)\n  more` (to confirm)\n\n### Risks\n\n- Data loss `sample\n| a | b | impact: kept\n| --- |\nend` | impact: high";
    const shown = translateDocument(said, MESSAGES.fr);
    expect(shown).toContain("`message (to confirm)\n  more` (à confirmer)");
    expect(shown).toContain("| a | b | impact: kept\n| --- |\nend` | impact\u00a0: high");
  });

  it("keeps a numbered line inside code in its paragraph", () => {
    const said = "### Assumptions\n\n- Steps `1. Start\n2. Wait (to confirm)\nend` (to confirm)";
    expect(translateDocument(said, MESSAGES.fr)).toContain(
      "2. Wait (to confirm)\nend` (à confirmer)",
    );
  });

  it("keeps what looks like a field name on the lines of a value", () => {
    const said = "### Stage Fields\n\n- constraints: Keep this config:\nusers_actors: support";
    expect(translateDocument(said, MESSAGES.fr)).toContain(
      "- Contraintes\u00a0: Keep this config:\nusers_actors: support",
    );
  });

  it("names a missing field by its label", () => {
    const missing =
      "# Open Questions and Uncertainties\n\n- Required field `clear_points` is still missing.\n- Keep `toString` and `not_a_field`.";
    expect(translateDocument(missing, MESSAGES.en)).toContain("- Still missing: What is clear");
    expect(translateDocument(missing, MESSAGES.fr)).toContain(
      "- Encore manquant\u00a0: Points clairs",
    );
    expect(translateDocument(missing, MESSAGES.fr)).toContain("Keep `toString` and `not_a_field`.");
  });

  it("reads each clarification as a question and its answer", () => {
    const said = "### Clarifications\n\n- Q: Who pays? / A: Teams";
    expect(translateDocument(said, MESSAGES.fr)).toBe(
      "### Précisions\n\n- Q\u00a0: Who pays? / R\u00a0: Teams",
    );
    expect(translateDocument(said, MESSAGES.en)).toBe(said);
  });

  it("names the field a generated fact starts with, and leaves other facts alone", () => {
    const facts = "### Facts\n\n- clear_points: weekly plan\n- toString: kept\n- Budget: 15k";
    expect(translateDocument(facts, MESSAGES.en)).toBe(
      "### Facts\n\n- What is clear: weekly plan\n- toString: kept\n- Budget: 15k",
    );
    // French puts a non-breaking space before the colon of a label it writes, not of a fact said.
    expect(translateDocument(facts, MESSAGES.fr)).toContain(
      `- ${MESSAGES.fr.fields.clear_points}\u00a0: weekly plan\n- toString: kept\n- Budget: 15k`,
    );
  });

  it("translates the delivery plan", () => {
    const plan = `| Slice | Goal | Backlog |
| --- | --- | --- |
| slice-0 | Goal | A |

## Slice slice-0

### Owned domain

Cross-cutting foundation

### Integration scenarios

Given a user
When they book
Then it is saved`;
    expect(translateDocument(plan, MESSAGES.fr)).toBe(`| Lot | Objectif | Backlog |
| --- | --- | --- |
| slice-0 | Goal | A |

## Lot slice-0

### Domaine porté

Socle transverse

### Scénarios d'intégration

Étant donné a user
Quand they book
Alors it is saved`);
  });

  it("reads question lines without a generic reason nor Python lists", () => {
    const lines =
      "## Open Questions\n\n- Who buys? (blocking) | Options: Teams; Shops | Recommended: Teams\n- Which price?: Sets the margin. | Options: none | Recommended: none";
    expect(translateDocument(lines, MESSAGES.fr)).toBe(
      "## Questions ouvertes\n\n- Who buys? (bloquante) | Options\u00a0: Teams; Shops | Recommandé\u00a0: Teams\n- Which price?\u00a0: Sets the margin.",
    );
    const asked = { hideOptionsOf: ["Who buys?", "Which price?"] };
    expect(translateDocument(lines, MESSAGES.en, asked)).toBe(
      "## Open Questions\n\n- Who buys? (blocking)\n- Which price?: Sets the margin.",
    );
    // The questions panel shows the options: the French mark still reads in French.
    expect(translateDocument(lines, MESSAGES.fr, asked)).toContain("- Who buys? (bloquante)\n");
  });

  it("reads the gaps and the questions of one section", () => {
    const gaps =
      "# Open Questions and Uncertainties\n\n- Required field `clear_points` is still missing.\n* Who buys? (blocking) | Options: Teams; Shops | Recommended: Teams\n* Which goal? (blocking)";
    expect(translateDocument(gaps, MESSAGES.fr)).toBe(
      "# Questions ouvertes et incertitudes\n\n- Encore manquant\u00a0: Points clairs\n* Who buys? (bloquante) | Options\u00a0: Teams; Shops | Recommandé\u00a0: Teams\n* Which goal? (bloquante)",
    );
    const asked = { hideOptionsOf: ["Who buys?", "Which goal?"] };
    expect(translateDocument(gaps, MESSAGES.en, asked)).toBe(
      "# Open Questions and Uncertainties\n\n- Still missing: What is clear\n* Who buys? (blocking)\n* Which goal? (blocking)",
    );
    // An uncertainty may quote what looks like options: only a question line ends with them.
    const quoted =
      "## Open Questions and Uncertainties\n\n- Who buys? remains unclear: the CSV holds `sku | Options: raw`.\n- Pricing | Options: none | Recommended: none";
    expect(translateDocument(quoted, MESSAGES.en, asked)).toBe(quoted);
    expect(translateDocument(quoted, MESSAGES.fr, asked)).toContain(
      "- Who buys? remains unclear: the CSV holds `sku | Options: raw`.\n- Pricing | Options: none | Recommended: none",
    );
  });

  it("keeps the options of a question that only starts like a shown one", () => {
    const gaps =
      "## Open Questions and Uncertainties\n\n* Who approves? | Options: Board; CEO\n* Who approves? In which country? | Options: France; Spain";
    expect(translateDocument(gaps, MESSAGES.en, { hideOptionsOf: ["Who approves?"] })).toBe(
      "## Open Questions and Uncertainties\n\n* Who approves?\n* Who approves? In which country? | Options: France; Spain",
    );
  });

  it("hides the options of a shown question asked on several lines", () => {
    // The document writes each question on one line.
    const gaps =
      "## Open Questions and Uncertainties\n\n* Who reviews leads? On weekends? | Options: Support; Sales";
    expect(
      translateDocument(gaps, MESSAGES.en, {
        hideOptionsOf: ["Who reviews leads?\n  On weekends?"],
      }),
    ).toBe("## Open Questions and Uncertainties\n\n* Who reviews leads? On weekends?");
  });

  it("hides only the options that end a question line", () => {
    const gaps =
      "## Open Questions and Uncertainties\n\n* Which format?: The CSV reads `sku | Options: raw`, then more. | Options: CSV; JSON | Recommended: CSV";
    expect(translateDocument(gaps, MESSAGES.en, { hideOptionsOf: ["Which format?"] })).toBe(
      "## Open Questions and Uncertainties\n\n* Which format?: The CSV reads `sku | Options: raw`, then more.",
    );
  });

  it("leaves out the help options older versions listed and recommended", () => {
    const legacy =
      "## Open Questions\n\n- Who pays? (blocking) | Options: Ads; Suggest a few answers I can choose from; Ask me a simpler question about it | Recommended: Suggest a few answers I can choose from\n- Which goal? | Options: Propose-moi quelques réponses à choisir";
    expect(translateDocument(legacy, MESSAGES.en)).toBe(
      "## Open Questions\n\n- Who pays? (blocking) | Options: Ads\n- Which goal?",
    );
    // A reason on several lines put the options on its last line.
    const continued =
      "## Open Questions\n\n- Who pays? (blocking): It sets the scope.\nAnd the price. | Options: Ads; Ask me a simpler question about it | Recommended: Ask me a simpler question about it";
    expect(translateDocument(continued, MESSAGES.en)).toBe(
      "## Open Questions\n\n- Who pays? (blocking): It sets the scope.\nAnd the price. | Options: Ads",
    );
  });

  it("leaves the options of the current questions to the questions panel", () => {
    expect(translateDocument(DOCUMENT, MESSAGES.en, { hideOptionsOf: ["Who pays?"] })).toContain(
      "- Who pays? (blocking): It changes the scope.\n",
    );
  });

  it("opens no code block on a line of inline code between three backticks", () => {
    const markdown = "### Assumptions\n\n```deploy --dry-run```\n\n- Sales sign (to confirm)\n";
    expect(translateDocument(markdown, MESSAGES.fr)).toContain("- Sales sign (à confirmer)");
  });

  it("ends a code block opening a bullet where it closes", () => {
    const rendered =
      "### Facts\n\n- ```yaml\n  users_actors: support\n  ```\n\n### Stage Fields\n\n- pitch_summary: A quote tool\n\n### Readiness\n\n- 0/0 passed/total\n";
    const shown = translateDocument(rendered, MESSAGES.fr);
    expect(shown).toContain("- ```yaml\n  users_actors: support\n  ```");
    expect(shown).toContain("### Champs\n\n- Résumé du pitch\u00a0: A quote tool");
    expect(shown).toContain("### Contrôles");
    expect(readableDocument(rendered).record).toContain("### Readiness");
  });

  it("ends a code block left open in a bullet with the bullet", () => {
    const rendered =
      "### Facts\n\n- ```yaml\n  users_actors: support\n- Sales sign\n\n### Readiness\n\n- 0/0 passed/total\n";
    expect(translateDocument(rendered, MESSAGES.fr)).toContain("### Contrôles");
    expect(readableDocument(rendered).record).toContain("### Readiness");
  });

  it("names the parts of a structured item by their labels", () => {
    const rendered =
      "### Stage Fields\n\n- mvp_user_stories: statement: As a seller, I send a quote, definition_of_done: Sent, ears_criteria: WHEN a quote is sent THE SYSTEM SHALL log it\n";
    expect(translateDocument(rendered, MESSAGES.en)).toContain(
      "Statement: As a seller, I send a quote, Definition of done: Sent, EARS criteria: WHEN a quote is sent THE SYSTEM SHALL log it",
    );
    const french = translateDocument(rendered, MESSAGES.fr);
    expect(french).toContain(
      "Énoncé\u00a0: As a seller, I send a quote, Définition de terminé\u00a0: Sent",
    );
    expect(french).not.toContain("definition_of_done");
  });

  it("keeps an indented code block outside a list as code up to its closing fence", () => {
    const rendered =
      "## Stage 0 - Pitch\n\nSee:\n  ```markdown\n### Readiness\n  ```\n\n### Stage Fields\n\n- pitch_summary: A quote tool\n\n### Readiness\n\n- 0/0 passed/total\n";
    const shown = translateDocument(rendered, MESSAGES.fr);
    expect(shown).toContain("  ```markdown\n### Readiness\n  ```");
    expect(shown).toContain("### Champs");
    expect(readableDocument(rendered).body).toContain("  ```markdown\n### Readiness\n  ```");
  });

  it("names the parts of nested items and of the next lines of an item", () => {
    const slices =
      "### Stage Fields\n\n- slices: id: slice-0, goal: Walk, provided_contracts: id: quote-api, specification: POST /quotes, integration_scenarios: given: a quote, when: sent, then: logged\n";
    expect(translateDocument(slices, MESSAGES.en)).toContain(
      "ID: slice-0, Goal: Walk, Provided contracts: ID: quote-api, Specification: POST /quotes, Integration scenarios: Given: a quote, When: sent, Then: logged",
    );
    const stories =
      "### Stage Fields\n\n- mvp_user_stories: statement: As a seller,\n  I send a quote, objective: Win, definition_of_done: Sent\n";
    expect(translateDocument(stories, MESSAGES.fr)).toContain(
      "\n  I send a quote, Objectif\u00a0: Win, Définition de terminé\u00a0: Sent",
    );
  });
});

describe("the examples shared with the backend", () => {
  it.each(LOCALIZED)("matches the exports: $name", ({ markdown, en, fr }) => {
    expect(translateDocument(markdown, MESSAGES.en)).toBe(en);
    expect(translateDocument(markdown, MESSAGES.fr)).toBe(fr);
  });
});
