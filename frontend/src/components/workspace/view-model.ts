import { VOCABULARY } from "@/lib/backend/generated/vocabulary";
import {
  STAGE_FIELDS,
  type StageFieldKind,
  type StageFieldSpec,
} from "@/lib/backend/generated/stage-fields";
import {
  STAGES,
  type ConversationTurn,
  type CoverageStatus,
  type DeliverySlice,
  type OpenQuestionItem,
  type QuestionAnswer,
  type SessionOverview,
  type Stage,
  type StageState,
} from "@/lib/backend/types";
import type { Messages } from "@/lib/i18n";

/**
 * Presentation derived from the backend session state. Nothing here is a contract:
 * every input is a generated type and every rule mirrors what the backend decided
 * (completion, review, staleness); the UI never re-validates a stage.
 */

export type StageStatus =
  "locked" | "active" | "awaiting_review" | "validated" | "complete" | "stale";

export function stageState(session: SessionOverview, stage: Stage): StageState | undefined {
  return session.stage_states?.[stage];
}

/** Status shown in the stepper, from the backend's current stage, review and stale markers. */
export function stageStatus(session: SessionOverview, stage: Stage): StageStatus {
  const state = stageState(session, stage);
  if (state?.stale) {
    return "stale";
  }
  if (session.pending_human_review?.from_stage === stage) {
    return "awaiting_review";
  }
  if (stage === session.current_stage) {
    return stage === STAGES.at(-1) && state?.stage_is_clear_enough ? "complete" : "active";
  }
  if (state && STAGES.indexOf(stage) < STAGES.indexOf(session.current_stage)) {
    return "validated";
  }
  return "locked";
}

/** The backend reopens only earlier stages it has visited. */
export function canReopen(session: SessionOverview, stage: Stage): boolean {
  return (
    stageState(session, stage) !== undefined &&
    STAGES.indexOf(stage) < STAGES.indexOf(session.current_stage)
  );
}

/** Whether the assistant can start the current stage: a new stage nobody worked on yet. */
export function canOpen(session: SessionOverview): boolean {
  return (
    !session.archived &&
    !session.pending_human_review &&
    session.current_stage !== STAGES[0] &&
    stageState(session, session.current_stage) === undefined
  );
}

export interface FieldView extends StageFieldSpec {
  /** `null` for optional fields the gate does not score. */
  coverage: CoverageStatus | null;
  /** Raw typed value of the stage contract. */
  value: unknown;
  /** Display lines; empty when the field is not provided yet. */
  lines: string[];
  /** Why the analysis considers the field only partially covered. */
  reason?: string;
}

function itemLabel(item: unknown): string {
  if (typeof item !== "object" || item === null) {
    return String(item);
  }
  const record = item as Record<string, unknown>;
  const text = [record.statement, record.goal, record.description].find(
    (candidate): candidate is string => typeof candidate === "string" && candidate.length > 0,
  );
  const prefix = [record.category, record.id].find(
    (candidate): candidate is string => typeof candidate === "string" && candidate.length > 0,
  );
  return [prefix, text].filter(Boolean).join(": ") || JSON.stringify(item);
}

/** Display lines of a field value, whatever its contract kind. */
export function fieldLines(value: unknown, words: { yes: string; no: string }): string[] {
  if (value === null || value === undefined || value === "") {
    return [];
  }
  if (typeof value === "boolean") {
    return [value ? words.yes : words.no];
  }
  if (Array.isArray(value)) {
    return value.map(itemLabel);
  }
  return [itemLabel(value)];
}

