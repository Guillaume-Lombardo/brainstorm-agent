import { useState } from "react";

import { usePreferences } from "@/components/preferences/provider";
import type { Language, OpenQuestionItem } from "@/lib/backend/types";
import { MESSAGES } from "@/lib/i18n";
import { cn } from "@/lib/utils";

import { helpLabel, sessionFieldLabel } from "./help-options";

/** Questions that offer the same answers, answered with one click. */
interface OptionGroup {
  questions: OpenQuestionItem[];
  options: string[];
  recommended: string | null;
}

/** The answers a question offers, without the help it also offers. */
function answerOptions(question: OpenQuestionItem): string[] {
  const help = new Set((question.help_options ?? []).map((item) => item.option));
  return (question.options ?? []).filter((option) => !help.has(option));
}

/** Groups the questions by the answers they offer, in the order they are asked. */
export function groupByOptions(questions: OpenQuestionItem[]): OptionGroup[] {
  const groups = new Map<string, OptionGroup>();
  for (const question of questions) {
    const options = answerOptions(question);
    if (options.length === 0) continue;
    const recommended = question.recommended_option ?? null;
    const individual =
      question.risk_ref ||
      question.risk_choice ||
      (question.unknown && question.field === "risks_by_category");
    const key = JSON.stringify([options, recommended, individual ? question.id : null]);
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

/** Shared choices answer their group. Help and unknown answers always name one question. */
type OnAnswer = (questions: OpenQuestionItem[], option: string | null) => void;

export function OpenQuestions({
  questions,
  chatQuestions = questions,
  reply = null,
  disabled,
  queueing = false,
  onAnswer,
}: {
  questions: OpenQuestionItem[];
  /** Includes pending questions so the numbers in the reply stay valid while answers queue. */
  chatQuestions?: OpenQuestionItem[];
  /** The assistant reply the questions sit under. */
  reply?: string | null;
  disabled: boolean;
  /** A turn is running: answers wait and go together in the next turn. */
  queueing?: boolean;
  onAnswer: OnAnswer;
}) {
  const { locale: language } = usePreferences();
  const t = MESSAGES[language].questions;
  const groups = groupByOptions(questions);
  const grouped = new Set(groups.flatMap((group) => group.questions));
  const separate = questions.filter((question) => !grouped.has(question));
  if (!questions.length) return null;
  const text = plain(reply ?? "");
  const position = (question: OpenQuestionItem) => text.indexOf(plain(question.question));
  const asked = chatQuestions
    .filter((question) => position(question) >= 0)
    .sort((left, right) => position(left) - position(right));
  const label = (question: OpenQuestionItem) =>
    question.field &&
    chatQuestions.every((other) => other === question || other.field !== question.field)
      ? sessionFieldLabel(question.field, language)
      : question.question;
  function reference(question: OpenQuestionItem) {
    const index = asked.indexOf(question);
    if (index < 0) return question.question;
    const name = label(question);
    // When the field is shared, use the order in the reply rather than repeating the wording.
    return name === question.question ? t.number(index + 1) : name;
  }
  function individualActions(items: OpenQuestionItem[]) {
    return (
      <ul className="flex flex-col gap-1.5">
        {items.map((question, index) => (
          <li
            key={question.id ?? index}
            role="group"
            aria-label={label(question)}
            className="flex flex-wrap items-center gap-x-2 gap-y-1"
          >
            <QuestionLabel question={question} label={reference(question)} />
            <QuestionActions
              question={question}
              language={language}
              name={label(question)}
              disabled={disabled}
              onAnswer={onAnswer}
            />
          </li>
        ))}
      </ul>
    );
  }

  return (
    <section aria-label={t.region} className="flex max-w-[75ch] flex-col gap-3 border-l-2 pl-3">
      {queueing ? <p className="text-xs text-muted-foreground">{t.queueing}</p> : null}
      {groups.length > 0 ? (
        <ul className="flex flex-col gap-3">
          {groups.map((group, groupIndex) => (
            <li
              key={group.questions.map((question) => question.id).join(" ") || groupIndex}
              className="flex flex-col gap-1.5"
            >
              {group.questions.length === 1 ? (
                !asked.includes(group.questions[0]) || chatQuestions.length > 1 ? (
                  <p className="text-[13px] text-pretty text-muted-foreground">
                    {reference(group.questions[0])}
                  </p>
                ) : null
              ) : (
                <>
                  {individualActions(group.questions)}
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
              {group.questions.length === 1 ? (
                <QuestionActions
                  question={group.questions[0]}
                  language={language}
                  name={label(group.questions[0])}
                  disabled={disabled}
                  onAnswer={onAnswer}
                />
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}
      {separate.length > 0 ? (
        <div className="flex flex-col gap-1.5">
          {separate.some((question) => question.help_options?.length) ? (
            <p className="text-xs text-muted-foreground">{t.help.title}</p>
          ) : null}
          {individualActions(separate)}
        </div>
      ) : null}
    </section>
  );
}

/**
 * A help row names its question by a short label, which opens the full wording: a tooltip
 * alone is out of reach by touch or keyboard.
 */
function QuestionLabel({ question, label }: { question: OpenQuestionItem; label: string }) {
  const [open, setOpen] = useState(false);
  if (label === question.question) {
    return <span className="min-w-0 text-[13px] text-pretty">{label}</span>;
  }
  return (
    <span className="min-w-0 text-[13px] text-pretty">
      <button
        type="button"
        aria-expanded={open}
        className="cursor-pointer underline decoration-dotted underline-offset-2"
        onClick={() => setOpen((value) => !value)}
      >
        {label}
      </button>
      {open ? <span className="block text-muted-foreground">{question.question}</span> : null}
    </span>
  );
}

/** Only an offered option supplies a value. Unknowns stay open. */
function QuestionActions({
  question,
  language,
  name,
  disabled,
  onAnswer,
}: {
  question: OpenQuestionItem;
  language: Language;
  /** Names the question, so each button tells which one it helps with. */
  name: string;
  disabled: boolean;
  onAnswer: OnAnswer;
}) {
  const help = question.help_options ?? [];
  const t = MESSAGES[language].questions;
  return (
    <span className="flex flex-wrap items-center gap-1.5">
      {help.map((item) => (
        <button
          key={item.kind}
          type="button"
          className="min-h-8 cursor-pointer rounded-md border border-dashed px-2 py-1 text-xs text-muted-foreground hover:border-primary hover:text-foreground disabled:pointer-events-none disabled:opacity-50"
          disabled={disabled}
          aria-label={helpLabel(item.kind, language, name)}
          // The server recognises the help by the option text it offered.
          onClick={() => onAnswer([question], item.option)}
        >
          {helpLabel(item.kind, language)}
        </button>
      ))}
      {question.unknown ? (
        <span className="text-xs text-warn">
          {question.blocking ? t.requiredUnknown : t.stillUnknown}
        </span>
      ) : question.id ? (
        <button
          type="button"
          className="min-h-8 cursor-pointer rounded-md px-2 py-1 text-xs text-muted-foreground underline underline-offset-2 hover:text-foreground disabled:pointer-events-none disabled:opacity-50"
          disabled={disabled}
          aria-label={`${t.unknown} — ${name}`}
          onClick={() => onAnswer([question], null)}
        >
          {t.unknown}
        </button>
      ) : null}
    </span>
  );
}
