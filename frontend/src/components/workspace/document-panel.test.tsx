import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { PreferencesProvider } from "@/components/preferences/provider";
import { api } from "@/lib/api/client";
import type { StepDocument } from "@/lib/backend/types";
import { sessionFixture } from "@/test/fixtures";

import { DocumentPanel } from "./document-panel";
import { initialWorkspaceState, workspaceReducer } from "./state";
import { Workspace } from "./workspace";

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn() }) }));

const SESSION = "11111111-2222-3333-4444-555555555555";

function version(number: number, summary: string): StepDocument {
  return {
    session_id: SESSION,
    stage: "stage_0_pitch",
    version: number,
    summary,
    markdown: `# Structured Summary\n\n${summary}\n`,
  };
}

function versionWithRecord(number: number, field: string): StepDocument {
  return {
    ...version(number, field),
    sections: [
      {
        kind: "fields",
        level: 3,
        heading: "Stage Fields",
        anchor: null,
        items: [{ kind: "bullet", markdown: `* ${field}`, question: null, answer_options: null }],
      },
      {
        kind: "checks",
        level: 3,
        heading: "Readiness",
        anchor: null,
        items: [
          {
            kind: "check",
            markdown: "- [x] No blocking question remains open.",
            question: null,
            answer_options: null,
          },
        ],
      },
    ],
  };
}

function panel(
  revision: number,
  onBehind?: (updating: boolean) => void,
  pushed: StepDocument[] = [],
  stored?: number,
  onAhead?: () => void,
  pushedBeforeFetch?: number,
) {
  return (
    <DocumentPanel
      sessionId={SESSION}
      stage="stage_0_pitch"
      revision={revision}
      pushed={pushed}
      pushedBeforeFetch={pushedBeforeFetch}
      stored={stored}
      comments={[]}
      readOnly={false}
      onComment={vi.fn(async () => true)}
      onBehind={onBehind}
      onAhead={onAhead}
    />
  );
}

