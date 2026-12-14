from __future__ import annotations

import asyncio
from typing import Any

import pytest

from brainstorm_agent.core.answers import QuestionAnswer
from brainstorm_agent.core.application import StagePatch
from brainstorm_agent.core.enums import Language, LLMMode, Stage
from brainstorm_agent.core.gate_wording import PROPOSAL_QUESTION
from brainstorm_agent.core.models import AssistantAnalysis, FactItem, RiskAnalysis, RiskItem
from brainstorm_agent.core.partial_coverage import PartialField
from brainstorm_agent.core.questions import (
    OpenQuestionItem,
    RiskAttribute,
    RiskEdit,
    RiskEvidence,
    RiskGap,
    RiskRef,
)
from brainstorm_agent.core.stage_contracts import STAGE_CONTRACTS, STAGE_MODELS
from brainstorm_agent.persistence.session import (
    create_all,
    create_engine_from_settings,
    create_session_factory,
)
from brainstorm_agent.services.llm_client import FakeBrainstormLLM
from brainstorm_agent.services.markdown import format_field_value
from brainstorm_agent.services.prompt_loader import PromptLoader
from brainstorm_agent.services.session_service import SessionService
from brainstorm_agent.settings import Settings


def _complete_fields(stage: Stage) -> dict[str, Any]:
    """Return fields that pass the coded gate of a stage.

    Args:
        stage (Stage): Stage to complete.

    Returns:
        dict[str, Any]: Stage fields.
    """
    fields = {}
    contract = STAGE_CONTRACTS[stage]
    for name in contract.required_fields:
        fields[name] = ["Confirmed answer"] if name in contract.list_fields else "Confirmed answer"
    if stage is Stage.STAGE_0_PITCH:
        fields["pitch_summary"] = "A tool to export monthly reports"
    if stage is Stage.STAGE_1_PROBLEM_FRAMING:
        fields["measurable_objectives"] = ["Reduce delay by 20 percent"]
    if stage is Stage.STAGE_3_EVENT_STORMING:
        fields = {"event_storming_relevant": False, "not_relevant_reason": "No domain event workflow"}
    if stage is Stage.STAGE_5_RISK_STORMING:
        fields = {
            "risks_by_category": [
                {
                    "id": f"risk-{i}",
                    "category": "technical" if i % 2 else "business",
                    "description": "Data loss",
                    "impact": "high",
                    "probability": "low",
                    "mitigation": "Backup",
                    "action": "Restore drill",
                }
                for i in range(3)
            ],
        }
    if stage is Stage.STAGE_6_BACKLOG_SYNTHESIS:
        fields = {
            name: [
                {
                    "id": name,
                    "statement": "Deliver validated scope",
                    "objective": "Reduce delay",
                    "definition_of_done": "Delay measured",
                    "link": "risk-0",
                    "capability": "Confirmed answer",
                },
            ]
            for name in contract.required_fields
        }
    if stage is Stage.STAGE_7_DELIVERY_SLICING:
        fields = {
            "slices": [
                {
                    "id": "slice-0",
                    "goal": "Walking skeleton and report export",
                    "backlog_item_ids": ["mvp_user_stories", "risk_spikes", "cross_cutting_work"],
                    "integration_scenarios": [
                        {"ears": "WHEN export requested THE SYSTEM SHALL return reports"},
                    ],
                },
            ],
        }
    return fields


