import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import { api } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import type { Benchmark, ResearchEvent } from "@/lib/backend/types";

import { ResearchPanel } from "./research-panel";

vi.mock("@/lib/api/client", () => ({
  api: { getResearch: vi.fn(), startResearch: vi.fn(), selectFeatures: vi.fn() },
}));

afterEach(() => vi.resetAllMocks());

it("hides the control when search is disabled", async () => {
  vi.mocked(api.getResearch).mockResolvedValue({ enabled: false, benchmarks: [] });
  render(<ResearchPanel sessionId="one" disabled={false} onChanged={vi.fn()} />);
  await vi.waitFor(() => expect(api.getResearch).toHaveBeenCalledWith("one"));
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

it("shows empty research and a provider error without adding decisions", async () => {
  vi.mocked(api.getResearch).mockResolvedValue({ enabled: true, benchmarks: [] });
  vi.mocked(api.startResearch).mockImplementation(
    async function* (): AsyncGenerator<ResearchEvent> {
      yield { type: "research.started", data: {} };
      yield { type: "error", data: { message: "Research failed.", reason: null } };
    },
  );
  const changed = vi.fn();
  render(<ResearchPanel sessionId="one" disabled={false} onChanged={changed} />);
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

it("keeps the benchmark readable once the selected features are validated", async () => {
  vi.mocked(api.getResearch)
    .mockResolvedValueOnce({ enabled: true, benchmarks: [benchmark([])] })
    .mockResolvedValueOnce({ enabled: true, benchmarks: [benchmark(["f1"])] });
  vi.mocked(api.selectFeatures).mockResolvedValue(benchmark(["f1"]));
  const changed = vi.fn().mockResolvedValue(undefined);
  render(<ResearchPanel sessionId="one" disabled={false} onChanged={changed} />);
  await userEvent.click(await screen.findByRole("checkbox"));
  // English puts no space before a colon.
  expect(screen.getByText("Spliit: No account needed.")).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "Keep selected features" }));
  expect(await screen.findByText(/1 feature kept/)).toBeVisible();
  expect(api.selectFeatures).toHaveBeenCalledWith("one", "b1", { selected_ids: ["f1"] });
  expect(changed).toHaveBeenCalledOnce();
  // The tab has room for it: the benchmark stays open, with the kept feature checked.
  expect(screen.getByRole("checkbox")).toBeChecked();
  expect(screen.getByText("Spliit")).toBeVisible();
});

it("keeps the selected features only once the selection changed", async () => {
  vi.mocked(api.getResearch).mockResolvedValue({ enabled: true, benchmarks: [benchmark(["f1"])] });
  render(<ResearchPanel sessionId="one" disabled={false} onChanged={vi.fn()} />);
  const keep = await screen.findByRole("button", { name: "Keep selected features" });
  expect(keep).toBeDisabled();
  await userEvent.click(screen.getByRole("checkbox"));
  expect(keep).toBeEnabled();
  // Back to the stored selection: nothing left to keep.
  await userEvent.click(screen.getByRole("checkbox"));
  expect(keep).toBeDisabled();
});

it("tells why a selection was refused, and reads the session again", async () => {
  vi.mocked(api.getResearch).mockResolvedValue({ enabled: true, benchmarks: [benchmark([])] });
  vi.mocked(api.selectFeatures).mockRejectedValue(
    new ApiError(
      409,
      "session_archived",
      "This session is archived. Unarchive it before changing it.",
    ),
  );
  const changed = vi.fn().mockResolvedValue(undefined);
  render(<ResearchPanel sessionId="one" disabled={false} onChanged={changed} />);
  await userEvent.click(await screen.findByRole("checkbox"));
  await userEvent.click(screen.getByRole("button", { name: "Keep selected features" }));
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("Session archived");
  expect(alert).toHaveTextContent("This session is archived");
  expect(changed).toHaveBeenCalledOnce();
  // The stored benchmark is read again too: another tab may have run a newer one. The same one
  // keeps the user's picks.
  expect(api.getResearch).toHaveBeenCalledTimes(2);
  expect(screen.getByRole("checkbox")).toBeChecked();
});

it("tells a research stopped because the session changed, and reads the session again", async () => {
  vi.mocked(api.getResearch).mockResolvedValue({ enabled: true, benchmarks: [] });
  vi.mocked(api.startResearch).mockImplementation(
    async function* (): AsyncGenerator<ResearchEvent> {
      yield { type: "research.started", data: {} };
      yield {
        type: "error",
        data: {
          message: "This session is archived. Unarchive it before changing it.",
          reason: "session_archived",
        },
      };
    },
  );
  const changed = vi.fn().mockResolvedValue(undefined);
  render(<ResearchPanel sessionId="one" disabled={false} onChanged={changed} />);
  await userEvent.click(await screen.findByRole("button", { name: "Find similar products" }));
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("Session archived");
  expect(alert).not.toHaveTextContent("The research failed");
  expect(changed).toHaveBeenCalledOnce();
});

it("tells why a research could not start", async () => {
  vi.mocked(api.getResearch).mockResolvedValue({ enabled: true, benchmarks: [] });
  vi.mocked(api.startResearch).mockImplementation(() => {
    throw new ApiError(429, "rate_limited", "Too many requests.", 30);
  });
  const changed = vi.fn();
  render(<ResearchPanel sessionId="one" disabled={false} onChanged={changed} />);
  await userEvent.click(await screen.findByRole("button", { name: "Find similar products" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Try again in 30 s.");
  expect(changed).not.toHaveBeenCalled();
});
