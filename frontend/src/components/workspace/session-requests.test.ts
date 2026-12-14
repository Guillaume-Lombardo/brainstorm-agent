import { describe, expect, it, vi } from "vitest";

import { SessionRequests, STOPPED } from "./session-requests";

describe("session request sequencing", () => {
  it("reads for the benchmark after the entire turn and its final read", async () => {
    const requests = new SessionRequests();
    const loaded = vi.fn();
    const end = requests.beginWrite("turn");
    const reload = vi.fn(() => requests.read(async () => "after benchmark", { loaded }));
    const refresh = requests.refresh(reload);

    expect(reload).not.toHaveBeenCalled();
    await requests.read(async () => "after turn", { loaded });
    expect(reload).not.toHaveBeenCalled();
    end();

    await expect(refresh).resolves.toBe(true);
    expect(loaded.mock.calls).toEqual([["after turn"], ["after benchmark"]]);
  });

  it("ignores a stale read failure after a write showed a newer session", async () => {
    const requests = new SessionRequests();
    const failed = vi.fn();
    let reject!: (error: Error) => void;
    const fetch = new Promise<string>((_, fail) => (reject = fail));
    const refresh = requests.refresh(() => requests.read(() => fetch, { failed }));

    const end = requests.beginWrite("change");
    requests.showChange();
    end();

    await expect(refresh).resolves.toBe(true);
    reject(new Error("stale failure"));
    await fetch.catch(() => undefined);
    expect(failed).not.toHaveBeenCalled();
  });

  it("reads again when the replacement turn's final read was stopped", async () => {
    const requests = new SessionRequests();
    const loaded = vi.fn();
    const reload = vi
      .fn<() => Promise<string>>()
      .mockImplementationOnce(() => new Promise(() => undefined))
      .mockResolvedValueOnce("stored session");
    const refresh = requests.refresh(() => requests.read(reload, { loaded }));

    const end = requests.beginWrite("turn");
    const controller = new AbortController();
    const read = requests.read(() => new Promise(() => undefined), {
      loaded,
      signal: controller.signal,
    });
    controller.abort(STOPPED);
    await expect(read).resolves.toBeNull();
    end();

    await expect(refresh).resolves.toBe(true);
    expect(loaded).toHaveBeenCalledExactlyOnceWith("stored session");
  });
});
