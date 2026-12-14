"""Answers chosen among the options of an open question, and the help some options ask for.

A clicked option reaches the server as a structured answer, so nothing has to be cut out of
the message text again. A business option is the answer itself; the help options ask the
server for candidate answers or a simpler wording and never answer the question.
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, cast

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from brainstorm_agent.core.enums import Language, OpenQuestionStatus, Stage
from brainstorm_agent.core.facts import statement_key
from brainstorm_agent.core.gate_questions import (
    GATE_ID_PREFIX,
    duplicate_proposal_question,
    gate_check,
    is_proposal_question,
)
from brainstorm_agent.core.gate_wording import PROPOSAL_QUESTION
from brainstorm_agent.core.quality_rules import concrete
from brainstorm_agent.core.question_help import assign_help, same_field
from brainstorm_agent.core.questions import HELP_KINDS, QUESTION_TEXT_LIMIT, RETIRED_OPTIONS, clipped

if TYPE_CHECKING:
    from brainstorm_agent.core.questions import OpenQuestionItem, QuestionHelp
    from brainstorm_agent.core.stage_contracts import StageFields

# Bounds of the candidate answers a suggestion offers.
MIN_SUGGESTIONS = 2
MAX_SUGGESTIONS = 4


class AnswerKind(StrEnum):
    """What a chosen option does."""

    VALUE = "value"
    UNKNOWN = "unknown"
    SUGGEST = "suggest"
    SIMPLER = "simpler"

    @property
    def requests_help(self) -> bool:
        """Whether the choice asks for a candidate or simpler wording."""
        return self in {AnswerKind.SUGGEST, AnswerKind.SIMPLER}

    @classmethod
    def of(cls, option: str) -> AnswerKind:
        """Tell a help option from a business answer, in any supported language.

        Args:
            option (str): Option text as offered.

        Returns:
            AnswerKind: Help kind, or `VALUE` for a business answer.
        """
        kind = HELP_KINDS.get(option.strip())
        return cls.VALUE if kind is None else cls(kind.value)


# Longest question or option wording a client may send back with an answer.
ANSWER_TEXT_LIMIT = 20_000


UNKNOWN_REPLY = {
    Language.EN: "I don't know yet",
    Language.FR: "Je ne sais pas encore",
}


class QuestionAnswer(BaseModel):
    """Send question and option for a choice, or unknown=true for a question left open."""

    # A blank option must not pass as an answer: bounds apply to the stripped text.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    question_id: str = Field(min_length=1, max_length=64)
    question: str | None = Field(
        default=None,
        min_length=1,
        # Gate questions quote what they ask about, such as every contradiction found.
        max_length=ANSWER_TEXT_LIMIT,
        description="Wording shown with the option: it finds the question again once its id changed.",
    )
    option: str | None = Field(default=None, min_length=1, max_length=ANSWER_TEXT_LIMIT)
    # Leave optional in generated request types even when the client requires defaulted keys.
    unknown: StrictBool = Field(default_factory=bool)
    stage: Stage | None = Field(
        default=None,
        description="Stage the question was asked for: an answer kept from another stage answers nothing.",
    )
    field: str | None = Field(
        default=None,
        max_length=128,
        description="Stage field of the question: the wording finds it again only for the same field.",
    )

    @model_validator(mode="after")
    def check_choice(self) -> QuestionAnswer:
        """Check that the client chose exactly one answer form.

        Returns:
            QuestionAnswer: Validated choice.

        Raises:
            ValueError: The choice is missing, ambiguous or lacks its question.
        """
        valid = self.option is None if self.unknown else self.option is not None and self.question is not None
        if not valid:
            message = "Send question and option, or unknown=true without an option."
            raise ValueError(message)
        return self


class ProposalAction(StrEnum):
    """What a choice on the server's proposal question does."""

    CONFIRM = "confirm"
    REVISE = "revise"


