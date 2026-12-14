import { codeForConflict } from "@/lib/backend/errors";
import type {
  SessionOverview,
  Stage,
  StageState,
  SessionSnapshot,
  StepDocument,
  TurnEvent,
} from "@/lib/backend/types";

import { chatMessages, type ChatMessage } from "./view-model";

/** What the running turn is doing, worded by the interface. */
export type TurnStatus = "sending" | "analyzing" | "opening" | "document";

export interface StreamingTurn {
  turnId: string | null;
  /** Tentative reply text (`message.delta`), discarded if the turn fails. */
  text: string;
  status: TurnStatus | null;
  /** Held until completion supplies the language it was written in. */
  document?: StepDocument;
  /** Held until completion supplies the language of the new questions. */
  coverage?: StageState;
  /** The assistant starts the stage by itself: no message was sent. */
  opening?: boolean;
}

export interface TurnFailure {
  code: string;
  message: string;
  status?: number;
  retryAfterSeconds?: number;
}

export interface WorkspaceState {
  session: SessionOverview;
  messages: ChatMessage[];
  streaming: StreamingTurn | null;
  turnError: TurnFailure | null;
  /** Incremented whenever the stage documents may have changed. */
  documentRevision: number;
  /** Incremented when the stage documents must be read again from the backend. */
  documentFetch: number;
  /** Number of pushed documents received before the latest history refresh was requested. */
  pushedBeforeFetch: number;
  /** Versions a turn pushed since the last read: shown without reading them again. */
  pushedDocuments: StepDocument[];
  /** Composer text; a failed turn puts its message back here. */
  draft: string;
  /**
   * Stage shown when the draft was started: a session read meanwhile may have moved on, and the
   * draft is about the stage the user was reading. None for an empty or a given-back draft, which
   * is about the stage on screen when it is sent.
   */
  draftStage: Stage | null;
  /**
   * Messages of announced turns given back to the composer while nothing told whether the backend
   * kept them, with where each starts in the draft: a later read showing one stored takes that
   * very text back out of the composer, while it is still there as given back (a click leaves it
   * there; sending, clearing or editing it ends this).
   */
  restored: RestoredMessage[];
}

/** A message given back to the composer, and where it starts in the draft. */
export interface RestoredMessage {
  turnId: string;
  content: string;
  start: number;
}

export type WorkspaceAction =
  | {
      type: "snapshot.loaded";
      snapshot: SessionSnapshot;
      /** The documents are already known: the completed turn pushed its version. */
      documentsKnown?: boolean;
    }
  | { type: "session.updated"; session: SessionOverview }
  | { type: "turn.submitted"; message: ChatMessage }
  | { type: "opening.started" }
  | { type: "turn.event"; event: TurnEvent }
  | { type: "turn.failed"; error: TurnFailure }
  | { type: "turn.closed" }
  | {
      type: "draft.changed";
      draft: string;
      /**
       * Where the edit ends in the new draft: the caret after typing, pasting or deleting. With
       * it, the text the edit replaced is known, even beside the same words; without it, it is
       * guessed from what the edit left whole.
       */
      editEnd?: number;
    }
  | {
      type: "draft.restored";
      content: string;
      /** Turn the backend announced for it: the message may still prove stored. */
      turnId?: string | null;
    };

export function initialWorkspaceState(snapshot: SessionSnapshot): WorkspaceState {
  return {
    session: snapshot.session,
    messages: chatMessages(snapshot.messages),
    streaming: null,
    turnError: null,
    documentRevision: 0,
    documentFetch: 0,
    pushedBeforeFetch: 0,
    pushedDocuments: [],
    draft: "",
    draftStage: null,
    restored: [],
  };
}

/** The unsent message comes back before the text typed while its turn ran. */
function restoredDraft(content: string | undefined, draft: string): string {
  return [content, draft].filter(Boolean).join("\n\n");
}

/** Moves the messages given back after a text put before them, as `restoredDraft` puts it. */
function shifted(restored: RestoredMessage[], before: string, draft: string): RestoredMessage[] {
  if (!draft) return [];
  const offset = before ? before.length + 2 : 0;
  return restored.map((item) => ({ ...item, start: item.start + offset }));
}

/**
 * Follows the messages given back through an edit of the draft: one before the edit moves with
 * the text after it, one after the edit stays, one the edit touched inside is the user's text now.
 * A text typed right against one keeps it tracked: only a message still a paragraph of its own is
 * taken out (`withoutStored`).
 */
