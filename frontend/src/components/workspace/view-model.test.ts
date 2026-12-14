import { describe, expect, it } from "vitest";

import { MESSAGES } from "@/lib/i18n";

import {
  SLICES,
  fieldsFixture,
  questionFixture,
  sessionFixture,
  stage2Session,
  stageStateFixture,
  turnFixture,
} from "@/test/fixtures";

import {
  canOpen,
  canReopen,
  contractMatrix,
  currentQuestions,
  deliverySlices,
  draftFromValue,
  fieldLines,
  keptTurn,
  stageFields,
  stageStatus,
  stillOpen,
  pendingQuestions,
  valueFromDraft,
} from "./view-model";

describe("stageStatus", () => {
  it("derives the stepper status from the backend state", () => {
    const session = stage2Session({
      pending_human_review: {
        from_stage: "stage_2_user_story_mapping",
        to_stage: "stage_3_event_storming",
        summary: "",
        transition_decision_reason: "",
        requested_at: "2026-01-01T00:00:00Z",
      },
    });
    expect(stageStatus(session, "stage_0_pitch")).toBe("validated");
    expect(stageStatus(session, "stage_2_user_story_mapping")).toBe("awaiting_review");
    expect(stageStatus(session, "stage_3_event_storming")).toBe("locked");
    expect(stageStatus(stage2Session(), "stage_2_user_story_mapping")).toBe("active");
  });

  it("marks the final stage complete once its checks pass", () => {
    const stage = "stage_7_delivery_slicing";
    expect(
      stageStatus(
        sessionFixture({
          current_stage: stage,
          stage_states: { [stage]: stageStateFixture(stage, { stage_is_clear_enough: true }) },
        }),
        stage,
      ),
    ).toBe("complete");
  });

  it("puts the stale marker before any other status", () => {
    const session = stage2Session();
    session.stage_states!.stage_1_problem_framing = stageStateFixture("stage_1_problem_framing", {
      stale: true,
    });
    expect(stageStatus(session, "stage_1_problem_framing")).toBe("stale");
  });
});

describe("canReopen", () => {
  it("allows visited earlier stages only", () => {
    const session = stage2Session();
    expect(canReopen(session, "stage_1_problem_framing")).toBe(true);
    expect(canReopen(session, "stage_2_user_story_mapping")).toBe(false);
    expect(canReopen(sessionFixture(), "stage_0_pitch")).toBe(false);
  });
});

describe("canOpen", () => {
  it("lets the assistant start a new stage once, after the pitch and outside a review", () => {
    const fresh = { stage_states: {}, current_stage: "stage_3_event_storming" as const };
    expect(canOpen(stage2Session(fresh))).toBe(true);
    expect(canOpen(stage2Session())).toBe(false);
    expect(canOpen(sessionFixture())).toBe(false);
    expect(canOpen(stage2Session({ ...fresh, archived: true }))).toBe(false);
    expect(
      canOpen(
        stage2Session({
          ...fresh,
          pending_human_review: {
            from_stage: "stage_3_event_storming",
            to_stage: "stage_4_impact_mapping",
            summary: "",
            transition_decision_reason: "",
            requested_at: "2026-01-01T00:00:00Z",
          },
        }),
      ),
    ).toBe(false);
  });
});

describe("stageFields", () => {
  it("keeps identical reasons distinct by risk and attribute", () => {
    const stage = "stage_5_risk_storming";
    const state = stageStateFixture(stage, {
      partial_fields: {
        risks_by_category: {
          status: "partial",
          detail: "Check suppliers.",
          language: "en",
          risk_gaps: [
            { risk_id: "R1", attribute: "impact", reason: "Owner?" },
            { risk_id: "R10", attribute: "probability", reason: "Owner?" },
          ],
        },
      },
    });
    const session = sessionFixture({ current_stage: stage, stage_states: { [stage]: state } });
    expect(stageFields(session, stage, MESSAGES.en)[0]?.reason).toBe(
      "Check suppliers. R1 · impact · Owner? R10 · probability · Owner?",
    );
  });

  it("lists the contract fields in order with coverage and reasons", () => {
    const fields = stageFields(stage2Session(), "stage_2_user_story_mapping", MESSAGES.en);
    expect(fields.map((field) => field.name)).toEqual([
      "actors_personas",
      "user_journeys",
      "capabilities",
      "mvp_scope",
      "dependencies",
      "functional_gaps",
      "edge_cases",
    ]);
    const mvp = fields.find((field) => field.name === "mvp_scope");
    expect(mvp).toMatchObject({
      kind: "list",
      coverage: "partial",
      lines: ["Plan a week"],
      reason: "Release boundary unclear.",
    });
    // Required fields the analysis has not scored yet are shown as missing.
    expect(fields.find((field) => field.name === "user_journeys")?.coverage).toBe("missing");
  });

  it("labels structured items by id and statement", () => {
    expect(
      fieldLines([{ id: "R1", statement: "Supplier API changes" }], MESSAGES.en.common),
    ).toEqual(["R1: Supplier API changes"]);
    expect(fieldLines(true, MESSAGES.en.common)).toEqual(["Yes"]);
    expect(fieldLines(null, MESSAGES.en.common)).toEqual([]);
  });
});