def test_every_stage_accumulates_multiple_free_form_turns(tmp_path):
    settings = Settings(llm_mode=LLMMode.FAKE, database_url=f"sqlite+pysqlite:///{tmp_path / 'loop.db'}")
    engine = create_engine_from_settings(settings)
    create_all(engine)
    fake = FakeBrainstormLLM(prompt_loader=PromptLoader())
    with create_session_factory(engine)() as db:
        service = SessionService(db_session=db, settings=settings, llm=fake)
        session_id = service.create_session().session_id
        for stage in Stage.ordered():
            fields = _complete_fields(stage)
            first_name = next(iter(fields))
            initial_fields = {first_name: fields.pop(first_name)}
            if stage is Stage.STAGE_0_PITCH:
                initial_fields = {"pitch_summary": "Monthly report exporter"}
                fields = {
                    "pitch_summary": "A tool to export monthly reports",
                    "clear_points": ["Report export"],
                    "ambiguities": ["Which report formats are needed"],
                    "missing_information": ["How many teams will use it"],
                }
            if stage is Stage.STAGE_5_RISK_STORMING:
                risk_list = initial_fields["risks_by_category"]
                assert isinstance(risk_list, list)
                initial_fields = {"risks_by_category": risk_list[:1]}
                fields = {
                    "risks_by_category": [
                        {
                            "id": f"risk-{i}",
                            "category": "technical" if i % 2 else "business",
                            "description": "Data loss",
                            "impact": "high",
                            "probability": "low",
                            "mitigation": "Backup",
                            "action": "Restore drill",
                        }
                        for i in range(1, 3)
                    ],
                }
            fake.scripted_responses.extend([
                AssistantAnalysis(
                    stage=stage,
                    summary="Premier détail",
                    assistant_message="Précisez",
                    facts=[FactItem(id="stable", statement="Confirmed")],
                    extracted_fields=STAGE_MODELS[stage].model_validate(initial_fields),
                ),
                AssistantAnalysis(
                    stage=stage,
                    summary="Étape documentée",
                    assistant_message="Merci",
                    extracted_fields=STAGE_MODELS[stage].model_validate(fields),
                ),
            ])
            first = service.process_user_message(session_id=session_id, content="Voici mon contexte initial")
            if stage is not Stage.STAGE_7_DELIVERY_SLICING:
                assert not first.stage_clear_enough
            second = service.process_user_message(
                session_id=session_id,
                content="Voici les réponses aux questions",
            )
            assert second.stage_clear_enough
            assert second.facts[0].id == "stable"
            assert (
                service.sessions
                .to_state(service.sessions.require(session_id))
                .stage_states[stage]
                .extracted_fields.model_dump(exclude_none=True)
            )
        assert len(service.list_documents(session_id)) == 16
        assert len(service.list_messages(session_id)) == 33


def test_opened_stages_wait_for_the_user_before_moving_on(tmp_path):
    settings = Settings(llm_mode=LLMMode.FAKE, database_url=f"sqlite+pysqlite:///{tmp_path / 'open.db'}")
    engine = create_engine_from_settings(settings)
    create_all(engine)
    fake = FakeBrainstormLLM(prompt_loader=PromptLoader())

    def script(stage: Stage, fields: dict[str, Any]) -> None:
        fake.scripted_responses.append(
            AssistantAnalysis(
                stage=stage,
                summary="Étape préparée",
                assistant_message="Voici ce que je propose",
                extracted_fields=STAGE_MODELS[stage].model_validate(fields),
            ),
        )

    with create_session_factory(engine)() as db:
        service = SessionService(db_session=db, settings=settings, llm=fake)
        session_id = service.create_session().session_id
        script(Stage.STAGE_0_PITCH, _complete_fields(Stage.STAGE_0_PITCH))
        service.process_user_message(session_id=session_id, content="Voici mon projet pour les équipes")
        for stage in Stage.ordered()[1:]:
            # Even a complete proposal, built on the earlier stages alone, stays a proposal.
            script(stage, _complete_fields(stage))
            opening = asyncio.run(service.aopen_stage(session_id=session_id))
            assert opening.processed_stage is stage
            assert opening.current_stage is stage
            assert not opening.stage_clear_enough
            assert PROPOSAL_QUESTION.question[Language.FR] in {q.question for q in opening.open_questions}
            # The typed confirmation is applied by the server: no analysis is scripted for it.
            answer = service.process_user_message(
                session_id=session_id,
                content=PROPOSAL_QUESTION.options[Language.FR][0],
            )
            assert answer.stage_clear_enough
        assert [turn.role for turn in service.list_messages(session_id)[3:5]] == ["assistant", "user"]


