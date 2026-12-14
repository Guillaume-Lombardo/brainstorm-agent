"""User wording and ratings take precedence over a provider's restatement."""

import pytest

from brainstorm_agent.core.answers import QuestionAnswer, match_answers
from brainstorm_agent.core.enums import Stage
from brainstorm_agent.core.models import AssistantAnalysis, FactItem, RiskItem, StageState
from brainstorm_agent.core.questions import OpenQuestionItem
from brainstorm_agent.core.stage_contracts import ProblemFields, RiskField, RiskFields
from tests.unit.graph.nodes.support import RISK, _user_patch
from tests.unit.graph.support import confirm_all, run_extract


def test_a_reworded_field_is_not_the_users_answer():
    question = OpenQuestionItem(id="q", question="How many clients?", field="problem_statement")
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, open_questions=[question])
    said = "I don't know how many clients yet."
    result = run_extract(
        _user_patch(
            extracted_fields=ProblemFields(problem_statement="Four accountants copy client totals."),
            resolved_question_ids=["q"],
        ),
        previous=previous,
        user_text=said,
    )
    assert [item.answer for item in result.clarifications] == [said]


def test_two_questions_about_the_same_field_never_inherit_the_same_extracted_summary():
    questions = [
        OpenQuestionItem(id="who", question="Who?", field="users_actors"),
        OpenQuestionItem(id="count", question="How many?", field="users_actors"),
    ]
    said = "Accountants. I don't know how many."
    result = run_extract(
        _user_patch(
            extracted_fields=ProblemFields(users_actors=["Accountants"]),
            resolved_question_ids=["who", "count"],
        ),
        previous=StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, open_questions=questions),
        user_text=said,
    )
    assert [item.answer for item in result.clarifications] == [said, said]


def test_unknown_in_a_mixed_turn_cannot_be_filled_or_closed_by_the_model():
    question = OpenQuestionItem(id="q", question="Who?", field="users_actors")
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, open_questions=[question])
    answers = match_answers([QuestionAnswer(question_id="q", unknown=True)], [question], [], previous.stage)
    result = run_extract(
        _user_patch(
            extracted_fields=ProblemFields(users_actors=["Guessed"], constraints=["Local only"]),
            resolved_question_ids=["q"],
            resolved_item_ids=["q"],
            facts=[FactItem(statement="users_actors: Guessed")],
        ),
        previous=previous,
        user_text="Local only",
        answers=answers,
    )
    assert result.extracted_fields == ProblemFields(constraints=["Local only"])
    assert result.facts == result.clarifications == []
    assert [q.id for q in result.open_questions] == ["q"]


@pytest.mark.parametrize(
    ("text", "impact", "probability", "mitigation"),
    [
        (
            "risk-1: impact low, probability medium, mitigation: Test the restore twice.",
            "low",
            "medium",
            "Test the restore twice.",
        ),
        (
            "risk-1 : impact faible, probabilité moyenne, atténuation : Restaurer deux copies.",
            "faible",
            "moyenne",
            "Restaurer deux copies.",
        ),
        (
            "risk-1 is a technical risk with low impact and medium probability. Data loss. Mitigation: Test the restore twice.",
            "low",
            "medium",
            "Test the restore twice.",
        ),
    ],
)
def test_explicit_ratings_and_mitigations_override_rewrites_in_both_risk_lists(
    text,
    impact,
    probability,
    mitigation,
):
    result = run_extract(
        AssistantAnalysis(
            stage=Stage.STAGE_5_RISK_STORMING,
            summary="",
            assistant_message="",
            risks=[RiskItem.model_validate(RISK)],
            extracted_fields=RiskFields(
                risks_by_category=[
                    RiskField.model_validate({
                        **RISK,
                        "impact": impact,
                        "probability": probability,
                        "mitigation": mitigation,
                    }),
                ],
            ),
        ),
        user_text=text,
    )
    assert isinstance(result.extracted_fields, RiskFields)
    for risk in [*result.risks, *(result.extracted_fields.risks_by_category or [])]:
        assert (risk.impact, risk.probability, risk.mitigation) == (impact, probability, mitigation)


def test_an_unrelated_turn_cannot_silently_rerate_a_stored_risk():
    stage = Stage.STAGE_5_RISK_STORMING
    saved = RiskField.model_validate(RISK)
    changed = saved.model_copy(update={"probability": "medium", "impact": "low", "mitigation": "Monitor"})
    result = run_extract(
        AssistantAnalysis(
            stage=stage,
            summary="",
            assistant_message="",
            extracted_fields=RiskFields(risks_by_category=[changed]),
        ),
        previous=StageState(stage=stage, extracted_fields=RiskFields(risks_by_category=[saved])),
        user_text="The audit is next week.",
    )
    assert result.extracted_fields == RiskFields(risks_by_category=[saved])


def test_unknown_does_not_confirm_a_proposal_in_a_mixed_turn():
    question, previous = confirm_all()
    answers = match_answers(
        [QuestionAnswer(question_id=question.id, unknown=True)],
        [question],
        [],
        previous.stage,
    )
    result = run_extract(
        _user_patch(
            extracted_fields=ProblemFields(users_actors=["Guessed"], constraints=["Local only"]),
            confirmed_fields=["users_actors"],
            resolved_question_ids=[question.id],
        ),
        previous=previous,
        answers=answers,
        user_text="Local only",
    )
    assert result.extracted_fields == ProblemFields(users_actors=["Sales", "Ops"], constraints=["Local only"])
    assert [entry.field for entry in result.partial_fields] == ["users_actors"]


