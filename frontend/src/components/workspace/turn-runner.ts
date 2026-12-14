import { useCallback, useEffect, useRef, useState, type Dispatch } from "react";

import { api } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import { isConflict } from "@/lib/backend/errors";
import type { SessionOverview, SessionSnapshot, Stage } from "@/lib/backend/types";

import { STOPPED, type SessionRequests } from "./session-requests";
import type { WorkspaceAction } from "./state";
import { errorToFailure } from "./turn";
import {
  acceptsNext,
  mergeQueue,
  queuedAnswerText,
  sharedFields,
  shownMessage,
  type TurnMessage,
  type TurnQueue,
} from "./turn-queue";
import { canOpen, keptTurn, stillOpen } from "./view-model";

/** What a turn starts from: a message, or the assistant opening a new stage. */
type TurnInput = (TurnMessage & { stage: Stage }) | { opening: Stage };

interface TurnRunnerOptions {
  session: SessionOverview;
  dispatch: Dispatch<WorkspaceAction>;
  requests: SessionRequests;
  turnQueue: TurnQueue;
  reload: (documentsKnown: boolean, signal: AbortSignal) => Promise<SessionSnapshot | null>;
  setActionError: (error: unknown) => void;
}

/** Stream and reconcile turns, including follow-up openings and queued answers. */
export function useTurnRunner({
  session,
  dispatch,
  requests,
  turnQueue,
  reload,
  setActionError,
}: TurnRunnerOptions) {
  const sessionId = session.session_id;
  const { add, take, hold } = turnQueue;
  const [running, setRunning] = useState(false);
  /** Questions answered by the running turn; the stored state drops them when it ends. */
  const [answeringIds, setAnsweringIds] = useState<string[]>([]);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => () => abortRef.current?.abort(), []);
  /** Stops waiting for the running turn: it ends, and the stored session is read again. */
  const stopTurn = useCallback(() => abortRef.current?.abort(STOPPED), []);

  /** Runs one turn; returns the stored session only after a completed turn. */
  async function runTurn(input: TurnInput): Promise<SessionOverview | null> {
    const controller = new AbortController();
    abortRef.current = controller;
    setRunning(true);
    // A session read still running holds the state from before this turn.
    requests.invalidate();
    setActionError(null);
    if ("opening" in input) {
      dispatch({ type: "opening.started" });
    } else {
      dispatch({
        type: "turn.submitted",
        message: {
          id: `local-${crypto.randomUUID()}`,
          role: "user",
          content: shownMessage(
            input,
            sharedFields(session.stage_states?.[input.stage]?.open_questions ?? []),
            session.language,
          ),
          draft: input.message,
          stage: input.stage,
        },
      });
    }
    /**
     * The turn kept nothing: its chosen options wait in the queue for the user, those whose
     * question is still open when the stored session is known.
     */
    const keepAnswers = (stored?: SessionOverview | null) => {
      if ("answers" in input) {
        for (const answer of stored ? stillOpen(stored, input.answers) : input.answers) {
          add({ content: queuedAnswerText(answer, stored?.language ?? session.language), answer });
        }
      }
    };
    /**
     * Reads the stored session once the reply ended or was stopped. The read has a stop of its
     * own: a stop pressed during the reply does not skip it, and one pressed during it ends it.
     */
    const readStored = (documentsKnown = false): Promise<SessionSnapshot | null> => {
      const reading = new AbortController();
      abortRef.current = reading;
      return reload(documentsKnown, reading.signal);
    };
    let terminal: "completed" | "failed" | null = null;
    /** Id the backend stores the user message under, announced when the turn starts. */
    let turnId: string | null = null;
    try {
      const events =
        "opening" in input
          ? api.openStage(sessionId, input.opening, controller.signal)
          : api.sendMessage(
              sessionId,
              { message: input.message, answers: input.answers, stage: input.stage },
              controller.signal,
            );
      for await (const event of events) {
        dispatch({ type: "turn.event", event });
        if (event.type === "turn.started") {
          turnId = event.turn_id;
        } else if (event.type === "turn.completed") {
          terminal = "completed";
          setRunning(false);
          if (event.output.pending_review) {
            // Decisions may start a new turn. Let their write supersede this background read.
            void readStored(true);
            return null;
          }
        } else if (event.type === "error") {
          terminal = "failed";
        }
      }
      if (terminal === null) {
        dispatch({ type: "turn.closed" });
      }
    } catch (error) {
      if (controller.signal.aborted && controller.signal.reason !== STOPPED) {
        return null;
      }
      if (controller.signal.aborted) {
        // The user stopped waiting: like a stream cut, the stored session tells what was kept.
        dispatch({ type: "turn.closed" });
      } else {
        dispatch({ type: "turn.failed", error: errorToFailure(error) });
        if (error instanceof ApiError && turnId === null) {
          // Refused before it started: the backend kept nothing. An opening may have been started
          // from another tab, the clicked questions closed there, the session archived, sent to
          // review or moved to another stage there: show the stored state, and give back only
          // the clicks whose question is still open.
          const conflict = isConflict(error.code);
          const refused =
            "opening" in input || input.answers.length > 0 || conflict
              ? (await readStored())?.session
              : undefined;
          keepAnswers(refused);
          return null;
        }
        terminal = "failed";
      }
    }
    // Questions, completed stages and message ids are only final in the stored state: a turn the
    // user stopped may still have been kept, which only this read tells.
    const stored = await readStored(terminal === "completed");
    if (terminal === "completed") {
      return controller.signal.aborted ? null : (stored?.session ?? null);
    }
    if ("message" in input && !(stored && keptTurn(stored.messages, turnId))) {
      // The backend kept nothing, or could not say so: do not lose the text nor the clicks.
      // A turn that failed before it was announced already gave the text back to the composer.
      if ((terminal === null || turnId !== null) && input.message) {
        dispatch({ type: "draft.restored", content: input.message, turnId });
      }
      keepAnswers(stored?.session);
    }
    return null;
  }

  /**
   * Runs a turn, then one more while it is safe to: the opening of the stage the session
   * moved to, or whatever was queued meanwhile.
   */
  async function runTurns(input: TurnInput) {
    const end = requests.beginWrite("turn");
    try {
      await chainTurns(input);
    } finally {
      // A failed turn, a review or a stage change leaves the queue to the user.
      hold();
      setAnsweringIds([]);
      setRunning(false);
      end();
    }
  }

  /** Runs a turn, then the turns chained after it, until none may follow. */
  async function chainTurns(input: TurnInput) {
    let next: TurnInput | null = input;
    while (next !== null) {
      setAnsweringIds("answers" in next ? next.answers.map((item) => item.question_id) : []);
      const turn: TurnInput = next;
      const turnStage: Stage = "opening" in turn ? turn.opening : turn.stage;
      const stored = await runTurn(turn);
      next = null;
      if (stored && "message" in turn && canOpen(stored)) {
        // Queued answers were about the previous stage: they wait for the user.
        hold();
        next = { opening: stored.current_stage };
      } else if (stored && acceptsNext(stored, turnStage)) {
        // A text started on another stage waits for the user (`hold` below).
        const taken = take({ held: false, stage: turnStage });
        if (taken.length > 0) {
          next = { ...mergeQueue(taken), stage: turnStage };
        }
      }
    }
  }

  return { running, answeringIds, runTurns, stopTurn };
}
