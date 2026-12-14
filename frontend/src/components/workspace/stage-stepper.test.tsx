import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { SessionPreferences } from "@/components/preferences/provider";
import { fieldsFixture, stage2Session, stageStateFixture } from "@/test/fixtures";

import { StageDetails } from "./stage-details";
import { StageStepper } from "./stage-stepper";

describe("StageStepper", () => {
  it("lists the eight stages, locks future ones and marks stale stages", async () => {
    const session = stage2Session();
    session.stage_states = {
      ...session.stage_states,
      stage_1_problem_framing: stageStateFixture("stage_1_problem_framing", { stale: true }),
    };
    const onSelect = vi.fn();
    render(<StageStepper session={session} selected={session.current_stage} onSelect={onSelect} />);
    const items = within(screen.getByRole("navigation", { name: "Stages" })).getAllByRole("button");
    expect(items).toHaveLength(8);
    expect(items[7]).toBeDisabled();
    expect(items[2]).toHaveAttribute("aria-current", "step");
    expect(within(items[1]).getByText("Stale")).toBeInTheDocument();

    await userEvent.click(items[0]);
    expect(onSelect).toHaveBeenCalledWith("stage_0_pitch");
  });

  it("shows the readiness score of each visited stage", () => {
    const session = stage2Session();
    render(<StageStepper session={session} selected={session.current_stage} onSelect={vi.fn()} />);
    const items = within(screen.getByRole("navigation", { name: "Stages" })).getAllByRole("button");
    expect(items[2]).toHaveTextContent("1/4 checks passed");
    expect(within(items[2]).getByText("In progress")).not.toHaveClass("sr-only");
    expect(within(items[2]).getByTitle("1 of 4 checks passed")).toBeInTheDocument();
  });
});

