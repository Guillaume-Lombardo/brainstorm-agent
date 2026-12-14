import { describe, expect, it } from "vitest";

import type { TurnEvent } from "@/lib/backend/types";
import {
  questionFixture,
  sessionFixture,
  stage2Session,
  stageStateFixture,
  turnFixture,
} from "@/test/fixtures";

import { initialWorkspaceState, workspaceReducer, type WorkspaceState } from "./state";

const session = stage2Session();
const STAGE = "stage_2_user_story_mapping";
const history = [
  turnFixture({ id: "m1", role: "user", content: "pitch: meals" }),
  turnFixture({ id: "m2", role: "assistant", content: "Noted." }),
];

function submitted(): WorkspaceState {
  const state = initialWorkspaceState({ session, messages: history });
  return workspaceReducer(state, {
    type: "turn.submitted",
    message: { id: "local-1", role: "user", content: "Hello", stage: STAGE },
  });
}

function apply(state: WorkspaceState, ...events: TurnEvent[]): WorkspaceState {
  return events.reduce(
    (next, event) => workspaceReducer(next, { type: "turn.event", event }),
    state,
  );
}

const completed: TurnEvent = {
  type: "turn.completed",
  turn_id: "t1",
  language: "fr",
  output: {
    session_id: session.session_id,
    assistant_message: "Hi there",
    current_stage: "stage_2_user_story_mapping",
    processed_stage: "stage_2_user_story_mapping",
    next_stage: null,
    pending_review: null,
    requires_human_review: false,
    stage_clear_enough: false,
    step_markdown: "# Story map",
    summary: "",
    transition_decision_reason: "",
    prompt_tokens: 0,
    completion_tokens: 0,
  },
};

