import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { PreferencesProvider } from "@/components/preferences/provider";
import { questionFixture } from "@/test/fixtures";

import { OpenQuestions } from "./open-questions";

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn() }) }));

describe("OpenQuestions", () => {
  it("highlights the recommended option and answers with the chosen one", async () => {
    const question = questionFixture();
    const onAnswer = vi.fn();
    render(<OpenQuestions questions={[question]} disabled={false} onAnswer={onAnswer} />);
    const region = screen.getByRole("region", { name: "Questions to answer" });
    expect(region).toHaveTextContent(question.question);
    // The reply above explains the question: the options do not repeat it.
    expect(screen.queryByText("It changes the data model.")).not.toBeInTheDocument();
    const recommended = screen.getByRole("button", { name: /^Yes.*recommended/ });
    expect(recommended).toHaveAttribute("data-recommended", "true");
    expect(screen.getByRole("button", { name: "No" })).not.toHaveAttribute("data-recommended");

    await userEvent.click(screen.getByRole("button", { name: "No" }));
    expect(onAnswer).toHaveBeenCalledWith([question], "No");
  });

  it("offers shared options once for the questions that all propose them", async () => {
    const generic = {
      options: ["Suggest answers", "Later"],
      recommended_option: "Suggest answers",
    };
    const questions = [
      questionFixture({ id: "q-1", question: "Who uses it?", ...generic }),
      questionFixture({ id: "q-2", question: "Which goal?" }),
      questionFixture({ id: "q-3", question: "Which budget?", ...generic }),
    ];
    const onAnswer = vi.fn();
    render(<OpenQuestions questions={questions} disabled={false} onAnswer={onAnswer} />);
    // One row of shared buttons instead of the same three buttons under each question.
    expect(screen.getAllByRole("button", { name: /^Suggest answers/ })).toHaveLength(1);
    expect(screen.getByText("One answer for these 2 questions:")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "No" })).toHaveLength(1);

    await userEvent.click(screen.getByRole("button", { name: "Later" }));
    expect(onAnswer).toHaveBeenCalledWith([questions[0], questions[2]], "Later");
  });

  it("does not repeat the questions the reply above already words", () => {
    const shared = { options: ["Suggest answers", "Simpler"], recommended_option: null };
    const questions = [
      questionFixture({ id: "q-1", question: "Who uses it?", ...shared }),
      questionFixture({ id: "q-2", question: "Which  goal?", ...shared }),
    ];
    const reply = "Two points remain:\n\n1. **Who uses it?**\n2. Which goal?";
    const { rerender } = render(
      <OpenQuestions questions={questions} reply={reply} disabled={false} onAnswer={vi.fn()} />,
    );
    expect(screen.queryByText("Who uses it?")).not.toBeInTheDocument();
    expect(screen.getByText("One answer for these 2 questions:")).toBeInTheDocument();
    // A question the reply leaves out keeps every wording.
    rerender(
      <OpenQuestions
        questions={questions}
        reply="Only: Who uses it?"
        disabled={false}
        onAnswer={vi.fn()}
      />,
    );
    expect(screen.getByText("Who uses it?")).toBeInTheDocument();
    expect(screen.getByText("Which goal?")).toBeInTheDocument();
  });

  it("speaks the language of the interface without exposing internal priority codes", () => {
    render(
      <PreferencesProvider locale="fr" theme="system">
        <OpenQuestions
          questions={[questionFixture({ priority: "scope" })]}
          disabled={false}
          onAnswer={vi.fn()}
        />
      </PreferencesProvider>,
    );
    expect(screen.getByRole("region", { name: "Questions à traiter" })).toBeInTheDocument();
    expect(screen.queryByText("scope")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Yes.*recommandé/ })).toHaveAttribute(
      "data-recommended",
      "true",
    );
  });

  it("keeps answers available while a turn runs", async () => {
    const onAnswer = vi.fn();
    const { rerender } = render(
      <OpenQuestions
        questions={[questionFixture()]}
        disabled={false}
        queueing
        onAnswer={onAnswer}
      />,
    );
    expect(screen.getByText(/sent together when it ends/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "No" }));
    expect(onAnswer).toHaveBeenCalledOnce();
    rerender(<OpenQuestions questions={[]} disabled={false} queueing onAnswer={onAnswer} />);
    expect(screen.queryByRole("region")).not.toBeInTheDocument();
  });

  it("disables answers while an action or review is pending", () => {
    render(<OpenQuestions questions={[questionFixture()]} disabled onAnswer={vi.fn()} />);
    expect(screen.getByRole("button", { name: "No" })).toBeDisabled();
  });

  it("wraps a long option inside the panel instead of overflowing it", () => {
    const option = "Immediate booking for members, approval only for outside associations";
    render(
      <OpenQuestions
        questions={[questionFixture({ options: [option], recommended_option: option })]}
        disabled={false}
        onAnswer={vi.fn()}
      />,
    );
    // A one-line button would be clipped by the panel.
    const button = screen.getByRole("button", { name: /^Immediate booking/ });
    expect(button).toHaveClass("max-w-full");
    expect(button).not.toHaveClass("whitespace-nowrap");
  });

  it("shows nothing without a question to answer by choice", () => {
    render(
      <OpenQuestions
        questions={[questionFixture({ options: [], recommended_option: null })]}
        disabled={false}
        onAnswer={vi.fn()}
      />,
    );
    expect(screen.queryByRole("region")).not.toBeInTheDocument();
  });
});
