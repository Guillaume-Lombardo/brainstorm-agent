"""Fields an edit writes by hand are answered as a turn would answer them."""

from brainstorm_agent.core.enums import Stage
from brainstorm_agent.core.models import FactItem, StageState
from brainstorm_agent.core.partial_coverage import PartialCoverage
from brainstorm_agent.core.questions import OpenQuestionItem, QuestionHelp
from brainstorm_agent.core.stage_contracts import BacklogFields, BacklogItem, ProblemFields
from brainstorm_agent.services.stage_edits import StageEditService

FRAMING = Stage.STAGE_1_PROBLEM_FRAMING
MISSING = "Required field `users_actors` is still missing."


def _stage(users: list[str] | None, facts: list[FactItem] | None = None) -> StageState:
    return StageState(
        stage=FRAMING,
        extracted_fields=ProblemFields(users_actors=users),
        open_questions=[OpenQuestionItem(id="q-1", question="Who uses it?", field="users_actors")],
        uncertainties=[MISSING],
        facts=facts or [],
    )


def _settled(before: StageState, after: StageState) -> StageState:
    StageEditService.settle_edited_fields(before, after)
    return after


def test_a_placeholder_written_by_hand_answers_nothing_and_the_real_value_then_does() -> None:
    placeholder = _settled(_stage(None), _stage(["TBD"]))

    assert [q.id for q in placeholder.open_questions] == ["q-1"]
    assert placeholder.uncertainties == [MISSING]
    assert placeholder.facts == []

    real = _settled(placeholder, _stage(["Ops"]))

    assert real.open_questions == []
    assert real.uncertainties == []
    assert [(fact.field, fact.statement) for fact in real.facts] == [("users_actors", "users_actors: Ops")]


def test_a_fact_sent_with_another_value_than_the_one_written_gives_way() -> None:
    sent = [FactItem(statement="users_actors: Sales", field="users_actors")]

    after = _settled(_stage(None), _stage(["Ops"], sent))

    assert [(fact.field, fact.statement) for fact in after.facts] == [("users_actors", "users_actors: Ops")]


def test_a_fact_the_stage_held_while_the_field_had_no_value_gives_way() -> None:
    pending = [FactItem(statement="The users are yet to be determined.", field="users_actors")]

    after = _settled(_stage(["TBD"], pending), _stage(["Ops"], pending))

    assert [(fact.field, fact.statement) for fact in after.facts] == [("users_actors", "users_actors: Ops")]


def test_a_question_whose_field_only_its_help_knows_is_answered_by_the_edit() -> None:
    reworded = OpenQuestionItem(id="q-2", question="Who works with it?")
    help_given = QuestionHelp(
        question_id="q-2",
        asked="Who uses it?",
        question="Who works with it?",
        options=[],
        field="users_actors",
    )
    before = _stage(None)
    before.open_questions, before.question_help = [reworded], [help_given]
    after = _stage(["Ops"])
    after.open_questions, after.question_help = [reworded], [help_given]

    assert _settled(before, after).open_questions == []


def test_the_fact_on_a_whole_collection_follows_an_item_added_by_hand() -> None:
    backlog = Stage.STAGE_6_BACKLOG_SYNTHESIS
    plan = BacklogItem(id="s1", statement="Plan")
    first = _settled(
        StageState(stage=backlog),
        StageState(stage=backlog, extracted_fields=BacklogFields(mvp_user_stories=[plan])),
    )
    launch = BacklogItem(id="s2", statement="Launch")
    second = first.model_copy(
        update={"extracted_fields": BacklogFields(mvp_user_stories=[plan, launch])},
        deep=True,
    )

    [fact] = _settled(first, second).facts
    assert "statement: Plan" in fact.statement
    assert "statement: Launch" in fact.statement


def test_an_item_added_by_hand_to_a_collection_with_no_fact_is_stated() -> None:
    backlog = Stage.STAGE_6_BACKLOG_SYNTHESIS
    plan = BacklogItem(id="s1", statement="Plan")
    launch = BacklogItem(id="s2", statement="Launch")
    before = StageState(stage=backlog, extracted_fields=BacklogFields(mvp_user_stories=[plan]))
    after = StageState(stage=backlog, extracted_fields=BacklogFields(mvp_user_stories=[plan, launch]))

    [fact] = _settled(before, after).facts
    assert "statement: Plan" in fact.statement
    assert "statement: Launch" in fact.statement


def test_an_empty_collection_states_nothing() -> None:
    backlog = Stage.STAGE_6_BACKLOG_SYNTHESIS
    emptied = _settled(
        StageState(stage=backlog),
        StageState(stage=backlog, extracted_fields=BacklogFields(mvp_user_stories=[])),
    )
    cleared = _settled(emptied, StageState(stage=backlog))

    assert emptied.facts == []
    assert cleared.facts == []


def test_a_fact_sent_unbound_with_the_value_written_is_not_repeated() -> None:
    sent = [FactItem(statement="users_actors: Ops", field=None)]

    after = _settled(_stage(None), _stage(["Ops"], sent))

    assert [(fact.field, fact.statement) for fact in after.facts] == [("users_actors", "users_actors: Ops")]


def test_the_fact_of_a_typed_collection_reads_as_text() -> None:
    backlog = Stage.STAGE_6_BACKLOG_SYNTHESIS
    after = StageState(
        stage=backlog,
        extracted_fields=BacklogFields(mvp_user_stories=[BacklogItem(id="s1", statement="Plan")]),
    )

    _settled(StageState(stage=backlog), after)

    [fact] = after.facts
    assert fact.field == "mvp_user_stories"
    assert "statement: Plan" in fact.statement
    assert "id='s1'" not in fact.statement


def test_a_fact_on_a_field_written_back_to_a_placeholder_goes() -> None:
    sent = [
        FactItem(statement="users_actors: Ops", field="users_actors"),
        FactItem(statement="users_actors: Sales", field="users_actors"),
        FactItem(statement="Ops run the pilot", field="users_actors"),
    ]

    after = _settled(_stage(["Ops"]), _stage(["TBD"], sent))

    assert [fact.statement for fact in after.facts] == ["Ops run the pilot"]


def test_rewriting_a_partly_covered_value_answers_its_questions() -> None:
    before = StageState(
        stage=FRAMING,
        extracted_fields=ProblemFields(measurable_objectives=["Reduce quote time"]),
        partial_fields={"measurable_objectives": PartialCoverage(detail="No threshold.")},
        open_questions=[
            OpenQuestionItem(id="q-t", question="Which threshold?", field="measurable_objectives"),
            OpenQuestionItem(id="q-u", question="Who uses it?", field="users_actors"),
        ],
    )
    after = before.model_copy(deep=True)
    after.extracted_fields = ProblemFields(measurable_objectives=["Quotes in under 5 minutes"])

    settled = _settled(before, after)

    assert [q.id for q in settled.open_questions] == ["q-u"]
    assert settled.partial_fields == {}
