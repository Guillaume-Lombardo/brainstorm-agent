import type { Messages } from "@/lib/i18n";

import { HELP_OPTIONS } from "./help-options";
import { fieldLabel } from "./markdown-sections";

/**
 * A user message as the conversation shows it. A help request is stored as its option and the
 * field it is about (`helpLine`): it shows the short help label and the field's label instead.
 */
export function shownUserText(content: string, messages: Messages): string {
  return content
    .split("\n")
    .map((line) => {
      const bare = HELP_OPTIONS.get(line.trim());
      if (bare) {
        return messages.questions.help[bare];
      }
      for (const [option, kind] of HELP_OPTIONS) {
        if (line.startsWith(`${option}: `)) {
          const about = line.slice(option.length + 2);
          const name = /^\w+$/.test(about) ? fieldLabel(about, messages) : about;
          return messages.questions.helpAbout(messages.questions.help[kind], name);
        }
      }
      return line;
    })
    .join("\n");
}
