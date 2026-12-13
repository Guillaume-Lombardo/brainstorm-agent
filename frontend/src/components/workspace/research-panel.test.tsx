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
  render(
    <ResearchPanel sessionId="one" disabled={false} onChanged={vi.fn().mockResolvedValue(true)} />,
  );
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
  const changed = vi.fn().mockResolvedValue(true);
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
  const changed = vi.fn().mockResolvedValue(true);
  render(<ResearchPanel sessionId="one" disabled={false} onChanged={changed} />);
  await userEvent.click(await screen.findByRole("checkbox"));
  // English puts no space before a colon.
  expect(screen.getByText("Spliit: No account needed.")).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "Keep selected features" }));
  expect(await screen.findByText(/1 feature kept/)).toBeVisible();
  // The selection the tab read goes along: another tab's save is then not overwritten.
  expect(api.selectFeatures).toHaveBeenCalledWith("one", "b1", {
    selected_ids: ["f1"],
    read_ids: [],
  });
  expect(changed).toHaveBeenCalledOnce();
  // The tab has room for it: the benchmark stays open, with the kept feature checked.
  expect(screen.getByRole("checkbox")).toBeChecked();
  expect(screen.getByText("Spliit")).toBeVisible();
});

it("keeps the selected features only once the selection changed", async () => {
  vi.mocked(api.getResearch).mockResolvedValue({ enabled: true, benchmarks: [benchmark(["f1"])] });
  render(
    <ResearchPanel sessionId="one" disabled={false} onChanged={vi.fn().mockResolvedValue(true)} />,
  );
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
  const changed = vi.fn().mockResolvedValue(true);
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
  const changed = vi.fn().mockResolvedValue(true);
  render(<ResearchPanel sessionId="one" disabled={false} onChanged={changed} />);
  await userEvent.click(await screen.findByRole("button", { name: "Find similar products" }));
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("Session archived");
  expect(alert).not.toHaveTextContent("The research failed");
  expect(changed).toHaveBeenCalledOnce();
});

/** The benchmark with a second proposed feature. */
const twoFeatures = (selected_ids: string[]): Benchmark => {
  const base = benchmark(selected_ids);
  const [first] = base.synthesis.features;
  return {
    ...base,
    synthesis: {
      ...base.synthesis,
      features: [first, { ...first, id: "f2", feature: "Offline mode" }],
    },
  };
};

it("says a selection is being saved, not searched", async () => {
  vi.mocked(api.getResearch).mockResolvedValue({ enabled: true, benchmarks: [benchmark([])] });
  let resolve: (value: Benchmark) => void = () => undefined;
  vi.mocked(api.selectFeatures).mockReturnValue(
    new Promise<Benchmark>((done) => {
      resolve = done;
    }),
  );
  render(
    <ResearchPanel sessionId="one" disabled={false} onChanged={vi.fn().mockResolvedValue(true)} />,
  );
  await userEvent.click(await screen.findByRole("checkbox"));
  await userEvent.click(screen.getByRole("button", { name: "Keep selected features" }));
  expect(screen.getByRole("status")).toHaveTextContent("Saving…");
  expect(screen.queryByText("Searching…")).not.toBeInTheDocument();
  resolve(benchmark(["f1"]));
  await vi.waitFor(() => expect(screen.queryByRole("status")).not.toBeInTheDocument());
});

