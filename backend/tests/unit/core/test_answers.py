from __future__ import annotations

import pytest
from pydantic import ValidationError

from brainstorm_agent.core.answers import (
    AnswerKind,
    ChosenAnswer,
    QuestionAnswer,
    answers_context,
    answers_text,
    apply_help,
    assign_help,
    clean_suggestions,
    help_reply,
    helped_question,
    match_answers,
    usable_help,
)
from brainstorm_agent.core.enums import Language, OpenQuestionStatus, Stage
from brainstorm_agent.core.gate_questions import (
    DEFAULT_OPTIONS,
    PROPOSAL_QUESTION,
    RULE_QUESTIONS,
    SIMPLER_OPTION,
    SUGGEST_OPTION,
    gate_check,
    gate_id,
)
from brainstorm_agent.core.models import ConflictQuestion, HelpKind, OpenQuestionItem, QuestionHelp


@pytest.mark.parametrize(
    ("option", "kind"),
    [
        (SUGGEST_OPTION[Language.FR], AnswerKind.SUGGEST),
        (f" {SUGGEST_OPTION[Language.EN]} ", AnswerKind.SUGGEST),
        (SIMPLER_OPTION[Language.FR], AnswerKind.SIMPLER),
        ("Sales teams", AnswerKind.VALUE),
    ],
)
def test_help_options_are_told_from_business_answers(option: str, kind: AnswerKind):
    assert AnswerKind.of(option) is kind


def test_default_options_only_ask_for_help():
    # A default never satisfies a gate: an option that looks like an answer would mislead.
    for options in DEFAULT_OPTIONS.values():
        assert {AnswerKind.of(option) for option in options} == {AnswerKind.SUGGEST, AnswerKind.SIMPLER}


PITCH = Stage.STAGE_0_PITCH


@pytest.mark.parametrize(
    "payload",
    [
        {"question_id": "q", "question": "Q?", "option": "A", "x": 1},
        # Spaces are no answer.
        {"question_id": "q", "question": "Q?", "option": "   "},
    ],
)
def test_a_client_answer_rejects_unknown_fields_and_blank_options(payload: dict[str, object]):
    with pytest.raises(ValidationError):
        QuestionAnswer.model_validate(payload)


def _answer(
    question_id: str,
    question: str,
    option: str,
    stage: Stage | None = None,
    field: str | None = None,
) -> QuestionAnswer:
    return QuestionAnswer(question_id=question_id, question=question, option=option, stage=stage, field=field)


def test_answers_find_their_question_by_id_then_by_wording():
    questions = [
        OpenQuestionItem(id="gate:2", question="Who uses it?", options=["Sales"], field="target_users"),
        OpenQuestionItem(id="q-1", question="Which goal?", options=["More leads"]),
    ]
    chosen = match_answers(
        [
            _answer("q-1", "Which goal?", "More leads"),
            # Gate ids change every turn: the wording finds the question again.
            _answer("gate:1", "Who uses it? ", "Sales", PITCH, "target_users"),
            _answer("gate:9", "Which budget?", "None", PITCH),
            _answer("gate:8", "Which deadline?", SUGGEST_OPTION[Language.EN], PITCH),
        ],
        questions,
        [],
        PITCH,
    )
    assert [(item.question_id, item.option, item.field) for item in chosen] == [
        ("q-1", "More leads", None),
        ("gate:2", "Sales", "target_users"),
    ]


def test_an_answer_without_its_stage_is_found_only_by_id():
    questions = [OpenQuestionItem(id="gate:2", question="Who uses it?", options=["Sales"])]
    # Without the stage, the same wording may come from another stage: it does not count.
    assert match_answers([_answer("gate:1", "Who uses it?", "Sales")], questions, [], PITCH) == []


def test_the_last_answer_to_a_question_wins():
    questions = [OpenQuestionItem(id="q-1", question="Which goal?", options=["A", "B"])]
    chosen = match_answers(
        [
            _answer("q-1", "Which goal?", "A", PITCH),
            _answer("q-2", "Other?", "B", PITCH),
            _answer("q-1", "Which goal?", "B", PITCH),
        ],
        questions,
        [],
        PITCH,
    )
    assert [(item.question_id, item.option) for item in chosen] == [("q-1", "B")]


