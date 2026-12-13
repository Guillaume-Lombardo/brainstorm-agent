import { render, screen, within } from "@testing-library/react";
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
    const generic = { options: ["Now", "Later"], recommended_option: "Now" };
    const questions = [
      questionFixture({ id: "q-1", question: "Who uses it?", ...generic }),
      questionFixture({ id: "q-2", question: "Which goal?" }),
      questionFixture({ id: "q-3", question: "Which budget?", ...generic }),
    ];
    const onAnswer = vi.fn();
    render(<OpenQuestions questions={questions} disabled={false} onAnswer={onAnswer} />);
    // One row of shared buttons instead of the same buttons under each question.
    expect(screen.getAllByRole("button", { name: /^Now/ })).toHaveLength(1);
    expect(screen.getByText("One answer for these 2 questions:")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "No" })).toHaveLength(1);

    await userEvent.click(screen.getByRole("button", { name: "Later" }));
    expect(onAnswer).toHaveBeenCalledWith([questions[0], questions[2]], "Later");
  });

  it("offers help one question at a time, apart from the answers and never recommended", async () => {
    const suggest = "Suggest a few answers I can choose from";
    const simpler = "Ask me a simpler question about it";
    const help = {
      options: [suggest, simpler],
      recommended_option: null,
      help_options: [
        { kind: "suggest" as const, option: suggest },
        { kind: "simpler" as const, option: simpler },
      ],
    };
    const questions = [
      questionFixture({ id: "q-1", question: "Who uses it?", field: "problem_statement", ...help }),
      questionFixture({ id: "q-2", question: "Which goal?", ...help }),
      questionFixture({
        id: "q-3",
        question: "Which budget?",
        ...help,
        options: ["Small", "Large", suggest, simpler],
      }),
    ];
    const onAnswer = vi.fn();
    render(
      <OpenQuestions
        questions={questions}
        reply="First: **Which goal?**"
        disabled={false}
        onAnswer={onAnswer}
      />,
    );
    // The third question offers its answers, then its help under them, named once.
    expect(screen.getByRole("button", { name: "Small" })).toBeInTheDocument();
    expect(screen.getAllByText("Which budget?")).toHaveLength(1);
    expect(screen.getAllByRole("button", { name: /^Suggest answers: / })).toHaveLength(3);
    expect(screen.getByRole("button", { name: "Suggest answers: Which budget?" })).toBeVisible();
    expect(screen.queryByText(/One answer for these/)).not.toBeInTheDocument();
    expect(screen.queryByText("★")).not.toBeInTheDocument();
    expect(screen.getByText("Need help with a question?")).toBeInTheDocument();
    // A question is named by its field, worded in the reply or not; one with no field, by its
    // wording. The full wording stays at hand.
    const rows = screen.getAllByRole("group");
    expect(rows.map((row) => row.getAttribute("aria-label"))).toEqual(["Problem", "Which goal?"]);
    // The full wording opens from the short label, by touch or keyboard too.
    const problem = screen.getByRole("button", { name: "Problem" });
    expect(problem).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText("Who uses it?")).not.toBeInTheDocument();
    await userEvent.click(problem);
    expect(problem).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("Who uses it?")).toBeInTheDocument();
    const goal = within(screen.getByRole("group", { name: "Which goal?" }));
    expect(goal.getByRole("button", { name: "Suggest answers: Which goal?" })).not.toHaveAttribute(
      "data-recommended",
    );
    await userEvent.click(goal.getByRole("button", { name: "Simpler question: Which goal?" }));
    // Help goes to the one question it is asked on, with the text the server offered.
    expect(onAnswer).toHaveBeenCalledWith([questions[1]], simpler);
  });

  it("gathers the help of a question behind one button on phones", async () => {
    const suggest = "Suggest a few answers I can choose from";
    const simpler = "Ask me a simpler question about it";
    const question = questionFixture({
      id: "q-1",
      question: "Which goal?",
      options: [suggest, simpler],
      recommended_option: null,
      help_options: [
        { kind: "suggest" as const, option: suggest },
        { kind: "simpler" as const, option: simpler },
      ],
    });
    const onAnswer = vi.fn();
    render(<OpenQuestions questions={[question]} disabled={false} onAnswer={onAnswer} />);
    const menu = screen.getByRole("button", { name: "Help: Which goal?" });
    // Hidden from wider screens by its class, as the actions are on phones until it opens.
    expect(menu).toHaveClass("sm:hidden");
    expect(menu).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByTestId("help-actions")).toHaveClass("hidden", "sm:flex");
    await userEvent.click(menu);
    expect(menu).toHaveAttribute("aria-expanded", "true");
    // Open, it reads as pressed: its style follows the state it announces.
    expect(menu).toHaveClass("aria-expanded:border-primary", "aria-expanded:bg-accent");
    expect(screen.getByTestId("help-actions")).not.toHaveClass("hidden");
    await userEvent.click(screen.getByRole("button", { name: "Suggest answers: Which goal?" }));
    expect(onAnswer).toHaveBeenCalledWith([question], suggest);
  });

  it("names questions on the same field by their wording", () => {
    const help = {
      options: ["Suggest answers", "Simpler question"],
      help_options: [
        { kind: "suggest" as const, option: "Suggest answers" },
        { kind: "simpler" as const, option: "Simpler question" },
      ],
      field: "target_users",
      recommended_option: null,
    };
    render(
      <OpenQuestions
        questions={[
          questionFixture({ id: "q-1", question: "Who buys it?", ...help }),
          questionFixture({ id: "q-2", question: "Who uses it daily?", ...help }),
        ]}
        reply="**Who buys it?** And **who uses it daily?**"
        disabled={false}
        onAnswer={vi.fn()}
      />,
    );
    const rows = screen.getAllByRole("group", { name: /./ });
    expect(rows.map((row) => row.getAttribute("aria-label"))).toEqual([
      "Who buys it?",
      "Who uses it daily?",
    ]);
    expect(
      screen.getByRole("button", { name: "Suggest answers: Who uses it daily?" }),
    ).toBeVisible();
  });

  it("does not repeat the questions the reply above already words", () => {
    const shared = { options: ["Now", "Later"], recommended_option: null };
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