describe("inline edit drafts", () => {
  it("round-trips list, boolean and text values", () => {
    expect(draftFromValue("list", ["a", "b"])).toBe("a\nb");
    expect(valueFromDraft("list", "- a\n\n* b\n")).toEqual(["a", "b"]);
    expect(valueFromDraft("list", "  ")).toBeNull();
    expect(draftFromValue("boolean", false)).toBe("false");
    expect(valueFromDraft("boolean", "true")).toBe(true);
    expect(valueFromDraft("boolean", "")).toBeNull();
    expect(valueFromDraft("text", "  Pitch  ")).toBe("Pitch");
    expect(valueFromDraft("text", "")).toBeNull();
  });
});

describe("currentQuestions", () => {
  it("returns the unresolved questions of the current stage", () => {
    const open = questionFixture({ id: "open" });
    const session = stage2Session();
    session.stage_states!.stage_2_user_story_mapping = stageStateFixture(
      "stage_2_user_story_mapping",
      { open_questions: [open, questionFixture({ id: "done", status: "resolved" })] },
    );
    expect(currentQuestions(session)).toEqual([open]);
  });

  it("shows first the questions the user asked help for, like the backend", () => {
    const questions = ["a", "b", "c", "d"].map((id) => questionFixture({ id, question: `${id}?` }));
    const session = stage2Session();
    session.stage_states!.stage_2_user_story_mapping = stageStateFixture(
      "stage_2_user_story_mapping",
      {
        open_questions: questions,
        question_help: [
          {
            asked: "d?",
            question: "d?",
            options: ["One", "Two"],
            recommended_option: null,
            field: null,
            question_id: null,
          },
        ],
      },
    );
    expect(currentQuestions(session).map((question) => question.id)).toEqual(["d", "a", "b"]);
  });

  it("finds the help of a question by its id, even beside a question worded alike", () => {
    const questions = [
      questionFixture({ id: "a", question: "Who decides?" }),
      questionFixture({ id: "b", question: "Other?" }),
      questionFixture({ id: "c", question: "Third?" }),
      questionFixture({ id: "d", question: "Who decides?" }),
    ];
    const session = stage2Session();
    session.stage_states!.stage_2_user_story_mapping = stageStateFixture(
      "stage_2_user_story_mapping",
      {
        open_questions: questions,
        question_help: [
          {
            asked: "Who decides?",
            question: "Who decides?",
            options: ["One", "Two"],
            recommended_option: null,
            field: null,
            question_id: "d",
          },
        ],
      },
    );
    expect(currentQuestions(session).map((question) => question.id)).toEqual(["d", "a", "b"]);
  });

  it("shows first the question helped last, even after help on three others", () => {
    const questions = ["a", "b", "c", "d"].map((id) => questionFixture({ id, question: `${id}?` }));
    const help = (id: string) => ({
      asked: `${id}?`,
      question: `${id}?`,
      options: ["One", "Two"],
      recommended_option: null,
      field: null,
      question_id: null,
    });
    const session = stage2Session();
    session.stage_states!.stage_2_user_story_mapping = stageStateFixture(
      "stage_2_user_story_mapping",
      // The backend keeps the help given last first.
      { open_questions: questions, question_help: ["d", "a", "b", "c"].map(help) },
    );
    expect(currentQuestions(session).map((question) => question.id)).toEqual(["d", "a", "b"]);
  });

  it("lets new questions precede unknowns while keeping explicit help first", () => {
    const stage = "stage_0_pitch";
    const state = stageStateFixture(stage, {
      open_questions: [
        ...["a", "b", "c"].map((id) => questionFixture({ id, question: id, unknown: true })),
        questionFixture({ id: "tech", priority: "technical" }),
        questionFixture({ id: "scope" }),
      ],
    });
    const session = sessionFixture({ stage_states: { [stage]: state } });
    expect(currentQuestions(session).map((q) => q.id)).toEqual(["scope", "tech", "a"]);
    state.question_help = [
      {
        question_id: "c",
        asked: "c",
        question: "c",
        options: [],
        field: null,
        recommended_option: null,
      },
    ];
    expect(currentQuestions(session).map((q) => q.id)).toEqual(["c", "scope", "tech"]);
  });

  it("shows the backend selection: at most three, by scope, security, UX, technical", () => {
    const technical = questionFixture({ id: "technical", priority: "technical" });
    const ux = questionFixture({ id: "ux", priority: "ux" });
    const scope = questionFixture({ id: "scope", priority: "scope" });
    const security = questionFixture({ id: "security", priority: "security/compliance" });
    const gate = questionFixture({ id: "gate", priority: "scope" });
    const session = stage2Session();
    session.stage_states!.stage_2_user_story_mapping = stageStateFixture(
      "stage_2_user_story_mapping",
      { open_questions: [technical, ux, scope, security, gate] },
    );
    expect(currentQuestions(session).map((question) => question.id)).toEqual([
      "scope",
      "gate",
      "security",
    ]);
    // Answered questions make room for the next ones before the backend processes them.
    expect(currentQuestions(session, ["scope", "gate"]).map((question) => question.id)).toEqual([
      "security",
      "ux",
      "technical",
    ]);
  });
});

