from __future__ import annotations

import pytest

from brainstorm_agent.core.answers import apply_help, chosen_answer, helped_question
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.gate_questions import (
    FIELD_QUESTIONS,
    RULE_QUESTIONS,
    field_question,
    gate_check,
    gate_id,
    gate_questions,
    gate_rule,
)
from brainstorm_agent.core.models import HelpKind, OpenQuestionItem, QuestionHelp, StageState
from brainstorm_agent.core.partial_coverage import PartialCoverage
from brainstorm_agent.core.quality_rules import STAGE_RULES
from brainstorm_agent.core.stage_contracts import STAGE_CONTRACTS
from brainstorm_agent.core.validation import validate_stage


def test_every_gated_field_and_rule_has_wording_in_each_language() -> None:
    fields = {name for contract in STAGE_CONTRACTS.values() for name in contract.required_fields}
    fields |= {name for rules in STAGE_RULES.values() for rule in rules for name in rule.required_fields}
    rules = {rule.id for rules in STAGE_RULES.values() for rule in rules} | {"contradictions"}
    assert fields <= FIELD_QUESTIONS.keys()
    assert rules <= RULE_QUESTIONS.keys()
    for wording in [*FIELD_QUESTIONS.values(), *RULE_QUESTIONS.values()]:
        assert set(wording.question) == set(Language)


@pytest.mark.parametrize("language", list(Language))
def test_field_question_offers_help_and_recommends_none(language: Language) -> None:
    question = field_question("measurable_objectives", language=language)
    assert question.field == "measurable_objectives"
    assert 2 <= len(question.options) <= 4
    # Help answers nothing: it is typed for clients, and never the recommended choice.
    assert question.recommended_option is None
    assert [item.kind for item in question.help_options] == [HelpKind.SUGGEST, HelpKind.SIMPLER]
    assert [item.option for item in question.help_options] == question.options
    assert question.why_it_matters
    assert "measurable_objectives" not in question.question


def test_gate_questions_follow_the_session_language() -> None:
    validation = validate_stage(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields={"problem_statement": "Les tournées sont planifiées à la main."},
        open_questions=[],
        partial_fields={"problem_statement": PartialCoverage(detail="Périmètre flou")},
        contradictions=["Livraison en 24 h ou en 48 h"],
    )
    questions = gate_questions(
        validation,
        language=Language.FR,
        partial_fields={"problem_statement": PartialCoverage(detail="Périmètre flou")},
        contradictions=["Livraison en 24 h ou en 48 h"],
        model_questions=[],
    )
    texts = " ".join(q.question for q in questions)
    assert "Please clarify" not in texts
    assert "Quel problème" in texts
    assert any("Livraison en 24 h ou en 48 h" in q.question for q in questions)
    partial = next(q for q in questions if q.field == "problem_statement")
    assert "Périmètre flou" in (partial.why_it_matters or "")
    assert all(q.id.startswith("gate:") and len(q.id) <= 36 for q in questions)
    assert all(2 <= len(q.options) <= 4 for q in questions)
    # A question offering help recommends nothing; the contradiction offers answers, one recommended.
    assert all(
        q.recommended_option is None if q.help_options else q.recommended_option in q.options
        for q in questions
    )


