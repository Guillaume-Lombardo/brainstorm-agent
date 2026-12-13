"use client";

import { ChevronDownIcon, LoaderCircleIcon, MessageSquarePlusIcon } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { ErrorState } from "@/components/error-state";
import { Markdown } from "@/components/markdown";
import { useMessages } from "@/components/preferences/provider";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { api } from "@/lib/api/client";
import { MESSAGES, type Messages } from "@/lib/i18n";
import type { Locale } from "@/lib/i18n/locale";
import {
  type DocumentDiff,
  type SectionComment,
  type Stage,
  type StepDocument,
} from "@/lib/backend/types";

import { DiffView } from "./diff-view";
import {
  headingStage,
  readableDocument,
  splitSections,
  translateDocument,
} from "./markdown-sections";

/** Versions read for a stage; a failed read keeps those read before for it, with its error. */
type Loaded = { key: string; stage: Stage; versions: StepDocument[]; error?: unknown };

/** The versions read, with those a turn pushed since, in version order and each once. */
function withPushed(versions: StepDocument[], pushed: StepDocument[]): StepDocument[] {
  const byVersion = new Map(versions.map((version) => [version.version, version]));
  for (const version of pushed) {
    byVersion.set(version.version, version);
  }
  return [...byVersion.values()].sort((a, b) => a.version - b.version);
}

