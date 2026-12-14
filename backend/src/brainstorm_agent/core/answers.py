"""Answers chosen among the options of an open question, and the help some options ask for.

A clicked option reaches the server as a structured answer, so nothing has to be cut out of
the message text again. A business option is the answer itself; the help options ask the
server for candidate answers or a simpler wording and never answer the question.
"""

from __future__ import annotations

from collections import Counter
from enum import StrEnum
from typing import TYPE_CHECKING, cast

from pydantic import BaseModel, ConfigDict, Field

from brainstorm_agent.core.enums import (
    Language,
    OpenQuestionStatus,
    Stage,
)
from brainstorm_agent.core.facts import statement_key
from brainstorm_agent.core.gate_questions import (
    CONFLICT_DEFER_INDEX,
    GATE_ID_PREFIX,
    PROPOSAL_QUESTION,
    duplicate_proposal_question,
    gate_check,
    is_proposal_question,
    rule_check,
)
from brainstorm_agent.core.models import HELP_KINDS, QUESTION_TEXT_LIMIT, RETIRED_OPTIONS, clipped
from brainstorm_agent.core.quality_rules import concrete

if TYPE_CHECKING:
    from collections.abc import Collection

    from brainstorm_agent.core.models import OpenQuestionItem, QuestionHelp
    from brainstorm_agent.core.stage_contracts import StageFields

# Bounds of the candidate answers a suggestion offers.
MIN_SUGGESTIONS = 2
MAX_SUGGESTIONS = 4


class AnswerKind(StrEnum):
    """What a chosen option does."""

    VALUE = "value"
    SUGGEST = "suggest"
    SIMPLER = "simpler"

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


class QuestionAnswer(BaseModel):
    """Option the user chose for one open question, as sent by a client."""

    # A blank option must not pass as an answer: bounds apply to the stripped text.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    question_id: str = Field(min_length=1, max_length=64)
    question: str = Field(
        min_length=1,
        # Gate questions quote what they ask about, such as every contradiction found.
        max_length=ANSWER_TEXT_LIMIT,
        description="Wording shown with the option: it finds the question again once its id changed.",
    )
    option: str = Field(min_length=1, max_length=ANSWER_TEXT_LIMIT)
    stage: Stage | None = Field(
        default=None,
        description="Stage the question was asked for: an answer kept from another stage answers nothing.",
    )
    field: str | None = Field(
        default=None,
        max_length=128,
        description="Stage field of the question: the wording finds it again only for the same field.",
    )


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


def chosen_answer(question: OpenQuestionItem, option: str, *, asked: str | None = None) -> ChosenAnswer:
    """Attach the meaning of an offered option when accepting it from a client.

    Args:
        question (OpenQuestionItem): Matched current question.
        option (str): Option chosen from those offered.
        asked (str | None): The question's wording before help.

    Returns:
        ChosenAnswer: Structured answer used by the turn.
    """
    original = asked or question.question
    kind = AnswerKind.of(option)
    action = None
    if kind is AnswerKind.VALUE and is_proposal_question(question.id, original):
        confirming = any(option == options[0] for options in PROPOSAL_QUESTION.options.values())
        action = ProposalAction.CONFIRM if confirming else ProposalAction.REVISE
    conflict_action = None
    if question.conflict is not None:
        if kind is not AnswerKind.VALUE:
            conflict_action = ConflictAction.HELP
        elif statement_key(option) == statement_key(question.conflict.defer_option):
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


def same_field(first: str | None, second: str | None) -> bool:
    """Tell whether two questions may target the same stage field: an unknown field never differs.

    Args:
        first (str | None): Field of one question.
        second (str | None): Field of the other.

    Returns:
        bool: False only for two different known fields.
    """
    return first is None or second is None or first == second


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
    shown = is_proposal_question(answer.question_id, answer.question)
    now = is_proposal_question(question.id, question.question)
    if not (shown or now):
        return False
    return not (shown and now and gate_check(answer.question_id) == gate_check(question.id))


