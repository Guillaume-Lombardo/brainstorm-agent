import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";

import { api } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import type {
  OpenQuestionItem,
  SessionOverview,
  SessionSnapshot,
  Stage,
  StepDocument,
  TurnEvent,
} from "@/lib/backend/types";
import { questionFixture, sessionFixture, stageStateFixture, turnFixture } from "@/test/fixtures";

import { REFRESH_LIMIT_MS } from "./session-requests";
import { Workspace } from "./workspace";

/** Renders below the `lg` breakpoint: jsdom's default window is 1024px wide, a large screen. */
function onSmallScreen(): void {
  vi.stubGlobal("matchMedia", () => ({
    matches: false,
    addEventListener: () => {},
    removeEventListener: () => {},
  }));
  onTestFinished(() => {
    vi.unstubAllGlobals();
  });
}

/** How the benchmark panel reads the session again after a change or a refusal. */
const benchmarkPanel = vi.hoisted(() => ({
  changed: undefined as (() => Promise<boolean>) | undefined,
  /** Whether its buttons, "Read again" among them, are disabled. */
  disabled: false,
}));
/** A benchmark panel holding what the user picked, as the real one holds its selection. */
vi.mock("./research-panel", async () => {
  const { useState } = await import("react");
  return {
    ResearchPanel: ({
      onChanged,
      disabled,
    }: {
      onChanged: () => Promise<boolean>;
      disabled: boolean;
    }) => {
      benchmarkPanel.changed = onChanged;
      benchmarkPanel.disabled = disabled;
      const [picked, setPicked] = useState(false);
      return (
        <label>
          <input type="checkbox" checked={picked} onChange={() => setPicked(!picked)} />
          Benchmark panel
        </label>
      );
    },
  };
});
/** What the document panel reports: the latest version of its stage is not on screen. */
const documentBehind = vi.hoisted(() => ({
  value: false,
  ahead: false,
  stored: undefined as number | undefined,
  review: undefined as string | undefined,
  pushed: [] as StepDocument[],
  chatQuestions: [] as string[],
  /** Reports, as the panel would, a version on screen newer than the session knows. */
  aheadNow: undefined as (() => void) | undefined,
  comment: undefined as ((section: string, body: string) => Promise<boolean>) | undefined,
  comments: [] as unknown[],
  dropped: 0,
}));
vi.mock("./document-panel", async () => {
  const { useEffect } = await import("react");
  return {
    DocumentPanel: ({
      onBehind,
      onAhead,
      stored,
      review,
      pushed = [],
      chatQuestions = [],
      onComment,
      comments,
      aheadDropped,
    }: {
      onBehind?: (behind: boolean) => void;
      onAhead?: () => void;
      stored?: number;
      review?: string;
      pushed?: StepDocument[];
      chatQuestions?: string[];
      onComment?: (section: string, body: string) => Promise<boolean>;
      comments?: unknown[];
      aheadDropped?: number;
    }) => {
      documentBehind.dropped = aheadDropped ?? 0;
      documentBehind.comment = onComment;
      documentBehind.comments = comments ?? [];
      documentBehind.stored = stored;
      documentBehind.review = review;
      documentBehind.pushed = pushed;
      documentBehind.chatQuestions = chatQuestions;
      documentBehind.aheadNow = onAhead;
      useEffect(() => onBehind?.(documentBehind.value), [onBehind]);
      useEffect(() => {
        if (documentBehind.ahead) onAhead?.();
      }, [onAhead]);
      return null;
    },
  };
});

const PITCH = "stage_0_pitch";
const PROBLEM = "stage_1_problem_framing";
const pitching = sessionFixture();
const framing = sessionFixture({
  current_stage: PROBLEM,
  stage_states: { stage_0_pitch: stageStateFixture(PITCH, { stage_is_clear_enough: true }) },
});
const opened: SessionOverview = {
  ...framing,
  stage_states: { ...framing.stage_states, [PROBLEM]: stageStateFixture(PROBLEM) },
};

const pitchTurns = [
  turnFixture({ id: "u1", content: "My pitch" }),
  turnFixture({ id: "a1", role: "assistant", content: "Pitch understood" }),
];
const openingTurn = turnFixture({
  id: "a2",
  role: "assistant",
  content: "Prepared proposals",
  stage: PROBLEM,
});

/** Sessions the backend would store, in the order the workspace loads them. */
function stored(...snapshots: SessionSnapshot[]) {
  const load = vi.spyOn(api, "getSession");
  for (const snapshot of snapshots) {
    load.mockResolvedValueOnce(snapshot);
  }
}

async function* turn(stage: Stage, next: Stage, reply: string): AsyncGenerator<TurnEvent> {
  yield { type: "turn.started", turn_id: `t-${stage}-${reply}`, stage };
  yield {
    type: "turn.completed",
    language: "en",
    turn_id: `t-${stage}-${reply}`,
    output: {
      session_id: pitching.session_id,
      assistant_message: reply,
      current_stage: next,
      processed_stage: stage,
      next_stage: next === stage ? null : next,
      pending_review: null,
      requires_human_review: false,
      stage_clear_enough: next !== stage,
      step_markdown: "",
      summary: "",
      transition_decision_reason: "",
      prompt_tokens: 0,
      completion_tokens: 0,
    },
  };
}

async function send(message: string, name = "Send") {
  await userEvent.type(await screen.findByLabelText("Message"), message);
  await userEvent.click(screen.getByRole("button", { name }));
}

describe("Workspace stage opening", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("opens the next stage by itself after an automatic transition, once", async () => {
    stored(
      { session: pitching, messages: [] },
      { session: framing, messages: pitchTurns },
      { session: opened, messages: [...pitchTurns, openingTurn] },
    );
    const sendMessage = vi
      .spyOn(api, "sendMessage")
      .mockImplementation(() => turn(PITCH, PROBLEM, "Pitch understood"));
    const openStage = vi
      .spyOn(api, "openStage")
      .mockImplementation(() => turn(PROBLEM, PROBLEM, "Prepared proposals"));
    render(<Workspace sessionId={pitching.session_id} />);
    await send("My pitch");

    expect(await screen.findByText("Prepared proposals")).toBeVisible();
    expect(screen.getByRole("separator", { name: "New stage 1. Problem framing" })).toBeVisible();
    await waitFor(() => expect(screen.getByRole("button", { name: "Send" })).toBeVisible());
    expect(sendMessage).toHaveBeenCalledOnce();
    expect(openStage).toHaveBeenCalledOnce();
    expect(openStage.mock.calls[0][1]).toBe(PROBLEM);
  });

  it("keeps answers queued for the previous stage, and sends those written during the opening", async () => {
    stored(
      { session: pitching, messages: [] },
      { session: framing, messages: pitchTurns },
      { session: opened, messages: [...pitchTurns, openingTurn] },
      { session: opened, messages: [...pitchTurns, openingTurn] },
    );
    const gates: (() => void)[] = [];
    const held = () => new Promise<void>((resolve) => gates.push(resolve));
    const sendMessage = vi
      .spyOn(api, "sendMessage")
      .mockImplementationOnce(async function* () {
        await held();
        yield* turn(PITCH, PROBLEM, "Pitch understood");
      })
      .mockImplementation(() => turn(PROBLEM, PROBLEM, "Noted"));
    vi.spyOn(api, "openStage").mockImplementation(async function* () {
      await held();
      yield* turn(PROBLEM, PROBLEM, "Prepared proposals");
    });
    render(<Workspace sessionId={pitching.session_id} />);
    await send("My pitch");
    await send("About the pitch", "Queue");
    gates[0]();
    expect(await screen.findByText("Preparing the stage…")).toBeVisible();
    await send("About the problem", "Queue");
    gates[1]();

    await waitFor(() => expect(sendMessage).toHaveBeenCalledTimes(2));
    expect(sendMessage.mock.calls[1][1]).toMatchObject({
      message: "About the problem",
      stage: PROBLEM,
    });
    const waiting = await screen.findByRole("region", { name: "Waiting answers" });
    expect(within(waiting).getByText("About the pitch")).toBeVisible();
  });

  it("does not start a stage when the page loads: the user does", async () => {
    stored(
      { session: framing, messages: pitchTurns },
      { session: opened, messages: [...pitchTurns, openingTurn] },
    );
    const openStage = vi
      .spyOn(api, "openStage")
      .mockImplementation(() => turn(PROBLEM, PROBLEM, "Prepared proposals"));
    render(<Workspace sessionId={pitching.session_id} />);
    const start = await screen.findByRole("button", { name: "Start this stage" });
    expect(openStage).not.toHaveBeenCalled();
    await userEvent.click(start);
    expect(await screen.findByText("Prepared proposals")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Start this stage" })).toBeNull();
  });

  it("stops saying the analysis runs as soon as the turn ends", async () => {
    const asking: SessionOverview = {
      ...opened,
      stage_states: {
        ...opened.stage_states,
        [PROBLEM]: stageStateFixture(PROBLEM, { open_questions: [questionFixture()] }),
      },
    };
    const load = vi.spyOn(api, "getSession");
    load.mockResolvedValueOnce({ session: asking, messages: [...pitchTurns, openingTurn] });
    // The read after the turn takes its time: the turn itself is over.
    let release: (snapshot: SessionSnapshot) => void = () => {};
    load.mockImplementationOnce(() => new Promise((resolve) => (release = resolve)));
    const gate: (() => void)[] = [];
    vi.spyOn(api, "sendMessage").mockImplementation(async function* () {
      yield { type: "turn.started", turn_id: "t-noted", stage: PROBLEM };
      await new Promise<void>((resolve) => gate.push(resolve));
      yield* turn(PROBLEM, PROBLEM, "Noted");
    });
    render(<Workspace sessionId={pitching.session_id} />);
    await send("About the problem");
    expect(await screen.findByText(/^Analysis running\./)).toBeVisible();

    gate[0]();

    expect(await screen.findByText("Noted")).toBeVisible();
    expect(screen.queryByText(/^Analysis running\./)).toBeNull();
    await act(async () => release({ session: asking, messages: [...pitchTurns, openingTurn] }));
  });
});

