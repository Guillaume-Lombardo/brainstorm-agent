"""Real fake-mode research through stage 2 context."""

import asyncio
from pathlib import Path  # ruff: ignore[typing-only-standard-library-import]
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from brainstorm_agent.core.answers import AnswerKind, QuestionAnswer
from brainstorm_agent.core.enums import Language, LLMMode, Stage
from brainstorm_agent.core.language import BENCHMARK_RATIONALE
from brainstorm_agent.core.models import StageState
from brainstorm_agent.core.research import FeatureSelection
from brainstorm_agent.persistence.base import Base
from brainstorm_agent.services.search import SearchProviderName
from brainstorm_agent.services.session_service import SessionService
from brainstorm_agent.settings import Settings


def test_selected_candidates_reach_stage_two(tmp_path: Path) -> None:
    settings = Settings(
        llm_mode=LLMMode.FAKE,
        search_provider=SearchProviderName.FAKE,
        database_url=f"sqlite:///{tmp_path / 'flow.db'}",
    )
    engine = create_engine(settings.database_url)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        service = SessionService(db_session=db, settings=settings)
        sid = service.create_session().session_id
        record = service.sessions.get(sid)
        assert record is not None
        state = service.sessions.to_state(record)
        state.current_stage = Stage.STAGE_1_PROBLEM_FRAMING
        state.stage_states[state.current_stage.value] = StageState.model_validate({
            "stage": state.current_stage,
            "extracted_fields": {"problem_statement": "Teams cannot structure product discovery"},
        })
        service.sessions.save_state(sid, state)
        db.commit()
        benchmark = asyncio.run(service.research.run(sid))
        assert not service.research.benchmark_context(sid)

        service.research.select_features(
            sid,
            benchmark.id,
            FeatureSelection(selected_ids=[item.id for item in benchmark.synthesis.features]),
        )
        assert service.research.benchmark_context(sid) == "Shared framing\nMarkdown export"
        assert "## Benchmark" in service.exports.export_markdown(sid)
        assert service.exports.export_json(sid)["benchmarks"]
        record = service.sessions.get(sid)
        assert record is not None
        state = service.sessions.to_state(record)
        state.current_stage = Stage.STAGE_2_USER_STORY_MAPPING
        service.sessions.save_state(sid, state)
        db.commit()
        original = service.llm.analyze
        captured = AsyncMock(wraps=original)
        with patch.object(service.llm, "analyze", captured):
            output = service.process_user_message(session_id=sid, content="capabilities: des listes")
        assert "Shared framing\nMarkdown export" in captured.call_args.kwargs["user_message"]
        # The English candidates sent with the message do not change the session language.
        assert all(item.question.startswith(("Qu", "De quoi")) for item in output.open_questions)


def test_deselection_regenerates_main_decisions(tmp_path: Path) -> None:
    settings = Settings(
        llm_mode=LLMMode.FAKE,
        search_provider=SearchProviderName.FAKE,
        database_url=f"sqlite:///{tmp_path / 'deselect.db'}",
    )
    engine = create_engine(settings.database_url)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        service = SessionService(db_session=db, settings=settings)
        sid = service.create_session().session_id
        record = service.sessions.get(sid)
        assert record is not None
        state = service.sessions.to_state(record)
        state.current_stage = Stage.STAGE_1_PROBLEM_FRAMING
        state.stage_states[state.current_stage.value] = StageState.model_validate({
            "stage": state.current_stage,
            "extracted_fields": {"problem_statement": "Teams need framing"},
        })
        service.sessions.save_state(sid, state)
        db.commit()
        result = asyncio.run(service.research.run(sid))
        service.research.select_features(
            sid,
            result.id,
            FeatureSelection(selected_ids=[result.synthesis.features[0].id]),
        )
        service.process_user_message(session_id=sid, content="constraints: Browser only")
        assert any(
            item.id.startswith("benchmark:") and item.rationale == BENCHMARK_RATIONALE[Language.EN]
            for item in service.get_session(sid).stage_states[Stage.STAGE_1_PROBLEM_FRAMING.value].decisions
        )
        service.research.select_features(sid, result.id, FeatureSelection(selected_ids=[]))
        markdown = service.exports.export_markdown(sid)
        decisions = markdown.split("## Decisions", 1)[-1].split("##", 1)[0]
        assert "Shared framing" not in decisions
        assert not service.research.benchmark_context(sid)

        service.settings.redis_lock_timeout_seconds = 0.05

        async def delayed(*_args: object) -> object:
            await asyncio.sleep(0.1)
            return result

        with (
            patch("brainstorm_agent.services.research_service.execute_research", new=delayed),
            pytest.raises(TimeoutError),
        ):
            asyncio.run(service.research.run(sid))
        assert len(service.research.list_benchmarks(sid)) == 1


def test_help_after_a_benchmark_keeps_the_stored_framing_document(tmp_path: Path) -> None:
    settings = Settings(
        llm_mode=LLMMode.FAKE,
        search_provider=SearchProviderName.FAKE,
        database_url=f"sqlite:///{tmp_path / 'help.db'}",
    )
    engine = create_engine(settings.database_url)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        service = SessionService(db_session=db, settings=settings)
        sid = service.create_session().session_id
        record = service.sessions.get(sid)
        assert record is not None
        state = service.sessions.to_state(record)
        state.current_stage = Stage.STAGE_1_PROBLEM_FRAMING
        state.stage_states[state.current_stage.value] = StageState.model_validate({
            "stage": state.current_stage,
            "extracted_fields": {"problem_statement": "Teams need framing"},
        })
        service.sessions.save_state(sid, state)
        db.commit()
        service.process_user_message(session_id=sid, content="constraints: Browser only")
        result = asyncio.run(service.research.run(sid))
        service.research.select_features(
            sid,
            result.id,
            FeatureSelection(selected_ids=[result.synthesis.features[0].id]),
        )
        stored = service.list_documents(sid)
        question = service.get_session(sid).open_questions[0]
        option = next(item for item in question.options if AnswerKind.of(item) is AnswerKind.SIMPLER)

        output = service.process_user_message(
            session_id=sid,
            content="",
            answers=[QuestionAnswer(question_id=question.id, question=question.question, option=option)],
        )

        framing = service.get_session(sid).stage_states[Stage.STAGE_1_PROBLEM_FRAMING.value]
        assert service.list_documents(sid) == stored
        assert framing.latest_markdown == stored[-1].markdown
        assert output.step_markdown == stored[-1].markdown