def test_vague_pitch_blocks_until_clarification_and_logs_answer(tmp_path):

    settings = Settings(llm_mode=LLMMode.FAKE, database_url=f"sqlite+pysqlite:///{tmp_path / 'vague.db'}")
    engine = create_engine_from_settings(settings)
    create_all(engine)
    fake = FakeBrainstormLLM(prompt_loader=PromptLoader())
    fake.scripted_responses.append(
        AssistantAnalysis(
            summary="Vague",
            assistant_message="Who uses this?",
            extracted_fields=STAGE_MODELS[Stage.STAGE_0_PITCH].model_validate({
                "pitch_summary": "app",
                "clear_points": ["Reports"],
                "ambiguities": ["Users"],
                "missing_information": ["Frequency"],
            }),
            open_questions=[OpenQuestionItem(id="q1", question="Who uses this?")],
        ),
    )
    with create_session_factory(engine)() as db:
        service = SessionService(db_session=db, settings=settings, llm=fake)
        session_id = service.create_session().session_id
        first = service.process_user_message(session_id=session_id, content="An app")
        assert not first.stage_clear_enough
        question_id = first.open_questions[0].id
        fake.scripted_responses.append(
            AssistantAnalysis(
                summary="Clarified",
                assistant_message="Thanks",
                extracted_fields=STAGE_MODELS[Stage.STAGE_0_PITCH].model_validate({
                    "pitch_summary": "Accountants export monthly tax reports for clients",
                }),
                resolved_question_ids=[question_id],
            ),
        )
        second = service.process_user_message(
            session_id=session_id,
            content="Accountants export monthly tax reports for clients",
        )
        assert second.stage_clear_enough
        assert second.next_stage is Stage.STAGE_1_PROBLEM_FRAMING
        assert "### Clarifications" in second.step_markdown
        assert "- Q: Who uses this? / A: Accountants" in second.step_markdown
        assert "checks passed" in second.step_markdown
        assert len(service.list_documents(session_id)) == 2
        state = service.sessions.to_state(service.sessions.require(session_id))
        assert state.stage_states[Stage.STAGE_0_PITCH].clarifications[0].question_id == question_id


@pytest.mark.parametrize(
    ("vague", "clarified"),
    [
        ("We want to make something better", "Nurses flag missing handoff notes before the next shift."),
        (
            "Nous voulons améliorer quelque chose",
            "Les infirmiers signalent les transmissions manquantes avant la relève.",
        ),
    ],
)
def test_pitch_gap_blocks_until_the_audience_and_outcome_are_known(tmp_path, vague: str, clarified: str):
    settings = Settings(llm_mode=LLMMode.FAKE, database_url=f"sqlite+pysqlite:///{tmp_path / 'pitch.db'}")
    engine = create_engine_from_settings(settings)
    create_all(engine)
    with create_session_factory(engine)() as db:
        service = SessionService(
            db_session=db,
            settings=settings,
            llm=FakeBrainstormLLM(prompt_loader=PromptLoader()),
        )
        session_id = service.create_session().session_id
        first = service.process_user_message(session_id=session_id, content=f"pitch: {vague}")
        assert not first.stage_clear_enough
        assert [q.field for q in first.open_questions] == ["pitch_summary"]
        stored = service.sessions.to_state(service.sessions.require(session_id)).stage_states[
            Stage.STAGE_0_PITCH
        ]
        assert stored.partial_fields["pitch_summary"].detail
        second = service.process_user_message(session_id=session_id, content=f"pitch: {clarified}")
        assert second.next_stage is Stage.STAGE_1_PROBLEM_FRAMING


@pytest.mark.parametrize(
    "request_text",
    [PROPOSAL_QUESTION.question[Language.EN], "Can you give me an example?"],
)
def test_help_and_copied_questions_never_pad_a_short_pitch(tmp_path, request_text: str):
    settings = Settings(llm_mode=LLMMode.FAKE, database_url=f"sqlite+pysqlite:///{tmp_path / 'pitch.db'}")
    engine = create_engine_from_settings(settings)
    create_all(engine)
    fake = FakeBrainstormLLM(prompt_loader=PromptLoader())
    fake.scripted_responses.append(
        AssistantAnalysis(
            summary="",
            assistant_message="",
            extracted_fields=STAGE_MODELS[Stage.STAGE_0_PITCH].model_validate({
                "pitch_summary": "An app for small business owners",
            }),
        ),
    )
    with create_session_factory(engine)() as db:
        service = SessionService(db_session=db, settings=settings, llm=fake)
        session_id = service.create_session().session_id
        for text in ("An app", request_text, "yes"):
            result = service.process_user_message(session_id=session_id, content=text)
            assert not result.stage_clear_enough


