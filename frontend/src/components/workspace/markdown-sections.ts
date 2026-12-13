import { STAGE_FIELDS } from "@/lib/backend/generated/stage-fields";
import { VOCABULARY } from "@/lib/backend/generated/vocabulary";
import { STAGES, type CoverageStatus, type Stage } from "@/lib/backend/types";
import { serverText, type Messages } from "@/lib/i18n";

import { HELP_OPTIONS } from "./help-options";
import { fenced, guardCode, NO_FENCE, restoreCode } from "./inline-code";

export interface MarkdownSection {
  /** `null` for the text under a `#` heading, before its first `##` heading. */
  heading: string | null;
  markdown: string;
}

interface Line {
  text: string;
  /** Inside a fenced code block, where nothing is a heading or a list item. */
  code: boolean;
}

function markdownLines(markdown: string): Line[] {
  let fence = NO_FENCE;
  return markdown.split("\n").map((text) => {
    const [next, code] = fenced(text, fence);
    fence = next;
    return { text, code };
  });
}

/** Split a stage document on its headings so its `##` sections can be commented. */
export function splitSections(markdown: string): MarkdownSection[] {
  const sections: MarkdownSection[] = [];
  let current: MarkdownSection = { heading: null, markdown: "" };
  for (const { text, code } of markdownLines(markdown)) {
    const match = code ? null : /^##?\s+(.+?)\s*$/.exec(text);
    if (match) {
      if (current.heading !== null || current.markdown.trim()) {
        sections.push(current);
      }
      current = { heading: text.startsWith("##") ? match[1] : null, markdown: "" };
    }
    current.markdown += `${text}\n`;
  }
  if (current.heading !== null || current.markdown.trim()) {
    sections.push(current);
  }
  return sections;
}

/** Parts repeating the questions the document already lists. */
const REPEATED = new Set(["# Questions to Continue", "### Open Questions"]);
/** Parts recording how the stage was assessed, folded under the document. */
const RECORD = new Set(["### Stage Fields", "### Readiness", "### Transition Decision"]);

/** The decision repeats the checks listed above it. */
const REPEATED_REASON = /^- Reason: /;

/** Stage document as read on screen: no repeated nor empty part. Exports keep everything. */
export function readableDocument(markdown: string): { body: string; record: string } {
  const parts: { heading: string; level: number; lines: string[] }[] = [];
  let part = { heading: "", level: 0, lines: [] as string[] };
  for (const { text, code } of markdownLines(markdown)) {
    const level = code ? undefined : /^(#{1,6})\s/.exec(text)?.[1].length;
    if (level) {
      parts.push(part);
      part = { heading: text.trim(), level, lines: [] };
    }
    if (part.heading !== "### Transition Decision" || !REPEATED_REASON.test(text)) {
      part.lines.push(text);
    }
  }
  parts.push(part);

  const body: typeof parts = [];
  const record: typeof parts = [];
  let target: typeof parts | null = body;
  let until = Infinity;
  for (const current of parts) {
    if (current.level <= until) {
      const moved = REPEATED.has(current.heading) || RECORD.has(current.heading);
      until = moved ? current.level : Infinity;
      target = !moved ? body : RECORD.has(current.heading) ? record : null;
    }
    target?.push(current);
  }
  return { body: joinFilled(body), record: joinFilled(record) };
}

/** What may follow the question on its line: its mark, its reason or its options. */
const QUESTION_END = /^(?:$| \(blocking\)|: | \| )/;

/** A question as the document writes it: its lines joined with spaces. */
function oneLine(text: string): string {
  return text
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean)
    .join(" ");
}

/** The rest of a question line without the options that end it: its reason may quote some. */
function withoutOptions(rest: string): string {
  const options = rest.lastIndexOf(" | Options: ");
  const end = options >= 0 ? options : rest.lastIndexOf(" | Recommended: ");
  return end >= 0 ? rest.slice(0, end) : rest;
}

/** Options asking for help that versions older than the questions panel listed as answers. */

/** A question line without the help options older versions listed and recommended. */
function withoutLegacyHelp(text: string): string {
  let line = text;
  const recommended = line.lastIndexOf(" | Recommended: ");
  if (recommended >= 0 && HELP_OPTIONS.has(line.slice(recommended + 16).trim())) {
    line = line.slice(0, recommended);
  }
  const start = line.lastIndexOf(" | Options: ");
  if (start < 0) {
    return line;
  }
  const after = line.indexOf(" | Recommended: ", start);
  const end = after >= 0 ? after : line.length;
  const kept = line
    .slice(start + 12, end)
    .split("; ")
    .filter((option) => !HELP_OPTIONS.has(option.trim()));
  return (
    line.slice(0, start) + (kept.length ? ` | Options: ${kept.join("; ")}` : "") + line.slice(end)
  );
}