describe("workspaceReducer", () => {
  it("maps the stored conversation to chat messages", () => {
    const state = initialWorkspaceState({ session, messages: history });
    expect(state.messages).toEqual([
      { id: "m1", role: "user", content: "pitch: meals", stage: history[0].stage },
      { id: "m2", role: "assistant", content: "Noted.", stage: history[1].stage },
    ]);
  });

  it("accumulates streamed deltas and status, then appends the final message", () => {
    let state = submitted();
    expect(state.messages.at(-1)).toMatchObject({ content: "Hello", local: true });
    state = apply(
      state,
      { type: "turn.started", turn_id: "t1", stage: "stage_2_user_story_mapping" },
      { type: "analysis.status", status: "running" },
      { type: "message.delta", delta: "Hi " },
      { type: "message.delta", delta: "there" },
    );
    expect(state.streaming).toEqual({
      turnId: "t1",
      status: "analyzing",
      text: "Hi there",
    });

    state = apply(state, completed);
    expect(state.streaming).toBeNull();
    expect(state.session.language).toBe("fr");
    expect(state.messages.at(-1)).toEqual({
      id: "t1",
      role: "assistant",
      content: "Hi there",
      stage: STAGE,
    });
    expect(state.messages.some((message) => message.local)).toBe(false);
  });

  it("follows the stage the turn left, even without a stage event or a reload", () => {
    // Another tab advanced the session: the turn processed stage 3 and left it at stage 4.
    const state = apply(submitted(), {
      ...completed,
      output: {
        ...completed.output,
        processed_stage: "stage_3_event_storming",
        current_stage: "stage_4_impact_mapping",
      },
    });
    expect(state.session.current_stage).toBe("stage_4_impact_mapping");
    expect(state.messages.find((message) => message.id === "local-1")).toEqual({
      id: "local-1",
      role: "user",
      content: "Hello",
      stage: "stage_3_event_storming",
    });
    expect(state.messages.at(-1)?.stage).toBe("stage_3_event_storming");
  });

  it("streams a stage opening without a user message, and keeps the draft if it fails", () => {
    let state = initialWorkspaceState({ session, messages: history });
    state = workspaceReducer(state, { type: "draft.changed", draft: "Being typed" });
    state = workspaceReducer(state, { type: "opening.started" });
    state = apply(
      state,
      { type: "turn.started", turn_id: "t1", stage: STAGE },
      { type: "analysis.status", status: "running" },
    );
    expect(state.streaming).toMatchObject({ status: "opening", opening: true });
    expect(state.messages).toHaveLength(2);
    expect(apply(state, completed).messages.map(({ id }) => id)).toEqual(["m1", "m2", "t1"]);

    const failed = apply(state, {
      type: "error",
      code: "turn_failed",
      message: "Model failed",
      reason: null,
    });
    expect(failed.streaming).toBeNull();
    expect(failed.draft).toBe("Being typed");
    expect(failed.messages).toHaveLength(2);
  });

  it("applies document, coverage, stage and review events", () => {
    const coverage = stageStateFixture("stage_2_user_story_mapping", {
      stage_is_clear_enough: true,
      coverage: { mvp_scope: "clear" },
    });
    const state = apply(
      submitted(),
      {
        type: "document.updated",
        document: {
          session_id: session.session_id,
          stage: "stage_2_user_story_mapping",
          version: 3,
          markdown: "# Story map",
          summary: "",
        },
      },
      { type: "coverage.updated", stage: coverage },
      {
        type: "review.required",
        review: {
          from_stage: "stage_2_user_story_mapping",
          to_stage: "stage_3_event_storming",
          summary: "Ready",
          transition_decision_reason: "Gates passed",
          requested_at: "2026-01-01T00:00:00Z",
        },
      },
      {
        type: "stage.changed",
        from_stage: "stage_2_user_story_mapping",
        to_stage: "stage_3_event_storming",
      },
    );
    expect(state.pushedDocuments).toEqual([]);
    const committed = apply(state, completed);
    expect(committed.session.language).toBe("fr");
    expect(committed.documentRevision).toBe(1);
    // The pushed version is shown as is: the panels do not read the documents again.
    expect(state.documentFetch).toBe(0);
    expect(committed.pushedDocuments.map((document) => document.version)).toEqual([3]);
    expect(state.streaming?.status).toBe("document");
    expect(committed.session.stage_states?.stage_2_user_story_mapping).toBe(coverage);
    expect(state.session.stage_states?.stage_0_pitch).toBe(session.stage_states?.stage_0_pitch);
    expect(state.session.pending_human_review?.from_stage).toBe("stage_2_user_story_mapping");
    expect(state.session.current_stage).toBe("stage_3_event_storming");
  });

  it("publishes new questions with their language only when the turn completes", () => {
    const before = submitted();
    const stage = stageStateFixture(STAGE, {
      open_questions: [
        questionFixture({ id: "fr-question", question: "Qui utilise ce service ?" }),
      ],
    });
    const received = apply(before, { type: "coverage.updated", stage });
    expect(received.session.language).toBe("en");
    expect(received.session.stage_states?.[STAGE]).toBe(before.session.stage_states?.[STAGE]);

    const committed = apply(received, completed);
    expect(committed.session.language).toBe("fr");
    expect(committed.session.stage_states?.[STAGE]?.open_questions).toEqual(stage.open_questions);
  });

  it("restores the draft and drops the optimistic message when the turn fails", () => {
    const state = apply(
      submitted(),
      { type: "message.delta", delta: "partial" },
      { type: "error", code: "turn_failed", message: "Model failed", reason: null },
    );
    expect(state.turnError).toEqual({ code: "llm_error", message: "Model failed" });
    const conflict = apply(submitted(), {
      type: "error",
      code: "conflict",
      message: "These questions are no longer open.",
      reason: "questions_closed",
    });
    // Nothing to retry: the user reads the current questions.
    expect(conflict.turnError?.code).toBe("conflict");
    const moved = apply(submitted(), {
      type: "error",
      code: "conflict",
      message: "The session moved to another stage meanwhile. Read it again before sending.",
      reason: "stage_changed",
    });
    expect(moved.turnError?.code).toBe("stage_changed");
    expect(state.draft).toBe("Hello");
    expect(state.streaming).toBeNull();
    expect(state.messages.map((message) => message.id)).toEqual(["m1", "m2"]);
    const announced = apply(
      submitted(),
      { type: "turn.started", turn_id: "t1", stage: STAGE },
      { type: "error", code: "turn_failed", message: "Model failed", reason: null },
    );
    // The backend may have stored it: the workspace gives it back only once it knows.
    expect(announced.draft).toBe("");
    expect(announced.messages.map((message) => message.id)).toEqual(["m1", "m2"]);
  });

  it("keeps the text typed during a turn, even when that turn fails", () => {
    let state = workspaceReducer(submitted(), { type: "draft.changed", draft: "Also this" });
    state = workspaceReducer(state, {
      type: "turn.submitted",
      message: { id: "local-2", role: "user", content: "Queued answers", stage: STAGE },
    });
    expect(state.draft).toBe("Also this");
    state = apply(state, {
      type: "error",
      code: "turn_failed",
      message: "Model failed",
      reason: null,
    });
    expect(state.draft).toBe("Queued answers\n\nAlso this");
    state = workspaceReducer(state, { type: "draft.restored", content: "Interrupted" });
    expect(state.draft).toBe("Interrupted\n\nQueued answers\n\nAlso this");
  });

  it("takes a given-back message out of the composer once a read shows it stored", () => {
    const start = initialWorkspaceState({ session: sessionFixture(), messages: [] });
    const stored = {
      session: sessionFixture(),
      messages: [turnFixture({ id: "t-kept", role: "user", content: "Interrupted" })],
    };
    const restored = (typed: string, turnId: string | null = "t-kept") =>
      workspaceReducer(workspaceReducer(start, { type: "draft.changed", draft: typed }), {
        type: "draft.restored",
        content: "Interrupted",
        turnId,
      });
    const loaded = (state: WorkspaceState) =>
      workspaceReducer(state, { type: "snapshot.loaded", snapshot: stored }).draft;
    expect(loaded(restored(""))).toBe("");
    // What was typed while the turn ran stays.
    expect(loaded(restored("Also this"))).toBe("Also this");
    // A text the user edited since is theirs.
    const edited = workspaceReducer(restored(""), { type: "draft.changed", draft: "Interrupted!" });
    expect(loaded(edited)).toBe("Interrupted!");
    // Sent again, it left the composer: the same words typed since are a new draft.
    const resent = workspaceReducer(restored(""), { type: "draft.changed", draft: "" });
    const retyped = workspaceReducer(resent, {
      type: "draft.changed",
      draft: "Interrupted\n\nOnly if procurement signs",
    });
    expect(loaded(retyped)).toBe("Interrupted\n\nOnly if procurement signs");
    // A message given back with no announced turn never proved stored.
    expect(loaded(restored("", null))).toBe("Interrupted");
    // A read that does not show it leaves it, for a later read to tell.
    const notYet = workspaceReducer(restored(""), {
      type: "snapshot.loaded",
      snapshot: { session: sessionFixture(), messages: [] },
    });
    expect(notYet.draft).toBe("Interrupted");
    expect(loaded(notYet)).toBe("");
  });

  it("takes each given-back message out of the composer once a read shows it stored", () => {
    const start = initialWorkspaceState({ session: sessionFixture(), messages: [] });
    const user = (id: string, content: string) => turnFixture({ id, role: "user", content });
    const loaded = (state: WorkspaceState, ...messages: ReturnType<typeof user>[]) =>
      workspaceReducer(state, {
        type: "snapshot.loaded",
        snapshot: { session: sessionFixture(), messages },
      });
    let state = workspaceReducer(start, { type: "draft.changed", draft: "Also this" });
    state = workspaceReducer(state, { type: "draft.restored", content: "First", turnId: "t-1" });
    state = workspaceReducer(state, { type: "draft.restored", content: "Second", turnId: "t-2" });
    expect(state.draft).toBe("Second\n\nFirst\n\nAlso this");
    // Each read takes out what it shows stored, wherever it sits in the composer.
    state = loaded(state, user("t-1", "First"));
    expect(state.draft).toBe("Second\n\nAlso this");
    state = loaded(state, user("t-1", "First"), user("t-2", "Second"));
    expect(state.draft).toBe("Also this");
    // Given back last, a message stays last once the one before it proves stored.
    let last = workspaceReducer(start, { type: "draft.restored", content: "First", turnId: "t-1" });
    last = workspaceReducer(last, { type: "draft.changed", draft: "Typed\n\nFirst" });
    expect(loaded(last, user("t-1", "First")).draft).toBe("Typed");
  });

  it("takes out the very text given back, never the same words typed or given back beside it", () => {
    const start = initialWorkspaceState({ session: sessionFixture(), messages: [] });
    const loaded = (state: WorkspaceState, ...ids: string[]) =>
      workspaceReducer(state, {
        type: "snapshot.loaded",
        snapshot: {
          session: sessionFixture(),
          messages: ids.map((id) => turnFixture({ id, role: "user", content: id })),
        },
      }).draft;
    // The user typed "Pilot" too, then edited the copy given back: their paragraph stays.
    let typed = workspaceReducer(start, { type: "draft.changed", draft: "Pilot" });
    typed = workspaceReducer(typed, { type: "draft.restored", content: "Pilot", turnId: "t-1" });
    expect(typed.draft).toBe("Pilot\n\nPilot");
    typed = workspaceReducer(typed, { type: "draft.changed", draft: "Pilot confirmed\n\nPilot" });
    expect(loaded(typed, "t-1")).toBe("Pilot confirmed\n\nPilot");
    // A later message that opens with the same paragraph keeps it.
    let both = workspaceReducer(start, { type: "draft.restored", content: "Pilot", turnId: "t-1" });
    both = workspaceReducer(both, {
      type: "draft.restored",
      content: "Pilot\n\nIn June",
      turnId: "t-2",
    });
    expect(both.draft).toBe("Pilot\n\nIn June\n\nPilot");
    expect(loaded(both, "t-1")).toBe("Pilot\n\nIn June");
    // Text typed before, between or after given-back messages moves them, and stays.
    let moved = workspaceReducer(both, {
      type: "draft.changed",
      draft: "Note\n\nPilot\n\nIn June\n\nPilot",
    });
    moved = workspaceReducer(moved, {
      type: "draft.changed",
      draft: "Note\n\nPilot\n\nIn June\n\nPilot\n\nEnd",
    });
    expect(loaded(moved, "t-1", "t-2")).toBe("Note\n\nEnd");
    moved = workspaceReducer(moved, {
      type: "snapshot.loaded",
      snapshot: {
        session: sessionFixture(),
        messages: [turnFixture({ id: "t-2", role: "user", content: "x" })],
      },
    });
    expect(moved.draft).toBe("Note\n\nPilot\n\nEnd");
    expect(loaded(moved, "t-1")).toBe("Note\n\nEnd");
  });

  it("follows a given-back message through text typed key by key around it", () => {
    const start = initialWorkspaceState({ session: sessionFixture(), messages: [] });
    /** Types `text` at `at` one key at a time, or deletes `-count` keys before `at`. */
    const typed = (state: WorkspaceState, at: number, text: string | number) => {
      let next = state;
      if (typeof text === "number") {
        for (let key = 0; key < -text; key += 1) {
          const draft = next.draft.slice(0, at - key - 1) + next.draft.slice(at - key);
          next = workspaceReducer(next, { type: "draft.changed", draft, editEnd: at - key - 1 });
        }
        return next;
      }
      [...text].forEach((key, index) => {
        const draft = next.draft.slice(0, at + index) + key + next.draft.slice(at + index);
        next = workspaceReducer(next, { type: "draft.changed", draft, editEnd: at + index + 1 });
      });
      return next;
    };
    const loaded = (state: WorkspaceState) =>
      workspaceReducer(state, {
        type: "snapshot.loaded",
        snapshot: {
          session: sessionFixture(),
          messages: [turnFixture({ id: "t-1", role: "user", content: "In June" })],
        },
      }).draft;
    const given = workspaceReducer(start, {
      type: "draft.restored",
      content: "In June",
      turnId: "t-1",
    });
    // Before it, even starting with its first letter; after it, as a paragraph of its own.
    expect(loaded(typed(given, 0, "I think\n\n"))).toBe("I think");
    expect(loaded(typed(given, 7, "\n\nThen"))).toBe("Then");
    // Against it or inside it, the text is the user's now.
    expect(loaded(typed(given, 7, " or July"))).toBe("In June or July");
    expect(loaded(typed(given, 7, -2))).toBe("In Ju");
    expect(loaded(typed(given, 3, "mid-"))).toBe("In mid-June");
    // Typed before it with the same words, then the given-back copy deleted with its blank line:
    // what is left is the user's.
    let twice = typed(given, 0, "In June\n\n");
    expect(twice.draft).toBe("In June\n\nIn June");
    twice = workspaceReducer(twice, { type: "draft.changed", draft: "In June", editEnd: 7 });
    expect(loaded(twice)).toBe("In June");
    // Typed, then deleted key by key right before it: it was never edited.
    const backspaced = typed(typed(given, 0, "P\n\n"), 3, -3);
    expect(backspaced.draft).toBe("In June");
    expect(loaded(backspaced)).toBe("");
    // Typed between two messages given back, starting with the first letter of the next one.
    let between = workspaceReducer(start, {
      type: "draft.restored",
      content: "Alpha",
      turnId: "t-0",
    });
    between = workspaceReducer(between, {
      type: "draft.restored",
      content: "In June",
      turnId: "t-1",
    });
    between = typed(between, 9, "Also\n\n");
    expect(between.draft).toBe("In June\n\nAlso\n\nAlpha");
    expect(loaded(between)).toBe("Also\n\nAlpha");
    expect(between.restored.map((item) => item.turnId)).toEqual(["t-1", "t-0"]);
    // A paste over the start of the composer, the copy given back left whole after it.
    const pasted = workspaceReducer(given, {
      type: "draft.changed",
      draft: "Pasted\n\nIn June",
      editEnd: 8,
    });
    expect(loaded(pasted)).toBe("Pasted");
  });

  it("takes a stored message out of the composer after a refused one was given back before it", () => {
    let state = initialWorkspaceState({ session, messages: history });
    state = workspaceReducer(state, { type: "draft.restored", content: "Kept", turnId: "t-1" });
    state = workspaceReducer(state, {
      type: "turn.submitted",
      message: { id: "local-2", role: "user", content: "Queued", stage: STAGE },
    });
    // Refused before the backend announced it: given back at once, before the composer's text.
    state = workspaceReducer(state, {
      type: "turn.failed",
      error: { code: "backend_unavailable", message: "Down" },
    });
    expect(state.draft).toBe("Queued\n\nKept");
    state = workspaceReducer(state, {
      type: "snapshot.loaded",
      snapshot: {
        session,
        messages: [...history, turnFixture({ id: "t-1", role: "user", content: "Kept" })],
      },
    });
    expect(state.draft).toBe("Queued");
  });

  it("drops the pending bubble of a message given back to the composer", () => {
    // Stopped, then the read failed: the message goes back to the composer, not twice on screen.
    let state = workspaceReducer(submitted(), { type: "turn.closed" });
    expect(state.messages.some((message) => message.local)).toBe(true);
    state = workspaceReducer(state, { type: "draft.restored", content: "Hello", turnId: "t1" });
    expect(state.messages.some((message) => message.local)).toBe(false);
    expect(state.draft).toBe("Hello");
  });

  it("restores the draft when the request itself is refused", () => {
    const state = workspaceReducer(submitted(), {
      type: "turn.failed",
      error: { code: "review_pending", message: "Review first", status: 409 },
    });
    expect(state.turnError?.code).toBe("review_pending");
    expect(state.draft).toBe("Hello");
    expect(state.messages).toHaveLength(2);
  });

  it("reports an interrupted stream without discarding messages", () => {
    const state = workspaceReducer(submitted(), { type: "turn.closed" });
    expect(state.streaming).toBeNull();
    expect(state.turnError?.message).toMatch(/interrupted/);
    expect(state.messages).toHaveLength(3);
  });

  it("replaces the session and bumps the document revision on a reload", () => {
    const reloaded = sessionFixture({ title: "Renamed" });
    const state = workspaceReducer(submitted(), {
      type: "snapshot.loaded",
      snapshot: { session: reloaded, messages: [] },
    });
    expect(state.session.title).toBe("Renamed");
    expect(state.messages).toEqual([]);
    expect(state.documentRevision).toBe(1);
    expect(state.documentFetch).toBe(1);
  });

  it("reads the documents again after a reload only when no turn pushed them", () => {
    const received = apply(submitted(), {
      type: "document.updated",
      document: {
        session_id: session.session_id,
        stage: STAGE,
        version: 2,
        markdown: "# Story map",
        summary: "",
      },
    });
    const pushed = apply(received, completed);
    const snapshot = { session: sessionFixture({ language: "fr" }), messages: [] };
    const known = workspaceReducer(pushed, {
      type: "snapshot.loaded",
      snapshot,
      documentsKnown: true,
    });
    expect([known.documentRevision, known.documentFetch]).toEqual([1, 0]);
    expect(known.pushedDocuments).toHaveLength(1);
    const unknown = workspaceReducer(pushed, { type: "snapshot.loaded", snapshot });
    expect([unknown.documentRevision, unknown.documentFetch]).toEqual([2, 1]);
    // Pushed versions are stored ones: they stay on screen even if the next read fails.
    expect(unknown.pushedDocuments).toHaveLength(1);
  });

  it.each([
    [{}, 0],
    [{ [STAGE]: 1 }, 1],
  ])("refreshes on a language change only if older documents exist (%j)", (versions, fetches) => {
    const initial = sessionFixture({ language: "en", document_versions: versions });
    const state = initialWorkspaceState({ session: initial, messages: [] });
    const snapshot = {
      session: sessionFixture({ language: "fr", document_versions: { [STAGE]: 2 } }),
      messages: [],
    };
    expect(
      workspaceReducer(state, { type: "snapshot.loaded", snapshot, documentsKnown: true })
        .documentFetch,
    ).toBe(fetches);
    const opening = workspaceReducer(state, { type: "opening.started" });
    expect(apply(opening, completed).documentFetch).toBe(fetches);
  });

  it("keeps the stage a draft was started on until it is sent or given back", () => {
    let state = initialWorkspaceState({ session: sessionFixture(), messages: [] });
    state = workspaceReducer(state, { type: "draft.changed", draft: "A" });
    state = workspaceReducer(state, {
      type: "session.updated",
      session: sessionFixture({ current_stage: "stage_1_problem_framing" }),
    });
    state = workspaceReducer(state, { type: "draft.changed", draft: "About" });
    expect(state.draftStage).toBe("stage_0_pitch");
    // A draft given back by a refused turn is about the stage on screen when it is sent again.
    state = workspaceReducer(state, { type: "draft.restored", content: "Refused" });
    expect(state.draftStage).toBeNull();
    state = workspaceReducer(state, { type: "draft.changed", draft: "" });
    expect(state.draftStage).toBeNull();
  });

  it("keeps the stage of a draft when an opening fails before it starts", () => {
    let state = initialWorkspaceState({ session: sessionFixture(), messages: [] });
    state = workspaceReducer(state, { type: "draft.changed", draft: "About the pitch" });
    state = workspaceReducer(state, { type: "opening.started" });
    state = workspaceReducer(state, {
      type: "turn.failed",
      error: { code: "backend_unavailable", message: "Down" },
    });
    expect(state.draft).toBe("About the pitch");
    expect(state.draftStage).toBe("stage_0_pitch");
  });
});