def _anchored(item: QuestionHelp, candidates: list[OpenQuestionItem]) -> OpenQuestionItem | None:
    """Find the question a help was given to, or the same gate check raised again.

    Args:
        item (QuestionHelp): Help kept for the stage.
        candidates (list[OpenQuestionItem]): Open questions still without help.

    Returns:
        OpenQuestionItem | None: Question it was given to.
    """
    same = next((q for q in candidates if item.question_id and q.id == item.question_id), None)
    if same is not None:
        return same
    check = gate_check(item.question_id)
    return next((q for q in candidates if check is not None and gate_check(q.id) == check), None)


def _moves(item: QuestionHelp) -> bool:
    """Tell whether a help may follow its field: help on a rule question stays with that rule.

    Args:
        item (QuestionHelp): Help kept for the stage.

    Returns:
        bool: False for help given to a rule question.
    """
    return rule_check(item.question_id, item.field) is None


def _worded(item: QuestionHelp, candidates: list[OpenQuestionItem]) -> OpenQuestionItem | None:
    """Find a question worded as the help was asked or rewritten, for the same field.

    Args:
        item (QuestionHelp): Help that may follow its field.
        candidates (list[OpenQuestionItem]): Open questions still without help.

    Returns:
        OpenQuestionItem | None: Question worded alike.
    """
    # Older gate ids still have the prefix, even when they name no check.
    if not (item.question_id or "").startswith(GATE_ID_PREFIX):
        candidates = [q for q in candidates if q.conflict is None]
    words = {item.asked, item.question}
    free = sorted(
        (
            q
            for q in candidates
            if rule_check(q.id, q.field) is None and q.question in words and same_field(q.field, item.field)
        ),
        key=lambda q: q.field != item.field,
    )
    if free:
        return free[0]
    if gate_check(item.question_id) is not None:
        return None
    # Help kept by an older version names no check: the rule question with its exact wording and
    # field is the one, if only one has them.
    ruled = [q for q in candidates if rule_check(q.id, q.field) is not None and q.question in words]
    ruled = [q for q in ruled if q.field == item.field]
    return ruled[0] if len(ruled) == 1 else None


def _by_field(item: QuestionHelp, candidates: list[OpenQuestionItem]) -> OpenQuestionItem | None:
    """Find a question about the same field, worded differently.

    Args:
        item (QuestionHelp): Help that may follow its field.
        candidates (list[OpenQuestionItem]): Open questions still without help.

    Returns:
        OpenQuestionItem | None: Question about the field.
    """
    if item.field is None:
        return None
    return next((q for q in candidates if rule_check(q.id, q.field) is None and q.field == item.field), None)


def helped_question(item: QuestionHelp, questions: list[OpenQuestionItem]) -> OpenQuestionItem | None:
    """Find the open question one help, or help request, is about.

    Args:
        item (QuestionHelp): Help, or help request.
        questions (list[OpenQuestionItem]): Questions it may be about.

    Returns:
        OpenQuestionItem | None: Open question it is about.
    """
    candidates = [q for q in questions if q.status is OpenQuestionStatus.OPEN]
    found = _anchored(item, candidates)
    if found is None and _moves(item):
        found = _worded(item, candidates) or _by_field(item, candidates)
    return found


