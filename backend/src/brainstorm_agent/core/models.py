"""Domain models for the brainstorming backend."""

from __future__ import annotations

from collections.abc import Collection  # ruff: ignore[typing-only-standard-library-import] - Annotation evaluated by Pydantic
from datetime import UTC, datetime
from enum import StrEnum
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, SerializeAsAny, model_validator

from brainstorm_agent.core.check_messages import legacy_check
from brainstorm_agent.core.document_sections import DocumentSection  # ruff: ignore[typing-only-first-party-import]
from brainstorm_agent.core.enums import (
    AuthMode,
    HumanReviewDecision,
    Language,
    MessageRole,
    Modality,
    Stage,
)
from brainstorm_agent.core.partial_coverage import (  # ruff: ignore[typing-only-first-party-import] - Evaluated by Pydantic
    PartialCoverage,
    PartialField,
)
from brainstorm_agent.core.questions import (  # ruff: ignore[typing-only-first-party-import] - Evaluated by Pydantic
    OpenQuestionItem,
    QuestionHelp,
    RiskEdit,
    RiskEvidence,
)
from brainstorm_agent.core.research import BenchmarkSnapshot  # ruff: ignore[typing-only-first-party-import]
from brainstorm_agent.core.stage_contracts import STAGE_MODELS, StageFields


def utc_now() -> datetime:
    """Return the current UTC timestamp.

    Returns:
        datetime: Current aware UTC datetime.
    """
    return datetime.now(tz=UTC)


class CoverageStatus(StrEnum):
    """Field coverage owned by the deterministic validator."""

    CLEAR = "clear"
    PARTIAL = "partial"
    MISSING = "missing"


class Clarification(BaseModel):
    """Explicit answer to an identified question."""

    question_id: str
    question: str
    answer: str
    # Field of the question answered; None for a question on no field or a clarification saved
    # before clarifications named it.
    field: str | None = None
    created_at: datetime = Field(default_factory=utc_now)


class ReadinessItem(BaseModel):
    """One deterministic checklist outcome."""

    id: str
    passed: bool
    message: str
    code: str | None = Field(
        default_factory=lambda: None,
        description="Stable message code for this rule outcome.",
    )
    detail: str | None = Field(
        default_factory=lambda: None,
        description="Additional text to preserve verbatim.",
    )

    @model_validator(mode="after")
    def upgrade_check(self) -> ReadinessItem:
        """Read a check stored before outcomes carried translation codes.

        Returns:
            ReadinessItem: The check with any recoverable outcome and detail.
        """
        if self.code is None:
            self.code, self.detail = legacy_check(self.id, self.message, passed=self.passed)
        return self


class FactItem(BaseModel):
    """Structured fact captured during a turn."""

    risk_ref: RiskEvidence | None = Field(default_factory=lambda: None, exclude_if=lambda ref: ref is None)

    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: str(uuid4()))
    statement: str
    source: str = "user"
    field: str | None = Field(
        default=None,
        description=(
            "Name of the stage field whose value this fact states, or null for a fact that is not a "
            "field value. A later value of that field replaces the fact."
        ),
    )

    def bound_to(self, fields: Collection[str]) -> FactItem:
        """Bind the fact to its field among those of its stage.

        A fact that names its field keeps it when the stage has it, else names none. A fact saved
        before facts named their field is bound by its generated form `<field>: <value>`. The
        result always names its field, null included, so it is bound once and for all.

        Args:
            fields (Collection[str]): Field names of the stage contract.

        Returns:
            FactItem: The fact, its field explicit.
        """
        if "field" in self.model_fields_set:
            field = self.field if self.field in fields else None
        else:
            named, colon, _ = self.statement.partition(": ")
            field = named if colon and named in fields else None
        if "field" in self.model_fields_set and field == self.field:
            return self
        return self.model_copy(update={"field": field})


class AssumptionItem(BaseModel):
    """Structured assumption captured during a turn."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: str(uuid4()))
    statement: str
    confidence: str = "medium"
    to_confirm: bool = True
    default_field: str | None = None


class DecisionItem(BaseModel):
    """Structured decision captured during a turn."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: str(uuid4()))
    statement: str
    rationale: str | None = None


