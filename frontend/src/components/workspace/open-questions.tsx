import { useMessages } from "@/components/preferences/provider";
import type { OpenQuestionItem } from "@/lib/backend/types";
import { cn } from "@/lib/utils";

/** Questions that offer the same options, answered with one click. */
interface OptionGroup {
  questions: OpenQuestionItem[];
  options: string[];
  recommended: string | null;
}

/** Groups the questions by their options, in the order they are asked. */
export function groupByOptions(questions: OpenQuestionItem[]): OptionGroup[] {
  const groups = new Map<string, OptionGroup>();
  for (const question of questions) {
    const options = question.options ?? [];
    if (options.length === 0) continue;
    const recommended = question.recommended_option ?? null;
    const key = JSON.stringify([options, recommended]);
    const group = groups.get(key);
    if (group) {
      group.questions.push(question);
    } else {
      groups.set(key, { questions: [question], options, recommended });
    }
  }
  return [...groups.values()];
}

/** Text compared without Markdown marks, case or spacing differences. */
function plain(text: string): string {
  return text
    .replace(/[*_`>#]/g, "")
    .replace(/\s+/g, " ")
    .trim()
    .toLowerCase();
}

/** Whether the reply above already words every question of the list. */
export function askedIn(questions: OpenQuestionItem[], reply: string | null): boolean {
  const text = plain(reply ?? "");
  return text !== "" && questions.every((question) => text.includes(plain(question.question)));
}

/**
 * Answer options of the open questions, under the assistant reply that asks them. The reply
 * already words each question and why it matters: this block only names it and offers its
 * options as buttons; the recommended one stands out. Questions offering the same options
 * share one row of buttons, which answers all of them. When they all share it and the reply
 * already words them, the block does not repeat them.
 */
export function OpenQuestions({
  questions,
  reply = null,
  disabled,
  queueing = false,
  onAnswer,
}: {
  questions: OpenQuestionItem[];
  /** The assistant reply the questions sit under. */
  reply?: string | null;
  disabled: boolean;
  /** A turn is running: answers wait and go together in the next turn. */
  queueing?: boolean;
  onAnswer: (questions: OpenQuestionItem[], option: string) => void;
}) {
  const t = useMessages().questions;
  const groups = groupByOptions(questions);
  if (groups.length === 0) {
    return null;
  }
  // With several groups, each wording tells which buttons answer which question.
  const repeated = groups.length === 1 && askedIn(groups[0].questions, reply);
  return (
    <section aria-label={t.region} className="flex max-w-[75ch] flex-col gap-3 border-l-2 pl-3">
      {queueing ? <p className="text-xs text-muted-foreground">{t.queueing}</p> : null}
      <ul className="flex flex-col gap-3">
        {groups.map((group, groupIndex) => (
          <li
            key={group.questions.map((question) => question.id).join(" ") || groupIndex}
            className="flex flex-col gap-1.5"
          >
            {repeated ? (
              group.questions.length > 1 ? (
                <p className="text-xs font-medium">{t.together(group.questions.length)}</p>
              ) : null
            ) : group.questions.length === 1 ? (
              <p className="text-[13px] text-pretty text-muted-foreground">
                {group.questions[0].question}
              </p>
            ) : (
              <>
                <ul className="flex list-disc flex-col gap-0.5 pl-4 text-[13px] text-pretty text-muted-foreground">
                  {group.questions.map((question, index) => (
                    <li key={question.id ?? index}>{question.question}</li>
                  ))}
                </ul>
                <p className="text-xs font-medium">{t.together(group.questions.length)}</p>
              </>
            )}
            <div className="flex flex-wrap gap-1.5">
              {group.options.map((option) => {
                const recommended = option === group.recommended;
                return (
                  <button
                    key={option}
                    type="button"
                    // Options are model-written sentences: they wrap within the conversation.
                    className={cn(
                      // `relative` keeps the screen-reader-only "(recommended)" inside the scrolling log.
                      "relative min-h-9 max-w-full cursor-pointer rounded-md border bg-card px-3 py-1.5 text-left text-[13px] hover:border-primary disabled:pointer-events-none disabled:opacity-50",
                      recommended && "border-primary",
                    )}
                    disabled={disabled}
                    onClick={() => onAnswer(group.questions, option)}
                    data-recommended={recommended || undefined}
                  >
                    {recommended ? (
                      <span aria-hidden className="mr-1 text-star">
                        ★
                      </span>
                    ) : null}
                    {option}
                    {recommended ? <span className="sr-only"> ({t.recommended})</span> : null}
                  </button>
                );
              })}
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}