class ConflictAction(StrEnum):
    """Effect of a choice on the conflict question."""

    DEFER = "defer"
    SETTLE = "settle"
    HELP = "help"


class ChosenAnswer(BaseModel):
    """A structured answer matched with the open question it answers."""

    question_id: str
    question: str
    # Wording the question had before any rewrite: the key of its help.
    asked: str
    option: str
    kind: AnswerKind
    proposal_action: ProposalAction | None = None
    conflict_action: ConflictAction | None = None
    # Stage field the question targets, which follows it when the model rewords it.
    field: str | None = None


def chosen_answer(
    question: OpenQuestionItem,
    option: str,
    *,
    asked: str | None = None,
    unknown: bool = False,
) -> ChosenAnswer:
    """Attach the meaning of an offered option when accepting it from a client.

    Args:
        question (OpenQuestionItem): Matched current question.
        option (str): Option chosen from those offered.
        asked (str | None): The question's wording before help.
        unknown (bool): Whether the user explicitly left the question unanswered.

    Returns:
        ChosenAnswer: Structured answer used by the turn.
    """
    original = asked or question.question
    kind = AnswerKind.UNKNOWN if unknown else AnswerKind.of(option)
    action = None
    if kind is AnswerKind.VALUE and is_proposal_question(question.id, original):
        confirming = any(option == options[0] for options in PROPOSAL_QUESTION.options.values())
        action = ProposalAction.CONFIRM if confirming else ProposalAction.REVISE
    conflict_action = None
    if question.conflict is not None:
        if kind.requests_help:
            conflict_action = ConflictAction.HELP
        elif unknown or statement_key(option) == statement_key(question.conflict.defer_option):
            conflict_action = ConflictAction.DEFER
        else:
            conflict_action = ConflictAction.SETTLE
    return ChosenAnswer(
        question_id=question.id,
        question=question.question,
        asked=original,
        option=option,
        kind=kind,
        field=question.field,
        proposal_action=action,
        conflict_action=conflict_action,
    )


def _stale_proposal(answer: QuestionAnswer, question: OpenQuestionItem) -> bool:
    """Tell whether an answer was chosen on a proposal question that proposed something else.

    The proposal question keeps its wording whatever it proposes: confirming every proposal
    shown in another tab must not confirm one added since, nor reach another question worded
    the same way.

    Args:
        answer (QuestionAnswer): Answer, with the id of the question it was chosen on.
        question (OpenQuestionItem): Open question with the same wording.

    Returns:
        bool: True when either is the proposal question, under any id, and the other is not that
            question checked on the same proposals.
    """
    shown = is_proposal_question(answer.question_id, answer.question or "")
    now = is_proposal_question(question.id, question.question)
    if not (shown or now):
        return False
    return not (shown and now and gate_check(answer.question_id) == gate_check(question.id))


def _offered(question: OpenQuestionItem, option: str, kind: AnswerKind) -> bool:
    """Tell whether an option can answer a question: help always can, a value must be offered.

    Args:
        question (OpenQuestionItem): Open question.
        option (str): Chosen option, stripped.
        kind (AnswerKind): What the option does.

    Returns:
        bool: Whether the option belongs to the question.
    """
    return kind is not AnswerKind.VALUE or option in {item.strip() for item in question.options}