def test_pitch_choice_counts_on_the_following_turn(tmp_path):
    settings = Settings(llm_mode=LLMMode.FAKE, database_url=f"sqlite+pysqlite:///{tmp_path / 'pitch.db'}")
    engine = create_engine_from_settings(settings)
    create_all(engine)
    fake = FakeBrainstormLLM(prompt_loader=PromptLoader())
    option = "for accountants"
    fake.scripted_responses.append(
        AssistantAnalysis(
            summary="",
            assistant_message="",
            extracted_fields=STAGE_MODELS[Stage.STAGE_0_PITCH].model_validate({"pitch_summary": "An app"}),
            open_questions=[
                OpenQuestionItem(question="Who uses it?", field="pitch_summary", options=[option]),
            ],
        ),
    )
    with create_session_factory(engine)() as db:
        service = SessionService(db_session=db, settings=settings, llm=fake)
        session_id = service.create_session().session_id
        first = service.process_user_message(session_id=session_id, content="An app")
        question = next(q for q in first.open_questions if option in q.options)
        choice = QuestionAnswer(
            question_id=question.id,
            question=question.question,
            option=option,
            field=question.field,
        )
        second = service.process_user_message(session_id=session_id, content="", answers=[choice])
        assert not second.stage_clear_enough
        assert service.process_user_message(session_id=session_id, content="exporting").stage_clear_enough


def test_an_unknown_gate_answer_stays_open_until_the_user_answers(tmp_path):
    settings = Settings(llm_mode=LLMMode.FAKE, database_url=f"sqlite+pysqlite:///{tmp_path / 'unknown.db'}")
    engine = create_engine_from_settings(settings)
    create_all(engine)
    fake = FakeBrainstormLLM(prompt_loader=PromptLoader())
    fake.scripted_responses.append(AssistantAnalysis(summary="", assistant_message=""))
    with create_session_factory(engine)() as db:
        service = SessionService(db_session=db, settings=settings, llm=fake)
        session_id = service.create_session().session_id
        first = service.process_user_message(session_id=session_id, content="An app")
        question = next(q for q in first.open_questions if q.field == "pitch_summary")
        assert question.id.startswith("gate:")
        unknown = QuestionAnswer(question_id=question.id, unknown=True)
        second = service.process_user_message(session_id=session_id, content="", answers=[unknown])
        assert not second.stage_clear_enough
        assert second.open_questions[0].unknown
        assert second.open_questions[0].blocking
        assert not second.facts
        assert "I don't know yet" in second.step_markdown
        assert second.assistant_message.count(question.question) == 1
        edited = service.edits.edit_stage(
            session_id,
            Stage.STAGE_0_PITCH,
            StagePatch(fields={"clear_points": ["App"]}),
        )
        assert edited.stage_states[Stage.STAGE_0_PITCH].open_questions[0].unknown
        final = service.process_user_message(
            session_id=session_id,
            content="pitch: Nurses flag missing handoff notes before the next shift.",
        )
        assert final.next_stage is Stage.STAGE_1_PROBLEM_FRAMING
        assert not final.open_questions


