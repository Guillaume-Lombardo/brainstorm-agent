from __future__ import annotations

import asyncio
import logging
from contextlib import contextmanager
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError
from sqlalchemy import event, select

from brainstorm_agent.core.answers import AnswerKind, QuestionAnswer
from brainstorm_agent.core.application import (
    TURN_LOCKED_MESSAGE,
    CoverageUpdated,
    DocumentUpdated,
    StageChanged,
    TurnCompleted,
    TurnError,
    TurnEvent,
    TurnStarted,
)
from brainstorm_agent.core.enums import ConflictReason, Language, LLMMode, MessageRole, Stage
from brainstorm_agent.core.gate_wording import PROPOSAL_QUESTION
from brainstorm_agent.core.language import session_language
from brainstorm_agent.core.models import (
    INVALIDATED,
    AssistantAnalysis,
    PendingHumanReview,
    SectionComment,
    StageState,
)
from brainstorm_agent.core.questions import OpenQuestionItem, QuestionPriority
from brainstorm_agent.exceptions import ConflictError, LLMResponseError, LockAcquisitionError
from brainstorm_agent.persistence.models import TransitionDecisionRecord
from brainstorm_agent.persistence.session import (
    create_all,
    create_engine_from_settings,
    create_session_factory,
)
from brainstorm_agent.services.llm_client import FakeBrainstormLLM
from brainstorm_agent.services.prompt_loader import PromptLoader
from brainstorm_agent.services.session_service import SessionService
from brainstorm_agent.services.session_turns import SessionTurns
from brainstorm_agent.settings import Settings

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

    from pytest_mock import MockerFixture


def _shown_review(service: SessionService, session_id: str) -> PendingHumanReview:
    """Read the pending review as the interface shows it, for a decision on it.

    Args:
        service (SessionService): Session service.
        session_id (str): Session identifier.

    Returns:
        PendingHumanReview: The review a decision must name.
    """
    pending = service.get_session(session_id).pending_human_review
    assert pending is not None
    return pending


def _build_settings(tmp_path: Path) -> Settings:
    return Settings(
        database_url=f"sqlite+pysqlite:///{tmp_path / 'service.db'}",
        llm_mode=LLMMode.FAKE,
        redis_url="redis://localhost:6399/0",
    )


def test_list_sessions_query_count_is_independent_of_page_size(tmp_path: Path) -> None:
    settings = _build_settings(tmp_path)
    engine = create_engine_from_settings(settings)
    create_all(engine)

    with create_session_factory(engine)() as db_session:
        service = SessionService(db_session=db_session, settings=settings)
        expected = {}
        for index in range(5):
            session_id = service.create_session(title=f"Project {index}").session_id
            service.process_user_message(
                session_id=session_id,
                content="pitch: Project framing service.",
            )
            overview = service.get_session(session_id)
            assert overview.open_questions
            assert overview.document_versions == {Stage.STAGE_0_PITCH.value: 1}
            # A list does not read the documents of each session.
            expected[session_id] = overview.model_copy(update={"document_versions": {}})

        query_count = 0

        def count_query(*_args: object) -> None:
            nonlocal query_count
            query_count += 1

        event.listen(engine, "before_cursor_execute", count_query)
        try:
            first = service.list_sessions(offset=0, limit=1, include_archived=False)
            first_count = query_count
            query_count = 0
            full = service.list_sessions(offset=0, limit=5, include_archived=False)
        finally:
            event.remove(engine, "before_cursor_execute", count_query)

        assert first.total == full.total == len(full.items) == 5
        assert first.items == full.items[:1]
        assert all(item == expected[item.session_id] for item in full.items)
        assert query_count == first_count == 3


def test_session_service_persists_versions_and_resolves_open_questions(tmp_path: Path) -> None:
    settings = _build_settings(tmp_path)
    engine = create_engine_from_settings(settings)
    create_all(engine)
    session_factory = create_session_factory(engine)

    with session_factory() as db_session:
        service = SessionService(db_session=db_session, settings=settings)
        session = service.create_session()

        first_output = service.process_user_message(
            session_id=session.session_id,
            content="pitch: A tool to structure project brainstorming for product teams.\nclear: Staged framing\nambiguities: Audience to confirm\nmissing: Adoption target",
        )
        assert first_output.current_stage is Stage.STAGE_1_PROBLEM_FRAMING

        blocked_output = service.process_user_message(
            session_id=session.session_id,
            content="problem: Discovery is inconsistent across teams.",
        )
        assert blocked_output.current_stage is Stage.STAGE_1_PROBLEM_FRAMING
        assert blocked_output.stage_clear_enough is False
        assert blocked_output.open_questions

        clear_output = service.process_user_message(
            session_id=session.session_id,
            content=(
                "problem: Discovery is inconsistent across teams.\n"
                "users: Product managers; founders\n"
                "objectives: reduce ambiguity by 20 percent; scope in 2 days\n"
                "constraints: must stay model-agnostic; keep Markdown artifacts\n"
                "non_goals: building a general assistant\n"
                "hypotheses: teams want structured guidance\n"
                "initial_risks: low adoption; incomplete inputs\n"
                "5w1h: who product teams; what project framing; why reduce ambiguity; how staged workflow"
            ),
        )
        assert clear_output.current_stage is Stage.STAGE_2_USER_STORY_MAPPING
        assert clear_output.next_stage is Stage.STAGE_2_USER_STORY_MAPPING

        documents = service.list_documents(session.session_id)
        stage_1_documents = [item for item in documents if item.stage is Stage.STAGE_1_PROBLEM_FRAMING]
        assert len(stage_1_documents) == 2
        assert stage_1_documents[-1].version == 2
        assert service.get_session(session.session_id).open_questions == []


