"""Thin HTTP transport for the application session service."""

from collections.abc import AsyncIterator  # ruff: ignore[typing-only-standard-library-import]
from contextlib import aclosing
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from brainstorm_agent.api.dependencies import get_session_service
from brainstorm_agent.api.schemas import (
    PostMessageRequest,
    ResearchCompleted,
    ResearchError,
    ResearchErrorData,
    ResearchEvent,
    ResearchHistory,
    ResearchStarted,
    ResearchStartedData,
)
from brainstorm_agent.core.answers import QuestionAnswer  # ruff: ignore[typing-only-first-party-import]
from brainstorm_agent.core.application import (
    BacklogExport,
    CommentInput,
    DocumentDiff,
    FieldPatch,
    ReviewInput,
    SessionPage,
    SessionPatch,
    SliceSpecsExport,
    StagePatch,
)
from brainstorm_agent.core.enums import Stage  # ruff: ignore[typing-only-first-party-import]
from brainstorm_agent.core.models import SessionOverview, StepDocument  # ruff: ignore[typing-only-first-party-import]
from brainstorm_agent.core.research import Benchmark, FeatureSelection  # ruff: ignore[typing-only-first-party-import]
from brainstorm_agent.exceptions import ConflictError
from brainstorm_agent.logging import get_logger
from brainstorm_agent.services.session_service import SessionService
from brainstorm_agent.services.streaming import Keepalive, stream_in_worker, stream_research_in_worker

router = APIRouter(prefix="/sessions", tags=["application"])
Service = Annotated[SessionService, Depends(get_session_service)]


@router.get("")
def list_sessions(
    service: Service,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    *,
    include_archived: bool = False,
) -> SessionPage:
    """List owner sessions with bounded pagination.

    Args:
        service (SessionService): Owner-scoped application service for this request.
        offset (int): Number of matching sessions to skip.
        limit (int): Maximum number of sessions to return.
        include_archived (bool): Whether to include archived sessions.

    Returns:
        SessionPage: Matching sessions and the total before pagination.
    """
    return service.list_sessions(offset=offset, limit=limit, include_archived=include_archived)


@router.patch("/{session_id}")
def update_session(session_id: str, payload: SessionPatch, service: Service) -> SessionOverview:
    """Rename or archive an owned session.

    Args:
        session_id (str): Identifier of the owned session.
        payload (SessionPatch): Changes to the session title or archived status.
        service (SessionService): Owner-scoped application service for this request.

    Returns:
        SessionOverview: Updated session metadata.
    """
    return service.update_session(session_id, payload)


@router.delete("/{session_id}", status_code=204)
def delete_session(session_id: str, service: Service) -> None:
    """Soft-delete an owned session.

    Args:
        session_id (str): Identifier of the owned session.
        service (SessionService): Owner-scoped application service for this request.
    """
    service.update_session(session_id, SessionPatch(), delete=True)


@router.post("/{session_id}/stages/{stage}/reopen")
def reopen_stage(session_id: str, stage: Stage, service: Service) -> SessionOverview:
    """Reopen a previously visited stage, marking downstream stages stale.

    Args:
        session_id (str): Identifier of the owned session.
        stage (Stage): Workflow stage in the session.
        service (SessionService): Owner-scoped application service for this request.

    Returns:
        SessionOverview: Session with the selected stage reopened.
    """
    return service.edits.reopen_stage(session_id, stage)


@router.patch("/{session_id}/stages/{stage}")
def edit_stage(session_id: str, stage: Stage, payload: StagePatch, service: Service) -> SessionOverview:
    """Replace supplied fields/item collections and revalidate without advancing.

    Args:
        session_id (str): Identifier of the owned session.
        stage (Stage): Workflow stage in the session.
        payload (StagePatch): Replacement values for stage fields and item collections.
        service (SessionService): Owner-scoped application service for this request.

    Returns:
        SessionOverview: Session with the edited and revalidated stage.
    """
    return service.edits.edit_stage(session_id, stage, payload)


@router.patch("/{session_id}/stages/{stage}/fields/{field}")
def edit_field(
    session_id: str,
    stage: Stage,
    field: str,
    payload: FieldPatch,
    service: Service,
) -> SessionOverview:
    """Edit one stage field using its typed JSON value.

    Args:
        session_id (str): Identifier of the owned session.
        stage (Stage): Workflow stage in the session.
        field (str): Name of the stage field to update.
        payload (FieldPatch): Replacement JSON value for the field.
        service (SessionService): Owner-scoped application service for this request.

    Returns:
        SessionOverview: Session with the edited field and recalculated coverage.
    """
    return service.edits.edit_stage(session_id, stage, StagePatch(fields={field: payload.value}))