def assign_help(
    questions: list[OpenQuestionItem],
    help_items: list[QuestionHelp],
) -> list[tuple[QuestionHelp, OpenQuestionItem]]:
    """Give each help one open question, over all of them at once.

    In order, for all the help: the question it was given to or the same gate check raised
    again, then a question worded alike for the same field, then a question about the same field.
    Help on a rule question, such as a dependency cycle, never moves to another question: once
    the rule passes, the help is gone with it. Within each step, the most recent help goes first.

    Args:
        questions (list[OpenQuestionItem]): Questions of the stage.
        help_items (list[QuestionHelp]): Help kept for the stage, most recent first.

    Returns:
        list[tuple[QuestionHelp, OpenQuestionItem]]: Each help with its question, in the order given.
    """
    candidates = [q for q in questions if q.status is OpenQuestionStatus.OPEN]
    found: dict[int, OpenQuestionItem] = {}
    for step in (_anchored, _worded, _by_field):
        for index, item in enumerate(help_items):
            if index in found or (step is not _anchored and not _moves(item)):
                continue
            taken = {q.id for q in found.values()}
            question = step(item, [q for q in candidates if q.id not in taken])
            if question is not None:
                found[index] = question
    return [(item, found[index]) for index, item in enumerate(help_items) if index in found]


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


def match_answers(
    answers: list[QuestionAnswer],
    questions: list[OpenQuestionItem],
    help_items: list[QuestionHelp],
    stage: Stage,
) -> list[ChosenAnswer]:
    """Match each answer with an open question, by id then by the wording that was shown.

    Gate questions get new ids on every turn, so an answer chosen while a turn ran can only be
    found again by its wording, and only when it names the stage it was chosen on, the same
    field, and the wording was shown whole and is the only one of its kind. An answer
    counts only for an open question of the current stage, with an option that question offers:
    anything else is dropped, so it can neither resolve a question nor reach the model. When
    several answers reach the same question, the last one chosen wins.

    Args:
        answers (list[QuestionAnswer]): Answers sent by the client.
        questions (list[OpenQuestionItem]): Open questions of the current stage.
        help_items (list[QuestionHelp]): Help kept for the stage.
        stage (Stage): Current stage.

    Returns:
        list[ChosenAnswer]: Answers to keep, in the order they were last chosen.
    """
    questions = [q for q in questions if q.status is OpenQuestionStatus.OPEN]
    carried = {question.id: item for item, question in assign_help(questions, help_items)}
    chosen: dict[str, ChosenAnswer] = {}
    for answer in answers:
        if answer.stage not in {None, stage}:
            continue
        kind = AnswerKind.of(answer.option)
        question = next((q for q in questions if q.id == answer.question_id), None)
        if question is None and answer.stage is not None:
            # Questions may get new ids every turn: the wording finds one again, if only one has it
            # for the same field. A wording cut to its display limit may hide a change: never.
            same = [
                q
                for q in questions
                if q.question.strip() == answer.question
                and q.field == answer.field
                and len(q.question) < QUESTION_TEXT_LIMIT
                and not _stale_proposal(answer, q)
            ]
            question = same[0] if len(same) == 1 else None
        # A copy cannot confirm a proposal or act on a conflict.
        if (
            question is None
            or (question.conflict is not None and not answer.question_id.startswith(GATE_ID_PREFIX))
            or duplicate_proposal_question(question, help_items)
            or not _offered(question, answer.option, kind)
        ):
            continue
        given = carried.get(question.id)
        chosen.pop(question.id, None)
        chosen[question.id] = chosen_answer(question, answer.option, asked=given.asked if given else None)
    return list(chosen.values())


def asks_only_help(typed: str, answers: list[ChosenAnswer]) -> bool:
    """Tell whether a turn only asks for help: nothing typed, no business answer.

    Args:
        typed (str): Stripped typed text.
        answers (list[ChosenAnswer]): Answers kept for the turn.

    Returns:
        bool: True when the turn has nothing for the model to analyse.
    """
    return not typed and bool(answers) and all(item.kind is not AnswerKind.VALUE for item in answers)


