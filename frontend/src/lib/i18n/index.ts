import type { ReadinessItem } from "@/lib/backend/types";

import { en, type Messages } from "./en";
import { fr } from "./fr";
import type { Locale } from "./locale";

export type { Messages };

export const MESSAGES: Record<Locale, Messages> = { en, fr };

/** Localize a non-field check. Older servers and unknown codes keep their fallback text. */
export function checkText(check: ReadinessItem, messages: Messages): string {
  const { code, detail, message } = check;
  if (!code || !Object.hasOwn(messages.checkLabels, code)) return message;
  const label = messages.checkLabels[code];
  return detail ? `${label}${messages.detailSeparator}${detail}` : label;
}

/** Translate known server errors and preserve unknown messages. */
export function serverText(text: string, messages: Messages): string {
  const { server } = messages;
  if (Object.hasOwn(server, text)) return server[text];
  const label = text.slice(0, Math.max(0, text.indexOf(": ")));
  return Object.hasOwn(server, label)
    ? `${server[label]}${messages.detailSeparator}${text.slice(label.length + 2)}`
    : text;
}
