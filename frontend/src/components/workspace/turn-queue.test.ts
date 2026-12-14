import { act, renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { questionFixture, stage2Session } from "@/test/fixtures";

import {
  acceptsNext,
  mergeQueue,
  queuedQuestionIds,
  sharedFields,
  shownMessage,
  useTurnQueue,
} from "./turn-queue";

describe("turn queue", () => {
  it("merges every queued message into one turn", () => {
    const answer = { question_id: "q1", question: "Who?", option: "Families" };
    const queue = [
      { id: "a", content: "Who?\nFamilies", answer },
      { id: "b", content: "And a free note" },
      { id: "c", content: "Last note" },
    ];
    expect(mergeQueue(queue)).toEqual({
      message: "And a free note\n\nLast note",
      answers: [answer],
    });
    expect(queuedQuestionIds(queue)).toEqual(["q1"]);
  });

  it("shows unknown answers with their field in the session language", () => {
    const answers = [
      { question_id: "q1", unknown: true, question: "Qui paie ?", field: "users_actors" },
    ];
    expect(shownMessage({ message: "", answers }, new Set(), "fr")).toBe(
      "Je ne sais pas encore: users_actors",
    );
  });

  it("shows one line per chosen option, after the typed text", () => {
    const answers = [
      { question_id: "q1", question: "Who?", option: "Not sure" },
      { question_id: "q2", question: "Why?", option: "Speed" },
      { question_id: "q3", question: "When?", option: "Not sure " },
    ];
    expect(shownMessage({ message: "", answers })).toBe("Not sure (2 questions)\nSpeed");
    expect(shownMessage({ message: " A note ", answers: answers.slice(1, 2) })).toBe(
      "A note\n\nSpeed",
    );
    const changed = [
      { question_id: "q1", question: "Who?", option: "Families" },
      { question_id: "q2", question: "Why?", option: "Speed" },
      { question_id: "q1", question: "Who?", option: "Teams" },
    ];
    // Like the backend: the last answer to a question wins, in the order last chosen.
    expect(shownMessage({ message: "", answers: changed })).toBe("Speed\nTeams");
  });

  it("names the question of each help request, as the backend does", () => {
    const simpler = "Pose-moi une question plus simple à ce sujet";
    const answers = [
      { question_id: "q1", question: "Who?", option: simpler, field: "clear_points" },
      { question_id: "q2", question: "Why\n it  matters?", option: simpler },
      { question_id: "q3", question: "When?", option: "Soon" },
    ];
    expect(shownMessage({ message: "", answers })).toBe(
      `${simpler}: clear_points\n${simpler}: Why it matters?\nSoon`,
    );
  });

  it("keeps a line per help request when two share a field, as the backend does", () => {
    const suggest = "Suggest a few answers I can choose from";
    const answers = [
      { question_id: "q1", question: "Which slice first?", option: suggest, field: "slices" },
      { question_id: "q2", question: "Which slice next?", option: suggest, field: "slices" },
      { question_id: "q3", question: "Who?", option: suggest, field: "users" },
    ];
    expect(shownMessage({ message: "", answers })).toBe(
      `${suggest}: Which slice first?\n${suggest}: Which slice next?\n${suggest}: users`,
    );
  });

  it("names the question by its wording when open questions share its field", () => {
    const simpler = "Ask me a simpler question about it";
    const answers = [
      { question_id: "q1", question: "Which slice first?", option: simpler, field: "slices" },
    ];
    const open = [
      questionFixture({ id: "q1", question: "Which slice first?", field: "slices" }),
      questionFixture({ id: "q2", question: "Which slice next?", field: "slices" }),
      questionFixture({ id: "q3", question: "Done?", field: "slices", status: "resolved" }),
    ];
    expect(shownMessage({ message: "", answers }, sharedFields(open))).toBe(
      `${simpler}: Which slice first?`,
    );
    expect(shownMessage({ message: "", answers }, sharedFields(open.slice(0, 1)))).toBe(
      `${simpler}: slices`,
    );
  });

  it("goes on only when the turn stayed on its stage and input is accepted", () => {
    const stage = "stage_2_user_story_mapping";
    expect(acceptsNext(stage2Session(), stage)).toBe(true);
    expect(acceptsNext(stage2Session({ current_stage: "stage_3_event_storming" }), stage)).toBe(
      false,
    );
    expect(acceptsNext(stage2Session({ archived: true }), stage)).toBe(false);
    const review = {
      from_stage: "stage_2_user_story_mapping" as const,
      to_stage: "stage_3_event_storming" as const,
      summary: "",
      transition_decision_reason: "",
      requested_at: "2026-01-01T00:00:00Z",
    };
    expect(acceptsNext(stage2Session({ pending_human_review: review }), stage)).toBe(false);
  });

  it("keeps held messages out of the automatic send", () => {
    const { result } = renderHook(() => useTurnQueue());
    const { add, hold, take } = result.current;
    const contents = () => result.current.queue.map((item) => item.content);
    act(() => {
      add({ content: "Kept" });
      hold();
      add({ content: "New" });
      // Read at once, as the running turn does, without waiting for a render.
      expect(take({ held: false }).map((item) => item.content)).toEqual(["New"]);
    });
    expect(contents()).toEqual(["Kept"]);
    act(() => add({ content: "Other" }));
    act(() => result.current.remove(result.current.queue[1].id));
    expect(contents()).toEqual(["Kept"]);
    act(() => {
      expect(take().map((item) => item.content)).toEqual(["Kept"]);
    });
    expect(contents()).toEqual([]);
  });

  it("sends by itself only the texts written for the stage of the turn that ends", () => {
    const { result } = renderHook(() => useTurnQueue());
    act(() => {
      result.current.add({ content: "About the pitch", stage: "stage_0_pitch" });
      result.current.add({ content: "About the problem", stage: "stage_1_problem_framing" });
      result.current.add({ content: "Clicked" });
      const taken = result.current.take({ held: false, stage: "stage_1_problem_framing" });
      expect(taken.map((item) => item.content)).toEqual(["About the problem", "Clicked"]);
    });
    expect(result.current.queue.map((item) => item.content)).toEqual(["About the pitch"]);
  });
});