@router.post("/{session_id}/comments")
def add_comment(session_id: str, payload: CommentInput, service: Service) -> SessionOverview:
    """Save section feedback for the next successful turn.

    Args:
        session_id (str): Identifier of the owned session.
        payload (CommentInput): Stage, section and comment text.
        service (SessionService): Owner-scoped application service for this request.

    Returns:
        SessionOverview: Session including the saved section comment.
    """
    return service.add_comment(session_id, payload)


@router.post("/{session_id}/review")
def submit_review(session_id: str, payload: ReviewInput, service: Service) -> SessionOverview:
    """Approve, reject, or request changes on the pending stage.

    Args:
        session_id (str): Identifier of the owned session.
        payload (ReviewInput): Pending stage, review action and optional note.
        service (SessionService): Owner-scoped application service for this request.

    Returns:
        SessionOverview: Session after applying the review decision.
    """
    return service.submit_review(session_id, payload)


@router.get("/{session_id}/stages/{stage}/documents")
def stage_documents(session_id: str, stage: Stage, service: Service) -> list[StepDocument]:
    """List immutable versions for one owned stage.

    Args:
        session_id (str): Identifier of the owned session.
        stage (Stage): Workflow stage in the session.
        service (SessionService): Owner-scoped application service for this request.

    Returns:
        list[StepDocument]: Saved document versions for the requested stage.
    """
    return service.list_documents(session_id, stage=stage)


@router.get("/{session_id}/stages/{stage}/documents/diff")
def document_diff(
    session_id: str,
    stage: Stage,
    service: Service,
    from_version: Annotated[int, Query(ge=1)],
    to_version: Annotated[int, Query(ge=1)],
) -> DocumentDiff:
    """Compare two versions of the same stage document.

    Args:
        session_id (str): Identifier of the owned session.
        stage (Stage): Workflow stage in the session.
        service (SessionService): Owner-scoped application service for this request.
        from_version (int): Source document version for the comparison.
        to_version (int): Target document version for the comparison.

    Returns:
        DocumentDiff: Unified Markdown diff between the requested versions.
    """
    return service.exports.document_diff(session_id, stage, from_version, to_version)


@router.get("/{session_id}/export/backlog_json")
def export_backlog(session_id: str, service: Service) -> BacklogExport:
    """Export validated backlog assignments, dependencies and delivery waves.

    Args:
        session_id (str): Identifier of the owned session.
        service (SessionService): Owner-scoped application service for this request.

    Returns:
        BacklogExport: Validated slice assignments, dependencies and waves.
    """
    return service.exports.export_backlog(session_id)


@router.get("/{session_id}/export/slice_specs")
def export_specs(session_id: str, service: Service) -> SliceSpecsExport:
    """Export validated standalone Markdown slice specifications.

    Args:
        session_id (str): Identifier of the owned session.
        service (SessionService): Owner-scoped application service for this request.

    Returns:
        SliceSpecsExport: Markdown specifications keyed by slice filename.
    """
    return service.exports.export_slice_specs(session_id)


@router.get(
    "/{session_id}/export/archive",
    response_class=Response,
    responses={200: {"content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}}}},
)
def export_archive(session_id: str, service: Service) -> Response:
    """Download every session document as one ZIP archive.

    Args:
        session_id (str): Identifier of the owned session.
        service (SessionService): Owner-scoped application service for this request.

    Returns:
        Response: ZIP attachment.
    """
    return Response(
        service.exports.export_archive(session_id),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="brainstorm-documents.zip"'},
    )


TURN_STREAM_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {
        "description": "SSE: event is the discriminant, data is JSON. Deltas are tentative until turn.completed. "
        "Exactly one terminal event: turn.completed or error. No replay/resume support. "
        "While the turn is silent, a `: keepalive` SSE comment is sent every 15 s; clients ignore it.",
        "content": {"text/event-stream": {"schema": {"$ref": "#/components/schemas/TurnEvent"}}},
    },
}


def _turn_response(
    service: SessionService,
    session_id: str,
    content: str | None,
    answers: list[QuestionAnswer] | None = None,
    stage: Stage | None = None,
) -> StreamingResponse:
    """Relay one worker turn as Server-Sent Events.

    Args:
        service (SessionService): Authorized request-scoped service.
        session_id (str): Owned session.
        content (str | None): User message, or None when the assistant opens the stage.
        answers (list[QuestionAnswer] | None): Options chosen for open questions.
        stage (Stage | None): Stage the request was made for, checked again under the lock.

    Returns:
        StreamingResponse: Typed event stream.
    """

    async def events() -> AsyncIterator[str]:
        async with aclosing(
            stream_in_worker(service, session_id, content, answers=answers, stage=stage),
        ) as stream:
            async for event in stream:
                if isinstance(event, Keepalive):
                    yield ": keepalive\n\n"
                else:
                    yield f"event: {event.type}\ndata: {event.model_dump_json()}\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/{session_id}/stages/{stage}/opening", responses=TURN_STREAM_RESPONSES)