/** Versioned stage document with diff view and section comments. */
export function DocumentPanel({
  sessionId,
  stage,
  revision,
  pushed = [],
  stored,
  asked,
  comments,
  readOnly,
  onComment,
  onBehind,
  onAhead,
  aheadDropped = 0,
  language,
}: {
  sessionId: string;
  stage: Stage;
  /** Changes when the documents must be read again from the backend. */
  revision: number;
  /** Versions the turns pushed while the workspace is open, of any stage. */
  pushed?: StepDocument[];
  /**
   * Number of the stage's latest version, as the stored session holds it once no turn runs:
   * 0 when the stage has no document yet, undefined while a turn runs.
   */
  stored?: number;
  /** The conversation offers the answer options of this stage's questions. */
  /** Questions of this stage the conversation offers the answer options of. */
  asked: string[];
  comments: SectionComment[];
  /** Comments are disabled (turn or action in progress, archived session). */
  readOnly: boolean;
  onComment: (section: string, body: string) => Promise<boolean>;
  /** Whether the latest version of the stage is not on screen: still loading, or an older one read. */
  onBehind?: (behind: boolean) => void;
  /** A version newer than the stored session knows is on screen: that session must be read again. */
  onAhead?: () => void;
  /** Counts the reads asked by `onAhead` the workspace dropped: each one may be asked again. */
  aheadDropped?: number;
  /** Language of the session: the document is written in it, whatever the interface language. */
  language?: Locale;
}) {
  const messages = useMessages();
  const t = messages.document;
  const words = language ? MESSAGES[language] : messages;
  // Read again when what was read and pushed misses a version: once for each stored state.
  const [resync, setResync] = useState<{ base: string; stored?: number; count: number } | null>(
    null,
  );
  const base = `${stage}:${revision}`;
  const key = resync?.base === base ? `${base}:${resync.count}` : base;
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [selection, setSelection] = useState<{ key: string; version: number } | null>(null);
  /**
   * Stage and version whose comparison is open: another stage or a newer version shows its own
   * document, not a diff.
   */
  const [diffOf, setDiffOf] = useState<{ stage: Stage; version: number } | null>(null);

  useEffect(() => {
    let active = true;
    api
      .listDocuments(sessionId, stage)
      .then((versions) => active && setLoaded({ key, stage, versions }))
      .catch(
        (error: unknown) =>
          active &&
          setLoaded((previous) => ({
            key,
            stage,
            versions: previous?.stage === stage ? previous.versions : [],
            error,
          })),
      );
    return () => {
      active = false;
    };
  }, [sessionId, stage, key]);

  // A newer revision of the same stage keeps the shown document until it arrives.
  const shown =
    loaded && (loaded.key === key || (loaded.stage === stage && !("error" in loaded)))
      ? loaded
      : null;
  // The workspace keeps every version pushed while it is open, maybe for another session.
  const stagePushed = pushed.filter(
    (version) => version.session_id === sessionId && version.stage === stage,
  );
  // A pushed version shows at once, even before the history is read for the first time.
  const updating = shown === null ? stagePushed.length > 0 : shown.key !== key;
  const shownVersions = withPushed(shown?.versions ?? [], stagePushed);
  const shownLatest = shownVersions.at(-1)?.version ?? 0;
  // A failed read still shows the versions read before and those the turns pushed.
  const failed = shown !== null && "error" in shown;
  const unreadable = failed && shownVersions.length === 0;
  const readingOlder =
    selection !== null &&
    selection.key === shown?.key &&
    selection.version !== shownVersions.at(-1)?.version &&
    shownVersions.some((version) => version.version === selection.version);
  // The stored session names a version not on screen: a read failed or is still to come.
  const expected = stored !== undefined && shownLatest !== stored;
  const behind = shown === null || shown.key !== key || unreadable || readingOlder || expected;
  // The panel shows a version the stored session does not know yet: that session is older.
  const ahead = stored !== undefined && shownLatest > stored;
  // Once for each stage and stored version (the same number on another stage is another state),
  // and again when the workspace dropped the read asked before.
  const aheadOf = useRef<string | null>(null);
  useEffect(() => {
    const state = `${stage}:${stored}:${aheadDropped}`;
    if (ahead && aheadOf.current !== state) {
      aheadOf.current = state;
      onAhead?.();
    }
  }, [ahead, stage, stored, aheadDropped, onAhead]);
  const missing =
    shown?.key === key &&
    !(resync?.base === base && resync.stored === stored) &&
    (shownVersions.some((version, index) => version.version !== index + 1) || expected);
  // Adjusted while rendering, as React advises for state derived from props: once per revision.
  if (missing) {
    setResync({ base, stored, count: resync?.base === base ? resync.count + 1 : 1 });
  }
  useEffect(() => {
    onBehind?.(behind);
  }, [onBehind, behind]);
  useEffect(() => () => onBehind?.(false), [onBehind]);

  if (!shown && shownVersions.length === 0) {
    return (
      <div className="flex flex-col gap-2 p-4" aria-label={t.loading}>
        <Skeleton className="h-6 w-1/2" />
        <Skeleton className="h-24 w-full" />
      </div>
    );
  }
  if (unreadable) {
    return <ErrorState error={shown?.error} className="m-4" />;
  }
  const versions = shownVersions;
  // A stage with no version stays empty while it is read again, as after a turn that failed:
  // only a version on its way is an update.
  if (versions.length === 0 && (!updating || stagePushed.length === 0)) {
    return <p className="p-4 text-muted-foreground">{t.empty}</p>;
  }
  const latest = versions.at(-1);
  if (!latest) {
    return <Updating />;
  }
  // A choice holds for the versions it was made among, including while newer ones load.
  const selectedVersion =
    selection !== null && selection.key === shown?.key
      ? (versions.find((version) => version.version === selection.version) ?? latest)
      : latest;
  const previous = versions.find((version) => version.version === selectedVersion.version - 1);
  const showDiff = diffOf?.stage === stage && diffOf.version === selectedVersion.version;
  const { body, record } = readableDocument(selectedVersion.markdown);
  const sections = splitSections(body);
  const headings = new Set(sections.map((section) => section.heading));
  const otherComments = comments.filter(
    (comment) => comment.stage === stage && !headings.has(comment.section),
  );

  return (
    <div className="flex flex-col gap-3 p-4">
      <div className="flex flex-wrap items-center gap-2">
        {/* Names the stage shown, which may not be the current one; not a heading of the document. */}
        <p data-testid="document-stage" className="mr-auto text-sm font-semibold">
          {messages.stages[stage]}
        </p>
        <div className="relative">
          <select
            aria-label={t.version}
            className="h-7 cursor-pointer appearance-none rounded-md border border-input bg-card pr-7 pl-2.5 text-[13px]"
            value={selectedVersion.version}
            onChange={(event) => {
              const version = Number(event.target.value);
              // Choosing the latest version follows the latest one, also when a newer arrives.
              setSelection(version === latest.version ? null : { key: shown?.key ?? key, version });
            }}
          >
            {versions.map((version) => (
              <option key={version.version} value={version.version}>
                v{version.version}
                {version.version === latest.version ? ` (${t.latest})` : ""}
              </option>
            ))}
          </select>
          <ChevronDownIcon
            aria-hidden
            className="pointer-events-none absolute top-1.5 right-2 size-4 text-muted-foreground"
          />
        </div>
        {previous ? (
          <Button
            size="sm"
            variant="outline"
            aria-pressed={showDiff}
            onClick={() => setDiffOf(showDiff ? null : { stage, version: selectedVersion.version })}
          >
            {t.compare(previous.version)}
          </Button>
        ) : null}
        {updating ? <Updating /> : null}
      </div>
      {failed ? (
        <p role="alert" className="text-xs text-destructive">
          {t.historyFailed}
        </p>
      ) : null}
      {showDiff && previous ? (
        <BackendDiff
          sessionId={sessionId}
          stage={stage}
          from={previous.version}
          to={selectedVersion.version}
        />
      ) : (
        <article data-testid="stage-document">
          {sections.map((section, index) => (
            <DocumentSection
              key={`${section.heading ?? "preamble"}-${index}`}
              heading={section.heading}
              markdown={section.markdown}
              comments={comments.filter(
                (comment) => comment.stage === stage && comment.section === section.heading,
              )}
              hideOptionsOf={selectedVersion === latest ? asked : []}
              words={words}
              readOnly={readOnly}
              onComment={onComment}
            />
          ))}
          {record ? (
            <details className="mt-4 border-t pt-3">
              <summary className="cursor-pointer text-[13px] text-muted-foreground">
                {t.record}
              </summary>
              <Markdown>{translateDocument(record, words)}</Markdown>
            </details>
          ) : null}
          {otherComments.length > 0 ? (
            <section aria-label={t.reviewNotes} className="mt-4 flex flex-col gap-2 border-t pt-3">
              <h3 className="text-[11px] font-semibold tracking-wide text-muted-foreground uppercase">
                {t.reviewNotes}
              </h3>
              {otherComments.map((comment, index) => (
                <CommentNote key={comment.id ?? index} comment={comment} />
              ))}
            </section>
          ) : null}
        </article>
      )}
    </div>
  );
}

