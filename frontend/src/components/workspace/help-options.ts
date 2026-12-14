import { STAGE_FIELDS } from "@/lib/backend/generated/stage-fields";
import { VOCABULARY } from "@/lib/backend/generated/vocabulary";
import type { HelpOption, Language } from "@/lib/backend/types";

/** The exact options the server recognises, including those stored in past turns. */
export const HELP_OPTIONS = new Map<string, HelpOption["kind"]>(
  Object.entries(VOCABULARY.help_options),
);

const FIELD_LABELS = new Map(
  Object.values(STAGE_FIELDS).flatMap((fields) => fields.map(({ name, label }) => [name, label])),
) as ReadonlyMap<string, string>;

/** Readable label of a stage field in the session language. */
export function sessionFieldLabel(field: string, language: Language): string {
  const labels: Readonly<Record<string, string>> = VOCABULARY.fields[language];
  return labels[field] ?? FIELD_LABELS.get(field) ?? field;
}

export function helpLabel(kind: HelpOption["kind"], language: Language, about?: string): string {
  const labels = VOCABULARY.question_help[language];
  return about ? `${labels[kind]}${labels.separator}${about}` : labels[kind];
}

/**
 * The line a help request writes in the conversation, as the server writes it (`answers_text`):
 * the option, then the question it is about, by its field when it has one. The caller leaves the
 * field out when another help request of the turn shares it.
 */
export function helpLine(
  option: string,
  about: { field?: string | null; question: string },
): string {
  return `${option}: ${about.field || about.question.split(/\s+/).filter(Boolean).join(" ")}`;
}