class RiskItem(BaseModel):
    """Structured risk captured during a turn."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: str(uuid4()))
    category: str
    description: str
    impact: str
    probability: str
    mitigation: str
    action: str


class ConversationTurn(BaseModel):
    """Conversation message persisted in history."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    session_id: str
    role: MessageRole
    content: str
    modality: Modality = Modality.TEXT
    stage: Stage
    prompt_tokens: int = 0
    completion_tokens: int = 0
    created_at: datetime = Field(default_factory=utc_now)


class StageValidationResult(BaseModel):
    """Rule-based assessment for stage completeness."""

    stage: Stage
    coverage: dict[str, CoverageStatus] = Field(default_factory=dict)
    readiness: list[ReadinessItem] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    blocking_reasons: list[str] = Field(default_factory=list)
    stage_is_clear_enough: bool = False
    transition_decision_reason: str


class DocumentSnapshot(BaseModel):
    """Versioned rendering inputs alongside the document's existing structured fields."""

    validation: StageValidationResult
    extracted_fields: SerializeAsAny[StageFields]
    clarifications: list[Clarification]
    benchmark: BenchmarkSnapshot | None = None

    @model_validator(mode="before")
    @classmethod
    def parse_fields(cls, value: object) -> object:
        """Restore the extracted fields according to the stored stage.

        Args:
            value (object): Serialized snapshot or typed rendering inputs.

        Returns:
            object: Snapshot inputs with typed fields.
        """
        if not isinstance(value, dict):
            return value
        payload = dict(value)
        if isinstance(payload.get("extracted_fields"), StageFields):
            return payload
        if "validation" in payload and "extracted_fields" in payload:
            validation = StageValidationResult.model_validate(payload["validation"])
            payload["extracted_fields"] = STAGE_MODELS[validation.stage].model_validate(
                payload["extracted_fields"],
            )
        return payload


class StepDocument(BaseModel):
    """Versioned stage document, with a localized presentation when served."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    session_id: str
    stage: Stage
    version: int
    markdown: str
    summary: str
    facts: list[FactItem] = Field(default_factory=list)
    assumptions: list[AssumptionItem] = Field(default_factory=list)
    decisions: list[DecisionItem] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)
    open_questions: list[OpenQuestionItem] = Field(default_factory=list)
    risks: list[RiskItem] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utc_now)

    sections: list[DocumentSection] | None = Field(default_factory=lambda: None)

    @model_validator(mode="after")
    def bind_facts(self) -> StepDocument:
        """Bind facts saved before facts named their field, as the stage state does.

        Returns:
            StepDocument: Document whose facts name their field, null included.
        """
        fields = STAGE_MODELS[self.stage].model_fields
        self.facts = [item.bound_to(fields) for item in self.facts]
        return self


class StoredDocument(StepDocument):
    """Document version and its internal rendering inputs."""

    snapshot: DocumentSnapshot | None = Field(default=None, exclude=True)


class PendingHumanReview(BaseModel):
    """Pending transition awaiting explicit human review."""

    # Always sent: a decision names the review it read by this time.
    model_config = ConfigDict(json_schema_extra=lambda schema: schema["required"].append("requested_at"))

    from_stage: Stage
    to_stage: Stage | None
    summary: str
    transition_decision_reason: str
    requested_at: datetime = Field(default_factory=utc_now)


class HumanReviewRecord(BaseModel):
    """Persisted human review decision."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    session_id: str
    from_stage: Stage
    proposed_next_stage: Stage | None
    decision: HumanReviewDecision
    note: str | None = None
    created_at: datetime = Field(default_factory=utc_now)