describe("StageDetails", () => {
  it("uses the check code in the session language without translating user details", () => {
    const stage = "stage_2_user_story_mapping";
    const session = stage2Session({
      stage_states: {
        [stage]: stageStateFixture(stage, {
          readiness: [
            {
              id: "contradictions",
              code: "contradictions.failed",
              message: "Reworded by the server",
              detail: "Free: yes / no",
              passed: false,
            },
          ],
        }),
      },
    });
    render(
      <SessionPreferences locale="fr">
        <StageDetails session={session} stage={stage} readOnly onEditField={vi.fn()} />
      </SessionPreferences>,
    );
    expect(screen.getByText("Contradictions non résolues : Free: yes / no")).toBeVisible();
  });

  it("shows readiness, coverage per field and saves an inline list edit", async () => {
    const session = stage2Session();
    const onEditField = vi.fn(async () => true);
    render(
      <StageDetails
        session={session}
        stage="stage_2_user_story_mapping"
        readOnly={false}
        onEditField={onEditField}
      />,
    );
    expect(screen.getByText("At least one persona is named.")).toBeInTheDocument();
    const mvp = document.querySelector('[data-field="mvp_scope"]') as HTMLElement;
    expect(within(mvp).getByText("partial")).toBeInTheDocument();
    expect(within(mvp).getByText("Release boundary unclear.")).toBeInTheDocument();
    const personas = document.querySelector('[data-field="actors_personas"]') as HTMLElement;
    expect(within(personas).getByText("missing")).toBeInTheDocument();
    // The coverage icon says it is missing: no extra tag on required fields.
    expect(within(personas).queryByText("required")).not.toBeInTheDocument();
    expect(within(personas).queryByText("optional")).not.toBeInTheDocument();
    expect(screen.queryByText(/Required field/)).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Edit MVP scope" }));
    const editor = screen.getByRole("textbox", { name: "MVP scope value" });
    expect(editor).toHaveValue("Plan a week");
    await userEvent.type(editor, "\nShare the list");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(onEditField).toHaveBeenCalledWith("mvp_scope", ["Plan a week", "Share the list"]);
    expect(screen.queryByRole("textbox", { name: "MVP scope value" })).not.toBeInTheDocument();
  });

  it("keeps the editor open when the save fails", async () => {
    const onEditField = vi.fn(async () => false);
    render(
      <StageDetails
        session={stage2Session()}
        stage="stage_2_user_story_mapping"
        readOnly={false}
        onEditField={onEditField}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: "Edit MVP scope" }));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(screen.getByRole("textbox", { name: "MVP scope value" })).toBeInTheDocument();
  });

  it("does not offer edits on an earlier stage: it must be reopened first", () => {
    render(
      <StageDetails
        session={stage2Session()}
        stage="stage_0_pitch"
        readOnly={false}
        onEditField={vi.fn()}
      />,
    );
    expect(screen.getByText("A weekly meal planner that builds the shopping list")).toBeVisible();
    expect(screen.queryByRole("button", { name: /^Edit/ })).not.toBeInTheDocument();
  });

  it("does not offer edits while the workspace is read-only", () => {
    render(
      <StageDetails
        session={stage2Session()}
        stage="stage_2_user_story_mapping"
        readOnly
        onEditField={vi.fn()}
      />,
    );
    expect(screen.queryByRole("button", { name: /^Edit/ })).not.toBeInTheDocument();
  });

  it("does not present a filled list of gaps as a successful check", () => {
    const stage = "stage_0_pitch";
    const session = stage2Session({
      current_stage: stage,
      stage_states: {
        [stage]: stageStateFixture(stage, {
          coverage: { pitch_summary: "partial", missing_information: "clear" },
          extracted_fields: fieldsFixture(stage, { missing_information: ["Who pays?"] }),
        }),
      },
    });
    render(<StageDetails session={session} stage={stage} readOnly onEditField={vi.fn()} />);
    const gaps = screen.getByText("Who pays?").closest("[data-field]");
    expect(gaps).not.toHaveTextContent("clear");
    expect(gaps?.querySelector(".text-good")).toBeNull();
    expect(screen.getByText("partial")).toBeInTheDocument();
  });

  it("marks the fields the gate does not require as optional", () => {
    const session = stage2Session();
    render(
      <StageDetails
        session={session}
        stage="stage_3_event_storming"
        readOnly={false}
        onEditField={vi.fn()}
      />,
    );
    const relevant = document.querySelector(
      '[data-field="event_storming_relevant"]',
    ) as HTMLElement;
    const events = document.querySelector('[data-field="domain_events"]') as HTMLElement;
    expect(within(relevant).queryByText("optional")).not.toBeInTheDocument();
    expect(within(events).getByText("optional")).toBeInTheDocument();
  });

  it("does not call a field optional once a rule of the stage requires it", () => {
    const base = stage2Session();
    const session = stage2Session({
      stage_states: {
        ...base.stage_states,
        stage_3_event_storming: stageStateFixture("stage_3_event_storming", {
          readiness: [
            {
              id: "field:domain_events",
              message: "Required field domain_events: missing",
              passed: false,
            },
          ],
        }),
      },
    });
    render(
      <StageDetails
        session={session}
        stage="stage_3_event_storming"
        readOnly={false}
        onEditField={vi.fn()}
      />,
    );
    const events = document.querySelector('[data-field="domain_events"]') as HTMLElement;
    expect(within(events).queryByText("optional")).not.toBeInTheDocument();
  });

  it("warns that a stale stage must be validated again, whatever changed the earlier stage", () => {
    const session = stage2Session();
    session.stage_states = {
      ...session.stage_states,
      stage_1_problem_framing: stageStateFixture("stage_1_problem_framing", { stale: true }),
    };
    render(
      <StageDetails
        session={session}
        stage="stage_1_problem_framing"
        readOnly={false}
        onEditField={vi.fn()}
      />,
    );
    // A benchmark saved on an earlier stage makes it stale too: no reopening is claimed.
    expect(
      screen.getByText(
        "An earlier stage changed after this one was written. Validate this stage again before relying on it.",
      ),
    ).toBeInTheDocument();
  });
});