def test_a_rewritten_question_keeps_the_wording_its_help_is_kept_under():
    questions = [OpenQuestionItem(id="gate:3", question="Simply put: who?")]
    help_items = [QuestionHelp(asked="Who uses it?", question="Simply put: who?", options=["A", "B"])]
    [chosen] = match_answers(
        [_answer("gate:3", "Simply put: who?", SIMPLER_OPTION[Language.EN])],
        questions,
        help_items,
        PITCH,
    )
    assert (chosen.question, chosen.asked) == ("Simply put: who?", "Who uses it?")


def test_an_answer_counts_only_with_an_offered_option_of_its_stage():
    questions = [OpenQuestionItem(id="q-1", question="Who uses it?", options=["Sales", "Support"])]
    chosen = match_answers(
        [
            _answer("q-1", "Who uses it?", "Sales", PITCH),
            # Neither a typed answer nor one kept from another stage reaches the model.
            _answer("q-2", "Where?", "Anyone"),
            _answer("q-1", "Who uses it?", "Support", Stage.STAGE_1_PROBLEM_FRAMING),
            _answer("q-1", "Who uses it?", SUGGEST_OPTION[Language.EN], Stage.STAGE_1_PROBLEM_FRAMING),
        ],
        questions,
        [],
        PITCH,
    )
    assert [item.option for item in chosen] == ["Sales"]
    assert match_answers([_answer("q-1", "Who uses it?", "Anyone")], questions, [], PITCH) == []


@pytest.mark.parametrize(
    "retired",
    [
        "Not decided yet: note it as an assumption to confirm",
        "Pas encore décidé : note-le comme hypothèse à confirmer",
    ],
)
def test_a_retired_option_saved_in_an_older_session_is_no_answer(retired: str):
    question = OpenQuestionItem.model_validate({
        "id": "gate:1",
        "question": "Who uses it?",
        "options": ["Sales", retired],
        "recommended_option": retired,
    })
    assert (question.options, question.recommended_option) == (["Sales"], None)
    assert match_answers([_answer("gate:1", "Who uses it?", retired, PITCH)], [question], [], PITCH) == []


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


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        (["A", " a  b ", "A", "", "C", "D", "E"], ["A", "a b", "C", "D"]),
        # A help option is never a candidate answer.
        (["A", SUGGEST_OPTION[Language.FR]], []),
        (["A", "A "], []),
    ],
)
def test_suggestions_are_distinct_and_bounded(options: list[str], expected: list[str]):
    assert clean_suggestions(options) == expected


def test_help_follows_its_question_reworded_for_the_same_field():
    given = QuestionHelp(asked="Who uses it?", question="Simply put: who?", options=["A", "B"], field="users")
    reworded = OpenQuestionItem(id="gate:4", question="Who are the users?", field="users")
    # Another question already carries the wording the help was given under.
    other = OpenQuestionItem(id="gate:5", question="Which goal?", field="goals")
    assert apply_help([reworded, other], [given]) == [given.model_copy(update={"question_id": "gate:4"})]
    assert (reworded.question, reworded.options) == ("Simply put: who?", ["A", "B"])
    assert other.options == []
    twice = [
        OpenQuestionItem(id="a", question="Who uses it?", field="users"),
        OpenQuestionItem(id="b", question="Who else?", field="users"),
    ]
    apply_help(twice, [given])
    # The help goes to the question it was given to, once.
    assert [item.question for item in twice] == ["Simply put: who?", "Who else?"]