describe("Workspace layout", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    documentBehind.value = false;
    documentBehind.ahead = false;
    documentBehind.stored = undefined;
    documentBehind.dropped = 0;
  });

  it("puts the benchmark in a tab beside the document once the pitch is framed", async () => {
    const research = vi
      .spyOn(api, "getResearch")
      .mockResolvedValue({ enabled: true, benchmarks: [] });
    stored({ session: pitching, messages: pitchTurns });
    const { unmount } = render(<Workspace sessionId={pitching.session_id} />);
    expect(await screen.findByRole("tab", { name: "Document" })).toBeVisible();
    expect(screen.queryByRole("tab", { name: "Benchmark" })).not.toBeInTheDocument();
    expect(research).not.toHaveBeenCalled();
    unmount();

    stored({ session: framing, messages: pitchTurns });
    render(<Workspace sessionId={pitching.session_id} />);
    await userEvent.click(await screen.findByRole("tab", { name: "Benchmark" }));
    expect(screen.getByText("Benchmark panel")).toBeVisible();
    const conversation = screen.getByRole("region", { name: "Conversation" });
    expect(within(conversation).queryByText("Benchmark panel")).not.toBeInTheDocument();
  });

  it("keeps what the user picked in the benchmark while they read the document", async () => {
    vi.spyOn(api, "getResearch").mockResolvedValue({ enabled: true, benchmarks: [] });
    stored({ session: framing, messages: pitchTurns });
    render(<Workspace sessionId={pitching.session_id} />);
    await userEvent.click(await screen.findByRole("tab", { name: "Benchmark" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Benchmark panel" }));
    await userEvent.click(screen.getByRole("tab", { name: "Document" }));
    await userEvent.click(screen.getByRole("tab", { name: "Benchmark" }));
    expect(screen.getByRole("checkbox", { name: "Benchmark panel" })).toBeChecked();
  });

  it("holds a decision when the document takes the place of a benchmark tab that went away", async () => {
    documentBehind.value = true;
    vi.spyOn(api, "getResearch").mockResolvedValue({ enabled: true, benchmarks: [] });
    const review = {
      from_stage: PITCH,
      to_stage: PROBLEM,
      summary: "Pitch clear.",
      transition_decision_reason: "All gates passed.",
      requested_at: "2026-12-11T20:05:42.123456Z",
    } as const;
    // Meanwhile the pitch was reopened and framed again: it waits for a decision.
    stored(
      { session: framing, messages: pitchTurns },
      { session: { ...pitching, pending_human_review: review }, messages: pitchTurns },
    );
    vi.spyOn(api, "sendMessage").mockImplementation(() => turn(PROBLEM, PROBLEM, "Noted"));
    render(<Workspace sessionId={pitching.session_id} />);
    await userEvent.click(await screen.findByRole("tab", { name: "Benchmark" }));
    await send("More details");
    const approve = await screen.findByRole("button", { name: "Approve" });
    const panels = screen.getByRole("group", { name: "Panels" });
    await userEvent.click(within(panels).getByRole("button", { name: "Outputs" }));

    expect(screen.queryByRole("tab", { name: "Benchmark" })).not.toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Document" })).toHaveAttribute("aria-selected", "true");
    expect(approve).toBeDisabled();
  });

  it("unlocks the benchmark only once a session read started meanwhile succeeded", async () => {
    vi.spyOn(api, "getResearch").mockResolvedValue({ enabled: true, benchmarks: [] });
    stored({ session: framing, messages: pitchTurns });
    render(<Workspace sessionId={pitching.session_id} />);
    await userEvent.click(await screen.findByRole("tab", { name: "Benchmark" }));
    let answerFirst: (snapshot: SessionSnapshot) => void = () => undefined;
    vi.mocked(api.getSession)
      .mockReturnValueOnce(new Promise((resolve) => (answerFirst = resolve)))
      .mockRejectedValueOnce(new ApiError(503, "backend_unavailable", "Down."));
    // The benchmark was refused: it reads the session again...
    let read: Promise<boolean> | undefined;
    act(() => {
      read = benchmarkPanel.changed?.();
    });
    // ...and the document panel asks for its own read before the first one answers.
    act(() => documentBehind.aheadNow?.());
    answerFirst({ session: framing, messages: pitchTurns });
    // The later read decides what is on screen: it failed, so the benchmark stays locked.
    await expect(read).resolves.toBe(false);
  });

  it("unlocks the benchmark once a newer session read is shown, without waiting for a slow one", async () => {
    vi.spyOn(api, "getResearch").mockResolvedValue({ enabled: true, benchmarks: [] });
    stored({ session: framing, messages: pitchTurns });
    render(<Workspace sessionId={pitching.session_id} />);
    await userEvent.click(await screen.findByRole("tab", { name: "Benchmark" }));
    vi.mocked(api.getSession)
      // The benchmark's read never answers.
      .mockReturnValueOnce(new Promise(() => undefined))
      .mockResolvedValueOnce({ session: framing, messages: pitchTurns });
    let read: Promise<boolean> | undefined;
    act(() => {
      read = benchmarkPanel.changed?.();
    });
    act(() => documentBehind.aheadNow?.());
    await expect(read).resolves.toBe(true);
  });

  it.each([
    ["unlocks it", true],
    ["keeps it locked", false],
  ])(
    "reads the session again for the benchmark once a failed change replaced its read, and %s",
    async (_, readable) => {
      vi.spyOn(api, "getResearch").mockResolvedValue({ enabled: true, benchmarks: [] });
      stored({ session: framing, messages: pitchTurns });
      render(<Workspace sessionId={pitching.session_id} />);
      await userEvent.click(await screen.findByRole("tab", { name: "Benchmark" }));
      const reads = vi.mocked(api.getSession).mock.calls.length;
      let answer: (snapshot: SessionSnapshot) => void = () => undefined;
      vi.mocked(api.getSession).mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
      if (readable) {
        vi.mocked(api.getSession).mockResolvedValueOnce({ session: framing, messages: pitchTurns });
      } else {
        vi.mocked(api.getSession).mockRejectedValueOnce(
          new ApiError(503, "backend_unavailable", "Down."),
        );
      }
      vi.spyOn(api, "addComment").mockRejectedValue(
        new ApiError(503, "backend_unavailable", "Down."),
      );
      let read: Promise<boolean> | undefined;
      act(() => {
        read = benchmarkPanel.changed?.();
      });
      // A comment sent meanwhile makes that read out of date, then fails: no session is shown...
      await act(async () => {
        await documentBehind.comment?.("Facts", "Check this");
      });
      answer({ session: framing, messages: pitchTurns });
      // ...so the benchmark reads it again, and that read decides.
      await expect(read).resolves.toBe(readable);
      expect(vi.mocked(api.getSession).mock.calls.length).toBe(reads + 2);
    },
  );

  it("unlocks the benchmark once a turn sent during its session read shows the stored session", async () => {
    vi.spyOn(api, "getResearch").mockResolvedValue({ enabled: true, benchmarks: [] });
    stored({ session: framing, messages: pitchTurns });
    let finish: () => void = () => undefined;
    const finished = new Promise<void>((resolve) => (finish = resolve));
    vi.spyOn(api, "sendMessage").mockImplementation(async function* () {
      await finished;
      yield* turn(PROBLEM, PROBLEM, "Noted");
    });
    render(<Workspace sessionId={pitching.session_id} />);
    await userEvent.click(await screen.findByRole("tab", { name: "Benchmark" }));
    let answer: (snapshot: SessionSnapshot) => void = () => undefined;
    vi.mocked(api.getSession)
      .mockReturnValueOnce(new Promise((resolve) => (answer = resolve)))
      // The turn reads the stored session once it completes, on a stage open already.
      .mockResolvedValueOnce({ session: opened, messages: pitchTurns });
    let read: Promise<boolean> | undefined;
    act(() => {
      read = benchmarkPanel.changed?.();
    });
    let shown: boolean | undefined;
    void read?.then((value) => (shown = value));
    await send("More details");
    // The benchmark's read answers while the turn runs: the turn holds a newer session.
    await act(async () => {
      answer({ session: framing, messages: pitchTurns });
      await Promise.resolve();
    });
    expect(shown).toBeUndefined();
    await act(async () => {
      finish();
      await finished;
    });
    await expect(read).resolves.toBe(true);
  });

  it("reads the session again for the benchmark when the turn that replaced its read could not read it", async () => {
    vi.spyOn(api, "getResearch").mockResolvedValue({ enabled: true, benchmarks: [] });
    stored({ session: framing, messages: pitchTurns });
    let finish: () => void = () => undefined;
    const finished = new Promise<void>((resolve) => (finish = resolve));
    vi.spyOn(api, "sendMessage").mockImplementation(async function* () {
      await finished;
      yield* turn(PROBLEM, PROBLEM, "Noted");
    });
    render(<Workspace sessionId={pitching.session_id} />);
    await userEvent.click(await screen.findByRole("tab", { name: "Benchmark" }));
    const reads = vi.mocked(api.getSession).mock.calls.length;
    let answer: (snapshot: SessionSnapshot) => void = () => undefined;
    vi.mocked(api.getSession)
      .mockReturnValueOnce(new Promise((resolve) => (answer = resolve)))
      // The turn's final read fails...
      .mockRejectedValueOnce(new ApiError(503, "backend_unavailable", "Down."))
      // ...so the benchmark reads the session itself once the turn ended.
      .mockResolvedValueOnce({ session: opened, messages: pitchTurns });
    let read: Promise<boolean> | undefined;
    act(() => {
      read = benchmarkPanel.changed?.();
    });
    let shown: boolean | undefined;
    void read?.then((value) => (shown = value));
    await send("More details");
    // The benchmark's read answers while the turn runs: the turn holds a newer session.
    await act(async () => {
      answer({ session: framing, messages: pitchTurns });
      await Promise.resolve();
    });
    expect(shown).toBeUndefined();
    await act(async () => {
      finish();
      await finished;
    });
    await expect(read).resolves.toBe(true);
    expect(vi.mocked(api.getSession).mock.calls.length).toBe(reads + 3);
    // The session on screen is the stored one: the failed read no longer says anything true.
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("stops waiting for a turn that hangs, so the benchmark can read the session again", async () => {
    vi.spyOn(api, "getResearch").mockResolvedValue({ enabled: true, benchmarks: [] });
    stored({ session: framing, messages: pitchTurns });
    // The turn keeps the stream open until the user stops waiting for it.
    vi.spyOn(api, "sendMessage").mockImplementation(async function* (_id, _body, signal) {
      await new Promise((_resolve, reject) =>
        signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError"))),
      );
    });
    render(<Workspace sessionId={pitching.session_id} />);
    await userEvent.click(await screen.findByRole("tab", { name: "Benchmark" }));
    await send("More details");
    // While the turn runs, the benchmark cannot read nor save.
    expect(benchmarkPanel.disabled).toBe(true);
    vi.mocked(api.getSession).mockResolvedValue({ session: framing, messages: pitchTurns });
    await userEvent.click(screen.getByRole("button", { name: "Stop waiting for the reply" }));
    await waitFor(() => expect(benchmarkPanel.disabled).toBe(false));
    // The text the backend did not keep is back in the composer.
    expect(screen.getByRole("textbox", { name: "Message" })).toHaveValue("More details");
    let read: Promise<boolean> | undefined;
    act(() => {
      read = benchmarkPanel.changed?.();
    });
    await expect(read).resolves.toBe(true);
  });

  it("stops waiting for the read that follows a reply when it hangs", async () => {
    vi.spyOn(api, "getResearch").mockResolvedValue({ enabled: true, benchmarks: [] });
    stored({ session: framing, messages: pitchTurns });
    vi.spyOn(api, "sendMessage").mockImplementation(async function* () {
      yield* turn(PROBLEM, PROBLEM, "Noted");
    });
    render(<Workspace sessionId={pitching.session_id} />);
    await userEvent.click(await screen.findByRole("tab", { name: "Benchmark" }));
    // The reply ends, then the read of the stored session never answers.
    vi.mocked(api.getSession).mockReturnValueOnce(new Promise(() => undefined));
    await send("More details");
    expect(benchmarkPanel.disabled).toBe(true);
    vi.mocked(api.getSession).mockResolvedValue({ session: opened, messages: pitchTurns });
    await userEvent.click(screen.getByRole("button", { name: "Stop waiting for the reply" }));
    await waitFor(() => expect(benchmarkPanel.disabled).toBe(false));
    let read: Promise<boolean> | undefined;
    act(() => {
      read = benchmarkPanel.changed?.();
    });
    await expect(read).resolves.toBe(true);
  });

  it("stops waiting for the read that follows a refused turn when it hangs", async () => {
    vi.spyOn(api, "getResearch").mockResolvedValue({ enabled: true, benchmarks: [] });
    stored({ session: framing, messages: pitchTurns });
    // Another tab archived the session: the turn is refused before its stream starts.
    vi.spyOn(api, "sendMessage").mockImplementation(() => {
      throw new ApiError(409, "conflict", "The session is archived.");
    });
    render(<Workspace sessionId={pitching.session_id} />);
    await userEvent.click(await screen.findByRole("tab", { name: "Benchmark" }));
    vi.mocked(api.getSession).mockReturnValueOnce(new Promise(() => undefined));
    await send("More details");
    expect(benchmarkPanel.disabled).toBe(true);
    vi.mocked(api.getSession).mockResolvedValue({ session: framing, messages: pitchTurns });
    await userEvent.click(screen.getByRole("button", { name: "Stop waiting for the reply" }));
    await waitFor(() => expect(benchmarkPanel.disabled).toBe(false));
  });

  it("keeps out of the composer a message the backend stored before the user stopped waiting", async () => {
    stored({ session: framing, messages: pitchTurns });
    // The backend announced and stored the turn, then the reply hangs.
    vi.spyOn(api, "sendMessage").mockImplementation(async function* (_id, _body, signal) {
      yield { type: "turn.started", turn_id: "t-kept", stage: PROBLEM } as const;
      await new Promise((_resolve, reject) =>
        signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError"))),
      );
    });
    render(<Workspace sessionId={pitching.session_id} />);
    await send("More details");
    vi.mocked(api.getSession).mockResolvedValue({
      session: framing,
      messages: [...pitchTurns, turnFixture({ id: "t-kept", content: "More details" })],
    });
    await userEvent.click(screen.getByRole("button", { name: "Stop waiting for the reply" }));
    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: "Stop waiting for the reply" }),
      ).not.toBeInTheDocument(),
    );
    // Sent again, it would be stored twice.
    expect(screen.getByRole("textbox", { name: "Message" })).toHaveValue("");
  });

  it("takes back out of the composer a message a later read shows stored", async () => {
    vi.spyOn(api, "getResearch").mockResolvedValue({ enabled: true, benchmarks: [] });
    stored({ session: framing, messages: pitchTurns });
    // The backend announced the turn, then the reply hangs.
    vi.spyOn(api, "sendMessage").mockImplementation(async function* (_id, _body, signal) {
      yield { type: "turn.started", turn_id: "t-kept", stage: PROBLEM } as const;
      await new Promise((_resolve, reject) =>
        signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError"))),
      );
    });
    render(<Workspace sessionId={pitching.session_id} />);
    await userEvent.click(await screen.findByRole("tab", { name: "Benchmark" }));
    await send("More details");
    // The read after the reply hangs too: the user stops waiting for it as well.
    vi.mocked(api.getSession).mockReturnValueOnce(new Promise(() => undefined));
    await userEvent.click(screen.getByRole("button", { name: "Stop waiting for the reply" }));
    await userEvent.click(screen.getByRole("button", { name: "Stop waiting for the reply" }));
    const composer = screen.getByRole("textbox", { name: "Message" });
    // Nothing tells yet whether the backend kept it: the text is given back.
    await waitFor(() => expect(composer).toHaveValue("More details"));
    vi.mocked(api.getSession).mockResolvedValue({
      session: framing,
      messages: [...pitchTurns, turnFixture({ id: "t-kept", content: "More details" })],
    });
    await act(async () => {
      await benchmarkPanel.changed?.();
    });
    // The next read shows it stored: sent again, it would be stored twice.
    expect(composer).toHaveValue("");
  });

  it("takes back out of the composer a message the read after a click shows stored", async () => {
    const question = questionFixture();
    const asking: SessionOverview = {
      ...pitching,
      stage_states: { [PITCH]: stageStateFixture(PITCH, { open_questions: [question] }) },
    };
    stored({ session: asking, messages: pitchTurns });
    vi.spyOn(api, "sendMessage")
      // The backend announced the turn, then the reply hangs.
      .mockImplementationOnce(async function* (_id, _body, signal) {
        yield { type: "turn.started", turn_id: "t-kept", stage: PITCH } as const;
        await new Promise((_resolve, reject) =>
          signal?.addEventListener("abort", () =>
            reject(new DOMException("Aborted", "AbortError")),
          ),
        );
      })
      .mockImplementation(() => turn(PITCH, PITCH, "Noted"));
    render(<Workspace sessionId={pitching.session_id} />);
    await send("More details");
    vi.mocked(api.getSession).mockReturnValueOnce(new Promise(() => undefined));
    await userEvent.click(screen.getByRole("button", { name: "Stop waiting for the reply" }));
    await userEvent.click(screen.getByRole("button", { name: "Stop waiting for the reply" }));
    const composer = screen.getByRole("textbox", { name: "Message" });
    await waitFor(() => expect(composer).toHaveValue("More details"));
    vi.mocked(api.getSession).mockResolvedValue({
      session: pitching,
      messages: [...pitchTurns, turnFixture({ id: "t-kept", content: "More details" })],
    });
    // A click sends the answer only: the text stays in the composer until a read tells.
    const options = screen.getByRole("region", { name: "Questions to answer" });
    await userEvent.click(within(options).getByRole("button", { name: "No" }));
    await waitFor(() => expect(composer).toHaveValue(""));
  });

  it("reads the session at once for a benchmark waiting on a turn whose stopped read hung", async () => {
    vi.spyOn(api, "getResearch").mockResolvedValue({ enabled: true, benchmarks: [] });
    stored({ session: framing, messages: pitchTurns });
    vi.spyOn(api, "sendMessage").mockImplementation(async function* () {
      yield* turn(PROBLEM, PROBLEM, "Noted");
    });
    render(<Workspace sessionId={pitching.session_id} />);
    await userEvent.click(await screen.findByRole("tab", { name: "Benchmark" }));
    let answer: (snapshot: SessionSnapshot) => void = () => undefined;
    vi.mocked(api.getSession)
      // The benchmark's read, replaced by the turn...
      .mockReturnValueOnce(new Promise((resolve) => (answer = resolve)))
      // ...whose own read never answers.
      .mockReturnValueOnce(new Promise(() => undefined))
      .mockResolvedValue({ session: opened, messages: pitchTurns });
    let read: Promise<boolean> | undefined;
    act(() => {
      read = benchmarkPanel.changed?.();
    });
    await send("More details");
    await act(async () => {
      answer({ session: framing, messages: pitchTurns });
      await Promise.resolve();
    });
    await userEvent.click(screen.getByRole("button", { name: "Stop waiting for the reply" }));
    // No three-minute wait for the read nobody waits for any more.
    await expect(read).resolves.toBe(true);
  });

  it("shows no error for a read that a turn replaced and that failed after the turn ended", async () => {
    vi.spyOn(api, "getResearch").mockResolvedValue({ enabled: true, benchmarks: [] });
    stored({ session: framing, messages: pitchTurns });
    vi.spyOn(api, "sendMessage").mockImplementation(async function* () {
      yield* turn(PROBLEM, PROBLEM, "Noted");
    });
    render(<Workspace sessionId={pitching.session_id} />);
    await userEvent.click(await screen.findByRole("tab", { name: "Benchmark" }));
    let fail: (error: unknown) => void = () => undefined;
    vi.mocked(api.getSession)
      .mockReturnValueOnce(new Promise((_resolve, reject) => (fail = reject)))
      .mockResolvedValueOnce({ session: opened, messages: pitchTurns });
    let read: Promise<boolean> | undefined;
    act(() => {
      read = benchmarkPanel.changed?.();
    });
    await send("More details");
    await expect(read).resolves.toBe(true);
    // The benchmark's first read fails only now: the session the turn read stays on screen.
    await act(async () => {
      fail(new ApiError(503, "backend_unavailable", "Down."));
      await Promise.resolve();
    });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("gives up waiting for a turn that hangs, so the benchmark offers to read again", async () => {
    vi.spyOn(api, "getResearch").mockResolvedValue({ enabled: true, benchmarks: [] });
    stored({ session: framing, messages: pitchTurns });
    // The turn keeps the stream open and never ends.
    vi.spyOn(api, "sendMessage").mockImplementation(async function* () {
      await new Promise(() => undefined);
    });
    render(<Workspace sessionId={pitching.session_id} />);
    await userEvent.click(await screen.findByRole("tab", { name: "Benchmark" }));
    await send("More details");
    vi.useFakeTimers();
    try {
      let read: Promise<boolean> | undefined;
      act(() => {
        read = benchmarkPanel.changed?.();
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(REFRESH_LIMIT_MS);
      });
      await expect(read).resolves.toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([
    ["unlocks it once its read shows the stored session", true],
    ["keeps it locked when its read fails", false],
  ])(
    "reads the session for the benchmark only after a turn already running ended, and %s",
    async (_name, readable) => {
      vi.spyOn(api, "getResearch").mockResolvedValue({ enabled: true, benchmarks: [] });
      stored({ session: framing, messages: pitchTurns });
      let finish: () => void = () => undefined;
      const finished = new Promise<void>((resolve) => (finish = resolve));
      vi.spyOn(api, "sendMessage").mockImplementation(async function* () {
        await finished;
        yield* turn(PROBLEM, PROBLEM, "Noted");
      });
      render(<Workspace sessionId={pitching.session_id} />);
      await userEvent.click(await screen.findByRole("tab", { name: "Benchmark" }));
      // The turn is sent first and runs while the benchmark is saved.
      await send("More details");
      const reads = vi.mocked(api.getSession).mock.calls.length;
      // The stage the turn reached is open already: no opening follows the turn.
      vi.mocked(api.getSession).mockResolvedValueOnce({ session: opened, messages: pitchTurns });
      if (readable) {
        vi.mocked(api.getSession).mockResolvedValueOnce({ session: opened, messages: pitchTurns });
      } else {
        vi.mocked(api.getSession).mockRejectedValueOnce(
          new ApiError(503, "backend_unavailable", "Down."),
        );
      }
      let shown: boolean | undefined;
      act(() => {
        void benchmarkPanel.changed?.().then((value) => (shown = value));
      });
      await act(async () => {
        await Promise.resolve();
      });
      // A read now would hold the session from before the turn, and replace its message.
      expect(vi.mocked(api.getSession).mock.calls.length).toBe(reads);
      expect(shown).toBeUndefined();
      expect(screen.getByText("More details")).toBeInTheDocument();
      await act(async () => {
        finish();
        await finished;
      });
      // The turn reads the stored session, then the benchmark reads it again.
      await waitFor(() => expect(shown).toBe(readable));
      expect(vi.mocked(api.getSession).mock.calls.length).toBe(reads + 2);
    },
  );

  it("waits for the turns chained after the turn that ended before unlocking the benchmark", async () => {
    vi.spyOn(api, "getResearch").mockResolvedValue({ enabled: true, benchmarks: [] });
    stored({ session: framing, messages: pitchTurns });
    vi.spyOn(api, "sendMessage").mockImplementation(() => turn(PROBLEM, PROBLEM, "Noted"));
    let open: () => void = () => undefined;
    const opening = new Promise<void>((resolve) => (open = resolve));
    vi.spyOn(api, "openStage").mockImplementation(async function* () {
      await opening;
      yield* turn(PROBLEM, PROBLEM, "Prepared proposals");
    });
    render(<Workspace sessionId={pitching.session_id} />);
    await userEvent.click(await screen.findByRole("tab", { name: "Benchmark" }));
    const reads = vi.mocked(api.getSession).mock.calls.length;
    vi.mocked(api.getSession)
      // The benchmark's own read, replaced by the turn sent next: it never answers.
      .mockReturnValueOnce(new Promise(() => undefined))
      // The turn ends on a stage not opened yet: its opening follows.
      .mockResolvedValueOnce({ session: framing, messages: pitchTurns })
      // The opening's final read fails...
      .mockRejectedValueOnce(new ApiError(503, "backend_unavailable", "Down."))
      // ...and the benchmark reads the session once the chain ended.
      .mockResolvedValueOnce({ session: opened, messages: [...pitchTurns, openingTurn] });
    let shown: boolean | undefined;
    act(() => {
      void benchmarkPanel.changed?.().then((value) => (shown = value));
    });
    await send("More details");
    await waitFor(() => expect(api.openStage).toHaveBeenCalledOnce());
    // The turn's read showed a session the opening is about to change: the panel stays locked.
    await act(async () => {
      await Promise.resolve();
    });
    expect(shown).toBeUndefined();
    await act(async () => {
      open();
      await opening;
    });
    await waitFor(() => expect(shown).toBe(true));
    expect(vi.mocked(api.getSession).mock.calls.length).toBe(reads + 4);
  });

  it("unlocks the benchmark once a change shows the session, its session read still unanswered", async () => {
    vi.spyOn(api, "getResearch").mockResolvedValue({ enabled: true, benchmarks: [] });
    stored({ session: framing, messages: pitchTurns });
    render(<Workspace sessionId={pitching.session_id} />);
    await userEvent.click(await screen.findByRole("tab", { name: "Benchmark" }));
    // The benchmark's read never answers.
    vi.mocked(api.getSession).mockReturnValueOnce(new Promise(() => undefined));
    vi.spyOn(api, "addComment").mockResolvedValue(framing);
    let read: Promise<boolean> | undefined;
    act(() => {
      read = benchmarkPanel.changed?.();
    });
    // A comment sent meanwhile answers with the stored session: it is on screen.
    await act(async () => {
      await documentBehind.comment?.("Facts", "Check this");
    });
    await expect(read).resolves.toBe(true);
  });

  it("keeps the benchmark locked through an approval's stage opening and its final read", async () => {
    const nextStage = "stage_2_user_story_mapping";
    const underReview = {
      ...opened,
      pending_human_review: {
        from_stage: PROBLEM,
        to_stage: nextStage,
        summary: "Problem framed.",
        transition_decision_reason: "All gates passed.",
        requested_at: "2026-12-11T20:05:42.123456Z",
      },
    } as const;
    const approved: SessionOverview = { ...opened, current_stage: nextStage };
    const snapshot: SessionSnapshot = {
      session: {
        ...approved,
        stage_states: { ...opened.stage_states, [nextStage]: stageStateFixture(nextStage) },
      },
      messages: pitchTurns,
    };
    const opening = Promise.withResolvers<void>();
    const finalRead = Promise.withResolvers<SessionSnapshot>();
    vi.spyOn(api, "getResearch").mockResolvedValue({ enabled: true, benchmarks: [] });
    vi.spyOn(api, "submitReview").mockResolvedValue(approved);
    const openStage = vi.spyOn(api, "openStage").mockImplementation(async function* () {
      await opening.promise;
      yield* turn(nextStage, nextStage, "Prepared the story map");
    });
    const load = vi
      .spyOn(api, "getSession")
      .mockResolvedValueOnce({ session: underReview, messages: pitchTurns })
      .mockReturnValueOnce(new Promise(() => undefined))
      .mockReturnValueOnce(finalRead.promise);
    render(<Workspace sessionId={pitching.session_id} />);
    await userEvent.click(await screen.findByRole("tab", { name: "Benchmark" }));

    let shown: boolean | undefined;
    act(() => {
      void benchmarkPanel.changed?.().then((value) => (shown = value));
    });
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    expect(openStage).toHaveBeenCalledOnce();
    expect(load).toHaveBeenCalledTimes(2);
    expect(shown).toBeUndefined();

    await act(async () => opening.resolve());
    expect(load).toHaveBeenCalledTimes(3);
    expect(shown).toBeUndefined();

    await act(async () => finalRead.resolve(snapshot));
    expect(shown).toBe(true);
  });

  it("reads the session for the benchmark only after a change already running answered", async () => {
    vi.spyOn(api, "getResearch").mockResolvedValue({ enabled: true, benchmarks: [] });
    stored({ session: framing, messages: pitchTurns });
    render(<Workspace sessionId={pitching.session_id} />);
    await userEvent.click(await screen.findByRole("tab", { name: "Benchmark" }));
    const reads = vi.mocked(api.getSession).mock.calls.length;
    let commented: (session: typeof framing) => void = () => undefined;
    vi.spyOn(api, "addComment").mockReturnValue(new Promise((resolve) => (commented = resolve)));
    let answer: (snapshot: SessionSnapshot) => void = () => undefined;
    vi.mocked(api.getSession).mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
    // A comment sent just before the benchmark was saved...
    let sent: Promise<unknown> | undefined;
    act(() => {
      sent = documentBehind.comment?.("Facts", "Check this");
    });
    let shown: boolean | undefined;
    act(() => {
      void benchmarkPanel.changed?.().then((value) => (shown = value));
    });
    // ...answers with the session from before the benchmark: the benchmark reads it after.
    expect(vi.mocked(api.getSession).mock.calls.length).toBe(reads);
    await act(async () => {
      commented(framing);
      await sent;
    });
    expect(vi.mocked(api.getSession).mock.calls.length).toBe(reads + 1);
    expect(shown).toBeUndefined();
    await act(async () => {
      answer({ session: framing, messages: pitchTurns });
      await Promise.resolve();
    });
    await waitFor(() => expect(shown).toBe(true));
  });

  it("works in browsers without Promise.withResolvers, such as Safari 17.3", async () => {
    vi.spyOn(api, "getResearch").mockResolvedValue({ enabled: true, benchmarks: [] });
    stored({ session: framing, messages: pitchTurns });
    const withResolvers = Object.getOwnPropertyDescriptor(Promise, "withResolvers");
    Reflect.deleteProperty(Promise, "withResolvers");
    try {
      render(<Workspace sessionId={pitching.session_id} />);
      await userEvent.click(await screen.findByRole("tab", { name: "Benchmark" }));
      vi.mocked(api.getSession).mockResolvedValueOnce({ session: framing, messages: pitchTurns });
      let read: Promise<boolean> | undefined;
      act(() => {
        read = benchmarkPanel.changed?.();
      });
      await expect(read).resolves.toBe(true);
    } finally {
      if (withResolvers) {
        Object.defineProperty(Promise, "withResolvers", withResolvers);
      }
    }
  });

  it("offers no benchmark tab where the deployment does not search the web", async () => {
    const research = vi
      .spyOn(api, "getResearch")
      .mockResolvedValue({ enabled: false, benchmarks: [] });
    stored({ session: framing, messages: pitchTurns });
    render(<Workspace sessionId={pitching.session_id} />);
    await waitFor(() => expect(research).toHaveBeenCalled());
    expect(await screen.findByRole("tab", { name: "Document" })).toBeVisible();
    expect(screen.queryByRole("tab", { name: "Benchmark" })).not.toBeInTheDocument();
  });

  it("localizes only the initial stock welcome after the session changes language", async () => {
    const welcome =
      "Describe your project in a few sentences: what it is, who it is for and why now. Free-form notes are fine.";
    stored({
      session: { ...pitching, language: "fr" },
      messages: [
        turnFixture({ role: "assistant", content: welcome }),
        turnFixture({ id: "u2", content: welcome }),
        turnFixture({ id: "a3", role: "assistant", content: "Welcome to my project." }),
      ],
    });
    render(<Workspace sessionId={pitching.session_id} />);
    expect(await screen.findByText(/^Présentez votre projet en quelques phrases/)).toBeVisible();
    expect(screen.getByText(welcome)).toHaveAttribute("data-role", "user");
    expect(screen.getByText("Welcome to my project.")).toBeVisible();
  });

  it("uses the session language throughout the workspace without changing preferences", async () => {
    stored({ session: { ...pitching, language: "fr" }, messages: pitchTurns });
    render(<Workspace sessionId={pitching.session_id} />);
    const stages = await screen.findByRole("navigation", { name: "Étapes" });
    expect(stages.closest("[lang]")).toHaveAttribute("lang", "fr");
    expect(screen.getByRole("button", { name: "Envoyer" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Exporter" })).toBeVisible();
    expect(screen.getByRole("radiogroup", { name: "Thème" })).toBeVisible();
    expect(
      screen.queryByRole("button", { name: /Switch to English|Passer en français/ }),
    ).toBeNull();
  });

  it("keeps pending and replacement questions out of the document while a turn runs", async () => {
    const questions = ["One?", "Two?", "Three?", "Four?", "Five?", "Six?"].map((question) =>
      questionFixture({ id: question, question, field: "pitch_summary", options: [] }),
    );
    const session = {
      ...pitching,
      stage_states: { [PITCH]: stageStateFixture(PITCH, { open_questions: questions }) },
    };
    const messages = [turnFixture({ role: "assistant", content: "One? Two? Three?" })];
    stored({ session, messages });
    vi.spyOn(api, "sendMessage").mockImplementation(async function* () {
      yield { type: "turn.started", stage: PITCH, turn_id: "running" } as const;
      await new Promise(() => undefined);
    });
    render(<Workspace sessionId={pitching.session_id} />);
    const panel = within(await screen.findByRole("region", { name: "Questions to answer" }));
    await userEvent.click(panel.getByRole("button", { name: "I don't know yet — One?" }));
    await userEvent.click(panel.getByRole("button", { name: "I don't know yet — Two?" }));
    expect(documentBehind.chatQuestions.toSorted()).toEqual(
      ["One?", "Two?", "Three?", "Four?", "Five?"].toSorted(),
    );
    expect(panel.queryByText("Three?")).toBeNull();
    expect(panel.getByRole("button", { name: "Question 3" })).toBeVisible();
    expect(panel.getByText("Four?")).toBeVisible();
    expect(panel.getByText("Five?")).toBeVisible();
  });

  it("keeps an unknown answer typed and attributed when resending a failed turn", async () => {
    const question = questionFixture({
      id: "gate:1234567890abcdef-11111111111111",
      field: "pitch_summary",
      options: [],
    });
    const asking = {
      ...pitching,
      stage_states: { [PITCH]: stageStateFixture(PITCH, { open_questions: [question] }) },
    };
    const renewed = {
      ...pitching,
      stage_states: {
        [PITCH]: stageStateFixture(PITCH, {
          open_questions: [{ ...question, id: "gate:1234567890abcdef-22222222222222" }],
        }),
      },
    };
    stored({ session: asking, messages: pitchTurns }, { session: renewed, messages: pitchTurns });
    const sendMessage = vi.spyOn(api, "sendMessage").mockImplementation(async function* () {
      yield { type: "error", code: "turn_failed", message: "Failed", reason: null } as const;
    });
    render(<Workspace sessionId={pitching.session_id} />);
    await userEvent.click(await screen.findByRole("button", { name: /I don't know yet/ }));
    const expected = {
      message: "",
      stage: PITCH,
      answers: [
        {
          question_id: question.id,
          question: question.question,
          field: question.field,
          stage: PITCH,
          unknown: true,
        },
      ],
    };
    expect(sendMessage.mock.calls[0][1]).toEqual(expected);
    const queue = await screen.findByRole("region", { name: "Waiting answers" });
    expect(queue).toHaveTextContent("I don't know yet");
    expect(screen.queryByRole("region", { name: "Questions to answer" })).toBeNull();
    expect(documentBehind.chatQuestions).toEqual([question.question]);
    await userEvent.click(within(queue).getByRole("button", { name: "Send now" }));
    expect(sendMessage.mock.calls[1][1]).toEqual(expected);
  });

  it("offers the answer options in the conversation and answers with one", async () => {
    const question = questionFixture({ field: "target_users" });
    const asking: SessionOverview = {
      ...pitching,
      stage_states: { [PITCH]: stageStateFixture(PITCH, { open_questions: [question] }) },
    };
    stored({ session: asking, messages: pitchTurns }, { session: pitching, messages: pitchTurns });
    const sendMessage = vi
      .spyOn(api, "sendMessage")
      .mockImplementation(() => turn(PITCH, PITCH, "Noted"));
    render(<Workspace sessionId={pitching.session_id} />);
    const conversation = await screen.findByRole("region", { name: "Conversation" });
    const options = within(conversation).getByRole("region", { name: "Questions to answer" });
    expect(screen.queryByRole("tab", { name: /Questions/ })).not.toBeInTheDocument();

    await userEvent.click(within(options).getByRole("button", { name: "No" }));
    expect([sendMessage.mock.calls[0][1].message, sendMessage.mock.calls[0][1].answers]).toEqual([
      "",
      [
        {
          question_id: question.id,
          question: question.question,
          option: "No",
          stage: PITCH,
          // The field lets the backend find the question again under a new id, never another.
          field: "target_users",
        },
      ],
    ]);
  });

  it("answers every question sharing an option with one click, in one turn", async () => {
    const shared = { options: ["Suggest answers", "Later"], recommended_option: "Suggest answers" };
    const first = questionFixture({ id: "q-1", question: "Who uses it?", ...shared });
    const second = questionFixture({ id: "q-2", question: "Which goal?", ...shared });
    const asking: SessionOverview = {
      ...pitching,
      stage_states: { [PITCH]: stageStateFixture(PITCH, { open_questions: [first, second] }) },
    };
    stored({ session: asking, messages: pitchTurns }, { session: pitching, messages: pitchTurns });
    // The turn keeps running, so the message sent stays on screen.
    const sendMessage = vi.spyOn(api, "sendMessage").mockImplementation(async function* () {
      await new Promise(() => {});
    });
    render(<Workspace sessionId={pitching.session_id} />);
    const options = await screen.findByRole("region", { name: "Questions to answer" });

    await userEvent.click(within(options).getByRole("button", { name: "Later" }));
    expect(sendMessage).toHaveBeenCalledOnce();
    expect(sendMessage.mock.calls[0][1].answers).toEqual([
      { question_id: "q-1", question: "Who uses it?", option: "Later", stage: PITCH },
      { question_id: "q-2", question: "Which goal?", option: "Later", stage: PITCH },
    ]);
    expect(await screen.findByText("Later (2 questions)")).toBeInTheDocument();
  });

  it("gives failed clicks back to the queue, not to the composer", async () => {
    const question = questionFixture();
    const asking: SessionOverview = {
      ...pitching,
      stage_states: { [PITCH]: stageStateFixture(PITCH, { open_questions: [question] }) },
    };
    stored({ session: asking, messages: pitchTurns }, { session: asking, messages: pitchTurns });
    const sendMessage = vi.spyOn(api, "sendMessage").mockImplementation(async function* () {
      yield {
        type: "error",
        code: "turn_failed",
        message: "The model failed.",
        reason: null,
      } as const;
    });
    render(<Workspace sessionId={pitching.session_id} />);
    const options = await screen.findByRole("region", { name: "Questions to answer" });
    await userEvent.click(within(options).getByRole("button", { name: "No" }));

    const queue = await screen.findByRole("region", { name: "Waiting answers" });
    expect(queue).toHaveTextContent(`${question.question} No`);
    expect(screen.getByLabelText("Message")).toHaveValue("");
    // Sent again from the queue, the click is still an answer with its stage.
    await userEvent.click(within(queue).getByRole("button", { name: "Send now" }));
    await waitFor(() => expect(sendMessage).toHaveBeenCalledTimes(2));
    expect([sendMessage.mock.calls[1][1].message, sendMessage.mock.calls[1][1].answers]).toEqual([
      "",
      [{ question_id: question.id, question: question.question, option: "No", stage: PITCH }],
    ]);
  });

  /** The two ways a backend refuses a turn: before the stream, or as its first event after it starts. */
  const refusals = {
    "before the stream": () => {
      throw new ApiError(409, "conflict", "These questions are no longer open.");
    },
    "in the stream": async function* () {
      yield { type: "turn.started", turn_id: "t-refused", stage: PITCH } as const;
      yield {
        type: "error",
        code: "conflict",
        message: "These questions are no longer open.",
        reason: "questions_closed",
      } as const;
    },
  };

  it.each(Object.entries(refusals))(
    "shows the stored questions when a click on a question closed elsewhere is refused %s",
    async (_form, refuse) => {
      const help = {
        options: ["Yes", "No", "Suggest answers"],
        help_options: [{ kind: "suggest" as const, option: "Suggest answers" }],
      };
      const closed = questionFixture({ id: "q-1", question: "Who uses it?", ...help });
      const open = questionFixture({
        id: "q-2",
        question: "Which goal?",
        options: ["Now", "Later"],
      });
      const asking = (...questions: (typeof closed)[]): SessionOverview => ({
        ...pitching,
        stage_states: { [PITCH]: stageStateFixture(PITCH, { open_questions: questions }) },
      });
      stored(
        { session: asking(closed, open), messages: pitchTurns },
        // Another tab answered the first question meanwhile.
        { session: asking(open), messages: pitchTurns },
      );
      vi.spyOn(api, "sendMessage").mockImplementation(refuse);
      render(<Workspace sessionId={pitching.session_id} />);
      const options = await screen.findByRole("region", { name: "Questions to answer" });
      await userEvent.click(
        within(options).getByRole("button", { name: "Suggest answers: Who uses it?" }),
      );

      await waitFor(() =>
        expect(screen.queryByRole("button", { name: /Who uses it\?/ })).not.toBeInTheDocument(),
      );
      expect(screen.getByRole("button", { name: "Later" })).toBeVisible();
      expect(screen.queryByRole("region", { name: "Waiting answers" })).not.toBeInTheDocument();
    },
  );

  it("shows a session archived in another tab when a typed message is refused for it", async () => {
    stored(
      { session: pitching, messages: pitchTurns },
      { session: { ...pitching, archived: true }, messages: pitchTurns },
    );
    vi.spyOn(api, "sendMessage").mockImplementation(() => {
      throw new ApiError(
        409,
        "session_archived",
        "This session is archived. Unarchive it before changing it.",
      );
    });
    render(<Workspace sessionId={pitching.session_id} />);
    await send("One more detail");

    expect(await screen.findByText("Archived session, read-only.")).toBeVisible();
    expect(screen.getByText(/This session is archived/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    expect(api.getSession).toHaveBeenCalledTimes(2);
  });

  it("keeps a draft written for a stage another tab left, and shows the stage it moved to", async () => {
    stored({ session: pitching, messages: pitchTurns }, { session: framing, messages: pitchTurns });
    const sendMessage = vi.spyOn(api, "sendMessage").mockImplementation(() => {
      throw new ApiError(
        409,
        "stage_changed",
        "The session moved to another stage meanwhile. Read it again before sending.",
      );
    });
    const openStage = vi.spyOn(api, "openStage");
    render(<Workspace sessionId={pitching.session_id} />);
    await send("A detail about the pitch");

    expect(await screen.findByText("The stage changed")).toBeVisible();
    expect(sendMessage).toHaveBeenCalledWith(
      pitching.session_id,
      { message: "A detail about the pitch", answers: [], stage: PITCH },
      expect.any(AbortSignal),
    );
    expect(api.getSession).toHaveBeenCalledTimes(2);
    expect(screen.getByLabelText("Message")).toHaveValue("A detail about the pitch");
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    // The user reads the new stage before sending the draft again: nothing starts by itself.
    expect(openStage).not.toHaveBeenCalled();
  });

  it("sends a draft for the stage it was started on, even when a read meanwhile moved on", async () => {
    stored({ session: pitching, messages: pitchTurns }, { session: framing, messages: pitchTurns });
    const sendMessage = vi.spyOn(api, "sendMessage").mockImplementation(() => {
      throw new ApiError(
        409,
        "stage_changed",
        "The session moved to another stage meanwhile. Read it again before sending.",
      );
    });
    render(<Workspace sessionId={pitching.session_id} />);
    await userEvent.type(await screen.findByLabelText("Message"), "About the pitch");
    // Another tab approved the pitch: a read started by the document panel finds the next stage.
    act(() => documentBehind.aheadNow?.());
    await waitFor(() => expect(api.getSession).toHaveBeenCalledTimes(2));
    await userEvent.click(screen.getByRole("button", { name: "Send" }));

    expect(sendMessage.mock.calls[0][1]).toMatchObject({
      message: "About the pitch",
      stage: PITCH,
    });
    expect(await screen.findByText("The stage changed")).toBeVisible();
    expect(screen.getByLabelText("Message")).toHaveValue("About the pitch");
  });

  it("shows the stored session when a change is refused because the session changed elsewhere", async () => {
    stored(
      { session: pitching, messages: pitchTurns },
      { session: { ...pitching, archived: true }, messages: pitchTurns },
    );
    vi.spyOn(api, "addComment").mockRejectedValue(
      new ApiError(
        409,
        "session_archived",
        "This session is archived. Unarchive it before changing it.",
      ),
    );
    render(<Workspace sessionId={pitching.session_id} />);
    await waitFor(() => expect(documentBehind.comment).toBeDefined());
    let saved = true;
    await act(async () => {
      saved = await documentBehind.comment!("Facts", "Name the teams.");
    });

    expect(saved).toBe(false);
    expect(await screen.findByText("Archived session, read-only.")).toBeVisible();
    expect(api.getSession).toHaveBeenCalledTimes(2);
  });

  it("gives back the clicks of a cut turn while another tab posted, for questions still open", async () => {
    const shared = { options: ["Yes", "Later"] };
    const first = questionFixture({ id: "q-1", question: "Who uses it?", ...shared });
    const second = questionFixture({ id: "q-2", question: "Which goal?", ...shared });
    const asking = (...questions: (typeof first)[]): SessionOverview => ({
      ...pitching,
      stage_states: { [PITCH]: stageStateFixture(PITCH, { open_questions: questions }) },
    });
    const otherTab = [
      turnFixture({ id: "u2", content: "Sent from another tab" }),
      turnFixture({ id: "a2", role: "assistant", content: "Goal noted" }),
    ];
    stored(
      { session: asking(first, second), messages: pitchTurns },
      // The other tab's turn answered the goal; this turn was not kept.
      { session: asking(first), messages: [...pitchTurns, ...otherTab] },
    );
    vi.spyOn(api, "sendMessage").mockImplementation(async function* () {
      yield { type: "turn.started", turn_id: "t-cut", stage: PITCH } as const;
    });
    render(<Workspace sessionId={pitching.session_id} />);
    const options = await screen.findByRole("region", { name: "Questions to answer" });
    await userEvent.click(within(options).getByRole("button", { name: "Later" }));

    const queue = await screen.findByRole("region", { name: "Waiting answers" });
    expect(queue).toHaveTextContent("Who uses it? Later");
    expect(queue).not.toHaveTextContent("Which goal?");
  });

  it("does not give back the clicks of a turn stored before its stream failed", async () => {
    const question = questionFixture({ options: ["Yes", "Later"] });
    const asking: SessionOverview = {
      ...pitching,
      stage_states: { [PITCH]: stageStateFixture(PITCH, { open_questions: [question] }) },
    };
    const kept = turnFixture({ id: "t-kept", content: "Later" });
    // Still open: the stored turn asked again, and only its id tells it was kept.
    stored(
      { session: asking, messages: pitchTurns },
      { session: asking, messages: [...pitchTurns, kept] },
    );
    vi.spyOn(api, "sendMessage").mockImplementation(async function* () {
      yield { type: "turn.started", turn_id: "t-kept", stage: PITCH } as const;
      yield {
        type: "error",
        code: "turn_failed",
        message: "The turn stopped responding.",
        reason: null,
      } as const;
    });
    render(<Workspace sessionId={pitching.session_id} />);
    const options = await screen.findByRole("region", { name: "Questions to answer" });
    await userEvent.click(within(options).getByRole("button", { name: "Later" }));

    expect(await screen.findByText("The turn stopped responding.")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Waiting answers" })).not.toBeInTheDocument();
  });

  it("does not give back the text of a turn stored before its stream broke", async () => {
    const kept = turnFixture({ id: "t-kept", content: "Sales teams" });
    stored(
      { session: pitching, messages: pitchTurns },
      { session: pitching, messages: [...pitchTurns, kept] },
    );
    vi.spyOn(api, "sendMessage").mockImplementation(async function* () {
      yield { type: "turn.started", turn_id: "t-kept", stage: PITCH } as const;
      throw new Error("network error");
    });
    render(<Workspace sessionId={pitching.session_id} />);
    await send("Sales teams");

    expect(await screen.findByText("Sales teams")).toBeInTheDocument();
    expect(screen.getByLabelText("Message")).toHaveValue("");
  });

  it("gives back the text of a turn not stored before its stream broke", async () => {
    stored(
      { session: pitching, messages: pitchTurns },
      { session: pitching, messages: pitchTurns },
    );
    vi.spyOn(api, "sendMessage").mockImplementation(async function* () {
      yield { type: "turn.started", turn_id: "t-lost", stage: PITCH } as const;
      throw new Error("network error");
    });
    render(<Workspace sessionId={pitching.session_id} />);
    await send("Sales teams");

    await waitFor(() => expect(screen.getByLabelText("Message")).toHaveValue("Sales teams"));
  });

  it("offers to read the reviewed document only while it is not on screen", async () => {
    onSmallScreen();
    const review = {
      from_stage: PITCH,
      to_stage: PROBLEM,
      summary: "Pitch clear.",
      transition_decision_reason: "All gates passed.",
      requested_at: "2026-01-01T00:00:00Z",
    } as const;
    stored({ session: { ...pitching, pending_human_review: review }, messages: pitchTurns });
    render(<Workspace sessionId={pitching.session_id} />);
    await userEvent.click(await screen.findByRole("button", { name: "Read the document" }));
    expect(screen.queryByRole("button", { name: "Read the document" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve" })).toBeInTheDocument();
  });

  it("expands fields and enables decisions only once the review version is published", async () => {
    const review = {
      from_stage: PITCH,
      to_stage: PROBLEM,
      summary: "Pitch clear.",
      transition_decision_reason: "All gates passed.",
      requested_at: "2026-12-11T20:05:42.123456Z",
    } as const;
    const document = {
      session_id: pitching.session_id,
      stage: PITCH,
      version: 2,
      summary: "Pitch clear.",
      markdown: "# Reviewed pitch",
    } satisfies StepDocument;
    stored({ session: { ...pitching, document_versions: { [PITCH]: 1 } }, messages: [] });
    const load = vi.mocked(api.getSession);
    let resolveReviewSnapshot!: (snapshot: SessionSnapshot) => void;
    load.mockReturnValueOnce(new Promise((resolve) => (resolveReviewSnapshot = resolve)));
    load.mockResolvedValueOnce({ session: opened, messages: [...pitchTurns, openingTurn] });
    const completion = Promise.withResolvers<void>();
    vi.spyOn(api, "sendMessage").mockImplementation(async function* () {
      for await (const event of turn(PITCH, PITCH, "Pitch understood")) {
        if (event.type === "turn.completed") {
          yield { type: "document.updated", document };
          yield { type: "review.required", review };
          await completion.promise;
          yield { ...event, output: { ...event.output, pending_review: review } };
        } else {
          yield event;
        }
      }
    });
    const submitReview = vi.spyOn(api, "submitReview").mockResolvedValue(framing);
    vi.spyOn(api, "openStage").mockImplementation(() =>
      turn(PROBLEM, PROBLEM, "Prepared proposals"),
    );
    render(<Workspace sessionId={pitching.session_id} />);

    await send("My pitch");

    const pendingApprove = await screen.findByRole("button", { name: "Approve" });
    expect(pendingApprove).toBeDisabled();
    expect(documentBehind.pushed).toEqual([]);
    expect(documentBehind.review).toBe("waiting-for-document");
    expect(screen.queryByText("Ready for review: Pitch")).toBeNull();
    expect(screen.getByText("Preparing Pitch for review…")).toBeVisible();

    await act(async () => completion.resolve());

    expect(documentBehind.pushed).toEqual([document]);
    expect(documentBehind.stored).toBe(document.version);
    expect(documentBehind.review).toBe("ready");
    const approve = screen.getByRole("button", { name: "Approve" });
    expect(approve).toBeEnabled();
    expect(screen.getByRole("button", { name: "Reject" })).toBeEnabled();
    expect(screen.getByRole("textbox", { name: "Message" })).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Stop waiting for the reply" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Queue" })).toBeNull();
    await userEvent.click(approve);
    expect(submitReview).toHaveBeenCalledOnce();
    expect(await screen.findByText("Prepared proposals")).toBeVisible();

    await act(async () =>
      resolveReviewSnapshot({
        session: { ...pitching, pending_human_review: review },
        messages: pitchTurns,
      }),
    );
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
  });

  it.each([
    { button: "Reject", submit: "Reject", action: "reject" },
    { button: "Request changes", submit: "Send", action: "request_changes" },
  ])("reconciles a dropped queued answer after $action", async ({ button, submit, action }) => {
    const review = {
      from_stage: PITCH,
      to_stage: PROBLEM,
      summary: "Pitch clear.",
      transition_decision_reason: "All gates passed.",
      requested_at: "2026-12-11T20:05:42.123456Z",
    } as const;
    const question = questionFixture({ question: "Which market?", options: ["Local shops"] });
    const asking = {
      ...pitching,
      stage_states: { [PITCH]: stageStateFixture(PITCH, { open_questions: [question] }) },
    };
    stored({ session: asking, messages: [] }, { session: asking, messages: pitchTurns });
    let resolveReviewSnapshot!: (snapshot: SessionSnapshot) => void;
    const afterReview = {
      session: pitching,
      messages: [
        ...pitchTurns,
        turnFixture({ id: "kept", content: "More details" }),
        turnFixture({ id: "review", role: "assistant", content: "Ready for review" }),
      ],
    };
    vi.mocked(api.getSession)
      .mockReturnValueOnce(new Promise((resolve) => (resolveReviewSnapshot = resolve)))
      .mockResolvedValueOnce(afterReview);
    let finishFirst!: () => void;
    const first = new Promise<void>((resolve) => (finishFirst = resolve));
    const sendMessage = vi
      .spyOn(api, "sendMessage")
      .mockImplementationOnce(async function* () {
        await first;
        yield* turn(PITCH, PITCH, "Pitch understood");
      })
      .mockImplementationOnce(async function* () {
        for await (const event of turn(PITCH, PITCH, "Ready for review")) {
          yield event.type === "turn.completed"
            ? { ...event, output: { ...event.output, pending_review: review } }
            : event;
        }
      });
    const submitReview = vi.spyOn(api, "submitReview").mockResolvedValue(pitching);
    const openStage = vi.spyOn(api, "openStage");
    render(<Workspace sessionId={pitching.session_id} />);

    await send("My pitch");
    await send("More details", "Queue");
    await userEvent.click(screen.getByRole("button", { name: "Local shops" }));
    finishFirst();
    await userEvent.click(await screen.findByRole("button", { name: button }));
    expect(sendMessage.mock.calls[1][1]).toMatchObject({
      message: "More details",
      answers: [{ option: "Local shops" }],
    });
    const dialog = screen.getByRole("dialog");
    if (action === "request_changes")
      await userEvent.type(within(dialog).getByRole("textbox"), "Revise");
    await userEvent.click(within(dialog).getByRole("button", { name: submit }));
    expect(submitReview).toHaveBeenCalledWith(
      pitching.session_id,
      expect.objectContaining({ action }),
    );

    expect(await screen.findByText("More details", { exact: true })).toBeVisible();
    expect(screen.queryByText(/Local shops/)).not.toBeInTheDocument();
    await act(async () =>
      resolveReviewSnapshot({
        session: { ...pitching, pending_human_review: review },
        messages: afterReview.messages,
      }),
    );
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
    expect(openStage).not.toHaveBeenCalled();
  });

  it("approves the review that was on screen", async () => {
    const review = {
      from_stage: PITCH,
      to_stage: PROBLEM,
      summary: "Pitch clear.",
      transition_decision_reason: "All gates passed.",
      requested_at: "2026-12-11T20:05:42.123456Z",
    } as const;
    stored({ session: { ...pitching, pending_human_review: review }, messages: pitchTurns });
    const submitReview = vi.spyOn(api, "submitReview").mockResolvedValue(framing);
    vi.spyOn(api, "openStage").mockImplementation(() => turn(PROBLEM, PROBLEM, "Opened"));
    render(<Workspace sessionId={pitching.session_id} />);

    await userEvent.click(await screen.findByRole("button", { name: "Approve" }));
    expect(submitReview).toHaveBeenCalledWith(pitching.session_id, {
      stage: PITCH,
      action: "approve",
      note: undefined,
      requested_at: review.requested_at,
    });
  });

  it("shows the current review when a decision on an older one is refused", async () => {
    const shown = {
      from_stage: PITCH,
      to_stage: PROBLEM,
      summary: "Pitch clear.",
      transition_decision_reason: "All gates passed.",
      requested_at: "2026-12-11T20:05:42.123456Z",
    } as const;
    const current = { ...shown, requested_at: "2026-12-11T20:07:00.000000Z" };
    stored(
      { session: { ...pitching, pending_human_review: shown }, messages: pitchTurns },
      { session: { ...pitching, pending_human_review: current }, messages: pitchTurns },
    );
    const submitReview = vi
      .spyOn(api, "submitReview")
      .mockRejectedValueOnce(new ApiError(409, "conflict", "The stage changed."))
      .mockResolvedValueOnce(framing);
    vi.spyOn(api, "openStage").mockImplementation(() => turn(PROBLEM, PROBLEM, "Opened"));
    render(<Workspace sessionId={pitching.session_id} />);

    await userEvent.click(await screen.findByRole("button", { name: "Approve" }));
    await userEvent.click(await screen.findByRole("button", { name: "Approve" }));
    expect(submitReview.mock.calls.map(([, input]) => input.requested_at)).toEqual([
      shown.requested_at,
      current.requested_at,
    ]);
  });

  it("reads the session again when the document on screen is newer than its review", async () => {
    documentBehind.ahead = true;
    const review = {
      from_stage: PITCH,
      to_stage: PROBLEM,
      summary: "Pitch clear.",
      transition_decision_reason: "All gates passed.",
    } as const;
    stored(
      {
        session: {
          ...pitching,
          pending_human_review: { ...review, requested_at: "2026-12-11T20:05:42Z" },
        },
        messages: pitchTurns,
      },
      {
        session: {
          ...pitching,
          pending_human_review: { ...review, requested_at: "2026-12-11T20:09:00Z" },
        },
        messages: pitchTurns,
      },
    );
    const submitReview = vi.spyOn(api, "submitReview").mockResolvedValue(pitching);
    render(<Workspace sessionId={pitching.session_id} />);
    await waitFor(() => expect(api.getSession).toHaveBeenCalledTimes(2));
    await userEvent.click(await screen.findByRole("button", { name: "Approve" }));
    // The decision is about the review of the version on screen, not the one first read.
    expect(submitReview.mock.calls[0][1].requested_at).toBe("2026-12-11T20:09:00Z");
  });

  it("points from the blocking readiness check to the questions in chat", async () => {
    const asked = ["technical", "scope", "ux", "security/compliance"].map((priority, index) =>
      questionFixture({
        id: `q${index}`,
        question: `Question on ${priority}?`,
        priority: priority as OpenQuestionItem["priority"],
      }),
    );
    stored({
      session: {
        ...pitching,
        stage_states: {
          [PITCH]: stageStateFixture(PITCH, {
            open_questions: asked,
            readiness: [
              {
                id: "blocking_questions",
                passed: false,
                message: "Blocking questions remain open.",
              },
            ],
          }),
        },
      },
      messages: pitchTurns,
    });
    render(<Workspace sessionId={pitching.session_id} />);
    const stages = within(await screen.findByTestId("stage-details"));
    expect(stages.getByText("Answer blocking questions in chat.")).toBeVisible();
    expect(stages.queryByText(/Question on/)).not.toBeInTheDocument();
    const chat = within(screen.getByRole("region", { name: "Conversation" }));
    expect(chat.getByRole("button", { name: /^Yes/ })).toBeVisible();
  });

  it("tells the document panel a stage without a stored document is at version 0", async () => {
    stored({ session: { ...pitching, document_versions: {} }, messages: pitchTurns });
    render(<Workspace sessionId={pitching.session_id} />);
    await waitFor(() => expect(documentBehind.stored).toBe(0));
  });

  it("keeps a decision made while an older read of the session was still running", async () => {
    documentBehind.ahead = true;
    const review = {
      from_stage: PITCH,
      to_stage: PROBLEM,
      summary: "Pitch clear.",
      transition_decision_reason: "All gates passed.",
      requested_at: "2026-12-11T20:05:42Z",
    } as const;
    const before = { session: { ...pitching, pending_human_review: review }, messages: pitchTurns };
    let answer: (snapshot: SessionSnapshot) => void = () => {};
    vi.spyOn(api, "getSession")
      .mockResolvedValueOnce(before)
      .mockImplementationOnce(() => new Promise((done) => (answer = done)));
    vi.spyOn(api, "submitReview").mockResolvedValue({ ...pitching, current_stage: PROBLEM });
    render(<Workspace sessionId={pitching.session_id} />);
    await waitFor(() => expect(api.getSession).toHaveBeenCalledTimes(2));
    await userEvent.click(await screen.findByRole("button", { name: "Approve" }));
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument(),
    );

    // The read started before the decision answers last, with the review still pending.
    await act(async () => answer(before));
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
  });

  it("keeps a comment when a read started while saving it answers after it", async () => {
    const before = { session: pitching, messages: pitchTurns };
    let answer: (snapshot: SessionSnapshot) => void = () => {};
    vi.spyOn(api, "getSession")
      .mockResolvedValueOnce(before)
      .mockImplementationOnce(() => new Promise((done) => (answer = done)));
    let save: (session: SessionOverview) => void = () => {};
    vi.spyOn(api, "addComment").mockImplementation(() => new Promise((done) => (save = done)));
    render(<Workspace sessionId={pitching.session_id} />);
    await waitFor(() => expect(documentBehind.comment).toBeDefined());
    let saved: Promise<boolean> = Promise.resolve(false);
    act(() => {
      saved = documentBehind.comment!("Facts", "Name the teams.");
    });
    // While the comment is saved, the panel asks for the session again: that read sees it before.
    act(() => documentBehind.aheadNow?.());
    await waitFor(() => expect(api.getSession).toHaveBeenCalledTimes(2));
    const comment = {
      stage: PITCH,
      section: "Facts",
      body: "Name the teams.",
      consumed: false,
    } as const;
    await act(async () => save({ ...pitching, comments: [comment] }));
    expect(await saved).toBe(true);
    await act(async () => answer(before));
    expect(documentBehind.comments).toEqual([comment]);
    // The dropped read may have been the one that knew the version on screen: the panel asks again.
    expect(documentBehind.dropped).toBe(1);
  });

  it("holds a decision while an older version of the reviewed document is on screen", async () => {
    onSmallScreen();
    documentBehind.value = true;
    const review = {
      from_stage: PITCH,
      to_stage: PROBLEM,
      summary: "Pitch clear.",
      transition_decision_reason: "All gates passed.",
      requested_at: "2026-12-11T20:05:42.123456Z",
    } as const;
    stored({ session: { ...pitching, pending_human_review: review }, messages: pitchTurns });
    render(<Workspace sessionId={pitching.session_id} />);
    const approve = await screen.findByRole("button", { name: "Approve" });
    // From the chat on a phone, the document is not on screen: deciding stays possible.
    expect(approve).toBeEnabled();

    const panels = screen.getByRole("group", { name: "Panels" });
    await userEvent.click(within(panels).getByRole("button", { name: "Outputs" }));
    expect(approve).toBeDisabled();
  });

  it("shows one panel at a time on small screens, the conversation first", async () => {
    stored({ session: pitching, messages: pitchTurns });
    render(<Workspace sessionId={pitching.session_id} />);
    const panels = await screen.findByRole("group", { name: "Panels" });
    const conversation = screen.getByRole("region", { name: "Conversation" });
    const chat = within(panels).getByRole("button", { name: "Chat" });
    expect(chat).toHaveAttribute("aria-pressed", "true");
    expect(conversation).not.toHaveClass("max-lg:hidden");

    await userEvent.click(within(panels).getByRole("button", { name: "Outputs" }));
    expect(screen.getByRole("tab", { name: "Document" })).toHaveAttribute("aria-selected", "true");
    expect(chat).toHaveAttribute("aria-pressed", "false");
    expect(conversation).toHaveClass("max-lg:hidden");
    expect(document.getElementById("document-panel")!.closest("aside")).not.toHaveClass(
      "max-lg:hidden",
    );
  });
});
