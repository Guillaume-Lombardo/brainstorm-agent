from __future__ import annotations

from brainstorm_agent.core.answer_text import answers_context, answers_text, help_reply
from brainstorm_agent.core.answers import AnswerKind, ChosenAnswer
from brainstorm_agent.core.enums import Language
from brainstorm_agent.core.questions import SIMPLER_OPTION, SUGGEST_OPTION


def _chosen(question: str, option: str, field: str | None = None) -> ChosenAnswer:
    return ChosenAnswer(
        question_id=question,
        question=question,
        asked=question,
        option=option,
        kind=AnswerKind.of(option),
        field=field,
    )


def test_the_shown_message_has_one_line_per_option():
    answers = [_chosen("A?", "Sales"), _chosen("B?", "Ops"), _chosen("C?", "Sales")]
    assert answers_text(answers) == "Sales (2 questions)\nOps"


def test_a_help_line_names_the_question_it_helps():
    """Two help clicks are two questions: each line tells which one (field, else its wording)."""
    suggest = SUGGEST_OPTION[Language.FR]
    answers = [
        _chosen("A?", suggest, "clear_points"),
        _chosen("B?", "Sales"),
        _chosen("What  is\nmissing?", suggest),
    ]
    assert answers_text(answers) == f"{suggest}: clear_points\nSales\n{suggest}: What is missing?"


def test_a_help_line_names_the_question_when_open_questions_share_its_field():
    """Another open question on the field would read the same: the line gives the wording."""
    simpler = SIMPLER_OPTION[Language.EN]
    answers = [_chosen("Which slice first?", simpler, "slices")]
    assert answers_text(answers, shared={"slices"}) == f"{simpler}: Which slice first?"
    assert answers_text(answers) == f"{simpler}: slices"


def test_two_help_requests_on_one_field_keep_a_line_each():
    """Help on two questions of one field names each question, not the shared field twice."""
    suggest = SUGGEST_OPTION[Language.EN]
    answers = [
        _chosen("Which slice first?", suggest, "slices"),
        _chosen("Which slice next?", suggest, "slices"),
        _chosen("Who?", SIMPLER_OPTION[Language.EN], "users"),
    ]
    assert answers_text(answers) == (
        f"{suggest}: Which slice first?\n{suggest}: Which slice next?\n{SIMPLER_OPTION[Language.EN]}: users"
    )


def test_the_model_reads_each_answer_with_its_question():
    context = answers_context([
        _chosen("Who?", "Sales"),
        _chosen("Why?", SUGGEST_OPTION[Language.EN]),
        _chosen("When?", SIMPLER_OPTION[Language.FR]),
    ])
    assert "- Question: Who?\n  Answer: Sales" in context
    assert "candidate answers to choose from (the server prepares them) for:\n- Why?" in context
    assert "simpler wording (the server prepares it) of:\n- When?" in context
    assert not answers_context([])


def test_the_help_reply_tells_each_help_in_the_order_it_was_asked():
    suggest = (AnswerKind.SUGGEST, "Which goal?")
    simpler = (AnswerKind.SIMPLER, "Simply put: who?")
    pointer = "A few possible answers are below: pick one, or write your own."
    reworded = "Put more simply:\n\n- **Simply put: who?**"
    assert help_reply(Language.EN, [suggest, simpler]) == f"{pointer}\n\n{reworded}"
    assert help_reply(Language.EN, [simpler, suggest, suggest]) == f"{reworded}\n\n{pointer}"