def test_options_the_help_wrote_are_never_items_the_analysis_marked():
    given = QuestionHelp(
        asked="Who uses it?",
        question="Simply put: who?",
        options=["Add them all"],
        field="users",
    )
    marked = OpenQuestionItem(
        id="q-1",
        question="Who uses it?",
        field="users",
        options=["Ops", "Sales"],
        options_are_items=True,
    )
    apply_help([marked], [given])
    assert (marked.options, marked.options_are_items) == (["Add them all"], False)
    simpler = QuestionHelp(
        asked="Who uses it?",
        question="Simply put: who?",
        options=["Ops", "Sales "],
        field="users",
    )
    kept = OpenQuestionItem(
        id="q-1",
        question="Who uses it?",
        field="users",
        options=["Ops", "Sales"],
        options_are_items=True,
    )
    apply_help([kept], [simpler])
    # Reworded around the same options: they are still the items the analysis offered.
    assert kept.options_are_items


def test_help_given_to_a_rebuilt_question_keeps_its_help_typed():
    simpler = SIMPLER_OPTION[Language.EN]
    given = QuestionHelp(
        asked="Who uses it?",
        question="Who uses it?",
        options=["Sales", simpler],
        field="users",
    )
    rebuilt = OpenQuestionItem(id="gate:4", question="Who uses it?", field="users", options=["Yes", "No"])
    apply_help([rebuilt], [given])
    # The candidates replace the options: the help among them stays help, never an answer.
    assert rebuilt.options == ["Sales", simpler]
    assert [(item.kind, item.option) for item in rebuilt.help_options] == [(HelpKind.SIMPLER, simpler)]


def test_the_help_reply_tells_each_help_in_the_order_it_was_asked():
    suggest = (AnswerKind.SUGGEST, "Which goal?")
    simpler = (AnswerKind.SIMPLER, "Simply put: who?")
    pointer = "A few possible answers are below: pick one, or write your own."
    reworded = "Put more simply:\n\n- **Simply put: who?**"
    assert help_reply(Language.EN, [suggest, simpler]) == f"{pointer}\n\n{reworded}"
    assert help_reply(Language.EN, [simpler, suggest, suggest]) == f"{reworded}\n\n{pointer}"


def test_a_resolved_question_takes_no_answer():
    resolved = OpenQuestionItem(
        id="q-1",
        question="Who uses it?",
        options=["Sales"],
        status=OpenQuestionStatus.RESOLVED,
    )
    # Resolved from another tab, the question is still shown in this one.
    assert match_answers([_answer("q-1", "Who uses it?", "Sales", PITCH)], [resolved], [], PITCH) == []


def test_an_answer_carries_a_long_gate_question_back():
    # A contradiction question quotes every contradiction found, beyond a short message.
    question = "Which is right? " + "; ".join(f"Contradiction {n}: " + "x" * 120 for n in range(20))
    assert len(question) > 2000
    assert QuestionAnswer(question_id="gate:1", question=question, option="A").question == question


def test_the_wording_finds_a_question_again_only_when_one_has_it():
    rebuilt = OpenQuestionItem(id="q-7", question="Who uses it?", options=["Sales"])
    # Questions may get new ids each turn: a single question with the wording is the one.
    [found] = match_answers([_answer("q-1", "Who uses it?", "Sales", PITCH)], [rebuilt], [], PITCH)
    assert found.question_id == "q-7"
    twins = [OpenQuestionItem(id=f"gate:{n}", question="Which goal?", options=["Sales"]) for n in (3, 4)]
    # Two questions with the same wording: the click cannot tell which one it answered.
    assert match_answers([_answer("gate:1", "Which goal?", "Sales", PITCH)], twins, [], PITCH) == []


@pytest.fixture(params=list(Language))
def conflict(request: pytest.FixtureRequest) -> OpenQuestionItem:
    wording = RULE_QUESTIONS["contradictions"]
    options = list(wording.options[request.param])
    return OpenQuestionItem(
        id=gate_id("contradictions", "Q1 vs Q3"),
        question=wording.question[request.param].format(items="Q1 vs Q3"),
        options=options,
        conflict=ConflictQuestion(statements=["Q1 vs Q3"], defer_option=options[2]),
    )


def test_a_stale_click_on_a_copy_cannot_defer_the_conflict(conflict: OpenQuestionItem) -> None:
    click = _answer("q-copy", conflict.question, conflict.options[2], PITCH)
    assert match_answers([click], [conflict], [], PITCH) == []

    older = click.model_copy(update={"question_id": "gate:" + "a" * 31})
    [chosen] = match_answers([older], [conflict], [], PITCH)
    assert chosen.conflict_action == "defer"