describe("delivery slicing", () => {
  it("reads the slices of stage 7 and builds the contract matrix", () => {
    const session = sessionFixture({
      current_stage: "stage_7_delivery_slicing",
      stage_states: {
        stage_7_delivery_slicing: stageStateFixture("stage_7_delivery_slicing", {
          extracted_fields: fieldsFixture("stage_7_delivery_slicing", { slices: SLICES }),
        }),
      },
    });
    expect(deliverySlices(session).map((slice) => slice.id)).toEqual(["S1", "S2", "S3"]);
    expect(deliverySlices(sessionFixture())).toEqual([]);
    expect(contractMatrix(SLICES)).toEqual([
      { id: "C1", specification: "Plan API", owner: "S1", consumers: ["S2"] },
    ]);
  });
});

describe("turn recovery", () => {
  it("finds the user message stored under the id the turn announced", () => {
    const turns = [
      turnFixture({ id: "u1", content: "Later" }),
      turnFixture({ id: "t-2", role: "assistant", content: "Reply" }),
    ];
    expect(keptTurn(turns, "u1")).toBe(true);
    // Same text from another tab, or an assistant message: not this turn.
    expect(keptTurn(turns, "u9")).toBe(false);
    expect(keptTurn(turns, "t-2")).toBe(false);
    expect(keptTurn(turns, null)).toBe(false);
  });

  it("keeps the answers whose question is still open on their stage", () => {
    const open = questionFixture({ id: "gate:2", question: "Who uses it?", options: ["Sales"] });
    const session = sessionFixture({
      stage_states: {
        stage_0_pitch: stageStateFixture("stage_0_pitch", { open_questions: [open] }),
      },
    });
    const answer = {
      question_id: "gate:1",
      question: "Who uses it? ",
      option: "Sales",
      stage: "stage_0_pitch" as const,
    };
    expect(stillOpen(session, [answer, { ...answer, question: "Which goal?" }])).toEqual([answer]);
    open.risk_choice = {
      risk_id: "R1",
      attribute: "action",
      current: "Review",
      candidates: ["Sales"],
    };
    expect(stillOpen(session, [answer])).toEqual([]);
    open.risk_choice = null;
    open.risk_ref = { risk_id: "R2", attribute: "impact" };
    expect(stillOpen(session, [answer])).toEqual([]);
    open.risk_ref = null;
    // Without its stage, the wording may come from another stage: only the id finds it.
    expect(stillOpen(session, [{ ...answer, stage: undefined }])).toEqual([]);
    expect(stillOpen(session, [{ ...answer, stage: "stage_1_problem_framing" }])).toEqual([]);
    // Options replaced meanwhile, by candidates for instance: the old choice is no answer.
    expect(pendingQuestions(session, [{ ...answer, option: "Finance" }])).toEqual([]);
    expect(stillOpen(session, [{ ...answer, option: "Suggest a few answers" }])).toEqual([]);
  });

  it("never redirects a queued risk answer to an identical legacy question", () => {
    const stage = "stage_5_risk_storming";
    const field = "risks_by_category";
    const legacy = questionFixture({ id: "legacy", field, question: "Impact?", options: ["High"] });
    const target = questionFixture({
      ...legacy,
      id: "r1",
      risk_ref: { risk_id: "R1", attribute: "impact" },
    });
    const answer = {
      question_id: "old-r3",
      field,
      stage,
      question: legacy.question,
      option: "High",
    } as const;
    for (const questions of [[legacy, target], [legacy]]) {
      const session = sessionFixture({
        current_stage: stage,
        stage_states: { [stage]: stageStateFixture(stage, { open_questions: questions }) },
      });
      expect(stillOpen(session, [answer])).toEqual([]);
      expect(stillOpen(session, [{ ...answer, question_id: "legacy" }])).toHaveLength(1);
    }
  });

  it("recovers a queued unknown only for the same renewed gate check and stage", () => {
    const stage = "stage_0_pitch";
    const question = questionFixture({
      id: "gate:1234567890abcdef-11111111111111",
      field: "pitch_summary",
    });
    const state = stageStateFixture(stage, { open_questions: [question] });
    const session = sessionFixture({ stage_states: { [stage]: state } });
    const minimal = {
      question_id: "gate:1234567890abcdef-22222222222222",
      stage,
      unknown: true,
    } as const;
    const answer = { ...minimal, question: question.question, field: question.field };
    expect(stillOpen(session, [minimal, answer])).toEqual([minimal, answer]);
    const changed = { ...answer, question_id: "gate:1234567890abcdee-22222222222222" };
    expect(
      stillOpen(session, [
        changed,
        { ...changed, unknown: false, option: "Yes" },
        { ...answer, stage: null },
        { ...answer, stage: "stage_1_problem_framing" },
        { ...answer, field: "clear_points" },
        { ...answer, question: "What changed?" },
        { ...answer, question_id: "gate:1234567890abcdef-old" },
        { ...answer, question_id: "copy" },
      ]),
    ).toEqual([]);
    question.unknown = true;
    expect(stillOpen(session, [answer])).toEqual([]);
    question.unknown = false;
    state.open_questions?.push({ ...question, id: "gate:1234567890abcdef-33333333333333" });
    expect(stillOpen(session, [answer])).toEqual([]);
  });

  it("recovers an unknown on a non-gate question only for the same id, until stored", () => {
    const stage = "stage_0_pitch";
    const question = questionFixture({ id: "q1", options: [] });
    const session = sessionFixture({
      stage_states: { [stage]: stageStateFixture(stage, { open_questions: [question] }) },
    });
    const answer = {
      question_id: "q1",
      question: question.question,
      stage,
      unknown: true,
    } as const;
    expect(stillOpen(session, [answer])).toEqual([answer]);
    expect(stillOpen(session, [{ ...answer, question_id: "replaced" }])).toEqual([]);
    question.unknown = true;
    expect(stillOpen(session, [answer])).toEqual([]);
  });

  it("keeps an answer found by wording only where the backend finds it too", () => {
    const twin = (id: string, field: string) =>
      questionFixture({ id, question: "Who decides?", options: ["The CEO"], field });
    const answer = {
      question_id: "q-1",
      question: "Who decides?",
      option: "The CEO",
      stage: "stage_0_pitch" as const,
      field: "stakeholders",
    };
    const withQuestions = (open_questions: ReturnType<typeof questionFixture>[]) =>
      sessionFixture({
        stage_states: { stage_0_pitch: stageStateFixture("stage_0_pitch", { open_questions }) },
      });
    expect(stillOpen(withQuestions([twin("q-7", "stakeholders")]), [answer])).toEqual([answer]);
    // Same wording on another field, or on two questions: the backend drops the click.
    expect(stillOpen(withQuestions([twin("q-7", "budget")]), [answer])).toEqual([]);
    expect(
      stillOpen(withQuestions([twin("q-7", "stakeholders"), twin("q-8", "stakeholders")]), [
        answer,
      ]),
    ).toEqual([]);
    // A whole wording of emoji is longer in UTF-16 units than in characters: still found.
    const emoji = "😀".repeat(1500) + "?";
    expect(
      stillOpen(withQuestions([{ ...twin("q-7", "stakeholders"), question: emoji }]), [
        { ...answer, question: emoji },
      ]),
    ).toHaveLength(1);
    // A wording cut to its display limit may hide a change: only the id finds it.
    const cut = "x".repeat(1999) + "…";
    expect(
      stillOpen(withQuestions([{ ...twin("q-7", "stakeholders"), question: cut }]), [
        { ...answer, question: cut },
      ]),
    ).toEqual([]);
  });
});