def test_chat_keeps_every_message_while_the_model_window_stays_bounded(tmp_path: Path) -> None:
    settings = _build_settings(tmp_path)
    settings.llm_context_turns = 2
    engine = create_engine_from_settings(settings)
    create_all(engine)

    with create_session_factory(engine)() as db_session:
        service = SessionService(db_session=db_session, settings=settings)
        session_id = service.create_session().session_id
        sent = ["pitch: Un outil pour les équipes.", *[f"ok {turn}" for turn in range(6)]]
        outputs = [service.process_user_message(session_id=session_id, content=item) for item in sent]

        stored = [item.content for item in service.list_messages(session_id) if item.role is MessageRole.USER]
        assert stored == sent
        assert len(service.sessions.to_state(service.require_owned(session_id)).transcript) == 8
        # Three neutral answers fit in the stored window: the questions keep the session language.
        assert outputs[3].open_questions[0].question.startswith("Quel")


def test_session_service_requires_human_review_when_enabled(tmp_path: Path) -> None:
    settings = _build_settings(tmp_path)
    settings.require_human_validation_for_transitions = True
    engine = create_engine_from_settings(settings)
    create_all(engine)
    session_factory = create_session_factory(engine)

    with session_factory() as db_session:
        service = SessionService(db_session=db_session, settings=settings)
        session = service.create_session()

        first_output = service.process_user_message(
            session_id=session.session_id,
            content="pitch: A tool to structure project brainstorming for product teams.\nclear: Staged framing\nambiguities: Audience to confirm\nmissing: Adoption target",
        )
        assert first_output.requires_human_review is True
        assert first_output.current_stage is Stage.STAGE_0_PITCH
        assert first_output.pending_review is not None

        approved = service.review_pending_transition(
            session_id=session.session_id,
            approved=True,
            note="Approved for progression.",
            expected_stage=_shown_review(service, session.session_id).from_stage,
            expected_requested_at=_shown_review(service, session.session_id).requested_at,
        )
        assert approved.current_stage is Stage.STAGE_1_PROBLEM_FRAMING
        assert approved.pending_human_review is None
        assert service.list_human_reviews(session.session_id)[0].decision.value == "approved"


def test_session_service_reject_review_keeps_stage_and_clears_pending_review(tmp_path: Path) -> None:
    settings = _build_settings(tmp_path)
    settings.require_human_validation_for_transitions = True
    engine = create_engine_from_settings(settings)
    create_all(engine)
    session_factory = create_session_factory(engine)

    with session_factory() as db_session:
        service = SessionService(db_session=db_session, settings=settings)
        session = service.create_session()

        first_output = service.process_user_message(
            session_id=session.session_id,
            content="pitch: A tool to structure project brainstorming for product teams.\nclear: Staged framing\nambiguities: Audience to confirm\nmissing: Adoption target",
        )
        assert first_output.pending_review is not None

        rejected = service.review_pending_transition(
            session_id=session.session_id,
            approved=False,
            note="More review is needed before transition.",
            expected_stage=_shown_review(service, session.session_id).from_stage,
            expected_requested_at=_shown_review(service, session.session_id).requested_at,
        )
        assert rejected.current_stage is Stage.STAGE_0_PITCH
        assert rejected.pending_human_review is None
        assert service.list_human_reviews(session.session_id)[0].decision.value == "rejected"


def test_session_service_blocks_new_message_while_review_is_pending(tmp_path: Path) -> None:
    settings = _build_settings(tmp_path)
    settings.require_human_validation_for_transitions = True
    engine = create_engine_from_settings(settings)
    create_all(engine)
    session_factory = create_session_factory(engine)

    with session_factory() as db_session:
        service = SessionService(db_session=db_session, settings=settings)
        session = service.create_session()

        service.process_user_message(
            session_id=session.session_id,
            content="pitch: A tool to structure project brainstorming for product teams.\nclear: Staged framing\nambiguities: Audience to confirm\nmissing: Adoption target",
        )

        with pytest.raises(ConflictError) as exc_info:
            service.process_user_message(
                session_id=session.session_id,
                content="Trying to continue before human review.",
            )
        assert "human review is pending" in str(exc_info.value)