def test_help_on_a_removed_copy_cannot_replace_the_conflict_choices(conflict: OpenQuestionItem) -> None:
    given = QuestionHelp(
        question_id="q-copy",
        asked=conflict.question,
        question="Which quarter?",
        options=["A", "B", "C"],
    )
    original = conflict.model_copy(deep=True)
    assert apply_help([conflict], [given]) == []
    assert conflict == original

    older = given.model_copy(update={"question_id": "gate:" + "a" * 31, "options": original.options})
    apply_help([conflict], [older])
    assert conflict.question == older.question


def test_a_shown_question_is_short_enough_to_be_answered():
    contradictions = "; ".join(f"Contradiction {n}: " + "x" * 1200 for n in range(20))
    question = OpenQuestionItem(
        id="gate:1",
        question=f"Which is right? {contradictions}",
        options=["y" * 30_000],
    )
    assert len(question.question) <= 2000
    assert question.question.endswith("…")
    QuestionAnswer(question_id=question.id, question=question.question, option=question.options[0])


def test_confirming_every_proposal_shown_before_another_one_came_confirms_nothing():
    wording = PROPOSAL_QUESTION.question[Language.EN]
    confirm = PROPOSAL_QUESTION.options[Language.EN][0]
    shown = OpenQuestionItem(id=gate_id("proposal", "users_actors"), question=wording, options=[confirm])
    # Another tab added a proposal since: the same wording now proposes more than was shown.
    now = OpenQuestionItem(
        id=gate_id("proposal", "constraints,users_actors"),
        question=wording,
        options=[confirm],
    )
    assert match_answers([_answer(shown.id, wording, confirm, PITCH)], [now], [], PITCH) == []
    again = OpenQuestionItem(id=gate_id("proposal", "users_actors"), question=wording, options=[confirm])
    [found] = match_answers([_answer(shown.id, wording, confirm, PITCH)], [again], [], PITCH)
    assert found.question_id == again.id


def test_confirming_every_proposal_never_reaches_another_question_worded_the_same():
    wording = PROPOSAL_QUESTION.question[Language.EN]
    confirm = PROPOSAL_QUESTION.options[Language.EN][0]
    shown = OpenQuestionItem(id=gate_id("proposal", "users_actors"), question=wording, options=[confirm])
    now = OpenQuestionItem(
        id=gate_id("proposal", "constraints,users_actors"),
        question=wording,
        options=[confirm],
    )
    # The analysis asked the same question: it is not the one the click confirmed either.
    asked = OpenQuestionItem(id="q-9", question=wording, options=[confirm])
    assert match_answers([_answer(shown.id, wording, confirm, PITCH)], [now, asked], [], PITCH) == []


def test_a_confirmation_shown_under_an_older_id_reaches_no_question_worded_the_same():
    wording = PROPOSAL_QUESTION.question[Language.EN]
    confirm = PROPOSAL_QUESTION.options[Language.EN][0]
    older = "gate:" + "a" * 31
    asked = OpenQuestionItem(id="q-9", question=wording, options=[confirm])
    assert match_answers([_answer(older, wording, confirm, PITCH)], [asked], [], PITCH) == []


def test_a_click_on_a_copy_of_the_proposal_question_answers_nothing():
    wording = PROPOSAL_QUESTION.question[Language.EN]
    confirm = PROPOSAL_QUESTION.options[Language.EN][0]
    copy = OpenQuestionItem(id="q-c", question="Can you confirm what was prepared?", options=[confirm])
    # The analysis once asked the proposal question itself; the user had it reworded.
    reworded = QuestionHelp(asked=wording, question=copy.question, options=[confirm], question_id="q-c")
    assert match_answers([_answer("q-c", copy.question, confirm, PITCH)], [copy], [reworded], PITCH) == []