function followed(
  restored: RestoredMessage[],
  before: string,
  after: string,
  editEnd?: number,
): RestoredMessage[] {
  if (before === after || !restored.length) return restored;
  const delta = after.length - before.length;
  const oldEnd = editEnd === undefined ? -1 : editEnd - delta;
  const placed =
    editEnd !== undefined && oldEnd >= 0 && after.slice(editEnd) === before.slice(oldEnd);
  let from = 0;
  if (placed) {
    // The edit replaced `before[from, oldEnd)` with `after[from, editEnd)`.
    const bound = Math.min(oldEnd, editEnd);
    while (from < bound && before[from] === after[from]) from += 1;
  }
  return restored.flatMap((item) => {
    const end = item.start + item.content.length;
    const moved = { ...item, start: item.start + delta };
    const kept = placed
      ? oldEnd <= item.start
        ? moved
        : from >= end
          ? item
          : null
      : // Not told where: the text that follows it, or the text before it, left whole tells.
        after.endsWith(before.slice(item.start))
        ? moved
        : after.startsWith(before.slice(0, end))
          ? item
          : null;
    return kept && after.startsWith(kept.content, kept.start) ? [kept] : [];
  });
}

/** Whether a range of the draft is a paragraph of its own, as `restoredDraft` joins them. */
function ownParagraph(draft: string, start: number, end: number): boolean {
  return (
    (start === 0 || draft.slice(start - 2, start) === "\n\n") &&
    (end === draft.length || draft.startsWith("\n\n", end))
  );
}

/**
 * Takes out of the composer each message given back while nothing told whether the backend kept
 * it, once the snapshot shows it stored: that very text, with the blank line joining it, while it
 * is still a paragraph as given back. What was typed beside it stays, and so does an edited text
 * or the same words written elsewhere. A message the snapshot does not show stays tracked.
 */
function withoutStored(state: WorkspaceState, snapshot: SessionSnapshot): Partial<WorkspaceState> {
  const stored = new Set(
    snapshot.messages.filter((message) => message.role === "user").map((message) => message.id),
  );
  const kept = state.restored.filter((item) => stored.has(item.turnId));
  if (!kept.length) return {};
  let draft = state.draft;
  let restored = state.restored.filter((item) => !stored.has(item.turnId));
  // The last first: taking one out leaves where the earlier ones start as it was.
  for (const item of [...kept].sort((a, b) => b.start - a.start)) {
    const end = item.start + item.content.length;
    if (!draft.startsWith(item.content, item.start) || !ownParagraph(draft, item.start, end)) {
      continue;
    }
    const [from, to] = draft.startsWith("\n\n", end)
      ? [item.start, end + 2]
      : item.start >= 2
        ? [item.start - 2, end]
        : [item.start, end];
    draft = draft.slice(0, from) + draft.slice(to);
    restored = restored.map((other) =>
      other.start >= to ? { ...other, start: other.start - (to - from) } : other,
    );
  }
  return { draft, draftStage: draft ? state.draftStage : null, restored };
}

/**
 * Ends a failed turn. Its message goes back to the composer at once only when the backend never
 * announced the turn; otherwise it may be stored, and the caller restores it after a reload.
 */
function failTurn(state: WorkspaceState, error: TurnFailure): WorkspaceState {
  const local = state.messages.filter((message) => message.local);
  const announced = Boolean(state.streaming?.turnId);
  const given = announced ? undefined : (local.at(-1)?.draft ?? local.at(-1)?.content);
  return {
    ...state,
    messages: state.messages.filter((message) => !message.local),
    streaming: null,
    turnError: error,
    draft: restoredDraft(given, state.draft),
    restored: given ? shifted(state.restored, given, state.draft) : state.restored,
    // A draft given back is about the stage on screen when it is sent again.
    draftStage: given ? null : state.draftStage,
  };
}