def test_failed_analysis_does_not_persist_partial_turn(tmp_path: Path, mocker) -> None:
    settings = _build_settings(tmp_path)
    engine = create_engine_from_settings(settings)
    create_all(engine)
    with create_session_factory(engine)() as db:
        service = SessionService(db_session=db, settings=settings)
        session_id = service.create_session().session_id
        mocker.patch.object(
            service.llm,
            "analyze",
            side_effect=LLMResponseError(stage=Stage.STAGE_0_PITCH.value),
        )
        with pytest.raises(LLMResponseError):
            service.process_user_message(session_id=session_id, content="A free form answer")
        db.commit()
        assert len(service.list_messages(session_id)) == 1
        assert service.list_documents(session_id) == []
        assert service.get_session(session_id).current_stage is Stage.STAGE_0_PITCH


def test_turn_usage_survives_session_reload(tmp_path: Path) -> None:
    settings = _build_settings(tmp_path)
    engine = create_engine_from_settings(settings)
    create_all(engine)
    factory = create_session_factory(engine)
    fake = FakeBrainstormLLM(
        prompt_loader=PromptLoader(),
        scripted_responses=[
            AssistantAnalysis(
                summary="Partial",
                assistant_message="Who?",
                prompt_tokens=21,
                completion_tokens=8,
            ),
        ],
    )
    with factory() as db:
        service = SessionService(db_session=db, settings=settings, llm=fake)
        session_id = service.create_session().session_id
        output = service.process_user_message(session_id=session_id, content="Here is my idea")
        assert output.prompt_tokens == 21
    with factory() as db:
        turns = SessionService(db_session=db, settings=settings).list_messages(session_id)
        assert turns[-1].prompt_tokens == 21
        assert turns[-1].completion_tokens == 8


def test_reworded_question_keeps_id_in_persistence(tmp_path: Path) -> None:
    settings = _build_settings(tmp_path)
    engine = create_engine_from_settings(settings)
    create_all(engine)
    fake = FakeBrainstormLLM(
        prompt_loader=PromptLoader(),
        scripted_responses=[
            AssistantAnalysis(
                summary="Partial",
                assistant_message="Who?",
                open_questions=[OpenQuestionItem(id="q1", question="Who?")],
            ),
            AssistantAnalysis(
                summary="Partial",
                assistant_message="Which teams?",
                open_questions=[OpenQuestionItem(id="q1", question="Which teams?")],
            ),
        ],
    )
    with create_session_factory(engine)() as db:
        service = SessionService(db_session=db, settings=settings, llm=fake)
        session_id = service.create_session().session_id
        first = service.process_user_message(session_id=session_id, content="A project")
        question_id = first.open_questions[0].id
        fake.scripted_responses[0].open_questions[0].id = question_id
        service.process_user_message(session_id=session_id, content="Please clarify your question")
        questions = service.get_session(session_id).open_questions
        question = next(q for q in questions if q.id == question_id)
        assert question.question == "Which teams?"


def test_provider_question_ids_cannot_collide_between_sessions(tmp_path: Path) -> None:
    settings = _build_settings(tmp_path)
    engine = create_engine_from_settings(settings)
    create_all(engine)
    fake = FakeBrainstormLLM(
        prompt_loader=PromptLoader(),
        scripted_responses=[
            AssistantAnalysis(
                summary="Partial",
                assistant_message="Who?",
                open_questions=[OpenQuestionItem(id="q1", question="Who?")],
            )
            for _ in range(2)
        ],
    )
    with create_session_factory(engine)() as db:
        service = SessionService(db_session=db, settings=settings, llm=fake)
        ids = []
        for _ in range(2):
            session_id = service.create_session().session_id
            output = service.process_user_message(session_id=session_id, content="A project")
            ids.append(output.open_questions[0].id)
            assert service.get_session(session_id).open_questions[0].id == ids[-1]
        assert ids[0] != ids[1]
        assert all(len(item) == 36 for item in ids)


def test_budget_keeps_all_questions_and_metadata_in_overview(tmp_path: Path) -> None:
    settings = _build_settings(tmp_path)
    engine = create_engine_from_settings(settings)
    create_all(engine)
    fake = FakeBrainstormLLM(
        prompt_loader=PromptLoader(),
        scripted_responses=[
            AssistantAnalysis(
                summary="Questions",
                assistant_message="Please clarify",
                open_questions=[
                    OpenQuestionItem(
                        id=f"q{i}",
                        question=f"Security question {i}?",
                        priority=QuestionPriority.SECURITY,
                        options=["Restrict", "Allow"],
                        recommended_option="Restrict",
                        why_it_matters="Protect user data",
                    )
                    for i in range(5)
                ],
            ),
        ],
    )
    with create_session_factory(engine)() as db:
        service = SessionService(db_session=db, settings=settings, llm=fake)
        session_id = service.create_session().session_id
        output = service.process_user_message(session_id=session_id, content="A project")
        assert len(output.open_questions) == 3
        assert not output.stage_clear_enough
        sql_questions = service.open_questions.list_open(session_id)
        assert len(sql_questions) > 3
    with create_session_factory(engine)() as db:
        service = SessionService(db_session=db, settings=settings, llm=fake)
        questions = service.get_session(session_id).open_questions
        provider_questions = [q for q in questions if q.question.startswith("Security question")]
        assert len(provider_questions) == 5
        assert all(
            q.priority == "security/compliance"
            and q.options == ["Restrict", "Allow"]
            and q.recommended_option == "Restrict"
            and q.why_it_matters == "Protect user data"
            for q in provider_questions
        )