@pytest.mark.parametrize("language", list(Language))
def test_a_conflict_keeps_its_statements_and_choice_when_the_wording_changes(
    language: Language,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    statements = ["Ops pay; Sales pay", "Launch " * 400]
    validation = validate_stage(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields={},
        open_questions=[],
        contradictions=statements,
    )
    questions = gate_questions(
        validation,
        language=language,
        partial_fields={},
        contradictions=statements,
        model_questions=[],
    )
    (conflict,) = [q for q in questions if q.conflict is not None]
    assert conflict.question.endswith("…")
    assert conflict.conflict is not None
    assert conflict.conflict.statements == statements
    # A simpler version keeps the choices shown when help was requested, even after a translation changes.
    help_given = QuestionHelp(
        question_id=conflict.id,
        asked=conflict.question,
        question="Which is right?",
        options=conflict.options,
        recommended_option=conflict.recommended_option,
    )
    wording = RULE_QUESTIONS["contradictions"]
    monkeypatch.setitem(wording.options, language, ("One", "Two", "Later"))
    rebuilt = gate_questions(
        validation,
        language=language,
        partial_fields={},
        contradictions=statements,
        model_questions=[],
    )
    apply_help(rebuilt, [help_given])
    (conflict,) = [q for q in rebuilt if q.question == "Which is right?"]
    answer = chosen_answer(conflict, conflict.options[-1])
    assert answer.conflict_action == "defer"
    assert chosen_answer(conflict, conflict.options[0]).conflict_action == "settle"


def test_an_upgraded_conflict_keeps_the_choices_shown_by_help_after_reload() -> None:
    key = "gate:" + "d" * 31
    asked = "These statements conflict: Q1; Q3. Which one is correct?"
    options = ["La plus récente", "La plus ancienne", "Les deux, selon le contexte : je précise"]
    stage = StageState.model_validate({
        "stage": Stage.STAGE_1_PROBLEM_FRAMING,
        "contradictions": ["Q1", "Q3"],
        "open_questions": [{"id": key, "question": "Quel trimestre ?", "options": options}],
        "question_help": [
            {"question_id": key, "asked": asked, "question": "Quel trimestre ?", "options": options},
        ],
        "clarifications": [{"question_id": key, "question": asked, "answer": options[-1]}],
    })
    # The next read has only the simpler wording. The stored choice and deferral still hold.
    stage.question_help.clear()
    stage.clarifications.clear()
    reloaded = StageState.model_validate_json(stage.model_dump_json())
    assert reloaded.deferred_contradictions == ["Q1", "Q3"]
    assert chosen_answer(reloaded.open_questions[0], options[-1]).conflict_action == "defer"


def test_gate_skips_fields_the_model_already_asks_about() -> None:
    validation = validate_stage(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        extracted_fields={},
        open_questions=[],
    )
    asked = OpenQuestionItem(question="Who are the users?", field="users_actors")
    questions = gate_questions(
        validation,
        language=Language.EN,
        partial_fields={},
        contradictions=[],
        model_questions=[asked],
    )
    fields = [q.field for q in questions]
    assert "users_actors" not in fields
    assert "problem_statement" in fields
    assert len(fields) == len(set(fields))


def test_rule_question_is_skipped_when_its_field_is_already_missing() -> None:
    validation = validate_stage(
        stage=Stage.STAGE_0_PITCH,
        extracted_fields={},
        open_questions=[],
    )
    questions = gate_questions(
        validation,
        language=Language.EN,
        partial_fields={},
        contradictions=[],
        model_questions=[],
    )
    assert [q.field for q in questions].count("pitch_summary") == 1


def test_help_on_a_contradiction_does_not_follow_a_new_one() -> None:
    def questions(contradiction: str) -> list[OpenQuestionItem]:
        contradictions = [contradiction]
        validation = validate_stage(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            extracted_fields={"problem_statement": "Les tournées sont planifiées à la main."},
            open_questions=[],
            partial_fields={},
            contradictions=contradictions,
        )
        return gate_questions(
            validation,
            language=Language.FR,
            partial_fields={},
            contradictions=contradictions,
            model_questions=[],
        )

    def conflict(items: list[OpenQuestionItem]) -> OpenQuestionItem:
        return next(q for q in items if q.field is None and "contredisent" in q.question)

    access = questions("Accès gratuit ou payant")
    price = questions("Prix à 10 € ou à 20 €")
    help_given = QuestionHelp(
        asked=conflict(access).question,
        question="Lequel est vrai ?",
        options=["Gratuit", "Payant"],
        question_id=conflict(access).id,
    )
    # The same contradiction raised again is the same question.
    assert gate_check(conflict(access).id) == gate_check(conflict(questions("Accès gratuit ou payant")).id)
    assert helped_question(help_given, price) is None
    assert apply_help(price, [help_given]) == []
    assert "Prix" in conflict(price).question
    # A field question is the same question whatever the turn: its key does not change.
    field_keys = {gate_check(q.id) for q in access if q.field == "users_actors"}
    assert len(field_keys) == 1
    assert field_keys == {gate_check(q.id) for q in price if q.field == "users_actors"}


def test_help_on_a_rule_does_not_follow_it_once_what_fails_it_changes() -> None:
    def rule_key(
        objective: str,
        contradictions: list[str] | None = None,
        previous: dict[str, object] | None = None,
    ) -> str | None:
        fields = {
            "problem_statement": "Les tournées sont planifiées à la main.",
            "measurable_objectives": [objective],
        }
        validation = validate_stage(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            extracted_fields=fields,
            open_questions=[],
            partial_fields={},
            contradictions=contradictions or [],
        )
        questions = gate_questions(
            validation,
            language=Language.FR,
            partial_fields={},
            contradictions=contradictions or [],
            model_questions=[],
            checked_on={"fields": fields, "previous_fields": previous or {}},
        )
        rule = "contradictions" if contradictions else "measurable_objectives"
        wording = RULE_QUESTIONS[rule].question[Language.FR].split("{")[0]
        return gate_check(next(q.id for q in questions if q.question.startswith(wording)))

    tours = "Réduire le temps de préparation des tournées"
    assert rule_key(tours) == rule_key(tours)
    assert rule_key(tours) != rule_key("Améliorer le renouvellement des abonnements")
    # Statements differing only past the wording's cut still make another question.
    long = "x" * 2500
    assert rule_key(tours, [long + "a"]) != rule_key(tours, [long + "b"])
    # Some rules read earlier stages, such as the slices against the domain model.
    pitch: dict[str, object] = {"stage_0_pitch": {"pitch_summary": "Tours"}}
    assert rule_key(tours, previous=pitch) != rule_key(tours, previous={"stage_0_pitch": {}})


def test_every_check_has_its_own_rule_key() -> None:
    checks = {f"field:{name}" for name in FIELD_QUESTIONS} | RULE_QUESTIONS.keys() | {"proposal"}
    assert len({gate_rule(gate_id(check, "data")) for check in checks}) == len(checks)
    assert gate_rule(gate_id("contradictions", "a")) == gate_rule(gate_id("contradictions", "b"))
    assert gate_check(gate_id("contradictions", "a")) != gate_check(gate_id("contradictions", "b"))
    # Close failures of one rule never share a key: 16 bits of data did.
    keys = {gate_check(gate_id("contradictions", f"{n} or {n + 1} hours")) for n in range(2000)}
    assert len(keys) == 2000
    assert all(len(gate_id(check, "data")) == 36 for check in checks)


def test_duplicate_in_other_lists_is_asked_even_when_a_story_question_is_open() -> None:
    asked = OpenQuestionItem(question="Which users?", field="mvp_user_stories")
    validation = validate_stage(
        stage=Stage.STAGE_6_BACKLOG_SYNTHESIS,
        extracted_fields={"risk_spikes": [{"id": "a"}], "cross_cutting_work": [{"id": "a"}]},
        open_questions=[asked],
    )
    questions = gate_questions(
        validation,
        language=Language.EN,
        partial_fields={},
        contradictions=[],
        model_questions=[asked],
    )
    duplicate = next(q for q in questions if gate_rule(q.id) == gate_rule(gate_id("unique_backlog_ids")))
    assert duplicate.field is None
    assert "retract" in duplicate.question.lower()
    assert "distinct" in duplicate.question
