import type { Language } from "@/lib/backend/types";
import { MESSAGES } from "@/lib/i18n";

import { HELP_OPTIONS, helpLabel, sessionFieldLabel } from "./help-options";

/**
 * A user message as the conversation shows it. A help request is stored as its option and the
 * field it is about (`helpLine`): it shows the short help label and the field's label instead.
 */
export function shownUserText(content: string, language: Language): string {
  return content
    .split("\n")
    .map((line) => {
      const bare = HELP_OPTIONS.get(line.trim());
      if (bare) {
        return helpLabel(bare, language);
      }
      const { questions, detailSeparator } = MESSAGES[language];
      if (line.startsWith(`${questions.unknown}: `)) {
        const about = line.slice(questions.unknown.length + 2);
        return `${questions.unknown}${detailSeparator}${sessionFieldLabel(about, language)}`;
      }
      for (const [option, kind] of HELP_OPTIONS) {
        if (line.startsWith(`${option}: `)) {
          const about = line.slice(option.length + 2);
          const name = /^\w+$/.test(about) ? sessionFieldLabel(about, language) : about;
          return helpLabel(kind, language, name);
        }
      }
      return line;
    })
    .join("\n");
}