def _llm_failure(cause: Exception) -> LLMResponseError:
    error = LLMResponseError(stage="stage_0_pitch", message="Invalid structured output.")
    error.__cause__ = cause
    return error


def _validation_error(value: str) -> ValidationError:
    try:
        AssistantAnalysis.model_validate({"stage": value})
    except ValidationError as exc:
        return exc
    raise AssertionError


@pytest.mark.parametrize(
    ("cause", "expected"),
    [
        (ValueError("Response truncated or refused"), "Response truncated or refused"),
        (_validation_error("SECRET-USER-CONTENT"), "ValidationError"),
    ],
)
def test_stream_turn_logs_the_failure_it_hides_from_the_client(
    tmp_path: Path,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    cause: Exception,
    expected: str,
) -> None:
    settings = _build_settings(tmp_path)
    engine = create_engine_from_settings(settings)
    create_all(engine)
    mocker.patch.object(FakeBrainstormLLM, "analyze", side_effect=_llm_failure(cause))
    # Alembic's `fileConfig` disables loggers created before a migration test ran.
    mocker.patch.object(logging.getLogger(SessionTurns.__module__), "disabled", new=False)
    caplog.set_level(logging.ERROR)

    async def consume(service: SessionService, session_id: str) -> list[str]:
        return [event.type async for event in service.stream_turn(session_id, "hello")]

    with create_session_factory(engine)() as db_session:
        service = SessionService(db_session=db_session, settings=settings)
        session_id = service.create_session().session_id
        events = asyncio.run(consume(service, session_id))

    assert events == ["turn.started", "analysis.status", "error"]
    failure = next(record for record in caplog.records if "turn_failed" in record.getMessage())
    assert session_id in failure.getMessage()
    assert "LLMResponseError" in failure.getMessage()
    assert expected in failure.getMessage()
    # Model output may quote the user: it never reaches the logs.
    assert "SECRET-USER-CONTENT" not in caplog.text


def test_stream_turn_tells_a_busy_session_apart_from_a_failure(
    tmp_path: Path,
    mocker: MockerFixture,
) -> None:
    settings = _build_settings(tmp_path)
    engine = create_engine_from_settings(settings)
    create_all(engine)

    async def last_event(service: SessionService, session_id: str) -> object:
        return [event async for event in service.stream_turn(session_id, "hello")][-1]

    with create_session_factory(engine)() as db_session:
        service = SessionService(db_session=db_session, settings=settings)
        session_id = service.create_session().session_id
        mocker.patch.object(
            service.lock_manager,
            "lock",
            side_effect=LockAcquisitionError(session_id=session_id),
        )
        event = asyncio.run(last_event(service, session_id))

    assert event == TurnError(message=TURN_LOCKED_MESSAGE)


def test_a_streamed_turn_announces_its_document_without_loading_it(
    tmp_path: Path,
    mocker: MockerFixture,
) -> None:
    settings = _build_settings(tmp_path)
    engine = create_engine_from_settings(settings)
    create_all(engine)

    async def consume(service: SessionService, session_id: str) -> list[TurnEvent]:
        return [event async for event in service.stream_turn(session_id, "clear: weekly planning")]

    with create_session_factory(engine)() as db_session:
        service = SessionService(db_session=db_session, settings=settings)
        session_id = service.create_session().session_id
        service.process_user_message(session_id=session_id, content="pitch: Meal planner")
        load = mocker.spy(service.documents, "_to_model")

        events = asyncio.run(consume(service, session_id))

        assert isinstance(events[-1], TurnCompleted)
        announced = next(event.document for event in events if isinstance(event, DocumentUpdated))
        assert announced.version == 2
        assert announced.sections
        load.assert_not_called()
        assert announced == service.get_current_document(session_id)


def test_a_help_only_turn_writes_no_document_version_and_no_transition(
    tmp_path: Path,
    mocker: MockerFixture,
) -> None:
    settings = _build_settings(tmp_path)
    engine = create_engine_from_settings(settings)
    create_all(engine)

    async def consume(
        service: SessionService,
        session_id: str,
        answers: list[QuestionAnswer],
    ) -> list[TurnEvent]:
        return [event async for event in service.stream_turn(session_id, "", answers)]

    with create_session_factory(engine)() as db_session:
        service = SessionService(db_session=db_session, settings=settings)
        session_id = service.create_session().session_id
        service.process_user_message(session_id=session_id, content="pitch: SaaS B2B")
        # The server words the reply of a help-only turn: no second model call.
        mocker.patch.object(FakeBrainstormLLM, "reply", side_effect=AssertionError("no reply"))
        before = service.list_documents(session_id)
        transitions = db_session.scalars(select(TransitionDecisionRecord)).all()
        assert transitions
        first = service.get_session(session_id).open_questions[0]
        help_option = next(option for option in first.options if AnswerKind.of(option) is AnswerKind.SIMPLER)
        answers = [QuestionAnswer(question_id=first.id, question=first.question, option=help_option)]
        load = mocker.spy(service.documents, "_to_model")
        latest_versions = mocker.spy(service.documents, "latest_versions")
        events = asyncio.run(consume(service, session_id, answers))

        completed = events[-1]
        assert isinstance(completed, TurnCompleted)
        assert completed.output.step_markdown == before[-1].markdown
        load.assert_not_called()
        latest_versions.assert_not_called()
        assert not any(isinstance(event, DocumentUpdated) for event in events)
        assert service.list_documents(session_id) == before
        assert db_session.scalars(select(TransitionDecisionRecord)).all() == transitions
        assert service.get_current_document(session_id).markdown == before[-1].markdown


