import { codeForConflict } from "@/lib/backend/errors";
import type {
  SessionOverview,
  Stage,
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
   * kept them: a later read showing one stored takes it back out of the composer, while the
   * composer still holds it (a click leaves it there; sending, clearing or editing it ends this).
   */
  restored: { turnId: string; content: string }[];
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
  | { type: "draft.changed"; draft: string }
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

/**
 * The draft without one block the composer was given back, `restoredDraft` joining blocks with a
 * blank line: first, last, between two others or alone. A text edited since is left as it is.
 */
function withoutBlock(draft: string, content: string): string {
  if (draft === content) return "";
  if (draft.startsWith(`${content}\n\n`)) return draft.slice(content.length + 2);
  if (draft.endsWith(`\n\n${content}`)) return draft.slice(0, -(content.length + 2));
  const at = draft.indexOf(`\n\n${content}\n\n`);
  return at < 0 ? draft : draft.slice(0, at) + draft.slice(at + content.length + 2);
}

/**
 * Takes out of the composer each message given back while nothing told whether the backend kept
 * it, once the snapshot shows it stored: what was typed beside it stays, and so does an edited
 * text. A message the snapshot does not show stays tracked, for a later read to tell.
 */
function withoutStored(state: WorkspaceState, snapshot: SessionSnapshot): Partial<WorkspaceState> {
  const stored = new Set(
    snapshot.messages.filter((message) => message.role === "user").map((message) => message.id),
  );
  const kept = state.restored.filter((item) => stored.has(item.turnId));
  if (!kept.length) return {};
  const draft = kept.reduce((text, item) => withoutBlock(text, item.content), state.draft);
  return {
    draft,
    draftStage: draft ? state.draftStage : null,
    restored: state.restored.filter((item) => !stored.has(item.turnId)),
  };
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
        streaming: { ...streaming, status: "document" },
        documentRevision: state.documentRevision + 1,
        pushedDocuments: [...state.pushedDocuments, event.document],
      };
    case "coverage.updated":
      return {
        ...state,
        session: {
          ...session,
          stage_states: { ...session.stage_states, [event.stage.stage]: event.stage },
        },
      };
    case "stage.changed":
      return { ...state, session: { ...session, current_stage: event.to_stage } };
    case "review.required":
      return { ...state, session: { ...session, pending_human_review: event.review } };
    case "turn.completed":
      // The output tells where the session stands, even when no stage event came (another tab
      // moved it) and the reload that follows fails. The message sent belongs to the stage the
      // turn processed.
      return {
        ...state,
        session: {
          ...session,
          current_stage: event.output.current_stage,
          pending_human_review: event.output.pending_review,
        },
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
    case "error":
      return failTurn(state, {
        // A conflict needs the user to read the stored session again; anything else can be retried.
        code: event.code === "conflict" ? codeForConflict(event.reason) : "llm_error",
        message: event.message,
      });
  }
}

/**
 * The documents changed in a way no turn pushed: panels read them again. The versions pushed
 * stay: each is stored, and a read that fails must not take them off the screen.
 */
function documentsChanged(state: WorkspaceState): Partial<WorkspaceState> {
  return {
    documentRevision: state.documentRevision + 1,
    documentFetch: state.documentFetch + 1,
  };
}

/** Pure reducer applying user actions and streamed turn events to the workspace. */
export function workspaceReducer(state: WorkspaceState, action: WorkspaceAction): WorkspaceState {
  switch (action.type) {
    case "snapshot.loaded":
      return {
        ...state,
        session: action.snapshot.session,
        messages: chatMessages(action.snapshot.messages),
        ...(action.documentsKnown ? {} : documentsChanged(state)),
        ...withoutStored(state, action.snapshot),
      };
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
        restored: state.restored.filter((item) => action.draft.includes(item.content)),
      };
    case "draft.restored":
      return {
        ...state,
        // The message is in the composer now: its pending bubble would show it twice.
        messages: state.messages.filter((message) => !message.local),
        draft: restoredDraft(action.content, state.draft),
        draftStage: null,
        restored: action.turnId
          ? [
              ...state.restored.filter((item) => item.turnId !== action.turnId),
              { turnId: action.turnId, content: action.content },
            ]
          : state.restored,
      };
  }
}