class StageState(BaseModel):
    """Current structured state for one stage."""

    @model_validator(mode="before")
    @classmethod
    def parse_fields(cls, value: object) -> object:
        """Select the field contract from the stage.

        Args:
            value (object): Serialized state or analysis.

        Returns:
            object: State with typed fields.
        """
        if isinstance(value, dict):
            value = dict(value)
            stage = Stage(value.get("stage", cls.model_fields["stage"].default))
            fields = value.get("extracted_fields", {})
            if isinstance(fields, StageFields):
                fields = fields.model_dump(exclude_none=True)
            value["extracted_fields"] = STAGE_MODELS[stage].model_validate(fields)
        return value

    @model_validator(mode="after")
    def upgrade_state(self) -> StageState:
        """Bind old facts to fields and restore conflict data missing from stored stages.

        Returns:
            StageState: State with explicit fact bindings and conflict data.
        """
        from brainstorm_agent.core.gate_questions import upgrade_conflicts  # ruff: ignore[import-outside-top-level] - circular import

        upgrade_conflicts(self)
        fields = STAGE_MODELS[self.stage].model_fields
        self.facts = [item.bound_to(fields) for item in self.facts]
        return self

    coverage: dict[str, CoverageStatus] = Field(default_factory=dict)
    readiness: list[ReadinessItem] = Field(default_factory=list)
    stale: bool = False
    # None on legacy stages. An explicitly empty pitch must never inherit generated wording.
    user_pitch: str | None = None
    stage: Stage
    contradictions: list[str] = Field(default_factory=list)
    # Statements put off with "I will explain" stay until explained. Only older stored payloads
    # can lack this list. The stage validator replaces None on read using the clarifications.
    deferred_contradictions: list[str] | None = None
    partial_fields: dict[str, PartialCoverage] = Field(default_factory=dict)
    clarifications: list[Clarification] = Field(default_factory=list)
    summary: str = ""
    assistant_message: str = ""
    extracted_fields: SerializeAsAny[StageFields] = Field(default_factory=StageFields)
    facts: list[FactItem] = Field(default_factory=list)
    assumptions: list[AssumptionItem] = Field(default_factory=list)
    decisions: list[DecisionItem] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)
    open_questions: list[OpenQuestionItem] = Field(default_factory=list)
    # Candidate answers and simpler wordings given to its open questions.
    question_help: list[QuestionHelp] = Field(default_factory=list)
    risks: list[RiskItem] = Field(default_factory=list)
    latest_markdown: str = ""
    stage_is_clear_enough: bool = False
    transition_decision_reason: str = ""
    updated_at: datetime = Field(default_factory=utc_now)