@pytest.mark.parametrize("language_changed", [True, False], ids=["changed-language", "old-render"])
def test_help_presents_only_its_latest_document_when_stored_markdown_is_outdated(
    tmp_path: Path,
    mocker: MockerFixture,
    *,
    language_changed: bool,
) -> None:
    settings = _build_settings(tmp_path)
    engine = create_engine_from_settings(settings)
    create_all(engine)

    with create_session_factory(engine)() as db_session:
        service = SessionService(db_session=db_session, settings=settings)
        session_id = service.create_session().session_id
        service.process_user_message(session_id=session_id, content="pitch: Meal planning for families")
        service.process_user_message(session_id=session_id, content="clear: weekly planning")
        record = service.require_owned(session_id)
        state = service.sessions.to_state(record)
        stage_state = state.stage_states[state.current_stage.value]
        if language_changed:
            # The session can change language on another stage, leaving this version as written.
            state.transcript.append({
                "role": "user",
                "content": "Nous voulons simplifier les repas de la semaine pour les familles.",
            })
        else:
            # A pre-fix snapshot can hold Markdown from an older renderer.
            stage_state.latest_markdown = "# Outdated document"
        service.sessions.save_state(session_id, state)
        if not language_changed:
            record.state_payload = {
                key: value for key, value in record.state_payload.items() if key != "document_render_keys"
            }
        db_session.commit()
        question = service.get_session(session_id).open_questions[0]
        option = next(option for option in question.options if AnswerKind.of(option) is AnswerKind.SIMPLER)
        latest = service.get_current_document(session_id)
        assert latest.version == 2
        assert latest.markdown != stage_state.latest_markdown
        load = mocker.spy(service.documents, "_to_model")
        present = mocker.spy(service.renderer, "present")

        output = service.process_user_message(
            session_id=session_id,
            content="",
            answers=[QuestionAnswer(question_id=question.id, question=question.question, option=option)],
        )

        assert output.step_markdown == latest.markdown
        load.assert_called_once()
        assert load.call_args.args[0].id == latest.id
        present.assert_called_once()
        assert service.get_session(session_id).document_versions == {stage_state.stage.value: 2}
        assert service.sessions.to_state(record).stage_states[stage_state.stage.value].latest_markdown == (
            stage_state.latest_markdown
        )


def test_a_turn_that_says_nothing_writes_no_document_version_and_asks_no_analysis(
    tmp_path: Path,
    mocker: MockerFixture,
) -> None:
    settings = _build_settings(tmp_path)
    engine = create_engine_from_settings(settings)
    create_all(engine)

    async def consume(service: SessionService, session_id: str) -> list[str]:
        copied = PROPOSAL_QUESTION.question[Language.EN]
        return [event.type async for event in service.stream_turn(session_id, copied)]

    with create_session_factory(engine)() as db_session:
        service = SessionService(db_session=db_session, settings=settings)
        session_id = service.create_session().session_id
        service.process_user_message(session_id=session_id, content="pitch: SaaS B2B")
        # The proposal question copied alone answers nothing: there is nothing to analyse.
        mocker.patch.object(FakeBrainstormLLM, "analyze", side_effect=AssertionError("no analysis"))
        mocker.patch.object(FakeBrainstormLLM, "challenge", side_effect=AssertionError("no challenge"))
        before = service.list_documents(session_id)
        transitions = db_session.scalars(select(TransitionDecisionRecord)).all()
        events = asyncio.run(consume(service, session_id))

        assert events[-1] == "turn.completed"
        assert "document.updated" not in events
        assert service.list_documents(session_id) == before
        assert db_session.scalars(select(TransitionDecisionRecord)).all() == transitions
        assert service.get_current_document(session_id).markdown == before[-1].markdown