def _renewed_question(answer: QuestionAnswer, questions: list[OpenQuestionItem]) -> OpenQuestionItem | None:
    """Find a unique match for an answer queued before question IDs changed.

    Args:
        answer (QuestionAnswer): Choice from the same stage, under its previous ID.
        questions (list[OpenQuestionItem]): Open questions of the current stage.

    Returns:
        OpenQuestionItem | None: Matching question, if its identity is still clear.
    """
    if answer.option and answer.option.startswith(("Resolved · ", "Résolu · ")):
        return None
    check = gate_check(answer.question_id)
    if answer.unknown:
        # An unknown has no offered option to verify. Wording alone never identifies it.
        if check is None:
            return None
        same = [
            q
            for q in questions
            if q.risk_ref is None
            and gate_check(q.id) == check
            and (answer.question is None or q.question.strip() == answer.question)
            and (answer.field is None or q.field == answer.field)
        ]
    else:
        # A wording cut to its display limit may hide a change.
        same = [
            q
            for q in questions
            if q.risk_choice is None
            and q.risk_ref is None
            and not (q.field == "risks_by_category" and (q.unknown or check is None))
            and q.question.strip() == answer.question
            and q.field == answer.field
            and len(q.question) < QUESTION_TEXT_LIMIT
            and (check is None or gate_check(q.id) == check)
            and not _stale_proposal(answer, q)
        ]
    return same[0] if len(same) == 1 else None


def match_answers(
    answers: list[QuestionAnswer],
    questions: list[OpenQuestionItem],
    help_items: list[QuestionHelp],
    stage: Stage,
    language: Language = Language.EN,
) -> list[ChosenAnswer]:
    """Match each answer with an open question by ID or a unique match on its named stage.

    Renewed gate IDs must name the same check. An unknown can follow that check when
    any supplied wording and field still match. An option needs the same field and full
    wording. When several answers reach the same question, the last one chosen wins.

    Args:
        answers (list[QuestionAnswer]): Answers sent by the client.
        questions (list[OpenQuestionItem]): Open questions of the current stage.
        help_items (list[QuestionHelp]): Help kept for the stage.
        stage (Stage): Current stage.
        language (Language): Session language for the unknown reply.

    Returns:
        list[ChosenAnswer]: Answers to keep, in the order they were last chosen.
    """
    questions = [q for q in questions if q.status is OpenQuestionStatus.OPEN]
    carried = {question.id: item for item, question in assign_help(questions, help_items)}
    chosen: dict[str, ChosenAnswer] = {}
    for answer in answers:
        if answer.stage not in {None, stage}:
            continue
        option = answer.option or UNKNOWN_REPLY[language]
        kind = AnswerKind.UNKNOWN if answer.unknown else AnswerKind.of(option)
        question = next((q for q in questions if q.id == answer.question_id), None)
        if question is None and answer.stage is not None:
            question = _renewed_question(answer, questions)
        if question and question.risk_choice and (answer.question_id != question.id or kind.requests_help):
            continue
        # A copy cannot confirm a proposal or act on a conflict.
        if (
            question is None
            or (question.conflict is not None and not answer.question_id.startswith(GATE_ID_PREFIX))
            or duplicate_proposal_question(question, help_items)
            or not _offered(question, option, kind)
        ):
            continue
        given = carried.get(question.id)
        chosen.pop(question.id, None)
        chosen[question.id] = chosen_answer(
            question,
            option,
            asked=given.asked if given else None,
            unknown=answer.unknown,
        )
    return list(chosen.values())


def mark_unknown(questions: list[OpenQuestionItem], unknown: set[str]) -> None:
    """Carry unanswered choices across renewals of the same gate question ID.

    Args:
        questions (list[OpenQuestionItem]): Newly validated questions, updated in place.
        unknown (set[str]): IDs of the questions explicitly left unknown.
    """
    checks = {key for qid in unknown if (key := gate_check(qid))}
    for question in questions:
        question.unknown = question.status is OpenQuestionStatus.OPEN and (
            question.id in unknown or gate_check(question.id) in checks
        )


def asks_only_help(typed: str, answers: list[ChosenAnswer]) -> bool:
    """Tell whether a turn only asks for help: nothing typed, no business answer.

    Args:
        typed (str): Stripped typed text.
        answers (list[ChosenAnswer]): Answers kept for the turn.

    Returns:
        bool: True when the turn has nothing for the model to analyse.
    """
    return not typed and bool(answers) and all(item.kind.requests_help for item in answers)


def _as_shown(text: str) -> str:
    return clipped(" ".join(text.split())).casefold()