/** Fields of a stage in contract order, with coverage and partial-coverage reasons. */
export function stageFields(
  session: SessionOverview,
  stage: Stage,
  messages: Messages,
): FieldView[] {
  const state = stageState(session, stage);
  const values = (state?.extracted_fields ?? {}) as Record<string, unknown>;
  return STAGE_FIELDS[stage].map((spec) => {
    const value = values[spec.name] ?? null;
    const partial = state?.partial_fields?.[spec.name];
    const proposal = VOCABULARY.proposal_reason[partial?.language ?? "en"];
    const detail = [
      partial?.detail,
      ...(partial?.risk_gaps ?? []).map(
        (gap) => `${gap.risk_id} · ${gap.attribute} · ${gap.reason}`,
      ),
    ]
      .filter(Boolean)
      .join(" ");
    const reason =
      partial?.status === "proposed"
        ? detail
          ? `${proposal}: ${detail}`
          : proposal
        : detail || undefined;
    return {
      ...spec,
      label: messages.fields[spec.name] ?? spec.label,
      coverage: state?.coverage?.[spec.name] ?? (spec.required ? "missing" : null),
      value,
      lines: fieldLines(value, messages.common),
      reason,
    };
  });
}

/** Inline-editable kinds; structured items (risks, stories, slices) change through the conversation. */
export function isEditable(kind: StageFieldKind): boolean {
  return kind !== "structured";
}

/** Text shown in the inline editor (one list item per line). */
export function draftFromValue(kind: StageFieldKind, value: unknown): string {
  if (kind === "list" && Array.isArray(value)) {
    return value.map(String).join("\n");
  }
  if (kind === "boolean") {
    return value === true ? "true" : value === false ? "false" : "";
  }
  return typeof value === "string" ? value : "";
}

/** Typed JSON value sent to `PATCH .../fields/{field}`; empty clears the field. */
export function valueFromDraft(kind: StageFieldKind, draft: string): unknown {
  const text = draft.trim();
  switch (kind) {
    case "list": {
      const items = draft
        .split("\n")
        .map((line) => line.replace(/^\s*[-*]\s+/, "").trim())
        .filter(Boolean);
      return items.length > 0 ? items : null;
    }
    case "boolean":
      return text === "true" ? true : text === "false" ? false : null;
    default:
      return text.length > 0 ? text : null;
  }
}

/** Question budget and topic order of the backend (`core/elicitation.py`, ADR 0007). */
const QUESTION_BUDGET = 3;
const QUESTION_PRIORITIES: OpenQuestionItem["priority"][] = [
  "scope",
  "security/compliance",
  "ux",
  "technical",
];

/**
 * Open questions of the current stage as the backend presents them: every question persists,
 * but only three are asked. Explicit help comes first, then fresh questions, then unknowns.
 * Questions already answered but not yet processed leave their place to the next ones.
 */
export function currentQuestions(
  session: SessionOverview,
  answeredIds: readonly string[] = [],
): OpenQuestionItem[] {
  const state = stageState(session, session.current_stage);
  // Questions the user asked help for come first, the help given last first, as in the reply,
  // so the help just given stays in sight.
  const help = state?.question_help ?? [];
  const helpRank = (question: OpenQuestionItem) => {
    const index = help.findIndex((item) =>
      item.question_id
        ? item.question_id === question.id
        : item.question === question.question && sameField(item.field, question.field),
    );
    return index < 0 ? help.length : index;
  };
  return (state?.open_questions ?? [])
    .filter((question) => question.status !== "resolved")
    .filter((question) => !question.id || !answeredIds.includes(question.id))
    .sort(
      (left, right) =>
        helpRank(left) - helpRank(right) ||
        Number(left.unknown) - Number(right.unknown) ||
        QUESTION_PRIORITIES.indexOf(left.priority) - QUESTION_PRIORITIES.indexOf(right.priority),
    )
    .slice(0, QUESTION_BUDGET);
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  /** Stage the message belongs to. */
  stage: Stage;
  /** Sent by this browser and not yet confirmed by `turn.completed`. */
  local?: boolean;
  /** What the user typed, given back to the composer if the turn fails; clicks go back to the queue. */
  draft?: string;
}

export function chatMessages(turns: ConversationTurn[]): ChatMessage[] {
  return turns.map((turn, index) => ({
    id: turn.id ?? `turn-${index}`,
    role: turn.role,
    content: turn.content,
    stage: turn.stage,
  }));
}