async def open_stage(session_id: str, stage: Stage, service: Service) -> StreamingResponse:
    """Stream the assistant turn that starts a stage, without any user message.

    Args:
        session_id (str): Owned session.
        stage (Stage): Current stage to open before its first turn.
        service (SessionService): Owner-scoped application service for this request.

    Returns:
        StreamingResponse: Same events as a user turn.
    """
    await run_in_threadpool(service.prepare_opening, session_id, stage)
    return _turn_response(service, session_id, None, stage=stage)


@router.post("/{session_id}/turns", responses=TURN_STREAM_RESPONSES)
async def stream_turn(session_id: str, payload: PostMessageRequest, service: Service) -> StreamingResponse:
    """Stream analysis status, live reply deltas, committed state, and terminal result.

    Args:
        session_id (str): Owned session.
        payload (PostMessageRequest): Typed text and the options chosen for open questions.
        service (SessionService): Owner-scoped application service for this request.

    Returns:
        StreamingResponse: Typed turn events.
    """
    await run_in_threadpool(service.prepare_turn, session_id, payload.stage)
    return _turn_response(service, session_id, payload.content, payload.answers, payload.stage)


@router.get("/{session_id}/research")
def research_history(session_id: str, service: Service) -> ResearchHistory:
    """Read owned benchmark history and configured availability.

    Args:
        session_id (str): Owned session.
        service (SessionService): Owner-scoped application service for this request.

    Returns:
        ResearchHistory: Search availability and versioned results.
    """
    return ResearchHistory(
        enabled=service.research.enabled,
        benchmarks=service.research.list_benchmarks(session_id),
    )


RESEARCH_STREAM_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {
        "description": "SSE: the event field carries type and the data field carries the JSON payload. "
        "Exactly one terminal event: research.completed or error. "
        "While the worker is silent, a `: keepalive` SSE comment is sent every 15 s.",
        "content": {"text/event-stream": {"schema": {"$ref": "#/components/schemas/ResearchEvent"}}},
    },
}


def _research_sse(event: ResearchEvent) -> str:
    """Encode the event name and JSON payload as separate SSE fields.

    Args:
        event (ResearchEvent): Typed research event.

    Returns:
        str: SSE frame.
    """
    return f"event: {event.type}\ndata: {event.data.model_dump_json()}\n\n"


@router.post("/{session_id}/research", response_class=StreamingResponse, responses=RESEARCH_STREAM_RESPONSES)
async def research_products(session_id: str, service: Service) -> StreamingResponse:
    """Stream research completion while its async network calls execute.

    Args:
        session_id (str): Owned session.
        service (SessionService): Owner-scoped application service for this request.

    Returns:
        StreamingResponse: Start and terminal SSE events.
    """
    await run_in_threadpool(service.research.prepare_research, session_id)

    async def events() -> AsyncIterator[str]:
        yield _research_sse(ResearchStarted(data=ResearchStartedData()))
        try:
            async with aclosing(stream_research_in_worker(service.research, session_id)) as stream:
                async for result in stream:
                    if isinstance(result, Keepalive):
                        yield ": keepalive\n\n"
                    else:
                        yield _research_sse(ResearchCompleted(data=result))
        except ConflictError as exc:
            # The session changed meanwhile, e.g. archived: say why instead of blaming the provider.
            await run_in_threadpool(service.db_session.rollback)
            yield _research_sse(ResearchError(data=ResearchErrorData(message=str(exc), reason=exc.reason)))
        except Exception:
            # The client only gets a generic error: keep the cause in the server logs.
            get_logger(__name__).exception("research_failed", session_id=session_id)
            await run_in_threadpool(service.db_session.rollback)
            yield _research_sse(
                ResearchError(
                    data=ResearchErrorData(
                        message="Research failed. Check the search provider or try again.",
                    ),
                ),
            )

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.patch("/{session_id}/research/{benchmark_id}/selection")
def select_research_features(
    session_id: str,
    benchmark_id: str,
    payload: FeatureSelection,
    service: Service,
) -> Benchmark:
    """Persist explicit owner selection.

    Args:
        session_id (str): Owned session.
        benchmark_id (str): Identifier of the latest benchmark execution.
        payload (FeatureSelection): Selected candidate ids.
        service (SessionService): Owner-scoped application service for this request.

    Returns:
        Benchmark: Updated execution.
    """
    return service.research.select_features(session_id, benchmark_id, payload)
