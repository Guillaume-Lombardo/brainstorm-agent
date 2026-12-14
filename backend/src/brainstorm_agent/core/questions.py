"""Open questions, their answer options and the help stored with them."""

from __future__ import annotations

from enum import StrEnum
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from brainstorm_agent.core.enums import Language, OpenQuestionStatus

# Answer options offered before lot 18 and still stored in older sessions: never offered again.
RETIRED_OPTIONS = frozenset({
    "Not decided yet: note it as an assumption to confirm",
    "Pas encore décidé : note-le comme hypothèse à confirmer",
})


# Longest question or option shown: a click sends it back, within what a turn accepts.
QUESTION_TEXT_LIMIT = 2000


class HelpKind(StrEnum):
    """Help an option asks the server for, instead of answering its question."""

    SUGGEST = "suggest"
    SIMPLER = "simpler"


RISK_ACKNOWLEDGEMENT = {
    Language.EN: "I have checked this point in the risk register",
    Language.FR: "J'ai vérifié ce point dans le registre des risques",
}

# Options that ask for help instead of answering: the server handles them, never as an answer.
SUGGEST_OPTION = {
    Language.EN: "Suggest a few answers I can choose from",
    Language.FR: "Propose-moi quelques réponses à choisir",
}
SIMPLER_OPTION = {
    Language.EN: "Ask me a simpler question about it",
    Language.FR: "Pose-moi une question plus simple à ce sujet",
}
HELP_KINDS: dict[str, HelpKind] = {
    **dict.fromkeys(SUGGEST_OPTION.values(), HelpKind.SUGGEST),
    **dict.fromkeys(SIMPLER_OPTION.values(), HelpKind.SIMPLER),
}


class HelpOption(BaseModel):
    """Option of a question that asks for help on it: clients offer it apart from the answers."""

    model_config = ConfigDict(extra="forbid")

    kind: HelpKind
    option: str


def clipped(text: str, limit: int = QUESTION_TEXT_LIMIT) -> str:
    """Shorten a text to a limit, marking the cut.

    Args:
        text (str): Text to bound.
        limit (int): Maximum length.

    Returns:
        str: The text, or its start followed by an ellipsis.
    """
    # Always exactly the limit when cut: a text that long may have lost its end.
    return text if len(text) <= limit else text[: limit - 1] + "…"


class QuestionPriority(StrEnum):
    """Ordered elicitation topics."""

    SCOPE = "scope"
    SECURITY = "security/compliance"
    UX = "ux"
    TECHNICAL = "technical"


class ConflictQuestion(BaseModel):
    """Statements the gate asked about and the option that postpones the choice."""

    statements: list[str]
    defer_option: str


class RiskAttribute(StrEnum):
    """Independent commitments on one risk."""

    IMPACT = "impact"
    PROBABILITY = "probability"
    MITIGATION = "mitigation"
    ACTION = "action"


class RiskRef(BaseModel):
    """Stable identity of a single attribute, never inferred from prose."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    risk_id: str = Field(min_length=1)
    attribute: RiskAttribute


class RiskEvidence(RiskRef):
    """The register value that a fact explains."""

    value: str = Field(min_length=1)


class RiskGap(RiskRef):
    """One outstanding question about a risk attribute."""

    reason: str = Field(min_length=1)


class RiskEdit(BaseModel):
    """A proposed change, never authority to overwrite a stored value."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    risk_id: str = Field(min_length=1)
    attribute: RiskAttribute
    value: str = Field(min_length=1)


class RiskChoice(BaseModel):
    """Server-owned snapshot that binds a choice to the displayed values."""

    model_config = ConfigDict(extra="forbid")
    risk_id: str
    attribute: RiskAttribute
    current: str
    candidates: list[str]


class OpenQuestionItem(BaseModel):
    """Structured open question captured during a turn."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: str(uuid4()))
    question: str
    why_it_matters: str | None = "Required to resolve a stage uncertainty."
    priority: QuestionPriority = QuestionPriority.SCOPE
    options: list[str] = Field(default_factory=list)
    recommended_option: str | None = None
    # Stage field the question targets, so the gate does not ask the same thing twice.
    field: str | None = None
    # The options are candidate items of `field`, a list of texts: the server adds the one clicked
    # (ADR 0015). False for actions, and for questions saved before the flag existed.
    options_are_items: bool = False
    blocking: bool = True
    # Only a matched user choice can set this flag. The question stays open.
    unknown: bool = False
    status: OpenQuestionStatus = OpenQuestionStatus.OPEN
    risk_ref: RiskRef | None = Field(default_factory=lambda: None, exclude_if=lambda ref: ref is None)
    risk_choice: RiskChoice | None = Field(default_factory=lambda: None)
    conflict: ConflictQuestion | None = Field(default_factory=lambda: None)
    # Server-owned, derived from `options` on every validation: the options asking for help.
    help_options: list[HelpOption] = Field(default_factory=list)

    @model_validator(mode="after")
    def drop_retired_options(self) -> OpenQuestionItem:
        """Remove options no longer offered, bound the texts a click sends back, type the help.

        Help is never recommended: it answers nothing, and the user should pick an answer first.

        Returns:
            OpenQuestionItem: Question without the retired options, with bounded texts and its
                help options.
        """
        self.question = clipped(self.question)
        self.options = [clipped(option) for option in self.options if option.strip() not in RETIRED_OPTIONS]
        self.help_options = [
            HelpOption(kind=HELP_KINDS[option.strip()], option=option)
            for option in self.options
            if option.strip() in HELP_KINDS
        ]
        if self.recommended_option:
            self.recommended_option = clipped(self.recommended_option)
        if self.recommended_option and (
            self.recommended_option.strip() in RETIRED_OPTIONS
            or self.recommended_option.strip() in HELP_KINDS
        ):
            self.recommended_option = None
        return self


class QuestionHelp(BaseModel):
    """Wording and options the server gave an open question at the user's request."""

    # Wording before any rewrite: gate questions are built again on every turn under it.
    asked: str
    question: str
    options: list[str]
    recommended_option: str | None = None
    # Answers suggested for the question: unlike its other options, a click on one is a value of
    # its field.
    suggested: list[str] = Field(default_factory=list)
    # Stage field of the question, which follows it when the model words it differently.
    field: str | None = None
    # Question the help was last given to: it carries the gate check that raised it.
    question_id: str | None = None

    @model_validator(mode="after")
    def bound_texts(self) -> QuestionHelp:
        """Bound what the question shows, as for any open question.

        Returns:
            QuestionHelp: Help with bounded texts.
        """
        self.question = clipped(self.question)
        self.options = [clipped(option) for option in self.options]
        self.suggested = [clipped(option) for option in self.suggested]
        if self.recommended_option:
            self.recommended_option = clipped(self.recommended_option)
        return self
