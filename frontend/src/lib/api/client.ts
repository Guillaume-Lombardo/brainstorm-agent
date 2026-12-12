import type {
  BacklogExport,
  Benchmark,
  CreateSessionResponse,
  DocumentDiff,
  ExportFormat,
  FeatureSelection,
  QuestionAnswer,
  ResearchEvent,
  ResearchHistory,
  ReviewAction,
  SessionOverview,
  SessionPage,
  SessionPatch,
  SessionSnapshot,
  Stage,
  StepDocument,
  TurnEvent,
} from "@/lib/backend/types";

import { apiErrorFromResponse } from "./errors";
import { parseResearchEvents, parseTurnEvents } from "./sse";

const BASE = "/api/backend/sessions";

async function send(path: string, init: RequestInit = {}): Promise<Response> {
  const response = await fetch(path, {
    ...init,
    headers: {
      accept: "application/json",
      ...(init.body ? { "content-type": "application/json" } : {}),
    },
    cache: "no-store",
  });
  if (!response.ok) {
    throw await apiErrorFromResponse(response);
  }
  return response;
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  return (await (await send(path, init)).json()) as T;
}

const sessionPath = (sessionId: string) => `${BASE}/${encodeURIComponent(sessionId)}`;
const stagePath = (sessionId: string, stage: Stage) =>
  `${sessionPath(sessionId)}/stages/${encodeURIComponent(stage)}`;
const researchPath = (sessionId: string) => `${sessionPath(sessionId)}/research`;

async function* streamEvents<T>(
  path: string,
  parse: (stream: ReadableStream<Uint8Array>) => AsyncGenerator<T>,
  signal?: AbortSignal,
  body?: object,
): AsyncGenerator<T> {
  const response = await fetch(path, {
    method: "POST",
    headers: {
      accept: "text/event-stream",
      ...(body ? { "content-type": "application/json" } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
    signal,
  });
  if (!response.ok || !response.body) {
    throw await apiErrorFromResponse(response);
  }
  yield* parse(response.body);
}

/** Browser-side client of the Next.js proxy (`/api/backend/*`). */
export const api = {
  listSessions(includeArchived: boolean): Promise<SessionPage> {
    return request(`${BASE}${includeArchived ? "?archived=include" : ""}`);
  },
  createSession(title: string): Promise<CreateSessionResponse> {
    return request(BASE, { method: "POST", body: JSON.stringify({ title }) });
  },
  updateSession(sessionId: string, patch: SessionPatch): Promise<SessionOverview> {
    return request(sessionPath(sessionId), { method: "PATCH", body: JSON.stringify(patch) });
  },
  getSession(sessionId: string): Promise<SessionSnapshot> {
    return request(sessionPath(sessionId));
  },
  listDocuments(sessionId: string, stage: Stage): Promise<StepDocument[]> {
    return request(`${stagePath(sessionId, stage)}/documents`);
  },
  documentDiff(sessionId: string, stage: Stage, from: number, to: number): Promise<DocumentDiff> {
    return request(`${stagePath(sessionId, stage)}/documents/diff?from=${from}&to=${to}`);
  },
  submitReview(
    sessionId: string,
    input: { stage: Stage; action: ReviewAction; note?: string; requested_at?: string },
  ): Promise<SessionOverview> {
    return request(`${sessionPath(sessionId)}/review`, {
      method: "POST",
      body: JSON.stringify(input),
    });
  },
  reopenStage(sessionId: string, stage: Stage): Promise<SessionOverview> {
    return request(`${stagePath(sessionId, stage)}/reopen`, { method: "POST" });
  },
  editField(
    sessionId: string,
    stage: Stage,
    field: string,
    value: unknown,
  ): Promise<SessionOverview> {
    return request(`${stagePath(sessionId, stage)}/fields/${encodeURIComponent(field)}`, {
      method: "PATCH",
      body: JSON.stringify({ value }),
    });
  },
  addComment(
    sessionId: string,
    input: { stage: Stage; section: string; body: string },
  ): Promise<SessionOverview> {
    return request(`${sessionPath(sessionId)}/comments`, {
      method: "POST",
      body: JSON.stringify(input),
    });
  },
  getDeliveryPlan(sessionId: string): Promise<BacklogExport> {
    return request(`${sessionPath(sessionId)}/delivery-plan`);
  },
  /** Fetch an export; errors (409 for an unready delivery plan) become `ApiError`s. */
  async downloadExport(
    sessionId: string,
    format: ExportFormat,
  ): Promise<{ blob: Blob; filename: string }> {
    const response = await send(`${sessionPath(sessionId)}/export/${format}`);
    const disposition = response.headers.get("content-disposition") ?? "";
    const filename = /filename="([^"]+)"/.exec(disposition)?.[1] ?? `export-${format}`;
    return { blob: await response.blob(), filename };
  },
  /**
   * Send a message and the options chosen for open questions, written while `stage` was
   * shown: the backend refuses it once the session moved on. Yield the turn's typed events.
   */
  sendMessage(
    sessionId: string,
    turn: { message: string; answers: QuestionAnswer[]; stage: Stage },
    signal?: AbortSignal,
  ): AsyncGenerator<TurnEvent> {
    return streamEvents(`${sessionPath(sessionId)}/turns`, parseTurnEvents, signal, turn);
  },
  /** Let the assistant start a stage; same events as a message. */
  openStage(sessionId: string, stage: Stage, signal?: AbortSignal): AsyncGenerator<TurnEvent> {
    return streamEvents(`${stagePath(sessionId, stage)}/opening`, parseTurnEvents, signal, {});
  },
  getResearch(sessionId: string): Promise<ResearchHistory> {
    return request(researchPath(sessionId));
  },
  startResearch(sessionId: string, signal?: AbortSignal): AsyncGenerator<ResearchEvent> {
    return streamEvents(researchPath(sessionId), parseResearchEvents, signal);
  },
  selectFeatures(
    sessionId: string,
    benchmarkId: string,
    selection: FeatureSelection,
  ): Promise<Benchmark> {
    return request(`${researchPath(sessionId)}/${encodeURIComponent(benchmarkId)}/selection`, {
      method: "PATCH",
      body: JSON.stringify(selection),
    });
  },
};
