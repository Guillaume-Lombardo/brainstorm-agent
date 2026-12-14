import { useCallback, useRef, useState } from "react";

import { MESSAGES } from "@/lib/i18n";
import type {
  Language,
  OpenQuestionItem,
  QuestionAnswer,
  SessionOverview,
  Stage,
} from "@/lib/backend/types";

import { HELP_OPTIONS, helpLine } from "./help-options";

/** A message written while a turn runs, sent with the others once that turn ends. */
export interface QueuedMessage {
  id: string;
  /** What the queue shows: the typed text, or the question and the option chosen for it. */
  content: string;
  /** Option chosen for an open question, when it comes from the questions panel. */
  answer?: QuestionAnswer;
  /** Its turn did not end normally: it only leaves when the user sends or removes it. */
  held?: boolean;
  /** Stage shown when the typed text was started: it only leaves by itself for that stage. */
  stage?: Stage;
}

/** Display text stays separate from the typed payload sent to the server. */
export function queuedAnswerText(answer: QuestionAnswer, language: Language): string {
  return [answer.question, answer.unknown ? MESSAGES[language].questions.unknown : answer.option]
    .filter(Boolean)
    .join("\n");
}

/** What one turn sends: the typed text and the options chosen. */
export interface TurnMessage {
  message: string;
  answers: QuestionAnswer[];
}

/** One turn for the whole queue: it carries every typed text and every chosen option. */
export function mergeQueue(queue: QueuedMessage[]): TurnMessage {
  return {
    message: queue
      .filter((item) => !item.answer)
      .map((item) => item.content)
      .join("\n\n"),
    answers: queuedAnswers(queue),
  };
}

/** Structured answers in the queue, with their original stage and wording. */
export function queuedAnswers(queue: QueuedMessage[]): QuestionAnswer[] {
  return queue.flatMap((item) => item.answer ?? []);
}

/**
 * The user message a turn shows, as the backend stores it: the typed text, then one line per
 * option chosen, with the number of questions it answers, and one per help request with the
 * question it is about. The questions are in the reply above.
 */
export function shownMessage(
  { message, answers }: TurnMessage,
  shared: ReadonlySet<string> = new Set(),
  language: Language = "en",
): string {
  // The backend keeps the last answer chosen for each question, in the order last chosen.
  const last = new Map<string, QuestionAnswer>();
  for (const answer of answers) {
    last.delete(answer.question_id);
    last.set(answer.question_id, answer);
  }
  const chosen = [...last.values()];
  const namesQuestion = (answer: QuestionAnswer) =>
    answer.unknown || HELP_OPTIONS.has(answer.option?.trim() ?? "");
  const helped = new Map<string, number>();
  for (const { field } of chosen.filter(namesQuestion)) {
    if (field) helped.set(field, (helped.get(field) ?? 0) + 1);
  }
  // Each help request has its own line; options are counted.
  const counts = new Map<string, { line: string; count: number }>();
  chosen.forEach((answer, index) => {
    const option = answer.unknown
      ? MESSAGES[language].questions.unknown
      : (answer.option?.trim() ?? "");
    if (!namesQuestion(answer)) {
      const seen = counts.get(option);
      counts.set(option, { line: option, count: (seen?.count ?? 0) + 1 });
      return;
    }
    // A field shared by two help requests, or by open questions, names neither: use the wording.
    const field = answer.field ?? "";
    const named = Boolean(field) && ((helped.get(field) ?? 0) > 1 || shared.has(field));
    const line = helpLine(option, { question: answer.question ?? "", field: named ? null : field });
    counts.set(`${index}\u0000${line}`, { line, count: 1 });
  });
  const lines = [...counts.values()].map(({ line, count }) =>
    count === 1 ? line : `${line} (${count} questions)`,
  );
  return [message.trim(), lines.join("\n")].filter(Boolean).join("\n\n");
}

/** Fields several open questions ask about: a help line names its question by its wording. */
export function sharedFields(questions: readonly OpenQuestionItem[]): Set<string> {
  const counts = new Map<string, number>();
  for (const { field, status } of questions) {
    if (field && status !== "resolved") counts.set(field, (counts.get(field) ?? 0) + 1);
  }
  return new Set([...counts].filter(([, count]) => count > 1).map(([field]) => field));
}

/** Whether a turn left the session on its own stage, ready for another message. */
export function acceptsNext(session: SessionOverview, stage: Stage): boolean {
  return !session.archived && !session.pending_human_review && session.current_stage === stage;
}

export interface TurnQueue {
  queue: QueuedMessage[];
  add: (message: Pick<QueuedMessage, "content" | "answer" | "stage">) => void;
  remove: (id: string) => void;
  /**
   * Takes messages out, all of them or only those not held, even from an outdated render; with
   * a stage, only those written for it (or for no stage in particular).
   */
  take: (options?: { held: boolean; stage?: Stage }) => QueuedMessage[];
  /** Keeps what is left for the user to send or remove. */
  hold: () => void;
}

export function useTurnQueue(): TurnQueue {
  const ref = useRef<QueuedMessage[]>([]);
  const [queue, setQueue] = useState<QueuedMessage[]>([]);
  const update = useCallback((next: QueuedMessage[]) => {
    ref.current = next;
    setQueue(next);
  }, []);
  return {
    queue,
    add: useCallback(
      (message) => update([...ref.current, { ...message, id: crypto.randomUUID() }]),
      [update],
    ),
    remove: useCallback((id) => update(ref.current.filter((item) => item.id !== id)), [update]),
    take: useCallback(
      ({ held, stage }: { held: boolean; stage?: Stage } = { held: true }) => {
        const taken = ref.current.filter(
          (item) => (held || !item.held) && (!stage || !item.stage || item.stage === stage),
        );
        update(ref.current.filter((item) => !taken.includes(item)));
        return taken;
      },
      [update],
    ),
    hold: useCallback(() => update(ref.current.map((item) => ({ ...item, held: true }))), [update]),
  };
}
