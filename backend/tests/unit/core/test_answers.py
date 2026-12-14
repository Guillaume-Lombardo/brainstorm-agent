from __future__ import annotations

import pytest
from pydantic import ValidationError

from brainstorm_agent.core.answers import (
    AnswerKind,
    QuestionAnswer,
    clean_suggestions,
    match_answers,
    usable_help,
)
from brainstorm_agent.core.enums import Language, OpenQuestionStatus, Stage
from brainstorm_agent.core.gate_questions import gate_id
from brainstorm_agent.core.gate_wording import DEFAULT_OPTIONS, PROPOSAL_QUESTION, RULE_QUESTIONS
from brainstorm_agent.core.question_help import apply_help
from brainstorm_agent.core.questions import (
    SIMPLER_OPTION,
    SUGGEST_OPTION,
    ConflictQuestion,
    OpenQuestionItem,
    QuestionHelp,
)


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


@pytest.mark.parametrize(
    "payload",
    [
        {"unknown": "true"},
        {"unknown": 1},
        {"unknown": False},
        {"unknown": True, "option": "Sales", "question": "Who?"},
        {"option": "Sales"},
    ],
)
def test_unknown_is_an_explicit_alternative_to_an_offered_option(payload):
    with pytest.raises(ValidationError):
        QuestionAnswer.model_validate({"question_id": "q", **payload})


def test_unknown_matches_only_the_current_question_and_the_last_choice_wins():
    question = OpenQuestionItem(id="q", question="Who?", options=["Sales"])
    unknown = QuestionAnswer(question_id="q", unknown=True)
    choice = _answer("q", "Who?", "Sales")
    assert match_answers([unknown], [], [], PITCH) == []
    assert match_answers([choice, unknown], [question], [], PITCH)[0].kind is AnswerKind.UNKNOWN
    assert match_answers([unknown, choice], [question], [], PITCH)[0].kind is AnswerKind.VALUE


def test_queued_unknown_follows_only_the_same_gate_check_on_its_stage():
    check = "field:pitch_summary"
    question = OpenQuestionItem(id=gate_id(check), question="What is it?", field="pitch_summary")
    answer = QuestionAnswer(
        question_id=gate_id(check),
        stage=PITCH,
        unknown=True,
        question="What is it?",
        field="pitch_summary",
    )
    minimal = QuestionAnswer(question_id=answer.question_id, stage=PITCH, unknown=True)
    for queued in (answer, minimal):
        [chosen] = match_answers([queued], [question], [], PITCH)
        assert chosen.question_id == question.id
        assert chosen.kind is AnswerKind.UNKNOWN

    for change in (
        {"stage": None},
        {"stage": Stage.STAGE_1_PROBLEM_FRAMING},
        {"question": "What changed?"},
        {"field": "clear_points"},
        {"question_id": gate_id(check, "changed")},
        {"question_id": "gate:" + "a" * 31},
        {"question_id": "copy"},
    ):
        assert match_answers([answer.model_copy(update=change)], [question], [], PITCH) == []
    twin = question.model_copy(update={"id": gate_id(check)})
    assert match_answers([answer], [question, twin], [], PITCH) == []


def test_a_queued_option_cannot_answer_a_changed_gate_with_unchanged_wording():
    question = OpenQuestionItem(id=gate_id("rule", "new"), question="Which goal?", options=["Sales"])
    answer = _answer(gate_id("rule", "old"), question.question, "Sales", PITCH)
    assert match_answers([answer], [question], [], PITCH) == []