def usable_help(
    kind: AnswerKind,
    question: str,
    options: list[str],
    *,
    former: tuple[str, ...] = (),
) -> bool:
    """Tell whether prepared help gives the user something: candidates, or a new wording.

    Args:
        kind (AnswerKind): Help asked for.
        question (str): Rewritten wording, for a simpler question.
        options (list[str]): Candidate answers, for a suggestion.
        former (tuple[str, ...]): Wordings the question already had, which a rewrite must not repeat.

    Returns:
        bool: Whether the help can be shown.
    """
    if kind is AnswerKind.SUGGEST:
        return bool(clean_suggestions(options))
    # Compared as shown: one line, cut to the display limit, whatever the case.
    return bool(question.split()) and _as_shown(question) not in {_as_shown(text) for text in former}


def clean_suggestions(options: list[str]) -> list[str]:
    """Keep distinct, non-empty candidate answers, within the suggestion bounds.

    Args:
        options (list[str]): Candidate answers from the model.

    Returns:
        list[str]: Usable candidates, empty when too few remain.
    """
    # As shown: one line, cut to the display limit, without retired options.
    shown = (clipped(" ".join(option.split())) for option in options)
    kept = list(dict.fromkeys(text for text in shown if text and text not in RETIRED_OPTIONS))
    kept = [option for option in kept if AnswerKind.of(option) is AnswerKind.VALUE][:MAX_SUGGESTIONS]
    return kept if len(kept) >= MIN_SUGGESTIONS else []


def _suggestion_help(answer: ChosenAnswer, helps: list[QuestionHelp]) -> QuestionHelp | None:
    """Find the help whose suggested answers the clicked option is one of.

    Args:
        answer (ChosenAnswer): Option the user chose.
        helps (list[QuestionHelp]): Help kept for the stage.

    Returns:
        QuestionHelp | None: Help that suggested the option, if any.
    """
    for item in helps:
        same_question = item.question_id == answer.question_id or (
            item.asked == answer.asked and same_field(item.field, answer.field)
        )
        if same_question and answer.option in item.suggested:
            return item
    return None


def answer_field(answer: ChosenAnswer, helps: list[QuestionHelp]) -> str | None:
    """Tell the field a clicked suggested answer is a value of.

    Args:
        answer (ChosenAnswer): Option the user chose.
        helps (list[QuestionHelp]): Help kept for the stage.

    Returns:
        str | None: The answer's own field, else that of the help that suggested it, else None.
    """
    found = _suggestion_help(answer, helps)
    return answer.field or (found.field if found else None)


def is_suggested(answer: ChosenAnswer, helps: list[QuestionHelp]) -> bool:
    """Tell whether a clicked option is one of the answers suggested for its question.

    Args:
        answer (ChosenAnswer): Option the user chose.
        helps (list[QuestionHelp]): Help kept for the stage.

    Returns:
        bool: True when a help on the question suggested the option.
    """
    return _suggestion_help(answer, helps) is not None


def offered_field(answer: ChosenAnswer, questions: list[OpenQuestionItem]) -> str | None:
    """Tell the field of the question the analysis asked whose option the user clicked.

    Only a question the analysis marked `options_are_items` offers items: an older question, or
    one with actions, is read by the analysis. The options of a gate question are help or
    actions, never items.

    Args:
        answer (ChosenAnswer): Option the user chose.
        questions (list[OpenQuestionItem]): Stored open questions.

    Returns:
        str | None: Field of the question offering the option, or None.
    """
    if answer.question_id.startswith(GATE_ID_PREFIX):
        return None
    question = next((item for item in questions if item.id == answer.question_id), None)
    if question is None or not question.options_are_items:
        return None
    # Compared as `_offered` matched it: an option is sent back stripped.
    if answer.option.strip() not in {option.strip() for option in question.options}:
        return None
    return question.field