class SectionComment(BaseModel):
    """Owner annotation consumed as context by the next successful turn."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    stage: Stage
    section: str
    body: str
    consumed: bool = False
    created_at: datetime = Field(default_factory=utc_now)


# Transcript key of an exchange a reopening or a benchmark left out of the model's context.
INVALIDATED = "invalidated"


class BrainstormSessionState(BaseModel):
    """Persistent structured state for a brainstorming session."""

    title: str = "Untitled session"
    archived: bool = False
    deleted: bool = False
    comments: list[SectionComment] = Field(default_factory=list)
    session_id: str
    turn_usage: dict[str, dict[str, int]] = Field(default_factory=dict)
    # Rendering metadata for each stage's latest_markdown, stored with that Markdown.
    document_render_keys: dict[Stage, str] = Field(default_factory=dict)
    transcript: list[dict[str, str]] = Field(default_factory=list)
    current_stage: Stage = Stage.STAGE_0_PITCH
    stage_states: dict[str, StageState] = Field(default_factory=dict)
    pending_human_review: PendingHumanReview | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def drop_stale_review(self) -> BrainstormSessionState:
        """Drop a pending review whose stage became stale, as a session saved before that rule may hold.

        Approving it would move the session past a stage that no longer holds; keeping it would
        block the chat until a decision nobody can take.

        Returns:
            BrainstormSessionState: State without a review on a stale stage.
        """
        pending = self.pending_human_review
        reviewed = self.stage_states.get(pending.from_stage.value) if pending is not None else None
        if reviewed is not None and reviewed.stale:
            self.pending_human_review = None
        return self

    def earlier_stage_states(self, stage: Stage) -> dict[str, StageState]:
        """Give the states of the stages before one, without the stale ones.

        A later stage, even kept from before a reopening, rests on answers that may change, and a
        stale one is no longer true: neither grounds the work on a stage.

        Args:
            stage (Stage): Stage being worked on.

        Returns:
            dict[str, StageState]: States by stage key, in workflow order.
        """
        ordered = Stage.ordered()
        return {
            item.value: state
            for item in ordered[: ordered.index(stage)]
            if (state := self.stage_states.get(item.value)) is not None and not state.stale
        }

    def invalidate_after(self, stage: Stage) -> None:
        """Mark the stages after one stale, and the exchanges held on them invalidated.

        Those exchanges answered the stages as they were: once a stage holds again, they would
        bring answers the session no longer holds back into the model's context. They stay in the
        transcript, which still tells the language the session is held in. A review pending on one
        of those stages is dropped: its stage no longer holds.

        Args:
            stage (Stage): Last stage that still holds.
        """
        ordered = Stage.ordered()
        later = {item.value for item in ordered[ordered.index(stage) + 1 :]}
        for key, value in self.stage_states.items():
            if key in later:
                value.stale = True
        for item in self.transcript:
            if item.get("stage") in later:
                item[INVALIDATED] = "true"
        pending = self.pending_human_review
        if pending is not None and pending.from_stage.value in later:
            # Its stage no longer holds: approving would move the session past it.
            self.pending_human_review = None


class AssistantAnalysis(BaseModel):
    """LLM or heuristic analysis for one user turn."""

    @model_validator(mode="before")
    @classmethod
    def parse_fields(cls, value: object) -> object:
        """Select the field contract from the stage.

        Args:
            value (object): Serialized state or analysis.

        Returns:
            object: State with typed fields.
        """
        if isinstance(value, dict):
            value = dict(value)
            stage = Stage(value.get("stage", cls.model_fields["stage"].default))
            fields = value.get("extracted_fields", {})
            if isinstance(fields, StageFields):
                fields = fields.model_dump(exclude_none=True)
            value["extracted_fields"] = STAGE_MODELS[stage].model_validate(fields)
        return value

    model_config = ConfigDict(extra="forbid")
    stage: Stage = Stage.STAGE_0_PITCH
    resolved_item_ids: list[str] = Field(default_factory=list)
    resolved_question_ids: list[str] = Field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    contradictions: list[str] = Field(default_factory=list)
    partial_fields: list[PartialField] = Field(default_factory=list)
    # Partial fields whose current value the user explicitly confirmed this turn.
    confirmed_fields: list[str] = Field(default_factory=list)
    clarifications: list[Clarification] = Field(default_factory=list)
    summary: str
    assistant_message: str
    facts: list[FactItem] = Field(default_factory=list)
    assumptions: list[AssumptionItem] = Field(default_factory=list)
    decisions: list[DecisionItem] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)
    open_questions: list[OpenQuestionItem] = Field(default_factory=list)
    risks: list[RiskItem] = Field(default_factory=list)
    extracted_fields: SerializeAsAny[StageFields] = Field(default_factory=StageFields)
    stage_is_clear_enough: bool = False
    transition_decision_reason: str = ""


class RiskAnalysis(AssistantAnalysis):
    """Extraction-only patch when a conversation already has risks."""

    risk_edits: list[RiskEdit] = Field(default_factory=list)


class AssistantTurnOutput(BaseModel):
    """Structured assistant payload returned by the API."""

    coverage: dict[str, CoverageStatus] = Field(default_factory=dict)
    readiness: list[ReadinessItem] = Field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    session_id: str
    current_stage: Stage
    processed_stage: Stage
    stage_clear_enough: bool
    assistant_message: str
    summary: str
    facts: list[FactItem] = Field(default_factory=list)
    assumptions: list[AssumptionItem] = Field(default_factory=list)
    decisions: list[DecisionItem] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)
    open_questions: list[OpenQuestionItem] = Field(default_factory=list)
    risks: list[RiskItem] = Field(default_factory=list)
    step_markdown: str
    transition_decision_reason: str
    next_stage: Stage | None = None
    requires_human_review: bool = False
    pending_review: PendingHumanReview | None = None


class SessionOverview(BaseModel):
    """Session snapshot returned by the API."""

    title: str = "Untitled session"
    archived: bool = False
    stage_states: dict[str, StageState] = Field(default_factory=dict)
    comments: list[SectionComment] = Field(default_factory=list)
    session_id: str
    current_stage: Stage
    created_at: datetime
    updated_at: datetime
    open_questions: list[OpenQuestionItem] = Field(default_factory=list)
    completed_stages: list[Stage] = Field(default_factory=list)
    pending_human_review: PendingHumanReview | None = None
    # Language the session is held in, as its transcript tells: its documents are read in it.
    language: Language = Language.EN
    # Latest document version of each stage, by stage key; filled when one session is read, so a
    # client can tell a version it has not read, even one whose Markdown repeats the previous one.
    document_versions: dict[str, int] = Field(default_factory=dict)


class AuthenticatedPrincipal(BaseModel):
    """Authenticated API caller principal."""

    subject: str
    auth_mode: AuthMode
    token_id: str | None = None
    scopes: list[str] = Field(default_factory=list)