def test_a_click_on_a_copy_of_the_reworded_proposal_question_answers_nothing():
    wording = PROPOSAL_QUESTION.question[Language.EN]
    confirm = PROPOSAL_QUESTION.options[Language.EN][0]
    real = OpenQuestionItem(id=gate_id("proposal", "users_actors"), question=wording, options=[confirm])
    copy = OpenQuestionItem(id="q-c", question="Are the proposals OK?", options=[confirm])
    # The user had the real question reworded; the analysis then asked it again as shown.
    reworded = QuestionHelp(asked=wording, question=copy.question, options=[confirm], question_id=real.id)
    assert (
        match_answers([_answer("q-c", copy.question, confirm, PITCH)], [real, copy], [reworded], PITCH) == []
    )


def test_the_wording_finds_a_question_again_only_for_the_same_field():
    other = OpenQuestionItem(id="q-7", question="Who decides?", options=["The CEO"], field="stakeholders")
    # Same wording, same option, another field: the click answered another question.
    assert (
        match_answers([_answer("q-1", "Who decides?", "The CEO", PITCH, "budget")], [other], [], PITCH) == []
    )
    [found] = match_answers(
        [_answer("q-1", "Who decides?", "The CEO", PITCH, "stakeholders")],
        [other],
        [],
        PITCH,
    )
    assert found.question_id == "q-7"


def test_a_wording_cut_to_its_limit_finds_no_other_question():
    def contradiction(last: str) -> OpenQuestionItem:
        # Only the end differs, beyond what is shown.
        text = "Which is right? " + "x" * 2500 + last
        return OpenQuestionItem(
            id=f"gate:{last}",
            question=text,
            options=["The first"],
            field="contradictions",
        )

    old, new = contradiction("old"), contradiction("new")
    assert old.question == new.question
    answer = _answer(old.id, old.question, "The first", PITCH, "contradictions")
    assert match_answers([answer], [new], [], PITCH) == []
    assert [item.question_id for item in match_answers([answer], [old], [], PITCH)] == [old.id]


def test_help_goes_only_to_the_question_of_its_field():
    first = OpenQuestionItem(id="q-1", question="Who decides?", options=["A"], field="stakeholders")
    second = OpenQuestionItem(id="q-2", question="Who decides?", options=["B"], field="budget")
    given = QuestionHelp(
        asked="Who decides?",
        question="Simply put: who pays?",
        options=["B"],
        field="budget",
    )
    assert [item.question_id for item in apply_help([first, second], [given])] == ["q-2"]
    assert [item.question for item in (first, second)] == ["Who decides?", "Simply put: who pays?"]


def test_help_is_kept_in_the_order_given():
    help_items = [
        QuestionHelp(asked=f"Q{n}?", question=f"Simply put: Q{n}?", options=["A"]) for n in (3, 1, 2)
    ]
    questions = [OpenQuestionItem(id=f"q-{n}", question=f"Q{n}?") for n in (1, 2, 3)]
    assert [item.asked for item in apply_help(questions, help_items)] == ["Q3?", "Q1?", "Q2?"]


def test_help_on_a_rule_never_goes_to_another_rule_of_the_same_field():
    cycle = OpenQuestionItem(id=gate_id("acyclic_dependencies"), question="Which cycle?", field="slices")
    given = QuestionHelp(
        asked="Which cycle?",
        question="Simply put?",
        options=["S1 first"],
        field="slices",
        question_id=cycle.id,
    )
    [kept] = apply_help([cycle], [given])
    assert kept.question_id == cycle.id
    # The cycle is fixed: the contract check, on the same field, must not take its help.
    contracts = OpenQuestionItem(id=gate_id("contract_ownership"), question="Who owns C1?", field="slices")
    assert apply_help([contracts], [kept]) == []
    assert (contracts.question, contracts.options) == ("Who owns C1?", [])
    # The same check raised again next turn, under a new id and another wording, keeps it.
    again = OpenQuestionItem(id=gate_id("acyclic_dependencies"), question="Which cycle now?", field="slices")
    assert [item.question_id for item in apply_help([contracts, again], [kept])] == [again.id]