def test_saved_risk_document_keeps_explicit_ratings_and_measures(tmp_path):
    settings = Settings(llm_mode=LLMMode.FAKE, database_url=f"sqlite+pysqlite:///{tmp_path / 'risks.db'}")
    engine = create_engine_from_settings(settings)
    create_all(engine)
    stage = Stage.STAGE_5_RISK_STORMING
    fields = _complete_fields(stage)
    risks = fields["risks_by_category"][:1]
    original = RiskItem.model_validate(risks[0])
    risks[0].update(
        impact="medium",
        probability="3%",
        mitigation="Encrypt, verify and archive.",
        action="Test twice.",
    )
    patch = AssistantAnalysis(
        stage=stage,
        summary="Data loss",
        assistant_message="",
        extracted_fields=STAGE_MODELS[stage].model_validate({"risks_by_category": risks}),
        risks=[original],
        facts=[FactItem(statement=f"risks_by_category: {format_field_value(risks)}")],
    )
    fake = FakeBrainstormLLM(prompt_loader=PromptLoader(), scripted_responses=[patch])
    with create_session_factory(engine)() as db:
        service = SessionService(db_session=db, settings=settings, llm=fake)
        session_id = service.create_session().session_id
        state = service.sessions.to_state(service.sessions.require(session_id))
        state.current_stage = stage
        service.sessions.save_state(session_id, state)
        db.commit()
        service.process_user_message(
            session_id=session_id,
            content="risk-0: medium impact and 3% probability. Mitigation: Encrypt, verify and archive. Action: Test twice.",
        )
        stored = service.sessions.to_state(service.sessions.require(session_id)).stage_states[stage]
        assert stored.risks[0].probability == "3%"
        assert "Encrypt, verify and archive." in stored.latest_markdown
        assert "Test twice." in stored.latest_markdown
        assert "Backup" not in stored.latest_markdown
        assert "Restore drill" not in stored.latest_markdown


def test_risk_change_requires_the_stored_choice_after_reload(tmp_path):
    settings = Settings(llm_mode=LLMMode.FAKE, database_url=f"sqlite+pysqlite:///{tmp_path / 'choice.db'}")
    engine = create_engine_from_settings(settings)
    create_all(engine)
    stage = Stage.STAGE_5_RISK_STORMING
    risks = _complete_fields(stage)["risks_by_category"]
    fake = FakeBrainstormLLM(prompt_loader=PromptLoader())
    for batch in (risks[:2], risks[2:]):
        fake.scripted_responses.append(
            RiskAnalysis(
                stage=stage,
                summary="Data loss",
                assistant_message="",
                extracted_fields=STAGE_MODELS[stage].model_validate({"risks_by_category": batch}),
                risks=[RiskItem.model_validate(item) for item in batch],
                risk_edits=[]
                if len(batch) == 2
                else [RiskEdit(risk_id="risk-0", attribute=RiskAttribute.PROBABILITY, value="medium")],
                facts=[FactItem(statement="risk-0 probability is low", field="risks_by_category")]
                if len(batch) == 2
                else [],
            ),
        )
    with create_session_factory(engine)() as db:
        service = SessionService(db_session=db, settings=settings, llm=fake)
        session_id = service.create_session().session_id
        state = service.sessions.to_state(service.sessions.require(session_id))
        state.current_stage = stage
        service.sessions.save_state(session_id, state)
        db.commit()
        service.process_user_message(session_id=session_id, content="First two risks")
        turn = service.process_user_message(
            session_id=session_id,
            content="Third risk. Make risk-0 probability medium.",
        )
        assert not turn.stage_clear_enough
        q = next(item for item in turn.open_questions if item.risk_choice)
        unknown = service.process_user_message(
            session_id=session_id,
            content="",
            answers=[QuestionAnswer(question_id=q.id, unknown=True)],
        )
        assert any(item.id == q.id and item.unknown for item in unknown.open_questions)
    with create_session_factory(engine)() as db:
        service = SessionService(db_session=db, settings=settings, llm=fake)
        fake.scripted_responses.append(
            AssistantAnalysis(
                stage=stage,
                summary="",
                assistant_message="",
                resolved_item_ids=[q.id, "risk-0"],
                resolved_question_ids=[q.id],
            ),
        )
        blocked = service.process_user_message(session_id=session_id, content="No other risks.")
        assert not blocked.stage_clear_enough
        assert any(item.id == q.id for item in blocked.open_questions)
        answer = QuestionAnswer(question_id=q.id, question=q.question, option=q.options[1])
        done = service.process_user_message(session_id=session_id, content="", answers=[answer])
        assert done.stage_clear_enough
        stored = service.sessions.to_state(service.sessions.require(session_id)).stage_states[stage]
        assert stored.risks[0].probability == "medium"
        assert stored.extracted_fields.model_dump()["risks_by_category"][0]["probability"] == "medium"
        assert "medium" in stored.latest_markdown
        assert "risk-0 probability is low" not in stored.latest_markdown
        assert any("medium" in f.statement for f in stored.facts)


