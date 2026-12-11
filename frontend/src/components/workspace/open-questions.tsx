import { useMessages } from "@/components/preferences/provider";
import type { OpenQuestionItem } from "@/lib/backend/types";
import { cn } from "@/lib/utils";

/**
 * Answer options of the open questions, under the assistant reply that asks them. The reply
 * already words each question and why it matters: this block only names it and offers its
 * options as buttons; the recommended one stands out.
 */
export function OpenQuestions({
  questions,
  disabled,
  queueing = false,
  onAnswer,
}: {
  questions: OpenQuestionItem[];
  disabled: boolean;
  /** A turn is running: answers wait and go together in the next turn. */
  queueing?: boolean;
  onAnswer: (question: OpenQuestionItem, option: string) => void;
}) {
  const t = useMessages().questions;
  const answerable = questions.filter((question) => (question.options ?? []).length > 0);
  if (answerable.length === 0) {
    return null;
  }
  return (
    <section aria-label={t.region} className="flex max-w-[75ch] flex-col gap-3 border-l-2 pl-3">
      {queueing ? <p className="text-xs text-muted-foreground">{t.queueing}</p> : null}
      <ul className="flex flex-col gap-3">
        {answerable.map((question, index) => (
          <li key={question.id ?? index} className="flex flex-col gap-1.5">
            <p className="text-[13px] text-pretty text-muted-foreground">{question.question}</p>
            <div className="flex flex-wrap gap-1.5">
              {(question.options ?? []).map((option) => {
                const recommended = option === question.recommended_option;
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
                    onClick={() => onAnswer(question, option)}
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
