import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api } from "@/lib/api/client";
import type { StepDocument } from "@/lib/backend/types";

import { DocumentPanel } from "./document-panel";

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

function panel(
  revision: number,
  onBehind?: (updating: boolean) => void,
  pushed: StepDocument[] = [],
) {
  return (
    <DocumentPanel
      sessionId={SESSION}
      stage="stage_0_pitch"
      revision={revision}
      pushed={pushed}
      asked
      comments={[]}
      readOnly={false}
      onComment={vi.fn(async () => true)}
      onBehind={onBehind}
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

  it("tells while the latest version is not on screen", async () => {
    let resolve: (versions: StepDocument[]) => void = () => {};
    vi.spyOn(api, "listDocuments")
      .mockResolvedValueOnce([version(1, "First take.")])
      .mockImplementationOnce(() => new Promise((done) => (resolve = done)));
    const onBehind = vi.fn();
    const { rerender } = render(panel(0, onBehind));
    await screen.findByText("First take.");
    expect(onBehind).toHaveBeenLastCalledWith(false);

    rerender(panel(1, onBehind));
    expect(onBehind).toHaveBeenLastCalledWith(true);
    resolve([version(1, "First take."), version(2, "Second take.")]);
    await screen.findByText("Second take.");
    expect(onBehind).toHaveBeenLastCalledWith(false);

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
