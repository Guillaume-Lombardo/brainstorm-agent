"""FastAPI dependency wiring."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

from fastapi import Depends, Header, HTTPException, Request, status
from redis import Redis
from sqlalchemy.orm import Session  # ruff: ignore[typing-only-third-party-import]

from brainstorm_agent.core.enums import AuthMode
from brainstorm_agent.exceptions import RedisUnavailableError
from brainstorm_agent.logging import get_logger
from brainstorm_agent.persistence.session import (
    create_all,
    create_engine_from_settings,
    create_session_factory,
    upgrade_database,
)
from brainstorm_agent.services.auth import AuthenticationService
from brainstorm_agent.services.locks import (
    NoopSessionLockManager,
    RedisSessionLockManager,
    SessionLockManager,
)
from brainstorm_agent.services.metrics import MetricsRegistry
from brainstorm_agent.services.prompt_loader import PromptLoader
from brainstorm_agent.services.rate_limit import (
    InMemoryRateLimiter,
    RedisRateLimiter,
    build_rate_limit_identifier,
    is_rate_limit_enabled,
)
from brainstorm_agent.services.session_service import SessionService
from brainstorm_agent.services.users import UserService
from brainstorm_agent.settings import Settings  # ruff: ignore[typing-only-first-party-import]

_logger = get_logger(__name__)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi import FastAPI

    from brainstorm_agent.core.models import AuthenticatedPrincipal


def get_app_settings(request: Request) -> Settings:
    """Return application settings dependency.

    Args:
        request: FastAPI request.

    Returns:
        Settings: Loaded application settings.
    """
    return request.app.state.settings


def get_db_session(request: Request) -> Iterator[Session]:
    """Yield a request-scoped database session.

    Args:
        request: FastAPI request.

    Yields:
        Session: SQLAlchemy session.
    """
    session_factory = request.app.state.session_factory
    db_session = session_factory()
    try:
        yield db_session
    finally:
        db_session.close()


def get_prompt_loader(
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> PromptLoader:
    """Build the prompt loader dependency.

    Args:
        settings: Application settings.

    Returns:
        PromptLoader: Prompt loader backed by packaged resources.
    """
    return PromptLoader.from_settings(settings)


def get_lock_manager(request: Request) -> SessionLockManager:
    """Return the configured session lock manager.

    Args:
        request: FastAPI request.

    Returns:
        SessionLockManager: Configured lock manager.
    """
    return request.app.state.lock_manager


def get_metrics(request: Request) -> MetricsRegistry:
    """Return the shared metrics registry.

    Args:
        request: FastAPI request.

    Returns:
        MetricsRegistry: Shared in-process metrics registry.
    """
    return request.app.state.metrics


def get_authenticated_principal(request: Request) -> AuthenticatedPrincipal | None:
    """Return the authenticated principal stored on the request.

    Args:
        request: FastAPI request.

    Returns:
        AuthenticatedPrincipal | None: Authenticated principal when present.
    """
    return getattr(request.state, "principal", None)


def enforce_api_security(
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> None:
    """Enforce auth and rate limiting for protected routes.

    Args:
        request: FastAPI request.
        x_api_key: API key provided by the caller.
        authorization: Bearer authorization header.

    Raises:
        HTTPException: If auth or rate limiting rejects the request.
    """
    settings = request.app.state.settings
    principal = request.app.state.auth_service.authenticate(
        x_api_key=x_api_key,
        authorization=authorization,
    )
    if principal is not None:
        with request.app.state.session_factory() as db:
            if UserService(db).get_active(principal.subject) is None:
                principal = None
    request.state.principal = principal
    mode = settings.effective_auth_mode
    if mode is not AuthMode.NONE and principal is None:
        request.app.state.metrics.record_auth_failure(reason="invalid_credentials")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Valid credentials are required.",
        )
    if is_rate_limit_enabled(settings):
        identifier = build_rate_limit_identifier(
            principal=principal,
            client_host=request.client.host if request.client else None,
        )
        allowed, retry_after = request.app.state.rate_limiter.check(
            identifier=identifier,
            limit=settings.rate_limit_requests,
            window_seconds=settings.rate_limit_window_seconds,
        )
        if not allowed:
            request.app.state.metrics.record_rate_limit_rejection(reason="window_exceeded")
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Rate limit exceeded.",
                headers={"Retry-After": str(retry_after)},
            )


def get_session_service(
    *,
    request: Request,
    db_session: Annotated[Session, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    prompt_loader: Annotated[PromptLoader, Depends(get_prompt_loader)],
    lock_manager: Annotated[SessionLockManager, Depends(get_lock_manager)],
) -> SessionService:
    """Build the session service dependency.

    Args:
        request: FastAPI request.
        db_session: Database session.
        settings: Application settings.
        prompt_loader: Prompt loader.
        lock_manager: Session lock manager.

    Returns:
        SessionService: Configured application service.
    """
    return SessionService(
        db_session=db_session,
        settings=settings,
        prompt_loader=prompt_loader,
        lock_manager=lock_manager,
        owner_id=request.state.principal.subject if request.state.principal else None,
    )


def configure_application_state(app: FastAPI, settings: Settings) -> None:
    """Configure shared application state.

    Args:
        app: FastAPI application.
        settings: Application settings.

    Raises:
        RedisUnavailableError: Redis does not answer and `REDIS_REQUIRED` is set.
    """
    if settings.run_db_migrations_on_startup:
        upgrade_database(database_url=settings.database_url)
    engine = create_engine_from_settings(settings)
    app.state.settings = settings
    if settings.auto_create_schema:
        create_all(engine)
    app.state.engine = engine
    app.state.session_factory = create_session_factory(engine)
    app.state.metrics = MetricsRegistry()
    app.state.auth_service = AuthenticationService(settings)
    try:
        redis_client = Redis.from_url(
            settings.redis_url,
            socket_connect_timeout=settings.redis_socket_timeout_seconds,
            socket_timeout=settings.redis_socket_timeout_seconds,
        )
        redis_client.ping()
        app.state.redis = redis_client
        app.state.lock_manager = RedisSessionLockManager(
            redis_client,
            timeout_seconds=settings.redis_lock_timeout_seconds,
            blocking_timeout_seconds=settings.redis_lock_blocking_timeout_seconds,
        )
        app.state.rate_limiter = RedisRateLimiter(redis_client, namespace=settings.rate_limit_namespace)
    except Exception as error:
        if settings.redis_required:
            raise RedisUnavailableError from error
        _logger.warning("Redis unavailable: no session locks, and login limits hold per worker only.")
        app.state.redis = None
        app.state.lock_manager = NoopSessionLockManager()
        app.state.rate_limiter = InMemoryRateLimiter()
