import { STAGE_FIELDS } from "@/lib/backend/generated/stage-fields";

import { en, type Messages } from "./en";
import { fr } from "./fr";
import type { Locale } from "./locale";

export type { Messages };

export const MESSAGES: Record<Locale, Messages> = { en, fr };

/**
 * Translates a text the server wrote in English; unknown texts are shown as received.
 * A text with details after a colon ("Unresolved contradictions: …") keeps them as they are.
 */
export function serverText(text: string, messages: Messages): string {
  const { server } = messages;
  if (Object.hasOwn(server, text)) {
    return server[text];
  }
  // A passed check that lists nothing ends with its colon.
  if (text.endsWith(":") && Object.hasOwn(server, text.slice(0, -1))) {
    return `${server[text.slice(0, -1)]}\u00a0:`;
  }
  const label = text.slice(0, Math.max(0, text.indexOf(": ")));
  return Object.hasOwn(server, label)
    ? `${server[label]}\u00a0: ${text.slice(label.length + 2)}`
    : text;
}

const FIELD_LABELS = new Map(
  Object.values(STAGE_FIELDS).flatMap((fields) => fields.map(({ name, label }) => [name, label])),
) as ReadonlyMap<string, string>;

/** Readable label of a stage field in the interface language. */
export function fieldLabel(name: string, messages: Messages): string {
  return messages.fields[name] ?? FIELD_LABELS.get(name) ?? name;
}