/** The document is being refetched after a turn or an action. */
function Updating() {
  const t = useMessages().document;
  return (
    <p className="flex items-center gap-1.5 p-1 text-xs text-muted-foreground" role="status">
      <LoaderCircleIcon aria-hidden className="size-3 animate-spin" />
      {t.updating}
    </p>
  );
}

function DocumentSection({
  heading,
  markdown,
  comments,
  hideOptionsOf,
  words,
  readOnly,
  onComment,
}: {
  heading: string | null;
  markdown: string;
  /** The conversation shows the options of these questions. */
  hideOptionsOf: string[];
  /** Words of the document's language. */
  words: Messages;
  comments: SectionComment[];
  readOnly: boolean;
  onComment: (section: string, body: string) => Promise<boolean>;
}) {
  const messages = useMessages();
  const t = messages.document;
  const [draft, setDraft] = useState<string | null>(null);
  // The panel is about one stage: its name is not repeated as a heading.
  const named = headingStage(heading);
  const text = named ? markdown.slice(markdown.indexOf("\n") + 1) : markdown;
  const title = named ? words.stages[named] : heading && (words.document.lines[heading] ?? heading);
  const label = t.commentOn(title ?? "");

  return (
    <section className="group first:[&_h1]:mt-0">
      {heading && !readOnly && draft === null ? (
        <Button
          variant="ghost"
          size="icon-xs"
          className="float-right ml-2 focus-visible:opacity-100 pointer-fine:opacity-0 pointer-fine:group-hover:opacity-100"
          aria-label={label}
          title={label}
          onClick={() => setDraft("")}
        >
          <MessageSquarePlusIcon />
        </Button>
      ) : null}
      <Markdown>{translateDocument(text, words, { hideOptionsOf })}</Markdown>
      {comments.length > 0 || draft !== null ? (
        <div className="my-2 flex flex-col gap-2">
          {comments.map((comment, index) => (
            <CommentNote key={comment.id ?? index} comment={comment} />
          ))}
          {heading === null || draft === null ? null : (
            <form
              className="flex flex-col gap-2"
              onSubmit={(event) => {
                event.preventDefault();
                void onComment(heading, draft).then((saved) => saved && setDraft(null));
              }}
            >
              <Textarea
                aria-label={label}
                value={draft}
                rows={2}
                required
                autoFocus
                onChange={(event) => setDraft(event.target.value)}
              />
              <div className="flex justify-end gap-2">
                <Button type="button" variant="ghost" size="sm" onClick={() => setDraft(null)}>
                  {messages.common.cancel}
                </Button>
                <Button type="submit" size="sm" disabled={readOnly}>
                  {t.addComment}
                </Button>
              </div>
            </form>
          )}
        </div>
      ) : null}
    </section>
  );
}

function CommentNote({ comment }: { comment: SectionComment }) {
  const t = useMessages().document;
  return (
    <p className="rounded-md bg-warn-soft px-3 py-2 text-[13px]">
      {comment.body}{" "}
      <span className="text-muted-foreground">{comment.consumed ? t.consumed : t.pending}</span>
    </p>
  );
}

type LoadedDiff = { key: string; diff: DocumentDiff } | { key: string; error: unknown };

/** Fetches the unified diff of two versions from the backend. */
function BackendDiff({
  sessionId,
  stage,
  from,
  to,
}: {
  sessionId: string;
  stage: Stage;
  from: number;
  to: number;
}) {
  const t = useMessages().document;
  const key = `${stage}:${from}:${to}`;
  const [loaded, setLoaded] = useState<LoadedDiff | null>(null);

  useEffect(() => {
    let active = true;
    api
      .documentDiff(sessionId, stage, from, to)
      .then((diff) => active && setLoaded({ key, diff }))
      .catch((error: unknown) => active && setLoaded({ key, error }));
    return () => {
      active = false;
    };
  }, [sessionId, stage, from, to, key]);

  if (!loaded || loaded.key !== key) {
    return <Skeleton className="h-24 w-full" aria-label={t.loadingDiff} />;
  }
  if ("error" in loaded) {
    return <ErrorState error={loaded.error} />;
  }
  return <DiffView diff={loaded.diff.diff} />;
}
