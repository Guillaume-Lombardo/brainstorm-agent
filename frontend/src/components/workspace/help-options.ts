import type { HelpOption } from "@/lib/backend/types";

/** The help options the server offers, in each language, by the help they ask for (`HELP_KINDS`). */
export const HELP_OPTIONS: ReadonlyMap<string, HelpOption["kind"]> = new Map([
  ["Suggest a few answers I can choose from", "suggest"],
  ["Ask me a simpler question about it", "simpler"],
  ["Propose-moi quelques réponses à choisir", "suggest"],
  ["Pose-moi une question plus simple à ce sujet", "simpler"],
]);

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
