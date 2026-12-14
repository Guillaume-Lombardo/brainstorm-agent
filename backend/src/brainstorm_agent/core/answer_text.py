"""Render chosen answers for the conversation and provider context."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

from brainstorm_agent.core.answers import AnswerKind
from brainstorm_agent.core.enums import Language

if TYPE_CHECKING:
    from collections.abc import Collection

    from brainstorm_agent.core.answers import ChosenAnswer
    from brainstorm_agent.core.questions import OpenQuestionItem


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
        (AnswerKind.UNKNOWN, "The user does not know these answers yet. Leave them open:"),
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

ANSWER_LATER_REPLY = {
    Language.EN: "You can return to the open questions later.",
    Language.FR: "Vous pourrez revenir aux questions ouvertes plus tard.",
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
    questions: list[OpenQuestionItem],
    clear: bool,
) -> str:
    """Write the reply of a turn of clicks the server applied itself, without a model call.

    The reply says what was recorded, then what comes next: the help asked for in the same turn,
    else the stage verdict when it is clear enough, else the next question.

    Args:
        language (Language): Session language.
        chosen (list[ChosenAnswer]): Options chosen as answers, in the order they were clicked.
        help_text (str | None): Reply to the help asked for in the same turn, if any.
        questions (list[OpenQuestionItem]): Open questions shown after this turn.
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
    elif next_question := next((q.question for q in questions if not q.unknown), None):
        lines.append(NEXT_QUESTION_REPLY[language].format(question=next_question))
    elif questions:
        lines.append(ANSWER_LATER_REPLY[language])
    else:
        lines.append(NOTHING_OPEN_REPLY[language])
    return "\n".join(lines)