/** Whether the stored conversation has the user message of the turn the backend announced. */
export function keptTurn(turns: ConversationTurn[], turnId: string | null): boolean {
  return turnId !== null && turns.some((turn) => turn.role === "user" && turn.id === turnId);
}

/** Longest question wording shown whole (`QUESTION_TEXT_LIMIT` of the backend). */
const QUESTION_TEXT_LIMIT = 2000;

/** Two questions may target the same stage field: an unknown field never differs. */
function sameField(first?: string | null, second?: string | null): boolean {
  return !first || !second || first === second;
}

/** Stable check key before the random suffix, as in core/gate_questions.py. */
function gateCheck(id?: string): string | undefined {
  return id?.match(/^gate:([^-]{16})-.{14}$/u)?.[1];
}

/** Match by ID, then by a unique renewed question on the stage the answer names. */
function answeredQuestion(
  open: OpenQuestionItem[],
  answer: QuestionAnswer,
): OpenQuestionItem | undefined {
  const byId = open.find((question) => question.id === answer.question_id);
  if (byId || !answer.stage || /^(Resolved|Résolu) · /u.test(answer.option ?? "")) {
    return byId;
  }
  const check = gateCheck(answer.question_id);
  const wording = answer.question?.trim();
  const same = open.filter((question) => {
    if (
      question.risk_choice ||
      question.risk_ref ||
      (!answer.unknown && question.field === "risks_by_category" && (question.unknown || !check))
    )
      return false;
    if (check && gateCheck(question.id) !== check) return false;
    if (answer.unknown) {
      // Wording alone cannot identify an unknown after its ID changes.
      return (
        check !== undefined &&
        (wording === undefined || question.question.trim() === wording) &&
        (answer.field == null || question.field === answer.field)
      );
    }
    return (
      question.question.trim() === wording &&
      (question.field ?? null) === (answer.field ?? null) &&
      // Counted in characters, as the backend does, not in UTF-16 units.
      [...question.question].length < QUESTION_TEXT_LIMIT
    );
  });
  return same.length === 1 ? same[0] : undefined;
}

/** Match queued or in-flight answers to current questions, including after a session reload. */
export function pendingQuestions(session: SessionOverview, answers: QuestionAnswer[]) {
  const open = (stageState(session, session.current_stage)?.open_questions ?? []).filter(
    (question) => question.status !== "resolved",
  );
  return answers.flatMap((answer) => {
    if (answer.stage && answer.stage !== session.current_stage) return [];
    const question = answeredQuestion(open, answer);
    if (!question) return [];
    if (
      !answer.unknown &&
      !question.options?.some((option) => option.trim() === answer.option?.trim())
    )
      return [];
    return [{ answer, question }];
  });
}

/** Recover only unstored unknowns and options still offered on the same stage. */
export function stillOpen(session: SessionOverview, answers: QuestionAnswer[]): QuestionAnswer[] {
  return pendingQuestions(session, answers)
    .filter(({ answer, question }) => !answer.unknown || !question.unknown)
    .map(({ answer }) => answer);
}

/** Slices of stage 7 as last analysed (draft until the plan passes its checks). */
export function deliverySlices(session: SessionOverview): DeliverySlice[] {
  const fields = stageState(session, "stage_7_delivery_slicing")?.extracted_fields as
    { slices?: DeliverySlice[] | null } | undefined;
  return fields?.slices ?? [];
}

export interface ContractRow {
  id: string;
  specification: string;
  owner: string;
  consumers: string[];
}

/** Contracts × slices: provider (owner) and consumers of every contract. */
export function contractMatrix(slices: DeliverySlice[]): ContractRow[] {
  return slices.flatMap((slice) =>
    (slice.provided_contracts ?? []).map((contract) => ({
      id: contract.id,
      specification: contract.specification,
      owner: slice.id,
      consumers: slices
        .filter((other) => (other.consumed_contracts ?? []).includes(contract.id))
        .map((other) => other.id),
    })),
  );
}
