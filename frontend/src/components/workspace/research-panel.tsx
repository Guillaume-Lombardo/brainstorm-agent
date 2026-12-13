"use client";

import { LoaderCircleIcon, SearchIcon } from "lucide-react";
import { useEffect, useState } from "react";

import { ErrorState } from "@/components/error-state";
import { useMessages } from "@/components/preferences/provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import { codeForConflict, isConflict } from "@/lib/backend/errors";
import type { Benchmark } from "@/lib/backend/types";

/**
 * What went wrong: a text of `messages.research` when the panel knows no more, or the error the
 * backend gave, which tells why (a session archived meanwhile, too many requests…).
 */
type ResearchError = "unreadable" | "unavailable" | "failed" | "saveFailed" | ApiError;

/** Whether two selections keep the same features, in any order. */
function sameSelection(left: readonly string[], right: readonly string[]): boolean {
  const kept = new Set(left);
  return kept.size === new Set(right).size && right.every((id) => kept.has(id));
}

const RECOMMENDATION_BADGE = { adopt: "good", adapt: "accent", skip: "muted" } as const;

/** Optional, explicitly triggered snippet benchmark, in its own tab beside the document. */
export function ResearchPanel({
  sessionId,
  disabled,
  onChanged,
}: {
  sessionId: string;
  disabled: boolean;
  /** Reads the session again; false when it could not be read. */
  onChanged: () => Promise<boolean>;
}) {
  const t = useMessages().research;
  const [enabled, setEnabled] = useState(false);
  const [history, setHistory] = useState<Benchmark[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  /**
   * The request running, so its own control tells it: a save is not a search. `reloading` reads
   * the session again after a refusal: nothing runs that the user should wait for, but nothing
   * may be sent before the stored state is shown.
   */
  const [pending, setPending] = useState<"searching" | "saving" | "reloading" | null>(null);
  const [error, setError] = useState<ResearchError | null>(null);
  /**
   * The session could not be read again after a refusal: what the panel shows may be stale, so
   * nothing is sent until a reload succeeds. The user's picks stay.
   */
  const [stale, setStale] = useState(false);
  /** Read the benchmarks again; `keep` leaves the user's picks while the latest one is the same. */
  async function load(keep = false) {
    const data = await api.getResearch(sessionId);
    const stored = data.benchmarks.at(-1);
    setEnabled(data.enabled);
    setHistory(data.benchmarks);
    if (!keep || stored?.id !== history.at(-1)?.id) {
      setSelected(stored?.selected_ids ?? []);
    }
  }
  useEffect(() => {
    let active = true;
    api
      .getResearch(sessionId)
      .then((data) => {
        if (active) {
          setEnabled(data.enabled);
          setHistory(data.benchmarks);
          setSelected(data.benchmarks.at(-1)?.selected_ids ?? []);
        }
      })
      .catch(() => {
        if (active) setError("unreadable");
      });
    return () => {
      active = false;
    };
  }, [sessionId]);
  if (!enabled && !error) return null;
  const latest = history.at(-1);
  /**
   * Read the benchmark and the session again. When either read fails, what the panel shows may be
   * stale: nothing is sent until a reload succeeds.
   */
  async function resync(keep: boolean) {
    // Nothing runs that the user should wait for, but nothing may be sent meanwhile.
    setPending("reloading");
    let read = true;
    try {
      await load(keep);
    } catch {
      read = false;
    }
    // The document and checks beside the benchmark must be current too before saving again.
    if (!(await onChanged()) || !read) setStale(true);
  }
  /** Show why a request failed; a session changed elsewhere is read again. */
  async function fail(caught: unknown, fallback: ResearchError) {
    setError(caught instanceof ApiError ? caught : fallback);
    // Another tab may have run a newer benchmark too: show the stored one, with the user's picks.
    if (caught instanceof ApiError && isConflict(caught.code)) await resync(true);
  }
  /** Read the benchmark and the session again after a failed reload, keeping the user's picks. */
  async function reload() {
    setPending("reloading");
    try {
      await load(true);
      if (await onChanged()) setStale(false);
    } catch {
      // Still unreadable: the notice and its action stay.
    } finally {
      setPending(null);
    }
  }
  async function run() {
    setPending("searching");
    setError(null);
    let failure: unknown = null;
    let completed = false;
    try {
      for await (const event of api.startResearch(sessionId)) {
        if (event.type === "research.completed") completed = true;
        if (event.type === "error" && event.data.reason) {
          // The session changed meanwhile (archived from another tab): the provider is not at fault.
          const code = codeForConflict(event.data.reason);
          failure = new ApiError(409, code, event.data.message);
          break;
        }
      }
    } catch (caught) {
      // Once the benchmark is stored, a stream cut before its end loses nothing: read it.
      if (!completed) failure = caught;
    }
    try {
      // The search is over: reading the session again is not part of it.
      if (failure !== null) await fail(failure, "unavailable");
      else if (completed) await resync(false);
      else setError("failed");
    } finally {
      setPending(null);
    }
  }
  async function save() {
    if (!latest) return;
    setPending("saving");
    setError(null);
    let saved = false;
    let failure: unknown = null;
    try {
      // The selection this tab shows as kept: one saved meanwhile by another tab is refused.
      await api.selectFeatures(sessionId, latest.id, {
        selected_ids: selected,
        read_ids: latest.selected_ids ?? [],
      });
      saved = true;
    } catch (caught) {
      failure = caught;
    }
    try {
      // A failed read after the save does not undo it: the panel tells it is stale instead.
      if (saved) await resync(false);
      else await fail(failure, "saveFailed");
    } finally {
      setPending(null);
    }
  }
  const locked = disabled || pending !== null;
  // Nothing is sent on a benchmark the panel could not read again.
  const blocked = locked || stale;
  // Keeping the stored selection again would change nothing.
  const unchanged = latest ? sameSelection(selected, latest.selected_ids ?? []) : true;
  return (
    <section className="flex flex-col gap-3 p-4" aria-label={t.region}>
      <div className="flex min-h-7 flex-wrap items-center gap-2">
        {latest ? (
          <p className="mr-auto text-[13px]">
            {t.summary(latest.version)} · {t.kept(latest.selected_ids?.length ?? 0)}
          </p>
        ) : null}
        <Button
          variant="outline"
          size="sm"
          disabled={blocked || !enabled}
          onClick={() => void run()}
        >
          {pending === "searching" ? <LoaderCircleIcon className="animate-spin" /> : <SearchIcon />}
          {t.run}
        </Button>
        {pending === "searching" || pending === "saving" ? (
          <p role="status" className="text-xs text-muted-foreground">
            {pending === "searching" ? t.running : t.saving}
          </p>
        ) : null}
      </div>
      {error instanceof ApiError ? (
        <ErrorState error={error} />
      ) : error ? (
        <p role="alert" className="text-[13px] text-destructive">
          {t[error]}
        </p>
      ) : null}
      {stale ? (
        <div
          role="alert"
          className="flex flex-wrap items-center gap-2 text-[13px] text-destructive"
        >
          <p>{t.reloadFailed}</p>
          <Button variant="outline" size="sm" disabled={locked} onClick={() => void reload()}>
            {pending === "reloading" ? <LoaderCircleIcon className="animate-spin" /> : null}
            {t.reload}
          </Button>
        </div>
      ) : null}
      {latest ? (
        <>
          {latest.synthesis.products.length === 0 ? (
            <p className="text-muted-foreground">{t.none}</p>
          ) : (
            <table className="data-table">
              <thead>
                <tr>
                  <th scope="col">{t.product}</th>
                  <th scope="col">{t.features}</th>
                  <th scope="col">{t.price}</th>
                </tr>
              </thead>
              <tbody>
                {latest.synthesis.products.map((product) => (
                  <tr key={product.url}>
                    <td>
                      <a
                        href={product.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="font-semibold text-primary hover:underline"
                      >
                        {product.name}
                      </a>
                      <p>{product.summary}</p>
                      {product.evidence_urls.map((url) => (
                        <a
                          key={url}
                          href={url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="mr-2 text-xs text-muted-foreground underline"
                        >
                          {t.source}
                        </a>
                      ))}
                    </td>
                    <td>{product.key_features.join(", ")}</td>
                    <td>{product.pricing ?? t.priceUnknown}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <fieldset className="flex flex-col gap-2">
            <legend className="mb-2 text-[11px] font-semibold tracking-wide text-muted-foreground uppercase">
              {t.choose}
            </legend>
            {latest.synthesis.features.map((feature) => {
              const id = feature.id;
              if (!id) return null;
              return (
                <label key={id} className="flex items-start gap-2 text-[13px]">
                  <input
                    type="checkbox"
                    className="mt-0.5 accent-primary"
                    disabled={locked}
                    checked={selected.includes(id)}
                    onChange={(event) =>
                      setSelected(
                        event.target.checked
                          ? [...selected, id]
                          : selected.filter((value) => value !== id),
                      )
                    }
                  />
                  <span>
                    <span className="font-semibold">{feature.feature}</span>{" "}
                    <Badge variant={RECOMMENDATION_BADGE[feature.recommendation]}>
                      {t.recommendation[feature.recommendation]}
                    </Badge>{" "}
                    {latest.selected_ids?.includes(id) ? (
                      <Badge variant="muted">{t.stored}</Badge>
                    ) : null}
                    <span className="block text-muted-foreground">
                      {t.seenIn(feature.products.join(", "), feature.justification)}
                    </span>
                  </span>
                </label>
              );
            })}
          </fieldset>
          <Button
            className="self-start"
            disabled={blocked || unchanged}
            onClick={() => void save()}
          >
            {pending === "saving" ? <LoaderCircleIcon className="animate-spin" /> : null}
            {t.save}
          </Button>
        </>
      ) : null}
    </section>
  );
}