function applyEvent(state: WorkspaceState, event: TurnEvent): WorkspaceState {
  const { session } = state;
  const streaming: StreamingTurn = state.streaming ?? { turnId: null, text: "", status: null };
  const working: TurnStatus = streaming.opening ? "opening" : "analyzing";
  switch (event.type) {
    case "turn.started":
      return {
        ...state,
        streaming: { ...streaming, turnId: event.turn_id, text: "", status: working },
      };
    case "analysis.status":
      return { ...state, streaming: { ...streaming, status: working } };
    case "message.delta":
      return { ...state, streaming: { ...streaming, text: streaming.text + event.delta } };
    case "document.updated":
      return {
        ...state,
        streaming: { ...streaming, status: "document", document: event.document },
      };
    case "coverage.updated":
      return {
        ...state,
        streaming: { ...streaming, coverage: event.stage },
      };
    case "stage.changed":
      return { ...state, session: { ...session, current_stage: event.to_stage } };
    case "review.required":
      return { ...state, session: { ...session, pending_human_review: event.review } };
    case "turn.completed": {
      const { coverage, document } = streaming;
      const refreshDocuments = needsDocumentTranslation(session, event.language);
      // The output tells where the session stands, even when no stage event came (another tab
      // moved it) and the reload that follows fails. The message sent belongs to the stage the
      // turn processed.
      return {
        ...state,
        session: {
          ...session,
          language: event.language,
          stage_states: coverage
            ? { ...session.stage_states, [coverage.stage]: coverage }
            : session.stage_states,
          document_versions: document
            ? { ...session.document_versions, [document.stage]: document.version }
            : session.document_versions,
          current_stage: event.output.current_stage,
          pending_human_review: event.output.pending_review,
        },
        ...(refreshDocuments
          ? documentsChanged(state)
          : { documentRevision: state.documentRevision + (document ? 1 : 0) }),
        pushedDocuments: document ? [...state.pushedDocuments, document] : state.pushedDocuments,
        messages: [
          ...state.messages.map(({ local, ...message }) =>
            local ? { ...message, stage: event.output.processed_stage } : message,
          ),
          {
            id: event.turn_id,
            role: "assistant",
            content: event.output.assistant_message,
            stage: event.output.processed_stage,
          },
        ],
        streaming: null,
      };
    }
    case "error":
      return failTurn(state, {
        // A conflict needs the user to read the stored session again; anything else can be retried.
        code: event.code === "conflict" ? codeForConflict(event.reason) : "llm_error",
        message: event.message,
      });
  }
}

/**
 * Read the history again after a change. Pushed versions stay visible, even if the read fails.
 */
function documentsChanged(state: WorkspaceState): Partial<WorkspaceState> {
  return {
    documentRevision: state.documentRevision + 1,
    documentFetch: state.documentFetch + 1,
    pushedBeforeFetch: state.pushedDocuments.length,
  };
}

/** Existing versions may have been read in the previous session language. */
function needsDocumentTranslation(session: SessionOverview, language: SessionOverview["language"]) {
  return session.language !== language && Object.keys(session.document_versions ?? {}).length > 0;
}

/** Pure reducer applying user actions and streamed turn events to the workspace. */
export function workspaceReducer(state: WorkspaceState, action: WorkspaceAction): WorkspaceState {
  switch (action.type) {
    case "snapshot.loaded": {
      const languageChanged = needsDocumentTranslation(
        state.session,
        action.snapshot.session.language,
      );
      return {
        ...state,
        session: action.snapshot.session,
        messages: chatMessages(action.snapshot.messages),
        ...(action.documentsKnown && !languageChanged ? {} : documentsChanged(state)),
        ...withoutStored(state, action.snapshot),
      };
    }
    case "session.updated":
      return { ...state, session: action.session, ...documentsChanged(state) };
    case "turn.submitted":
      return {
        ...state,
        messages: [...state.messages, { ...action.message, local: true }],
        streaming: { turnId: null, text: "", status: "sending" },
        turnError: null,
      };
    case "opening.started":
      return {
        ...state,
        streaming: { turnId: null, text: "", status: "opening", opening: true },
        turnError: null,
      };
    case "turn.event":
      return applyEvent(state, action.event);
    case "turn.failed":
      return failTurn(state, action.error);
    case "turn.closed":
      // A stream that ends without a terminal event must not leave the UI busy;
      // the caller reloads the session to show what the backend kept.
      return state.streaming
        ? {
            ...state,
            streaming: null,
            turnError: {
              code: "backend_unavailable",
              message: "The response was interrupted. The session was reloaded.",
            },
          }
        : state;
    case "draft.changed":
      return {
        ...state,
        draft: action.draft,
        draftStage: action.draft ? (state.draftStage ?? state.session.current_stage) : null,
        // A given-back text that left the composer (sent, cleared, edited) is no longer tracked.
        restored: followed(state.restored, state.draft, action.draft, action.editEnd),
      };
    case "draft.restored":
      return {
        ...state,
        // The message is in the composer now: its pending bubble would show it twice.
        messages: state.messages.filter((message) => !message.local),
        draft: restoredDraft(action.content, state.draft),
        draftStage: null,
        restored: [
          ...(action.turnId ? [{ turnId: action.turnId, content: action.content, start: 0 }] : []),
          ...shifted(
            state.restored.filter((item) => item.turnId !== action.turnId),
            action.content,
            state.draft,
          ),
        ],
      };
  }
}