def test_unknown_register_keeps_invented_risks_out_of_both_sections():
    question = OpenQuestionItem(id="q", question="Risks?", field="risks_by_category")
    previous = StageState(stage=Stage.STAGE_5_RISK_STORMING, open_questions=[question])
    answers = match_answers([QuestionAnswer(question_id="q", unknown=True)], [question], [], previous.stage)
    result = run_extract(
        AssistantAnalysis(
            stage=previous.stage,
            summary="",
            assistant_message="",
            risks=[RiskItem.model_validate(RISK)],
            extracted_fields=RiskFields(risks_by_category=[RiskField.model_validate(RISK)]),
        ),
        previous=previous,
        user_text="The pilot is in March.",
        answers=answers,
    )
    assert result.risks == []
    assert result.extracted_fields == RiskFields()


@pytest.mark.parametrize("confirm", [True, False])
def test_unrelated_text_does_not_settle_unknown_vague_objective(confirm):
    question = OpenQuestionItem(id="goal", question="How much?", field="measurable_objectives", unknown=True)
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[question],
        extracted_fields=ProblemFields(measurable_objectives=["Faster"]),
    )
    result = run_extract(
        _user_patch(
            extracted_fields=ProblemFields(constraints=["SSO"]),
            confirmed_fields=["measurable_objectives"] if confirm else [],
            resolved_question_ids=["goal"],
        ),
        previous=previous,
        user_text="constraints: SSO",
    )
    assert result.clarifications == []
    assert [q.id for q in result.open_questions] == ["goal"]


@pytest.mark.parametrize(
    "text",
    [
        "Staff. We cannot run offline.",
        "Staff. offline? No.",
        "Staff. Run offline. Not at all.",
        "Staff. Never\nrun offline.",
    ],
)
def test_excerpt_cannot_drop_a_negation(text):
    questions = [
        OpenQuestionItem(id="a", question="Who?", field="users_actors"),
        OpenQuestionItem(id="b", question="Constraints?", field="constraints"),
    ]
    previous = StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, open_questions=questions)
    result = run_extract(
        _user_patch(
            extracted_fields=ProblemFields(users_actors=["Staff"], constraints=["offline"]),
            resolved_question_ids=["a", "b"],
        ),
        previous=previous,
        user_text=text,
    )
    assert result.clarifications[-1].answer in {text, text.removeprefix("Staff. ")}


@pytest.mark.parametrize(
    "text",
    [
        "Modifier la mitigation de risk-1 par Chiffrer les disques",
        "Pour risk-1, la mitigation devient Chiffrer les disques",
        "risk-1: the mitigation is now Chiffrer les disques",
    ],
)
def test_one_revision_is_shared_between_both_risk_lists(text):
    stage = Stage.STAGE_5_RISK_STORMING
    saved = RiskFields(risks_by_category=[RiskField.model_validate(RISK)])
    result = run_extract(
        AssistantAnalysis(
            stage=stage,
            summary="",
            assistant_message="",
            risks=[RiskItem.model_validate({**RISK, "mitigation": "Chiffrer les disques"})],
            extracted_fields=saved,
        ),
        previous=StageState(stage=stage, extracted_fields=saved),
        user_text=text,
    )
    assert isinstance(result.extracted_fields, RiskFields)
    assert [
        risk.mitigation for risk in [*result.risks, *(result.extracted_fields.risks_by_category or [])]
    ] == [RISK["mitigation"]] * 2
    (question,) = result.open_questions
    assert question.risk_choice
    assert question.risk_choice.candidates == ["Chiffrer les disques"]
    activated = run_extract(
        AssistantAnalysis(stage=stage, summary="", assistant_message=""),
        previous=StageState(
            stage=stage,
            extracted_fields=result.extracted_fields,
            risks=result.risks,
            open_questions=result.open_questions,
        ),
        answers=match_answers(
            [QuestionAnswer(question_id=question.id, question=question.question, option=question.options[1])],
            [question],
            [],
            stage,
        ),
    )
    assert isinstance(activated.extracted_fields, RiskFields)
    assert [
        r.mitigation for r in [*activated.risks, *(activated.extracted_fields.risks_by_category or [])]
    ] == ["Chiffrer les disques"] * 2
    assert not activated.open_questions


def test_model_cannot_confirm_empty_unknown_field():
    question = OpenQuestionItem(id="who", question="Who?", field="users_actors", unknown=True)
    result = run_extract(
        _user_patch(
            extracted_fields=ProblemFields(constraints=["SSO"]),
            confirmed_fields=["users_actors"],
            resolved_question_ids=["who"],
        ),
        previous=StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING, open_questions=[question]),
        user_text="constraints: SSO",
    )
    assert [q.id for q in result.open_questions] == ["who"]


def test_negated_rerating_is_not_a_commit_even_when_the_provider_changes_the_register():
    stage = Stage.STAGE_5_RISK_STORMING
    saved = RiskField.model_validate(RISK)
    changed = saved.model_copy(update={"probability": "high"})
    result = run_extract(
        AssistantAnalysis(
            stage=stage,
            summary="",
            assistant_message="",
            extracted_fields=RiskFields(risks_by_category=[changed]),
        ),
        previous=StageState(stage=stage, extracted_fields=RiskFields(risks_by_category=[saved])),
        user_text="risk-1: probability high? No, keep it as it is.",
    )
    assert result.extracted_fields == RiskFields(risks_by_category=[saved])
    assert any(q.blocking and "risk-1" in q.question for q in result.open_questions)
