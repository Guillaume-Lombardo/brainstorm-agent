import { render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { api } from "@/lib/api/client";
import { sessionFixture } from "@/test/fixtures";

import { SessionsList } from "./sessions-list";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("@/lib/api/client", () => ({
  api: { listSessions: vi.fn(), updateSession: vi.fn(), createSession: vi.fn() },
}));

afterEach(() => vi.resetAllMocks());

it("offers to rename a session only while it is not archived", async () => {
  vi.mocked(api.listSessions).mockResolvedValue({
    items: [
      sessionFixture({ session_id: "a", title: "Active" }),
      sessionFixture({ session_id: "b", title: "Shelved", archived: true }),
    ],
    total: 2,
    offset: 0,
    limit: 20,
  });
  render(<SessionsList />);
  expect(await screen.findByRole("button", { name: "Rename Active" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Restore Shelved" })).toBeInTheDocument();
  // The server keeps an archived session read-only: restore it first.
  expect(screen.queryByRole("button", { name: "Rename Shelved" })).not.toBeInTheDocument();
});
