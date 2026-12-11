import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { ResearchPanel } from "./research-panel";

afterEach(() => vi.unstubAllGlobals());

it("hides the control when search is disabled", async () => {
  const fetcher = vi.fn().mockResolvedValue(Response.json({ enabled: false, benchmarks: [] }));
  vi.stubGlobal("fetch", fetcher);
  render(<ResearchPanel sessionId="one" available disabled={false} onChanged={vi.fn()} />);
  await vi.waitFor(() => expect(fetcher).toHaveBeenCalled());
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

it("shows empty research and a provider error without adding decisions", async () => {
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(Response.json({ enabled: true, benchmarks: [] }))
    .mockResolvedValueOnce(new Response("event: error\ndata: {}\n\n"));
  vi.stubGlobal("fetch", fetcher);
  const changed = vi.fn();
  render(<ResearchPanel sessionId="one" available disabled={false} onChanged={changed} />);
  await userEvent.click(await screen.findByRole("button", { name: "Find similar products" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The research failed");
  expect(changed).not.toHaveBeenCalled();
});

const benchmark = (selected_ids: string[]) => ({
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
      },
    ],
  },
});

it("collapses the benchmark once the selected features are validated", async () => {
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(Response.json({ enabled: true, benchmarks: [benchmark([])] }))
    .mockResolvedValueOnce(new Response(null, { status: 204 }))
    .mockResolvedValueOnce(Response.json({ enabled: true, benchmarks: [benchmark(["f1"])] }));
  vi.stubGlobal("fetch", fetcher);
  const changed = vi.fn().mockResolvedValue(undefined);
  render(<ResearchPanel sessionId="one" available disabled={false} onChanged={changed} />);
  await userEvent.click(await screen.findByRole("checkbox"));
  // English puts no space before a colon.
  expect(screen.getByText("Spliit: No account needed.")).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "Keep selected features" }));
  expect(await screen.findByText(/1 feature kept/)).toBeVisible();
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  expect(screen.queryByText("Spliit")).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Show benchmark" }));
  expect(screen.getByRole("checkbox")).toBeChecked();
});

it("starts collapsed when the latest benchmark already has a validated selection", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(Response.json({ enabled: true, benchmarks: [benchmark(["f1"])] })),
  );
  render(<ResearchPanel sessionId="one" available disabled={false} onChanged={vi.fn()} />);
  expect(await screen.findByRole("button", { name: "Show benchmark" })).toBeVisible();
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
});