def test_a_resolved_question_takes_no_help():
    resolved = OpenQuestionItem(
        id="q-1",
        question="Who decides?",
        field="budget",
        status=OpenQuestionStatus.RESOLVED,
    )
    open_one = OpenQuestionItem(id="q-2", question="Who decides?", field="budget")
    given = QuestionHelp(asked="Who decides?", question="Simply put?", options=["A"], field="budget")
    assert [item.question_id for item in apply_help([resolved, open_one], [given])] == ["q-2"]
    assert resolved.question == "Who decides?"


@pytest.mark.parametrize(
    ("kind", "question", "options", "usable"),
    [
        (AnswerKind.SUGGEST, "", ["Sales", "Support"], True),
        (AnswerKind.SUGGEST, "", ["Sales", " Sales "], False),
        (AnswerKind.SIMPLER, "Simply put?", [], True),
        (AnswerKind.SIMPLER, "  ", [], False),
        # The same question again, even spaced or cased otherwise, is no simpler question.
        (AnswerKind.SIMPLER, " who  USES it? ", [], False),
        (AnswerKind.SIMPLER, "Who decides it?", [], False),
    ],
)
def test_help_counts_only_when_it_gives_something(kind, question, options, usable):
    assert usable_help(kind, question, options, former=("Who uses it?", "Who decides it?")) is usable


def test_a_gate_question_saved_by_an_older_version_is_found_again():
    # Older gate ids were random: they name no check.
    legacy = "gate:" + "a" * 31
    assert gate_check(legacy) is None
    assert gate_check(gate_id("acyclic_dependencies")) is not None
    rebuilt = OpenQuestionItem(id=gate_id("acyclic_dependencies"), question="Which cycle?", field="slices")
    request = QuestionHelp(
        asked="Which cycle?",
        question="Which cycle?",
        options=[],
        field="slices",
        question_id=legacy,
    )
    assert helped_question(request, [rebuilt]) is rebuilt
    twin = OpenQuestionItem(id=gate_id("contract_ownership"), question="Which cycle?", field="slices")
    # Two rule questions with the wording: the old id cannot tell which one it was.
    assert helped_question(request, [rebuilt, twin]) is None


def test_help_given_to_a_question_is_not_taken_by_its_twin():
    first = OpenQuestionItem(id="q-1", question="Who decides?", field="budget")
    second = OpenQuestionItem(id="q-2", question="Who decides?", field="budget")
    older = QuestionHelp(
        asked="Who decides?",
        question="Who decides?",
        options=["A", "B"],
        field="budget",
        question_id="q-1",
    )
    newer = QuestionHelp(
        asked="Who decides?",
        question="Who decides?",
        options=["C", "D"],
        field="budget",
        question_id="q-2",
    )
    # The most recent help comes first, yet each keeps the question it was given to.
    assert [
        (item.options, question.id) for item, question in assign_help([first, second], [newer, older])
    ] == [
        (["C", "D"], "q-2"),
        (["A", "B"], "q-1"),
    ]


@pytest.mark.parametrize(
    "options",
    [
        ["Sales", "Not decided yet: note it as an assumption to confirm"],
        # Different only beyond what is shown.
        ["x" * 2500 + "a", "x" * 2500 + "b"],
    ],
)
def test_suggestions_count_as_they_are_shown(options: list[str]):
    assert clean_suggestions(options) == []


def test_a_saved_question_recommending_help_loads_with_typed_help_and_no_recommendation():
    suggest = SUGGEST_OPTION[Language.FR]
    question = OpenQuestionItem.model_validate({
        "id": "gate:1",
        "question": "Qui utilise le produit ?",
        "options": ["Ventes", suggest, SIMPLER_OPTION[Language.FR]],
        "recommended_option": suggest,
        # A client cannot impose help options: the server derives them from the options.
        "help_options": [],
    })
    assert question.recommended_option is None
    assert [(item.kind, item.option) for item in question.help_options] == [
        (HelpKind.SUGGEST, suggest),
        (HelpKind.SIMPLER, SIMPLER_OPTION[Language.FR]),
    ]
