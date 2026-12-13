import { useState } from "react";

import { useMessages } from "@/components/preferences/provider";
import type { HelpOption, OpenQuestionItem } from "@/lib/backend/types";
import { cn } from "@/lib/utils";

import { fieldLabel } from "./markdown-sections";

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
 * answers as buttons; the recommended one stands out. Questions offering the same answers
 * share one row of buttons, which answers all of them. When they all share it and the reply
 * already words them, the block does not repeat them.
 *
 * Help (candidate answers, a simpler wording) answers nothing: it is offered apart, one
 * question at a time, never recommended and never shared by several questions.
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
  const messages = useMessages();
  const t = messages.questions;
  const groups = groupByOptions(questions);
  // A question answered on its own offers its help under its answers; the others, apart.
  const alone = new Set(
    groups.flatMap((group) => (group.questions.length === 1 ? group.questions : [])),
  );
  const helped = questions.filter(
    (question) => (question.help_options ?? []).length > 0 && !alone.has(question),
  );
  if (groups.length === 0 && helped.length === 0) {
    return null;
  }
  // With several groups, each wording tells which buttons answer which question.
  const repeated = groups.length === 1 && askedIn(groups[0].questions, reply);
  // A question is named by its field, shorter than its wording, the same way wherever it is
  // shown, unless another question asks about the same field.
  const label = (question: OpenQuestionItem) =>
    question.field &&
    questions.every((other) => other === question || other.field !== question.field)
      ? fieldLabel(question.field, messages)
      : question.question;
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
              {group.questions.length === 1 ? (
                <HelpButtons
                  question={group.questions[0]}
                  name={label(group.questions[0])}
                  disabled={disabled}
                  onAnswer={onAnswer}
                />
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}
      {helped.length > 0 ? (
        <div className="flex flex-col gap-1.5">
          <p className="text-xs text-muted-foreground">{t.help.title}</p>
          <ul className="flex flex-col gap-1.5">
            {helped.map((question, index) => (
              <li
                key={question.id ?? index}
                role="group"
                aria-label={label(question)}
                className="flex flex-wrap items-center gap-x-2 gap-y-1"
              >
                <QuestionLabel question={question} label={label(question)} />
                <HelpButtons
                  question={question}
                  name={label(question)}
                  disabled={disabled}
                  onAnswer={onAnswer}
                />
              </li>
            ))}
          </ul>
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

/** The help a question offers, quieter than its answers: it answers nothing. */
function HelpButtons({
  question,
  name,
  disabled,
  onAnswer,
}: {
  question: OpenQuestionItem;
  /** Names the question, so each button tells which one it helps with. */
  name: string;
  disabled: boolean;
  onAnswer: (questions: OpenQuestionItem[], option: string) => void;
}) {
  const t = useMessages().questions;
  // On phones the two help actions wait behind one button, so the answers keep the room.
  const [open, setOpen] = useState(false);
  const help = question.help_options ?? [];
  if (help.length === 0) return null;
  const quiet =
    "min-h-8 cursor-pointer rounded-md border border-dashed px-2 py-1 text-xs text-muted-foreground hover:border-primary hover:text-foreground disabled:pointer-events-none disabled:opacity-50";
  return (
    <span className="flex flex-wrap gap-1.5">
      <button
        type="button"
        // Open, it reads as pressed, so the actions below are known to come from it.
        className={cn(
          quiet,
          "aria-expanded:border-solid aria-expanded:border-primary aria-expanded:bg-accent aria-expanded:text-foreground sm:hidden",
        )}
        disabled={disabled}
        aria-expanded={open}
        aria-label={`${t.helpMenu}: ${name}`}
        onClick={() => setOpen((value) => !value)}
      >
        {t.helpMenu}
      </button>
      <span
        data-testid="help-actions"
        className={cn("flex-wrap gap-1.5", open ? "flex" : "hidden sm:flex")}
      >
        {help.map((item: HelpOption) => (
          <button
            key={item.kind}
            type="button"
            className={quiet}
            disabled={disabled}
            aria-label={`${t.help[item.kind]}: ${name}`}
            // The server recognises the help by the option text it offered.
            onClick={() => onAnswer([question], item.option)}
          >
            {t.help[item.kind]}
          </button>
        ))}
      </span>
    </span>
  );
}