def answers_text(answers: list[ChosenAnswer], shared: Collection[str] = ()) -> str:
    """Write the chosen options as the user message shown in the conversation.

    The questions are already in the reply above: one line per option is enough, with the
    number of questions it answers. Each help request has its own line, naming the question it
    is about: by its field when no other help request of the turn nor other open question shares
    it (the interface shows the field's label), else by its wording on one line.

    Args:
        answers (list[ChosenAnswer]): Chosen answers.
        shared (Collection[str]): Fields asked about by several open questions.

    Returns:
        str: One line per distinct option and one per help request.
    """
    helped = Counter(
        answer.field for answer in answers if answer.kind is not AnswerKind.VALUE and answer.field
    )
    counts: Counter[tuple[str, int]] = Counter()
    for index, answer in enumerate(answers):
        if answer.kind is AnswerKind.VALUE:
            counts[answer.option, -1] += 1
        else:
            about = (
                answer.field
                if answer.field and helped[answer.field] == 1 and answer.field not in shared
                else " ".join(answer.question.split())
            )
            counts[f"{answer.option}: {about}", index] += 1
    return "\n".join(
        line if count == 1 else f"{line} ({count} questions)" for (line, _), count in counts.items()
    )


def apply_help(questions: list[OpenQuestionItem], help_items: list[QuestionHelp]) -> list[QuestionHelp]:
    """Give the open questions the help kept for them, and keep only the help still in use.

    Each help goes to one open question (see `assign_help`) and remembers its id.

    Args:
        questions (list[OpenQuestionItem]): Open questions, updated in place.
        help_items (list[QuestionHelp]): Help kept for the stage, most recent first.

    Returns:
        list[QuestionHelp]: Help given to an open question, in the order given.
    """
    kept = []
    for item, question in assign_help(questions, help_items):
        # Validated again, so the options asking for help among the new ones stay typed as help.
        helped = question.model_validate({
            **question.model_dump(),
            "question": item.question,
            "options": list(item.options),
            "recommended_option": item.recommended_option,
        })
        # The analysis marked the options it offered, not others the help wrote in their place.
        offered = {option.strip() for option in question.options}
        question.options_are_items = question.options_are_items and all(
            option.strip() in offered for option in helped.options
        )
        # A simpler question retains the original choices, even across a change of language.
        if question.conflict and not item.suggested and len(helped.options) > CONFLICT_DEFER_INDEX:
            question.conflict.defer_option = helped.options[CONFLICT_DEFER_INDEX]
        question.question, question.options = helped.question, helped.options
        question.recommended_option, question.help_options = helped.recommended_option, helped.help_options
        kept.append(item.model_copy(update={"question_id": question.id}))
    return kept


def answers_context(answers: list[ChosenAnswer]) -> str:
    """Write the chosen answers for the model, each with its question.

    Args:
        answers (list[ChosenAnswer]): Chosen answers.

    Returns:
        str: Model context, empty without answers.
    """
    sections = []
    values = [answer for answer in answers if answer.kind is AnswerKind.VALUE]
    if values:
        sections.append(
            "Answers the user chose in the interface:\n"
            + "\n".join(f"- Question: {item.question}\n  Answer: {item.option}" for item in values),
        )
    for kind, intro in (
        (
            AnswerKind.SUGGEST,
            "The user asked for candidate answers to choose from (the server prepares them) for:",
        ),
        (AnswerKind.SIMPLER, "The user asked for a simpler wording (the server prepares it) of:"),
    ):
        asked = [item.question for item in answers if item.kind is kind]
        if asked:
            sections.append(intro + "\n" + "\n".join(f"- {question}" for question in asked))
    return "\n\n".join(sections)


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


# Reply of a turn that only asked for help, written by the server: the help is in the questions.
SIMPLER_REPLY = {
    Language.EN: "Put more simply:",
    Language.FR: "Plus simplement :",
}
SUGGEST_REPLY = {
    Language.EN: "A few possible answers are below: pick one, or write your own.",
    Language.FR: "Quelques réponses possibles sont proposées ci-dessous : choisissez-en une, ou écrivez la vôtre.",
}