def test_a_help_stream_does_not_announce_a_version_another_request_wrote(
    tmp_path: Path,
    mocker: MockerFixture,
) -> None:
    settings = _build_settings(tmp_path)
    engine = create_engine_from_settings(settings)
    create_all(engine)

    with create_session_factory(engine)() as db_session:
        service = SessionService(db_session=db_session, settings=settings)
        session_id = service.create_session().session_id
        service.process_user_message(session_id=session_id, content="pitch: SaaS B2B")
        latest = service.documents.list_all(session_id)[-1]
        original = service.lock_manager.lock
        written: list[str] = []

        @contextmanager
        def other_request_first(lock_id: str) -> Generator[None]:
            # Another tab writes a version after this stream started, while its turn waits.
            if not written:
                other = latest.model_copy(update={"id": "other", "version": latest.version + 1})
                written.append(service.documents.create_version(other).id)
                db_session.commit()
            with original(lock_id):
                yield

        mocker.patch.object(service.lock_manager, "lock", side_effect=other_request_first)
        first = service.get_session(session_id).open_questions[0]
        help_option = next(option for option in first.options if AnswerKind.of(option) is AnswerKind.SIMPLER)
        answers = [QuestionAnswer(question_id=first.id, question=first.question, option=help_option)]

        async def consume() -> list[str]:
            return [event.type async for event in service.stream_turn(session_id, "", answers)]

        events = asyncio.run(consume())

        assert events[-1] == "turn.completed"
        assert written
        assert "document.updated" not in events
        # The stored session tells the client a version it has not read was written meanwhile.
        assert service.get_session(session_id).document_versions == {
            Stage.STAGE_0_PITCH.value: latest.version + 1,
        }
        # Each exchange carries its stage, so an invalidated stage can be left out of the context.
        record = service.sessions.get(session_id)
        assert record is not None
        assert [item.get("stage") for item in service.sessions.to_state(record).transcript[1:]] == [
            Stage.STAGE_0_PITCH.value,
        ] * 4


def test_a_comment_on_a_stage_no_longer_held_waits_for_that_stage(
    tmp_path: Path,
    mocker: MockerFixture,
) -> None:
    settings = _build_settings(tmp_path)
    engine = create_engine_from_settings(settings)
    create_all(engine)

    with create_session_factory(engine)() as db_session:
        service = SessionService(db_session=db_session, settings=settings)
        session_id = service.create_session().session_id
        record = service.sessions.get(session_id)
        assert record is not None
        state = service.sessions.to_state(record)
        # The pitch was reopened after a comment on the story map, now stale.
        state.comments = [
            SectionComment(stage=Stage.STAGE_2_USER_STORY_MAPPING, section="Facts", body="Later stage note"),
            SectionComment(stage=Stage.STAGE_0_PITCH, section="Facts", body="Pitch note"),
        ]
        service.sessions.save_state(session_id, state)
        db_session.commit()
        analyze = mocker.spy(FakeBrainstormLLM, "analyze")

        service.process_user_message(session_id=session_id, content="pitch: SaaS B2B")

        sent = analyze.call_args.kwargs["user_message"]
        assert "Pitch note" in sent
        assert "Later stage note" not in sent
        record = service.sessions.get(session_id)
        assert record is not None
        consumed = {item.body: item.consumed for item in service.sessions.to_state(record).comments}
        assert consumed == {"Later stage note": False, "Pitch note": True}


def test_a_reopening_forgets_the_exchanges_of_the_stages_it_invalidates(tmp_path: Path) -> None:
    settings = _build_settings(tmp_path)
    engine = create_engine_from_settings(settings)
    create_all(engine)

    with create_session_factory(engine)() as db_session:
        service = SessionService(db_session=db_session, settings=settings)
        session_id = service.create_session().session_id
        record = service.sessions.get(session_id)
        assert record is not None
        state = service.sessions.to_state(record)
        state.stage_states = {
            Stage.STAGE_0_PITCH.value: StageState(stage=Stage.STAGE_0_PITCH, stage_is_clear_enough=True),
            Stage.STAGE_1_PROBLEM_FRAMING.value: StageState(stage=Stage.STAGE_1_PROBLEM_FRAMING),
        }
        state.current_stage = Stage.STAGE_1_PROBLEM_FRAMING
        state.transcript += [
            {"role": "user", "content": "SaaS B2B", "stage": Stage.STAGE_0_PITCH.value},
            {
                "role": "user",
                "content": "Les équipes perdent une journée par semaine",
                "stage": Stage.STAGE_1_PROBLEM_FRAMING.value,
            },
            {"role": "assistant", "content": "Qui la perd ?", "stage": Stage.STAGE_1_PROBLEM_FRAMING.value},
        ]
        service.sessions.save_state(session_id, state)
        db_session.commit()

        service.edits.reopen_stage(session_id, Stage.STAGE_0_PITCH)

        record = service.sessions.get(session_id)
        assert record is not None
        reopened = service.sessions.to_state(record)
        # The framing answers were about the pitch as it was: they must not come back once it holds.
        held = [item["content"] for item in reopened.transcript if INVALIDATED not in item]
        assert held[1:] == ["SaaS B2B"]
        # They still tell the language the session is held in.
        assert session_language("OK", reopened.transcript) is Language.FR


