"use client";

import Link from "next/link";
import { useCallback, useEffect, useReducer, useRef, useState, type ReactNode } from "react";

import { AppHeader } from "@/components/app-header";
import { BrandMark } from "@/components/brand";
import { ErrorState } from "@/components/error-state";
import { useMessages } from "@/components/preferences/provider";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import { isConflict } from "@/lib/backend/errors";
import { cn } from "@/lib/utils";
import {
  type OpenQuestionItem,
  type PendingHumanReview,
  type ReviewAction,
  type SessionOverview,
  type SessionSnapshot,
  type Stage,
} from "@/lib/backend/types";

import { ChatPanel } from "./chat-panel";
import { CollapsibleColumn, useLargeScreen } from "./collapsible-column";
import { useSideColumns, type ColumnSpec } from "./column-layout";
import { DeliveryView } from "./delivery-view";
import { DocumentPanel } from "./document-panel";
import { ExportMenu } from "./export-menu";
import { OpenQuestions } from "./open-questions";
import { ResearchPanel } from "./research-panel";
import { ReviewBar } from "./review-bar";
import { StageDetails } from "./stage-details";
import { StageStepper } from "./stage-stepper";
import { initialWorkspaceState, workspaceReducer } from "./state";
import { errorToFailure } from "./turn";
import {
  acceptsNext,
  mergeQueue,
  queuedQuestionIds,
  sharedFields,
  shownMessage,
  useTurnQueue,
  type TurnMessage,
} from "./turn-queue";
import { canOpen, currentQuestions, keptTurn, stillOpen } from "./view-model";

/** What a turn starts from: a message, or the assistant opening a new stage. */
type TurnInput = (TurnMessage & { stage: Stage }) | { opening: Stage };

/** Tabs of the document column. */
const TABS = ["document", "benchmark", "delivery"] as const;
/** Panels of the workspace; small screens show one at a time. */
const VIEWS = ["conversation", "stages", "document"] as const;
type View = (typeof VIEWS)[number];

type Loaded =
  { sessionId: string; snapshot: SessionSnapshot } | { sessionId: string; error: unknown };

/** A promise and what settles it, as `Promise.withResolvers` gives them (not in Safari 17.3). */
function deferred(): { promise: Promise<void>; resolve: () => void } {
  let resolve: () => void = () => undefined;
  const promise = new Promise<void>((settle) => {
    resolve = settle;
  });
  return { promise, resolve };
}

/** Longest wait for the stored session after a benchmark change: past it, the panel offers to read again. */
export const REFRESH_LIMIT_MS = 180_000;

/** Why a turn was aborted when the user stopped waiting for it, not because the page closed. */
const STOPPED = "stopped";

/** Settles as `work` does, or with null once the user stops waiting (`STOPPED`). */
function unlessStopped<T>(work: Promise<T>, signal: AbortSignal): Promise<T | null> {
  return new Promise((resolve) => {
    const stop = () => {
      if (signal.reason === STOPPED) resolve(null);
    };
    if (signal.aborted) stop();
    signal.addEventListener("abort", stop, { once: true });
    void work.then(resolve).finally(() => signal.removeEventListener("abort", stop));
  });
}

/** Loads a session, then renders the workspace. */
export function Workspace({ sessionId }: { sessionId: string }) {
  const t = useMessages().workspace;
  const [loaded, setLoaded] = useState<Loaded | null>(null);

  useEffect(() => {
    let active = true;
    api
      .getSession(sessionId)
      .then((snapshot) => active && setLoaded({ sessionId, snapshot }))
      .catch((error: unknown) => active && setLoaded({ sessionId, error }));
    return () => {
      active = false;
    };
  }, [sessionId]);

  if (!loaded || loaded.sessionId !== sessionId) {
    return (
      <>
        <WorkspaceHeader />
        <div
          className="grid flex-1 grid-cols-1 gap-3 px-3 pb-3 lg:grid-cols-[242px_minmax(0,1fr)_422px]"
          aria-label={t.loading}
        >
          <Skeleton className="h-full" />
          <Skeleton className="h-full" />
          <Skeleton className="h-full" />
        </div>
      </>
    );
  }
  if ("error" in loaded) {
    return (
      <>
        <WorkspaceHeader />
        <ErrorState error={loaded.error} className="mx-auto w-full max-w-xl" />
      </>
    );
  }
  return <WorkspaceView initialSnapshot={loaded.snapshot} />;
}