def competing_texts(fields: StageFields, answers: list[ChosenAnswer], helps: list[QuestionHelp]) -> set[str]:
    """Tell the text fields chosen suggested answers give more than one value.

    Two questions about one text field, answered with two different suggestions, say two things:
    only the analysis can tell which one holds, or what both say.

    Args:
        fields (StageFields): Fields of the stage, for their contract.
        answers (list[ChosenAnswer]): Options chosen this turn.
        helps (list[QuestionHelp]): Help kept for the stage.

    Returns:
        set[str]: Text fields given two or more different suggested values.
    """
    contract = type(fields).model_fields
    chosen: dict[str, set[str]] = {}
    for answer in answers:
        if _suggestion_help(answer, helps) is None:
            continue
        name = answer_field(answer, helps)
        if name in contract and contract[name].annotation == (str | None):
            chosen.setdefault(name, set()).add(answer.option.strip())
    return {name for name, values in chosen.items() if len(values) > 1}


def suggested_fields(
    fields: StageFields,
    stored: StageFields,
    answers: list[ChosenAnswer],
    helps: list[QuestionHelp],
    questions: list[OpenQuestionItem] | None = None,
) -> StageFields:
    """Fill the field of a question answered by a click on one of its suggested answers.

    A suggested answer is a value of the question's field, and an option the analysis offered on
    a question about a list field is an item of it (`offered_field`); an action ("Add them to the
    capabilities") fills nothing. A field the turn already set to a concrete value keeps it; only
    text fields and lists of texts are filled, and an offered option fills a list only. A text
    field given two different suggestions is left to the analysis (`competing_texts`).

    Args:
        fields (StageFields): Fields the turn set.
        stored (StageFields): Fields stored for the stage.
        answers (list[ChosenAnswer]): Options chosen as answers this turn.
        helps (list[QuestionHelp]): Help kept for the stage.
        questions (list[OpenQuestionItem] | None): Stored open questions, with their options.

    Returns:
        StageFields: Fields of the turn, with the suggested answers chosen.
    """
    contract = type(fields).model_fields
    # An empty list or a blank text the model returned says nothing about the field.
    set_by_turn = {name for name, value in fields.model_dump(exclude_none=True).items() if concrete(value)}
    set_by_turn |= competing_texts(fields, answers, helps)
    updates: dict[str, object] = {}
    for answer in answers:
        suggested = _suggestion_help(answer, helps) is not None
        name = answer_field(answer, helps) if suggested else offered_field(answer, questions or [])
        if name is None or name in set_by_turn or name not in contract:
            continue
        annotation = contract[name].annotation
        if annotation == (str | None) and suggested:
            updates.setdefault(name, answer.option)
        elif annotation == (list[str] | None):
            # The turn's own items when it listed any, else the stored ones: a blank or empty
            # list from the model must not wipe the field the user just answered.
            listed = [item for item in getattr(fields, name, None) or [] if concrete(item)]
            items = cast("list[str]", updates.get(name, listed or list(getattr(stored, name, None) or [])))
            # An item already listed, up to case, spacing and final punctuation, is not added again.
            known = {statement_key(item) for item in items}
            updates[name] = items if statement_key(answer.option) in known else [*items, answer.option]
    return fields.model_copy(update=updates) if updates else fields


def field_answer(fields: StageFields, stored: StageFields, name: str | None) -> str | None:
    """Tell what a turn set in a field, as the answer to the question about it.

    Args:
        fields (StageFields): Fields the turn set.
        stored (StageFields): Fields stored for the stage.
        name (str | None): Field of the question, if it has one.

    Returns:
        str | None: Text set in the field, or None when the turn left it as it was or it is not
            text.
    """
    if name is None:
        return None
    value = getattr(fields, name, None)
    before = getattr(stored, name, None)
    if isinstance(value, str):
        return value.strip() or None if value != before else None
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        added = [item for item in value if item not in (before or [])]
        return "; ".join(added) or None
    return None