def test_a_session_read_gives_the_versions_of_the_state_it_returns(
    tmp_path: Path,
    mocker: MockerFixture,
) -> None:
    settings = _build_settings(tmp_path)
    engine = create_engine_from_settings(settings)
    create_all(engine)
    factory = create_session_factory(engine)

    with factory() as db_session, factory() as other_db:
        service = SessionService(db_session=db_session, settings=settings)
        session_id = service.create_session().session_id
        service.process_user_message(session_id=session_id, content="pitch: SaaS B2B")
        other = SessionService(db_session=other_db, settings=settings)
        other.get_session(session_id)
        other_db.commit()
        original = service.documents.latest_versions
        written: list[bool] = []

        def other_turn_first(read_id: str) -> dict[str, int]:
            # Another tab's turn commits a version and its state between the two reads.
            if not written:
                written.append(True)
                other.process_user_message(session_id=session_id, content="target: product teams")
            return original(read_id)

        mocker.patch.object(service.documents, "latest_versions", side_effect=other_turn_first)
        overview = service.get_session(session_id)

        assert written
        assert overview.document_versions == {Stage.STAGE_0_PITCH.value: 2}
        assert overview == other.get_session(session_id)


def test_stream_turn_reports_the_stage_it_processed(tmp_path: Path) -> None:
    """The stage read before the lock may move meanwhile: the events tell the one processed."""
    settings = _build_settings(tmp_path).model_copy(update={"require_human_validation_for_transitions": True})
    engine = create_engine_from_settings(settings)
    create_all(engine)

    with create_session_factory(engine)() as db_session:
        service = SessionService(db_session=db_session, settings=settings)
        session_id = service.create_session().session_id
        service.process_user_message(
            session_id=session_id,
            content="pitch: A project framing service for teams.",
        )
        shown = service.get_session(session_id).pending_human_review
        assert shown is not None

        async def consume() -> list[TurnEvent]:
            events = service.stream_turn(session_id, "problem: Teams need framing.")
            started = await anext(events)
            # Another tab approves the review once the stream told the stage it read.
            service.review_pending_transition(
                session_id=session_id,
                approved=True,
                expected_stage=shown.from_stage,
                expected_requested_at=shown.requested_at,
            )
            return [started, *[event async for event in events]]

        events = asyncio.run(consume())

    assert isinstance(events[0], TurnStarted)
    assert events[0].stage is Stage.STAGE_0_PITCH
    coverage = next(event for event in events if isinstance(event, CoverageUpdated))
    assert coverage.stage.stage is Stage.STAGE_1_PROBLEM_FRAMING
    assert not [event for event in events if isinstance(event, StageChanged)]
    assert isinstance(events[-1], TurnCompleted)


def test_stream_completion_keeps_the_language_of_its_own_turn(
    tmp_path: Path,
    mocker: MockerFixture,
) -> None:
    settings = _build_settings(tmp_path)
    engine = create_engine_from_settings(settings)
    create_all(engine)
    factory = create_session_factory(engine)

    with factory() as db_session, factory() as other_db:
        service = SessionService(db_session=db_session, settings=settings)
        session_id = service.create_session().session_id
        other = SessionService(db_session=other_db, settings=settings)
        original = service.lock_manager.lock

        @contextmanager
        def switch_language_after_unlock(locked_id: str) -> Generator[None]:
            with original(locked_id):
                yield
            other.process_user_message(
                session_id=locked_id,
                content="pitch: Meal planner\nI want to clarify who this product is for.",
            )
            assert other.get_session(locked_id).language is Language.EN

        mocker.patch.object(service.lock_manager, "lock", side_effect=switch_language_after_unlock)

        async def consume() -> list[TurnEvent]:
            return [
                event
                async for event in service.stream_turn(
                    session_id,
                    "pitch: Un outil de cuisine.\nJe veux préciser le public de ce projet.",
                )
            ]

        events = asyncio.run(consume())

    assert isinstance(events[-1], TurnCompleted)
    assert events[-1].language is Language.FR
    document = next(event.document for event in events if isinstance(event, DocumentUpdated))
    assert document.version == 1
    assert document.sections
    deliverable = next(section for section in document.sections if section.kind == "deliverable")
    assert any(section.heading == "Champs" for section in deliverable.children[0].children)
    assert document.markdown == events[-1].output.step_markdown
    coverage = next(event for event in events if isinstance(event, CoverageUpdated))
    assert coverage.stage.extracted_fields.model_dump()["pitch_summary"] == "Un outil de cuisine."


def test_an_opening_does_not_open_a_stage_it_was_not_asked_for(tmp_path: Path) -> None:
    """The session may move between the check before the stream and the lock: the turn refuses."""
    settings = _build_settings(tmp_path)
    engine = create_engine_from_settings(settings)
    create_all(engine)

    with create_session_factory(engine)() as db_session:
        service = SessionService(db_session=db_session, settings=settings)
        session_id = service.create_session().session_id
        service.process_user_message(
            session_id=session_id,
            content="pitch: A tool for teams to frame projects.\nclear: Staged workflow\nambiguities: Audience\nmissing: Adoption target",
        )
        assert service.get_session(session_id).current_stage is Stage.STAGE_1_PROBLEM_FRAMING
        service.prepare_opening(session_id, Stage.STAGE_1_PROBLEM_FRAMING)
        # Another tab moves the session on before this opening takes the lock.
        state = service.sessions.to_state(service.require_owned(session_id))
        state.current_stage = Stage.STAGE_2_USER_STORY_MAPPING
        service.sessions.save_state(session_id, state)
        db_session.commit()

        async def consume() -> list[TurnEvent]:
            opening = service.stream_turn(session_id, None, stage=Stage.STAGE_1_PROBLEM_FRAMING)
            return [event async for event in opening]

        events = asyncio.run(consume())
        stored = service.sessions.to_state(service.require_owned(session_id))

    assert isinstance(events[-1], TurnError)
    assert events[-1].code == "conflict"
    assert Stage.STAGE_2_USER_STORY_MAPPING.value not in stored.stage_states


