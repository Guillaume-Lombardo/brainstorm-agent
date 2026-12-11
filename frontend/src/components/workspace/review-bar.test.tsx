import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { stage2Session, stageStateFixture } from "@/test/fixtures";

import { ReviewBar } from "./review-bar";

const pending = stage2Session({
  pending_human_review: {
    from_stage: "stage_2_user_story_mapping",
    to_stage: "stage_3_event_storming",
    summary: "Story map complete.",
    transition_decision_reason: "All gates passed.",
    requested_at: "2026-12-11T20:05:42.123456Z",
  },
});
const shown = pending.pending_human_review;

describe("ReviewBar", () => {
  it("approves the pending stage", async () => {
    const onReview = vi.fn(async () => true);
    render(
      <ReviewBar
        session={pending}
        selected="stage_2_user_story_mapping"
        disabled={false}
        onReview={onReview}
        onReopen={vi.fn()}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    // The decision names the review that was on screen, not only its stage.
    expect(onReview).toHaveBeenCalledWith(shown, "approve");
  });

  it("asks for a note before requesting changes", async () => {
    const onReview = vi.fn(async () => true);
    render(
      <ReviewBar
        session={pending}
        selected="stage_2_user_story_mapping"
        disabled={false}
        onReview={onReview}
        onReopen={vi.fn()}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: "Request changes" }));
    await userEvent.type(await screen.findByLabelText("Note"), "Split the backbone");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(onReview).toHaveBeenCalledWith(shown, "request_changes", "Split the backbone");
  });

  it("keeps the note when the decision is refused", async () => {
    const onReview = vi.fn(async () => false);
    render(
      <ReviewBar
        session={pending}
        selected="stage_2_user_story_mapping"
        disabled={false}
        onReview={onReview}
        onReopen={vi.fn()}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: "Request changes" }));
    await userEvent.type(await screen.findByLabelText("Note"), "Split the backbone");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await userEvent.click(screen.getByRole("button", { name: "Request changes" }));
    expect(await screen.findByLabelText("Note")).toHaveValue("Split the backbone");
  });

  it("does not carry a kept note over to the next stage's review", async () => {
    const onReview = vi.fn(async () => false);
    const bar = (session: typeof pending) => (
      <ReviewBar
        session={session}
        selected={session.current_stage}
        disabled={false}
        onReview={onReview}
        onReopen={vi.fn()}
      />
    );
    const { rerender } = render(bar(pending));
    await userEvent.click(screen.getByRole("button", { name: "Request changes" }));
    await userEvent.type(await screen.findByLabelText("Note"), "Split the backbone");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));

    const next = {
      ...pending,
      current_stage: "stage_3_event_storming" as const,
      pending_human_review: {
        ...shown!,
        from_stage: "stage_3_event_storming" as const,
        to_stage: "stage_4_impact_mapping" as const,
      },
    };
    rerender(bar(next));
    await userEvent.click(screen.getByRole("button", { name: "Reject" }));
    expect(await screen.findByLabelText("Note")).toHaveValue("");
  });

  it("rejects with an optional note", async () => {
    const onReview = vi.fn(async () => true);
    render(
      <ReviewBar
        session={pending}
        selected="stage_2_user_story_mapping"
        disabled={false}
        onReview={onReview}
        onReopen={vi.fn()}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: "Reject" }));
    await userEvent.click(await screen.findByRole("button", { name: "Reject" }));
    expect(onReview).toHaveBeenCalledWith(shown, "reject", undefined);
  });

  it("opens the document under review on a phone", async () => {
    const onRead = vi.fn();
    render(
      <ReviewBar
        session={pending}
        selected="stage_2_user_story_mapping"
        disabled
        onReview={vi.fn()}
        onReopen={vi.fn()}
        onRead={onRead}
      />,
    );
    const read = screen.getByRole("button", { name: "Read the document" });
    // Side by side, the document is already on screen; reading stays possible while busy.
    expect(read).toHaveClass("lg:hidden");
    expect(read).toBeEnabled();
    await userEvent.click(read);
    expect(onRead).toHaveBeenCalledWith("stage_2_user_story_mapping");
  });

  it("offers to reopen a validated earlier stage", async () => {
    const onReopen = vi.fn(async () => undefined);
    render(
      <ReviewBar
        session={stage2Session()}
        selected="stage_1_problem_framing"
        disabled={false}
        onReview={vi.fn()}
        onReopen={onReopen}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: "Reopen Problem framing" }));
    expect(onReopen).toHaveBeenCalledWith("stage_1_problem_framing");
  });

  it("holds decisions, not reopening, while an older version is read", () => {
    render(
      <ReviewBar
        session={pending}
        selected="stage_1_problem_framing"
        disabled={false}
        reviewBehind
        onReview={vi.fn()}
        onReopen={vi.fn()}
      />,
    );
    expect(screen.getByRole("button", { name: "Approve" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Reject" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Reopen Problem framing" })).toBeEnabled();
  });

  it("holds a note decision when an older version appears while the note is open", async () => {
    const user = userEvent.setup();
    const onReview = vi.fn().mockResolvedValue(true);
    const props = {
      session: pending,
      selected: "stage_1_problem_framing" as const,
      disabled: false,
      onReview,
      onReopen: vi.fn(),
    };
    const { rerender } = render(<ReviewBar {...props} />);
    await user.click(screen.getByRole("button", { name: "Reject" }));
    await user.type(screen.getByLabelText("Note"), "Wrong market");
    rerender(<ReviewBar {...props} reviewBehind />);
    const confirm = screen.getByRole("dialog").querySelector("button[type=submit]");
    expect(confirm).toBeDisabled();
    fireEvent.submit(screen.getByLabelText("Note").closest("form")!);
    expect(onReview).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Note")).toHaveValue("Wrong market");
  });

  it("renders nothing for the active stage without a pending review", () => {
    const { container } = render(
      <ReviewBar
        session={stage2Session()}
        selected="stage_2_user_story_mapping"
        disabled={false}
        onReview={vi.fn()}
        onReopen={vi.fn()}
      />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("does not offer to reopen a stage the session never reached", () => {
    const session = stage2Session();
    render(
      <ReviewBar
        session={{
          ...session,
          stage_states: {
            ...session.stage_states,
            stage_5_risk_storming: stageStateFixture("stage_5_risk_storming"),
          },
        }}
        selected="stage_5_risk_storming"
        disabled={false}
        onReview={vi.fn()}
        onReopen={vi.fn()}
      />,
    );
    expect(screen.queryByRole("button", { name: /^Reopen/ })).not.toBeInTheDocument();
  });
});
