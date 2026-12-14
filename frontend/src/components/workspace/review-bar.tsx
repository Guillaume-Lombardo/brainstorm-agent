"use client";

import { FileTextIcon, RotateCcwIcon } from "lucide-react";
import { useState } from "react";

import { useMessages } from "@/components/preferences/provider";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogFooter, DialogTitle } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import type { PendingHumanReview, ReviewAction, SessionOverview, Stage } from "@/lib/backend/types";
import { cn } from "@/lib/utils";

import { canReopen } from "./view-model";

type NoteAction = Exclude<ReviewAction, "approve">;

/** Human review controls: approve, reject, request changes, reopen a stage. */
export function ReviewBar({
  session,
  selected,
  disabled,
  reviewBehind = false,
  preparing = false,
  onReview,
  onReopen,
  onRead,
}: {
  session: SessionOverview;
  selected: Stage;
  disabled: boolean;
  /** The document under review is shown, but not its latest version: decisions wait. */
  reviewBehind?: boolean;
  preparing?: boolean;
  /** Decides on the review shown, which the backend refuses once a newer one replaced it. */
  /** Resolves whether the decision was recorded. */
  onReview: (shown: PendingHumanReview, action: ReviewAction, note?: string) => Promise<boolean>;
  onReopen: (stage: Stage) => Promise<void>;
  /** Shows the document under review; side by side, it is already on screen. */
  onRead?: (stage: Stage) => void;
}) {
  const t = useMessages();
  const [noteAction, setNoteAction] = useState<NoteAction | null>(null);
  // The review the note dialog was opened on: the note answers that one, not a newer one.
  const [noteReview, setNoteReview] = useState<PendingHumanReview | null>(null);
  const [note, setNote] = useState("");
  const pendingReview = session.pending_human_review ?? null;

  function openNote(review: PendingHumanReview, action: NoteAction) {
    // A note kept after a refused decision belongs to its stage, not to the next one.
    if (noteReview?.from_stage !== review.from_stage) setNote("");
    setNoteReview(review);
    setNoteAction(action);
  }
  const reopenable = canReopen(session, selected);

  if (!pendingReview && !reopenable) {
    return null;
  }

  return (
    <div
      className={cn(
        // A band across the workspace, above its panes; a pending review tints it.
        "flex shrink-0 flex-wrap items-center gap-2 border-t px-4 py-2",
        pendingReview ? "bg-accent" : "bg-card",
      )}
      role="region"
      aria-label={t.review.region}
    >
      {pendingReview ? (
        <>
          <span className="basis-full font-semibold sm:flex-1 sm:basis-0">
            {preparing
              ? t.review.preparing(t.stages[pendingReview.from_stage])
              : reviewBehind
                ? t.review.latest(t.stages[pendingReview.from_stage])
                : t.review.ready(t.stages[pendingReview.from_stage])}
          </span>
          {onRead ? (
            <Button
              variant="outline"
              className="lg:hidden"
              onClick={() => onRead(pendingReview.from_stage)}
            >
              <FileTextIcon />
              {t.review.read}
            </Button>
          ) : null}
          <Button
            disabled={disabled || reviewBehind}
            onClick={() => void onReview(pendingReview, "approve")}
          >
            {t.review.approve}
          </Button>
          <Button
            variant="outline"
            disabled={disabled || reviewBehind}
            onClick={() => {
              openNote(pendingReview, "request_changes");
            }}
          >
            {t.review.requestChanges}
          </Button>
          <Button
            variant="destructive"
            disabled={disabled || reviewBehind}
            onClick={() => {
              openNote(pendingReview, "reject");
            }}
          >
            {t.review.reject}
          </Button>
        </>
      ) : null}
      {reopenable ? (
        <>
          {!pendingReview ? (
            <span className="basis-full text-muted-foreground sm:flex-1 sm:basis-0">
              {t.review.reopenHint}
            </span>
          ) : null}
          <Button variant="outline" disabled={disabled} onClick={() => void onReopen(selected)}>
            <RotateCcwIcon />
            {t.review.reopen(t.stages[selected])}
          </Button>
        </>
      ) : null}

      <Dialog
        open={noteAction !== null}
        onOpenChange={(open) => {
          if (!open) {
            setNoteAction(null);
          }
        }}
      >
        <DialogContent>
          <DialogTitle>
            {noteAction === "reject" ? t.review.rejectTitle : t.review.requestChanges}
          </DialogTitle>
          <form
            className="flex flex-col gap-3"
            onSubmit={(event) => {
              event.preventDefault();
              // The document on screen may fall behind while the note is open.
              if (!noteReview || !noteAction || disabled || reviewBehind) {
                return;
              }
              const action = noteAction;
              setNoteAction(null);
              // A refused decision keeps the note for the next attempt.
              void onReview(noteReview, action, note.trim() || undefined).then(
                (recorded) => recorded && setNote(""),
              );
            }}
          >
            <Label htmlFor="review-note">{t.review.note}</Label>
            <Textarea
              id="review-note"
              value={note}
              required={noteAction === "request_changes"}
              onChange={(event) => setNote(event.target.value)}
            />
            <DialogFooter>
              <Button
                type="submit"
                disabled={disabled || reviewBehind}
                variant={noteAction === "reject" ? "destructive" : "default"}
              >
                {noteAction === "reject" ? t.review.reject : t.review.send}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  );
}