def test_a_message_written_for_a_stage_the_session_left_is_refused_under_the_lock(tmp_path: Path) -> None:
    """A typed turn checked before the stream still refuses once the session moved on meanwhile."""
    settings = _build_settings(tmp_path)
    engine = create_engine_from_settings(settings)
    create_all(engine)

    with create_session_factory(engine)() as db_session:
        service = SessionService(db_session=db_session, settings=settings)
        session_id = service.create_session().session_id
        service.process_user_message(
            session_id=session_id,
            content="pitch: A tool for teams to frame projects.\nclear: Staged workflow\nambiguities: Audience\nmissing: Adoption target",
        )
        service.prepare_turn(session_id, Stage.STAGE_1_PROBLEM_FRAMING)
        # Another tab moves the session on before this turn takes the lock.
        state = service.sessions.to_state(service.require_owned(session_id))
        state.current_stage = Stage.STAGE_2_USER_STORY_MAPPING
        service.sessions.save_state(session_id, state)
        db_session.commit()
        before = len(service.sessions.to_state(service.require_owned(session_id)).transcript)

        async def consume() -> list[TurnEvent]:
            turn = service.stream_turn(
                session_id,
                "problem: Teams lose time.",
                stage=Stage.STAGE_1_PROBLEM_FRAMING,
            )
            return [event async for event in turn]

        events = asyncio.run(consume())
        stored = service.sessions.to_state(service.require_owned(session_id))

    assert isinstance(events[-1], TurnError)
    assert events[-1].code == "conflict"
    assert events[-1].reason is ConflictReason.STAGE_CHANGED
    assert len(stored.transcript) == before
    assert Stage.STAGE_2_USER_STORY_MAPPING.value not in stored.stage_states


def test_a_conflict_put_off_is_stored_until_the_analysis_resolves_its_question(tmp_path: Path) -> None:
    settings = _build_settings(tmp_path)
    engine = create_engine_from_settings(settings)
    create_all(engine)

    with create_session_factory(engine)() as db_session:
        service = SessionService(db_session=db_session, settings=settings)
        session_id = service.create_session().session_id
        record = service.sessions.get(session_id)
        assert record is not None
        state = service.sessions.to_state(record)
        stage = Stage.STAGE_1_PROBLEM_FRAMING
        state.current_stage = stage
        state.stage_states = {
            Stage.STAGE_0_PITCH.value: StageState(stage=Stage.STAGE_0_PITCH, stage_is_clear_enough=True),
            stage.value: StageState(
                stage=stage,
                contradictions=["Ops pay vs Sales pay"],
                deferred_contradictions=[],
            ),
        }
        # The question emitted by the gate before it stored conflict data.
        payload = state.model_dump(mode="json")
        payload["stage_states"][stage.value]["open_questions"] = [
            {
                "id": "gate:81f95d2c5b6592a6-fd5773badcf844",
                "question": "These statements conflict: Ops pay vs Sales pay. Which one is correct?",
                "why_it_matters": "The stage cannot be validated while the facts disagree.",
                "priority": "scope",
                "options": [
                    "The most recent statement",
                    "The earlier statement",
                    "Both, depending on the context: I will explain",
                ],
                "recommended_option": "The most recent statement",
                "field": None,
                "options_are_items": False,
                "blocking": True,
                "status": "open",
                "help_options": [],
            },
        ]
        record.current_stage = stage.value
        record.state_payload = payload
        db_session.commit()

        def stored() -> StageState:
            record = service.sessions.get(session_id)
            assert record is not None
            return service.sessions.to_state(record).stage_states[Stage.STAGE_1_PROBLEM_FRAMING.value]

        conflict = stored().open_questions[0]
        assert conflict.conflict is not None
        assert conflict.conflict.statements == ["Ops pay vs Sales pay"]
        service.process_user_message(
            session_id=session_id,
            content="",
            answers=[
                QuestionAnswer(
                    question_id=conflict.id,
                    question=conflict.question,
                    option="Both, depending on the context: I will explain",
                ),
            ],
        )
        assert stored().deferred_contradictions == ["Ops pay vs Sales pay"]

        # The fake analysis resolves every question it read, the conflict one the gate asks again
        # included: that is the explanation the deferral waited for.
        service.process_user_message(session_id=session_id, content="Ops pay, Sales sign.")
        assert stored().contradictions == []
        assert stored().deferred_contradictions == []