describe("DocumentPanel", () => {
  afterEach(() => vi.restoreAllMocks());

  it("keeps the shown document while a newer revision loads", async () => {
    let resolve: (versions: StepDocument[]) => void = () => {};
    vi.spyOn(api, "listDocuments")
      .mockResolvedValueOnce([version(1, "First take.")])
      .mockImplementationOnce(() => new Promise((done) => (resolve = done)));
    const { rerender } = render(panel(0));
    expect(await screen.findByText("First take.")).toBeVisible();
    // The panel names the stage it shows.
    expect(screen.getByTestId("document-stage")).toHaveTextContent("Pitch");

    rerender(panel(1));
    // No blank skeleton: the previous version stays, with a quiet notice.
    expect(screen.getByText("First take.")).toBeVisible();
    expect(screen.getByRole("status")).toHaveTextContent("Updating the document…");

    resolve([version(1, "First take."), version(2, "Second take.")]);
    expect(await screen.findByText("Second take.")).toBeVisible();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("shows a version a turn pushed without reading the documents again", async () => {
    const list = vi.spyOn(api, "listDocuments").mockResolvedValue([version(1, "First take.")]);
    const onBehind = vi.fn();
    const { rerender } = render(panel(0, onBehind));
    expect(await screen.findByText("First take.")).toBeVisible();
    const other = { ...version(7, "Another stage."), stage: "stage_1_problem_framing" as const };
    rerender(panel(0, onBehind, [version(2, "Second take."), other]));
    expect(screen.getByText("Second take.")).toBeVisible();
    expect(screen.queryByText("Another stage.")).not.toBeInTheDocument();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Version" })).toHaveDisplayValue("v2 (latest)");
    expect(onBehind).toHaveBeenLastCalledWith(false);
    expect(list).toHaveBeenCalledOnce();
  });

  it("keeps the first SSE version when a read started in the previous language returns it", async () => {
    const french = version(1, "Synthèse française.");
    let resolve: (versions: StepDocument[]) => void = () => {};
    const list = vi
      .spyOn(api, "listDocuments")
      .mockImplementationOnce(() => new Promise((done) => (resolve = done)))
      .mockResolvedValueOnce([version(1, "A fresh English read.")]);
    let state = initialWorkspaceState({
      session: sessionFixture({ session_id: SESSION, language: "en", document_versions: {} }),
      messages: [],
    });
    const display = () =>
      panel(
        state.documentFetch,
        undefined,
        state.pushedDocuments,
        state.session.document_versions?.[french.stage],
      );
    const { rerender } = render(display());
    expect(list).toHaveBeenCalledOnce();

    state = workspaceReducer(state, { type: "opening.started" });
    state = workspaceReducer(state, {
      type: "turn.event",
      event: { type: "document.updated", document: french },
    });
    rerender(display());
    expect(screen.queryByText("Synthèse française.")).not.toBeInTheDocument();

    state = workspaceReducer(state, {
      type: "turn.event",
      event: {
        type: "turn.completed",
        turn_id: "opening",
        language: "fr",
        output: {
          session_id: SESSION,
          assistant_message: "",
          current_stage: french.stage,
          processed_stage: french.stage,
          next_stage: null,
          pending_review: null,
          requires_human_review: false,
          stage_clear_enough: false,
          step_markdown: french.markdown,
          summary: french.summary,
          transition_decision_reason: "",
          prompt_tokens: 0,
          completion_tokens: 0,
        },
      },
    });
    rerender(display());
    expect(screen.getByText("Synthèse française.")).toBeVisible();

    state = workspaceReducer(state, {
      type: "snapshot.loaded",
      documentsKnown: true,
      snapshot: {
        session: { ...state.session, language: "fr", document_versions: { [french.stage]: 1 } },
        messages: [],
      },
    });
    rerender(display());
    await act(async () => resolve([version(1, "Old English rendering.")]));
    expect(screen.getByText("Synthèse française.")).toBeVisible();
    expect(screen.queryByText("Old English rendering.")).not.toBeInTheDocument();
    expect(list).toHaveBeenCalledOnce();

    state = workspaceReducer(state, {
      type: "session.updated",
      session: { ...state.session, language: "en" },
    });
    rerender(display());
    expect(await screen.findByText("A fresh English read.")).toBeVisible();
  });

  it("reads the documents again when a pushed version follows one written elsewhere", async () => {
    const list = vi
      .spyOn(api, "listDocuments")
      .mockResolvedValueOnce([version(1, "First take.")])
      .mockResolvedValueOnce([
        version(1, "First take."),
        version(2, "Another tab's take."),
        version(3, "Third take."),
      ]);
    const { rerender } = render(panel(0));
    expect(await screen.findByText("First take.")).toBeVisible();
    rerender(panel(0, undefined, [version(3, "Third take.")]));
    expect(await screen.findByRole("option", { name: "v2" })).toBeInTheDocument();
    expect(list).toHaveBeenCalledTimes(2);
  });

  it("reports the expected pushed version as current while older versions reload", async () => {
    const english = version(1, "First take.");
    const french = version(2, "Synthèse française.");
    vi.spyOn(api, "listDocuments")
      .mockResolvedValueOnce([english])
      .mockImplementation(() => new Promise(() => {}));
    const onBehind = vi.fn();
    const { rerender } = render(panel(0, onBehind, [], 1));
    await screen.findByText(english.summary);

    rerender(panel(1, onBehind, [french], 2));
    expect(screen.getByText(french.summary)).toBeVisible();
    expect(screen.getByRole("status")).toHaveTextContent("Updating the document…");
    expect(onBehind).toHaveBeenLastCalledWith(false);

    await userEvent.selectOptions(screen.getByLabelText("Version"), "1");
    expect(onBehind).toHaveBeenLastCalledWith(true);
    await userEvent.selectOptions(screen.getByLabelText("Version"), "2");
    expect(onBehind).toHaveBeenLastCalledWith(false);

    rerender(panel(1, onBehind, [french], 3));
    expect(onBehind).toHaveBeenLastCalledWith(true);

    rerender(panel(2, onBehind, [french], 2, undefined, 1));
    expect(onBehind).toHaveBeenLastCalledWith(true);
  });

  it("reads the documents again when the stored session holds a version not read", async () => {
    const list = vi
      .spyOn(api, "listDocuments")
      .mockResolvedValueOnce([version(1, "First take.")])
      .mockResolvedValue([version(1, "First take."), version(2, "Another tab's take.")]);
    const { rerender } = render(panel(0, undefined, [], 1));
    expect(await screen.findByText("First take.")).toBeVisible();
    expect(list).toHaveBeenCalledOnce();

    // A turn that only asked for help pushes nothing; another tab wrote a version meanwhile.
    rerender(panel(0, undefined, [], 2));
    expect(await screen.findByText("Another tab's take.")).toBeVisible();
    // One read for that stored state, never a loop.
    rerender(panel(0, undefined, [], 2));
    expect(list).toHaveBeenCalledTimes(2);

    // The other tab writes the same document again, and this tab only asks for help again: the
    // version number alone tells there is one more to read.
    list.mockResolvedValue([
      version(1, "First take."),
      version(2, "Another tab's take."),
      version(3, "Another tab's take."),
    ]);
    rerender(panel(0, undefined, [], 3));
    await waitFor(() =>
      expect(screen.getByRole("combobox", { name: "Version" })).toHaveDisplayValue("v3 (latest)"),
    );
    expect(list).toHaveBeenCalledTimes(3);

    // A stored version no read can match is read for once, not in a loop.
    rerender(panel(0, undefined, [], 9));
    await waitFor(() => expect(list).toHaveBeenCalledTimes(4));
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(list).toHaveBeenCalledTimes(4);
  });

  it("keeps notes and uncertainties but leaves active questions in chat", async () => {
    const anchor = "Open Questions and Uncertainties";
    const heading = "Questions ouvertes et incertitudes";
    const question = "Qui achète ?";
    const submit = vi.fn(async () => true);
    vi.spyOn(api, "listDocuments").mockResolvedValue([
      {
        ...version(1, "First take."),
        markdown: "The structured display reads sections.",
        sections: [
          {
            kind: "open_questions",
            level: 2,
            heading,
            anchor,
            items: [
              {
                kind: "question",
                question,
                markdown: `* ${question} (bloquante) : Pour fixer le prix.`,
                answer_options: " | Options : Administration",
              },
              {
                kind: "bullet",
                markdown: "* Le financement reste incertain.",
                question: null,
                answer_options: null,
              },
            ],
          },
        ],
      },
    ]);
    render(
      <DocumentPanel
        sessionId={SESSION}
        stage="stage_0_pitch"
        revision={0}
        comments={[
          { stage: "stage_0_pitch", section: anchor, body: "Existing note", consumed: true },
        ]}
        readOnly={false}
        onComment={submit}
        language="fr"
        chatQuestions={[question]}
      />,
    );

    const section = (await screen.findByRole("heading", { name: heading })).closest("section");
    expect(section).not.toHaveTextContent(question);
    expect(section).toHaveTextContent("Le financement reste incertain.");
    expect(section).toHaveTextContent("Existing note");
    expect(section?.querySelector("button")).toBeNull();
    expect(screen.queryByText("Document comments")).not.toBeInTheDocument();
    expect(screen.queryByText(/Administration/)).not.toBeInTheDocument();
    expect(screen.queryByText("The structured display reads sections.")).not.toBeInTheDocument();
  });

  it("keeps the original Markdown and review notes of a legacy version", async () => {
    const submit = vi.fn(async () => true);
    vi.spyOn(api, "listDocuments").mockResolvedValue([
      { ...version(1, "First take."), markdown: "## Facts\n\n- Original text.", sections: null },
    ]);
    render(
      <DocumentPanel
        sessionId={SESSION}
        stage="stage_0_pitch"
        revision={0}
        comments={[
          { stage: "stage_0_pitch", section: "Facts", body: "Legacy note", consumed: false },
        ]}
        readOnly={false}
        onComment={submit}
        language="fr"
      />,
    );
    expect(await screen.findByRole("heading", { name: "Facts" })).toBeVisible();
    expect(screen.getByRole("region", { name: "Document comments" })).toHaveTextContent(
      "Facts · Legacy note",
    );
    await userEvent.click(screen.getByRole("button", { name: "Add a document comment" }));
    await userEvent.type(
      screen.getByRole("textbox", { name: "Add a document comment" }),
      "New note",
    );
    await userEvent.click(screen.getByRole("button", { name: "Add comment" }));
    expect(submit).toHaveBeenCalledWith("Review notes", "New note");
  });

  it("uses French interface labels and preserves the stage comment anchor", async () => {
    const submit = vi.fn(async () => true);
    vi.spyOn(api, "listDocuments").mockResolvedValue([
      {
        ...version(1, "First take."),
        sections: [
          {
            kind: "deliverable",
            level: 1,
            heading: "Stage Deliverable",
            anchor: null,
            children: [
              {
                kind: "stage",
                level: 2,
                heading: "Stage 0 - Pitch",
                anchor: "Stage 0",
                children: [
                  {
                    kind: "checks",
                    level: 3,
                    heading: "Readiness",
                    anchor: null,
                    items: [
                      {
                        kind: "check",
                        markdown: "- [x] No unresolved contradiction.",
                        question: null,
                        answer_options: null,
                      },
                    ],
                  },
                ],
              },
            ],
          },
        ],
      },
    ]);
    render(
      <PreferencesProvider locale="fr" theme="system">
        <DocumentPanel
          sessionId={SESSION}
          stage="stage_0_pitch"
          revision={0}
          comments={[]}
          readOnly={false}
          onComment={submit}
          language="en"
        />
      </PreferencesProvider>,
    );
    const details = await screen.findByText("Champs et contrôles");
    expect(screen.getByRole("heading", { name: "Commentaires du document" })).toBeVisible();
    expect(screen.queryByRole("heading", { name: "Stage Deliverable" })).not.toBeInTheDocument();
    expect(screen.getByText("No unresolved contradiction.")).not.toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Commenter cette étape" }));
    await userEvent.type(
      screen.getByRole("textbox", { name: "Commenter cette étape" }),
      "New note",
    );
    await userEvent.click(screen.getByRole("button", { name: "Ajouter le commentaire" }));
    expect(submit).toHaveBeenCalledWith("Stage 0", "New note");
    expect(screen.getByText("No unresolved contradiction.")).not.toBeVisible();
    await userEvent.click(details);
    expect(screen.getByRole("checkbox")).toBeChecked();
  });

  it("folds the previously open checks when review starts", async () => {
    const field = "Pitch summary: A weekly meal planner.";
    const check = "No blocking question remains open.";
    vi.spyOn(api, "listDocuments").mockResolvedValue([versionWithRecord(1, field)]);
    function display(reviewing: boolean) {
      return (
        <DocumentPanel
          sessionId={SESSION}
          stage="stage_0_pitch"
          revision={0}
          review={reviewing ? "ready" : undefined}
          comments={[]}
          readOnly={false}
          onComment={vi.fn(async () => true)}
        />
      );
    }
    const { rerender } = render(display(false));
    await userEvent.click(await screen.findByText("Fields and checks"));
    expect(screen.getByText(check)).toBeVisible();

    rerender(display(true));
    expect(screen.getByText(field)).toBeVisible();
    expect(screen.getByText(check)).not.toBeVisible();
  });

  it("folds old fields and checks at review.required and shows new fields at turn.completed", async () => {
    const oldField = "Pitch summary: A weekly meal planner.";
    const newField = "Pitch summary: A meal planner for families.";
    const check = "No blocking question remains open.";
    const oldDocument = versionWithRecord(1, oldField);
    const document = versionWithRecord(2, newField);
    const stage = document.stage;
    const review = {
      from_stage: stage,
      to_stage: "stage_1_problem_framing",
      summary: document.summary,
      transition_decision_reason: "All gates passed.",
      requested_at: "2026-12-11T20:05:42Z",
    } as const;
    const session = sessionFixture({ document_versions: { [stage]: 1 } });
    vi.spyOn(api, "listDocuments").mockResolvedValue([oldDocument]);
    vi.spyOn(api, "getSession")
      .mockResolvedValueOnce({ session, messages: [] })
      .mockResolvedValue({
        session: { ...session, pending_human_review: review, document_versions: { [stage]: 2 } },
        messages: [],
      });
    const completion = Promise.withResolvers<void>();
    vi.spyOn(api, "sendMessage").mockImplementation(async function* () {
      yield { type: "turn.started", turn_id: "review", stage };
      yield { type: "document.updated", document };
      yield { type: "review.required", review };
      await completion.promise;
      yield {
        type: "turn.completed",
        turn_id: "review",
        language: "en",
        output: {
          session_id: SESSION,
          assistant_message: "Ready for review.",
          current_stage: stage,
          processed_stage: stage,
          next_stage: null,
          pending_review: review,
          requires_human_review: true,
          stage_clear_enough: true,
          step_markdown: document.markdown,
          summary: document.summary,
          transition_decision_reason: review.transition_decision_reason,
          prompt_tokens: 0,
          completion_tokens: 0,
        },
      };
    });
    render(<Workspace sessionId={SESSION} />);
    await userEvent.click(await screen.findByText("Fields and checks"));
    expect(screen.getByText(oldField)).toBeVisible();
    expect(screen.getByText(check)).toBeVisible();

    await userEvent.type(screen.getByRole("textbox", { name: "Message" }), "For families.");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));

    expect(await screen.findByRole("button", { name: "Approve" })).toBeDisabled();
    expect(screen.getByText("Fields and checks").closest("details")).not.toHaveAttribute("open");
    expect(screen.getByText(oldField)).not.toBeVisible();
    expect(screen.getByText(check)).not.toBeVisible();
    expect(screen.queryByText(newField)).not.toBeInTheDocument();

    await act(async () => completion.resolve());

    expect(screen.getByText(newField)).toBeVisible();
    expect(screen.queryByText(oldField)).not.toBeInTheDocument();
    expect(screen.getByText(check)).not.toBeVisible();
    await userEvent.click(screen.getByText("Checks"));
    expect(screen.getByText(check)).toBeVisible();
  });

  it("expands the selected version's fields only on the stage under review", async () => {
    const pitch = "stage_0_pitch";
    const problem = "stage_1_problem_framing";
    const olderField = "Pitch summary: A weekly meal planner.";
    const latestField = "Pitch summary: A meal planner for families.";
    const otherField = "Problem: Families run out of dinner ideas.";
    vi.spyOn(api, "listDocuments").mockImplementation(async (_session, stage) =>
      stage === pitch
        ? [versionWithRecord(1, olderField), versionWithRecord(2, latestField)]
        : [{ ...versionWithRecord(1, otherField), stage: problem }],
    );
    function display(stage: StepDocument["stage"], reviewing: boolean) {
      return (
        <DocumentPanel
          sessionId={SESSION}
          stage={stage}
          revision={0}
          review={reviewing ? "ready" : undefined}
          comments={[]}
          readOnly={false}
          onComment={vi.fn(async () => true)}
        />
      );
    }
    const { rerender } = render(display(pitch, false));
    expect(await screen.findByText(latestField)).not.toBeVisible();

    rerender(display(pitch, true));
    expect(screen.getByRole("heading", { name: "Stage Fields" })).toBeVisible();
    expect(screen.getByText(latestField)).toBeVisible();

    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Version" }), "1");
    expect(screen.getByText(olderField)).toBeVisible();
    expect(screen.queryByText(latestField)).not.toBeInTheDocument();

    rerender(display(problem, false));
    expect(await screen.findByText(otherField)).not.toBeVisible();
    expect(screen.getByText("Fields and checks")).toBeVisible();
  });

  it("stays behind when the stored session names a version the panel could not read", async () => {
    vi.spyOn(api, "listDocuments")
      .mockResolvedValueOnce([version(1, "First take.")])
      .mockRejectedValue(new Error("offline"));
    const onBehind = vi.fn();
    const { rerender } = render(panel(0, onBehind, [], 1));
    await screen.findByText("First take.");
    // The panel reports it from an effect, which may run just after the text shows.
    await waitFor(() => expect(onBehind).toHaveBeenLastCalledWith(false));

    // Another tab wrote v2 and asks for its review; reading it fails.
    rerender(panel(0, onBehind, [], 2));
    await waitFor(() => expect(api.listDocuments).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(onBehind).toHaveBeenLastCalledWith(true));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(onBehind).toHaveBeenLastCalledWith(true);
  });

  it("keeps a pushed version on screen when the history cannot be read", async () => {
    vi.spyOn(api, "listDocuments")
      .mockResolvedValueOnce([version(1, "First take.")])
      .mockRejectedValue(new Error("offline"));
    const { rerender } = render(panel(0));
    await screen.findByText("First take.");

    // v2 was written in another tab: the gap is read for, and that read fails.
    rerender(panel(0, undefined, [version(3, "Third take.")]));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The version history could not be read",
    );
    expect(screen.getByText("Third take.")).toBeVisible();
  });

  it("asks for the stored session again when it does not know the version on screen", async () => {
    vi.spyOn(api, "listDocuments").mockResolvedValue([
      version(1, "First take."),
      version(2, "Second take."),
      version(3, "Third take."),
    ]);
    const onAhead = vi.fn();
    const onBehind = vi.fn();
    const { rerender } = render(panel(0, onBehind, [], 2, onAhead));
    await screen.findByText("Third take.");
    await waitFor(() => expect(onAhead).toHaveBeenCalledOnce());
    // Decisions wait until the session and the document agree.
    expect(onBehind).toHaveBeenLastCalledWith(true);

    rerender(panel(0, onBehind, [], 3, onAhead));
    await waitFor(() => expect(onBehind).toHaveBeenLastCalledWith(false));
    expect(onAhead).toHaveBeenCalledOnce();
  });

  it("takes a stage without a document as version 0 of the stored session", async () => {
    const list = vi.spyOn(api, "listDocuments").mockResolvedValue([]);
    const onAhead = vi.fn();
    const onBehind = vi.fn();
    const { rerender } = render(panel(0, onBehind, [], 0, onAhead));
    expect(await screen.findByText(/The first reply in this stage/i)).toBeVisible();
    await waitFor(() => expect(onBehind).toHaveBeenLastCalledWith(false));
    expect(list).toHaveBeenCalledOnce();

    // Another request wrote v1 the session read before it does not know.
    rerender(panel(0, onBehind, [version(1, "First take.")], 0, onAhead));
    await waitFor(() => expect(onAhead).toHaveBeenCalledOnce());
  });

  it("asks again for the stored session of each stage it is ahead of", async () => {
    vi.spyOn(api, "listDocuments").mockImplementation(async (_session, stage) =>
      [version(1, "First take."), version(2, "Second take.")].map((item) => ({ ...item, stage })),
    );
    const onAhead = vi.fn();
    const staged = (stage: StepDocument["stage"]) => (
      <DocumentPanel
        sessionId={SESSION}
        stage={stage}
        revision={0}
        stored={1}
        comments={[]}
        readOnly={false}
        onComment={vi.fn(async () => true)}
        onAhead={onAhead}
      />
    );
    const { rerender } = render(staged("stage_0_pitch"));
    await waitFor(() => expect(onAhead).toHaveBeenCalledOnce());
    // The same number on another stage is another stored state.
    rerender(staged("stage_1_problem_framing"));
    await waitFor(() => expect(onAhead).toHaveBeenCalledTimes(2));
  });

  it("shows only the pushed versions of its own session", async () => {
    vi.spyOn(api, "listDocuments").mockResolvedValue([version(1, "First take.")]);
    const { rerender } = render(panel(0));
    await screen.findByText("First take.");
    const elsewhere = { ...version(2, "Another session."), session_id: "another-session" };
    rerender(panel(0, undefined, [elsewhere]));
    expect(screen.getByText("First take.")).toBeVisible();
    expect(screen.queryByText("Another session.")).not.toBeInTheDocument();
  });

  it("shows a newer version's document, not the comparison still loading", async () => {
    vi.spyOn(api, "listDocuments").mockResolvedValue([
      version(1, "First take."),
      version(2, "Second take."),
    ]);
    vi.spyOn(api, "documentDiff").mockImplementation(() => new Promise(() => {}));
    const onBehind = vi.fn();
    const { rerender } = render(panel(0, onBehind));
    await screen.findByText("Second take.");
    await userEvent.click(screen.getByRole("button", { name: "Compare with v1" }));
    expect(screen.queryByText("Second take.")).not.toBeInTheDocument();

    // An edit elsewhere writes v3: the review is about it, so its document is what shows.
    rerender(panel(0, onBehind, [version(3, "Third take.")]));
    expect(screen.getByText("Third take.")).toBeVisible();
    expect(screen.getByRole("button", { name: "Compare with v2" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
  });

  it("shows another stage's document, not a comparison opened on the first", async () => {
    vi.spyOn(api, "listDocuments").mockImplementation(async (_session, stage) =>
      [version(1, `First ${stage}.`), version(2, `Second ${stage}.`)].map((item) => ({
        ...item,
        stage,
      })),
    );
    vi.spyOn(api, "documentDiff").mockImplementation(() => new Promise(() => {}));
    const staged = (stage: StepDocument["stage"]) => (
      <DocumentPanel
        sessionId={SESSION}
        stage={stage}
        revision={0}
        comments={[]}
        readOnly={false}
        onComment={vi.fn(async () => true)}
      />
    );
    const { rerender } = render(staged("stage_0_pitch"));
    await screen.findByText("Second stage_0_pitch.");
    await userEvent.click(screen.getByRole("button", { name: "Compare with v1" }));

    rerender(staged("stage_1_problem_framing"));
    expect(await screen.findByText("Second stage_1_problem_framing.")).toBeVisible();
    expect(screen.getByRole("button", { name: "Compare with v1" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
  });

  it("distinguishes a missing stored version from a stage never started", async () => {
    vi.spyOn(api, "listDocuments").mockResolvedValue([]);
    render(panel(0, undefined, [], 1));
    expect(await screen.findByText(/latest document is unavailable/)).toBeVisible();
    expect(screen.queryByText(/The first reply in this stage/i)).toBeNull();
  });

  it("keeps a stage without a document empty while it is read again", async () => {
    vi.spyOn(api, "listDocuments")
      .mockResolvedValueOnce([])
      .mockImplementationOnce(() => new Promise(() => {}));
    const { rerender } = render(panel(0));
    expect(await screen.findByText(/The first reply in this stage/i)).toBeVisible();
    // A failed turn reads the session again: nothing is on its way to the document.
    rerender(panel(1));
    expect(screen.getByText(/The first reply in this stage/i)).toBeVisible();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("shows a pushed version before the history is first read", async () => {
    vi.spyOn(api, "listDocuments").mockImplementation(() => new Promise(() => {}));
    const { rerender } = render(panel(0));
    expect(screen.getByLabelText("Loading document")).toBeInTheDocument();
    rerender(panel(0, undefined, [version(1, "First take.")]));
    expect(screen.getByText("First take.")).toBeVisible();
    expect(screen.getByRole("status")).toHaveTextContent("Updating the document…");
  });

  it("asks for the stored session again when the workspace dropped the read it asked for", async () => {
    vi.spyOn(api, "listDocuments").mockResolvedValue([
      version(1, "First take."),
      version(2, "Second take."),
    ]);
    const onAhead = vi.fn();
    const ahead = (dropped: number) => (
      <DocumentPanel
        sessionId={SESSION}
        stage="stage_0_pitch"
        revision={0}
        stored={1}
        comments={[]}
        readOnly={false}
        onComment={vi.fn(async () => true)}
        onAhead={onAhead}
        aheadDropped={dropped}
      />
    );
    const { rerender } = render(ahead(0));
    await waitFor(() => expect(onAhead).toHaveBeenCalledOnce());
    rerender(ahead(1));
    await waitFor(() => expect(onAhead).toHaveBeenCalledTimes(2));
  });

  it("follows the latest version once the user chose it again", async () => {
    vi.spyOn(api, "listDocuments").mockResolvedValue([
      version(1, "First take."),
      version(2, "Second take."),
    ]);
    const onBehind = vi.fn();
    const { rerender } = render(panel(0, onBehind));
    await screen.findByText("Second take.");
    await userEvent.selectOptions(screen.getByLabelText("Version"), "1");
    await userEvent.selectOptions(screen.getByLabelText("Version"), "2");

    rerender(panel(0, onBehind, [version(3, "Third take.")]));
    expect(await screen.findByText("Third take.")).toBeVisible();
    await waitFor(() => expect(onBehind).toHaveBeenLastCalledWith(false));
  });

  it("tells while the latest version is not on screen", async () => {
    let resolve: (versions: StepDocument[]) => void = () => {};
    vi.spyOn(api, "listDocuments")
      .mockResolvedValueOnce([version(1, "First take.")])
      .mockImplementationOnce(() => new Promise((done) => (resolve = done)));
    const onBehind = vi.fn();
    const { rerender } = render(panel(0, onBehind));
    await screen.findByText("First take.");
    // The panel reports it from an effect, which may run just after the text shows.
    await waitFor(() => expect(onBehind).toHaveBeenLastCalledWith(false));

    rerender(panel(1, onBehind));
    expect(onBehind).toHaveBeenLastCalledWith(true);
    resolve([version(1, "First take."), version(2, "Second take.")]);
    await screen.findByText("Second take.");
    await waitFor(() => expect(onBehind).toHaveBeenLastCalledWith(false));

    // Reading an older version is behind too: a decision would be about another one.
    await userEvent.selectOptions(screen.getByLabelText("Version"), "1");
    expect(onBehind).toHaveBeenLastCalledWith(true);
    await userEvent.selectOptions(screen.getByLabelText("Version"), "2");
    expect(onBehind).toHaveBeenLastCalledWith(false);
  });

  it("keeps the version being read while a newer revision loads", async () => {
    let resolve: (versions: StepDocument[]) => void = () => {};
    vi.spyOn(api, "listDocuments")
      .mockResolvedValueOnce([version(1, "First take."), version(2, "Second take.")])
      .mockImplementationOnce(() => new Promise((done) => (resolve = done)));
    const { rerender } = render(panel(0));
    await userEvent.selectOptions(await screen.findByLabelText("Version"), "1");
    expect(screen.getByText("First take.")).toBeVisible();

    rerender(panel(1));
    expect(screen.getByText("First take.")).toBeVisible();
    resolve([version(1, "First take."), version(2, "Second take."), version(3, "Third take.")]);
    expect(await screen.findByText("Third take.")).toBeVisible();
  });
});
