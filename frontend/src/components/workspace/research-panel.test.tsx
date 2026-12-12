import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import { api } from "@/lib/api/client";
import type { Benchmark, ResearchEvent } from "@/lib/backend/types";

import { ResearchPanel } from "./research-panel";

vi.mock("@/lib/api/client", () => ({
  api: { getResearch: vi.fn(), startResearch: vi.fn(), selectFeatures: vi.fn() },
}));

afterEach(() => vi.resetAllMocks());

it("hides the control when search is disabled", async () => {
  vi.mocked(api.getResearch).mockResolvedValue({ enabled: false, benchmarks: [] });
  render(<ResearchPanel sessionId="one" available disabled={false} onChanged={vi.fn()} />);
  await vi.waitFor(() => expect(api.getResearch).toHaveBeenCalledWith("one"));
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

it("shows empty research and a provider error without adding decisions", async () => {
  vi.mocked(api.getResearch).mockResolvedValue({ enabled: true, benchmarks: [] });
  vi.mocked(api.startResearch).mockImplementation(
    async function* (): AsyncGenerator<ResearchEvent> {
      yield { type: "research.started", data: {} };
      yield { type: "error", data: { message: "Research failed." } };
    },
  );
  const changed = vi.fn();
  render(<ResearchPanel sessionId="one" available disabled={false} onChanged={changed} />);
  await userEvent.click(await screen.findByRole("button", { name: "Find similar products" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The research failed");
  expect(changed).not.toHaveBeenCalled();
});

const benchmark = (selected_ids: string[]): Benchmark => ({
  id: "b1",
  version: 1,
  queries: ["tricount alternative"],
  results: [],
  selected_ids,
  synthesis: {
    products: [
      {
        name: "Spliit",
        url: "https://spliit.app",
        summary: "Open source expense sharing.",
        key_features: ["Groups"],
        pricing: "Free",
        evidence_urls: [],
      },
    ],
    features: [
      {
        id: "f1",
        feature: "Share link",
        recommendation: "adopt",
        products: ["Spliit"],
        justification: "No account needed.",
        evidence_urls: ["https://spliit.app"],
      },
    ],
    assumptions: [],
    open_questions: [],
  },
});

it("collapses the benchmark once the selected features are validated", async () => {
  vi.mocked(api.getResearch)
    .mockResolvedValueOnce({ enabled: true, benchmarks: [benchmark([])] })
    .mockResolvedValueOnce({ enabled: true, benchmarks: [benchmark(["f1"])] });
  vi.mocked(api.selectFeatures).mockResolvedValue(benchmark(["f1"]));
  const changed = vi.fn().mockResolvedValue(undefined);
  render(<ResearchPanel sessionId="one" available disabled={false} onChanged={changed} />);
  await userEvent.click(await screen.findByRole("checkbox"));
  // English puts no space before a colon.
  expect(screen.getByText("Spliit: No account needed.")).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "Keep selected features" }));
  expect(await screen.findByText(/1 feature kept/)).toBeVisible();
  expect(api.selectFeatures).toHaveBeenCalledWith("one", "b1", { selected_ids: ["f1"] });
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  expect(screen.queryByText("Spliit")).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Show benchmark" }));
  expect(screen.getByRole("checkbox")).toBeChecked();
});

it("starts collapsed when the latest benchmark already has a validated selection", async () => {
  vi.mocked(api.getResearch).mockResolvedValue({ enabled: true, benchmarks: [benchmark(["f1"])] });
  render(<ResearchPanel sessionId="one" available disabled={false} onChanged={vi.fn()} />);
  expect(await screen.findByRole("button", { name: "Show benchmark" })).toBeVisible();
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
});
