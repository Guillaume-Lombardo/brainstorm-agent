"use client";

import { ChevronDownIcon, LoaderCircleIcon, MessageSquarePlusIcon } from "lucide-react";
import { useEffect, useEffectEvent, useRef, useState, type ReactNode } from "react";

import { ErrorState } from "@/components/error-state";
import { Markdown } from "@/components/markdown";
import { useMessages } from "@/components/preferences/provider";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { api } from "@/lib/api/client";
import { MESSAGES } from "@/lib/i18n";
import type { Locale } from "@/lib/i18n/locale";
import {
  type DocumentDiff,
  type DocumentSection,
  type SectionComment,
  type Stage,
  type StepDocument,
} from "@/lib/backend/types";

import { DiffView } from "./diff-view";
/** Versions read for a stage; a failed read keeps those read before for it, with its error. */
type Loaded = {
  key: string;
  stage: Stage;
  versions: StepDocument[];
  pushedCount: number;
  error?: unknown;
};

/** Versioned stage document with diff view and section comments. */
export function DocumentPanel({
  sessionId,
  stage,
  revision,
  pushed = [],
  pushedBeforeFetch = 0,
  stored,
  review,
  comments,
  readOnly,
  onComment,
  onBehind,
  onAhead,
  aheadDropped = 0,
  language,
  chatQuestions = [],
}: {
  sessionId: string;
  stage: Stage;
  /** Changes when the documents must be read again from the backend. */
  revision: number;
  /** Versions the turns pushed while the workspace is open, of any stage. */
  pushed?: StepDocument[];
  /** Number of pushes preceding this revision, which may have an older rendering. */
  pushedBeforeFetch?: number;
  /**
   * Number of the stage's latest version, as the stored session holds it once no turn runs:
   * 0 when the stage has no document yet, undefined while a turn runs.
   */
  stored?: number;
  /** Review state of the displayed stage, including while its version is still streaming. */
  review?: "waiting-for-document" | "ready";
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
  /** Questions already asked in chat. Older versions keep their historical wording. */
  chatQuestions?: string[];
  language?: Locale;
}) {
  const messages = useMessages();
  const t = messages.document;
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

  const pushedCountAtRead = useEffectEvent(() => pushed.length);
  useEffect(() => {
    let active = true;
    const pushedCount = pushedCountAtRead();
    api
      .listDocuments(sessionId, stage)
      .then((versions) => active && setLoaded({ key, stage, versions, pushedCount }))
      .catch(
        (error: unknown) =>
          active &&
          setLoaded((previous) => ({
            key,
            stage,
            versions: previous?.stage === stage ? previous.versions : [],
            pushedCount: previous?.stage === stage ? previous.pushedCount : 0,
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
  const byVersion = new Map(shown?.versions.map((version) => [version.version, version]));
  let hasStagePush = false;
  for (const [index, version] of pushed.entries()) {
    if (version.session_id !== sessionId || version.stage !== stage) continue;
    hasStagePush = true;
    // A read started before this push may see its version in the previous session language.
    if (index >= (shown?.pushedCount ?? 0) || !byVersion.has(version.version)) {
      byVersion.set(version.version, version);
    }
  }
  // A pushed version shows at once, even before the history is read for the first time.
  const updating = shown === null ? hasStagePush : shown.key !== key;
  const shownVersions = [...byVersion.values()].sort((a, b) => a.version - b.version);
  const latest = shownVersions.at(-1);
  const shownLatest = latest?.version ?? 0;
  // A failed read still shows the versions read before and those the turns pushed.
  const failed = shown !== null && "error" in shown;
  const unreadable = failed && shownVersions.length === 0;
  const readingOlder =
    selection !== null &&
    selection.key === shown?.key &&
    selection.version !== shownLatest &&
    shownVersions.some((version) => version.version === selection.version);
  // The stored session names a version not on screen: a read failed or is still to come.
  const expected = stored !== undefined && shownLatest !== stored;
  // The expected pushed document can be reviewed while older versions reload.
  const showingExpectedPush =
    latest !== undefined &&
    latest.version === stored &&
    pushed.indexOf(latest) >= pushedBeforeFetch;
  const behind =
    ((shown === null || shown.key !== key) && !showingExpectedPush) ||
    unreadable ||
    readingOlder ||
    expected;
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
  if (!latest) {
    if (review === "waiting-for-document") return <Updating />;
    return (
      <p className="p-4 text-muted-foreground">{expected || review ? t.unavailable : t.empty}</p>
    );
  }
  // A choice holds for the versions it was made among, including while newer ones load.
  const selectedVersion =
    selection !== null && selection.key === shown?.key
      ? (versions.find((version) => version.version === selection.version) ?? latest)
      : latest;
  const previous = versions.find((version) => version.version === selectedVersion.version - 1);
  const showDiff = diffOf?.stage === stage && diffOf.version === selectedVersion.version;
  const record: DocumentSection[] = [];
  const anchors = new Set<string>();
  const sections = selectedVersion.sections?.flatMap(
    function documentBody(section): DocumentSection[] {
      const items = section.items?.filter(
        (item) =>
          readingOlder ||
          item.kind !== "question" ||
          !item.question ||
          !chatQuestions.includes(item.question),
      );
      const hasText = items?.some(
        (item) => item.kind !== "transition_reason" && item.markdown.trim(),
      );
      if (section.kind === "fields" || section.kind === "checks" || section.kind === "transition") {
        if (hasText) record.push(section);
        return [];
      }
      const children = section.children?.flatMap(documentBody);
      if (!children?.length && !hasText) return [];
      if (section.anchor) anchors.add(section.anchor);
      return [{ ...section, items, children }];
    },
  );
  const reviewFields =
    review === "ready" ? record.find((section) => section.kind === "fields") : undefined;
  const foldedRecord = record.filter((section) => section !== reviewFields);
  // A stage whose content moved into Fields and checks still accepts comments in Review notes.
  const stageSection = selectedVersion.sections
    ?.find((section) => section.kind === "deliverable")
    ?.children?.find((section) => section.kind === "stage");
  const stageNote =
    stageSection?.anchor && !anchors.has(stageSection.anchor) ? stageSection : undefined;
  const stageComments = comments.filter((comment) => comment.stage === stage);
  const otherComments = stageComments.filter((comment) => !anchors.has(comment.section));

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
          key={language}
          sessionId={sessionId}
          stage={stage}
          from={previous.version}
          to={selectedVersion.version}
        />
      ) : (
        <article data-testid="stage-document">
          {reviewFields ? <SectionContent section={{ ...reviewFields, level: 2 }} /> : null}
          {sections ? (
            sections.map((section) => (
              <Section
                key={section.kind}
                section={section}
                comments={stageComments}
                language={language}
                readOnly={readOnly}
                onComment={onComment}
              />
            ))
          ) : (
            <Markdown>{selectedVersion.markdown}</Markdown>
          )}
          {foldedRecord.length ? (
            <details key={review ?? "record"} className="mt-4 border-t pt-3">
              <summary className="cursor-pointer text-[13px] text-muted-foreground">
                {reviewFields ? t.checks : t.record}
              </summary>
              {foldedRecord.map((section) => (
                <SectionContent key={section.kind} section={section} />
              ))}
            </details>
          ) : null}
          <CommentableSection
            key={stage}
            anchor={
              stageNote?.anchor ??
              (!sections && selectedVersion === latest ? "Review notes" : undefined)
            }
            label={stageNote ? t.commentStage : t.addReviewNote}
            region={t.reviewNotes}
            notes={otherComments}
            showAnchor={!sections}
            readOnly={readOnly}
            onComment={onComment}
          />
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

function SectionContent({ section }: { section: DocumentSection }) {
  const Heading = section.level === 1 ? "h1" : section.level === 2 ? "h2" : "h3";
  const text = section.items
    ?.filter((item) => item.kind !== "transition_reason")
    .map((item) =>
      item.kind === "question" && item.question
        ? `* ${item.question.replaceAll("\n", "\n  ")}`
        : item.markdown,
    )
    .join("\n");
  return (
    <>
      {section.kind !== "stage" ? (
        <div className="prose-document">
          <Heading>{section.heading}</Heading>
        </div>
      ) : null}
      {text ? <Markdown>{text}</Markdown> : null}
    </>
  );
}

function Section({
  section,
  comments,
  language,
  readOnly,
  onComment,
}: {
  section: DocumentSection;
  language?: Locale;
  comments: SectionComment[];
  readOnly: boolean;
  onComment: (section: string, body: string) => Promise<boolean>;
}) {
  const t = useMessages().document;
  const contentCopy = language ? MESSAGES[language].document : t;
  const { anchor } = section;
  return (
    <CommentableSection
      anchor={anchor}
      label={section.kind === "stage" ? t.commentStage : contentCopy.commentOn(section.heading)}
      notes={anchor ? comments.filter((comment) => comment.section === anchor) : []}
      readOnly={readOnly || section.kind === "open_questions"}
      onComment={onComment}
    >
      <SectionContent section={section} />
      {section.children?.map((child, index) => (
        <Section
          key={child.anchor ?? `${child.kind}-${index}`}
          section={child}
          comments={comments}
          language={language}
          readOnly={readOnly}
          onComment={onComment}
        />
      ))}
    </CommentableSection>
  );
}

function CommentableSection({
  anchor,
  label,
  children,
  region,
  notes,
  showAnchor,
  readOnly,
  onComment,
}: {
  anchor?: string | null;
  label: string;
  children?: ReactNode;
  region?: string;
  notes: SectionComment[];
  showAnchor?: boolean;
  readOnly: boolean;
  onComment: (section: string, body: string) => Promise<boolean>;
}) {
  const messages = useMessages();
  const t = messages.document;
  const [draft, setDraft] = useState<string | null>(null);
  const canAdd = Boolean(anchor) && !readOnly;
  const editing = Boolean(anchor && draft !== null);
  if (!children && notes.length === 0 && !canAdd && !editing) return null;

  return (
    <section
      aria-label={region}
      className={region ? "mt-4 border-t pt-3" : "group/section first:[&_h1]:mt-0"}
    >
      {canAdd && draft === null ? (
        <Button
          variant="ghost"
          size={region ? "sm" : "icon-xs"}
          className={
            region
              ? "float-right ml-2"
              : "float-right ml-2 focus-visible:opacity-100 pointer-fine:opacity-0 pointer-fine:group-hover/section:opacity-100"
          }
          aria-label={label}
          title={label}
          onClick={() => setDraft("")}
        >
          <MessageSquarePlusIcon />
          {region ? label : null}
        </Button>
      ) : null}
      {region ? (
        <h3 className="text-[11px] font-semibold tracking-wide text-muted-foreground uppercase">
          {region}
        </h3>
      ) : null}
      {children}
      {notes.length > 0 || editing ? (
        <div className="clear-both my-2 flex flex-col gap-2">
          {notes.map((comment, index) => (
            <CommentNote key={comment.id ?? index} comment={comment} showAnchor={showAnchor} />
          ))}
          {!anchor || draft === null ? null : (
            <form
              className="flex flex-col gap-2"
              onSubmit={(event) => {
                event.preventDefault();
                void onComment(anchor, draft).then((saved) => saved && setDraft(null));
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

function CommentNote({
  comment,
  showAnchor = false,
}: {
  comment: SectionComment;
  showAnchor?: boolean;
}) {
  const t = useMessages().document;
  return (
    <p className="rounded-md bg-warn-soft px-3 py-2 text-[13px]">
      {showAnchor ? <span className="font-medium">{comment.section} · </span> : null}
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