/** Parts whose only content says they are empty. */
const EMPTY_WHEN_NONE = new Set(["## Open Questions"]);

function joinFilled(parts: { heading: string; level: number; lines: string[] }[]): string {
  // From the end: a heading stays when it has content or a part under it stays.
  const kept = new Array<boolean>(parts.length).fill(false);
  for (let index = parts.length - 1; index >= 0; index--) {
    const { heading, level, lines } = parts[index];
    const content = lines.slice(level ? 1 : 0).filter((line) => line.trim());
    const empty =
      content.length === 0 ||
      (EMPTY_WHEN_NONE.has(heading) && content.every((line) => line.trim() === "- None."));
    let under = false;
    for (let next = index + 1; next < parts.length && parts[next].level > level; next++) {
      under ||= kept[next];
    }
    kept[index] = !empty || under;
  }
  return parts
    .filter((_, index) => kept[index])
    .flatMap(({ lines }) => lines)
    .join("\n");
}

/** Stage headings of the backend template, in workflow order. */
const STAGE_HEADINGS = [
  "Stage 0 - Initial Pitch",
  "Stage 1 - Problem Framing and 5W1H",
  "Stage 2 - User Story Mapping",
  "Stage 3 - Event Storming",
  "Stage 4 - Impact Mapping",
  "Stage 5 - Risk Storming and Pre-mortem",
  "Stage 6 - Backlog Synthesis",
  "Stage 7 - Delivery Slicing",
];

export function headingStage(heading: string | null): Stage | undefined {
  return heading === null ? undefined : STAGES[STAGE_HEADINGS.indexOf(heading)];
}

const FIELD_LABELS = new Map(
  Object.values(STAGE_FIELDS).flatMap((fields) => fields.map(({ name, label }) => [name, label])),
) as ReadonlyMap<string, string>;

/** Fields the renderer writes `yes` or `no`. */
const BOOLEAN_FIELDS: ReadonlySet<string> = new Set(
  Object.values(STAGE_FIELDS).flatMap((fields) =>
    fields.filter(({ kind }) => kind === "boolean").map(({ name }) => name),
  ),
);

/**
 * Fields listing structured items, with the parts their items may have: the renderer writes each
 * `name: value`. A part opens the value or a line of it, or follows a separator the renderer
 * writes: `, ` between parts, `; ` between items, `: ` before the first part of a nested item.
 * The backend lists them longest first, so `ears_criteria` is not read as `ears`.
 */
// A part's label is followed by its text, or ends its line when its code block starts below.
const ITEM_PARTS: ReadonlyMap<string, RegExp> = new Map(
  Object.entries(VOCABULARY.item_keys).map(([name, keys]) => [
    name,
    new RegExp(`(?:^|(?<=, )|(?<=; )|(?<=: ))(${keys.join("|")}):( |$)`, "g"),
  ]),
);

/**
 * Names the parts of the structured items a field value, or one of its lines, lists. Only the
 * parts the field's items may have are labels: another `word:` is what the user wrote.
 */
function itemParts(value: string, field: string, messages: Messages): string {
  const part = ITEM_PARTS.get(field);
  // Only spaces indent it, as the backend reads it: a no-break space is the user's text.
  const text = value.replace(/^ +/, "");
  return part
    ? value.slice(0, value.length - text.length) +
        text.replace(
          part,
          (_, name: string, after: string) =>
            `${messages.document.itemFields[name] ?? name}${messages.document.colon}${after}`,
        )
    : value;
}

/** Readable label of a stage field, in the interface language when it has one. */
export function fieldLabel(name: string, messages: Messages): string {
  return messages.fields[name] ?? FIELD_LABELS.get(name) ?? name;
}

/** A check of the backend rules, in the interface language. */
function checkText(message: string, messages: Messages): string {
  const field = /^Required field (\w+): (clear|partial|missing)(.*)$/.exec(message);
  return field
    ? `${fieldLabel(field[1], messages)} (${messages.stageDetails.coverage[field[2] as CoverageStatus]})${field[3]}`
    : serverText(message, messages);
}

/** What a passed check says: an older document wrote it with its failure message. */
function passedCheck(message: string): string {
  const passed: Record<string, string> = VOCABULARY.legacy_passed_checks;
  const written = message.trimEnd();
  return Object.hasOwn(passed, written) ? passed[written] : message;
}