def test_followup_completes_an_existing_risk_by_id_without_rewriting_it(tmp_path):
    settings = Settings(llm_mode=LLMMode.FAKE, database_url=f"sqlite+pysqlite:///{tmp_path / 'missing.db'}")
    engine = create_engine_from_settings(settings)
    create_all(engine)
    stage = Stage.STAGE_5_RISK_STORMING
    risks = _complete_fields(stage)["risks_by_category"]
    risks[0]["mitigation"] = ""
    first = AssistantAnalysis(
        stage=stage,
        summary="Risk register",
        assistant_message="",
        extracted_fields=STAGE_MODELS[stage].model_validate({"risks_by_category": risks}),
        risks=[RiskItem.model_validate(item) for item in risks],
        facts=[FactItem(statement=f"risks_by_category: {format_field_value(risks)}")],
    )
    second = RiskAnalysis(
        stage=stage,
        summary="Protection",
        assistant_message="",
        risk_edits=[
            RiskEdit(risk_id="risk-0", attribute=RiskAttribute.MITIGATION, value="Encrypt backups daily."),
        ],
    )
    fake = FakeBrainstormLLM(prompt_loader=PromptLoader(), scripted_responses=[first, second])
    with create_session_factory(engine)() as db:
        service = SessionService(db_session=db, settings=settings, llm=fake)
        session_id = service.create_session().session_id
        state = service.sessions.to_state(service.sessions.require(session_id))
        state.current_stage = stage
        service.sessions.save_state(session_id, state)
        db.commit()
        start = service.process_user_message(
            session_id=session_id,
            content="Three risks, I need to check risk-0 mitigation.",
        )
        assert not start.stage_clear_enough
        done = service.process_user_message(
            session_id=session_id,
            content="risk-0 mitigation: Encrypt backups daily.",
        )
        assert not done.stage_clear_enough
        q = next(q for q in done.open_questions if q.risk_choice)
        answer = QuestionAnswer(question_id=q.id, question=q.question, option=q.options[1])
        done = service.process_user_message(session_id=session_id, content="", answers=[answer])
        assert done.stage_clear_enough
        stored = service.sessions.to_state(service.sessions.require(session_id)).stage_states[stage]
        assert stored.risks[0].mitigation == "Encrypt backups daily."
        assert (
            stored.extracted_fields.model_dump()["risks_by_category"][0]["mitigation"]
            == "Encrypt backups daily."
        )
        assert any("Encrypt backups daily." in f.statement for f in stored.facts)