it("shows the selection another tab saved and keeps the user's picks to save over it", async () => {
  let reread: (value: { enabled: boolean; benchmarks: Benchmark[] }) => void = () => undefined;
  const reloaded = new Promise<{ enabled: boolean; benchmarks: Benchmark[] }>((done) => {
    reread = done;
  });
  vi.mocked(api.getResearch)
    .mockResolvedValueOnce({ enabled: true, benchmarks: [twoFeatures([])] })
    .mockReturnValueOnce(reloaded)
    .mockResolvedValue({ enabled: true, benchmarks: [twoFeatures(["f2"])] });
  vi.mocked(api.selectFeatures)
    .mockRejectedValueOnce(
      new ApiError(
        409,
        "selection_changed",
        "Another tab saved a different selection meanwhile. Check it before saving yours.",
      ),
    )
    .mockResolvedValueOnce(twoFeatures(["f1"]));
  const changed = vi.fn().mockResolvedValue(true);
  render(<ResearchPanel sessionId="one" disabled={false} onChanged={changed} />);
  const [first, second] = await screen.findAllByRole("checkbox");
  await userEvent.click(first);
  await userEvent.click(screen.getByRole("button", { name: "Keep selected features" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The selection changed");
  // While the saved selection is read again, nothing can be sent on the one shown before.
  expect(screen.getByRole("button", { name: "Keep selected features" })).toBeDisabled();
  expect(screen.queryByRole("status")).not.toBeInTheDocument();
  reread({ enabled: true, benchmarks: [twoFeatures(["f2"])] });
  // The saved selection is told; the picks of this tab stay, ready to be saved over it.
  expect(await screen.findByText(/1 feature kept/)).toBeVisible();
  expect(first).toBeChecked();
  expect(second).not.toBeChecked();
  // The feature the other tab kept is marked, next to the picks of this tab.
  expect(screen.getByText("Offline mode").parentElement).toHaveTextContent("kept");
  expect(screen.getByText("Share link").parentElement).not.toHaveTextContent("kept");
  const keep = screen.getByRole("button", { name: "Keep selected features" });
  expect(keep).toBeEnabled();
  await userEvent.click(keep);
  expect(api.selectFeatures).toHaveBeenLastCalledWith("one", "b1", {
    selected_ids: ["f1"],
    read_ids: ["f2"],
  });
});

it("tells why a research could not start", async () => {
  vi.mocked(api.getResearch).mockResolvedValue({ enabled: true, benchmarks: [] });
  vi.mocked(api.startResearch).mockImplementation(() => {
    throw new ApiError(429, "rate_limited", "Too many requests.", 30);
  });
  const changed = vi.fn().mockResolvedValue(true);
  render(<ResearchPanel sessionId="one" disabled={false} onChanged={changed} />);
  await userEvent.click(await screen.findByRole("button", { name: "Find similar products" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Try again in 30 s.");
  expect(changed).not.toHaveBeenCalled();
});

it("tells when the benchmark cannot be read again after a refusal, and saves nothing until reloaded", async () => {
  vi.mocked(api.getResearch)
    .mockResolvedValueOnce({ enabled: true, benchmarks: [twoFeatures([])] })
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValue({ enabled: true, benchmarks: [twoFeatures(["f2"])] });
  vi.mocked(api.selectFeatures).mockRejectedValueOnce(
    new ApiError(409, "selection_changed", "Another tab saved a different selection meanwhile."),
  );
  const changed = vi.fn().mockResolvedValue(true);
  render(<ResearchPanel sessionId="one" disabled={false} onChanged={changed} />);
  const [first] = await screen.findAllByRole("checkbox");
  await userEvent.click(first);
  await userEvent.click(screen.getByRole("button", { name: "Keep selected features" }));
  // The failed reading is told, not swallowed: saving waits for a successful reload.
  expect(await screen.findByText(/could not be read again/)).toBeVisible();
  expect(screen.getByRole("button", { name: "Keep selected features" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Find similar products" })).toBeDisabled();
  expect(first).toBeChecked();
  expect(changed).toHaveBeenCalledTimes(1);
  await userEvent.click(screen.getByRole("button", { name: "Reload" }));
  expect(await screen.findByText(/1 feature kept/)).toBeVisible();
  // The session is read again too: the document and checks may have changed with the benchmark.
  expect(changed).toHaveBeenCalledTimes(2);
  expect(screen.queryByText(/could not be read again/)).not.toBeInTheDocument();
  expect(first).toBeChecked();
  expect(screen.getByRole("button", { name: "Keep selected features" })).toBeEnabled();
});

it("keeps saving locked while the session itself cannot be read again", async () => {
  vi.mocked(api.getResearch).mockResolvedValue({ enabled: true, benchmarks: [twoFeatures([])] });
  vi.mocked(api.selectFeatures).mockRejectedValueOnce(
    new ApiError(409, "selection_changed", "Another tab saved a different selection meanwhile."),
  );
  // The benchmark reads again, the session does not, then does.
  const changed = vi
    .fn()
    .mockResolvedValueOnce(false)
    .mockResolvedValueOnce(false)
    .mockResolvedValue(true);
  render(<ResearchPanel sessionId="one" disabled={false} onChanged={changed} />);
  const [first] = await screen.findAllByRole("checkbox");
  await userEvent.click(first);
  await userEvent.click(screen.getByRole("button", { name: "Keep selected features" }));
  expect(await screen.findByText(/could not be read again/)).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "Reload" }));
  expect(changed).toHaveBeenCalledTimes(2);
  expect(screen.getByText(/could not be read again/)).toBeVisible();
  expect(screen.getByRole("button", { name: "Keep selected features" })).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: "Reload" }));
  expect(await screen.findByRole("button", { name: "Keep selected features" })).toBeEnabled();
  expect(screen.queryByText(/could not be read again/)).not.toBeInTheDocument();
});

it("keeps a saved selection saved when reading it back fails, and locks the panel as stale", async () => {
  vi.mocked(api.getResearch)
    .mockResolvedValueOnce({ enabled: true, benchmarks: [benchmark([])] })
    .mockRejectedValueOnce(new Error("offline"));
  vi.mocked(api.selectFeatures).mockResolvedValue(benchmark(["f1"]));
  const changed = vi.fn().mockResolvedValue(true);
  render(<ResearchPanel sessionId="one" disabled={false} onChanged={changed} />);
  await userEvent.click(await screen.findByRole("checkbox"));
  await userEvent.click(screen.getByRole("button", { name: "Keep selected features" }));
  const alert = await screen.findByRole("alert");
  // The save went through: only the read after it failed.
  expect(alert).toHaveTextContent("The benchmark could not be read again");
  expect(screen.queryByText("The selection could not be saved.")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Find similar products" })).toBeDisabled();
});

it("locks the panel as stale when the session cannot be read after a search", async () => {
  vi.mocked(api.getResearch).mockResolvedValue({ enabled: true, benchmarks: [benchmark([])] });
  vi.mocked(api.startResearch).mockImplementation(
    async function* (): AsyncGenerator<ResearchEvent> {
      yield { type: "research.completed", data: benchmark([]) };
    },
  );
  const changed = vi.fn().mockResolvedValue(false);
  render(<ResearchPanel sessionId="one" disabled={false} onChanged={changed} />);
  await userEvent.click(await screen.findByRole("button", { name: "Find similar products" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The benchmark could not be read again",
  );
  expect(screen.getByRole("button", { name: "Keep selected features" })).toBeDisabled();
  // A reload that reads both again unlocks it.
  vi.mocked(changed).mockResolvedValue(true);
  await userEvent.click(screen.getByRole("button", { name: "Reload" }));
  await vi.waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
});

it("stops telling a search runs once the session changed, while it is read again", async () => {
  vi.mocked(api.getResearch).mockResolvedValue({ enabled: true, benchmarks: [] });
  vi.mocked(api.startResearch).mockImplementation(
    async function* (): AsyncGenerator<ResearchEvent> {
      yield {
        type: "error",
        data: { message: "This session is archived.", reason: "session_archived" },
      };
    },
  );
  let finish: (read: boolean) => void = () => undefined;
  const changed = vi.fn(() => new Promise<boolean>((resolve) => (finish = resolve)));
  render(<ResearchPanel sessionId="one" disabled={false} onChanged={changed} />);
  await userEvent.click(await screen.findByRole("button", { name: "Find similar products" }));
  await vi.waitFor(() => expect(changed).toHaveBeenCalledOnce());
  // The search is over: only the read runs, and nothing may be sent meanwhile.
  expect(screen.queryByText("Searching…")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Find similar products" })).toBeDisabled();
  finish(true);
  await vi.waitFor(() =>
    expect(screen.getByRole("button", { name: "Find similar products" })).toBeEnabled(),
  );
});

it("reads a benchmark stored before the stream was cut", async () => {
  vi.mocked(api.getResearch)
    .mockResolvedValueOnce({ enabled: true, benchmarks: [] })
    .mockResolvedValueOnce({ enabled: true, benchmarks: [benchmark([])] });
  vi.mocked(api.startResearch).mockImplementation(
    async function* (): AsyncGenerator<ResearchEvent> {
      yield { type: "research.completed", data: benchmark([]) };
      throw new TypeError("network error");
    },
  );
  const changed = vi.fn().mockResolvedValue(true);
  render(<ResearchPanel sessionId="one" disabled={false} onChanged={changed} />);
  await userEvent.click(await screen.findByRole("button", { name: "Find similar products" }));
  expect(await screen.findByText("Spliit")).toBeVisible();
  expect(changed).toHaveBeenCalledOnce();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});