/** A list item of the assessment parts, in the interface language. */
function assessmentText(section: string, text: string, messages: Messages): string {
  if (section === "Facts") {
    // A fact the analysis built from a field starts with its name; other facts were said.
    return text.replace(/^(\w+): /, (whole, name: string) =>
      Object.hasOwn(messages.fields, name)
        ? `${messages.fields[name]}${messages.document.colon} `
        : whole,
    );
  }
  if (section === "Open Questions and Uncertainties") {
    const missing = /^Required field `(\w+)` is still missing\.$/.exec(text);
    return missing ? messages.document.stillMissing(fieldLabel(missing[1], messages)) : text;
  }
  if (section === "Stage Fields") {
    // A field name is followed by its value, or ends its line when its value starts below.
    const field = /^(\w+):( |$)(.*)$/.exec(text);
    if (!field) {
      return text;
    }
    const [, name, gap, value] = field;
    // Only a yes or no field is written `yes` or `no` by the renderer: a text keeps what was said.
    const shown = ITEM_PARTS.has(name)
      ? itemParts(value, name, messages)
      : BOOLEAN_FIELDS.has(name) && Object.hasOwn(messages.document.yesNo, value)
        ? messages.document.yesNo[value]
        : value;
    return `${fieldLabel(name, messages)}${messages.document.colon}${gap}${shown}`;
  }
  if (section === "Readiness") {
    const check = /^(\[[ x]\]) [\w:.-]+: (.+)$/.exec(text);
    const coverage = /^(\w+): (clear|partial|missing)$/.exec(text);
    return check
      ? `${check[1]} ${checkText(check[1] === "[x]" ? passedCheck(check[2]) : check[2], messages)}`
      : coverage
        ? `${fieldLabel(coverage[1], messages)} (${messages.stageDetails.coverage[coverage[2] as CoverageStatus]})`
        : text;
  }
  return text;
}

/**
 * Whether a line is one of the stage's questions: a `* ` bullet since the questions share their
 * section with the gaps, any bullet of the section that held only questions before.
 */
function isQuestionLine(marker: string, section: string): boolean {
  return marker === "* "
    ? section === "Open Questions and Uncertainties" || section === "Open Questions"
    : marker === "- " && section === "Open Questions";
}

/** Translates what the template wrote; what the user or the model wrote stays as it is. */
export function translateDocument(
  markdown: string,
  messages: Messages,
  /** Questions whose options the questions panel shows: their lines leave the options out. */
  { hideOptionsOf = [] as string[] } = {},
): string {
  const words = messages.document;
  let section = "";
  // The field listing structured items whose lines are read, if any.
  let items: string | null = null;
  // Code quoted in the document stays as written, whatever the rules rewrite around it.
  const translated = markdownLines(guardCode(markdown))
    .map(({ text: line, code }) => {
      const match = code ? null : /^(#{1,6}\s+|- |\* |\| |)(.+?)(\s*)$/.exec(line);
      if (!match) {
        return line;
      }
      const [, marker, , end] = match;
      let text = match[2];
      if (marker) {
        const field = /^(\w+):( |$)/.exec(text);
        items =
          section === "Stage Fields" && field !== null && ITEM_PARTS.has(field[1])
            ? field[1]
            : null;
      } else if (items !== null && text.startsWith("  ")) {
        // The next lines of an item's text, indented under its bullet, may hold its parts.
        text = itemParts(text, items, messages);
      }
      if (marker.startsWith("#")) {
        section = text;
      }
      if (marker && Object.hasOwn(words.lines, text)) {
        return marker + words.lines[text] + end;
      }
      const stage = marker.startsWith("#") ? headingStage(text) : undefined;
      if (stage !== undefined) {
        return `${marker}${words.stage}${STAGES.indexOf(stage)} - ${messages.stages[stage]}${end}`;
      }
      if (marker.startsWith("#")) {
        return marker + text.replace(/^Slice (?=\S+$)/, words.slice) + end;
      }
      // Only a question line ends with options: an uncertainty may quote ` | Options: ` itself.
      const questionLine = isQuestionLine(marker, section);
      const rules =
        Object.hasOwn(words.sections, section) &&
        (questionLine || section !== "Open Questions and Uncertainties")
          ? words.sections[section]
          : [];
      // The options of the current questions are in the questions panel.
      const question = questionLine
        ? hideOptionsOf
            .map((asked) => guardCode(oneLine(asked)))
            .find((asked) => text.startsWith(asked) && QUESTION_END.test(text.slice(asked.length)))
        : undefined;
      // Older versions put the options of a reason on several lines on its last line.
      const answers =
        questionLine || (marker === "" && section === "Open Questions")
          ? withoutLegacyHelp(text)
          : text;
      const body =
        question === undefined
          ? answers
          : question + withoutOptions(answers.slice(question.length));
      // The generator writes its labels on list items: a value's own lines stay as written.
      const shown = marker === "- " ? assessmentText(section, body, messages) : body;
      return (
        marker +
        rules.reduce(
          (result, [source, word]) =>
            typeof word === "string" ? result.replace(source, word) : result.replace(source, word),
          shown,
        ) +
        end
      );
    })
    .join("\n");
  return restoreCode(translated);
}