def test_scoped_gaps_survive_reload_and_only_the_selected_gap_closes(tmp_path):
    settings = Settings(llm_mode=LLMMode.FAKE, database_url=f"sqlite+pysqlite:///{tmp_path / 'gaps.db'}")
    engine = create_engine_from_settings(settings)
    create_all(engine)
    stage = Stage.STAGE_5_RISK_STORMING
    key = "risks_by_category"
    gaps = [RiskGap(risk_id=f"risk-{i}", attribute=RiskAttribute.IMPACT, reason="Owner?") for i in range(2)]
    fact = FactItem(
        statement="The high impact reflects total downtime.",
        field=key,
        risk_ref=RiskEvidence(risk_id="risk-0", attribute=RiskAttribute.IMPACT, value="high"),
    )
    fake = FakeBrainstormLLM(
        prompt_loader=PromptLoader(),
        scripted_responses=[
            AssistantAnalysis(
                stage=stage,
                summary="",
                assistant_message="",
                facts=[fact],
                extracted_fields=STAGE_MODELS[stage].model_validate(_complete_fields(stage)),
                open_questions=[OpenQuestionItem(question="Who owns risk-2?", field=key, blocking=False)],
                partial_fields=[PartialField(field=key, detail="Confirm suppliers", risk_gaps=gaps)],
            ),
        ],
    )
    with create_session_factory(engine)() as db:
        service = SessionService(db_session=db, settings=settings, llm=fake)
        session_id = service.create_session().session_id
        state = service.sessions.to_state(service.sessions.require(session_id))
        state.current_stage = stage
        service.sessions.save_state(session_id, state)
        db.commit()
        turn = service.process_user_message(session_id=session_id, content="Review all three risks")
        assert not turn.stage_clear_enough
    with create_session_factory(engine)() as db:
        service = SessionService(db_session=db, settings=settings, llm=fake)
        for suffix, remaining in [
            ("risk-1 · impact · Owner?", [gaps[0]]),
            ("Confirm suppliers", [gaps[0]]),
            ("risk-0 · impact · Owner?", []),
        ]:
            q = next(
                q
                for q in turn.open_questions
                if q.field == key and any(o.endswith(suffix) for o in q.options)
            )
            option = next(o for o in q.options if o.endswith(suffix))
            turn = service.process_user_message(
                session_id=session_id,
                content="",
                answers=[QuestionAnswer(question_id=q.id, question=q.question, option=option)],
            )
            stored = service.sessions.to_state(service.sessions.require(session_id)).stage_states[stage]
            assert fact in stored.facts
            if remaining:
                assert stored.partial_fields[key].risk_gaps == remaining
                assert not turn.stage_clear_enough
        assert turn.stage_clear_enough


def test_manual_risk_edit_only_settles_explicitly_targeted_questions(tmp_path):
    settings = Settings(llm_mode=LLMMode.FAKE, database_url=f"sqlite+pysqlite:///{tmp_path / 'refs.db'}")
    engine = create_engine_from_settings(settings)
    create_all(engine)
    stage = Stage.STAGE_5_RISK_STORMING
    key = "risks_by_category"
    fields = _complete_fields(stage)
    targeted = OpenQuestionItem(
        field=key,
        question="Which impact?",
        risk_ref=RiskRef(risk_id="risk-0", attribute=RiskAttribute.IMPACT),
    )
    owner = OpenQuestionItem(field=key, question="Who owns risk-1?")
    fake = FakeBrainstormLLM(
        prompt_loader=PromptLoader(),
        scripted_responses=[
            AssistantAnalysis(
                stage=stage,
                summary="",
                assistant_message="",
                extracted_fields=STAGE_MODELS[stage].model_validate(fields),
                open_questions=[targeted, owner],
                partial_fields=[
                    PartialField(
                        field=key,
                        risk_gaps=[
                            RiskGap(risk_id="risk-0", attribute=RiskAttribute.IMPACT, reason="Check impact"),
                        ],
                    ),
                ],
            ),
        ],
    )
    with create_session_factory(engine)() as db:
        service = SessionService(db_session=db, settings=settings, llm=fake)
        session_id = service.create_session().session_id
        state = service.sessions.to_state(service.sessions.require(session_id))
        state.current_stage = stage
        service.sessions.save_state(session_id, state)
        db.commit()
        service.process_user_message(session_id=session_id, content="Review all three risks")
    with create_session_factory(engine)() as db:
        service = SessionService(db_session=db, settings=settings, llm=fake)
        previous = service.sessions.to_state(service.sessions.require(session_id)).stage_states[stage]
        owner_id = next(q.id for q in previous.open_questions if q.question == owner.question)
        assert any(q.risk_ref == targeted.risk_ref for q in previous.open_questions)
        fields[key][0]["impact"] = "medium"
        edited = service.edits.edit_stage(session_id, stage, StagePatch(fields=fields))
        stored = edited.stage_states[stage]
        assert key not in stored.partial_fields
        assert [q.id for q in stored.open_questions if q.blocking] == [owner_id]
        assert not stored.stage_is_clear_enough