NOTHING_SAID_REPLY = {
    Language.EN: "Nothing changes for now: pick an answer below, or tell me what to change.",
    Language.FR: "Rien ne change pour l'instant : choisissez une réponse ci-dessous, ou dites-moi quoi changer.",
}

CLICK_REPLY = {
    Language.EN: "Noted:",
    Language.FR: "C'est noté :",
}

NEXT_QUESTION_REPLY = {
    Language.EN: "Next question: **{question}**",
    Language.FR: "Question suivante : **{question}**",
}

CLEAR_STAGE_REPLY = {
    Language.EN: "This stage is clear enough.",
    Language.FR: "Cette étape est assez claire.",
}

NOTHING_OPEN_REPLY = {
    Language.EN: "Nothing else is open on this stage.",
    Language.FR: "Plus rien n'est ouvert sur cette étape.",
}

HELP_FAILED_REPLY = {
    Language.EN: "The help could not be prepared this time: your answers are saved. Ask for it again.",
    Language.FR: (
        "L'aide n'a pas pu être préparée cette fois : vos réponses sont enregistrées. Redemandez-la."
    ),
}

NO_HELP_REPLY = {
    Language.EN: (
        "No help could be prepared for that question: it may have changed since it was shown. "
        "Read the questions below again, then ask for help on one of them."
    ),
    Language.FR: (
        "Aucune aide n'a pu être préparée pour cette question : elle a peut-être changé depuis son "
        "affichage. Relisez les questions ci-dessous, puis redemandez de l'aide sur l'une d'elles."
    ),
}


def help_reply(language: Language, given: list[tuple[AnswerKind, str]]) -> str:
    """Write the reply of a turn that only asked for help, without a model call.

    The candidate answers are the options shown under the reply: the reply does not repeat the
    questions they answer. A simpler wording is the help itself, so the reply gives it. Each kind
    of help is told once, in the order it was first asked for.

    Args:
        language (Language): Session language.
        given (list[tuple[AnswerKind, str]]): Help given this turn, in the order it was asked:
            its kind and the question as worded now.

    Returns:
        str: Markdown reply, saying so when no help could be prepared.
    """
    parts: list[str] = []
    for kind in dict.fromkeys(kind for kind, _ in given):
        if kind is AnswerKind.SIMPLER:
            reworded = [f"- **{question}**" for item, question in given if item is AnswerKind.SIMPLER]
            parts.append("\n".join([SIMPLER_REPLY[language], "", *reworded]))
        elif kind is AnswerKind.SUGGEST:
            parts.append(SUGGEST_REPLY[language])
    # Nothing was prepared, for a question gone since it was shown or an unusable model answer.
    return "\n\n".join(parts) or NO_HELP_REPLY[language]


def click_reply(
    language: Language,
    chosen: list[ChosenAnswer],
    *,
    help_text: str | None,
    next_question: str | None,
    clear: bool,
) -> str:
    """Write the reply of a turn of clicks the server applied itself, without a model call.

    The reply says what was recorded, then what comes next: the help asked for in the same turn,
    else the stage verdict when it is clear enough, else the next question.

    Args:
        language (Language): Session language.
        chosen (list[ChosenAnswer]): Options chosen as answers, in the order they were clicked.
        help_text (str | None): Reply to the help asked for in the same turn, if any.
        next_question (str | None): First open question after the turn, if any.
        clear (bool): Whether the stage is clear enough after the turn.

    Returns:
        str: Markdown reply.
    """
    recorded = [f"- {item.asked} **{item.option}**" for item in chosen]
    lines = [CLICK_REPLY[language], "", *recorded, ""] if recorded else []
    if help_text:
        lines.append(help_text)
    elif clear:
        lines.append(CLEAR_STAGE_REPLY[language])
    elif next_question:
        lines.append(NEXT_QUESTION_REPLY[language].format(question=next_question))
    else:
        lines.append(NOTHING_OPEN_REPLY[language])
    return "\n".join(lines)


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
