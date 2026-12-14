import { useState } from "react";

/** How long the benchmark waits before offering another read. */
export const REFRESH_LIMIT_MS = 180_000;

/** The user stopped waiting for a turn or its final read. */
export const STOPPED = "stopped";

type ReadOptions<T> = {
  loaded?: (snapshot: T) => void;
  failed?: (error: unknown) => void;
  dropped?: () => void;
  signal?: AbortSignal;
};

type Refresh = {
  read: () => void;
  workAtRead: number | null;
  finish: (shown: boolean) => void;
};

/** Keep workspace snapshots ordered while turns, edits and reads overlap. */
export class SessionRequests {
  #revision = 0;
  #shown = 0;
  #reading: number | null = null;
  #work = 0;
  #writing = 0;
  #turns = 0;
  #refreshes = new Set<Refresh>();

  get turnRunning(): boolean {
    return this.#turns > 0;
  }

  /** Invalidate reads made before a turn or a write. */
  invalidate(): void {
    this.#revision += 1;
    this.#reading = null;
  }

  /** Track a write through its final read and any turns chained after it. */
  beginWrite(kind: "turn" | "change"): () => void {
    this.invalidate();
    this.#work += 1;
    this.#writing += 1;
    if (kind === "turn") this.#turns += 1;
    return () => {
      if (kind === "turn") this.#turns -= 1;
      this.#writing -= 1;
      this.#advance();
    };
  }

  /** A change provided the snapshot now shown, superseding any read made during it. */
  showChange(): void {
    this.invalidate();
    this.#shown = this.#revision;
  }

  /** A superseded read can still return to its caller, but cannot update the workspace. */
  read<T>(load: () => Promise<T>, options: ReadOptions<T>): Promise<T | null> {
    const revision = ++this.#revision;
    this.#reading = revision;
    const result = load().then(
      (snapshot) => {
        if (revision !== this.#revision) {
          options.dropped?.();
          return snapshot;
        }
        this.#reading = null;
        this.#shown = revision;
        options.loaded?.(snapshot);
        this.#advance();
        return snapshot;
      },
      (error: unknown) => {
        if (revision === this.#revision) {
          this.#reading = null;
          options.failed?.(error);
          this.#advance();
        }
        return null;
      },
    );
    const signal = options.signal;
    if (!signal) return result;
    return new Promise((resolve, reject) => {
      const stop = () => {
        if (signal.reason !== STOPPED) return;
        if (revision === this.#revision) {
          this.invalidate();
          this.#advance();
        }
        resolve(null);
      };
      signal.addEventListener("abort", stop, { once: true });
      if (signal.aborted) stop();
      void result.then(resolve, reject).finally(() => signal.removeEventListener("abort", stop));
    });
  }

  /** Wait until the benchmark can see an up-to-date snapshot or its read fails. */
  refresh(read: () => void): Promise<boolean> {
    return new Promise((resolve) => {
      const refresh: Refresh = {
        read,
        workAtRead: null,
        finish: (shown) => {
          clearTimeout(timer);
          this.#refreshes.delete(refresh);
          resolve(shown);
        },
      };
      const timer = setTimeout(() => refresh.finish(false), REFRESH_LIMIT_MS);
      this.#refreshes.add(refresh);
      this.#advance();
    });
  }

  #advance(): void {
    if (this.#writing > 0) return;
    for (const refresh of this.#refreshes) {
      // The first read follows earlier writes. A later write can supply a snapshot itself.
      // If it ends without one and no newer read is pending, try again.
      const current = this.#shown === this.#revision;
      if (
        refresh.workAtRead === null ||
        (!current && this.#reading === null && refresh.workAtRead !== this.#work)
      ) {
        refresh.workAtRead = this.#work;
        refresh.read();
      } else if (current || this.#reading === null) {
        refresh.finish(current);
      }
    }
  }
}

/** Scope sequencing to the mounted workspace. */
export function useSessionRequests(): SessionRequests {
  const [requests] = useState(() => new SessionRequests());
  return requests;
}