/** Way back to the sessions, title and actions of the session. */
function WorkspaceHeader({ title, children }: { title?: string; children?: ReactNode }) {
  const t = useMessages().sessions;
  return (
    <AppHeader>
      <div className="flex min-w-0 basis-full items-center gap-2 sm:flex-1 sm:basis-0">
        <Link
          href="/sessions"
          className="flex shrink-0 items-center gap-2 text-muted-foreground hover:text-foreground"
        >
          <BrandMark className="size-5" />
          {t.title}
        </Link>
        {title ? (
          <>
            <span aria-hidden className="text-muted-foreground">
              /
            </span>
            <h1 className="truncate text-[15px] font-semibold">{title}</h1>
          </>
        ) : null}
      </div>
      {children}
    </AppHeader>
  );
}

const STAGES_COLUMN: ColumnSpec = {
  storageKey: "workspace.stages-sidebar",
  defaultWidth: 260,
  minWidth: 200,
  maxWidth: 480,
};
const DOCUMENT_COLUMN: ColumnSpec = {
  storageKey: "workspace.document-panel",
  defaultWidth: 440,
  minWidth: 320,
  maxWidth: 800,
};

function WorkspaceView({ initialSnapshot }: { initialSnapshot: SessionSnapshot }) {
  const t = useMessages();
  const [state, dispatch] = useReducer(workspaceReducer, initialSnapshot, initialWorkspaceState);
  const [tab, setTab] = useState<(typeof TABS)[number]>("document");
  const [documentBehind, setDocumentBehind] = useState(false);
  const [view, setView] = useState<View>("conversation");
  const [selectedStage, setSelectedStage] = useState<Stage | null>(null);
  const [actionError, setActionError] = useState<unknown>(null);
  const [acting, setActing] = useState(false);
  const [running, setRunning] = useState(false);
  const runningRef = useRef(false);
  /** Questions answered by the running turn; the stored state drops them when it ends. */
  const [answeringIds, setAnsweringIds] = useState<string[]>([]);
  const { queue, add, remove, take, hold } = useTurnQueue();
  const abortRef = useRef<AbortController | null>(null);
  const gridRef = useRef<HTMLDivElement>(null);
  const largeScreen = useLargeScreen();
  const [stagesColumn, documentColumn] = useSideColumns(gridRef, STAGES_COLUMN, DOCUMENT_COLUMN);
  const { session } = state;
  const sessionId = session.session_id;
  const stage = selectedStage ?? session.current_stage;

  useEffect(() => () => abortRef.current?.abort(), []);
  /** Stops waiting for the running turn: it ends, and the stored session is read again. */
  const stopTurn = useCallback(() => abortRef.current?.abort(STOPPED), []);

  // The benchmark starts once the pitch is framed, and only where the deployment searches the web.
  const researchStage = session.current_stage !== "stage_0_pitch";
  const [researchEnabled, setResearchEnabled] = useState<boolean | null>(null);
  useEffect(() => {
    if (!researchStage || researchEnabled !== null) return;
    let active = true;
    api
      .getResearch(sessionId)
      .then((data) => active && setResearchEnabled(data.enabled))
      // The tab then says the benchmark could not be read.
      .catch(() => active && setResearchEnabled(true));
    return () => {
      active = false;
    };
  }, [sessionId, researchStage, researchEnabled]);
  const researchShown = researchStage && researchEnabled === true;
  const tabs = TABS.filter((id) => id !== "benchmark" || researchShown);
  const shownTab = tabs.includes(tab) ? tab : "document";

  /** Counts the session reads and changes: only the latest one may set the session shown. */
  const sessionReads = useRef(0);
  /** The error of the last session read that failed, while it is the one shown. */
  const readError = useRef<unknown>(null);
  /** Shows a session read: a read that failed before it no longer says anything true. */
  const shownSession = useCallback((read: number) => {
    shownRead.current = read;
    const failed = readError.current;
    readError.current = null;
    if (failed !== null) setActionError((shown: unknown) => (shown === failed ? null : shown));
  }, []);
  /** Shows why a session read failed. */
  const readFailed = useCallback((error: unknown) => {
    readError.current = error;
    setActionError(error);
  }, []);

  /**
   * Reads the stored session again.
   *
   * @param documentsKnown - A completed turn already pushed its document version.
   */
  async function reload(documentsKnown = false): Promise<SessionSnapshot | null> {
    const read = ++sessionReads.current;
    const reading = api.getSession(sessionId).then(
      (snapshot) => {
        // A later read or a change made meanwhile holds a newer session than this one.
        if (read === sessionReads.current) {
          shownSession(read);
          dispatch({ type: "snapshot.loaded", snapshot, documentsKnown });
        }
        return snapshot;
      },
      (error: unknown) => {
        // A replaced read says nothing about the session now shown.
        if (read === sessionReads.current) readFailed(error);
        return null;
      },
    );
    started(reading, () => read === sessionReads.current);
    return reading;
  }

  /** Reads and changes still running, each with whether it may still put a session on screen. */
  const pending = useRef(new Set<{ settled: Promise<void>; live: () => boolean }>());
  /** Settles when a read or a change starts: a wait follows it at once. */
  const added = useRef(deferred());
  /** Records a session read or change just started until it settles. */
  const started = useCallback((work: Promise<unknown>, live: () => boolean) => {
    const entry = { settled: Promise.resolve(), live };
    entry.settled = work.then(
      () => void pending.current.delete(entry),
      () => void pending.current.delete(entry),
    );
    pending.current.add(entry);
    added.current.resolve();
    added.current = deferred();
  }, []);
  /** Changes still running: each answers with the session as it was when it was stored. */
  const changes = useRef(new Set<Promise<void>>());
  /** Turns still running, with the turns chained after them: the session changes until they end. */
  const turns = useRef(new Set<Promise<void>>());
  /**
   * Counts the turns and changes started: one started after a read may have replaced it, then
   * ended without showing the session (a change that failed), which is then read again.
   */
  const workRuns = useRef(0);
  /** The `sessionReads` count whose session is on screen, read or answered by a change. */
  const shownRead = useRef(0);
  /**
   * Reads the session again; true once that read, a read started meanwhile (the document
   * panel's), a change or a turn ending put the stored session on screen. False once nothing
   * still running can and the read made after them failed. A change or a turn already running
   * is waited for first: a read meanwhile would hold the session from before what it stores, and
   * replace the turn's message. A change or a turn that started meanwhile, or the turns chained
   * after a turn, are not the end either: once they are all done, the session they last showed
   * counts, or is read again, even when they ended before this wait noticed them. Past
   * `REFRESH_LIMIT_MS` (a turn or a read that hangs) it is false: the caller offers to read again.
   */
  async function refreshed(): Promise<boolean> {
    const busy = () => changes.current.size > 0 || turns.current.size > 0;
    let workAt = workRuns.current;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const late = new Promise<"late">((resolve) => {
      timer = setTimeout(() => resolve("late"), REFRESH_LIMIT_MS);
    });
    /** Waits for the first of `work` to settle; false once the time is up. */
    const waited = async (work: Promise<unknown>[]) =>
      (await Promise.race([Promise.race(work).then(() => "done" as const), late])) === "done";
    try {
      for (let first = true; ; first = false) {
        while (busy()) {
          if (!(await waited([Promise.all([...changes.current, ...turns.current])]))) return false;
        }
        if (first || shownRead.current !== sessionReads.current) {
          workAt = workRuns.current;
          void reload();
        }
        while (shownRead.current !== sessionReads.current) {
          // A read replaced by a newer read or change cannot show its session any more.
          const live = [...pending.current].filter((entry) => entry.live());
          if (live.length === 0) {
            // What replaced it may still show the session; otherwise it is read again after it. A
            // turn or a change that already ended without showing it is read after too.
            if (busy() || workRuns.current !== workAt) break;
            return false;
          }
          if (!(await waited([...live.map((entry) => entry.settled), added.current.promise]))) {
            return false;
          }
        }
        if (shownRead.current === sessionReads.current && !busy()) {
          return true;
        }
      }
    } finally {
      clearTimeout(timer);
    }
  }

  /** Bumped when a read the document panel asked for was dropped: the panel may ask again. */
  const [aheadDropped, setAheadDropped] = useState(0);
  /** Reads the stored session again when the document panel shows a version it does not know. */
  const reloadSession = useCallback(() => {
    const read = ++sessionReads.current;
    const reading = api.getSession(sessionId).then(
      (snapshot) => {
        if (read === sessionReads.current) {
          shownSession(read);
          dispatch({ type: "snapshot.loaded", snapshot, documentsKnown: true });
        } else {
          // A change answered meanwhile, maybe with a session older than the version on screen.
          setAheadDropped((count) => count + 1);
        }
        return snapshot;
      },
      (error: unknown) => {
        // A replaced read says nothing about the session now shown.
        if (read === sessionReads.current) readFailed(error);
        return null;
      },
    );
    started(reading, () => read === sessionReads.current);
  }, [sessionId, started, shownSession, readFailed]);

  async function refresh(): Promise<SessionOverview | null> {
    return (await reload())?.session ?? null;
  }

  /** Runs one turn; returns the stored session only after a completed turn. */
  async function runTurn(input: TurnInput): Promise<SessionOverview | null> {
    const controller = new AbortController();
    abortRef.current = controller;
    // A session read still running holds the state from before this turn.
    sessionReads.current += 1;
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
          add({ content: `${answer.question}\n${answer.option}`, answer });
        }
      }
    };
    /**
     * Reads the stored session once the reply ended or was stopped. The read has a stop of its
     * own: a stop pressed during the reply does not skip it, and one pressed during it ends it.
     */
    const readStored = <T,>(read: () => Promise<T>): Promise<T | null> => {
      const reading = new AbortController();
      abortRef.current = reading;
      const started = read();
      // The read the user stopped waiting for no longer shows the session: a wait for the stored
      // session (the benchmark's) reads it again instead of waiting for that read.
      const stop = () => {
        if (reading.signal.reason === STOPPED) sessionReads.current += 1;
      };
      reading.signal.addEventListener("abort", stop, { once: true });
      void started.finally(() => reading.signal.removeEventListener("abort", stop));
      return unlessStopped(started, reading.signal);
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
              ? await readStored(refresh)
              : undefined;
          keepAnswers(refused);
          return null;
        }
        terminal = "failed";
      }
    }
    // Questions, completed stages and message ids are only final in the stored state: a turn the
    // user stopped may still have been kept, which only this read tells.
    const stored = await readStored(() => reload(terminal === "completed"));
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
    runningRef.current = true;
    setRunning(true);
    const whole = deferred();
    workRuns.current += 1;
    turns.current.add(whole.promise);
    try {
      await chainTurns(input);
    } finally {
      // A failed turn, a review or a stage change leaves the queue to the user.
      hold();
      setAnsweringIds([]);
      runningRef.current = false;
      setRunning(false);
      turns.current.delete(whole.promise);
      whole.resolve();
    }
  }

  /** Runs a turn, then the turns chained after it, until none may follow. */
  async function chainTurns(input: TurnInput) {
    let next: TurnInput | null = input;
    while (next !== null) {
      setAnsweringIds("answers" in next ? next.answers.map((item) => item.question_id) : []);
      const turn: TurnInput = next;
      const turnStage: Stage = "opening" in turn ? turn.opening : turn.stage;
      // A turn reads the stored session when it ends: a benchmark waiting for a read waits for it.
      const ended = deferred();
      started(ended.promise, () => true);
      const stored = await runTurn(turn).finally(() => ended.resolve());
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

  /** Send a message written while `stage` was shown; the backend refuses it once the session left it. */
  function sendMessage(message: string, stage: Stage) {
    setView("conversation");
    if (runningRef.current) {
      add({ content: message, stage });
      return;
    }
    setSelectedStage(null);
    void runTurns({ message, answers: [], stage });
  }

  function sendQueue() {
    if (runningRef.current || queue.length === 0) {
      return;
    }
    const taken = take();
    setSelectedStage(null);
    void runTurns({ ...mergeQueue(taken), stage: session.current_stage });
  }

  async function act(run: () => Promise<SessionOverview>, resetSelection = false) {
    // A read already running may answer after this change, with a session from before it.
    sessionReads.current += 1;
    workRuns.current += 1;
    const done = deferred();
    started(done.promise, () => true);
    changes.current.add(done.promise);
    setActing(true);
    try {
      const changed = await run();
      // A read started while the change ran may have read the session from before it.
      sessionReads.current += 1;
      shownRead.current = sessionReads.current;
      dispatch({ type: "session.updated", session: changed });
      setActionError(null);
      if (resetSelection) {
        setSelectedStage(null);
      }
      return true;
    } catch (error) {
      setActionError(error);
      if (error instanceof ApiError && isConflict(error.code)) {
        // Changed elsewhere (archived, moved to another stage): show what is stored now, and
        // still say why the change was refused if that read fails.
        await refresh();
        setActionError(error);
      }
      return false;
    } finally {
      changes.current.delete(done.promise);
      done.resolve();
      setActing(false);
    }
  }

  const busy = running || acting;
  // The document of the stage under review is on screen, but not its latest version yet: a
  // decision now would be about a version nobody read. Without it on screen, the user chose
  // to decide without reading, as from the chat on a phone.
  const documentOnScreen =
    shownTab === "document" && (largeScreen ? !documentColumn.collapsed : view === "document");
  const reviewBehind =
    documentBehind && documentOnScreen && stage === session.pending_human_review?.from_stage;
  const pendingReview = session.pending_human_review ?? null;
  const archived = session.archived === true;
  const blockedReason = archived
    ? t.workspace.blocked.archived
    : pendingReview
      ? t.workspace.blocked.review
      : null;
  const questions = currentQuestions(session, [...answeringIds, ...queuedQuestionIds(queue)]);

  /** One option answers each question it was offered for, in a single turn. */
  function answer(answered: OpenQuestionItem[], option: string) {
    const stage = session.current_stage;
    const answers = answered.flatMap((question) =>
      question.id
        ? [
            {
              question_id: question.id,
              question: question.question,
              option,
              stage,
              ...(question.field ? { field: question.field } : {}),
            },
          ]
        : [],
    );
    setView("conversation");
    if (runningRef.current) {
      // Queued one by one, so each answer can still be removed before it leaves.
      for (const item of answers) {
        add({ content: `${item.question}\n${item.option}`, answer: item });
      }
      return;
    }
    setSelectedStage(null);
    void runTurns({ message: "", answers, stage });
  }

  /** Decides on the review that was shown; the backend refuses it once a newer one replaced it. */
  async function review(
    shown: PendingHumanReview,
    action: ReviewAction,
    note?: string,
  ): Promise<boolean> {
    let reviewed: SessionOverview | null = null;
    const done = await act(async () => {
      reviewed = await api.submitReview(sessionId, {
        stage: shown.from_stage,
        action,
        note,
        requested_at: shown.requested_at,
      });
      return reviewed;
    }, true);
    if (!done) {
      // Another tab may have replaced the review: `act` showed the current one under the error.
      return false;
    }
    openStage(reviewed);
    return true;
  }

  /** Lets the assistant start the current stage when nobody worked on it yet. */
  function openStage(current: SessionOverview | null) {
    if (current && canOpen(current) && !runningRef.current) {
      setSelectedStage(null);
      void runTurns({ opening: current.current_stage });
    }
  }

  /** On small screens, only the chosen panel shows; side by side, all do. */
  const shownOn = (panel: View) => (view === panel ? undefined : "max-lg:hidden");

  return (
    // The workspace fills the screen: each panel scrolls on its own and the composer stays put.
    <div className="flex h-dvh min-h-0 flex-col">
      <WorkspaceHeader title={session.title}>
        {archived ? <Badge>{t.workspace.archived}</Badge> : null}
        <ExportMenu sessionId={sessionId} />
      </WorkspaceHeader>
      <ReviewBar
        session={session}
        selected={stage}
        disabled={busy || archived}
        reviewBehind={reviewBehind}
        onReview={review}
        onRead={
          // Nothing to open when the reviewed document is already the one on screen.
          documentOnScreen && stage === pendingReview?.from_stage
            ? undefined
            : (target) => {
                setSelectedStage(target);
                setTab("document");
                setView("document");
              }
        }
        onReopen={async (target) => {
          await act(() => api.reopenStage(sessionId, target), true);
        }}
      />
      {actionError ? (
        <div className="px-3 pb-3">
          <ErrorState error={actionError} />
        </div>
      ) : null}
      <div
        // Toggle buttons, not tabs: side by side, every panel shows at once.
        role="group"
        aria-label={t.workspace.panels}
        className="mx-3 mb-2 grid shrink-0 grid-cols-3 gap-0.5 rounded-md bg-muted p-0.5 lg:hidden"
      >
        {VIEWS.map((id) => (
          <button
            key={id}
            type="button"
            aria-pressed={view === id}
            aria-controls={`${id}-panel`}
            onClick={() => setView(id)}
            className="h-9 cursor-pointer rounded-sm text-[13px] text-muted-foreground aria-pressed:bg-card aria-pressed:font-semibold aria-pressed:text-foreground aria-pressed:shadow-xs"
          >
            {t.workspace.views[id]}
          </button>
        ))}
      </div>
      <div
        ref={gridRef}
        className="grid min-h-0 flex-1 grid-cols-1 grid-rows-[minmax(0,1fr)] border-t lg:grid-cols-[auto_minmax(0,1fr)_auto]"
      >
        <CollapsibleColumn
          side="left"
          name="stages"
          panelId="stages-panel"
          layout={stagesColumn}
          className={cn("bg-background", shownOn("stages"))}
        >
          <p
            aria-hidden
            className="flex h-10 shrink-0 items-center px-3 text-[11px] font-semibold tracking-wide text-muted-foreground uppercase"
          >
            {t.workspace.stagesPanel}
          </p>
          <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
            <div className="px-1.5 pb-2">
              <StageStepper
                session={session}
                selected={stage}
                onSelect={(next) => setSelectedStage(next === session.current_stage ? null : next)}
              />
            </div>
            <StageDetails
              session={session}
              stage={stage}
              readOnly={busy || archived}
              onEditField={(field, value) =>
                act(() => api.editField(sessionId, stage, field, value))
              }
            />
          </div>
        </CollapsibleColumn>
        <section
          id="conversation-panel"
          className={cn("flex min-h-0 flex-col overflow-hidden bg-card", shownOn("conversation"))}
          aria-label={t.workspace.conversation}
        >
          <ChatPanel
            messages={state.messages}
            stage={session.current_stage}
            streaming={state.streaming}
            error={state.turnError}
            blockedReason={blockedReason}
            pending={acting}
            running={running}
            queue={queue}
            draft={state.draft}
            onDraftChange={(draft, editEnd) => dispatch({ type: "draft.changed", draft, editEnd })}
            onSend={(message) => {
              const written = state.draftStage ?? session.current_stage;
              dispatch({ type: "draft.changed", draft: "" });
              sendMessage(message, written);
            }}
            onSendQueue={sendQueue}
            onStart={canOpen(session) ? () => openStage(session) : null}
            onStop={stopTurn}
            onRemoveQueued={remove}
            questions={
              <OpenQuestions
                questions={questions}
                reply={
                  state.messages.at(-1)?.role === "assistant"
                    ? (state.messages.at(-1)?.content ?? null)
                    : null
                }
                disabled={acting || blockedReason !== null}
                // Only while a turn runs: the read that follows it is no analysis.
                queueing={state.streaming !== null}
                onAnswer={answer}
              />
            }
          />
        </section>
        <CollapsibleColumn
          side="right"
          name="document"
          panelId="document-panel"
          layout={documentColumn}
          className={shownOn("document")}
        >
          {/* Only the tab content scrolls: the tab row stays clear of the collapse toggle. */}
          <Tabs value={shownTab} onValueChange={setTab} className="min-h-0 flex-1">
            <TabsList className="lg:pl-9">
              {tabs.map((id) => (
                <TabsTrigger key={id} value={id}>
                  {t.workspace.tabs[id]}
                </TabsTrigger>
              ))}
            </TabsList>
            <TabsContent value="document" className="min-h-0 overflow-y-auto">
              <DocumentPanel
                sessionId={sessionId}
                stage={stage}
                revision={state.documentFetch}
                pushed={state.pushedDocuments}
                stored={
                  running || !session.document_versions
                    ? undefined
                    : (session.document_versions[stage] ?? 0)
                }
                // The questions the conversation shows: their options are not repeated here.
                asked={
                  stage === session.current_stage
                    ? questions.map((question) => question.question)
                    : []
                }
                comments={session.comments ?? []}
                readOnly={busy || archived}
                onComment={(section, body) =>
                  act(() => api.addComment(sessionId, { stage, section, body }))
                }
                onBehind={setDocumentBehind}
                onAhead={reloadSession}
                aheadDropped={aheadDropped}
                language={session.language}
              />
            </TabsContent>
            {researchShown ? (
              // Kept mounted: leaving the tab keeps the selection and a search in progress.
              <TabsContent value="benchmark" keepMounted className="min-h-0 overflow-y-auto">
                <ResearchPanel
                  sessionId={sessionId}
                  disabled={busy || archived}
                  onChanged={refreshed}
                />
              </TabsContent>
            ) : null}
            <TabsContent value="delivery" className="min-h-0 overflow-y-auto">
              <DeliveryView session={session} revision={state.documentRevision} />
            </TabsContent>
          </Tabs>
        </CollapsibleColumn>
      </div>
    </div>
  );
}
